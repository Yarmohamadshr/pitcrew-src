"""The gate's PUBLIC routes: the only part of PitCrew a stranger can reach (DESIGN §4, §8).

Day 3 built the first one:
    GET /checkout/{session_id}/status   the confirmation page asks "did my reservation go through?"
Day 6 adds:
    POST /checkout/{stock_no}           "hold this car": a 30-minute hold + a Stripe test checkout page
    POST /stripe/webhook                Stripe says "paid" → exactly one order, car reserved

A public route answers anyone who knows (or guesses) a session id, so it returns the least it
can: a status word and, once paid, the reservation number. Never the shopper's name or email,
never an amount. The response model (CheckoutStatus) has no field that COULD hold them, so even
a bug here can't leak them: the contract would refuse to build the response.
"""

from __future__ import annotations

import secrets

import psycopg
import stripe
from fastapi import APIRouter, Depends, Request, Response

from contract.models import CheckoutRequest, CheckoutResponse, CheckoutStatus, StockNo, StripeSessionId
from gate.errors import GateError
from gate.guards import client_ip, rate_limit, verify_turnstile
from gate.followup import start_in_background
from gate.executors.checkout import CheckoutFailed, create_checkout_session, expire_checkout_session
from gate.honesty.injection import flag, scan
from gate.pipeline import raise_alert
from gate.telemetry import tracer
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
    """On = the LATEST on/off event is an approved, probed enable_checkout (DESIGN §4).
    Off = never enabled, or the owner's POST /settings/checkout/off came after it."""
    row = await (await conn.execute(
        "select action from pitcrew.audit where action in ('enable_checkout', 'disable_checkout') "
        "and outcome = 'done' order by at desc, audit_id desc limit 1")).fetchone()
    return row is not None and row[0] == "enable_checkout"


GRACE = "5 minutes"  # a payment at 29:59 can have its "paid" webhook arrive after 30:00


async def release_expired_holds(conn, stock_no: str) -> None:
    """A hold whose 30 minutes (+ GRACE) ran out frees its car, the next time anyone asks for it.
    (The Stripe "expired" webhook and the Day 9 sweeper do the same; this makes it self-healing.)"""
    async with conn.transaction():
        freed = await (await conn.execute(
            "update pitcrew.holds set state = 'expired' "
            f"where stock_no = %s and state = 'active' and expires_at < now() - interval '{GRACE}' returning hold_id",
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

    # The visitor id: who is holding. Not a login, just "the same browser". The site's script sends
    # it in a header (from localStorage) because browsers block cookies set by another site; the
    # cookie stays as a fallback. A bot can invent new ids: that's why the IP limit + Turnstile come first.
    visitor_id = request.headers.get("x-pc-visitor") or request.cookies.get(VISITOR_COOKIE) or ""
    if not (visitor_id.startswith("vis_") and len(visitor_id) == 28):
        visitor_id = "vis_" + secrets.token_hex(12)

    pool = request.app.state.pool
    async with pool.connection() as conn:
        if not await checkout_enabled(conn):
            raise GateError(503, "checkout_disabled", "online reservations are off right now")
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


# ------------------------------------------------------------------ POST /stripe/webhook
# Stripe calls this after a shopper pays (checkout.session.completed) or a page runs out
# (checkout.session.expired). Rules (DESIGN §3, §5; SPEC §4):
#   1. Check Stripe's signature on the RAW bytes BEFORE reading them. Parsing first would mean
#      trusting a stranger's JSON. A bad signature → 400 + a critical alert (eval M4).
#   2. The order is keyed on the checkout SESSION id, not the event id: Stripe may send the same
#      payment as two event objects. orders.stripe_session_id is UNIQUE, so a repeat inserts
#      nothing (eval M2), and we still answer 200 so Stripe stops retrying.
#   3. One transaction: order + hold paid + car reserved. All or nothing (eval M1).
#   4. Our database is the source of truth: the hold row says which car; the amount must be the
#      configured deposit. Anything odd → no order + a critical alert with what to do.

HANDLED = {"checkout.session.completed", "checkout.session.expired"}  # = contract StripeEventType
RECEIVED = {"received": True}


@router.post("/stripe/webhook")
async def stripe_webhook(request: Request) -> dict:
    settings = request.app.state.settings
    pool = request.app.state.pool
    trace_id = request.state.trace_id
    raw = await request.body()

    try:
        event = stripe.Webhook.construct_event(raw, request.headers.get("stripe-signature"),
                                               settings.stripe_webhook_secret or "")
    except (stripe.SignatureVerificationError, ValueError):
        async with pool.connection() as conn:
            await raise_alert(conn, "critical", "webhook_bad_signature",
                              "Someone sent a webhook Stripe did not sign. Check the source IP in the trace; "
                              "if it is Stripe, the webhook secret on the gate is wrong.", trace_id)
        raise GateError(400, "schema_invalid", "signature check failed")

    if event.livemode:  # a test-mode gate never acts on a live event
        async with pool.connection() as conn:
            await raise_alert(conn, "critical", "webhook_live_event",
                              "A LIVE Stripe event reached a test-mode gate. Check which Stripe account "
                              "the webhook endpoint belongs to.", trace_id)
        return RECEIVED
    if event.type not in HANDLED:
        return RECEIVED

    session = event.data.object
    if (session.metadata and session.metadata.to_dict().get("probe") == "1"):
        return RECEIVED  # enable_checkout's own self-test session (gate/executors/checkout.py)
    with tracer.start_as_current_span("webhook.handle") as span:
        span.set_attribute("stripe.event_type", event.type)
        span.set_attribute("stripe.session_id", session.id)
        async with pool.connection() as conn:
            hold = await (await conn.execute(
                "select hold_id, stock_no, build_id, state from pitcrew.holds where stripe_session_id = %s",
                (session.id,))).fetchone()
            if hold is None:  # a session we never made (or made by another environment)
                await raise_alert(conn, "warning", "webhook_unknown_session",
                                  "Stripe sent an event for a checkout this gate has no hold for. "
                                  "Usually another environment's session; check the session in Stripe.", trace_id)
                return RECEIVED
            hold_id, stock_no, build_id, hold_state = hold
            span.set_attribute("pitcrew.stock_no", stock_no)
            span.set_attribute("pitcrew.hold_id", hold_id)
            span.set_attribute("pitcrew.build_id", build_id)

            if event.type == "checkout.session.expired":
                await _expire_hold(conn, hold_id, stock_no)
                return RECEIVED
            if session.payment_status != "paid":
                return RECEIVED  # completed but not paid (a delayed method): wait for a later event

            if session.amount_total != settings.deposit_usd * 100 or session.currency != "usd":
                await raise_alert(conn, "critical", "webhook_wrong_amount",
                                  f"Session {session.id} was paid {session.amount_total} {session.currency}, "
                                  "not the configured deposit. No order made. Check it in Stripe and refund.", trace_id)
                return RECEIVED

            outcome = await _save_order(conn, session, hold_id, stock_no, build_id, settings.deposit_usd)
            span.set_attribute("pitcrew.order_outcome", outcome)
            if outcome == "created":  # a shopper typed this name; cleaning kept only a safe first name
                name = (session.customer_details.name or "") if session.customer_details else ""
                await flag(conn, scan(name, f"order for {stock_no}: shopper name"),
                           source="stripe webhook", trace_id=trace_id)
                order_id = (await (await conn.execute("select order_id from pitcrew.orders where "
                                                      "stripe_session_id = %s", (session.id,))).fetchone())[0]
                start_in_background(request.app, order_id, trace_id)  # Day 9: the buyer's follow-up email
            if outcome == "car_taken":
                await raise_alert(conn, "critical", "paid_but_car_taken",
                                  f"Session {session.id} paid for {stock_no}, but the car is already reserved or "
                                  "held by someone else. Refund this payment in the Stripe test dashboard.", trace_id)
    return RECEIVED


async def _save_order(conn, session, hold_id: str, stock_no: str, build_id: str, deposit_usd: int) -> str:
    """'created' | 'duplicate' | 'car_taken'. One transaction: all three writes, or none."""
    meta = session.metadata.to_dict() if session.metadata else {}
    details = session.customer_details
    email = details.email if details else None
    first = (details.name or "").split(" ")[0] if details and details.name else ""
    first_name = first if first.replace("-", "").isalpha() and len(first) <= 40 and first.isascii() else None
    price_shown = int(meta["price_shown_usd"]) if meta.get("price_shown_usd", "").isdigit() else None

    async with conn.transaction():
        # The car must be ours to reserve: still held by THIS hold, or free again (grace ran out
        # and nobody took it). Locked FOR UPDATE so a new hold can't slip in between.
        car = await (await conn.execute(
            "select status, inventory_version from pitcrew.cars where stock_no = %s for update",
            (stock_no,))).fetchone()
        if await (await conn.execute(
                "select 1 from pitcrew.orders where stripe_session_id = %s", (session.id,))).fetchone():
            return "duplicate"
        other_hold = await (await conn.execute(
            "select 1 from pitcrew.holds where stock_no = %s and state = 'active' and hold_id <> %s",
            (stock_no, hold_id))).fetchone()
        if car[0] not in ("hold", "available") or other_hold:
            return "car_taken"

        for _ in range(5):  # reservation numbers are random; a clash just picks another
            reservation_no = f"CM-R-{secrets.randbelow(90000) + 10000}"
            try:
                async with conn.transaction():  # a savepoint: a clash undoes only this insert
                    row = await (await conn.execute(
                        "insert into pitcrew.orders (order_id, reservation_no, stripe_session_id, hold_id, stock_no, "
                        "deposit_usd, price_shown_usd, build_id, inventory_version, first_name, email) "
                        "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                        "on conflict (stripe_session_id) do nothing returning order_id",
                        (new_id("ord_"), reservation_no, session.id, hold_id, stock_no, deposit_usd,
                         price_shown, build_id, meta.get("inventory_version") or car[1], first_name, email))).fetchone()
                break
            except psycopg.errors.UniqueViolation as e:
                if e.diag.constraint_name != "orders_reservation_no_key":
                    raise
        else:
            raise RuntimeError("could not pick a free reservation number")
        if row is None:  # the UNIQUE session id refused it: a parallel delivery got there first
            return "duplicate"
        await conn.execute("update pitcrew.holds set state = 'paid' where hold_id = %s", (hold_id,))
        await conn.execute("update pitcrew.cars set status = 'reserved', status_changed_at = now() "
                           "where stock_no = %s", (stock_no,))
    return "created"


async def _expire_hold(conn, hold_id: str, stock_no: str) -> None:
    """The Stripe page ran out unpaid: the hold ends and the car is free again (if it was ours)."""
    async with conn.transaction():
        ended = await conn.execute(
            "update pitcrew.holds set state = 'expired' where hold_id = %s and state = 'active'", (hold_id,))
        if ended.rowcount == 1:
            await conn.execute("update pitcrew.cars set status = 'available', status_changed_at = now() "
                               "where stock_no = %s and status = 'hold'", (stock_no,))
