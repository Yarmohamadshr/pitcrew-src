"""The owner console (DESIGN §9 "Mission Control"), served BY THE GATE at /console.

Why from the gate and not a second Vercel site: the login lives in SameSite=Strict cookies
(gate/owner_auth.py). Browsers send those only to the same site, so a console on another address
would never be logged in (the Day 6 lesson: third-party cookies are blocked).

    GET /console                 the page (gate/console/index.html + console.js + console.css)
    GET /runs[?tests=true]       viewer+  the last 30 launches (or test runs) + today's spend, checkout, open alerts
    GET /runs/{run_id}           viewer+  one run as a timeline: steps, requests, approval waits, cost per agent
    GET /lot                     viewer+  every car: status, its reservation (number only, no name/email), its last
                                          ads take-down. The "Mark sold" button posts to /cars/{stock_no}/sold (owner)

Everything the page shows comes from these routes plus /approvals and /alerts: the page holds no
logic the gate doesn't check again (a viewer's hidden Approve button is still a 403 at the gate).
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, RedirectResponse

from gate.auth import require_viewer
from gate.errors import GateError
from gate.pipeline import many, one
from gate.public import checkout_enabled

router = APIRouter()
STATIC = Path(__file__).with_name("console")
FILES = {"index.html": "text/html", "console.js": "text/javascript", "console.css": "text/css"}

# The console's own page may run only its own script, load only its own files (+ the Google font),
# talk only to the gate, and can't be framed by another site (clickjacking the Approve button).
CONSOLE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
               "font-src https://fonts.gstatic.com; img-src 'self' https: data:; frame-src 'self'; "
               "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")

_phoenix_project: str | None = None


async def trace_url(trace_id: str | None) -> str | None:
    """A link to this run's trace in Phoenix (the project id is looked up once, then remembered)."""
    global _phoenix_project
    endpoint, key = os.getenv("PHOENIX_COLLECTOR_ENDPOINT"), os.getenv("PHOENIX_API_KEY")
    if not (trace_id and endpoint and key):
        return None
    base = endpoint.rstrip("/").removesuffix("/v1/traces")
    if _phoenix_project is None:
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(f"{base}/v1/projects/pitcrew", headers={"authorization": f"Bearer {key}"})
            _phoenix_project = r.json()["data"]["id"]
        except (httpx.HTTPError, KeyError, ValueError):
            return None                          # no link is better than a wrong one; try again next time
    return f"{base}/projects/{_phoenix_project}/traces/{trace_id}"


def _iso(v):
    return v.isoformat() if v is not None else None


# ------------------------------------------------------------------ the page


@router.get("/console", include_in_schema=False)
async def console_root() -> RedirectResponse:
    return RedirectResponse("/console/index.html")


@router.get("/console/{name}", include_in_schema=False)
async def console_file(name: str) -> FileResponse:
    if name not in FILES:                        # a fixed list: no path tricks like ../.env
        raise GateError(404, "not_found", "no such file")
    return FileResponse(STATIC / name, media_type=FILES[name], headers={
        "Content-Security-Policy": CONSOLE_CSP, "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"})


# ------------------------------------------------------------------ Mission Control data


@router.get("/runs")
async def list_runs(request: Request, tests: bool = False, viewer: str = Depends(require_viewer)) -> dict:
    """Real launches; tests=true shows the eval's test runs instead."""
    async with request.app.state.pool.connection() as conn:
        runs = await many(conn,
            "select r.run_id, r.status, r.failure_reason, r.cost_usd, r.budget_usd, r.build_id, r.trace_id, "
            "r.started_at, r.finished_at, "
            "(select count(*) from pitcrew.approvals p join pitcrew.actions a using (action_id) "
            " where a.run_id = r.run_id and p.decision is null) as waiting, "
            "r.test from pitcrew.runs r where r.test = %s order by r.started_at desc limit 30", (tests,))
        today = await one(conn, "select coalesce(sum(cost_usd), 0) as usd from pitcrew.model_calls "
                                "where at >= date_trunc('day', now())")
        alerts = await one(conn, "select count(*) as n, count(*) filter (where level = 'critical') as critical "
                                 "from pitcrew.alerts where resolved_at is null")
        checkout = await checkout_enabled(conn)
    return {
        "today_usd": float(today["usd"]), "run_budget_usd": request.app.state.settings.run_budget_usd,
        "checkout_on": checkout, "open_alerts": alerts["n"], "critical_alerts": alerts["critical"],
        "runs": [{**r, "cost_usd": float(r["cost_usd"]), "budget_usd": float(r["budget_usd"]),
                  "started_at": _iso(r["started_at"]), "finished_at": _iso(r["finished_at"]),
                  "trace_url": await trace_url(r["trace_id"])} for r in runs],
    }


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request, viewer: str = Depends(require_viewer)) -> dict:
    async with request.app.state.pool.connection() as conn:
        run = await one(conn, "select * from pitcrew.runs where run_id = %s", (run_id,))
        if run is None:
            raise GateError(404, "not_found", "no such run")
        steps = await many(conn, "select step, finished_at from pitcrew.steps where run_id = %s", (run_id,))
        actions = await many(conn,
            "select a.action_id, a.agent, a.action, a.status, a.created_at, a.finished_at, a.verified, "
            "a.result->>'error' as error, a.checks, p.decision, p.created_at as asked_at, p.decided_at "
            "from pitcrew.actions a left join pitcrew.approvals p on p.action_id = a.action_id "
            "and p.attempt = a.attempt where a.run_id = %s", (run_id,))
        cost = await many(conn,
            "select agent, count(*) as calls, sum(cost_usd) as usd, sum(ms) as ms from pitcrew.model_calls "
            "where run_id = %s group by agent order by sum(cost_usd) desc", (run_id,))

    events = [{"at": run["started_at"], "kind": "start", "text": "Launch started"}]
    events += [{"at": s["finished_at"], "kind": "step", "text": f"{s['step'].replace('_', ' ')} finished its work"}
               for s in steps]
    for a in actions:
        events.append({"at": a["created_at"], "kind": "ask", "action_id": a["action_id"],
                       "text": f"{a['agent'].replace('_', ' ')} asked to {a['action'].replace('_', ' ')}"})
        if a["decided_at"]:
            waited = int((a["decided_at"] - a["asked_at"]).total_seconds())
            events.append({"at": a["decided_at"], "kind": a["decision"], "action_id": a["action_id"],
                           "waited_s": waited, "text": f"owner {a['decision']}d after {waited} s"})
        elif a["status"] == "pending_approval":
            events.append({"at": a["asked_at"] or a["created_at"], "kind": "waiting", "action_id": a["action_id"],
                           "text": "waiting for the owner"})
        blocked = next((c for c in a["checks"] or [] if not c.get("passed")), None)
        if a["status"] == "refused" and a["decision"] is None and blocked:   # the checks said no, before any owner saw it
            a["error"] = f"{blocked.get('layer', '').replace('_', ' ')}: {blocked.get('rule') or blocked.get('quote') or 'blocked'}"
        if a["finished_at"] and a["decision"] != "reject":
            events.append({"at": a["finished_at"], "kind": a["status"], "action_id": a["action_id"],
                           "text": f"{a['action'].replace('_', ' ')}: {a['status']}"
                                   + (" and checked live" if a["verified"] else "")
                                   + (f" ({a['error'][:120]})" if a["error"] else "")})
    if run["finished_at"]:
        events.append({"at": run["finished_at"], "kind": run["status"],
                       "text": "Launch finished" if run["status"] == "done"
                               else f"Launch {run['status']}: {run['failure_reason']}"})
    events.sort(key=lambda e: e["at"])
    return {
        "run_id": run_id, "status": run["status"], "failure_reason": run["failure_reason"],
        "cost_usd": float(run["cost_usd"]), "budget_usd": float(run["budget_usd"]), "build_id": run["build_id"],
        "started_at": _iso(run["started_at"]), "finished_at": _iso(run["finished_at"]),
        "trace_url": await trace_url(run["trace_id"]),
        "cost_by_agent": [{**c, "usd": float(c["usd"]), "ms": int(c["ms"])} for c in cost],
        "timeline": [{**e, "at": _iso(e["at"])} for e in events],
    }


@router.get("/lot")
async def the_lot(request: Request, viewer: str = Depends(require_viewer)) -> list[dict]:
    """The lot for the console's "Mark sold" tab. A reservation shows its number and deposit only:
    the shopper's name and email never leave the gate for a page (the console doesn't need them)."""
    async with request.app.state.pool.connection() as conn:
        cars = await many(conn,
            "select c.stock_no, c.year, c.make, c.model, c.trim, c.price_usd, c.status, c.status_changed_at, "
            "o.reservation_no, o.deposit_usd, o.state as order_state, o.created_at as reserved_at, "
            "u.status as takedown, u.verified as takedown_verified, u.created_at as takedown_at, "
            "u.finished_at as takedown_done_at, u.result->>'error' as takedown_error "
            "from pitcrew.cars c "
            "left join lateral (select reservation_no, deposit_usd, state, created_at from pitcrew.orders "
            "  where stock_no = c.stock_no and state in ('active', 'completed') order by created_at desc limit 1) o on true "
            "left join lateral (select status, verified, created_at, finished_at, result from pitcrew.actions "
            "  where action = 'unpublish' and payload->>'stock_no' = c.stock_no order by created_at desc limit 1) u "
            "  on c.status = 'sold' "                      # an old take-down of a car sold again since means nothing
            "order by c.stock_no")
    out = []
    for c in cars:
        # From THIS sale (status_changed_at), not the take-down row's created_at: that row is reused for every
        # sale of the car (one idempotency key per car), so it dates from the first sale (Day 10 lesson 28).
        done = c["takedown_done_at"]
        took = (done - c["status_changed_at"]).total_seconds() if done and done >= c["status_changed_at"] else None
        out.append({**{k: c[k] for k in ("stock_no", "year", "make", "model", "trim", "price_usd", "status",
                                         "reservation_no", "deposit_usd", "order_state", "takedown",
                                         "takedown_verified", "takedown_error")},
                    "status_changed_at": _iso(c["status_changed_at"]), "reserved_at": _iso(c["reserved_at"]),
                    "takedown_s": round(took, 1) if took is not None else None})
    return out
