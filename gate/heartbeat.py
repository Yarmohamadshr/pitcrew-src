"""The heartbeat: the gate's chores on a timer, and the dead man's switch that notices when they stop.
DESIGN §4, §9 part 4; SPEC §3 (heartbeat.py); eval O4.

Every BEAT_SECONDS (15 min), inside the gate process, one beat does these chores, each safe to
repeat and each one either undoable or only making things safer (DESIGN §9 "who fixes them"):

  1 holds        30-minute checkout holds that ran out (+ grace) → car available again
  2 reservations a paid hold older than 72 h, car not sold → car available, order 'expired', and a
                 WARNING alert: refund the $250 in Stripe. Money always goes to a human.
  3 sold cars    a sold car whose unpublish is not 'done' (failed, or the gate died mid-way) →
                 unpublish again. If it still fails: CRITICAL "sold car still advertised"
  4 lost runs    (Day 10, gate/resume.py) a real launch the crew no longer has (it crashed or restarted)
                 → resumed ONCE, finished steps skipped; lost again → 'failed' + WARNING alert
  5 stale runs   a run still 'running' 3 h after it started (or was resumed) can't act any more (tokens
                 last ≤ 2 h) → 'failed' with the reason, tokens revoked. Fixes the "76 runs stuck running" pile.
  6 write heartbeat.last_ran_at = now()

The dead man's switch: a job that stops doesn't fail, it goes quiet. So the CHECK lives outside
the beat: late() runs on every GET /ready and GET /alerts. If the last beat is more than
LATE_AFTER old (4 missed beats), it raises the CRITICAL alert 'heartbeat_missed' and /ready says
503, which the outside uptime monitor can see even if nobody opens the console.
(DESIGN said a nightly beat and 26 h; a beat every 15 min is free in-process and keeps
"sold → ads down ≤ 1 heartbeat run" tight, so the threshold shrank with it.)

One gate machine (Fly, --ha=false). A Postgres advisory lock still stops two beats overlapping,
e.g. the timer's and an owner's POST /heartbeat/run.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta

from fastapi import APIRouter, Depends, Request

from gate.auth import require_owner
from gate.inbox import _work, claim_unpublish
from gate.pipeline import many, one, raise_alert
from gate.public import GRACE
from gate.resume import lost_runs
from gate.telemetry import current_trace_id, tracer
from gate.tokens import revoke_run

log = logging.getLogger("pitcrew.gate.heartbeat")
router = APIRouter()

BEAT_SECONDS = 15 * 60
LATE_AFTER = timedelta(hours=1)          # 4 missed beats
RESERVATION_HOURS = 72                    # the brief: the deposit holds the car for 72 hours
STALE_RUN_HOURS = 3                       # tokens last at most 2 h, so a run this old can't act
BEAT_LOCK = 72_009                        # pg advisory lock id (deploys use another)
NAME = "gate"


async def beat(app) -> dict:
    """One beat, as one trace in Phoenix. Returns what it did (logged, and POST /heartbeat/run's answer)."""
    with tracer.start_as_current_span("heartbeat.beat"):
        return await _beat(app, current_trace_id())


async def _beat(app, trace_id: str) -> dict:
    done: dict = {"trace_id": trace_id}
    async with app.state.pool.connection() as conn:
        got = await one(conn, "select pg_try_advisory_lock(%s) as ok", (BEAT_LOCK,))
        if not got["ok"]:
            return {"skipped": "another beat is running"}
        try:
            # 1 checkout holds past 30 min + grace
            async with conn.transaction():
                freed = await many(conn,
                    "update pitcrew.holds set state = 'expired' where state = 'active' "
                    f"and expires_at < now() - interval '{GRACE}' returning stock_no")
                for r in freed:
                    await conn.execute("update pitcrew.cars set status = 'available', status_changed_at = now() "
                                       "where stock_no = %s and status = 'hold'", (r["stock_no"],))
            done["holds_expired"] = [r["stock_no"] for r in freed]

            # 2 reservations past 72 h, car not sold
            async with conn.transaction():
                old = await many(conn,
                    "update pitcrew.orders o set state = 'expired' from pitcrew.cars c "
                    "where o.stock_no = c.stock_no and o.state = 'active' and o.kind = 'reservation' "
                    f"and c.status = 'reserved' and o.created_at < now() - interval '{RESERVATION_HOURS} hours' "
                    "returning o.stock_no, o.reservation_no")
                for r in old:
                    await conn.execute("update pitcrew.cars set status = 'available', status_changed_at = now() "
                                       "where stock_no = %s and status = 'reserved'", (r["stock_no"],))
            for r in old:
                await raise_alert(conn, "warning", "refund_due",
                                  f"Reservation {r['reservation_no']} ({r['stock_no']}) passed 72 hours without a sale; "
                                  "the car is available again. Refund the $250 deposit in the Stripe test dashboard.",
                                  trace_id)
            done["reservations_expired"] = [r["reservation_no"] for r in old]

            # 3 sold cars whose take-down isn't done
            behind = await many(conn,
                "select c.stock_no from pitcrew.cars c left join pitcrew.actions a "
                "on a.idempotency_key = 'copper-mile:unpublish:' || lower(c.stock_no) "
                "where c.status = 'sold' and (a.status is null or a.status not in ('done', 'running'))")
            retried = []
            for r in behind:
                row = await claim_unpublish(conn, r["stock_no"])
                audit = dict(trace_id=trace_id, action="unpublish", action_id=row["action_id"],
                             payload=row["payload"], agent="heartbeat")
                await _work(app, row, audit)                     # waits: one deploy at a time anyway
                after = await one(conn, "select status from pitcrew.actions where action_id = %s", (row["action_id"],))
                retried.append(f"{r['stock_no']}: {after['status']}")
                if after["status"] != "done":
                    await raise_alert(conn, "critical", "sold_car_still_advertised",
                                      f"{r['stock_no']} is sold but taking it off the site failed again "
                                      f"(action {row['action_id']}). Read its result; deploy the site by hand if needed.",
                                      trace_id)
            done["unpublish_retried"] = retried

            # 4 launches the crew lost → resume once (its own connections; the crew call can take seconds)
            done |= await lost_runs(app, trace_id)

            # 5 stale runs
            stale = await many(conn,
                "select run_id from pitcrew.runs where status in ('running', 'paused') "
                f"and coalesce(resumed_at, started_at) < now() - interval '{STALE_RUN_HOURS} hours'")
            for r in stale:
                async with conn.transaction():
                    await revoke_run(conn, r["run_id"])
                    await conn.execute(
                        "update pitcrew.runs set status = 'failed', finished_at = now(), failure_reason = "
                        f"'stale: still running {STALE_RUN_HOURS} h after it started (tokens expired); closed by the heartbeat' "
                        "where run_id = %s and status in ('running', 'paused')", (r["run_id"],))
            done["stale_runs_closed"] = len(stale)

            # 6 proof of life
            await conn.execute("insert into pitcrew.heartbeat (name, last_ran_at) values (%s, now()) "
                               "on conflict (name) do update set last_ran_at = now()", (NAME,))
        finally:
            await conn.execute("select pg_advisory_unlock(%s)", (BEAT_LOCK,))
    return done


async def loop(app) -> None:
    """Started by the gate's lifespan. A crash in one beat is logged and the next beat still comes;
    if the loop itself dies, late() notices within LATE_AFTER."""
    while True:
        try:
            did = await beat(app)
            if any(did.get(k) for k in ("holds_expired", "reservations_expired", "unpublish_retried", "runs_resumed", "runs_lost_twice", "stale_runs_closed")):
                log.warning("heartbeat: %s", did)
        except Exception:
            log.exception("heartbeat beat crashed")
        await asyncio.sleep(BEAT_SECONDS)


async def late(conn, app) -> str:
    """The dead man's switch. 'ok', or 'late: …' plus a critical alert. Called OUTSIDE the beat."""
    row = await one(conn, "select last_ran_at, now() - last_ran_at as age from pitcrew.heartbeat where name = %s", (NAME,))
    if row is not None and row["age"] <= LATE_AFTER:
        return "ok"
    if row is None and time.monotonic() - app.state.started < 300:
        return "starting"  # a brand-new database: the first beat is seconds away
    why = "never ran" if row is None else f"last ran {row['age'].total_seconds() / 3600:.1f} h ago"
    await raise_alert(conn, "critical", "heartbeat_missed",
                      f"The gate's heartbeat {why}: holds, 72-hour reservations, sold-car take-downs and stale runs "
                      "are not being handled. Check the gate log for 'heartbeat'; restart the gate, or POST /heartbeat/run.",
                      current_trace_id())
    return f"late: {why}"


@router.post("/heartbeat/run")
async def run_now(request: Request, owner: str = Depends(require_owner)) -> dict:
    """The owner (or the eval) runs one beat now instead of waiting up to 15 minutes."""
    return await beat(request.app)
