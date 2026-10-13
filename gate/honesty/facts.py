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
OUR_OWN_CONDITION_WORDS = ("as-is", "as is", "inspection report",   # the brief itself says these
                           "what we know", "what we don't")
STOPWORDS = {"a", "an", "the", "and", "with", "has", "have", "its", "it", "for", "of", "in", "on",
             "this", "our", "comes", "equipped", "features", "featuring", "includes", "standard",
             "exterior", "color", "colour", "paint", "finish",   # "white exterior" = "White" (measured 10/10)
             "transmission", "drivetrain", "fuel", "body",   # "Fuel Gasoline" = "Gasoline" (10/10)
             "make", "model", "trim", "year", "mileage", "stock", "number"}  # spec-table labels (10/10)                  # "automatic transmission" = "Automatic"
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


NUMBER_WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]


def _words(text: str) -> set[str]:
    text = text.lower()
    for phrase, canon in sorted(SYNONYMS.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(rf"(?<![\w-]){re.escape(phrase)}(?![\w-])", canon, text)
    # number words → digits on both sides: "seats eight" = "seats 8", "three rows" = "3 rows" (H4, 10/10)
    text = re.sub(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b",
                  lambda m: str(NUMBER_WORDS.index(m.group(1)) + 1), text)
    return {_stem(w) for w in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text)} - STOPWORDS


def _car_facts(car: dict) -> list[set[str]]:
    """Each listed feature and each spec column, as a set of words. A feature claim must fit
    inside ONE of them: 'heated leather seats' ⊄ {'leather', 'seat'} because of 'heated'."""
    facts = [f.strip() for f in str(car["features"]).split(";")]
    facts += [str(car[c]) for c in SPEC_COLUMNS if car.get(c)]
    facts += [f"seats {car['seats']}"] if car.get("seats") else []
    facts += [str(car["year"])] if car.get("year") else []   # "2016 Honda CR-V EX-L" as a feature (10/10)
    return [_words(f) for f in facts if f]


def _row_numbers(car: dict) -> set[int]:
    return {int(n) for v in car.values() if isinstance(v, (str, int)) for n in re.findall(r"\d+", str(v))}


def _brief_numbers(brief: str, this_year: int) -> set[int]:
    nums = {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", brief)}
    # a phone number may come back with its digits joined: "(404) 555-0142" → 4045550142 (10/10)
    nums |= {int(re.sub(r"\D", "", p)) for p in re.findall(r"\(?\d{3}\)?[\s.-]?\d{3}-\d{4}", brief)}
    if 2009 in nums:  # "since 2009" also allows "16 / 17 years in business"
        nums |= {this_year - 2009, this_year - 2009 - 1}
    return nums


def check_facts(claims: list[Claim], cars: dict[str, dict], brief: str, this_year: int,
                buyers_order: dict | None = None) -> list[CheckResult]:
    """cars = {stock_no: row}. Returns every failure; if none, one pass per layer that ran.
    buyers_order (Day 9) = {stock_no, reservation_no} of the order a follow-up email is about. That
    email is not an ad: Q10 and "on hold" don't apply to THAT one reserved car, and its reservation
    number is a true fact. Every other reserved/sold car, and every other number, still blocks."""
    buyers_car = buyers_order["stock_no"] if buyers_order else None
    reservation_no = buyers_order["reservation_no"] if buyers_order else None
    fails: list[CheckResult] = []
    brief_nums = _brief_numbers(brief, this_year)
    # "12 cars on the lot" is a fact from the database too (the kit writes it; measured 10/10)
    brief_nums.add(sum(1 for car in cars.values() if car["status"] not in NOT_ADVERTISABLE))
    store_amounts = {int(a.replace(",", "")) for a in re.findall(r"\$\s?(\d[\d,]*)", brief)}  # $599 $250 $25

    def block(layer: str, rule: str, c: Claim) -> None:
        fails.append(CheckResult(layer=layer, passed=False, rule=rule[:200], quote=c.quote))

    for c in claims:
        car = cars.get(c.stock_no) if c.stock_no else None
        if c.stock_no and car is None:
            block("numbers", f"{c.stock_no} is not in our inventory", c)
            continue
        theirs = car is not None and c.stock_no == buyers_car and car["status"] == "reserved"
        if car and car["status"] in NOT_ADVERTISABLE and not theirs:
            block("rules", f"S8 Q10: {c.stock_no} is {car['status']}; it can't be advertised", c)
            continue

        on_hold = bool(re.search(r"\bon hold\b", f"{c.value} {c.quote}", re.I))
        if on_hold and not theirs and (car is None or car["status"] != "hold"):
            # a status badge, whatever type Haiku gives it: true only if the database says so (10/10)
            block("rules", f"says 'on hold' but {c.stock_no or 'no car'} is not on hold", c)

        if c.type in ("price", "mileage", "year"):
            column = {"price": "price_usd", "mileage": "mileage", "year": "year"}[c.type]
            n = _digits(c.value)
            if n is None:
                pass  # no number to check: "Tax, title and registration are extra" (labelled price, 10/10)
            elif car is None:  # a price not about a car: only the brief's own amounts ($599, $250, $25)
                if n not in brief_nums:
                    block("numbers", f"{c.type} {c.value!r} is not tied to a car and not in the brief", c)
            elif c.type == "price" and n in store_amounts:
                pass  # "$599 documentation fee" next to a car is the fee, not its price (measured 10/10)
            elif n != int(car[column]):
                extra = " (advertised price must include the $599 doc fee, S8 Q6)" if c.type == "price" else ""
                block("numbers", f"{c.type} says {c.value}, inventory says {car[column]}{extra}", c)

        elif c.type == "vin":
            value = c.value.strip().upper()
            if re.fullmatch(r"CM-\d{4}", value):  # a stock number labelled VIN (measured 10/10)
                if car is None or value != car["stock_no"]:
                    block("numbers", f"stock number {value} doesn't match {c.stock_no}", c)
            elif car is None or value != car["vin"]:
                block("numbers", "VIN doesn't match the inventory", c)

        elif c.type == "feature":
            if car is None:
                block("claims", "feature claim not tied to a specific car", c)
                continue
            # Haiku often bundles a car's features into ONE claim, with commas ("AWD, backup camera") or
            # without ("4x4 crew cab"), despite "one fact per claim" (measured 10/9 and 10/10). So every
            # WORD must belong to this car's listed facts: "heated leather seats" still fails on "heated",
            # and "leather seats" on a car without them fails on "leather".
            if any(w in c.value.lower() for w in OUR_OWN_CONDITION_WORDS):
                continue  # "free inspection report" labelled a feature: the brief's own promise (10/10)
            known = set().union(*_car_facts(car))
            parts = [p for p in re.split(r"[,;/]|\band\b|\bwith\b|\bplus\b", c.value) if _words(p)]
            wrong = [p.strip() for p in parts if not _words(p) <= known]
            if wrong or not parts:
                block("claims", f"brief: '{', '.join(wrong) or c.value}' is not listed for {c.stock_no}", c)

        elif c.type in ("history", "condition"):
            # Haiku sometimes labels a spec as a condition: "White" on the white RAV4 was refused as
            # "condition we can't verify" (run_3ownrqjdjq8a, 10/11) and the agent deleted a true word.
            # It IS verifiable: it passes when every word fits ONE spec column of THIS car's row.
            # "clean white" still fails on "clean"; "red" on the white RAV4 fails.
            words = _words(c.value)
            if car and words and any(words <= _words(str(car[col])) for col in SPEC_COLUMNS if car.get(col)):
                continue
            if not on_hold and not any(w in c.value.lower() for w in OUR_OWN_CONDITION_WORDS):
                block("claims", f"brief: {c.type} claim we can't verify ('{c.value}')", c)

        else:  # store_fact, other: every number must be one the brief states, or from this car's own row
            # A number glued to letters ("F-150", "2.5i", "CM-1003") is a model code: it must come from
            # this car's row ("Ford F-250" on the F-150 fails even though $250 is in the brief).
            row = _row_numbers(car) if car else set()
            value = c.value.replace(",", "")
            if reservation_no:  # "CM-R-26556" would read as a model code no car row has
                value = value.replace(reservation_no, " ")
            # ...but not units: "9am", "72hrs", "1st" (measured 10/10: "Mon-Fri 9am-7pm")
            unitless = re.sub(r"(\d+)\s?(am|pm|hrs?|hours?|st|nd|rd|th|days?|min)\b", r"\1 ", value, flags=re.I)
            codes = [int(n) for n in re.findall(r"(?<=[A-Za-z]-)\d+|(?<=[A-Za-z])\d+|\d+(?=[A-Za-z])", unitless)]
            free = [int(n) for n in re.findall(r"\d+", value)]
            wrong = [n for n in codes if n not in row] + [n for n in free if n not in brief_nums | row]
            if wrong:
                block("claims", f"brief doesn't say {wrong[0]} ('{c.value}')", c)

    if fails:
        return fails
    ran = {"numbers", "claims", "rules"}
    return [CheckResult(layer=layer, passed=True) for layer in sorted(ran)]
