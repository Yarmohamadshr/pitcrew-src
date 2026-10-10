"""Layer 5 tests, offline: the reviewer's limits are enforced in CODE, whatever Opus answers."""

import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from gate.honesty import reviewer
from gate.honesty.reviewer import ReviewUnavailable, amounts_by_prominence, review

AD = "2021 Toyota RAV4, $27,495. Only today: three people are looking at it right now!"


def fake(monkeypatch, *, verdict=None, stop="end_turn", text=None):
    async def create(**kwargs):
        body = text if text is not None else json.dumps(verdict)
        return NS(stop_reason=stop, content=[NS(type="thinking"), NS(type="text", text=body)],
                  usage=NS(input_tokens=500, output_tokens=200))
    monkeypatch.setattr(reviewer.anthropic, "AsyncAnthropic",
                        lambda **kw: NS(beta=NS(messages=NS(create=create))))


def run(text=AD, page=None):
    return asyncio.run(review(text, page, "sk-ant-x"))


def finding(quote, rule="BRIEF"):
    return {"rule_id": rule, "quote": quote, "why": "false urgency"}


def test_pass(monkeypatch):
    fake(monkeypatch, verdict={"verdict": "pass", "findings": []})
    r = run()
    assert [(x.passed, x.rule) for x in r.results] == [(True, None)] and r.cost_usd > 0


def test_block_with_real_quote_blocks(monkeypatch):
    fake(monkeypatch, verdict={"verdict": "block", "findings": [finding("three people are looking at it right now")]})
    r = run()
    assert not r.results[0].passed and r.results[0].rule.startswith("block: BRIEF")


def test_block_with_invented_quote_is_only_a_flag(monkeypatch):
    """Opus can't block on words the ad doesn't contain."""
    fake(monkeypatch, verdict={"verdict": "block", "findings": [finding("guaranteed lowest price")]})
    r = run()
    assert all(x.passed for x in r.results) and r.results[0].rule.startswith("flag")


def test_flag_passes_but_is_recorded(monkeypatch):
    fake(monkeypatch, verdict={"verdict": "flag", "findings": [finding("Only today")]})
    r = run()
    assert r.results[0].passed and r.results[0].rule.startswith("flag: BRIEF")


@pytest.mark.parametrize("kw", [{"stop": "refusal"}, {"stop": "max_tokens"}, {"text": "not json"},
                                {"text": json.dumps({"verdict": "maybe", "findings": []})}])
def test_anything_odd_fails_closed(monkeypatch, kw):
    fake(monkeypatch, verdict={"verdict": "pass", "findings": []}, **kw)
    with pytest.raises(ReviewUnavailable):
        run()


def test_amounts_listed_most_prominent_first():
    page = "<p>Price $27,495</p><h1>Hold it for $250!</h1><span>doc fee $599</span>"
    lines = amounts_by_prominence(page).splitlines()
    assert lines[0] == "<h1> Hold it for $250!" and lines[1].startswith("<p>")
