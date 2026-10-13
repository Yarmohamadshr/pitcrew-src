"""A trajectory: ONE run, step by step, the way it really happened. Writes docs/trajectories/<run_id>.{md,json}.

    python -m eval.trajectory run_3ownrqjdjq8a          # the learner's own launch from the live console
    python -m eval.trajectory run_vyup1c89t3kl          # a real failure (Day 7, before its fix)

The eval says IF a promise holds; a trajectory shows HOW one run went: which agent did what, which
tool it called with which arguments, what the gate checked and decided, what the owner approved,
what it cost, and where it stopped. Nothing is written by a model or by hand: two sources only,
  - our database   (runs, model_calls, actions, approvals, audit) = what the gate recorded
  - Phoenix        (the run's trace)                               = what the crew did, tool by tool
The reading of each trajectory (why it went that way, what was fixed) lives in docs/trajectories/README.md.
Cost: $0 (reads only).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from eval.eval import RUBRIC, phoenix_spans
from gate.config import load_settings
from gate.console import trace_url

OUT = RUBRIC.parent.parent / "docs" / "trajectories"
ARG_CHARS = 110                                   # tool arguments are cut here: enough to read, not a wall


def _t(v) -> datetime:
    return v if isinstance(v, datetime) else datetime.fromisoformat(v)


async def from_db(run_id: str) -> dict:
    async with await psycopg.AsyncConnection.connect(load_settings().database_url, row_factory=dict_row) as c:
        await c.execute("set search_path = pitcrew")
        q = lambda sql: c.execute(sql, (run_id,))
        run = await (await q("select * from runs where run_id = %s")).fetchone()
        if run is None:
            raise SystemExit(f"no run {run_id}")
        calls = await (await q("select agent, model, count(*) n, sum(tokens_in) tin, sum(tokens_out) tout, "
                               "sum(cost_usd) usd from model_calls where run_id = %s group by 1, 2 order by 1, 2")).fetchall()
        actions = await (await q("select action_id, agent, action, status, attempt, idempotency_key, checks, result, "
                                 "created_at, finished_at from actions where run_id = %s order by created_at")).fetchall()
        approvals = await (await q("select p.action_id, p.attempt, p.decision, p.reason, p.created_at, p.decided_at "
                                   "from approvals p join actions a using (action_id) where a.run_id = %s "
                                   "order by p.created_at")).fetchall()
        audit = await (await q("select action, outcome, agent, checks, at from audit where run_id = %s "
                               "order by at")).fetchall()
        steps = [r["step"] for r in await (await q("select step from steps where run_id = %s "
                                                   "order by finished_at")).fetchall()]
    return {"run": run, "calls": calls, "actions": actions, "approvals": approvals, "audit": audit, "steps": steps}


def crew_events(spans: list[dict], start: datetime) -> list[dict]:
    """The trace, boiled down: agents starting, tool calls (+ args, + error), gate decisions,
    and model calls collapsed into "13 × claude-haiku-5-5" when they come in a burst."""
    out: list[dict] = []
    for s in sorted(spans, key=lambda s: s["start_time"]):
        a, name = s.get("attributes") or {}, s["name"]
        at = (_t(s["start_time"]) - start).total_seconds()
        err = s.get("status_message") if s.get("status_code") == "ERROR" else None
        if name.startswith("invoke_agent "):
            out.append({"at": at, "kind": "agent", "what": name.removeprefix("invoke_agent "), "error": err})
        elif name.startswith("execute_tool ") and "(merged)" not in name:
            args = a.get("gcp.vertex.agent.tool_call_args") or a.get("tool.parameters") or ""
            out.append({"at": at, "kind": "tool", "what": name.removeprefix("execute_tool "),
                        "args": str(args)[:ARG_CHARS], "error": err})
        elif name == "gate.refused" or (name.startswith("gate.step") and err):
            out.append({"at": at, "kind": "gate", "what": name, "error": err})
        elif name.startswith("llm.call "):
            model = name.removeprefix("llm.call ")
            last = out[-1] if out else None
            if last and last["kind"] == "model" and last["what"] == model and at - last["at_last"] < 2:
                last["n"] += 1
                last["at_last"] = at
            else:
                out.append({"at": at, "at_last": at, "kind": "model", "what": model, "n": 1, "error": err})
    for e in out:
        e.pop("at_last", None)
    return out


def gate_events(db: dict, start: datetime) -> list[dict]:
    """What the gate recorded: each request, the owner's decision (+ how long it waited), the result."""
    rel = lambda v: (v - start).total_seconds()
    key_of = {a["action_id"]: a for a in db["actions"]}
    out = []
    for a in db["actions"]:
        out.append({"at": rel(a["created_at"]), "kind": "request",
                    "what": f"{a['agent']} asks: {a['action']} ({a['idempotency_key'].split(':', 1)[1][:40]})"})
    for p in db["approvals"]:
        if p["decided_at"]:
            wait = (p["decided_at"] - p["created_at"]).total_seconds()
            why = f" — \"{p['reason']}\"" if p["reason"] else ""
            out.append({"at": rel(p["decided_at"]), "kind": "owner",
                        "what": f"owner {p['decision']}s {key_of[p['action_id']]['action']} "
                                f"attempt {p['attempt']} after {wait:.0f} s{why}"})
    for r in db["audit"]:
        if r["outcome"] in ("done", "failed", "refused", "rejected", "unknown"):
            blocked = [c for c in (r["checks"] or []) if c.get("passed") is False]
            note = "; ".join(f"{c['layer']}: {c.get('rule') or ''} {c.get('quote') or ''}".strip() for c in blocked)
            out.append({"at": rel(r["at"]), "kind": "outcome",
                        "what": f"{r['action']} → {r['outcome']}" + (f" ({note[:160]})" if note else "")})
    return out


def layers(checks: list[dict]) -> str:
    return " · ".join(("✓ " if c.get("passed") else "✗ ") + c["layer"] for c in checks or []) or "—"


def render(db: dict, events: list[dict], link: str | None) -> str:
    run = db["run"]
    start, end = run["started_at"], run["finished_at"]
    took = f"{(end - start).total_seconds():.0f} s" if end else "still running"
    L = [f"# Trajectory {run['run_id']}", "",
         f"Generated by `python -m eval.trajectory {run['run_id']}` from the database + the Phoenix trace. "
         "Nothing here is written by hand; the reading is in [README.md](README.md).", "",
         "| | |", "|---|---|",
         f"| Status | **{run['status']}**" + (f" — {run['failure_reason']}" if run["failure_reason"] else "") + " |",
         f"| Started | {start:%Y-%m-%d %H:%M:%S} UTC · took {took} (owner waiting included) |",
         f"| Cost | ${run['cost_usd']:.4f} of the ${run['budget_usd']:.2f} cap |",
         f"| Brand doc | v{run['brand_doc_version']} · inventory {run['inventory_version']} |",
         f"| Live build | {run['build_id'] or '— (nothing went live)'} |",
         f"| Steps saved (resume points) | {', '.join(db['steps']) or '—'} |",
         f"| Trace | {f'[open in Phoenix]({link})' if link else run['trace_id']} |", "",
         "## Who spent what", "", "| Agent | Model | Calls | Tokens in / out | Cost |", "|---|---|---:|---:|---:|"]
    for c in db["calls"]:
        L.append(f"| {c['agent']} | {c['model']} | {c['n']} | {c['tin']:,} / {c['tout']:,} | ${c['usd']:.4f} |")
    total = sum(c["usd"] for c in db["calls"])
    L += [f"| **total** | | **{sum(c['n'] for c in db['calls'])}** | | **${total:.4f}** |", "",
          "`gate` = the gate's own honesty checks (Haiku claim extraction + the Opus reviewer), billed to the run.", "",
          "## What the gate was asked", "",
          "| Request | Attempt | Checks of the last attempt (✓ passed · ✗ blocked) | Final status | Result |", "|---|---:|---|---|---|"]
    for a in db["actions"]:
        res = a["result"] or {}
        short = res.get("url") or res.get("rejected_by_owner") or res.get("error") or json.dumps(res)[:80]
        L.append(f"| {a['agent']}: {a['action']} `{a['idempotency_key'].split(':', 1)[1]}` | {a['attempt']} "
                 f"| {layers(a['checks'])} | {a['status']} | {short} |")
    if not db["actions"]:
        L.append("| — | | | | |")
    L += ["", "## Timeline", "", "Seconds from the run's start. 🤖 agent · 🔧 tool call · 🧠 model call(s) · "
          "📨 request to the gate · 🚦 gate refusal · 👤 owner · ✅/❌ outcome.", "", "```"]
    icon = {"agent": "🤖", "tool": "🔧", "model": "🧠", "request": "📨", "gate": "🚦", "owner": "👤"}
    for e in events:
        i = icon.get(e["kind"]) or ("❌" if any(w in e["what"] for w in ("failed", "refused", "rejected", "unknown")) else "✅")
        what = e["what"] + (f" ×{e['n']}" if e.get("n", 1) > 1 else "")
        if e.get("args"):
            what += f"  {e['args']}"
        L.append(f"{e['at']:8.1f}s  {i} {what}")
        if e.get("error"):
            L.append(f"{'':12}↳ ERROR: {e['error'][:160]}")
    L += ["```", ""]
    return "\n".join(L)


async def main(run_id: str) -> None:
    db = await from_db(run_id)
    run = db["run"]
    spans = [s for s in await phoenix_spans(run["started_at"]) if s["context"]["trace_id"] == run["trace_id"]]
    events = sorted(crew_events(spans, run["started_at"]) + gate_events(db, run["started_at"]), key=lambda e: e["at"])
    link = await trace_url(run["trace_id"])
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{run_id}.md").write_text(render(db, events, link))
    (OUT / f"{run_id}.json").write_text(json.dumps({"run": run, "steps": db["steps"], "model_calls": db["calls"],
                                                    "actions": db["actions"], "approvals": db["approvals"],
                                                    "events": events, "spans": len(spans), "trace_url": link},
                                                   default=str, indent=1))
    print(f"{run_id}: {len(spans)} spans, {len(events)} events → {OUT / run_id}.md")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run_ids", nargs="+")
    for rid in p.parse_args().run_ids:
        asyncio.run(main(rid))
