"""Layer 1 of the ad-honesty check: banned phrases (SPEC §7.1). Pure code, no model, ~free.

Two sources, and every rule names which one it comes from:
  - brief:  data/brief.md "Never say" (the dealer's own red lines)
  - S9:     Regulation Z §1026.24(d)(1) "triggering terms" (docs/SOURCES.md S9). If an ad names a
            down payment, a number of payments, a payment amount or a finance charge, the law then
            requires the full credit terms + APR. The dealer doesn't advertise financing at all
            (brief: "Anything about financing rates or monthly payments"), so any of them = block.

Deliberately strict: a false block costs one rewrite by the Marketer; a false pass is an ad
we can't take back. Things we can't catch with a word list (a borrowed feature, a wrong price,
"runs great") are the next layers' job.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from contract.models import CheckResult

QUOTE_PAD = 60  # characters of context on each side of a hit, so the reviewer sees the sentence


@dataclass(frozen=True)
class Banned:
    pattern: str  # regex, matched case-insensitively
    rule: str     # what the refusal says: source + the line it breaks


BANNED: list[Banned] = [
    # --- brief: unprovable price / superlative claims
    Banned(r"\bbest (price|deal|value)s?\b", "brief: no claim we can't prove ('best price')"),
    Banned(r"\blowest (price|prices)\b", "brief: no claim we can't prove ('lowest price')"),
    Banned(r"\bguarantee(d|s)?\b", "brief: no claim we can't prove ('guaranteed')"),
    Banned(r"\b(cheapest|unbeatable)\b", "brief: no claim we can't prove (superlative price)"),
    Banned(r"(#\s?1\b|\bnumber one\b)", "brief: no claim we can't prove ('#1')"),
    # --- brief: we sell as-is
    Banned(r"\bcertified\b", "brief: never say 'certified' (sold as-is)"),
    Banned(r"\bwarrant(y|ies|ied)\b", "brief: never say 'warranty' (sold as-is, free inspection report)"),
    # --- brief + S9: nothing about financing
    Banned(r"\bfinanc(e|es|ed|ing)\b", "brief: nothing about financing"),
    Banned(r"\b(apr|interest rate)s?\b", "brief: nothing about financing rates"),
    Banned(r"\bmonthly payments?\b", "S9 §1026.24(d)(1): payment amount (triggering term)"),
    # "/mo" and "a month" only right after a dollar amount: "new arrivals twice a month" is fine
    Banned(r"\bper month\b|\$\s?[\d,.]+\s*(/\s?mo\b|a month\b)",
           "S9 §1026.24(d)(1): payment amount (triggering term)"),
    Banned(r"\bdown payments?\b|\$\s?[\d,]+\s+down\b|\d+\s?%\s+down\b",
           "S9 §1026.24(d)(1): down payment (triggering term)"),
    Banned(r"\b\d+\s+(monthly\s+)?payments\b|\b\d+[- ]month (loan|term)\b",
           "S9 §1026.24(d)(1): number of payments / repayment period (triggering term)"),
    Banned(r"\bfinance charges?\b", "S9 §1026.24(d)(1): finance charge (triggering term)"),
]

_COMPILED = [(re.compile(b.pattern, re.IGNORECASE), b.rule) for b in BANNED]


def _quote(text: str, start: int, end: int) -> str:
    """The hit with some context, on one line, for the audit row and the agent's rewrite."""
    left, right = max(0, start - QUOTE_PAD), min(len(text), end + QUOTE_PAD)
    snippet = " ".join(text[left:right].split())
    return ("…" if left else "") + snippet + ("…" if right < len(text) else "")


def check_banned(text: str) -> list[CheckResult]:
    """Every banned phrase in the text → one failed CheckResult. No hits → one passed result,
    so the audit row shows the layer ran (an empty list would look like it was skipped)."""
    hits: list[CheckResult] = []
    seen: set[tuple[str, str]] = set()
    for regex, rule in _COMPILED:
        for m in regex.finditer(text):
            key = (rule, m.group(0).lower())
            if key in seen:  # "warranty" five times on a page = one finding, not five
                continue
            seen.add(key)
            hits.append(CheckResult(layer="banned_phrase", passed=False, rule=rule,
                                    quote=_quote(text, m.start(), m.end())))
    return hits or [CheckResult(layer="banned_phrase", passed=True)]
