"""Who is calling? Small FastAPI dependencies shared by every route file.

- bearer(): pulls an agent's capability token out of "Authorization: Bearer …"
- require_owner(): the dealer. TEMPORARY until Day 8: proven with DEV_OWNER_KEY. Day 8 replaces
  only this function with a Supabase login check; every route that uses it stays the same.
"""

from __future__ import annotations

import secrets

from fastapi import Header, Request

from gate.errors import GateError

DEV_OWNER_ID = "00000000-0000-0000-0000-000000000001"  # stands in for the owner's Supabase user id


def bearer(authorization: str | None = Header(default=None)) -> str | None:
    if authorization and authorization.startswith("Bearer "):
        return authorization.removeprefix("Bearer ")
    return None


def require_owner(request: Request, x_dev_owner_key: str | None = Header(default=None)) -> str:
    """Returns the owner's user id, or refuses with 401."""
    expected = request.app.state.settings.dev_owner_key
    if not expected or not x_dev_owner_key or not secrets.compare_digest(x_dev_owner_key, expected):
        raise GateError(401, "unauthenticated", "owner login required")
    return DEV_OWNER_ID
