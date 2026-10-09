"""deploy_site: put an approved site bundle live on Vercel, then PROVE it's live. DESIGN §3, SPEC §8.

Step 5 (execute):  load the bundle by the hash the owner approved → one Vercel deployment of the
                   ONE fixed project (VERCEL_PROJECT), production target → wait until Vercel says READY.
Step 6 (verify):   download the public URL and look for THIS build's stamp
                   <meta name="pitcrew-build" content="bld_..."> in the page.

"done" needs both. Vercel saying READY is not enough: the public address could still show the
previous build (alias not moved yet, a cache, the wrong project). A deploy that can't be seen
from outside is "failed", with the reason, never "done" (eval V1; the Polsia failure).

The whole thing has 5 minutes (SPEC §8). Every way out returns (status, result, verified); this
function never raises, so the gate always gets something honest to write in the audit row.
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx

API = "https://api.vercel.com"
DEADLINE_SECONDS = 300      # SPEC §8: deploy 5 min → failed
POLL_SECONDS = 3


async def deploy_site(bundle_json: str, build_id: str, *, token: str, project: str,
                      team_id: str | None = None) -> tuple[str, dict, bool]:
    started = time.monotonic()
    files = json.loads(bundle_json)["files"]
    params = {"skipAutoDetectionConfirmation": "1", **({"teamId": team_id} if team_id else {})}
    body = {
        "name": project,
        "project": project,
        "target": "production",
        "files": [{"file": path, "data": text, "encoding": "utf-8"} for path, text in sorted(files.items())],
        # A plain static site: tell Vercel there is nothing to install or build.
        "projectSettings": {"framework": None, "buildCommand": None, "installCommand": None,
                            "outputDirectory": None, "devCommand": None},
        "meta": {"pitcrew_build_id": build_id},  # visible in Vercel's dashboard: deploy → build
    }
    live_url = f"https://{project}.vercel.app"

    try:
        async with httpx.AsyncClient(base_url=API, timeout=30,
                                     headers={"Authorization": f"Bearer {token}"}) as vercel:
            # ---- step 5: execute
            r = await vercel.post("/v13/deployments", params=params, json=body)
            if r.status_code >= 300:
                return "failed", {"error": f"vercel refused the deploy: {r.status_code} {r.text[:200]}"}, False
            dep = r.json()
            dep_id = dep["id"]
            while dep.get("readyState") not in ("READY", "ERROR", "CANCELED"):
                if time.monotonic() - started > DEADLINE_SECONDS:
                    return "failed", {"error": "vercel did not finish within 5 min", "vercel_id": dep_id}, False
                await asyncio.sleep(POLL_SECONDS)
                dep = (await vercel.get(f"/v13/deployments/{dep_id}", params=params)).json()
            if dep["readyState"] != "READY":
                return "failed", {"error": f"vercel deploy ended {dep['readyState']}", "vercel_id": dep_id}, False

        # ---- step 6: verify from the outside, like a shopper would
        stamp = f'content="{build_id}"'
        seen = "nothing"
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as web:
            while time.monotonic() - started < DEADLINE_SECONDS:
                page = await web.get(live_url, params={"pc_verify": build_id},  # skip any cached copy
                                     headers={"Cache-Control": "no-cache"})
                if page.status_code == 200 and stamp in page.text:
                    return "done", {"url": live_url, "build_id": build_id, "vercel_id": dep_id,
                                    "deployment_url": f"https://{dep['url']}",
                                    "seconds": round(time.monotonic() - started, 1)}, True
                seen = f"HTTP {page.status_code}" + (", other build" if "pitcrew-build" in page.text else "")
                await asyncio.sleep(POLL_SECONDS)
        return "failed", {"error": f"live URL never showed {build_id} (last saw {seen})",
                          "url": live_url, "vercel_id": dep_id}, False
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return "failed", {"error": f"deploy error: {type(exc).__name__}: {str(exc)[:200]}"}, False
