"""POST /llm/v1/messages: every agent's Claude call passes through here. SPEC §4, §10.2.

The crew's ADK agents use the normal Anthropic client, pointed at the gate, with their
capability token where the API key would go. So this route speaks Anthropic's Messages format.
For each call:

    1. token valid?                       (the token arrives in the x-api-key header)
    2. body matches the contract?         LlmProxyRequest: one of our 3 models, no streaming
    3. is it THIS agent's model?          the Strategist may use Opus, Ops only Haiku
    4. RESERVE the worst-case cost        refused if the run would pass its budget ($5 max)
    5. call Claude with the REAL key      the only place in PitCrew that key is used
    6. settle: real cost replaces the reservation, one model_calls row

Why "reserve" instead of "check, then add"? The Web Builder and the Marketer run in parallel.
If both checked "spent $4.90 of $5" at the same moment, both would go ahead and the run would
end at $5.40. Reserving is one atomic UPDATE: the database adds the worst case only if the total
stays under the budget, so two calls can't both squeeze through.
"""

from __future__ import annotations

import time

import anthropic
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from contract.models import AGENT_MODELS, CheckResult, LlmProxyRequest
from gate.errors import GateError
from gate.pipeline import raise_alert, write_audit
from gate.telemetry import llm_span, record_usage
from gate.tokens import add_strike, verify_token

router = APIRouter()

MAX_BODY = 256 * 1024
# $ per 1M tokens (input, output). Source: Anthropic model table, cached 2026-09-25
# (claude-api skill). Re-check before Demo Day; a wrong price makes the budget lie.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-4-5-20251001": (1.00, 5.00),
}
CHARS_PER_TOKEN = 3  # deliberately pessimistic: overestimating input only makes the reservation safer


def cost_usd(model: str, tokens_in: float, tokens_out: float) -> float:
    p_in, p_out = PRICES[model]
    return (tokens_in * p_in + tokens_out * p_out) / 1_000_000


@router.post("/llm/v1/messages")
async def llm_messages(request: Request, x_api_key: str | None = Header(default=None)) -> JSONResponse:
    settings, trace_id = request.app.state.settings, request.state.trace_id
    body = await request.body()

    async with request.app.state.pool.connection() as conn:
        info = await verify_token(conn, settings.token_secret, x_api_key)          # 1
        if len(body) > MAX_BODY:
            raise GateError(413, "schema_invalid", "body over 256 KB")
        try:                                                                       # 2
            req = LlmProxyRequest.model_validate_json(body)
        except ValidationError as exc:
            first = exc.errors()[0]
            rule = f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}"[:200]
            strikes = await add_strike(conn, info)
            await write_audit(conn, trace_id=trace_id, action="model_call", outcome="refused", info=info,
                              checks=[CheckResult(layer="schema", passed=False, rule=rule)])
            raise GateError(400, "schema_invalid", f"{rule} (strike {strikes} of 3)")

        if req.model != AGENT_MODELS.get(info.agent):                              # 3
            await write_audit(conn, trace_id=trace_id, action="model_call", outcome="refused", info=info,
                              checks=[CheckResult(layer="token", passed=False,
                                                  rule=f"{info.agent} may only call {AGENT_MODELS.get(info.agent)}")])
            raise GateError(403, "forbidden", f"{info.agent} may not call {req.model}")

        worst = cost_usd(req.model, len(body) / CHARS_PER_TOKEN, req.max_tokens)    # 4
        reserved = await (await conn.execute(
            "update pitcrew.runs set cost_usd = cost_usd + %s "
            "where run_id = %s and status = 'running' and cost_usd + %s <= budget_usd "
            "returning cost_usd", (worst, info.run_id, worst))).fetchone()
        if reserved is None:
            run = await (await conn.execute(
                "select status, cost_usd, budget_usd from pitcrew.runs where run_id = %s",
                (info.run_id,))).fetchone()
            if run and run[0] == "running":   # running, but this call would cross the budget
                await conn.execute(
                    "update pitcrew.runs set status = 'failed', finished_at = now(), failure_reason = %s "
                    "where run_id = %s and status = 'running'",
                    (f"budget cap reached: spent ${run[1]:.4f} of ${run[2]:.2f}", info.run_id))
                await raise_alert(conn, "warning", "budget_cap_hit",
                                  f"run {info.run_id} hit its budget: open its trace, find the step "
                                  "that looped or wrote too much, fix it, start a new run", trace_id)
            await write_audit(conn, trace_id=trace_id, action="model_call", outcome="refused", info=info,
                              checks=[CheckResult(layer="token", passed=False, rule="budget exceeded")])
            raise GateError(402, "budget_exceeded", "this run has reached its budget")

        client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, timeout=120, max_retries=1)
        start = time.perf_counter()
        try:                                                                       # 5
            with llm_span(info.agent, req.model) as span:
                message = await client.messages.create(**req.model_dump(exclude_none=True))
                record_usage(span, message.usage.input_tokens, message.usage.output_tokens,
                             cost_usd(req.model, message.usage.input_tokens, message.usage.output_tokens))
        except anthropic.APIError as exc:
            await conn.execute("update pitcrew.runs set cost_usd = cost_usd - %s where run_id = %s",
                               (worst, info.run_id))                               # release the reservation
            await write_audit(conn, trace_id=trace_id, action="model_call", outcome="failed", info=info,
                              checks=[CheckResult(layer="token", passed=True, rule=f"upstream: {type(exc).__name__}")])
            raise GateError(502, "upstream_failed", f"Claude call failed: {type(exc).__name__}")
        ms = int((time.perf_counter() - start) * 1000)

        u = message.usage                                                          # 6
        tokens_in = (u.input_tokens + 1.25 * (u.cache_creation_input_tokens or 0)
                     + 0.1 * (u.cache_read_input_tokens or 0))
        actual = cost_usd(req.model, tokens_in, u.output_tokens)
        async with conn.transaction():
            await conn.execute("update pitcrew.runs set cost_usd = cost_usd - %s + %s where run_id = %s",
                               (worst, actual, info.run_id))
            await conn.execute(
                "insert into pitcrew.model_calls (run_id, agent, model, tokens_in, tokens_out, cost_usd, ms, trace_id) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s)",
                (info.run_id, info.agent, req.model, u.input_tokens, u.output_tokens, actual, ms, trace_id))

    return JSONResponse(message.model_dump(mode="json", exclude_none=True))
