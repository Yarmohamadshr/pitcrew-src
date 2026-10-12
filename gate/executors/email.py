"""send_email: send ONE approved email through Resend, to the test inbox only. DESIGN §3–5, SPEC §4.

Who it goes to is never in the request (SPEC §3 rule 3):
  launch     → TEST_INBOX from config
  follow_up  → the orders row's email, and only if it IS the test inbox (DESIGN §3: "send_email
               only accepts the test inbox address"). Any other address → failed, nothing sent.
Resend adds a second lock: from onboarding@resend.dev (no domain of our own) it only delivers to
the address the Resend account was opened with.

An email can't be unsent, so the rule here is "a missing email beats a double email" (DESIGN §5):
  1. save the email as 'sending' BEFORE calling Resend (autocommit: it is on disk at once)
  2. call Resend with Idempotency-Key = our key (Resend keeps it 24 h: a retry gets the same email)
  3. answer        → 'sent' + Resend's id;   then verify: GET the email back and check who it went to
                     (sending-only key: the read is refused, so Resend's accepted id is the proof)
     clear "no"    → delete the row: nothing was sent, the agent may ask again
     no answer     → 'unknown' + CRITICAL alert: maybe sent, maybe not. A human checks the inbox.
A row already 'sending'/'unknown' is NEVER sent again by code, and mark_interrupted() turns any
'sending' left by a crashed gate into 'unknown' at startup.

Resend has 15 seconds (SPEC §8).
"""

from __future__ import annotations

import httpx
from psycopg import AsyncConnection
from psycopg.rows import dict_row

RESEND_API = "https://api.resend.com"
EMAIL_TIMEOUT_SECONDS = 15  # SPEC §8

# Errors that happen BEFORE a byte reaches Resend: we know for sure nothing was sent.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout)


async def one(conn: AsyncConnection, sql: str, params: tuple = ()) -> dict | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return await cur.fetchone()


async def _alert_unknown(conn: AsyncConnection, key: str, why: str, trace_id: str | None = None) -> None:
    """Same row shape as pipeline.raise_alert (not imported: pipeline imports this file)."""
    await conn.execute(
        "insert into pitcrew.alerts (level, kind, todo, trace_id) values ('critical', 'email_unknown', %s, %s) "
        "on conflict (kind) where resolved_at is null "
        "do update set count = pitcrew.alerts.count + 1, last_at = now()",
        (f"email {key} may or may not have been sent ({why}). Check the test inbox; it will NOT be "
         "sent again automatically.", trace_id))


async def recipient(conn: AsyncConnection, payload: dict, settings) -> tuple[str | None, str | None]:
    """(address, None) or (None, why not). The address comes from config or the database, never the agent."""
    inbox = (settings.test_inbox or "").strip().lower()
    if not inbox:
        return None, "TEST_INBOX is not configured on the gate"
    if payload["kind"] == "launch":
        return inbox, None
    order = await one(conn, "select email from pitcrew.orders where order_id = %s", (payload["order_id"],))
    if order is None:
        return None, f"no order {payload['order_id']}"
    if (order["email"] or "").strip().lower() != inbox:
        return None, "the order's email is not the test inbox: PitCrew only emails the test inbox"
    return inbox, None


async def personal(conn: AsyncConnection, payload: dict) -> str:
    """Follow-ups: the Marketer wrote "{first_name}" without ever seeing the name; code fills it in
    here, from the order row (already cleaned to letters/hyphens at the webhook). No name → "there"."""
    if payload["kind"] != "follow_up":
        return payload["body"]
    order = await one(conn, "select first_name from pitcrew.orders where order_id = %s", (payload["order_id"],))
    return payload["body"].replace("{first_name}", (order or {}).get("first_name") or "there")


async def _verify(client: httpx.AsyncClient, provider_id: str, to: str) -> tuple[bool, dict]:
    """Step 6: ask Resend for the email back. 'Done' only if Resend has it, addressed to the inbox.

    Our key has SENDING access only (learner's choice, Day 9: a leaked key can send to the test
    inbox and nothing else), so Resend answers 401/403 to a read. Then the proof is Resend's own
    accepted id, and the result says plainly that delivery itself is not confirmed."""
    try:
        r = await client.get(f"/emails/{provider_id}")
    except httpx.HTTPError as exc:
        return False, {"verify_error": type(exc).__name__}
    if r.status_code in (401, 403):
        return True, {"verified_by": "resend accepted id",
                      "delivery": "not confirmed (sending-only key can't read emails back)"}
    if r.status_code != 200:
        return False, {"verify_error": f"Resend answered {r.status_code}"}
    got = r.json()
    ok = to in [a.lower() for a in (got.get("to") or [])]
    return ok, {"provider_status": got.get("last_event")}


async def send_email(conn: AsyncConnection, row: dict, settings,
                     transport: httpx.AsyncBaseTransport | None = None) -> tuple[str, dict, bool]:
    """`transport` is only for tests (a fake Resend); the gate always passes None."""
    if not settings.email_api_key:
        return "failed", {"error": "EMAIL_API_KEY is not configured on the gate"}, False
    payload, key = row["payload"], row["idempotency_key"]
    to, why = await recipient(conn, payload, settings)
    if to is None:
        return "failed", {"error": why}, False

    client = httpx.AsyncClient(base_url=RESEND_API, timeout=EMAIL_TIMEOUT_SECONDS, transport=transport,
                               headers={"Authorization": f"Bearer {settings.email_api_key}"})
    async with client:
        # 1. 'sending' BEFORE the call. If the row already exists, this email was tried before.
        mine = await one(conn,
            "insert into pitcrew.emails (idempotency_key, kind, order_id, state) values (%s, %s, %s, 'sending') "
            "on conflict (idempotency_key) do nothing returning idempotency_key",
            (key, payload["kind"], payload.get("order_id")))
        if mine is None:
            seen = await one(conn, "select state, provider_id from pitcrew.emails where idempotency_key = %s", (key,))
            if seen["state"] == "sent":  # already sent: never again, just check it once more
                ok, evidence = await _verify(client, seen["provider_id"], to)
                return ("done" if ok else "failed"), {"provider_id": seen["provider_id"], "to": "test inbox",
                                                       "already_sent": True, **evidence}, ok
            return "failed", {"error": f"this email is '{seen['state']}': it may have gone out, so it is "
                                       "never sent again by code. A human checks the inbox (alert email_unknown)."}, False

        # 2. the one call that can't be undone
        body = {"from": settings.email_from, "to": [to], "subject": payload["subject"],
                "text": await personal(conn, payload)}
        try:
            r = await client.post("/emails", json=body, headers={"Idempotency-Key": key})
        except NOT_SENT as exc:
            await conn.execute("delete from pitcrew.emails where idempotency_key = %s", (key,))
            return "failed", {"error": f"could not reach Resend ({type(exc).__name__}); nothing was sent"}, False
        except httpx.HTTPError as exc:  # sent, then no answer: we can't know
            await conn.execute("update pitcrew.emails set state = 'unknown', updated_at = now() "
                               "where idempotency_key = %s", (key,))
            await _alert_unknown(conn, key, type(exc).__name__, row["run_id"])
            return "failed", {"error": f"no answer from Resend ({type(exc).__name__}): marked unknown, never resent"}, False

        # 3. a clear answer
        if r.status_code in (200, 201) and r.json().get("id"):
            provider_id = r.json()["id"]
            await conn.execute("update pitcrew.emails set state = 'sent', provider_id = %s, updated_at = now() "
                               "where idempotency_key = %s", (provider_id, key))
            ok, evidence = await _verify(client, provider_id, to)
            return ("done" if ok else "failed"), {"provider_id": provider_id, "to": "test inbox", **evidence}, ok
        if 400 <= r.status_code < 500 and r.status_code != 409:  # Resend said no: nothing was sent
            await conn.execute("delete from pitcrew.emails where idempotency_key = %s", (key,))
            message = (r.json().get("message") if "json" in r.headers.get("content-type", "") else r.text) or ""
            return "failed", {"error": f"Resend refused ({r.status_code}): {message[:200]}"}, False
        # 5xx or 409 (same key, different body): the email may exist
        await conn.execute("update pitcrew.emails set state = 'unknown', updated_at = now() "
                           "where idempotency_key = %s", (key,))
        await _alert_unknown(conn, key, f"Resend answered {r.status_code}", row["run_id"])
        return "failed", {"error": f"Resend answered {r.status_code}: marked unknown, never resent"}, False


async def mark_interrupted(conn: AsyncConnection) -> int:
    """At startup: an email left 'sending' means the gate died mid-call. We can't know, so: unknown + alert."""
    async with conn.cursor() as cur:
        await cur.execute("update pitcrew.emails set state = 'unknown', updated_at = now() "
                          "where state = 'sending' returning idempotency_key")
        keys = [k for (k,) in await cur.fetchall()]
    for key in keys:
        await _alert_unknown(conn, key, "the gate restarted during the send")
    return len(keys)
