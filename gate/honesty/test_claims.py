"""Layer 2 tests, offline: every way the extractor can go wrong must FAIL CLOSED (raise), never
return an empty list that would look like "no claims, nothing to check". A fake Claude client
stands in for the real one; the real call is measured separately (see claims.py docstring)."""

import asyncio
from types import SimpleNamespace as NS

import pytest

from gate.honesty import claims
from gate.honesty.claims import ClaimsUnavailable, extract_claims


def run(*args):
    return asyncio.run(extract_claims(*args))


CARS = [{"stock_no": "CM-1001", "year": 2021, "make": "Toyota", "model": "RAV4", "trim": "XLE"}]
GOOD = {"quote": "$27,495", "type": "price", "stock_no": "CM-1001", "value": "27495"}


def fake_client(monkeypatch, *, stop="tool_use", content=None, error=None):
    async def create(**kwargs):
        if error:
            raise error
        return NS(stop_reason=stop, content=content or [],
                  usage=NS(input_tokens=600, output_tokens=100))
    monkeypatch.setattr(claims.anthropic, "AsyncAnthropic",
                        lambda **kw: NS(messages=NS(create=create)))


def tool_use(claim_list):
    return [NS(type="tool_use", input={"claims": claim_list})]


def test_good_list(monkeypatch):
    fake_client(monkeypatch, content=tool_use([GOOD]))
    report = run("ad", CARS, "sk-ant-x")
    assert report.claims[0].value == "27495" and report.cost_usd > 0


@pytest.mark.parametrize("stop", ["max_tokens", "refusal", "end_turn"])
def test_wrong_stop_blocks(monkeypatch, stop):
    fake_client(monkeypatch, stop=stop, content=tool_use([GOOD]))
    with pytest.raises(ClaimsUnavailable, match=stop):
        run("ad", CARS, "sk-ant-x")


def test_bad_schema_blocks(monkeypatch):
    fake_client(monkeypatch, content=tool_use([{**GOOD, "type": "vibes"}]))
    with pytest.raises(ClaimsUnavailable, match="schema"):
        run("ad", CARS, "sk-ant-x")


def test_no_tool_block_blocks(monkeypatch):
    fake_client(monkeypatch, content=[NS(type="text", text="no claims!")])
    with pytest.raises(ClaimsUnavailable):
        run("ad", CARS, "sk-ant-x")


def test_api_error_blocks(monkeypatch):
    fake_client(monkeypatch, error=claims.anthropic.APIConnectionError(request=NS()))
    with pytest.raises(ClaimsUnavailable, match="APIConnectionError"):
        run("ad", CARS, "sk-ant-x")


def test_too_long_blocks():
    with pytest.raises(ClaimsUnavailable, match="limit"):
        run("x" * 20_001, CARS, "sk-ant-x")


def test_catalogue_has_no_facts():
    """The extractor sees car NAMES only: it must copy the ad, not 'correct' it from the truth."""
    line = claims.catalogue([{**CARS[0], "price_usd": 27495, "features": "AWD"}])
    assert line == "CM-1001: 2021 Toyota RAV4 XLE"
