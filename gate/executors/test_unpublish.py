"""strip_sold / leftovers on a site shaped like the site kit's output (Day 9)."""

from gate.executors.unpublish import cut_posts, leftovers, sold_stamp, strip_sold

RAV4 = {"stock_no": "CM-1001", "year": 2021, "make": "Toyota", "model": "RAV4"}
F150 = {"stock_no": "CM-1003", "year": 2019, "make": "Ford", "model": "F-150"}


def card(sid: str, title: str) -> str:
    return (f'<li class="car" id="{sid}"><img alt="{title}"><p class="price"><strong>$1</strong></p>'
            f'<h3><a href="/cars/{sid}.html">{title}</a></h3></li>')


SITE = {
    "index.html": ('<!doctype html>\n<html lang="en">\n<head>\n<meta name="pitcrew-build" content="bld_x">\n'
                   '</head><body><p class="count">3 cars on the lot right now.</p>'
                   '<h3 class="kind">SUVs</h3><ul class="cars">' + card("cm-1001", "2021 Toyota RAV4 XLE")
                   + card("cm-1002", "2022 Honda Civic LX") + '</ul>'
                   '<h3 class="kind">Trucks</h3><ul class="cars">' + card("cm-1003", "2019 Ford F-150 XLT")
                   + '</ul></body></html>'),
    "cars/cm-1001.html": "<h1>2021 Toyota RAV4 XLE</h1><p>$27,495</p>",
    "cars/cm-1002.html": "<h1>2022 Honda Civic LX</h1>",
    "cars/cm-1003.html": "<h1>2019 Ford F-150 XLT</h1>",
    "styles.css": "body{}",
}


def test_sold_card_and_page_come_down():
    out = strip_sold(SITE, [RAV4])
    assert 'id="cm-1001"' not in out["index.html"] and 'id="cm-1002"' in out["index.html"]
    assert "has been sold" in out["cars/cm-1001.html"] and "27,495" not in out["cars/cm-1001.html"]
    assert out["cars/cm-1002.html"] == SITE["cars/cm-1002.html"]
    assert "2 cars on the lot" in out["index.html"]
    assert leftovers(out, [RAV4]) == []


def test_empty_kind_section_goes_and_count_is_singular():
    out = strip_sold(SITE, [RAV4, F150])
    assert "Trucks" not in out["index.html"] and "1 car on the lot" in out["index.html"]


def test_stamp_changes_with_the_sold_set_and_is_on_the_home_page():
    one, two = strip_sold(SITE, [RAV4]), strip_sold(SITE, [RAV4, F150])
    assert f'content="{sold_stamp([RAV4])}"' in one["index.html"]
    assert sold_stamp([RAV4]) != sold_stamp([RAV4, F150])
    again = strip_sold(one, [RAV4, F150])  # a second sale on an already-cut site: one stamp, the new one
    assert again["index.html"].count('name="pitcrew-sold"') == 1 and f'content="{sold_stamp([RAV4, F150])}"' in again["index.html"]


def test_text_a_model_wrote_is_caught_not_rewritten():
    site = {**SITE, "index.html": SITE["index.html"].replace("</body>", "<p>Ask about our Toyota RAV4!</p></body>")}
    out = strip_sold(site, [RAV4])
    assert "Ask about our Toyota RAV4" in out["index.html"]           # code didn't touch the sentence
    assert leftovers(out, [RAV4]) == ["index.html: toyota rav4"]      # ...so the deploy is refused


def test_social_page_naming_a_sold_car_is_caught():
    assert leftovers({**SITE, "social/index.html": "<p>Our Toyota RAV4 is great</p>"}, [RAV4])


def test_only_posts_naming_the_sold_car_are_cut():
    page = ('<main><article class="post" data-post="a-1"><p class="where">Slot 1 · Facebook · CM-1001</p>'
            '<p class="text">Meet our RAV4</p></article>'
            '<article class="post" data-post="b-1"><p class="where">Slot 2 · Instagram · about the dealer</p>'
            '<p class="text">Come see our lot. Our Toyota RAV4 is here too.</p></article>'
            '<article class="post" data-post="c-1"><p class="where">Slot 3 · Facebook · CM-1002</p>'
            '<p class="text">2022 Honda Civic LX</p></article></main>')
    out = cut_posts(page, [RAV4])
    assert 'data-post="c-1"' in out and 'data-post="a-1"' not in out and 'data-post="b-1"' not in out
