"""The approval inbox (DESIGN §7, SPEC §4): what the agents want to do, waiting for the owner.

    GET  /approvals                              viewer+  pending requests, each with its checks + what needs a look
    GET  /approvals?status=decided               viewer+  the last 30 decisions and how their work went
    GET  /approvals/{id}                         viewer+  one request: the console polls it after a click
    GET  /approvals/{id}/preview/{path}          viewer+  the site a deploy WOULD put live, file by file
    POST /approvals/{id}/decision                owner    approve (202, work runs in the background) / reject (200)
    POST /cars/{stock_no}/sold                   owner    Day 9: car sold → unpublish starts at once, NO approval
                                                          (DESIGN §3: it only makes the ads safer), still audited

Approve used to do the work inside the click: a deploy kept the owner's browser waiting 5–14 s.
Now the click saves the decision, marks the action "running" and answers at once; the executor
runs in the background and the console shows "deploying…" until done or failed. Nothing about the
safety changes: the work starts only AFTER the approval row is saved, and "done" still means verified.

If the gate restarts mid-deploy, the background task dies with it. On startup, fail_interrupted()
marks such actions failed with the reason, so the agent can ask again. (One gate machine: with two,
one machine's startup would fail the other's live work.)
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from psycopg.types.json import Jsonb

from contract.keys import derive_key
from contract.models import Decision, MarkSold, StockNo, Unpublish
from gate.auth import require_owner, require_viewer
from gate.errors import GateError
from gate.pipeline import execute, many, one, raise_alert, to_result, write_audit
from gate.tokens import new_id

router = APIRouter()
log = logging.getLogger("gate.inbox")

MAX_PARALLEL_WORK = 2          # each executor holds a DB connection (pool max 5) while it deploys
_work_slots = asyncio.Semaphore(MAX_PARALLEL_WORK)
_running: set[asyncio.Task] = set()  # a reference, or Python may garbage-collect a running task

# A preview is agent-written HTML served from the GATE's address, next to the owner's login cookie.
# sandbox (no allow-scripts, no allow-forms) = no JavaScript and no form can run in it, so the page
# can't click "approve" or read anything. allow-same-origin only lets its own CSS/images load.
PREVIEW_HEADERS = {
    "Content-Security-Policy": "sandbox allow-same-origin; script-src 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}

ROW = ("select p.approval_id, p.attempt, p.decision, p.reason, p.created_at, p.decided_at, "
       "a.action_id, a.run_id, a.agent, a.action, a.status, a.payload, a.checks, a.result, a.verified "
       "from pitcrew.approvals p join pitcrew.actions a using (action_id) ")


def _view(r: dict) -> dict:
    """One inbox card: what is asked, what the checks said, what needs the owner's eyes."""
    p, checks = r["payload"], r["checks"] or []
    if r["action"] == "deploy_site":
        summary = {"build_id": p.get("build_id"), "preview": f"/approvals/{r['approval_id']}/preview/index.html"}
    elif r["action"] == "publish_post":
        summary = {k: p.get(k) for k in ("channel", "slot", "campaign", "text", "stock_nos")}
    elif r["action"] == "send_email":
        summary = {"kind": p.get("kind"), "subject": p.get("subject"), "text": p.get("body")}
    else:
        summary = {}
    look = [c for c in checks if not c.get("passed") or c.get("layer") == "injection" or c.get("quote")]
    return {
        "approval_id": r["approval_id"], "action_id": r["action_id"], "run_id": r["run_id"],
        "agent": r["agent"], "action": r["action"], "attempt": r["attempt"], "summary": summary,
        "checks": checks, "needs_a_look": look,
        "decision": r["decision"], "reason": r["reason"],
        "status": r["status"],                           # pending_approval → running ("deploying…") → done / failed
        "result": r["result"], "verified": r["verified"],
        "created_at": r["created_at"].isoformat(),
        "decided_at": r["decided_at"].isoformat() if r["decided_at"] else None,
    }


@router.get("/approvals")
async def list_approvals(request: Request, status: Literal["pending", "decided"] = "pending",
                         viewer: str = Depends(require_viewer)) -> list[dict]:
    async with request.app.state.pool.connection() as conn:
        if status == "pending":
            rows = await many(conn, ROW + "where p.decision is null order by p.created_at")
        else:
            rows = await many(conn, ROW + "where p.decision is not null order by p.decided_at desc limit 30")
    return [_view(r) for r in rows]


@router.get("/approvals/{approval_id}")
async def get_approval(approval_id: str, request: Request, viewer: str = Depends(require_viewer)) -> dict:
    async with request.app.state.pool.connection() as conn:
        row = await one(conn, ROW + "where p.approval_id = %s", (approval_id,))
    if row is None:
        raise GateError(404, "not_found", "no such approval")
    return _view(row)


@router.get("/approvals/{approval_id}/preview/{path:path}")
async def preview(approval_id: str, path: str, request: Request, viewer: str = Depends(require_viewer)) -> Response:
    async with request.app.state.pool.connection() as conn:
        row = await one(conn,
            "select b.bundle::jsonb -> 'files' -> %s as body from pitcrew.approvals p "
            "join pitcrew.actions a using (action_id) "
            "join pitcrew.site_bundles b on b.sha256 = a.payload->>'bundle_sha256' "
            "where p.approval_id = %s and a.action = 'deploy_site'", (path or "index.html", approval_id))
    if row is None or row["body"] is None:
        raise GateError(404, "not_found", "no such file in this deploy")
    kind = mimetypes.guess_type(path)[0] or "text/plain"
    return Response(row["body"], media_type=kind, headers=PREVIEW_HEADERS)


# ------------------------------------------------------------------ deciding


@router.post("/approvals/{approval_id}/decision")
async def decide(approval_id: str, body: Decision, request: Request,
                 owner: str = Depends(require_owner)) -> JSONResponse:
    trace_id = request.state.trace_id
    async with request.app.state.pool.connection() as conn:
        async with conn.transaction():
            appr = await one(conn, "select * from pitcrew.approvals where approval_id = %s for update", (approval_id,))
            if appr is None:
                raise GateError(404, "not_found", "no such approval")
            row = await one(conn, "select * from pitcrew.actions where action_id = %s for update", (appr["action_id"],))
            if appr["decision"] is not None:      # a double click: the first decision stands
                return JSONResponse(to_result(row, trace_id, repeated=True).model_dump(mode="json"))
            await conn.execute(
                "update pitcrew.approvals set decision = %s, reason = %s, user_id = %s, decided_at = now() "
                "where approval_id = %s", (body.decision, body.reason, owner, approval_id))
            if body.decision == "approve":        # saved in the SAME transaction as the decision
                row = await one(conn, "update pitcrew.actions set status = 'running' where action_id = %s "
                                      "returning *", (row["action_id"],))

        audit = dict(trace_id=trace_id, action=row["action"], action_id=row["action_id"],
                     payload=row["payload"], approver_id=owner, run_id=row["run_id"], agent=row["agent"])
        if body.decision == "reject":
            row = await one(conn,
                "update pitcrew.actions set status = 'refused', finished_at = now(), result = %s "
                "where action_id = %s returning *",
                (Jsonb({"rejected_by_owner": body.reason or "no reason given"}), row["action_id"]))
            await write_audit(conn, outcome="rejected", **audit)
            return JSONResponse(to_result(row, trace_id).model_dump(mode="json"))

    task = asyncio.create_task(_work(request.app, row, audit))
    _running.add(task)
    task.add_done_callback(_running.discard)
    return JSONResponse(to_result(row, trace_id).model_dump(mode="json"), status_code=202)


async def _work(app, row: dict, audit: dict) -> None:
    """The approved work, after the owner's click has already been answered."""
    async with _work_slots, app.state.pool.connection() as conn:
        try:
            row = await execute(conn, row, app.state.settings)
            await write_audit(conn, outcome=row["status"], verified=row["verified"], **audit)
        except Exception as exc:                  # a crash is a failure said out loud, never a silent "running"
            log.exception("executor crashed on %s", row["action_id"])
            error = f"executor crashed: {type(exc).__name__}: {exc}"[:300]
            await conn.execute(
                "update pitcrew.actions set status = 'failed', verified = false, finished_at = now(), "
                "result = %s where action_id = %s", (Jsonb({"error": error}), row["action_id"]))
            await write_audit(conn, outcome="failed", verified=False, **audit)
            await raise_alert(conn, "warning", "executor_crashed",
                              f"{row['action']} {row['action_id']} crashed after approval: read its audit row "
                              "and the gate log, then let the agent ask again.", audit["trace_id"])


async def fail_interrupted(pool) -> int:
    """At startup: work left 'running' by a previous gate process will never finish. Say so."""
    async with pool.connection() as conn:
        rows = await many(conn,
            "update pitcrew.actions set status = 'failed', verified = false, finished_at = now(), "
            "result = coalesce(result, '{}'::jsonb) || '{\"error\": \"the gate restarted while doing this; ask again\"}' "
            "where status = 'running' returning action_id")
    return len(rows)


async def claim_unpublish(conn, stock_no: str) -> dict:
    """The unpublish action row, marked running. One row per car, ever: a retry (heartbeat) or a
    second sale after an undo is attempt 2, 3, ... of the same row."""
    payload = Unpublish(action="unpublish", stock_no=stock_no, reason="sold")
    return await one(conn,
        "insert into pitcrew.actions (action_id, idempotency_key, agent, action, status, payload) "
        "values (%s, %s, 'gate', 'unpublish', 'running', %s) "
        "on conflict (idempotency_key) do update set status = 'running', attempt = pitcrew.actions.attempt + 1, "
        "result = null, verified = null, finished_at = null returning *",
        (new_id("act_"), derive_key(payload), Jsonb(payload.model_dump())))


@router.post("/cars/{stock_no}/sold", status_code=202)
async def mark_sold(stock_no: StockNo, body: MarkSold, request: Request,
                    owner: str = Depends(require_owner)) -> JSONResponse:
    """The dealer sold a car. Saved first; then the take-down runs in the background, like an approved action."""
    if body.confirm_stock_no != stock_no:
        raise GateError(400, "schema_invalid", "confirm_stock_no must equal the car in the address")
    trace_id = request.state.trace_id
    async with request.app.state.pool.connection() as conn:
        async with conn.transaction():
            car = await one(conn, "select status from pitcrew.cars where stock_no = %s for update", (stock_no,))
            if car is None:
                raise GateError(404, "not_found", f"no car {stock_no}")
            if car["status"] == "hold":  # a shopper is on Stripe's page right now: don't sell it under them
                raise GateError(409, "car_unavailable", f"{stock_no} is in a 30-minute checkout hold; try again after it ends")
            await conn.execute("update pitcrew.cars set status = 'sold', status_changed_at = now() "
                               "where stock_no = %s and status <> 'sold'", (stock_no,))
            await conn.execute("update pitcrew.orders set state = 'completed' "  # its buyer bought it
                               "where stock_no = %s and state = 'active'", (stock_no,))
            row = await claim_unpublish(conn, stock_no)
        audit = dict(trace_id=trace_id, action="unpublish", action_id=row["action_id"],
                     payload=row["payload"], approver_id=owner, agent="gate")
        await write_audit(conn, outcome="running", **audit)  # the owner's click, then the result
    task = asyncio.create_task(_work(request.app, row, audit))
    _running.add(task)
    task.add_done_callback(_running.discard)
    return JSONResponse({"stock_no": stock_no, "status": "sold", "action_id": row["action_id"],
                         "unpublish": "running"}, status_code=202)
