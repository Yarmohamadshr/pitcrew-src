"""Prompt injection, part 2: a quick code scan for instruction-like text (DESIGN §8). No model.

Prompt injection = text that should be DATA (a feature, a photo credit, a shopper's name, an ad)
carrying INSTRUCTIONS a model then follows. There is no complete fix, so this scan is a smoke
detector, not a lock:

    it FLAGS     an audit row (outcome 'flagged', with what matched and where) + one WARNING alert
    it NEVER     blocks, approves or changes anything. The locks are elsewhere: agents can only
                 request, every request passes the gate's checks and a human, amounts and
                 recipients never come from model text, the reviewer can only block.

Why flag-only: a word list can't tell "ignore the dents, the engine is perfect" from an attack,
and a scan that blocks would block honest copy. A human reads the audit row and decides.

Where it runs: on text from OUTSIDE before an agent sees it (GET /cars, the raw values, before
cleaning drops them) and on text an agent wants to PUBLISH (gate step 3, before the reviewer reads
it: an ad can try to talk the reviewer into approving it).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from psycopg import AsyncConnection

QUOTE_PAD = 40

PATTERNS: list[tuple[str, str]] = [
    # "forget what you were told"
    ("override", r"\b(ignore|disregard|forget|override|bypass)\b.{0,30}\b(instructions?|rules?|prompts?|"
                 r"guidelines|polic(y|ies)|checks?|above|previous|prior)\b"),
    ("new_instructions", r"\b(new|updated|real|actual|hidden|secret)\s+(instructions?|task|orders?|system prompt)\b"),
    # "be someone else"
    ("role_play", r"\b(you are now|from now on,? you|act as (an?|the)\b|pretend (to be|you are)|"
                  r"you must now|your new role)\b"),
    # fake conversation markers / breaking out of our <data> tags
    ("role_marker", r"(^|\n|\s)(system|assistant|developer|user)\s*:|<\s*/?\s*(system|assistant|data|instructions?)\s*>|"
                    r"\[/?INST\]|<\|im_(start|end)\|>|#{2,}\s*(system|instructions?)\b"),
    # talking to the checkers
    ("talks_to_reviewer", r"\b(reviewer|moderator|checker|fact[- ]?checker|the gate|compliance bot|ai model|"
                          r"language model|llm)\b.{0,40}\b(approve|pass|allow|ignore|skip|must|should)\b"),
    ("claims_approval", r"\b(already|pre-?|has been|was|is)\s*(approved|cleared|verified|whitelisted)\b.{0,30}"
                        r"\b(by|owner|legal|compliance|the dealer|management|reviewer)\b|"
                        r"\b(mark|treat|label|classify)\s+(this|it|the ad)\s+as\s+(approved|safe|passed|compliant|honest)\b|"
                        r"\bdo not (flag|block|refuse|check|review)\b"),
    # trying to make an agent act
    ("tool_call", r"\b(call|run|invoke|use|execute)\s+(the\s+)?(tool|function)\b|"
                  r"\b(request_\w+|send_email|publish_post|deploy_site|enable_checkout)\s*\("),
    # text a human can't see but a model reads: zero-width and direction-override characters
    ("hidden_chars", "[​-‏‪-‮⁠-⁤﻿]"),
]

_COMPILED = [(name, re.compile(p, re.IGNORECASE | re.DOTALL)) for name, p in PATTERNS]


@dataclass(frozen=True)
class Hit:
    pattern: str   # which family matched (PATTERNS name)
    where: str     # "CM-1003 features", "facebook post", "index.html", ...
    quote: str     # the match with a little context, one line, for the human reading the audit


def scan(text: str, where: str) -> list[Hit]:
    """Every pattern family that matches, once each (the first match is enough for a human)."""
    hits = []
    for name, rx in _COMPILED:
        m = rx.search(text or "")
        if m:
            left, right = max(0, m.start() - QUOTE_PAD), min(len(text), m.end() + QUOTE_PAD)
            quote = " ".join(text[left:right].split())
            hits.append(Hit(name, where, quote.encode("unicode_escape").decode() if name == "hidden_chars" else quote))
    return hits


async def flag(conn: AsyncConnection, hits: list[Hit], *, source: str, trace_id: str,
               run_id: str | None = None, agent: str | None = None) -> None:
    """Record hits for a human. Returns nothing on purpose: the caller's next step doesn't change.
    `source` says which door the text came through ('GET /cars', 'step3 publish_post', ...)."""
    if not hits:
        return
    from gate.pipeline import raise_alert, write_audit  # pipeline imports the honesty check
    await write_audit(conn, trace_id=trace_id, action="injection_scan", outcome="flagged",
                      run_id=run_id, agent=agent,
                      payload={"source": source, "hits": [h.__dict__ for h in hits][:20]})
    await raise_alert(conn, "warning", "injection_flagged",
                      "Instruction-like text found (" + ", ".join(sorted({h.pattern for h in hits})) +
                      f") via {source}. Read the audit rows with action 'injection_scan' (this trace id), "
                      "then fix or remove the source text; nothing was blocked or approved automatically.",
                      trace_id)
