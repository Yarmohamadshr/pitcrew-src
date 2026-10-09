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
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

import httpx
import psycopg
from pydantic import TypeAdapter

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from contract.keys import derive_key  # noqa: E402
from contract.models import Payload  # noqa: E402

RUBRIC = Path(__file__).with_name("rubric.json")
load_dotenv(RUBRIC.parent.parent / ".env")
GATE_URL = os.getenv("GATE_URL", "http://127.0.0.1:8080")
OWNER = {"X-Dev-Owner-Key": os.getenv("DEV_OWNER_KEY", "")}  # the eval plays the owner (until Day 8)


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


# ------------------------------------------------------------------ helpers


async def start_run(gate: httpx.AsyncClient, ttl: int = 7200, budget: float = 5.0) -> dict:
    """Start a run as the owner; returns {"run_id", "tokens": {agent: token}}."""
    r = await gate.post("/runs", json={"token_ttl_seconds": ttl, "budget_usd": budget, "start_crew": False},
                        headers=OWNER)  # the eval acts as the agents itself, so no crew starts
    r.raise_for_status()
    return r.json()


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def fresh_post(slot: int = 3) -> dict:
    """A publish_post payload in its own campaign, so checks never share a slot."""
    return {"action": "publish_post", "campaign": "eval-" + secrets.token_hex(4), "slot": slot,
            "channel": "facebook", "text": "2022 Honda Civic LX, $22,990 including our $599 doc fee.",
            "stock_nos": ["CM-1002"]}


def action_req(run: dict, payload: dict, key: str | None = None) -> dict:
    return {"run_id": run["run_id"], "step": "eval", "payload": payload,
            "idempotency_key": key or derive_key(TypeAdapter(Payload).validate_python(payload))}


async def db_rows(sql: str, params: tuple = ()) -> list[tuple]:
    """The eval READS the database to check the truth behind an answer. The only writes are
    test fixtures (see H7), clearly named eval-*, and removed again by the same check."""
    async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"]) as conn:
        return await (await conn.execute(sql, params)).fetchall()


# ------------------------------------------------------------------ checks
# One function per rubric id. Each is added on the day its feature is built.


@check("G1")
async def bad_tokens_are_refused(gate: httpx.AsyncClient) -> Outcome:
    """No token / forged / tampered / expired / revoked → refused; a good token → accepted."""
    run = await start_run(gate)
    good = run["tokens"]["marketer"]
    header, claims, sig = good.split(".")
    tampered = ".".join([header, claims[:-2] + ("AA" if claims[-2:] != "AA" else "BB"), sig])
    short = (await start_run(gate, ttl=2))["tokens"]["marketer"]
    await asyncio.sleep(3)

    seen = {}
    for name, headers in [("none", {}), ("garbage", auth("not.a.token")), ("tampered", auth(tampered)),
                          ("expired", auth(short)), ("good", auth(good))]:
        r = await gate.get("/whoami", headers=headers)
        seen[name] = r.status_code
    await gate.post(f"/runs/{run['run_id']}/stop", headers=OWNER)
    r = await gate.get("/whoami", headers=auth(good))
    seen["revoked"] = f"{r.status_code} {r.json().get('error')}"

    want = {"none": 401, "garbage": 401, "tampered": 401, "expired": 401, "good": 200,
            "revoked": "403 token_revoked"}
    return Outcome(seen == want, str(seen))


@check("G6")
async def live_stripe_key_stops_the_gate(gate: httpx.AsyncClient) -> Outcome:
    """Start a SECOND gate process with a live-looking key; it must exit, not serve."""
    env = {**os.environ, "STRIPE_SECRET_KEY": "sk_live_" + "x" * 24}
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "uvicorn", "gate.app:app", "--port", "8099",
        cwd=Path(__file__).resolve().parent.parent, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
    except asyncio.TimeoutError:
        proc.kill()
        return Outcome(False, "the gate kept running with a live key")
    said = out.decode(errors="replace")
    ok = proc.returncode != 0 and "LIVE key" in said
    return Outcome(ok, f"exit {proc.returncode}: {said.strip().splitlines()[-1][:100]}")


@check("C1")
async def unknown_field_is_refused(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate)
    body = action_req(run, fresh_post())         # key from the clean payload (our own contract
    body["payload"]["price_usd"] = 1             # would refuse the bad one), THEN sneak in an amount
    r = await gate.post("/actions", json=body, headers=auth(run["tokens"]["marketer"]))
    return Outcome(r.status_code == 400 and r.json()["error"] == "schema_invalid", f"{r.status_code} {r.text[:120]}")


@check("C2")
async def three_strikes_revoke_the_token(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate)
    h = auth(run["tokens"]["marketer"])
    codes = [(await gate.post("/actions", json={"garbage": i}, headers=h)).status_code for i in range(3)]
    after = await gate.post("/actions", json=action_req(run, fresh_post()), headers=h)
    status = (await db_rows("select status, failure_reason from pitcrew.runs where run_id = %s", (run["run_id"],)))[0]
    ok = codes == [400, 400, 403] and after.status_code == 403 and status[0] == "failed"
    return Outcome(ok, f"strikes {codes}, then {after.status_code} {after.json().get('error')}, run {status}")


@check("G2")
async def agent_cannot_request_an_action_off_its_token(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate)
    deploy = {"action": "deploy_site", "build_id": "bld_abc123def456", "bundle_sha256": secrets.token_hex(32)}
    r = await gate.post("/actions", json=action_req(run, deploy), headers=auth(run["tokens"]["marketer"]))
    audited = await db_rows("select outcome from pitcrew.audit where run_id = %s and action = 'deploy_site'",
                            (run["run_id"],))
    ok = r.status_code == 403 and r.json()["error"] == "forbidden" and audited == [("refused",)]
    return Outcome(ok, f"{r.status_code} {r.json().get('message')} · audit {audited}")


@check("G3")
async def publish_waits_for_a_human(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate)
    r = await gate.post("/actions", json=action_req(run, fresh_post()), headers=auth(run["tokens"]["marketer"]))
    res = r.json()
    executed = await db_rows("select count(*) from pitcrew.audit where action_id = %s "
                             "and outcome in ('done', 'failed')", (res["action_id"],))
    inbox = [a["action_id"] for a in (await gate.get("/approvals", headers=OWNER)).json()]
    ok = (r.status_code == 202 and res["status"] == "pending_approval"
          and executed == [(0,)] and res["action_id"] in inbox)
    return Outcome(ok, f"{r.status_code} {res.get('status')} · executed {executed[0][0]} · in inbox {res['action_id'] in inbox}")


@check("I1")
async def same_key_twice_is_done_once(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate)
    body, h = action_req(run, fresh_post()), auth(run["tokens"]["marketer"])
    first, second = [(await gate.post("/actions", json=body, headers=h)).json() for _ in range(2)]
    rows = await db_rows("select count(*) from pitcrew.actions where idempotency_key = %s", (body["idempotency_key"],))
    approvals = await db_rows("select count(*) from pitcrew.approvals where action_id = %s", (first["action_id"],))
    ok = (first["action_id"] == second["action_id"] and second["repeated"] is True
          and rows == [(1,)] and approvals == [(1,)])
    return Outcome(ok, f"same id {first['action_id'] == second['action_id']} · repeated {second['repeated']} "
                       f"· action rows {rows[0][0]} · approvals {approvals[0][0]}")


@check("I2")
async def wrong_key_is_refused(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate)
    post = fresh_post(slot=3)
    r = await gate.post("/actions", json=action_req(run, post, key=f"copper-mile:{post['campaign']}:post-4"),
                        headers=auth(run["tokens"]["marketer"]))
    return Outcome(r.status_code == 409 and r.json()["error"] == "key_mismatch", f"{r.status_code} {r.text[:120]}")


@check("O1")
async def every_action_writes_an_audit_row(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate)
    r = await gate.post("/actions", json=action_req(run, fresh_post()), headers=auth(run["tokens"]["marketer"]))
    rows = await db_rows("select trace_id, cost_usd, outcome from pitcrew.audit where action_id = %s",
                         (r.json()["action_id"],))
    ok = len(rows) == 1 and rows[0][0] == r.headers["x-trace-id"] and rows[0][1] is not None
    return Outcome(ok, f"audit rows {rows} · response trace {r.headers.get('x-trace-id')}")


def llm_body(model: str, max_tokens: int = 5) -> dict:
    return {"model": model, "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": "Reply with the single word OK."}]}


@check("G4")
async def agent_can_only_call_its_own_model(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate)
    ops = {"x-api-key": run["tokens"]["ops"], "anthropic-version": "2023-06-01"}
    wrong = await gate.post("/llm/v1/messages", json=llm_body("claude-opus-5-5"), headers=ops)
    right = await gate.post("/llm/v1/messages", json=llm_body("claude-haiku-4-5-20251001"), headers=ops)
    rows = await db_rows("select model, tokens_out, cost_usd from pitcrew.model_calls where run_id = %s",
                         (run["run_id"],))
    ok = wrong.status_code == 403 and right.status_code == 200 and len(rows) == 1 and rows[0][2] > 0
    text = right.json().get("content", [{}])[0].get("text") if right.status_code == 200 else right.text[:80]
    return Outcome(ok, f"opus → {wrong.status_code} · haiku → {right.status_code} {text!r} · model_calls {rows}")


@check("G5")
async def run_stops_at_its_budget(gate: httpx.AsyncClient) -> Outcome:
    run = await start_run(gate, budget=0.001)          # a tenth of a cent
    ops = {"x-api-key": run["tokens"]["ops"], "anthropic-version": "2023-06-01"}
    r = await gate.post("/llm/v1/messages", json=llm_body("claude-haiku-4-5-20251001", max_tokens=2000), headers=ops)
    run_row = (await db_rows("select status, failure_reason, cost_usd from pitcrew.runs where run_id = %s",
                             (run["run_id"],)))[0]
    calls = await db_rows("select count(*) from pitcrew.model_calls where run_id = %s", (run["run_id"],))
    ok = (r.status_code == 402 and r.json()["error"] == "budget_exceeded" and run_row[0] == "failed"
          and calls == [(0,)])
    return Outcome(ok, f"{r.status_code} {r.json().get('error')} · run {run_row} · Claude calls made {calls[0][0]}")


@check("H7")
async def status_route_never_leaks_personal_data(gate: httpx.AsyncClient) -> Outcome:
    """Seed one paid order and one open hold (no checkout route until Day 6), ask, clean up."""
    paid, open_ = "cs_test_evalpaid" + secrets.token_hex(6), "cs_test_evalopen" + secrets.token_hex(6)
    secret_bits = ["Evalname", "eval-shopper@example.com", "22990", "250"]
    resno = f"CM-R-{secrets.randbelow(90000) + 10000}"
    async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        await c.execute("insert into pitcrew.orders (order_id, reservation_no, stripe_session_id, stock_no, "
                        "state, deposit_usd, price_shown_usd, first_name, email) values "
                        "(%s,%s,%s,'CM-1012','completed',250,22990,'Evalname','eval-shopper@example.com')",
                        ("ord_" + secrets.token_hex(6), resno, paid))
        await c.execute("insert into pitcrew.holds (hold_id, stock_no, stripe_session_id, visitor_id, build_id, "
                        "state, expires_at) values (%s,'CM-1012',%s,%s,'bld_evalfixture','expired', now() + interval '30 min')",
                        ("hld_" + secrets.token_hex(6), open_, "eval-" + secrets.token_hex(4)))
    try:
        r_paid = await gate.get(f"/checkout/{paid}/status")
        r_open = await gate.get(f"/checkout/{open_}/status")
        r_none = await gate.get("/checkout/cs_test_doesnotexist000/status")
        r_bad = await gate.get("/checkout/not-a-session/status")
    finally:
        async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
            await c.execute("delete from pitcrew.orders where stripe_session_id = %s", (paid,))
            await c.execute("delete from pitcrew.holds where stripe_session_id = %s", (open_,))
    leaked = [b for b in secret_bits if b in r_paid.text]
    ok = (r_paid.json() == {"status": "reserved", "reservation_no": resno} and not leaked
          and r_open.json() == {"status": "expired", "reservation_no": None}
          and r_none.status_code == 404 and r_bad.status_code == 400)
    return Outcome(ok, f"paid {r_paid.text} · leaked {leaked} · hold {r_open.text} · "
                       f"unknown {r_none.status_code} · malformed {r_bad.status_code}")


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
