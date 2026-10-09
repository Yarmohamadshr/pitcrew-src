"""POST/GET /runs/{run_id}/steps + POST /runs/{run_id}/finish: the crew's progress. SPEC §4, §10.4–10.5.

The crew has no database on purpose (fewer secrets, less to break). So when an agent finishes,
its callback saves the agent's output HERE, and on a re-run the crew asks "what's already done?"
before starting each agent. A finished agent is skipped and its saved output reused: no second
Opus bill for a brand doc we already have (eval I3, I4).

Rules:
- The token decides which run: an agent can only read or write steps of ITS run.
- An agent can only save ITS OWN steps ("web_builder" or "web_builder.<x>"), so a confused or
  tricked agent can't mark another agent's work as done.
- A step is saved once (primary key run_id + step). Saving it again changes nothing: the first
  record of what happened stands.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from contract.models import RunFinish, StepSave
from gate.auth import bearer
from gate.errors import GateError
from gate.pipeline import many
from gate.tokens import TokenInfo, revoke_run, verify_token

router = APIRouter()

MAX_BODY = 64 * 1024


async def _token_for_run(request: Request, conn, token: str | None, run_id: str) -> TokenInfo:
    info = await verify_token(conn, request.app.state.settings.token_secret, token)
    if info.run_id != run_id:
        raise GateError(403, "forbidden", "this token belongs to another run")
    return info


@router.post("/runs/{run_id}/steps")
async def save_step(run_id: str, request: Request, token: str | None = Depends(bearer)) -> dict:
    body = await request.body()
    async with request.app.state.pool.connection() as conn:
        info = await _token_for_run(request, conn, token, run_id)
        if len(body) > MAX_BODY:
            raise GateError(413, "schema_invalid", "step output over 64 KB")
        try:
            req = StepSave.model_validate_json(body)
        except ValidationError as exc:
            e = exc.errors()[0]
            raise GateError(400, "schema_invalid", f"{'.'.join(map(str, e['loc']))}: {e['msg']}"[:200])
        if req.step != info.agent and not req.step.startswith(info.agent + "."):
            raise GateError(403, "forbidden", f"{info.agent} may only save its own steps")
        cur = await conn.execute(
            "insert into pitcrew.steps (run_id, step, output) values (%s,%s,%s) "
            "on conflict (run_id, step) do nothing", (run_id, req.step, Jsonb(req.output)))
    return {"run_id": run_id, "step": req.step, "saved": cur.rowcount == 1}


@router.get("/runs/{run_id}/steps")
async def list_steps(run_id: str, request: Request, token: str | None = Depends(bearer)) -> list[dict]:
    async with request.app.state.pool.connection() as conn:
        await _token_for_run(request, conn, token, run_id)
        rows = await many(conn, "select step, output, finished_at from pitcrew.steps "
                                "where run_id = %s order by finished_at", (run_id,))
    return [{**r, "finished_at": r["finished_at"].isoformat()} for r in rows]


@router.post("/runs/{run_id}/finish")
async def finish_run(run_id: str, request: Request, token: str | None = Depends(bearer)) -> dict:
    """The crew says the run is over. Then every token of the run is revoked: least privilege,
    a finished run has nothing left to do. A run that is already finished stays as it was."""
    body = await request.body()
    async with request.app.state.pool.connection() as conn:
        await _token_for_run(request, conn, token, run_id)
        try:
            req = RunFinish.model_validate_json(body)
        except ValidationError as exc:
            e = exc.errors()[0]
            raise GateError(400, "schema_invalid", f"{'.'.join(map(str, e['loc']))}: {e['msg']}"[:200])
        async with conn.transaction():
            cur = await conn.execute(
                "update pitcrew.runs set status = %s, failure_reason = %s, finished_at = now() "
                "where run_id = %s and status in ('running', 'paused')",
                (req.status, req.reason if req.status == "failed" else None, run_id))
            revoked = await revoke_run(conn, run_id)
    return {"run_id": run_id, "status": req.status, "changed": cur.rowcount == 1, "tokens_revoked": revoked}
