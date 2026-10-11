"""The gate's PUBLIC routes: the only part of PitCrew a stranger can reach (DESIGN §4, §8).

Day 3 built the first one:
    GET /checkout/{session_id}/status   the confirmation page asks "did my reservation go through?"
Day 6 adds:
    POST /checkout/{stock_no}           "hold this car": a 30-minute hold + a Stripe test checkout page
    POST /stripe/webhook                (step 5) Stripe says "paid" → one order

A public route answers anyone who knows (or guesses) a session id, so it returns the least it
can: a status word and, once paid, the reservation number. Never the shopper's name or email,
never an amount. The response model (CheckoutStatus) has no field that COULD hold them, so even
a bug here can't leak them: the contract would refuse to build the response.
"""

from __future__ import annotations

import secrets

import psycopg
from fastapi import APIRouter, Depends, Request, Response

from contract.models import CheckoutRequest, CheckoutResponse, CheckoutStatus, StockNo, StripeSessionId
from gate.errors import GateError
from gate.guards import client_ip, rate_limit, verify_turnstile
from gate.executors.checkout import CheckoutFailed, create_checkout_session, expire_checkout_session
from gate.tokens import new_id

router = APIRouter()

ORDER_STATE_TO_STATUS = {"active": "reserved", "completed": "reserved",
                         "refunded": "expired", "expired": "expired"}


@router.get("/checkout/{session_id}/status", dependencies=[Depends(rate_limit("status", 30))])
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


# ------------------------------------------------------------------ POST /checkout/{stock_no}
# Order of work (SPEC §4): checks → Stripe session FIRST → hold row SECOND, in one transaction.
# Why Stripe first: if Stripe fails, nothing was written, so no car sits "on hold" for nobody.
# If the hold then loses a race (another shopper, a split second earlier), we expire the
# Stripe page we just made, so it can't be paid.
#
# The DATABASE is the referee, not this code: two requests can both pass the "is it available?"
# read at the same moment. Only one can flip cars.status available → hold, and the partial
# unique index one_active_hold_per_car refuses a second active hold even if code had a bug.

VISITOR_COOKIE = "pc_vid"


async def checkout_enabled(conn) -> bool:
    """The Ops agent asked for checkout and the owner approved it (audit says done). DESIGN §4."""
    row = await (await conn.execute(
        "select 1 from pitcrew.audit where action = 'enable_checkout' and outcome = 'done' limit 1")).fetchone()
    return row is not None


async def release_expired_holds(conn, stock_no: str) -> None:
    """A hold whose 30 minutes ran out frees its car, the next time anyone asks for it.
    (The Stripe "expired" webhook and the Day 9 sweeper do the same; this makes it self-healing.)"""
    async with conn.transaction():
        freed = await (await conn.execute(
            "update pitcrew.holds set state = 'expired' "
            "where stock_no = %s and state = 'active' and expires_at < now() returning hold_id",
            (stock_no,))).fetchall()
        if freed:
            await conn.execute(
                "update pitcrew.cars set status = 'available', status_changed_at = now() "
                "where stock_no = %s and status = 'hold'", (stock_no,))


@router.post("/checkout/{stock_no}", status_code=200, dependencies=[Depends(rate_limit("checkout", 5))])
async def start_checkout(stock_no: StockNo, body: CheckoutRequest, request: Request,
                         response: Response) -> CheckoutResponse:
    settings = request.app.state.settings
    if not settings.checkout_ready:
        raise GateError(503, "checkout_disabled", "checkout is not configured")

    # (The rate limit already ran, as a dependency, before this function.) Then the bot check:
    await verify_turnstile(body.turnstile_token, secret=settings.turnstile_secret, ip=client_ip(request))

    # The visitor cookie: who is holding. Not a login, just "the same browser".
    visitor_id = request.cookies.get(VISITOR_COOKIE) or ""
    if not (visitor_id.startswith("vis_") and len(visitor_id) == 28):
        visitor_id = "vis_" + secrets.token_hex(12)

    pool = request.app.state.pool
    async with pool.connection() as conn:
        if not await checkout_enabled(conn):
            raise GateError(503, "checkout_disabled", "checkout has not been approved yet")
        await release_expired_holds(conn, stock_no)
        car = await (await conn.execute(
            "select stock_no, year, make, model, trim, status, inventory_version "
            "from pitcrew.cars where stock_no = %s", (stock_no,))).fetchone()
        if car is None:
            raise GateError(404, "not_found", "no such car")
        car = dict(zip(("stock_no", "year", "make", "model", "trim", "status", "inventory_version"), car))
        if car["status"] != "available":
            raise GateError(409, "car_unavailable", "this car is no longer available")
        if await (await conn.execute(
                "select 1 from pitcrew.holds where visitor_id = %s and state = 'active' and expires_at > now()",
                (visitor_id,))).fetchone():
            raise GateError(409, "car_unavailable", "you already have a car on hold")
        if not await (await conn.execute(
                "select 1 from pitcrew.site_bundles where build_id = %s limit 1", (body.build_id,))).fetchone():
            raise GateError(400, "schema_invalid", "unknown build_id")

    # ---- Stripe first (no database connection held while we wait on the network)
    hold_id = new_id("hld_")
    try:
        session = await create_checkout_session(
            car=car, hold_id=hold_id, build_id=body.build_id, inventory_version=car["inventory_version"],
            price_shown_usd=body.price_shown_usd, api_key=settings.stripe_secret_key,
            deposit_usd=settings.deposit_usd, site_origin=settings.site_origin)
    except CheckoutFailed as e:
        raise GateError(502, "upstream_failed", "payment provider unavailable, no hold was made") from e

    # ---- then the hold, all or nothing
    lost_race = None
    try:
        async with pool.connection() as conn, conn.transaction():
            flipped = await conn.execute(
                "update pitcrew.cars set status = 'hold', status_changed_at = now() "
                "where stock_no = %s and status = 'available'", (stock_no,))
            if flipped.rowcount != 1:
                raise _LostRace("this car is no longer available")
            await conn.execute(
                "insert into pitcrew.holds (hold_id, stock_no, stripe_session_id, visitor_id, build_id, expires_at) "
                "values (%s, %s, %s, %s, %s, %s)",
                (hold_id, stock_no, session.session_id, visitor_id, body.build_id, session.expires_at))
    except _LostRace as e:
        lost_race = str(e)
    except psycopg.errors.UniqueViolation as e:
        lost_race = ("you already have a car on hold" if "per_visitor" in str(e.diag.constraint_name)
                     else "this car is no longer available")
    if lost_race:
        await expire_checkout_session(session.session_id, api_key=settings.stripe_secret_key)
        raise GateError(409, "car_unavailable", lost_race)

    response.set_cookie(VISITOR_COOKIE, visitor_id, max_age=60 * 60 * 24 * 30,
                        httponly=True, secure=True, samesite="none")  # the site and the gate are different origins
    return CheckoutResponse(checkout_url=session.url, expires_at=session.expires_at)


class _LostRace(Exception):
    """Raised inside the transaction so it rolls back; turned into a 409 outside it."""
