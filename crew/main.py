"""The crew's own small web server: the gate says "start run X", the crew runs it. SPEC §10.5, §10.7.

    uvicorn crew.main:app --port 8081        (private: on Fly it has no public address)

    POST /runs/{run_id}/start   CrewStart → 202 at once; the launch runs in the background
    GET  /runs/{run_id}         what the crew is doing with that run: running / done / failed
    GET  /health                process alive

ONE TRACE PER RUN (eval O2). Three pieces make every span of a run land in the same trace:
  1. The gate sends the run's trace_id. The crew opens its "run" span INSIDE that trace, so even a
     run restarted hours later (after an approval) joins the same story.
  2. Runner.run_async runs INSIDE the run span, so ADK's own spans (invoke_agent, call_llm,
     execute_tool) are its children, not separate roots (Module 4's T-TRACE-ONE trap).
  3. httpx is instrumented: every call the crew makes to the gate (Claude via /llm, /actions,
     /site-bundles, /steps) carries a `traceparent` header, and the gate's spans continue it.
     ADK sends no traceparent by itself (measured 10/8).

SECRETS. The crew holds no key that can spend money or act: no Anthropic, Stripe or Vercel key.
It reads exactly three settings: GATE_URL, PHOENIX_COLLECTOR_ENDPOINT, PHOENIX_API_KEY (writing
traces). Locally it reads them from .env by name and ignores everything else in that file.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
CREW_SETTINGS = ("GATE_URL", "PHOENIX_COLLECTOR_ENDPOINT", "PHOENIX_API_KEY")
for name, value in dotenv_values(ROOT / ".env").items():   # only these three, never the gate's keys
    if name in CREW_SETTINGS and value and name not in os.environ:
        os.environ[name] = value

from fastapi import FastAPI, Request                        # noqa: E402  (after the settings above)
from fastapi.responses import JSONResponse                  # noqa: E402
from google.adk.runners import Runner                       # noqa: E402
from google.adk.sessions import InMemorySessionService      # noqa: E402
from google.genai import types                              # noqa: E402
from opentelemetry import trace                             # noqa: E402
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # noqa: E402
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # noqa: E402
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor  # noqa: E402
from opentelemetry.sdk.resources import Resource           # noqa: E402
from opentelemetry.sdk.trace import TracerProvider          # noqa: E402
from opentelemetry.sdk.trace.export import BatchSpanProcessor  # noqa: E402
from opentelemetry.trace import NonRecordingSpan, SpanContext, Status, StatusCode, TraceFlags  # noqa: E402
from pydantic import ValidationError                        # noqa: E402

from contract.models import CrewStart                       # noqa: E402
from crew.agents import build_launch, follow_up_agent       # noqa: E402
from crew.tools import _send                                # noqa: E402

log = logging.getLogger("crew")


# ------------------------------------------------------------------ tracing


def setup_tracing() -> TracerProvider:
    endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").rstrip("/")
    api_key = os.getenv("PHOENIX_API_KEY", "")
    provider = TracerProvider(resource=Resource.create({
        "service.name": "pitcrew-crew", "openinference.project.name": "pitcrew"}))
    if endpoint and api_key:
        if not endpoint.endswith("/v1/traces"):
            endpoint += "/v1/traces"
        provider.add_span_processor(BatchSpanProcessor(
            OTLPSpanExporter(endpoint=endpoint, headers={"authorization": f"Bearer {api_key}"})))
    else:
        log.warning("PHOENIX_* not set: crew spans are created but not exported")
    trace.set_tracer_provider(provider)   # ADK's own spans use this provider too
    HTTPXClientInstrumentor().instrument(tracer_provider=provider)  # traceparent on every gate call
    return provider


provider = setup_tracing()
tracer = trace.get_tracer("pitcrew.crew")


def inside_trace(trace_id: str):
    """A context inside the run's trace. When the caller (the gate) is already in that trace, its
    span becomes the parent, so the tree is whole: POST /runs → crew → run → agents. Otherwise
    (a run restarted later, from another request) a stand-in parent with the run's trace id keeps
    every span in the same trace."""
    current = trace.get_current_span().get_span_context()
    if current.is_valid and format(current.trace_id, "032x") == trace_id:
        return None                                   # None = "the current context"
    parent = SpanContext(trace_id=int(trace_id, 16), span_id=random.getrandbits(64),
                         is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED))
    return trace.set_span_in_context(NonRecordingSpan(parent))


# ------------------------------------------------------------------ runs


app = FastAPI(title="PitCrew crew (private)")
FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health",
                                   exclude_spans=["receive", "send"])
runs: dict[str, dict] = {}        # run_id → {"status", "task", "error"}; the durable record is the gate's


async def launch(run_id: str, start: CrewStart) -> None:
    with tracer.start_as_current_span("run", context=inside_trace(start.trace_id),
                                      attributes={"pitcrew.run_id": run_id}) as span:
        try:
            sessions = InMemorySessionService()    # one session per run, session_id = run_id
            if start.job == "follow_up":             # Day 9: one Marketer, one email, one order
                agent = follow_up_agent(run_id, start.tokens["marketer"], start.order.model_dump())
                ask = "Write and request the follow-up email for this order."
            else:
                agent, ask = build_launch(run_id, start.tokens), "Launch the dealer described in the brief."
            span.set_attribute("pitcrew.job", start.job)
            runner = Runner(agent=agent, app_name="pitcrew", session_service=sessions)
            await sessions.create_session(app_name="pitcrew", user_id="owner", session_id=run_id)
            async for _ in runner.run_async(user_id="owner", session_id=run_id, new_message=types.Content(
                    role="user", parts=[types.Part(text=ask)])):
                pass
            state = (await sessions.get_session(app_name="pitcrew", user_id="owner", session_id=run_id)).state
            runs[run_id].update(status="done", **{k: str(state[k])[:500] for k in
                                ("site_result", "pack_result", "ops_result", "follow_up_result") if k in state})
        except Exception as exc:                   # fail loud: the reason is kept, and the span turns red
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)[:200]))
            runs[run_id].update(status="failed", error=f"{type(exc).__name__}: {exc}"[:500])
            log.exception("run %s failed", run_id)
        # Tell the gate, which owns the durable record (runs table) and then revokes the tokens.
        finish = {"status": runs[run_id]["status"], "reason": runs[run_id].get("error", "")[:500]}
        answer = await _send(next(iter(start.tokens.values())), "POST", f"/runs/{run_id}/finish", finish)  # any token of the run
        if answer.get("status") == "error":
            log.error("run %s: the gate did not record the finish: %s", run_id, answer.get("message"))


@app.post("/runs/{run_id}/start", status_code=202)
async def start_run(run_id: str, request: Request) -> dict:
    try:
        start = CrewStart.model_validate_json(await request.body())
    except ValidationError as exc:
        return JSONResponse({"error": "schema_invalid", "message": str(exc.errors()[0]["msg"])}, status_code=400)
    if runs.get(run_id, {}).get("status") == "running":
        return JSONResponse({"error": "already_running", "message": f"{run_id} is already running"}, status_code=409)
    runs[run_id] = {"status": "running"}
    # create_task copies the current context, so launch() still sees this request's span as current
    runs[run_id]["task"] = asyncio.create_task(launch(run_id, start))  # keep a reference, or it can vanish
    return {"run_id": run_id, "status": "running", "trace_id": start.trace_id}


@app.get("/runs/{run_id}")
async def run_status(run_id: str) -> dict:
    if run_id not in runs:
        return JSONResponse({"error": "not_found", "message": "this crew process has no such run"}, status_code=404)
    return {k: v for k, v in runs[run_id].items() if k != "task"}


@app.get("/health")
async def health() -> dict:
    return {"ok": True}
