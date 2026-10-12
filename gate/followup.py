"""The buyer follow-up (Day 9, PRD E2): a paid order starts ONE small run in which only the
Marketer writes one email. DESIGN §2–3, §8.

    Stripe webhook → order saved ("created") → start_followup() in the background
        → runs row (kind follow_up, order_id; one per order, enforced by a unique index)
        → ONE token: the Marketer, allowed send_email only, 2 hours
        → crew POST /runs/{id}/start with the order's facts (no name, no email)
        → the Marketer asks the gate for send_email kind follow_up → honesty check → owner approves
        → gate/executors/email.py fills {first_name} from the order row and sends to the test inbox

Why in the background: Stripe waits for the webhook's answer and retries if it is slow. The
order is already saved; the email is a nice-to-have that must never delay or break the money path.
Why no name for the model: a model that never sees personal data can't leak it (DESIGN §8).
Why skip when the order's email isn't the test inbox: the executor would refuse to send it anyway
(test inbox only), so we don't pay a model to write an email nobody may receive.
"""

from __future__ import annotations

import asyncio
import logging

import httpx
from psycopg.rows import dict_row

from gate.tokens import issue_tokens, new_id, revoke_run

log = logging.getLogger("pitcrew.gate.followup")

FOLLOWUP_BUDGET_USD = 0.50     # one short email: a few cents; the cap is for a model stuck in a loop
FOLLOWUP_TOKEN_SECONDS = 7200  # 2 h (the most a pass may last): the Marketer waits while the owner decides
_tasks: set[asyncio.Task] = set()  # keep a reference, or a background task can vanish mid-way


def start_in_background(app, order_id: str, trace_id: str) -> None:
    task = asyncio.create_task(start_followup(app, order_id, trace_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def start_followup(app, order_id: str, trace_id: str) -> str:
    """Returns what happened, for the log and tests: started / skipped_* / already_started / crew_failed."""
    settings = app.state.settings
    async with app.state.pool.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "select o.order_id, o.reservation_no, o.stock_no, o.deposit_usd, o.email, "
                "c.year, c.make, c.model, c.trim from pitcrew.orders o join pitcrew.cars c using (stock_no) "
                "where o.order_id = %s", (order_id,))
            order = await cur.fetchone()
        if order is None:
            return "skipped_no_order"
        if not settings.test_inbox or (order["email"] or "").strip().lower() != settings.test_inbox:
            log.warning("no follow-up for %s: the order's email is not the test inbox", order_id)
            return "skipped_not_test_inbox"

        run_id = new_id("run_")
        async with conn.transaction():
            inserted = await (await conn.execute(
                "insert into pitcrew.runs (run_id, kind, order_id, budget_usd, trace_id, inventory_version) "
                "values (%s, 'follow_up', %s, %s, %s, %s) on conflict do nothing returning run_id",
                (run_id, order_id, FOLLOWUP_BUDGET_USD, trace_id, app.state.inventory_version))).fetchone()
            if inserted is None:  # a resent webhook, or a second gate: this order already has its run
                return "already_started"
            tokens = await issue_tokens(conn, settings.token_secret, run_id, FOLLOWUP_TOKEN_SECONDS,
                                        agents={"marketer": ["send_email"]})

        start = {"tokens": tokens, "trace_id": trace_id, "job": "follow_up", "order": {
            "order_id": order["order_id"], "reservation_no": order["reservation_no"],
            "stock_no": order["stock_no"], "deposit_usd": order["deposit_usd"],
            "car": f'{order["year"]} {order["make"]} {order["model"]} {order["trim"]}'.strip()}}
        try:
            async with httpx.AsyncClient(timeout=10) as crew:
                r = await crew.post(f"{settings.crew_url}/runs/{run_id}/start", json=start)
            if r.status_code != 202:
                raise RuntimeError(f"crew answered {r.status_code}: {r.text[:150]}")
        except (httpx.HTTPError, RuntimeError) as exc:
            reason = f"follow-up crew did not start: {type(exc).__name__}: {exc}"[:300]
            async with conn.transaction():
                await revoke_run(conn, run_id)
                await conn.execute("update pitcrew.runs set status = 'failed', failure_reason = %s, "
                                   "finished_at = now() where run_id = %s", (reason, run_id))
            await conn.execute(  # same shape as pipeline.raise_alert (pipeline isn't imported here)
                "insert into pitcrew.alerts (level, kind, todo, trace_id) values ('warning', 'followup_not_started', %s, %s) "
                "on conflict (kind) where resolved_at is null do update set count = pitcrew.alerts.count + 1, last_at = now()",
                (f"Order {order['reservation_no']} got no follow-up email: the crew did not start ({reason[:120]}). "
                 "The order itself is fine. Email the buyer yourself, or check the crew's /health.", trace_id))
            log.error("%s: %s", order_id, reason)
            return "crew_failed"
    log.warning("follow-up run %s started for %s", run_id, order_id)
    return "started"
