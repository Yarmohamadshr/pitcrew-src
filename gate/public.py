"""The gate's PUBLIC routes: the only part of PitCrew a stranger can reach (DESIGN §4, §8).

Day 3 builds the first one:
    GET /checkout/{session_id}/status   the confirmation page asks "did my reservation go through?"
Day 6 adds POST /checkout/{car} and POST /stripe/webhook.

A public route answers anyone who knows (or guesses) a session id, so it returns the least it
can: a status word and, once paid, the reservation number. Never the shopper's name or email,
never an amount. The response model (CheckoutStatus) has no field that COULD hold them, so even
a bug here can't leak them: the contract would refuse to build the response.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from contract.models import CheckoutStatus, StripeSessionId
from gate.errors import GateError

router = APIRouter()

ORDER_STATE_TO_STATUS = {"active": "reserved", "completed": "reserved",
                         "refunded": "expired", "expired": "expired"}


@router.get("/checkout/{session_id}/status")
async def checkout_status(session_id: StripeSessionId, request: Request) -> CheckoutStatus:
    async with request.app.state.pool.connection() as conn:
        # Select ONLY the columns we may show. Not "select *": what we never read, we can't leak.
        order = await (await conn.execute(
            "select state, reservation_no from pitcrew.orders where stripe_session_id = %s",
            (session_id,))).fetchone()
        if order:
            status = ORDER_STATE_TO_STATUS[order[0]]
            return CheckoutStatus(status=status, reservation_no=order[1] if status == "reserved" else None)

        hold = await (await conn.execute(
            "select state, expires_at > now() from pitcrew.holds where stripe_session_id = %s",
            (session_id,))).fetchone()
    if hold is None:
        raise GateError(404, "not_found", "no such checkout")
    state, still_open = hold
    # No order yet: still paying (pending) unless the 30-minute hold has run out.
    return CheckoutStatus(status="pending" if state == "active" and still_open else "expired")
