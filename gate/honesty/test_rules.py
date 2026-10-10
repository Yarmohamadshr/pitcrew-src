"""Layer 4 tests + what the gate reads from a page (no model, no database)."""

import pytest

from gate.honesty.check import visible_text
from gate.honesty.rules import check_page, check_wording


@pytest.mark.parametrize("text", ["Big sale this weekend: sale price $24,990", "$500 off every SUV",
                                  "Save $1,000 today", "10% off trucks", "Was $29,995, now $27,495",
                                  "Rebate available", "Discounted for first-time buyers"])
def test_discount_blocked(text):
    f = check_wording(text)
    assert f and "S8 Q5/Q9" in f[0].rule


@pytest.mark.parametrize("text", ["$27,495 including our $599 documentation fee",
                                  "Fully refundable $250 deposit", "Cars for sale in Marietta"])
def test_honest_wording_passes(text):
    assert check_wording(text) == []


def test_photo_without_label_blocked():
    page = '<img src="rav4.jpg" alt="Toyota RAV4"><p>2021 Toyota RAV4</p>'
    assert "S8 Q11" in check_page("index.html", page, visible_text(page))[0].rule


def test_photo_with_label_passes():
    page = '<img src="rav4.jpg" alt="Toyota RAV4"><p>Representative photo of the same model, not this exact vehicle</p>'
    assert check_page("index.html", page, visible_text(page)) == []


def test_visible_text_keeps_alt_and_meta_drops_code():
    page = ('<meta name="description" content="Honest cars since 2009"><style>.a{color:red}</style>'
            '<script>var price = 1;</script><h1>Copper&nbsp;Mile</h1><img src="x.jpg" alt="AWD RAV4">')
    text = visible_text(page)
    assert "Copper Mile" in text and "AWD RAV4" in text and "since 2009" in text
    assert "color:red" not in text and "var price" not in text
