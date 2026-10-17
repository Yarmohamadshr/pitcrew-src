"""The live run: PitCrew used for real, on Fly, the way the dealer uses it. Writes docs/PRODUCT_EVAL.md.

    python -m eval.live_run              # launch + status checks + 3 cars sold + heartbeat, then restore
    python -m eval.live_run --sell 0     # no take-downs
    python -m eval.live_run --slo-only   # $0: re-measure, rewrite only sections 3–4 of the last report

eval.py proves each promise in isolation, mostly against the laptop gate (it plays the owner with a
dev key, simulates payments). This is the other kind of eval: ONE end-to-end session against the
deployed system, through the same doors a person uses.

  1 the owner logs in (real Supabase login, cookies + CSRF) on the Fly gate
  2 starts a launch; the Fly crew runs it; the owner approves every request (site, posts, launch email)
  3 a shopper's confirmation page asks the order status 10 times (a real paid test order)
  4 the owner marks N cars sold → each comes off the live site and the posts
  5 one heartbeat beat on Fly
  6 SLO report (Fly only AND all environments), cost, machine time → docs/PRODUCT_EVAL.md
  7 always, even after a failure: cars un-sold, the learner's live site + posts put back

NOT driven here, said in the report: the Reserve button needs a real Turnstile pass and a card typed
into Stripe's page, so a person does it (eval.py covers the logic with a signed simulated webhook).
Cost: one launch (~$0.60). Sends ONE launch email to the test inbox.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from datetime import datetime, timezone

import httpx
import psycopg
from psycopg.rows import dict_row

from eval.eval import (FULL_CREW, LAUNCH_COST_LIMIT, LAUNCH_LIMIT_S, LIVE_GATE, LIVE_URL, RUBRIC, STAGE,
                       approval_wait_s, db_rows, slo_report, staff)
from gate.config import load_settings
from gate.executors.deploy import deploy_site
from gate.executors.publish import SOCIAL_PATH, social_page

REPORT = RUBRIC.parent.parent / "docs" / "PRODUCT_EVAL.md"
KEEP_BUILD, KEEP_RUN = "bld_fcf0316adfc4", "run_3ownrqjdjq8a"   # build: the recorded launch 10/17; posts: the learner's first console launch


async def launch_on_fly(owner: httpx.AsyncClient, log: list[str]) -> dict:
    t = time.monotonic()
    r = await owner.post("/runs", json={"note": "Day 10 live run", "budget_usd": LAUNCH_COST_LIMIT})
    r.raise_for_status()
    run_id = r.json()["run_id"]
    log.append(f"launch {run_id} started on Fly")
    approved = []
    while time.monotonic() - t < LAUNCH_LIMIT_S + 120:
        waiting = await db_rows("select p.approval_id, a.action from pitcrew.approvals p join pitcrew.actions a "
                                "using (action_id) where a.run_id = %s and p.decision is null", (run_id,))
        for approval_id, action in waiting:
            d = await owner.post(f"/approvals/{approval_id}/decision",
                                 json={"decision": "approve", "reason": "Day 10 live run: owner approves"})
            approved.append(f"{action} {d.status_code}")
        (status,), = await db_rows("select status from pitcrew.runs where run_id = %s", (run_id,))
        if status in ("done", "failed"):
            break
        await asyncio.sleep(3)
    (status, reason, started_on, total, build_id), = await db_rows(
        "select status, failure_reason, started_on, extract(epoch from finished_at - started_at), build_id "
        "from pitcrew.runs where run_id = %s", (run_id,))
    split = await db_rows("select agent, count(*), sum(cost_usd) from pitcrew.model_calls where run_id = %s "
                          "group by agent order by 3 desc", (run_id,))
    actions = await db_rows("select action, status, verified from pitcrew.actions where run_id = %s "
                            "order by created_at", (run_id,))
    waited = await approval_wait_s(run_id)
    log.append(f"launch {status}: {len(approved)} approvals, build {build_id}")
    return {"run_id": run_id, "status": status, "reason": reason, "started_on": started_on, "build_id": build_id,
            "total_s": float(total or 0), "waited_s": waited, "machine_s": float(total or 0) - waited,
            "split": [(a, n, float(c)) for a, n, c in split], "actions": actions, "approved": approved}


async def status_checks(log: list[str]) -> list[int]:
    """The confirmation page's question, asked like reserved.html does. A real paid (refunded) test order."""
    rows = await db_rows("select stripe_session_id from pitcrew.orders where build_id = %s order by created_at desc "
                         "limit 1", (KEEP_BUILD,))
    codes = []
    async with httpx.AsyncClient(base_url=LIVE_GATE, timeout=20) as web:
        for _ in range(10):
            codes.append((await web.get(f"/checkout/{rows[0][0]}/status")).status_code)
            await asyncio.sleep(2.5)                   # the route allows 30/min per visitor
    log.append(f"status checks: {codes}")
    return codes


async def sell_cars(owner: httpx.AsyncClient, n: int, log: list[str]) -> list[dict]:
    cars = [c for (c,) in await db_rows("select stock_no from pitcrew.cars where status = 'available' "
                                        "order by stock_no desc limit %s", (n,))]
    out = []
    for car in cars:
        t = time.monotonic()
        r = await owner.post(f"/cars/{car}/sold", json={"confirm_stock_no": car})
        status = f"http {r.status_code}"
        if r.status_code in (200, 202):
            for _ in range(150):
                (status,), = await db_rows("select status from pitcrew.actions where action_id = %s",
                                           (r.json()["action_id"],))
                if status != "running":
                    break
                await asyncio.sleep(2)
        out.append({"car": car, "status": status, "seconds": round(time.monotonic() - t, 1)})
        log.append(f"sold {car}: unpublish {status} in {out[-1]['seconds']} s")
    return out


async def restore(cars: list[str], log: list[str]) -> str:
    """The learner's site back, exactly: their build + the 5 posts of their run, cars available again."""
    s = load_settings()
    async with await psycopg.AsyncConnection.connect(s.database_url, autocommit=True) as c:
        for car in cars:
            await c.execute("update pitcrew.cars set status = 'available', status_changed_at = now() "
                            "where stock_no = %s and status = 'sold'", (car,))
        cur = c.cursor(row_factory=dict_row)
        await cur.execute("select bundle from pitcrew.site_bundles where build_id = %s", (KEEP_BUILD,))
        bundle = (await cur.fetchone())["bundle"]
        await cur.execute("select distinct on ((payload->>'slot')::int) action_id, attempt, payload from pitcrew.actions "
                          "where run_id = %s and action = 'publish_post' and status = 'done' "
                          "order by (payload->>'slot')::int, finished_at desc", (KEEP_RUN,))
        posts = await cur.fetchall()
    status, _, ok = await deploy_site(bundle, KEEP_BUILD, token=s.vercel_token, project=s.vercel_project,
                                      team_id=s.vercel_team_id, extra_files={SOCIAL_PATH: social_page(posts)})
    async with httpx.AsyncClient(timeout=20) as web:
        live = KEEP_BUILD in (await web.get(f"{LIVE_URL}/", params={"pc_live": str(time.time())})).text
    log.append(f"restored {KEEP_BUILD} + {len(posts)} posts: {status}, live stamp seen {live}; un-sold {cars}")
    return f"{status} (live page shows {KEEP_BUILD}: {live})"


def slo_table(rows_fly: list[dict], rows_all: list[dict], graded: list[dict]) -> str:
    def cell(r, g):
        mark = "**" if r["scope"] == g["scope"] else ""          # bold = the view this target is graded on
        if r["p95"] is None:
            return f"{mark}{STAGE[r['stage']]} n={r['n']}{mark}"
        return f"{mark}{STAGE[r['stage']]} {r['p95']:g}{mark} (n={r['n']}, worst {r['worst']:g})"
    out = ["| Target | Limit | Fly only (production) | All environments | Graded |", "|---|---|---|---|---|"]
    for f, a, g in zip(rows_fly, rows_all, graded):
        out.append(f"| {f['what']} | ≤ {f['target']:g} {f['unit']} | {cell(f, g)} | {cell(a, g)} | "
                   f"{STAGE[g['stage']]} on {g['scope']} |")
    return "\n".join(out)


def slo_sections(rows_fly: list[dict], rows_all: list[dict], graded: list[dict]) -> list[str]:
    misses = [r for r in graded if r["stage"] != "green"]
    other = [(f, a) for f, a, g in zip(rows_fly, rows_all, graded)
             if "red" in (f["stage"], a["stage"]) and g["stage"] == "green"]
    return [
        "## 3 · Speed targets (SLOs)", "",
        "p95 = 95 of 100 samples at or under it. Last 7 days. ✓ met · ✗ missed · ? fewer than 5 samples "
        "(never counted as met). Units as in the limit column. **Bold** = the view the target is graded on "
        "(slo.json `scope`; eval O3 grades the same way).", "",
        slo_table(rows_fly, rows_all, graded), "",
        "## 4 · Misses", "",
        *([f"- {STAGE[r['stage']]} **{r['what']}** (graded on {r['scope']}): "
           + (f"p95 {r['p95']:g} {r['unit']} vs ≤ {r['target']:g}" if r["p95"] is not None else "too few samples")
           + f" (n={r['n']})" for r in misses] or ["- None in the graded view."]),
        *[f"- Red outside its graded view, kept visible: **{f['what']}**, all environments p95 {a['p95']:g} "
          f"{a['unit']} (laptop ↔ database distance; see slo.json `why_scope`)" for f, a in other], "",
    ]


async def refresh_slos() -> None:
    """Re-measure and replace sections 3–4 of the existing report; the run's own facts stay as they were."""
    text = REPORT.read_text()
    head, rest = text.split("## 3 · Speed targets (SLOs)", 1)
    tail = rest[rest.index("## 5 · Clean-up"):]
    at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = slo_sections(await slo_report("fly"), await slo_report("all"), await slo_report())
    body[2] += f" Re-measured {at}."
    REPORT.write_text(head + "\n".join(body) + "\n" + tail)
    print(f"rewrote sections 3–4 of {REPORT}")


def write_report(at: str, launch: dict | None, codes: list[int], sold: list[dict], beat: dict | None,
                 rows_fly: list[dict], rows_all: list[dict], graded: list[dict], restored: str, log: list[str], error: str | None) -> None:
    cost = sum(c for _, _, c in launch["split"]) if launch else 0.0
    agents = {a for a, _, _ in launch["split"]} if launch else set()
    lines = [
        "# PitCrew: product eval (live run on Fly)", "",
        f"Run {at} by `python -m eval.live_run` against **{LIVE_GATE}** (gate, public) and the private Fly crew. "
        "The same doors a person uses: a real owner login, real approvals, the real live site. "
        "Regenerated on every run; numbers are measured, never typed in.", "",
    ]
    if error:
        lines += [f"> **The run stopped early:** `{error}`. Everything below is what was measured before that.", ""]
    lines += ["## 1 · The launch", ""]
    if launch:
        lines += [
            f"| | |", "|---|---|",
            f"| Run | `{launch['run_id']}` (started on: {launch['started_on']}) |",
            f"| Result | **{launch['status']}** {launch['reason'] or ''} · live build `{launch['build_id']}` |",
            f"| Machine time | **{launch['machine_s']:.0f} s** (limit {LAUNCH_LIMIT_S} s) · total {launch['total_s']:.0f} s, "
            f"of which {launch['waited_s']:.0f} s waiting for the owner |",
            f"| Cost | **${cost:.2f}** (limit ${LAUNCH_COST_LIMIT:.2f}) · full crew: {set(FULL_CREW) <= agents} |",
            f"| Owner approvals | {len(launch['approved'])}: {', '.join(launch['approved'])} |",
            "", "| Agent | Model calls | Cost |", "|---|---|---|",
            *[f"| {a} | {n} | ${c:.3f} |" for a, n, c in launch["split"]],
            "", "Actions: " + " · ".join(f"{a} {s}{' ✓' if v else ''}" for a, s, v in launch["actions"]), "",
        ]
    lines += [
        "## 2 · Shopper and owner paths", "",
        f"- **Confirmation status**, asked 10× like the reserved page does: {codes}",
        *[f"- **Sold {s['car']}** → ads down: {s['status']} in {s['seconds']} s (limit 300 s)" for s in sold],
        f"- **Heartbeat** (one beat on Fly): {beat}",
        "- **Not driven by a script:** the Reserve button. It needs a real Turnstile pass and a card typed into "
        "Stripe's page, so a person does it; eval.py proves the logic (one order per payment, two shoppers one car, "
        "fake webhooks refused) with a signed simulated webhook. Reserve and webhook timings below come from "
        "people's real holds and those eval runs.", "",
        *slo_sections(rows_fly, rows_all, graded),
    ]
    lines += ["## 5 · Clean-up", "", f"- Learner's live site restored: {restored}", "",
              "## Log", "", "```", *log, "```", ""]
    REPORT.write_text("\n".join(lines))


async def main(sell: int) -> None:
    at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    log, launch, codes, sold, beat, error = [], None, [], [], None, None
    owner = await staff("OWNER", LIVE_GATE)
    try:
        launch = await launch_on_fly(owner, log)
        codes = await status_checks(log)
        sold = await sell_cars(owner, sell, log)
        beat = (await owner.post("/heartbeat/run", timeout=300)).json()
        log.append(f"heartbeat: {beat}")
    except Exception as exc:                       # say it, keep what was measured, still restore
        error = f"{type(exc).__name__}: {exc}"
        log.append(f"ERROR {error}")
    finally:
        await owner.aclose()
        restored = await restore([s["car"] for s in sold], log)
    await asyncio.sleep(20)                        # spans leave the gate in batches: let Phoenix catch up
    rows_fly, rows_all, graded = await slo_report("fly"), await slo_report("all"), await slo_report()
    write_report(at, launch, codes, sold, beat, rows_fly, rows_all, graded, restored, log, error)
    print("\n".join(log))
    print(f"\nwrote {REPORT}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sell", type=int, default=3, help="cars to mark sold (each one comes off the site)")
    ap.add_argument("--slo-only", action="store_true", help="re-measure the SLOs into the last report ($0)")
    args = ap.parse_args()
    asyncio.run(refresh_slos() if args.slo_only else main(args.sell))
