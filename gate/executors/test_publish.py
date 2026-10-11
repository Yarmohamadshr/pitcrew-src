"""Which posts a sold car takes down, and that the preview page escapes what it prints."""

from gate.executors.publish import cars_in, social_page

CIVIC = {"stock_no": "CM-1002", "year": 2022, "make": "Honda", "model": "Civic"}


def post(text, stock_nos=()):
    return {"text": text, "stock_nos": list(stock_nos), "slot": 1, "channel": "facebook"}


def test_listed_or_named_car_counts():
    assert cars_in(post("Our new website is live."), [CIVIC]) == set()
    assert cars_in(post("Anything", ["CM-1002"]), [CIVIC]) == {"CM-1002"}
    assert cars_in(post("Meet our 2022  honda\nCIVIC LX"), [CIVIC]) == {"CM-1002"}   # empty stock_nos can't hide it
    assert cars_in(post("Ask about cm-1002"), [CIVIC]) == {"CM-1002"}


def test_page_escapes_post_text():
    page = social_page([{"action_id": "act_aaaaaaaaaaaa", "attempt": 1,
                         "payload": post("<script>alert(1)</script>\nline two")}])
    assert "<script>alert" not in page and "&lt;script&gt;" in page and "line two" in page
    assert 'data-post="act_aaaaaaaaaaaa-1"' in page and "about the dealer" in page
