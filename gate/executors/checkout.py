"""checkout: ask Stripe (TEST mode) for a hosted checkout page for one car's deposit. DESIGN §4–5, SPEC §4.

The route POST /checkout/{stock_no} (gate/public.py) calls create_checkout_session() FIRST and
writes the hold row second. So this file never touches the database: it only talks to Stripe.

What we send, and why:
  amount      DEPOSIT_USD from config ($250). Never a number from the request (SPEC §3 rule 3).
  expires_at  30 minutes: the length of the hold. Stripe won't take less than 30.
  idempotency key = the hold id. If the network drops and the SDK retries, Stripe hands back
              the SAME session instead of making a second one.
  metadata    stock_no, hold_id, build_id, inventory_version, price_shown_usd. Stripe keeps these
              on the session and sends them back in the webhook, so an order can be traced to the
              exact page and price list the shopper saw (DESIGN §9 part 5, eval O5).

Stripe has 10 seconds (SPEC §8). If it fails, CheckoutFailed is raised and NO hold is written.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import stripe

HOLD_SECONDS = 30 * 60      # DESIGN §5: 30-minute checkout hold (also Stripe's minimum)
STRIPE_TIMEOUT_SECONDS = 10  # SPEC §8


class CheckoutFailed(Exception):
    """Stripe refused or didn't answer in time. The message is safe to log, never shown to a shopper."""


@dataclass(frozen=True)
class CheckoutSession:
    session_id: str          # cs_test_…: the key the order is saved under (one order per session)
    url: str                 # https://checkout.stripe.com/…: where the shopper's browser goes
    expires_at: datetime


def _client(api_key: str) -> stripe.StripeClient:
    if not api_key.startswith("sk_test_"):  # config already refuses this; a second lock costs nothing
        raise CheckoutFailed("refusing: not a test-mode key")
    return stripe.StripeClient(api_key, max_network_retries=2,
                               http_client=stripe.HTTPXClient(timeout=STRIPE_TIMEOUT_SECONDS))


async def create_checkout_session(*, car: dict, hold_id: str, build_id: str, inventory_version: str,
                                  price_shown_usd: int, api_key: str, deposit_usd: int,
                                  site_origin: str, probe: bool = False) -> CheckoutSession:
    """`car` is the cars row (stock_no, year, make, model, trim) read by the route, not by the shopper."""
    stock_no = car["stock_no"]
    title = f'{car["year"]} {car["make"]} {car["model"]} {car["trim"]}'
    params = {
        "mode": "payment",
        "line_items": [{
            "quantity": 1,
            "price_data": {
                "currency": "usd",
                "unit_amount": deposit_usd * 100,  # Stripe counts cents
                "product_data": {
                    "name": f"Refundable reservation deposit: {title}",
                    "description": f"Holds stock {stock_no} for you. The deposit is not the car's price.",
                },
            },
        }],
        "expires_at": int(time.time()) + HOLD_SECONDS,
        "success_url": f"{site_origin}/reserved.html?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{site_origin}/cars/{stock_no}.html",
        "metadata": {
            "stock_no": stock_no,
            "hold_id": hold_id,
            "build_id": build_id,
            "inventory_version": inventory_version,
            "price_shown_usd": str(price_shown_usd),  # Stripe metadata values are strings
            **({"probe": "1"} if probe else {}),       # enable_checkout's self-test: the webhook ignores it
        },
        "payment_intent_data": {"metadata": {"stock_no": stock_no, "hold_id": hold_id}},
    }
    client = _client(api_key)  # outside the try: its own refusal must keep its own message
    try:
        session = await client.v1.checkout.sessions.create_async(
            params=params, options={"idempotency_key": hold_id})
    except stripe.StripeError as e:
        raise CheckoutFailed(f"stripe refused the checkout: {type(e).__name__}: {e.user_message or e}") from e
    except Exception as e:  # timeout, DNS, connection reset
        raise CheckoutFailed(f"stripe unreachable: {type(e).__name__}") from e

    if session.livemode:  # belt and braces: a live session must never be handed to a shopper
        raise CheckoutFailed("refusing: Stripe returned a LIVE session")
    return CheckoutSession(session_id=session.id, url=session.url,
                           expires_at=datetime.fromtimestamp(session.expires_at, tz=timezone.utc))


async def expire_checkout_session(session_id: str, *, api_key: str) -> bool:
    """Close a session we made but couldn't keep (another shopper won the car a moment earlier).
    Returns False instead of raising: the session dies on its own after 30 minutes anyway."""
    try:
        await _client(api_key).v1.checkout.sessions.expire_async(session_id)
        return True
    except Exception:
        return False


async def probe_checkout(*, car: dict, api_key: str, deposit_usd: int, site_origin: str) -> tuple[bool, dict]:
    """enable_checkout's step 6 (verify): PROVE Stripe can make this dealer's checkout before we
    call checkout "on". Make a real test session for a real car, check it, close it at once.
    Returns (verified, evidence). Never raises: the gate writes whatever happened to the audit."""
    hold_id = "hld_probe_" + secrets.token_hex(6)  # only Stripe's idempotency key; no hold row is written
    try:
        session = await create_checkout_session(
            car=car, hold_id=hold_id, build_id="probe", inventory_version="probe", price_shown_usd=0,
            api_key=api_key, deposit_usd=deposit_usd, site_origin=site_origin, probe=True)
    except CheckoutFailed as e:
        return False, {"error": str(e)}
    client = _client(api_key)
    try:
        real = await client.v1.checkout.sessions.retrieve_async(session.session_id)
        ok = (real.livemode is False and real.status == "open" and real.amount_total == deposit_usd * 100
              and real.currency == "usd" and session.url.startswith("https://checkout.stripe.com/"))
        evidence = {"probe_session": session.session_id, "amount_total": real.amount_total,
                    "livemode": real.livemode, "status": real.status, "stock_no": car["stock_no"]}
    except Exception as e:
        ok, evidence = False, {"error": f"could not read the probe back from Stripe: {type(e).__name__}"}
    evidence["probe_closed"] = await expire_checkout_session(session.session_id, api_key=api_key)
    return ok, evidence
