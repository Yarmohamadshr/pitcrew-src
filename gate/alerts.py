"""The owner's alerts (DESIGN §9): what needs a human, and closing one with a note.

An alert fires once per kind and then counts up (pipeline.raise_alert), so the list stays short.
Closing one is bookkeeping, never a fix: the gate auto-fixes only reversible things, and an alert
is the gate saying "a person should look". Closing needs a note saying why, and is audited.
After a close, the next repeat of that kind opens a NEW alert (the unique index only covers open ones).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from contract.models import ResolveAlert
from gate.auth import require_owner, require_viewer
from gate.errors import GateError
from gate.heartbeat import late
from gate.pipeline import many, one, write_audit

router = APIRouter()

COLUMNS = "alert_id, level, kind, todo, trace_id, count, first_at, last_at, resolved_at, resolution"


def _json(row: dict) -> dict:
    return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()}


@router.get("/alerts")
async def list_alerts(request: Request, include_closed: bool = False,
                      viewer: str = Depends(require_viewer)) -> list[dict]:
    """Open alerts, critical first, newest first. include_closed=true adds the last 50 closed ones."""
    async with request.app.state.pool.connection() as conn:
        await late(conn, request.app)  # the dead man's switch: opening the console checks it too (Day 9)
        rows = await many(conn,
            f"select {COLUMNS} from pitcrew.alerts where resolved_at is null "
            "order by (level = 'critical') desc, last_at desc")
        if include_closed:
            rows += await many(conn,
                f"select {COLUMNS} from pitcrew.alerts where resolved_at is not null "
                "order by resolved_at desc limit 50")
    return [_json(r) for r in rows]


@router.post("/alerts/{alert_id}/resolve")
async def resolve_alert(alert_id: int, body: ResolveAlert, request: Request,
                        owner: str = Depends(require_owner)) -> dict:
    async with request.app.state.pool.connection() as conn, conn.transaction():
        row = await one(conn, f"select {COLUMNS} from pitcrew.alerts where alert_id = %s for update", (alert_id,))
        if row is None:
            raise GateError(404, "not_found", "no such alert")
        if row["resolved_at"] is not None:        # a double click: the first close stands
            return {**_json(row), "repeated": True}
        row = await one(conn,
            "update pitcrew.alerts set resolved_at = now(), resolved_by = %s, resolution = %s "
            f"where alert_id = %s returning {COLUMNS}", (owner, body.note, alert_id))
        await write_audit(conn, trace_id=request.state.trace_id, action="resolve_alert", outcome="done",
                          agent="owner", approver_id=owner,
                          payload={"alert_id": alert_id, "kind": row["kind"], "count": row["count"], "note": body.note})
    return {**_json(row), "repeated": False}
