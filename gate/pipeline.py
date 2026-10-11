"""POST /actions: the Action Gate's checklist (DESIGN §3, SPEC §4).

Every agent request walks these steps in order, and every outcome, including every "no",
writes one audit row (step 7):

    who       token valid?                         no → 401/403         (authentication)
    0         body matches the contract?            no → 400 + a strike; 3rd strike revokes the token
    1         this action is on the token?          no → 403             (authorization)
    2         idempotency key correct? seen before? wrong → 409 · done/pending → first result again
    3         ad-honesty check (gate/honesty/)      blocked → "refused" with the layer, rule and quote
    4         needs a human?                        yes → "pending_approval", waits in the inbox
    5–6       execute, then verify for real         (deploy_site: Day 4, enable_checkout: Day 6; the others say "failed: not built")
    7         audit row                             always

The token check runs BEFORE the schema check: to count "3 strikes" we must first know whose
strikes they are.

Database writes use autocommit (set on the pool in app.py): each write is saved immediately,
so raising a GateError afterwards can't undo the audit row or the strike. Multi-statement steps
that must succeed or fail together are wrapped in conn.transaction().
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from contract.keys import key_matches
from contract.models import ActionRequest, ActionResult, CheckResult, Decision
from gate.auth import bearer, require_owner, require_viewer
from gate.errors import GateError
from gate.executors.checkout import probe_checkout
from gate.executors.deploy import deploy_site
from gate.executors.publish import DEPLOY_LOCK, publish_post, social_files
from gate.honesty.check import honesty_check
from gate.telemetry import StepSpans
from gate.tokens import TokenInfo, add_strike, new_id, require_action, revoke_run, verify_token

router = APIRouter()

MAX_BODY = 64 * 1024
NEEDS_HUMAN = {"deploy_site", "publish_post", "enable_checkout", "send_email"}  # unpublish: automatic
RETRYABLE = {"refused", "failed", "switched_off"}  # the agent may fix / ask again for the same slot
NOT_BUILT_UNTIL = {"send_email": 9, "unpublish": 9}


# ------------------------------------------------------------------ helpers


async def one(conn: AsyncConnection, sql: str, params: tuple = ()) -> dict | None:
    """Run sql, return the first row as a dict (column name → value), or None."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return await cur.fetchone()


async def many(conn: AsyncConnection, sql: str, params: tuple = ()) -> list[dict]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return await cur.fetchall()


async def write_audit(conn: AsyncConnection, *, trace_id: str, action: str, outcome: str,
                      info: TokenInfo | None = None, action_id: str | None = None,
                      payload: dict | None = None, checks: list[CheckResult] = (),
                      approver_id: str | None = None, verified: bool | None = None,
                      run_id: str | None = None, agent: str | None = None) -> None:
    """Step 7. Append-only: the database trigger refuses any later edit."""
    run_id = run_id or (info and info.run_id)
    agent = agent or (info and info.agent)
    await conn.execute(
        "insert into pitcrew.audit (action_id, run_id, agent, action, payload, checks, outcome, "
        "approver_id, verified, trace_id) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (action_id, run_id, agent, action[:40],
         Jsonb(payload) if payload is not None else None,
         Jsonb([c.model_dump() for c in checks]), outcome, approver_id, verified, trace_id))


async def raise_alert(conn: AsyncConnection, level: str, kind: str, todo: str, trace_id: str) -> None:
    """One open alert per kind: a repeat counts up instead of firing again (DESIGN §9)."""
    await conn.execute(
        "insert into pitcrew.alerts (level, kind, todo, trace_id) values (%s,%s,%s,%s) "
        "on conflict (kind) where resolved_at is null "
        "do update set count = pitcrew.alerts.count + 1, last_at = now()",
        (level, kind, todo, trace_id))


def to_result(row: dict, trace_id: str, repeated: bool = False) -> ActionResult:
    return ActionResult(action_id=row["action_id"], status=row["status"], repeated=repeated,
                        checks=row["checks"] or [], result=row["result"], verified=row["verified"],
                        trace_id=trace_id)


def respond(result: ActionResult) -> JSONResponse:
    code = 202 if result.status == "pending_approval" else 200
    return JSONResponse(result.model_dump(mode="json"), status_code=code)


def guess_action(body: bytes) -> str:
    """For the audit row of a request too broken to parse."""
    try:
        return str(json.loads(body)["payload"]["action"])[:40]
    except Exception:
        return "unparseable"


async def execute(conn: AsyncConnection, row: dict, settings) -> dict:
    """Steps 5–6: do it, then check it in the real world. Only verified work is "done".
    Actions without an executor yet answer "failed: not built (Day N)", never a fake "done"
    (the Polsia failure DESIGN §3 is about)."""
    if row["action"] in ("deploy_site", "publish_post"):
        # One Vercel deploy at a time: each deploy replaces every file, so two at once could drop
        # each other's posts. A session lock, released in finally (the caller may not be in a transaction).
        await conn.execute("select pg_advisory_lock(%s)", (DEPLOY_LOCK,))
        try:
            run = _deploy if row["action"] == "deploy_site" else publish_post
            status, result, verified = await run(conn, row, settings)
        finally:
            await conn.execute("select pg_advisory_unlock(%s)", (DEPLOY_LOCK,))
    elif row["action"] == "enable_checkout":
        status, result, verified = await _enable_checkout(conn, settings)
    else:
        status, verified = "failed", False
        result = {"error": f"executor for {row['action']} is not built yet (Day {NOT_BUILT_UNTIL[row['action']]})"}
    return await one(conn,
        "update pitcrew.actions set status = %s, result = %s, verified = %s, "
        "finished_at = now() where action_id = %s returning *",
        (status, Jsonb(result), verified, row["action_id"]))


async def _deploy(conn: AsyncConnection, row: dict, settings) -> tuple[str, dict, bool]:
    if not settings.vercel_token:
        return "failed", {"error": "VERCEL_TOKEN is not configured on the gate"}, False
    bundle = await one(conn, "select build_id, bundle from pitcrew.site_bundles where sha256 = %s",
                       (row["payload"]["bundle_sha256"],))
    if bundle is None:
        return "failed", {"error": "no uploaded bundle has this sha256 (POST /site-bundles first)"}, False
    if bundle["build_id"] != row["payload"]["build_id"]:
        return "failed", {"error": "build_id does not match the uploaded bundle"}, False
    status, result, verified = await deploy_site(
        bundle["bundle"], bundle["build_id"], token=settings.vercel_token,
        project=settings.vercel_project, team_id=settings.vercel_team_id,
        extra_files=await social_files(conn))  # the live posts ride along: a deploy replaces every file
    if verified:  # the run remembers which build it put live (DESIGN §9: page → run)
        await conn.execute("update pitcrew.runs set build_id = %s where run_id = %s",
                           (bundle["build_id"], row["run_id"]))
    return status, result, verified


async def _enable_checkout(conn: AsyncConnection, settings) -> tuple[str, dict, bool]:
    """Turn the "Hold this car" checkout on. The audit row this writes ("done") IS the switch:
    POST /checkout reads it. So it may only say "done" after a real Stripe probe worked."""
    if not settings.checkout_ready:
        return "failed", {"error": "checkout is not configured on the gate (Stripe key, webhook secret, Turnstile)"}, False
    if await one(conn, "select 1 from pitcrew.runs where build_id is not null limit 1") is None:
        # DESIGN §2: Ops turns checkout on AFTER the site is live. Code checks it, not the prompt:
        # a build id is only saved on a run after the gate SAW the page live (deploy step 6).
        return "failed", {"error": "no verified live site yet: deploy the site first"}, False
    car = await one(conn, "select stock_no, year, make, model, trim from pitcrew.cars "
                          "where status = 'available' order by stock_no limit 1")
    if car is None:
        return "failed", {"error": "no available car to test the checkout with"}, False
    verified, evidence = await probe_checkout(car=car, api_key=settings.stripe_secret_key,
                                              deposit_usd=settings.deposit_usd, site_origin=settings.site_origin)
    return ("done" if verified else "failed"), evidence, verified


# ------------------------------------------------------------------ POST /actions


@router.post("/actions")
async def post_action(request: Request, token: str | None = Depends(bearer)) -> JSONResponse:
    """Wraps the checklist so every step is a span, and any "no" marks its step red."""
    steps = StepSpans()
    try:
        response = await _checklist(request, token, steps)
        steps.close(**{"gate.status_code": response.status_code})
        return response
    except GateError as exc:
        steps.refuse(exc.code, exc.message)
        raise
    finally:
        steps.close()


async def _checklist(request: Request, token: str | None, steps: StepSpans) -> JSONResponse:
    settings, trace_id = request.app.state.settings, request.state.trace_id
    body = await request.body()

    async with request.app.state.pool.connection() as conn:
        steps.begin("gate.who")
        info = await verify_token(conn, settings.token_secret, token)          # who?
        steps.annotate(**{"pitcrew.run_id": info.run_id, "pitcrew.agent": info.agent})
        if len(body) > MAX_BODY:
            raise GateError(413, "schema_invalid", "body over 64 KB")

        # ---- step 0: the contract
        steps.begin("gate.step0_schema")
        try:
            req = ActionRequest.model_validate_json(body)
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            check = CheckResult(layer="schema", passed=False, rule=f"{where}: {first['msg']}"[:200])
            strikes = await add_strike(conn, info)
            await write_audit(conn, trace_id=trace_id, action=guess_action(body), outcome="refused",
                              info=info, checks=[check])
            if strikes >= 3:
                async with conn.transaction():
                    await revoke_run(conn, info.run_id)
                    await conn.execute(
                        "update pitcrew.runs set status = 'failed', finished_at = now(), "
                        "failure_reason = %s where run_id = %s and status in ('running','paused')",
                        (f"token revoked: {info.agent} sent 3 invalid requests", info.run_id))
                    await raise_alert(conn, "warning", "token_revoked",
                                      f"{info.agent} sent 3 invalid requests in {info.run_id}: "
                                      "read its audit rows, fix the agent, start a new run", trace_id)
                raise GateError(403, "token_revoked", "3 invalid requests: token revoked, run stopped")
            raise GateError(400, "schema_invalid", f"{check.rule} (strike {strikes} of 3)")

        action, payload = req.payload.action, req.payload.model_dump()
        audit = dict(trace_id=trace_id, action=action, info=info, payload=payload)

        if req.run_id != info.run_id:
            await write_audit(conn, outcome="refused", **audit,
                              checks=[CheckResult(layer="token", passed=False, rule="run_id is not the token's run")])
            raise GateError(403, "forbidden", "run_id does not match the token")

        # ---- step 1: may this agent request this action?
        steps.begin("gate.step1_token", **{"pitcrew.action": action, "pitcrew.agent": info.agent})
        try:
            require_action(info, action)
        except GateError:
            await write_audit(conn, outcome="refused", **audit,
                              checks=[CheckResult(layer="token", passed=False, rule=f"{action} not on {info.agent}'s token")])
            raise

        # ---- step 2: the idempotency key
        steps.begin("gate.step2_key")
        ok, expected = key_matches(req)
        if not ok:
            await write_audit(conn, outcome="refused", **audit,
                              checks=[CheckResult(layer="schema", passed=False, rule=f"key must be {expected}")])
            raise GateError(409, "key_mismatch", f"idempotency_key must be {expected}")

        async with conn.transaction():
            row = await one(conn, 
                "insert into pitcrew.actions (action_id, idempotency_key, run_id, agent, action, status, payload) "
                "values (%s,%s,%s,%s,%s,'running',%s) on conflict (idempotency_key) do nothing returning *",
                (new_id("act_"), expected, info.run_id, info.agent, action, Jsonb(payload)))
            if row is None:  # this key has been seen before
                old = await one(conn, 
                    "select * from pitcrew.actions where idempotency_key = %s for update", (expected,))
                if old["status"] not in RETRYABLE:          # done / running / pending → first result
                    steps.annotate(**{"gate.repeat": True, "pitcrew.action_id": old["action_id"]})
                    await write_audit(conn, outcome="repeat", action_id=old["action_id"], **audit)
                    return respond(to_result(old, trace_id, repeated=True))
                row = await one(conn,             # refused / failed → a new attempt
                    "update pitcrew.actions set status = 'running', attempt = attempt + 1, payload = %s, "
                    "run_id = %s, result = null, checks = '[]', verified = null, finished_at = null "
                    "where action_id = %s returning *", (Jsonb(payload), info.run_id, old["action_id"]))

        # ---- step 3: ad honesty
        steps.begin("gate.step3_honesty", **{"pitcrew.action_id": row["action_id"], "pitcrew.attempt": row["attempt"]})
        checks = await honesty_check(conn, req.payload, settings, info.run_id, trace_id)
        if any(not c.passed for c in checks):
            row = await one(conn, 
                "update pitcrew.actions set status = 'refused', checks = %s, finished_at = now() "
                "where action_id = %s returning *",
                (Jsonb([c.model_dump() for c in checks]), row["action_id"]))
            await write_audit(conn, outcome="refused", action_id=row["action_id"], checks=checks, **audit)
            return respond(to_result(row, trace_id))

        # ---- step 4: a human?
        steps.begin("gate.step4_approval", **{"gate.needs_human": action in NEEDS_HUMAN})
        if action in NEEDS_HUMAN:
            async with conn.transaction():
                row = await one(conn, 
                    "update pitcrew.actions set status = 'pending_approval', checks = %s "
                    "where action_id = %s returning *",
                    (Jsonb([c.model_dump() for c in checks]), row["action_id"]))
                await conn.execute(
                    "insert into pitcrew.approvals (approval_id, action_id, attempt) values (%s,%s,%s)",
                    (new_id("apr_"), row["action_id"], row["attempt"]))
                await write_audit(conn, outcome="pending_approval", action_id=row["action_id"],
                                  checks=checks, **audit)
            return respond(to_result(row, trace_id))

        # ---- steps 5–7: automatic actions (unpublish)
        steps.begin("gate.step5_execute")
        row = await execute(conn, row, request.app.state.settings)
        steps.annotate(**{"gate.outcome": row["status"], "gate.verified": bool(row["verified"])})
        await write_audit(conn, outcome=row["status"], action_id=row["action_id"],
                          checks=checks, verified=row["verified"], **audit)
        return respond(to_result(row, trace_id))


@router.get("/actions/{action_id}")
async def get_action(action_id: str, request: Request, token: str | None = Depends(bearer)) -> ActionResult:
    """An agent polls for its result (e.g. after a human approved)."""
    async with request.app.state.pool.connection() as conn:
        info = await verify_token(conn, request.app.state.settings.token_secret, token)
        row = await one(conn, 
            "select * from pitcrew.actions where action_id = %s and run_id = %s",
            (action_id, info.run_id))
    if row is None:  # another run's action looks exactly like a missing one
        raise GateError(404, "not_found", "no such action in this run")
    return to_result(row, request.state.trace_id)


# ------------------------------------------------------------------ the approval inbox (owner)


@router.get("/approvals")
async def list_approvals(request: Request, viewer: str = Depends(require_viewer)) -> list[dict]:
    async with request.app.state.pool.connection() as conn:
        rows = await many(conn, 
            "select p.approval_id, p.attempt, p.created_at, a.action_id, a.agent, a.action, "
            "a.payload, a.checks from pitcrew.approvals p join pitcrew.actions a using (action_id) "
            "where p.decision is null order by p.created_at")
    return [{**r, "created_at": r["created_at"].isoformat()} for r in rows]


@router.post("/approvals/{approval_id}/decision")
async def decide(approval_id: str, body: Decision, request: Request,
                 owner: str = Depends(require_owner)) -> ActionResult:
    trace_id = request.state.trace_id
    async with request.app.state.pool.connection() as conn:
        async with conn.transaction():
            appr = await one(conn, 
                "select * from pitcrew.approvals where approval_id = %s for update", (approval_id,))
            if appr is None:
                raise GateError(404, "not_found", "no such approval")
            row = await one(conn, 
                "select * from pitcrew.actions where action_id = %s for update", (appr["action_id"],))
            if appr["decision"] is not None:      # a double click: the first decision stands
                return to_result(row, trace_id, repeated=True)
            await conn.execute(
                "update pitcrew.approvals set decision = %s, reason = %s, user_id = %s, decided_at = now() "
                "where approval_id = %s", (body.decision, body.reason, owner, approval_id))

        audit = dict(trace_id=trace_id, action=row["action"], action_id=row["action_id"],
                     payload=row["payload"], approver_id=owner, run_id=row["run_id"], agent=row["agent"])
        if body.decision == "reject":
            row = await one(conn, 
                "update pitcrew.actions set status = 'refused', finished_at = now(), result = %s "
                "where action_id = %s returning *",
                (Jsonb({"rejected_by_owner": body.reason or "no reason given"}), row["action_id"]))
            await write_audit(conn, outcome="rejected", **audit)
        else:
            row = await execute(conn, row, request.app.state.settings)
            await write_audit(conn, outcome=row["status"], verified=row["verified"], **audit)
    return to_result(row, trace_id)


# ------------------------------------------------------------------ checkout off switch (owner)
# Turning checkout ON needs Ops to ask, the owner to approve, and a Stripe probe (enable_checkout).
# Turning it OFF is the safe direction, so the owner does it directly, no approval (like unpublish).
# Holds already made stay valid: a shopper halfway through paying is not cut off; their order still
# lands through the webhook. Only NEW holds are refused (public.py: checkout_enabled()).


@router.post("/settings/checkout/off")
async def checkout_off(request: Request, owner: str = Depends(require_owner)) -> dict:
    trace_id = request.state.trace_id
    async with request.app.state.pool.connection() as conn:
        async with conn.transaction():
            on = await one(conn,
                "update pitcrew.actions set status = 'switched_off', "
                "result = coalesce(result, '{}'::jsonb) || jsonb_build_object('switched_off_at', now()::text) "
                "where action = 'enable_checkout' and status = 'done' returning action_id, run_id")
            if on is None:
                return {"checkout": "off", "changed": False}
            await write_audit(conn, trace_id=trace_id, action="disable_checkout", action_id=on["action_id"],
                              run_id=on["run_id"], agent="owner", payload=None, outcome="done",
                              approver_id=owner, verified=True)
    return {"checkout": "off", "changed": True}
