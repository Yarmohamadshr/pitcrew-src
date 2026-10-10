"""Layer 1 tests: what must be blocked, and what honest copy must pass (no false alarms)."""

import pytest

from gate.honesty.banned import check_banned

BLOCKED = [
    ("Best price guaranteed on every SUV!", "best price"),
    ("The lowest prices in Georgia.", "lowest price"),
    ("Certified pre-owned Civic", "certified"),
    ("Comes with a 90-day warranty.", "warranty"),
    ("Easy financing for everyone", "financing"),
    ("Only $299/mo", "$299/mo"),
    ("Drive it home for $350 a month", "$350 a month"),
    ("Just $2,000 down", "$2,000 down"),
    ("0% APR for qualified buyers", "APR"),
    ("Low monthly payments", "monthly payments"),
    ("60 payments and it's yours", "60 payments"),
    ("Marietta's #1 used-car lot", "#1"),
]

HONEST = [
    "2021 Toyota RAV4 XLE, 42,310 miles, $27,495 including our $599 documentation fee.",
    "Sold as-is with a free inspection report. Tax, title and registration are extra.",
    "Hold this car for 72 hours with a fully refundable $250 deposit.",
    "Honest used cars from a family lot in Marietta, Georgia, since 2009.",
    "We get new arrivals a few times a month.",
    "Open Mon–Fri 9–7, Sat 9–5. Call (404) 555-0142.",
]


@pytest.mark.parametrize("text,word", BLOCKED)
def test_blocked(text, word):
    results = check_banned(text)
    assert any(not r.passed for r in results), text
    assert word.lower() in results[0].quote.lower()  # the quote shows the offending words
    assert results[0].layer == "banned_phrase" and results[0].rule


@pytest.mark.parametrize("text", HONEST)
def test_honest_passes(text):
    results = check_banned(text)
    assert [r.passed for r in results] == [True], (text, results)


def test_repeat_counted_once():
    results = check_banned("warranty. Warranty! WARRANTY?")
    assert len(results) == 1
