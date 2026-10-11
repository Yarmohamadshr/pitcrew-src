"""Staff login (DESIGN §7): the dealer and their staff, proven by Supabase, checked by the gate.

Who does what:
- Supabase stores the passwords (hashes only) and signs a short-lived login token (a JWT, ES256).
- The gate never sees a Supabase secret. It checks each token's signature with Supabase's PUBLIC
  key (the JWKS page), then looks the user up in pitcrew.members for their role: owner or viewer.
- The browser never holds the token in JavaScript. POST /auth/login puts it in an httpOnly cookie,
  so a script injected into the page can't read it.

Three cookies:
  pc_session  the Supabase access token (httpOnly)         → who you are, ~1 hour
  pc_refresh  the Supabase refresh token (httpOnly, /auth) → a new pc_session without the password
  pc_csrf     a random value JavaScript CAN read           → copied into X-CSRF-Token on every POST

CSRF (another website making your browser click "approve"): a cookie is sent automatically, a
header is not. A POST must carry X-CSRF-Token equal to the pc_csrf cookie; another site can't read
that cookie, so it can't write the header. SameSite=Strict blocks most of it anyway; this is the
second lock.

DEV_OWNER_KEY (the eval's stand-in since Day 3) still works locally, and is REFUSED on Fly
(FLY_APP_NAME set), whatever the environment says: the shortcut can't leak into production.
"""

from __future__ import annotations

import os
import secrets
import time
from collections import defaultdict, deque

import httpx
import jwt
from fastapi import APIRouter, Header, Request, Response

from contract.models import Login
from gate.errors import GateError

router = APIRouter()

DEV_OWNER_ID = "00000000-0000-0000-0000-000000000001"  # the eval's owner (local only)
SESSION, REFRESH, CSRF = "pc_session", "pc_refresh", "pc_csrf"
LOCK_AFTER, LOCK_SECONDS = 5, 15 * 60   # DESIGN §7: ~5 wrong tries locks the account for 15 minutes
JWKS_MIN_REFETCH_SECONDS = 60           # an unknown key id refetches Supabase's keys, at most once a minute
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
RANK = {"viewer": 1, "owner": 2}

_keys: dict[str, jwt.PyJWK] = {}
_keys_fetched_at = float("-inf")  # "never": time.monotonic() counts from BOOT, so 0.0 looked recent on a fresh Fly VM
_wrong: dict[str, deque] = defaultdict(deque)  # email → times of recent wrong passwords (one gate machine)


def on_fly() -> bool:
    return bool(os.getenv("FLY_APP_NAME"))


# ------------------------------------------------------------------ token check


async def _signing_key(supabase_url: str, kid: str) -> jwt.PyJWK:
    global _keys_fetched_at
    if kid not in _keys and time.monotonic() - _keys_fetched_at > JWKS_MIN_REFETCH_SECONDS:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{supabase_url}/auth/v1/.well-known/jwks.json")
        r.raise_for_status()
        _keys.clear()
        _keys.update({k["kid"]: jwt.PyJWK(k) for k in r.json()["keys"]})
        _keys_fetched_at = time.monotonic()
    if kid not in _keys:
        raise GateError(401, "unauthenticated", "login token signed by an unknown key")
    return _keys[kid]


async def verify_session(supabase_url: str, token: str) -> str:
    """The Supabase user id inside a valid token, or 401. Checks signature, expiry, audience, issuer."""
    try:
        kid = jwt.get_unverified_header(token).get("kid", "")
        key = await _signing_key(supabase_url, kid)
        claims = jwt.decode(token, key, algorithms=["ES256"], audience="authenticated",
                            issuer=f"{supabase_url}/auth/v1", options={"require": ["exp", "sub"]})
    except jwt.ExpiredSignatureError:
        raise GateError(401, "unauthenticated", "login expired: POST /auth/refresh or log in again")
    except (jwt.PyJWTError, httpx.HTTPError) as exc:
        raise GateError(401, "unauthenticated", f"login token refused ({type(exc).__name__})")
    return claims["sub"]


# ------------------------------------------------------------------ who is calling (route dependencies)


async def _member(request: Request, user_id: str) -> dict | None:
    """Read on EVERY request (not stored in the cookie): removing a member takes effect at once."""
    async with request.app.state.pool.connection() as conn:
        row = await (await conn.execute("select role, email from pitcrew.members where user_id = %s", (user_id,))).fetchone()
    return {"role": row[0], "email": row[1]} if row else None


async def staff(request: Request, need: str, dev_key: str | None, csrf_header: str | None) -> str:
    """Returns the caller's user id if they have at least role `need`; else 401 / 403."""
    settings = request.app.state.settings
    if dev_key is not None:
        expected = settings.dev_owner_key
        if on_fly() or not expected or not secrets.compare_digest(dev_key, expected):
            raise GateError(401, "unauthenticated", "owner login required")
        return DEV_OWNER_ID                   # a custom header can't be forged cross-site: no CSRF check
    token = request.cookies.get(SESSION)
    if not token:
        raise GateError(401, "unauthenticated", "login required")
    if not settings.supabase_url:
        raise GateError(503, "upstream_failed", "staff login is not configured on this gate")
    user_id = await verify_session(settings.supabase_url, token)
    if request.method not in SAFE_METHODS:
        cookie = request.cookies.get(CSRF, "")
        if not cookie or not csrf_header or not secrets.compare_digest(cookie, csrf_header):
            raise GateError(403, "forbidden", "missing or wrong X-CSRF-Token")
    member = await _member(request, user_id)
    if member is None:                        # a valid Supabase user who isn't staff of this dealer
        raise GateError(403, "forbidden", "this account is not a member")
    if RANK[member["role"]] < RANK[need]:
        raise GateError(403, "forbidden", f"needs the {need} role; you are {member['role']}")
    request.state.user_role, request.state.user_email = member["role"], member["email"]
    return user_id


async def require_owner(request: Request, x_dev_owner_key: str | None = Header(default=None),
                        x_csrf_token: str | None = Header(default=None)) -> str:
    return await staff(request, "owner", x_dev_owner_key, x_csrf_token)


async def require_viewer(request: Request, x_dev_owner_key: str | None = Header(default=None),
                         x_csrf_token: str | None = Header(default=None)) -> str:
    return await staff(request, "viewer", x_dev_owner_key, x_csrf_token)


# ------------------------------------------------------------------ login / refresh / logout


def _set_cookies(response: Response, session: dict) -> None:
    secure = on_fly()                         # Fly is https; local dev is http://localhost
    response.set_cookie(SESSION, session["access_token"], max_age=session.get("expires_in", 3600),
                        httponly=True, secure=secure, samesite="strict")
    response.set_cookie(REFRESH, session["refresh_token"], max_age=30 * 24 * 3600, path="/auth",
                        httponly=True, secure=secure, samesite="strict")
    response.set_cookie(CSRF, secrets.token_urlsafe(24), max_age=30 * 24 * 3600,
                        httponly=False, secure=secure, samesite="strict")


async def _supabase_token(request: Request, grant: str, body: dict) -> httpx.Response:
    s = request.app.state.settings
    if not (s.supabase_url and s.supabase_publishable_key):
        raise GateError(503, "upstream_failed", "staff login is not configured on this gate")
    async with httpx.AsyncClient(timeout=10) as c:
        return await c.post(f"{s.supabase_url}/auth/v1/token", params={"grant_type": grant},
                            headers={"apikey": s.supabase_publishable_key}, json=body)


@router.post("/auth/login")
async def login(body: Login, request: Request, response: Response) -> dict:
    email = body.email.strip().lower()
    recent = _wrong[email]
    while recent and time.monotonic() - recent[0] > LOCK_SECONDS:
        recent.popleft()
    if len(recent) >= LOCK_AFTER:             # checked BEFORE asking Supabase: a locked account can't be guessed
        raise GateError(429, "rate_limited", "too many wrong passwords: try again in 15 minutes")
    r = await _supabase_token(request, "password", {"email": email, "password": body.password})
    if r.status_code != 200:
        recent.append(time.monotonic())
        raise GateError(401, "unauthenticated", "wrong email or password")  # never says which one
    recent.clear()
    session = r.json()
    user_id = await verify_session(request.app.state.settings.supabase_url, session["access_token"])
    member = await _member(request, user_id)
    if member is None:
        raise GateError(403, "forbidden", "this account is not a member")
    _set_cookies(response, session)
    return {"user_id": user_id, "email": email, "role": member["role"]}


@router.post("/auth/refresh")
async def refresh(request: Request, response: Response) -> dict:
    token = request.cookies.get(REFRESH)
    if not token:
        raise GateError(401, "unauthenticated", "login required")
    r = await _supabase_token(request, "refresh_token", {"refresh_token": token})
    if r.status_code != 200:                  # refresh tokens are single-use; a reused one means log in again
        raise GateError(401, "unauthenticated", "login required")
    _set_cookies(response, r.json())
    return {"ok": True}


@router.post("/auth/logout")
async def logout(request: Request, response: Response) -> dict:
    s, token = request.app.state.settings, request.cookies.get(SESSION)
    if token and s.supabase_url and s.supabase_publishable_key:
        try:                                  # end it at Supabase too, so the refresh token dies
            async with httpx.AsyncClient(timeout=5) as c:
                await c.post(f"{s.supabase_url}/auth/v1/logout", headers={
                    "apikey": s.supabase_publishable_key, "Authorization": f"Bearer {token}"})
        except httpx.HTTPError:
            pass                              # the cookies below are gone either way
    for name, path in ((SESSION, "/"), (REFRESH, "/auth"), (CSRF, "/")):
        response.delete_cookie(name, path=path)
    return {"ok": True}


@router.get("/auth/me")
async def me(request: Request) -> dict:
    user_id = await require_viewer(request, None, None)
    return {"user_id": user_id, "role": request.state.user_role, "email": getattr(request.state, "user_email", None)}
