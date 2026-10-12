"""The ad-honesty check as the gate runs it (step 3, SPEC §7). Replaces the Day-3 STUB.

What gets read, per action:
    publish_post   the post text
    send_email     subject + body
    deploy_site    every .html page of the uploaded bundle, as a visitor sees it (visible text,
                   image alt text, the meta description), loaded by sha256 = the exact files
                   the owner will approve and the deploy will publish

First, the injection scan (injection.py): an ad can carry instructions aimed at the reviewer, so
every unit (a page's whole HTML, comments included) is scanned and hits are FLAGGED for a human.
It changes nothing below: no block, no pass. If the action reaches the owner, each hit rides along
as a check (layer 'injection', passed true), like a reviewer flag, so the approval screen shows it.

Order, cheapest first, and stop at the first layer that blocks:
    1  banned.py   word list (free)             ┐ all pages; any block → refused now, so we don't
    4  rules.py    S8 wording + photo labels     ┘ pay Haiku to read an ad that must be rewritten anyway
    2  claims.py   Haiku 5.5 lists the claims   one call per page/post, in parallel
    3  facts.py    code decides each claim       against the cars table + the brief
    5  reviewer.py Opus 5.5 reads the rule texts  one call per unit, in parallel; may flag or block, must quote

The gate's own model spend goes into model_calls (agent 'gate') and the run's cost, so the budget
shows what checking costs, not only what the agents cost.
"""

from __future__ import annotations

import asyncio
import html as htmllib
import json
import re
from datetime import datetime, timezone

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from contract.models import CheckResult, SiteBundle
from gate.honesty.banned import check_banned
from gate.honesty.claims import MODEL as CLAIMS_MODEL
from gate.honesty.claims import ClaimsUnavailable, extract_claims
from gate.honesty.facts import check_facts
from gate.honesty.injection import flag, scan
from gate.honesty.reviewer import MODEL as REVIEW_MODEL
from gate.honesty.reviewer import ReviewUnavailable, review
from gate.honesty.rules import check_page, check_wording

PUBLISHES = {"publish_post", "send_email", "deploy_site"}
CAR_COLUMNS = ("stock_no, vin, year, make, model, trim, body, drivetrain, transmission, fuel, "
               "mileage, price_usd, exterior_color, seats, features, status")


def visible_text(page: str) -> str:
    """What a visitor reads: tags and scripts removed; alt text and the meta description kept
    (a search result or a screen reader shows them, so they are ads too)."""
    extra = re.findall(r'<(?:img|meta name="description")[^>]*?(?:alt|content)="([^"]*)"', page, re.I)
    body = re.sub(r"<(script|style)\b[^>]*>.*?</\1>|<[^>]+>", " ", page, flags=re.S | re.I)
    return " ".join(htmllib.unescape(" ".join([body, *extra])).split())


async def _units(conn: AsyncConnection, payload) -> list[tuple[str, str | None, str]]:
    """(where, html or None, text) for everything the action would publish."""
    if payload.action == "publish_post":
        return [(f"{payload.channel} post", None, payload.text)]
    if payload.action == "send_email":
        return [("email", None, f"{payload.subject}\n\n{payload.body}")]
    row = await (await conn.execute("select bundle from pitcrew.site_bundles where sha256 = %s",
                                    (payload.bundle_sha256,))).fetchone()
    if row is None:
        return []
    site = SiteBundle.model_validate_json(row[0])
    return [(path, page, visible_text(page)) for path, page in sorted(site.files.items())
            if path.endswith(".html")]


async def _spend(conn: AsyncConnection, run_id: str, model: str, report, trace_id: str) -> None:
    await conn.execute(
        "insert into pitcrew.model_calls (run_id, agent, model, tokens_in, tokens_out, cost_usd, ms, trace_id) "
        "values (%s,'gate',%s,%s,%s,%s,%s,%s)",
        (run_id, model, report.tokens_in, report.tokens_out, report.cost_usd, report.ms, trace_id))
    await conn.execute("update pitcrew.runs set cost_usd = cost_usd + %s where run_id = %s", (report.cost_usd, run_id))


def _at(where: str, results: list[CheckResult]) -> list[CheckResult]:
    """Say WHICH page or post broke the rule, so the agent knows what to rewrite."""
    return [r.model_copy(update={"rule": f"{where}: {r.rule}"[:200]}) for r in results]


async def honesty_check(conn: AsyncConnection, payload, settings, run_id: str, trace_id: str) -> list[CheckResult]:
    if payload.action not in PUBLISHES:
        return []
    units = await _units(conn, payload)
    if not units:
        return [CheckResult(layer="schema", passed=False, rule="nothing to check: bundle not uploaded")]
    hits = [h for where, page, text in units for h in scan(page or text, where)]
    await flag(conn, hits, source=f"step3 {payload.action}", trace_id=trace_id, run_id=run_id)
    flags = [CheckResult(layer="injection", passed=True, quote=h.quote[:500],
                         rule=f"{h.where}: flag: instruction-like text ({h.pattern}), read it before approving"[:200])
             for h in hits]

    # layers 1 + 4: free
    fails = []
    for where, page, text in units:
        fails += _at(where, [r for r in check_banned(text) if not r.passed])
        fails += _at(where, check_wording(text))
        if page is not None:
            fails += check_page(where, page, text)
    if fails:
        return fails

    # layers 2 + 3: Haiku reads every unit in parallel, code decides
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(f"select {CAR_COLUMNS} from pitcrew.cars")
        cars = {r["stock_no"]: r for r in await cur.fetchall()}
    brief = (settings.inventory_csv.parent / "brief.md").read_text()
    buyers_order = None  # a follow-up may name its buyer's reserved car + reservation no (only while active)
    if payload.action == "send_email" and payload.kind == "follow_up":
        row = await (await conn.execute("select stock_no, reservation_no from pitcrew.orders "
                                        "where order_id = %s and state = 'active'", (payload.order_id,))).fetchone()
        buyers_order = {"stock_no": row[0], "reservation_no": row[1]} if row else None
    this_year = datetime.now(timezone.utc).year
    reports = await asyncio.gather(
        *(extract_claims(text, list(cars.values()), settings.anthropic_api_key) for _, _, text in units),
        return_exceptions=True)

    for (where, _, _), report in zip(units, reports):
        if isinstance(report, ClaimsUnavailable):   # fail closed: no claim list → no publish
            fails.append(CheckResult(layer="claims", passed=False, rule=f"{where}: claim check unavailable, "
                                     f"try again ({report})"[:200]))
            continue
        if isinstance(report, BaseException):
            raise report
        await _spend(conn, run_id, CLAIMS_MODEL, report, trace_id)
        results = check_facts(report.claims, cars, brief, this_year, buyers_order=buyers_order)
        fails += _at(where, [r for r in results if not r.passed])

    if fails:
        return fails

    # layer 5: Opus reviews every unit in parallel. Flags pass (they reach the owner's approval screen).
    reviews = await asyncio.gather(*(review(text, page, settings.anthropic_api_key) for _, page, text in units),
                                   return_exceptions=True)
    verdicts = []
    for (where, _, _), rev in zip(units, reviews):
        if isinstance(rev, ReviewUnavailable):      # fail closed
            fails.append(CheckResult(layer="reviewer", passed=False,
                                     rule=f"{where}: review unavailable, try again ({rev})"[:200]))
            continue
        if isinstance(rev, BaseException):
            raise rev
        await _spend(conn, run_id, REVIEW_MODEL, rev, trace_id)
        verdicts += _at(where, [r for r in rev.results if r.rule])   # findings (block or flag)
    fails += [v for v in verdicts if not v.passed]
    if fails:
        return fails

    summary = json.dumps({"units": len(units), "claims": sum(len(r.claims) for r in reports)})
    return [CheckResult(layer="banned_phrase", passed=True), CheckResult(layer="rules", passed=True),
            CheckResult(layer="claims", passed=True, rule=f"checked {summary}"),
            CheckResult(layer="numbers", passed=True),
            *(verdicts or [CheckResult(layer="reviewer", passed=True)]), *flags]   # flags ride along to the owner
