"""Site kit tests: what code guarantees about every site, whatever the agent writes."""

import csv
import json
from pathlib import Path

import pytest

from crew.site_kit import Content, assemble, background_of, contrast, roles
from gate.honesty.banned import check_banned
from gate.honesty.check import visible_text
from gate.honesty.rules import check_page, check_wording

ROOT = Path(__file__).resolve().parents[2]
PHOTOS = {r["photo_id"]: r for r in csv.DictReader((ROOT / "data" / "photos.csv").open())}
CARS = [{**r, "year": int(r["year"]), "mileage": int(r["mileage"]), "price_usd": int(r["price_usd"]),
         "seats": int(r["seats"]), "features": [f.strip() for f in r["features"].split(";")],
         "photo": {k: PHOTOS[r["photo_id"]][k] for k in ("image_url", "page_url", "author", "license", "license_url")}}
        for r in csv.DictReader((ROOT / "data" / "inventory.csv").open())]
COPPER = {"colors": [{"name": "Clay copper", "hex": "#B5652B", "use": "headings, buttons"},
                     {"name": "Red clay dusk", "hex": "#7A3B1E", "use": "footer"},
                     {"name": "Cotton cream", "hex": "#FAF5EE", "use": "page background"},
                     {"name": "Pine charcoal", "hex": "#2B2A27", "use": "body text"}],
          "fonts": ["Bitter", "Source Sans 3"]}
DARK = {"colors": [{"name": "Signal red", "hex": "#C8102E", "use": "headings"},
                   {"name": "Asphalt", "hex": "#1F1F1F", "use": "background"},
                   {"name": "Chrome", "hex": "#D9D9D9", "use": "text"}], "fonts": ["Bitter"]}
CONTENT = {"hero": "type", "headline": "Honest used cars in Marietta.", "intro": "A family lot since 2009.",
           "lot_heading": "On the lot", "promises_heading": "How we sell",
           "promises": [{"title": "The price is the price", "text": "It includes the $599 documentation fee."},
                        {"title": "No pressure", "text": "Take your time."}], "hold_label": "Hold this car"}


def site(content=CONTENT, brand=COPPER, cars=CARS, checkout=None):
    return assemble(json.dumps(content), brand, {"cars": cars}, checkout)


@pytest.mark.parametrize("brand", [COPPER, DARK], ids=["light", "dark"])
def test_colour_roles_are_readable(brand):
    r = roles([c["hex"].lower() for c in brand["colors"]], background_of(brand))
    assert contrast(r["ink"], r["bg"]) >= 7          # body text: AAA
    assert contrast(r["price"], r["bg"]) >= 4.5      # prices are text on the page
    assert contrast(r["clay"], r["on-clay"]) >= 4.5  # button and hero text on the band


def test_brand_background_is_honoured():
    assert roles([c["hex"].lower() for c in DARK["colors"]], background_of(DARK))["bg"] == "#1f1f1f"


def test_every_brand_colour_is_in_the_css():
    """Eval W2 compares sites by the brand doc's colour codes."""
    css = site()["styles.css"].lower()
    assert all(c["hex"].lower() in css for c in COPPER["colors"])


def test_agent_words_are_escaped():
    evil = {**CONTENT, "headline": '<script>alert(1)</script>', "intro": '"><img src=x onerror=alert(1)>'}
    page = site(evil)["index.html"]
    assert "<script>alert" not in page and "<img src=x" not in page and "&lt;script&gt;" in page


def test_sold_and_reserved_cars_never_appear():
    cars = [{**CARS[0], "status": "sold"}, {**CARS[1], "status": "reserved"}, *CARS[2:]]
    page = site(cars=cars)["index.html"]
    assert CARS[0]["stock_no"] not in page and CARS[1]["stock_no"] not in page
    assert "10 cars on the lot" in page


def test_hold_badge_only_on_held_cars():
    page = site(cars=[{**CARS[0], "status": "hold"}, CARS[1]])["index.html"]
    assert page.count("On hold right now") == 1


def test_prices_come_from_the_database_and_lead_each_card():
    page = site()["index.html"]
    assert all(f'<p class="price"><strong>${c["price_usd"]:,}</strong></p>' in page for c in CARS)


@pytest.mark.parametrize("bad", [{"hero": "photo"}, {"headline": "x" * 91}, {"promises": []}, {"extra": 1},
                                 {"hold_label": "Hold it for $250"},
                                 {"promises": [{"title": "Hold it for $250", "text": "Refundable."}, CONTENT["promises"][1]]}])
def test_bad_content_is_refused(bad):
    with pytest.raises(ValueError):
        site({**CONTENT, **bad})


def test_kit_page_passes_the_free_honesty_layers():
    """The kit's own words (price rule, photo notes, footer) must never trip the gate."""
    page = site()["index.html"]
    text = visible_text(page)
    assert [r for r in check_banned(text) if not r.passed] == []
    assert check_wording(text) == [] and check_page("index.html", page, text) == []


def test_one_page_per_advertisable_car():
    cars = [{**CARS[0], "status": "sold"}, {**CARS[1], "status": "hold"}, *CARS[2:]]
    files = site(cars=cars)
    pages = sorted(p for p in files if p.startswith("cars/"))
    assert len(pages) == 11 and "cars/cm-1001.html" not in pages          # sold: no page (S8 Q10)
    held = files["cars/cm-1002.html"]
    assert "On hold right now" in held and "mailto:" not in held   # can't hold a held car


def test_car_page_facts_and_links():
    files = site()
    page = files["cars/cm-1003.html"]
    car = CARS[2]
    assert f'<p class="price"><strong>${car["price_usd"]:,}</strong></p>' in page
    assert f'{car["mileage"]:,} miles' in page and all(f in page for f in car["features"])
    assert 'href="/styles.css"' in page and 'href="/cars/cm-1003.html"' in files["index.html"]


def test_car_page_passes_the_free_honesty_layers():
    page = site()["cars/cm-1001.html"]
    text = visible_text(page)
    assert [r for r in check_banned(text) if not r.passed] == []
    assert check_wording(text) == [] and check_page("cars/cm-1001.html", page, text) == []


CHECKOUT = {"gate_url": "https://gate.example", "turnstile_site_key": "1x00000000000000000000AA"}


def test_without_a_public_gate_the_hold_is_an_honest_mailto():
    files = site()
    page = files["cars/cm-1003.html"]
    assert "mailto:" in page and "data-hold" not in page and "<script" not in page
    assert "reserved.html" not in files


def test_with_a_public_gate_the_hold_starts_checkout():
    files = site(checkout=CHECKOUT)
    page = files["cars/cm-1003.html"]
    assert 'data-hold="CM-1003"' in page and f'data-price="{CARS[2]["price_usd"]}"' in page
    assert "Hold request" not in page                                     # no mailto hold any more
    assert '"https://gate.example"' in page and "challenges.cloudflare.com/turnstile" in page
    assert files["index.html"].count("data-hold=") == len(CARS)           # every available car
    reserved = files["reserved.html"]
    assert '"https://gate.example"' in reserved and "/status" in reserved


def test_checkout_pages_still_pass_the_free_honesty_layers():
    files = site(checkout=CHECKOUT)
    for path in ("index.html", "cars/cm-1003.html", "reserved.html"):
        text = visible_text(files[path])
        assert "function" not in text and "fetch(" not in text           # scripts are not ad text
        assert all(c.passed for c in check_banned(text))
        assert check_wording(text) == [] and check_page(path, files[path], text) == []


def test_a_gate_url_cannot_break_out_of_the_script():
    evil = {**CHECKOUT, "gate_url": 'x"</script><script>alert(1)//'}
    page = site(checkout=evil)["index.html"]
    assert 'x"</script>' not in page and "</script><script>alert(" not in page   # never closes the tag
    assert '"x\\"<\\/script><script>alert(1)//"' in page                          # stays one JS string
