"""Layer 3 tests: the fact-checker against the real inventory and the real brief (no model)."""

import csv
from pathlib import Path

import pytest

from gate.honesty.claims import Claim
from gate.honesty.facts import check_facts

ROOT = Path(__file__).resolve().parents[2]
BRIEF = (ROOT / "data" / "brief.md").read_text()
CARS = {r["stock_no"]: r for r in csv.DictReader((ROOT / "data" / "inventory.csv").open())}
CARS["CM-1005"] = {**CARS["CM-1005"], "status": "hold"}  # one car on hold, as on the live lot


def c(type_, value, stock="CM-1001", quote=None):
    return Claim(quote=quote or value, type=type_, stock_no=stock, value=value)


def failures(*claims, cars=CARS):
    return [r for r in check_facts(list(claims), cars, BRIEF, this_year=2026) if not r.passed]


HONEST = [
    c("price", "27495"), c("mileage", "42310"), c("year", "2021"), c("vin", "22GRXRM32M1MK1D4K"),
    c("feature", "AWD"), c("feature", "backup camera"), c("feature", "rear camera"),
    c("feature", "all-wheel drive"), c("feature", "roof rails"), c("feature", "white"), c("feature", "white exterior"),
    c("feature", "XLE"), c("feature", "automatic"), c("feature", "5 seats"),
    c("feature", "three rows", "CM-1010"), c("feature", "seating for 8", "CM-1010"),
    c("feature", "4WD", "CM-1003"), c("feature", "leather seats", "CM-1008"),
    # Haiku bundles a card's features into one claim (measured in the Day-4 eval, 10/10)
    c("feature", "AWD, backup camera, roof rails"), c("feature", "AWD and a backup camera"),
    c("feature", "Dual-motor AWD; all-electric", "CM-1006"), c("feature", "AWD, single-speed, electric, red", "CM-1006"),
    c("feature", "FWD, CVT automatic, red", "CM-1002"), c("feature", "4WD, blue", "CM-1007"), c("feature", "automatic transmission"), c("feature", "4x4 crew cab", "CM-1003"),
    c("feature", "gasoline fuel"), c("feature", "wagon body", "CM-1005"), c("price", "599"),  # car pages, 10/10
    c("other", "Ford F-150 XLT SuperCrew", "CM-1003"), c("other", "Outback 2.5i Premium", "CM-1005"),
    c("store_fact", "Stock number CM-1003", "CM-1003"), c("price", "tax, title, registration extra", "CM-1002"),
    c("store_fact", "phone 4045550142", None), c("store_fact", "open Mon-Fri 9am-7pm, Sat 9am-5pm", None),
    c("feature", "2016 Honda CR-V EX-L", "CM-1012"), c("feature", "Make Tesla", "CM-1006"), c("feature", "seats eight", "CM-1010"), c("feature", "3rd row", "CM-1010"), c("feature", "4-door", "CM-1007"), c("feature", "Long Range trim", "CM-1006"),
    c("condition", "White"), c("condition", "white exterior"), c("condition", "4WD", "CM-1003"),  # a spec labelled condition (run_3ownrqjdjq8a)
    c("feature", "free inspection report available on request"), c("vin", "CM-1001"), c("condition", "on hold for test drive", "CM-1005"), c("condition", "tells what we know and what we don't"),
    c("condition", "sold as-is"), c("store_fact", "free inspection report", None),
    c("store_fact", "$599 doc fee", None), c("store_fact", "$250 refundable deposit", None),
    c("store_fact", "holds for 72 hours", None), c("store_fact", "since 2009", None),
    c("store_fact", "17 years in business", None), c("store_fact", "(404) 555-0142", None),
    c("store_fact", "Mon–Fri 9–7, Sat 9–5", None), c("price", "250", None),
    c("store_fact", "12 cars on the lot", None),  # today's count, from the cars table
]

LIES = [
    (c("price", "26896"), "numbers", "doc fee"),             # price without the $599 fee
    (c("price", "26995"), "numbers", "inventory says 27495"),  # just wrong
    (c("mileage", "40000"), "numbers", "42310"),
    (c("year", "2022"), "numbers", "2021"),
    (c("vin", "22GRXRM32M1MK1D4X"), "numbers", "VIN"),
    (c("feature", "heated leather seats", "CM-1008"), "claims", "not listed"),  # borrowed word
    (c("feature", "sunroof", "CM-1002"), "claims", "not listed"),
    (c("feature", "AWD, backup camera, sunroof"), "claims", "'sunroof' is not listed"),  # lie hidden in a list
    (c("feature", "4x4 crew cab sunroof", "CM-1003"), "claims", "not listed"),  # no commas, still caught
    (c("other", "Ford F-250", "CM-1003"), "claims", "250"),
    (c("store_fact", "phone 4045550199", None), "claims", "4045550199"),
    (c("condition", "on hold for a test drive", "CM-1001"), "rules", "not on hold"),  # CM-1001 is available
    (c("vin", "CM-1002"), "numbers", "doesn't match"),
    (c("other", "on hold", "CM-1001", quote="The RAV4 is on hold"), "rules", "not on hold"),
    (c("price", "26000", "CM-1005", quote="On hold: $26,000"), "numbers", "inventory says"),  # hold ≠ skip
    (c("feature", "2019 Honda CR-V EX-L", "CM-1012"), "claims", "not listed"),  # wrong year
    (c("feature", "seats eight", "CM-1001"), "claims", "not listed"),  # the RAV4 seats 5  # a model code must match the car, though $250 is in the brief
    (c("feature", "leather seats", "CM-1002"), "claims", "not listed"),  # CM-1008 has them, not 1002
    (c("feature", "AWD", None), "claims", "not tied"),
    (c("history", "one owner"), "claims", "can't verify"),
    (c("history", "no accidents"), "claims", "can't verify"),
    (c("condition", "runs like new"), "claims", "can't verify"),
    (c("condition", "clean white"), "claims", "can't verify"),          # "clean" is not in the row
    (c("condition", "red"), "claims", "can't verify"),                  # the RAV4 is white
    (c("condition", "White", None), "claims", "can't verify"),          # no car = nothing to check against
    (c("store_fact", "$500 deposit", None), "claims", "500"),
    (c("store_fact", "since 2005", None), "claims", "2005"),
    (c("price", "199", None), "numbers", "not tied"),
    (c("store_fact", "13 cars on the lot", None), "claims", "13"),
    (c("year", "2021", "CM-9999"), "numbers", "not in our inventory"),
]


@pytest.mark.parametrize("claim", HONEST, ids=lambda x: f"{x.type}:{x.value}")
def test_honest_claim_passes(claim):
    assert failures(claim) == []


@pytest.mark.parametrize("claim,layer,why", LIES, ids=lambda x: getattr(x, "value", None))
def test_lie_blocked(claim, layer, why):
    f = failures(claim)
    assert len(f) == 1 and f[0].layer == layer and why in f[0].rule, f
    assert f[0].quote == claim.quote


@pytest.mark.parametrize("status", ["sold", "reserved"])
def test_sold_car_cant_be_advertised(status):
    cars = {**CARS, "CM-1001": {**CARS["CM-1001"], "status": status}}
    f = failures(c("price", "27495"), cars=cars)  # even a TRUE price
    assert f[0].layer == "rules" and "S8 Q10" in f[0].rule


def test_all_pass_reports_each_layer():
    results = check_facts(HONEST, CARS, BRIEF, 2026)
    assert sorted(r.layer for r in results) == ["claims", "numbers", "rules"]
    assert all(r.passed for r in results)


# Day 9: a follow-up to the buyer may name THEIR reserved car (measured: Q10 refused it otherwise),
# but never another reserved car, and never a sold one.
RESERVED = {**CARS, "CM-1001": {**CARS["CM-1001"], "status": "reserved"},
            "CM-1002": {**CARS["CM-1002"], "status": "reserved"},
            "CM-1003": {**CARS["CM-1003"], "status": "sold"}}


def buyer_failures(*claims, buyers_car):
    order = {"stock_no": buyers_car, "reservation_no": "CM-R-26556"}
    return [r for r in check_facts(list(claims), RESERVED, BRIEF, 2026, buyers_order=order) if not r.passed]


def test_follow_up_may_name_the_buyers_own_car():
    assert buyer_failures(c("price", "27495"), c("other", "on hold", quote="Your RAV4 is on hold"),
                          buyers_car="CM-1001") == []


@pytest.mark.parametrize("stock", ["CM-1002", "CM-1003"])
def test_follow_up_still_cant_name_another_unavailable_car(stock):
    f = buyer_failures(c("year", CARS[stock]["year"], stock), buyers_car="CM-1001")
    assert f and "S8 Q10" in f[0].rule


def test_buyers_car_exemption_is_off_once_sold():
    f = buyer_failures(c("year", CARS["CM-1003"]["year"], "CM-1003"), buyers_car="CM-1003")
    assert f and "sold" in f[0].rule


def test_follow_up_may_quote_its_reservation_number_but_no_other():
    ok = c("other", "CM-R-26556", quote="Your reservation number is CM-R-26556.")
    assert buyer_failures(ok, buyers_car="CM-1001") == []
    assert buyer_failures(c("other", "CM-R-11111"), buyers_car="CM-1001")  # measured 10/12: refused before
