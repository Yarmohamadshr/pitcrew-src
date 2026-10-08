"""PitCrew eval: runs the checks in rubric.json against a running gate.

    python -m eval.eval                 # every check
    python -m eval.eval --day 3         # only the checks due by Day 3
    python -m eval.eval --layer gateway

How it works: rubric.json lists the promises; this file holds one function per check,
registered with @check("ID"). A check with no function yet is reported as TODO, never as a
pass. The exit code is 1 if any check FAILED, or if a check that is due (day <= --day) is still
TODO, so a script or CI can't mistake "not built" for "working".
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

import httpx

RUBRIC = Path(__file__).with_name("rubric.json")
GATE_URL = os.getenv("GATE_URL", "http://127.0.0.1:8080")


@dataclass
class Outcome:
    ok: bool
    detail: str  # what we saw, in one line; this is what you read when a check fails


CheckFn = Callable[[httpx.AsyncClient], Awaitable[Outcome]]
CHECKS: dict[str, CheckFn] = {}


def check(check_id: str) -> Callable[[CheckFn], CheckFn]:
    """Register a function as the implementation of one rubric check."""

    def register(fn: CheckFn) -> CheckFn:
        CHECKS[check_id] = fn
        return fn

    return register


# ------------------------------------------------------------------ checks
# One function per rubric id. Each is added on the day its feature is built.
# Example of the shape (C1 is implemented when the gate's step 0 exists):
#
# @check("C1")
# async def unknown_field_is_refused(gate: httpx.AsyncClient) -> Outcome:
#     r = await gate.post("/checkout/CM-1002", json={..., "amount": 1})
#     return Outcome(r.status_code == 400 and r.json()["error"] == "schema_invalid",
#                    f"{r.status_code} {r.text[:80]}")


# ------------------------------------------------------------------ runner


async def run(selected: list[dict], due_day: int | None) -> int:
    rows, failed, due_todo = [], 0, 0
    async with httpx.AsyncClient(base_url=GATE_URL, timeout=30) as gate:
        for item in selected:
            fn = CHECKS.get(item["id"])
            if fn is None:
                status, detail, ms = "TODO", "not implemented yet", 0
                if due_day is not None and item["day"] <= due_day:
                    due_todo += 1
            else:
                start = time.perf_counter()
                try:
                    out = await fn(gate)
                    status, detail = ("PASS" if out.ok else "FAIL"), out.detail
                except Exception as exc:  # a crashing check is a failing check, said loudly
                    status, detail = "FAIL", f"crashed: {type(exc).__name__}: {exc}"
                ms = int((time.perf_counter() - start) * 1000)
                failed += status == "FAIL"
            rows.append((item["id"], item["layer"], item["day"], status, ms, item["check"], detail))

    print(f"{'id':<4} {'layer':<13} {'day':>3}  {'result':<6} {'ms':>6}  check / what we saw")
    for cid, layer, day, status, ms, text, detail in rows:
        print(f"{cid:<4} {layer:<13} {day:>3}  {status:<6} {ms:>6}  {text}")
        if status != "PASS":
            print(f"{'':<36}↳ {detail}")

    counts = {s: sum(r[3] == s for r in rows) for s in ("PASS", "FAIL", "TODO")}
    print(f"\n{counts['PASS']} pass · {counts['FAIL']} fail · {counts['TODO']} todo"
          + (f" ({due_todo} of them due by day {due_day})" if due_day is not None else ""))
    return 1 if failed or due_todo else 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--day", type=int, help="only checks due by this day; TODOs among them fail the run")
    ap.add_argument("--layer", help="only checks of this layer (gateway, guardrails, ...)")
    args = ap.parse_args()

    checks = json.loads(RUBRIC.read_text())["checks"]
    unknown = set(CHECKS) - {c["id"] for c in checks}
    if unknown:  # a function for a check that isn't in the rubric = a typo or a stale id
        sys.exit(f"eval.py has checks that rubric.json doesn't list: {sorted(unknown)}")

    selected = [c for c in checks
                if (args.day is None or c["day"] <= args.day)
                and (args.layer is None or c["layer"] == args.layer)]
    sys.exit(asyncio.run(run(selected, args.day)))


if __name__ == "__main__":
    main()
