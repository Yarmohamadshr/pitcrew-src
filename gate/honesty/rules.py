"""Layer 4 of the ad-honesty check: page and wording rules with a citation (SPEC §7.4, DESIGN §7).
Pure code. Each rule has an id from docs/SOURCES.md and quotes what broke it.

Already enforced elsewhere (so not repeated here):
  S8 Q2/Q6 price = full price incl. the $599 fee ............ facts.py (numbers)
  S8 Q10 no ad for a sold/reserved car ....................... facts.py (rules)
  S9 §1026.24(d) financing triggering terms .................. banned.py
Here:
  S8 Q5/Q9  no "sale", "$X off", "rebate", "discount": a price not every buyer can get
  S8 Q11    a representative photo must be labelled as one (every <img> page says so)
Not checkable by code, left to the reviewer (layer 5): S8 Q4 "the price is the most prominent
amount" depends on how the page LOOKS, not on its words.
"""

from __future__ import annotations

import re

from contract.models import CheckResult

DISCOUNT = re.compile(  # word boundaries per branch: "$500 off" starts with "$", not a word character
    r"\b(on sale|sale price|price drop|rebates?|discount(ed|s)?|clearance|markdown|marked down)\b"
    r"|\bsave \$\s?[\d,]+|\$\s?[\d,]+\s+off\b|\b\d+\s?%\s+off\b|\bwas \$\s?[\d,]+", re.IGNORECASE)
PHOTO_LABEL = re.compile(r"representative photo|not (this|the) exact (car|vehicle)|same model", re.IGNORECASE)


def check_wording(text: str) -> list[CheckResult]:
    return [CheckResult(layer="rules", passed=False, quote=_around(text, m.start(), m.end()),
                        rule="S8 Q5/Q9: no discount, sale or rebate price (not every buyer can get it)")
            for m in DISCOUNT.finditer(text)][:5]


def check_page(path: str, html: str, text: str) -> list[CheckResult]:
    """Rules that need the page itself, not only its words."""
    if re.search(r"<img\b", html, re.IGNORECASE) and not PHOTO_LABEL.search(text):
        return [CheckResult(layer="rules", passed=False, quote=None,
                            rule=f"S8 Q11: {path} shows car photos but never says they are representative")]
    return []


def _around(text: str, start: int, end: int, pad: int = 60) -> str:
    return " ".join(text[max(0, start - pad):end + pad].split())
