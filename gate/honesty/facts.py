"""Layer 3 of the ad-honesty check: the fact-checker (SPEC §7.2–7.4). Pure code, no model.

Takes the claim list from claims.py (Haiku) and decides every claim against the truth:
  - the cars table: price, mileage, year, VIN, features, status (DESIGN §7 "Numbers")
  - the dealer brief: store facts (fee, deposit, hours, since 2009 …)

    claim type           passes only if …                                  layer
    price/mileage/year   equals that car's row EXACTLY (price incl. $599)   numbers   S8 Q2, Q6
    vin                  equals that car's VIN                              numbers
    feature              every word is in ONE listed fact for that car      claims    brief: no feature not listed
    history/condition    never (we can't verify them), except our own      claims    brief: say what we know
                         "as-is" + "free inspection report"
    store_fact / other   every number in it appears in the brief, or is     claims
                         today's car count from the cars table
    any claim            its car is not sold/reserved                       rules     S8 Q10

Strict on purpose: an honest feature worded differently ("rear camera") still passes through the
synonym list; anything else is blocked and the agent rewrites it closer to the inventory wording.
A wrong block costs one rewrite; a wrong pass is a misleading ad.
"""

from __future__ import annotations

import re

from contract.models import CheckResult
from gate.honesty.claims import Claim

SPEC_COLUMNS = ["make", "model", "trim", "body", "drivetrain", "transmission", "fuel", "exterior_color"]
NOT_ADVERTISABLE = {"sold", "reserved"}                   # "hold" = a visitor's 30-min checkout hold
OUR_OWN_CONDITION_WORDS = ("as-is", "as is", "inspection report")  # the brief itself says these
STOPWORDS = {"a", "an", "the", "and", "with", "has", "have", "its", "it", "for", "of", "in", "on",
             "this", "our", "comes", "equipped", "features", "featuring", "includes", "standard",
             "exterior", "color", "colour", "paint", "finish",   # "white exterior" = "White" (measured 10/10)
             "transmission", "drivetrain"}                  # "automatic transmission" = "Automatic"
SYNONYMS = {  # phrase → the inventory's wording
    "all wheel drive": "awd", "all-wheel drive": "awd", "4wd": "4x4", "four wheel drive": "4x4",
    "four-wheel drive": "4x4", "rear camera": "backup camera", "rearview camera": "backup camera",
    "rear view camera": "backup camera", "reverse camera": "backup camera", "electric": "all-electric",
    "ev": "all-electric", "3 rows": "three rows", "third row": "three rows", "3rd row": "three rows",
    "4 doors": "four doors", "4-door": "four doors", "seating for 8": "seats 8", "8 seats": "seats 8",
    "8 passenger": "seats 8", "8-passenger": "seats 8",
}


def _digits(value: str) -> int | None:
    """'$27,495' → 27495 · '27495.00' → 27495 · 'none' → None."""
    m = re.search(r"\d[\d,]*", value)
    return int(m.group(0).replace(",", "")) if m else None


def _stem(word: str) -> str:
    for end in ("ing", "s"):
        if word.endswith(end) and len(word) > len(end) + 2:
            return word[: -len(end)]
    return word


def _words(text: str) -> set[str]:
    text = text.lower()
    for phrase, canon in sorted(SYNONYMS.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", canon, text)
    return {_stem(w) for w in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text)} - STOPWORDS


def _car_facts(car: dict) -> list[set[str]]:
    """Each listed feature and each spec column, as a set of words. A feature claim must fit
    inside ONE of them: 'heated leather seats' ⊄ {'leather', 'seat'} because of 'heated'."""
    facts = [f.strip() for f in str(car["features"]).split(";")]
    facts += [str(car[c]) for c in SPEC_COLUMNS if car.get(c)]
    facts += [f"seats {car['seats']}"] if car.get("seats") else []
    return [_words(f) for f in facts if f]


def _brief_numbers(brief: str, this_year: int) -> set[int]:
    nums = {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", brief)}
    if 2009 in nums:  # "since 2009" also allows "16 / 17 years in business"
        nums |= {this_year - 2009, this_year - 2009 - 1}
    return nums


def check_facts(claims: list[Claim], cars: dict[str, dict], brief: str, this_year: int) -> list[CheckResult]:
    """cars = {stock_no: row}. Returns every failure; if none, one pass per layer that ran."""
    fails: list[CheckResult] = []
    brief_nums = _brief_numbers(brief, this_year)
    # "12 cars on the lot" is a fact from the database too (the kit writes it; measured 10/10)
    brief_nums.add(sum(1 for car in cars.values() if car["status"] not in NOT_ADVERTISABLE))

    def block(layer: str, rule: str, c: Claim) -> None:
        fails.append(CheckResult(layer=layer, passed=False, rule=rule[:200], quote=c.quote))

    for c in claims:
        car = cars.get(c.stock_no) if c.stock_no else None
        if c.stock_no and car is None:
            block("numbers", f"{c.stock_no} is not in our inventory", c)
            continue
        if car and car["status"] in NOT_ADVERTISABLE:
            block("rules", f"S8 Q10: {c.stock_no} is {car['status']}; it can't be advertised", c)
            continue

        if c.type in ("price", "mileage", "year"):
            column = {"price": "price_usd", "mileage": "mileage", "year": "year"}[c.type]
            n = _digits(c.value)
            if car is None:  # a price not about a car: only the brief's own amounts ($599, $250, $25)
                if n is None or n not in brief_nums:
                    block("numbers", f"{c.type} {c.value!r} is not tied to a car and not in the brief", c)
            elif n != int(car[column]):
                extra = " (advertised price must include the $599 doc fee, S8 Q6)" if c.type == "price" else ""
                block("numbers", f"{c.type} says {c.value}, inventory says {car[column]}{extra}", c)

        elif c.type == "vin":
            if car is None or c.value.strip().upper() != car["vin"]:
                block("numbers", "VIN doesn't match the inventory", c)

        elif c.type == "feature":
            if car is None:
                block("claims", "feature claim not tied to a specific car", c)
                continue
            # Haiku often bundles a card's features into ONE claim ("AWD, backup camera, roof rails")
            # despite "one fact per claim" (measured, Day-4 eval 10/10): check each part on its own.
            facts = _car_facts(car)
            parts = [p for p in re.split(r"[,;/]|\band\b|\bwith\b|\bplus\b", c.value) if _words(p)]
            wrong = [p.strip() for p in parts if not any(_words(p) <= fact for fact in facts)]
            if wrong or not parts:
                block("claims", f"brief: '{', '.join(wrong) or c.value}' is not listed for {c.stock_no}", c)

        elif c.type in ("history", "condition"):
            if not any(w in c.value.lower() for w in OUR_OWN_CONDITION_WORDS):
                block("claims", f"brief: {c.type} claim we can't verify ('{c.value}')", c)

        else:  # store_fact, other: every number must be one the brief states
            wrong = [n for n in map(int, re.findall(r"\d+", c.value.replace(",", ""))) if n not in brief_nums]
            if wrong:
                block("claims", f"brief doesn't say {wrong[0]} ('{c.value}')", c)

    if fails:
        return fails
    ran = {"numbers", "claims", "rules"}
    return [CheckResult(layer=layer, passed=True) for layer in sorted(ran)]
