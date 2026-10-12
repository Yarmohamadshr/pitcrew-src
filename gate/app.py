"""The Action Gate: PitCrew's only door to the outside world, and its only key holder.

    uvicorn gate.app:app --port 8080

Day 3 builds it up one file at a time. This file is the skeleton every later route plugs into:
  - startup: settings are checked (a live Stripe key stops us), a database pool is opened,
    and data/inventory.csv is imported into the cars table
  - every response carries X-Trace-Id, and every error is an ErrorBody from the contract
  - /health says only "the process is alive"; /ready checks what we depend on
"""

from __future__ import annotations

import asyncio
import os
import time

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from contract.models import ErrorBody, StartedRun, StartRun
from gate.config import load_settings
from gate.auth import bearer, require_owner
from gate.errors import GateError
from gate.inventory import import_inventory
from gate.llm_proxy import router as llm_router
from gate.pipeline import router as pipeline_router
from gate.public import router as public_router
from gate.sites import router as sites_router
from gate.steps import router as steps_router
from gate.crew_routes import router as crew_router
from gate.alerts import router as alerts_router
from gate.executors.email import mark_interrupted as emails_interrupted
from gate.inbox import fail_interrupted, router as inbox_router
from gate.heartbeat import late as heartbeat_late, loop as heartbeat_loop, router as heartbeat_router
from gate.resume import router as resume_router, where_am_i
from gate.console import router as console_router
from gate.owner_auth import router as auth_router
from gate.telemetry import current_trace_id, setup_tracing
from gate.pipeline import one
from gate.tokens import issue_tokens, new_id, revoke_run, verify_token

log = logging.getLogger("gate")
settings = load_settings()  # at import: an unsafe setting stops the process before it serves anything


@asynccontextmanager
async def lifespan(app: FastAPI):
    # autocommit: each write is saved at once, so an error raised later can't undo an audit row.
    # Steps that must succeed or fail together use conn.transaction() explicitly.
    pool = AsyncConnectionPool(settings.database_url, min_size=1, max_size=5, open=False,
                               kwargs={"autocommit": True})
    await pool.open(wait=True, timeout=15)
    async with pool.connection() as conn:
        version, count, imported = await import_inventory(conn, settings.inventory_csv)
    log.warning("inventory %s… %d cars (%s)", version[:12], count, "imported" if imported else "already current")
    app.state.pool = pool
    app.state.settings = settings
    app.state.inventory_version = version  # every run records the price list it was built from
    interrupted = await fail_interrupted(pool)  # approved work a previous gate process never finished
    if interrupted:
        log.warning("%d action(s) were running when the gate stopped: marked failed, agents may ask again", interrupted)
    async with pool.connection() as conn:
        unsure = await emails_interrupted(conn)  # an email mid-send when the gate died: maybe sent → never resent
    if unsure:
        log.warning("%d email(s) were mid-send when the gate stopped: marked unknown + critical alert", unsure)
    app.state.started = time.monotonic()
    beats = asyncio.create_task(heartbeat_loop(app))  # Day 9: chores every 15 min (gate/heartbeat.py)
    yield
    beats.cancel()
    await pool.close()


app = FastAPI(title="PitCrew Action Gate", lifespan=lifespan)
# CORS (Day 6): the dealer site's hold button and reserved page call the gate FROM THE BROWSER, from
# another address (vercel.app). Browsers only allow that if the gate says which site may. Exactly
# one origin, no cookies, and no Authorization header allowed: a page can reach the public checkout
# routes, but a browser can never send an agent token or the owner key through this door.
app.add_middleware(CORSMiddleware,
                   allow_origins=[os.getenv("SITE_ORIGIN", "https://copper-mile-motors.vercel.app").rstrip("/")],
                   allow_methods=["GET", "POST"], allow_headers=["content-type", "x-pc-visitor"],
                   allow_credentials=False, max_age=600)
app.include_router(pipeline_router)  # POST /actions, GET /actions/{id}, checkout off switch
app.include_router(llm_router)       # POST /llm/v1/messages: every Claude call
app.include_router(public_router)    # the routes shoppers reach (no login)
app.include_router(sites_router)     # POST /site-bundles: the Web Builder's files, before a deploy
app.include_router(steps_router)     # /runs/{id}/steps: finished work, so a re-run skips it
app.include_router(crew_router)      # brand docs + the car list: what the crew may read or save
app.include_router(alerts_router)    # the owner's alert list + closing one with a note
app.include_router(inbox_router)     # the approval inbox: list, preview, approve (background) / reject
app.include_router(console_router)   # /console (the owner's page) + GET /runs, /runs/{id} for Mission Control
app.include_router(auth_router)      # /auth/login · refresh · logout · me: staff login (Supabase)
app.include_router(heartbeat_router) # POST /heartbeat/run: one beat now (owner / eval)
app.include_router(resume_router)    # POST /runs/{id}/resume: hand a lost launch back to the crew
tracing = setup_tracing(app)         # OpenTelemetry → Phoenix ("phoenix" or "not_configured")


# --------------------------------------------------------------- trace id + errors
# The trace id is the REAL OpenTelemetry trace id of this request's span, so an X-Trace-Id
# header or an audit row leads straight to the trace in Phoenix.


@app.middleware("http")
async def trace_id(request: Request, call_next):
    request.state.trace_id = current_trace_id()
    response = await call_next(request)
    response.headers["X-Trace-Id"] = request.state.trace_id
    return response


def error(request: Request, status: int, code: str, message: str) -> JSONResponse:
    body = ErrorBody(error=code, message=message[:200], trace_id=request.state.trace_id)
    return JSONResponse(body.model_dump(), status_code=status)


@app.exception_handler(GateError)
async def gate_error(request: Request, exc: GateError) -> JSONResponse:
    return error(request, exc.status, exc.code, exc.message)


@app.exception_handler(RequestValidationError)
async def schema_invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
    # FastAPI's default is 422 with its own shape; the contract says 400 schema_invalid.
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    return error(request, 400, "schema_invalid", f"{where}: {first['msg']}")


# --------------------------------------------------------------- health


@app.get("/health")
async def health() -> dict:
    """Is the process alive? Nothing else. The ONLY thing the host may use to restart us.
    (LUMINA lesson: a health check that tested the database took the site down for ~2 h.)"""
    return {"ok": True}


@app.get("/ready")
async def ready(request: Request) -> JSONResponse:
    """Can we do real work? Feeds alerts, never restarts."""
    checks: dict[str, str] = {}
    try:
        async with request.app.state.pool.connection(timeout=3) as conn:
            await conn.execute("select 1")
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"down: {type(exc).__name__}"
    checks["stripe"] = settings.stripe_mode          # "test" or "not_configured" (live can't start)
    async def answers(url: str) -> str:              # a dependency we only READ from: one quick GET
        try:
            async with httpx.AsyncClient(timeout=3) as c:
                return "ok" if (await c.get(url)).status_code == 200 else "down"
        except httpx.HTTPError as exc:
            return f"down: {type(exc).__name__}"
    checks["supabase_auth"] = (await answers(f"{settings.supabase_url}/auth/v1/.well-known/jwks.json")
                               if settings.supabase_url else "not_configured")   # staff login (Day 8)
    checks["crew"] = await answers(f"{settings.crew_url}/health")               # launches can start
    checks["traces"] = tracing                       # "phoenix" or "not_configured"
    if checks["database"] == "ok":                   # Day 9: the dead man's switch (gate/heartbeat.py)
        async with request.app.state.pool.connection(timeout=3) as conn:
            checks["heartbeat"] = await heartbeat_late(conn, request.app)
    ok = (checks["database"] == "ok" and checks["supabase_auth"] in ("ok", "not_configured")
          and not checks.get("heartbeat", "").startswith("late"))
    return JSONResponse({"ready": ok, "checks": checks}, status_code=200 if ok else 503)


# --------------------------------------------------------------- runs + tokens (step 5)


@app.post("/runs", status_code=201)
async def start_run(body: StartRun, request: Request, owner: str = Depends(require_owner)) -> StartedRun:
    """The owner starts a launch: the gate creates the run and one capability token per agent,
    then hands the tokens to the crew over the private network. They never come back here
    (except with start_crew=False, the eval's mode, where no crew starts)."""
    run_id, trace_id = new_id("run_"), request.state.trace_id
    async with request.app.state.pool.connection() as conn:
        async with conn.transaction():
            brand = None
            if body.brand_doc_version is not None:       # reuse an old brand doc (eval W2: v1 vs v2)
                brand = await one(conn, "select body from pitcrew.brand_docs where version = %s",
                                  (body.brand_doc_version,))
                if brand is None:
                    raise GateError(404, "not_found", f"no brand doc v{body.brand_doc_version}")
            await conn.execute(
                "insert into pitcrew.runs (run_id, budget_usd, trace_id, inventory_version, brand_doc_version, test, "
                "started_on) values (%s, %s, %s, %s, %s, %s, %s)",
                (run_id, min(body.budget_usd, settings.run_budget_usd), trace_id,
                 request.app.state.inventory_version, body.brand_doc_version, not body.start_crew, where_am_i()))
            tokens = await issue_tokens(conn, settings.token_secret, run_id, body.token_ttl_seconds)
            if brand is not None:  # the Strategist's step is already "done": resume will skip it
                await conn.execute(
                    "insert into pitcrew.steps (run_id, step, output) values (%s, 'strategist', %s)",
                    (run_id, Jsonb({"output_key": "brand_doc", "value": brand["body"],
                                    "state": {"brand_doc_version": body.brand_doc_version}})))
        if not body.start_crew:
            return StartedRun(run_id=run_id, trace_id=trace_id, tokens=tokens)
        try:
            async with httpx.AsyncClient(timeout=10) as crew:
                r = await crew.post(f"{settings.crew_url}/runs/{run_id}/start",
                                    json={"tokens": tokens, "trace_id": trace_id})
            if r.status_code != 202:
                raise RuntimeError(f"crew answered {r.status_code}: {r.text[:150]}")
        except (httpx.HTTPError, RuntimeError) as exc:
            reason = f"crew did not start: {type(exc).__name__}: {exc}"[:300]
            async with conn.transaction():
                await revoke_run(conn, run_id)          # tokens nobody will use are switched off
                await conn.execute("update pitcrew.runs set status = 'failed', failure_reason = %s, "
                                   "finished_at = now() where run_id = %s", (reason, run_id))
            raise GateError(502, "upstream_failed", reason[:200])
    return StartedRun(run_id=run_id, trace_id=trace_id)


@app.post("/runs/{run_id}/stop")
async def stop_run(run_id: str, request: Request, owner: str = Depends(require_owner)) -> dict:
    """The owner's Stop button: revoke every token, mark the run failed WITH a reason."""
    async with request.app.state.pool.connection() as conn, conn.transaction():
        revoked = await revoke_run(conn, run_id)
        await conn.execute(
            "update pitcrew.runs set status = 'failed', failure_reason = 'stopped by owner', "
            "finished_at = now() where run_id = %s and status in ('running', 'paused')", (run_id,))
    return {"run_id": run_id, "tokens_revoked": revoked}


@app.get("/whoami")
async def whoami(request: Request, token: str | None = Depends(bearer)) -> dict:
    """An agent asks: who does the gate think I am, and what may I request?"""
    async with request.app.state.pool.connection() as conn:
        info = await verify_token(conn, settings.token_secret, token)
    return {"run_id": info.run_id, "agent": info.agent, "actions": list(info.actions)}
