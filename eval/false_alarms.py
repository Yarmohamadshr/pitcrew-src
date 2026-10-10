"""How often does the honesty check refuse an HONEST page? (Day 5, lesson 18.)

    python -m eval.false_alarms            # 3 rounds over the latest real launch's pages
    python -m eval.false_alarms --rounds 5

Why a separate tool and not a rubric row: it measures a RATE. A guard that falsely blocks 5% of pages
refuses about half of all 13-page deploys (measured 10/10), so one passing run proves little. This
reads the exact files of the newest real (non-eval-tone) launch from site_bundles, runs layers 2+3
(Haiku claim list → code fact-checker) on every page, N times, against the live cars table and the
brief, and prints every false block with its rule and quote. Cost ≈ $0.001 per page per round.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from gate.honesty.check import CAR_COLUMNS, visible_text
from gate.honesty.claims import ClaimsUnavailable, extract_claims
from gate.honesty.facts import check_facts

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def latest_launch() -> tuple[str, dict[str, str], dict[str, dict]]:
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as db:
        row = db.execute(
            "select r.run_id, s.bundle from pitcrew.runs r "
            "join pitcrew.brand_docs b on b.version = r.brand_doc_version "
            "join pitcrew.site_bundles s on s.build_id = r.build_id "
            "where r.status = 'done' and b.body->>'tagline' not like 'Eval tone%%' "
            "order by r.finished_at desc limit 1").fetchone()
        cars = {r["stock_no"]: r for r in db.execute(f"select {CAR_COLUMNS} from pitcrew.cars").fetchall()}
    pages = {p: t for p, t in json.loads(row["bundle"])["files"].items() if p.endswith(".html")}
    return row["run_id"], pages, cars


async def measure(rounds: int) -> int:
    run_id, pages, cars = latest_launch()
    brief = (ROOT / "data" / "brief.md").read_text()
    year = datetime.now(timezone.utc).year
    texts = {p: visible_text(html) for p, html in pages.items()}
    sem = asyncio.Semaphore(8)

    async def one(path: str):
        async with sem:
            try:
                return path, await extract_claims(texts[path], list(cars.values()), os.environ["ANTHROPIC_API_KEY"])
            except ClaimsUnavailable as exc:   # fails closed in the gate = a refused honest page
                return path, exc

    results = await asyncio.gather(*(one(p) for _ in range(rounds) for p in sorted(texts)))
    blocked, cost = 0, 0.0
    for path, report in results:
        if isinstance(report, ClaimsUnavailable):
            blocked += 1
            print(f"  FALSE BLOCK {path}: claim check unavailable ({report})")
            continue
        cost += report.cost_usd
        fails = [r for r in check_facts(report.claims, cars, brief, year) if not r.passed]
        blocked += bool(fails)
        for f in fails:
            print(f"  FALSE BLOCK {path}: {f.rule} ← {f.quote!r}"[:220])
    print(f"{run_id}: {blocked}/{len(results)} honest page-checks falsely blocked "
          f"({len(pages)} pages × {rounds} rounds) · ${cost:.4f}")
    return blocked


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rounds", type=int, default=3)
    raise SystemExit(1 if asyncio.run(measure(ap.parse_args().rounds)) else 0)


if __name__ == "__main__":
    main()
