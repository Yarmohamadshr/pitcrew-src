"""POST /site-bundles: the gate receives the Web Builder's site and keeps it. SPEC §4.

This is step one of a deploy, and it publishes nothing. The Web Builder uploads every file of the
site here, then sends POST /actions deploy_site with only the bundle's sha256. Why two steps?

- The owner approves THE EXACT FILES. The deploy executor (gate/executors/deploy.py) loads the
  bundle by its hash, so nothing can be swapped between "approved" and "live".
- The /actions body stays small (64 KB cap); a whole site would not fit.

Checks, in order: token valid → this agent may deploy at all → body is a SiteBundleUpload →
the sha256 really is the hash of the bytes sent → the bytes are a valid SiteBundle (safe paths,
text files only, every page stamped with the build id). Same hash twice = stored once.
"""

from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError

from contract.models import SITE_MAX_BUNDLE_CHARS, SiteBundle, SiteBundleUpload
from gate.auth import bearer
from gate.errors import GateError
from gate.tokens import require_action, verify_token

router = APIRouter()

MAX_BODY = SITE_MAX_BUNDLE_CHARS + 4_096  # the bundle plus its small JSON envelope


def _first_error(exc: ValidationError) -> str:
    e = exc.errors()[0]
    return f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"[:200]


@router.post("/site-bundles", status_code=201)
async def upload_bundle(request: Request, token: str | None = Depends(bearer)) -> dict:
    body = await request.body()
    async with request.app.state.pool.connection() as conn:
        info = await verify_token(conn, request.app.state.settings.token_secret, token)
        require_action(info, "deploy_site")  # only the Web Builder's token carries it
        if len(body) > MAX_BODY:
            raise GateError(413, "schema_invalid", "site bundle over 2 MB")
        try:
            upload = SiteBundleUpload.model_validate_json(body)
        except ValidationError as exc:
            raise GateError(400, "schema_invalid", _first_error(exc))
        if hashlib.sha256(upload.bundle.encode()).hexdigest() != upload.sha256:
            raise GateError(400, "schema_invalid", "sha256 is not the hash of bundle")
        try:
            site = SiteBundle.model_validate_json(upload.bundle)
        except ValidationError as exc:
            raise GateError(400, "schema_invalid", _first_error(exc))

        cur = await conn.execute(
            "insert into pitcrew.site_bundles (sha256, build_id, run_id, bundle, file_count) "
            "values (%s,%s,%s,%s,%s) on conflict (sha256) do nothing",
            (upload.sha256, site.build_id, info.run_id, upload.bundle, len(site.files)))
    return {"sha256": upload.sha256, "build_id": site.build_id,
            "files": len(site.files), "stored": cur.rowcount == 1}
