"""Who is calling? Small FastAPI dependencies shared by every route file.

- bearer(): pulls an agent's capability token out of "Authorization: Bearer …"
- require_owner() / require_viewer(): staff, proven by a Supabase login (gate/owner_auth.py since
  Day 8). Re-exported here so every route file keeps importing from one place.
"""

from __future__ import annotations

from fastapi import Header

from gate.owner_auth import DEV_OWNER_ID, require_owner, require_viewer  # noqa: F401


def bearer(authorization: str | None = Header(default=None)) -> str | None:
    if authorization and authorization.startswith("Bearer "):
        return authorization.removeprefix("Bearer ")
    return None
