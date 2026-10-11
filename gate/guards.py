"""Guards for the PUBLIC routes: what stops a bot from holding every car. DESIGN §8 gap #1, eval H6.

Three locks, cheapest first, all before the database or Stripe is touched:
  1. rate limit per IP     checkout 5/min, status 30/min → 429 rate_limited
  2. Turnstile bot check   Cloudflare's free, invisible "are you a browser with a human?" → 403
  3. one hold per visitor  (in gate/public.py + a unique index: the database is the referee)

Rate limit: a sliding window in memory. Good enough for ONE gate machine (our Fly setup). Two
machines would each count separately, so the limit would double; then it moves to Postgres.

Client IP: behind Fly's proxy every request comes FROM the proxy, so the shopper's IP is in the
`Fly-Client-IP` header. We trust that header only when running on Fly (FLY_APP_NAME is set by
Fly itself); anywhere else a shopper could type the header and pretend to be a new IP each time.
"""

from __future__ import annotations

import os
import time
from collections import defaultdict, deque

import httpx
from fastapi import Request

from gate.errors import GateError

TURNSTILE_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_TIMEOUT_SECONDS = 5  # SPEC §8: Turnstile 5 s → bot_check_failed
WINDOW_SECONDS = 60
MAX_TRACKED = 50_000           # IPs remembered at once; a flood of new IPs can't eat the memory

_hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)


def client_ip(request: Request) -> str:
    if os.getenv("FLY_APP_NAME"):
        return request.headers.get("fly-client-ip") or (request.client.host if request.client else "unknown")
    return request.client.host if request.client else "unknown"


def rate_limit(bucket: str, per_minute: int):
    """A FastAPI dependency: Depends(rate_limit("checkout", 5)). Counts every attempt, refused ones too."""

    async def check(request: Request) -> None:
        now = time.monotonic()
        key = (bucket, client_ip(request))
        hits = _hits[key]
        while hits and hits[0] <= now - WINDOW_SECONDS:  # forget hits older than a minute
            hits.popleft()
        if len(hits) >= per_minute:
            raise GateError(429, "rate_limited", f"too many requests: {per_minute} per minute")
        hits.append(now)
        if len(_hits) > MAX_TRACKED:  # drop the IPs that went quiet
            for k in [k for k, v in _hits.items() if not v or v[-1] <= now - WINDOW_SECONDS]:
                del _hits[k]

    return check


async def verify_turnstile(token: str, *, secret: str, ip: str) -> None:
    """Ask Cloudflare if the token the page got is real. Anything but a clear "yes" is a no
    (fail closed): a timeout or a Cloudflare outage blocks holds, it never lets bots through."""
    try:
        async with httpx.AsyncClient(timeout=TURNSTILE_TIMEOUT_SECONDS) as http:
            r = await http.post(TURNSTILE_URL, data={"secret": secret, "response": token, "remoteip": ip})
        ok = r.status_code == 200 and r.json().get("success") is True
    except Exception:
        ok = False
    if not ok:
        raise GateError(403, "bot_check_failed", "the bot check failed, please reload the page")
