"""Budget: what we DECLARED before building vs what we MEASURED, and what PitCrew costs. Writes docs/COSTS.md.

    python -m eval.costs

Every model call goes through the gate, so model_calls IS the bill (W3 checks it equals each run's
cost counter). This reads it and answers four questions:
  1 what does one full launch cost, and who spends it        (runs that went live with all 4 agents)
  2 what does checking one page or post cost                  (the gate's own Haiku + Opus calls)
  3 what does one follow-up email to a buyer cost             (runs of kind follow_up)
  4 what did building this cost, day by day                   (everything, evals and tests included)
plus the fixed monthly costs, each with its source, and first of all the budget table Demo Day asks
for: every target written in PRD §7 (2026-10-06) and DESIGN §9 (2026-10-07), before any code, next
to its measured value (speed targets come from the same slo_report() eval O3 uses). $0 to run.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from statistics import median

import httpx
import psycopg
from psycopg.rows import dict_row

from eval.eval import FULL_CREW, LAUNCH_COST_LIMIT, LIVE_URL, RUBRIC, approval_wait_s, slo_report
from eval.live_run import KEEP_RUN   # the owner's own launch from the live console
from gate.config import load_settings

OUT = RUBRIC.parent.parent / "docs" / "COSTS.md"
FLY_SOURCE = "https://docs.fly.io/about/pricing"          # read 2026-10-13, region iad
FIXED = [  # (service, what we use, $/month, source or note)
    ("Fly.io — gate", "shared-cpu-1x, 512 MB, always on", 3.69, FLY_SOURCE),
    ("Fly.io — crew", "shared-cpu-1x, 1 GB, always on, private", 6.70, FLY_SOURCE),
    ("Vercel", "Hobby plan, the dealer site", 0.0, "free plan"),
    ("Supabase", "Postgres + owner login", 0.0, "free plan"),
    ("Phoenix (Arize)", "traces", 0.0, "free plan"),
    ("Resend", "launch + follow-up emails", 0.0, "free plan"),
    ("Cloudflare Turnstile", "bot check on the Reserve button", 0.0, "free"),
    ("Stripe", "checkout, TEST mode", 0.0, "test mode moves no money; live fees not measured"),
]


async def rows(c, sql: str, *params) -> list[dict]:
    return await (await c.execute(sql, params)).fetchall()


async def measure() -> dict:
    async with await psycopg.AsyncConnection.connect(load_settings().database_url, row_factory=dict_row) as c:
        await c.execute("set search_path = pitcrew")
        launches = await rows(c, """
            select r.run_id, r.cost_usd, r.started_at, r.finished_at, r.test,
                   array_agg(distinct m.agent) agents
            from runs r join model_calls m using (run_id)
            where r.kind = 'launch' and r.build_id is not null
            group by r.run_id having array_agg(distinct m.agent) @> %s::text[]
            order by r.started_at""", list(FULL_CREW))
        ids = [r["run_id"] for r in launches]
        split = await rows(c, """select agent, model, count(*) n, sum(cost_usd) usd from model_calls
                                 where run_id = any(%s) group by 1, 2 order by usd desc""", ids)
        checks = await rows(c, "select run_id, checks from actions where run_id = any(%s)", ids)
        follow = await rows(c, "select cost_usd from runs where kind = 'follow_up' and status = 'done'")
        tokens = await rows(c, """select run_id, sum(tokens_in) tin, sum(tokens_out) tout from model_calls
                                  where run_id = any(%s) group by 1""", ids)
        proof = (await rows(c, """select
            (select count(*) from (select stripe_session_id from orders group by 1 having count(*) > 1) x) dup_orders,
            (select count(*) from (select stock_no from orders where state = 'active' and kind = 'reservation'
                                   group by 1 having count(*) > 1) x) dup_reservations,
            (select count(*) from orders) orders,
            (select count(*) from actions a where not exists
                (select 1 from audit u where u.action_id = a.action_id)) unaudited,
            (select count(*) from actions) actions,
            (select count(*) from actions where status = 'done' and checks @> '[{"passed": false}]') shipped_blocked,
            (select count(*) from actions where status = 'done' and action in ('deploy_site', 'publish_post',
                                                                              'send_email')) shipped,
            (select count(*) from runs where kind = 'launch' and build_id is not null) live_launches"""))[0]
        daily = await rows(c, """select at::date d, count(*) n, sum(cost_usd) usd,
                                        sum(cost_usd) filter (where agent = 'gate') gate
                                 from model_calls group by 1 order by 1""")
    units = 0
    for a in checks:  # the claims layer records how many pages/posts it read: checked {"units": 14, ...}
        for chk in a["checks"] or []:
            m = re.search(r'"units": (\d+)', chk.get("rule") or "")
            if chk.get("layer") == "claims" and m:
                units += int(m.group(1))
    machine = [(r["finished_at"] - r["started_at"]).total_seconds() - await approval_wait_s(r["run_id"])
               for r in launches if r["finished_at"]]
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as h:   # the real world, not our records
        social = (await h.get(f"{LIVE_URL.rstrip('/')}/social/")).text.count('<article class="post"')
    return {"launches": launches, "split": split, "units": units, "follow": follow, "daily": daily,
            "tokens": tokens, "proof": proof, "machine": machine, "social": social, "slo": await slo_report()}


def budget(d: dict, costs: list[float]) -> list[str]:
    """Demo Day: 'your budget numbers against what you declared before you built it'."""
    p, mins = d["proof"], [m / 60 for m in d["machine"]]
    tin = [float(t["tin"]) for t in d["tokens"]]
    tout = [float(t["tout"]) for t in d["tokens"]]
    mark = lambda good: "✅" if good else "❌"
    L = ["## Budget: declared before building vs measured", "",
         "Targets from [PRD §7](PRD.md) (2026-10-06) and [DESIGN §9](../DESIGN.md) (2026-10-07), written before "
         "the first line of code. Speed targets: p95 over the last 7 days, graded by the same "
         "`slo_report()` as eval O3 ([`slo.json`](../slo.json)); fewer than 5 samples = grey, never green.", "",
         "| Declared (before building) | Target | Measured | |", "|---|---|---|---|",
         f"| AI cost per full launch | ≤ $3.00 | median ${median(costs):.2f}, worst ${max(costs):.2f} "
         f"({len(costs)} launches) | {mark(max(costs) <= LAUNCH_COST_LIMIT)} |",
         f"| Hard budget cap per run | $5.00 | enforced by the gate on every model call; a run stops cleanly at the cap (eval G5) | ✅ |",
         f"| Tokens per full launch | (no target declared) | median {median(tin):,.0f} in / {median(tout):,.0f} out | — |"]
    if mins:
        L.append(f"| Brief → live site, machine time | ≤ 15 min | median {median(mins):.1f} min, worst {max(mins):.1f} min "
                 f"(owner's approval time excluded) | {mark(max(mins) <= 15)} |")
    icon = {"green": "✅", "red": "❌", "grey": "⚪ not enough data"}
    for r in d["slo"]:
        if r["id"] == "launch":
            continue                      # shown above, from the full launches
        unit = r["unit"]
        meas = f"p95 {r['p95']:g} {unit}, worst {r['worst']:g} {unit}" if r["p95"] is not None else "—"
        scope = " (production)" if r["scope"] == "fly" else ""
        L.append(f"| {r['what']}{scope} | ≤ {r['target']:g} {unit} | {meas} · n = {r['n']} | {icon[r['stage']]} |")
    L += [f"| Ungrounded claims shipped | 0 | {p['shipped_blocked']} of {p['shipped']} shipped deploys/posts/emails "
          f"carried a failed check; planted lies blocked (eval H1–H5) | {mark(p['shipped_blocked'] == 0)} |",
          f"| Duplicate orders under replayed webhooks | 0 | {p['dup_orders']} payments with 2+ orders "
          f"(of {p['orders']} orders); {p['dup_reservations']} cars with 2+ active reservations | "
          f"{mark(p['dup_orders'] == 0 and p['dup_reservations'] == 0)} |",
          f"| Duplicate sites / posts after re-runs | 0 | {p['live_launches']} launches went live → the live site "
          f"shows {d['social']} posts (5 slots), one Vercel project | {mark(d['social'] <= 5)} |",
          f"| Actions without an audit row | 0 | {p['unaudited']} of {p['actions']} | {mark(p['unaudited'] == 0)} |",
          "| Video render cost | $0 | $0: rendered locally from the live site (Playwright + ffmpeg, no model) | ✅ |", ""]
    return L


def render(d: dict) -> str:
    L, n = [], len(d["launches"])
    costs = [float(r["cost_usd"]) for r in d["launches"]]
    total_launch = sum(costs)
    gate = sum(float(s["usd"]) for s in d["split"] if s["agent"] == "gate")
    fixed = sum(f[2] for f in FIXED)
    follow = [float(r["cost_usd"]) for r in d["follow"]]
    owner = [r for r in d["launches"] if r["run_id"] == KEEP_RUN]
    L += ["# Budget and costs: declared vs measured", "",
          f"Generated by `python -m eval.costs` on {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC from `model_calls` "
          "— every model call goes through the gate, so that table **is** the bill (eval W3 checks it "
          "equals each run's own cost counter, the one the $5 cap reads).", "",
          *budget(d, costs),
          "## What it costs, in one table", "", "| Thing | Cost | Measured on |", "|---|---:|---|",
          f"| One full launch (brand doc, 13-page site, 5 posts, email, checkout) | **${median(costs):.2f}** median "
          f"(${min(costs):.2f}–${max(costs):.2f}) | {n} launches that went live with all 4 agents |",
          f"| …of which the gate checking the agents' work | ${gate / n:.2f} per launch ({gate / total_launch:.0%}) | same |",
          f"| Checking one page or post (Haiku lists claims + Opus reviews) | ${gate / max(d['units'], 1):.4f} "
          f"| {d['units']} pages/posts checked in those launches (a refused post's retry is paid but counted once: a slight overestimate) |",
          (f"| One follow-up email to a buyer (write + check) | ${median(follow):.3f} median | {len(follow)} real follow-ups |"
           if follow else "| One follow-up email | not measured | — |"),
          f"| Keeping the agency running (Fly, both machines, always on) | **${fixed:.2f} / month** "
          f"(${fixed / 30:.2f} / day) | Fly price page, see below |",
          f"| Everything else (site, database, login, traces, email, bot check, test payments) | $0 | free plans |", "",
          f"The PRD's limit is **${LAUNCH_COST_LIMIT:.2f} per launch**; the worst launch used "
          f"{max(costs) / LAUNCH_COST_LIMIT:.0%} of it. The hard cap per run is $5.", ""]
    if owner:
        L += [f"The owner's own launch from the live console ({owner[-1]['run_id']}) cost "
              f"${float(owner[-1]['cost_usd']):.2f} — see [its trajectory](trajectories/{owner[-1]['run_id']}.md).", ""]

    L += ["## Who spends a launch's money", "",
          f"All {n} full launches together, by agent and model:", "",
          "| Agent | Model | Calls per launch | Cost per launch | Share |", "|---|---|---:|---:|---:|"]
    for s in d["split"]:
        L.append(f"| {s['agent']} | {s['model']} | {s['n'] / n:.1f} | ${float(s['usd']) / n:.3f} "
                 f"| {float(s['usd']) / total_launch:.0%} |")
    L += ["", "Reading it: the **Opus reviewer inside the gate** is the single biggest line — one Opus call "
          "per page or post. It's the price of \"no ad goes out with a claim we can't back\". "
          "The cheap layers (banned words, rules, code fact-check) run first, so Opus never reads an "
          "ad that is already refused.", ""]

    L += ["## Fixed monthly costs", "", "| Service | What we use | $ / month | Source |", "|---|---|---:|---|"]
    for svc, what, usd, src in FIXED:
        L.append(f"| {svc} | {what} | ${usd:.2f} | {f'[Fly pricing]({src})' if src.startswith('http') else src} |")
    L += [f"| **total** | | **${fixed:.2f}** | |", "",
          "Fly has no free allowance for new organisations (same page); both machines are always on so "
          "the Reserve button and the heartbeat never wait for a cold start.", "",
          "## One dealer, one month (an example, not a measurement)", "",
          "Assume 4 launches (one per week as stock changes) and 20 cars sold, each with a follow-up email:", ""]
    f_one = median(follow) if follow else 0.0
    month = fixed + 4 * median(costs) + 20 * f_one
    L += [f"${fixed:.2f} Fly + 4 × ${median(costs):.2f} launches + 20 × ${f_one:.3f} follow-ups "
          f"= **≈ ${month:.2f} / month**. Stripe's live fees on the $250 deposits would come on top; "
          "we only ran test mode, so they are not measured here.", ""]

    proj = sum(float(r["usd"]) for r in d["daily"])
    L += ["## What building it cost (models only)", "",
          "Every model call since the first one, evals and tests included:", "",
          "| Day | Model calls | Cost | of which gate checking |", "|---|---:|---:|---:|"]
    for r in d["daily"]:
        L.append(f"| {r['d']} | {r['n']} | ${float(r['usd']):.2f} | ${float(r['gate'] or 0):.2f} |")
    L += [f"| **total** | **{sum(r['n'] for r in d['daily'])}** | **${proj:.2f}** | |", "",
          "Most of this is the eval: a full `--day N` run launches the crew 2–4 times. Not included: a few "
          "direct test calls made outside the gate while building checks (≈ $0.3 in all, from the build notes).", ""]
    return "\n".join(L)


async def main() -> None:
    d = await measure()
    if not d["launches"]:
        raise SystemExit("no full launch went live: nothing to measure")
    OUT.write_text(render(d))
    print(f"{len(d['launches'])} launches, {d['units']} units → {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
