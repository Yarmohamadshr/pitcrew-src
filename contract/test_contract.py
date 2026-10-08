"""The contract refuses what SPEC §3 says it must. Run: python -m pytest contract -q"""

import pytest
from pydantic import TypeAdapter, ValidationError

from contract.models import (
    AGENT_MODELS, ActionRequest, CheckoutRequest, CheckoutStatus, LlmProxyRequest, SendEmail,
)

RUN = "run_abc123def456"


def req(payload, key="dealer:launch:post-3"):
    return {"run_id": RUN, "step": "marketer.post-3", "idempotency_key": key, "payload": payload}


POST = {
    "action": "publish_post", "campaign": "launch", "slot": 3, "channel": "facebook",
    "text": "2022 Honda Civic LX, $22,990 including our $599 doc fee.", "stock_nos": ["CM-1002"],
}


def test_valid_post_parses_to_the_right_model():
    r = ActionRequest.model_validate(req(POST))
    assert type(r.payload).__name__ == "PublishPost"


@pytest.mark.parametrize("bad", [
    {**POST, "price_usd": 1},                      # unknown field (an amount!) → refused
    {**POST, "slot": 6},                           # out of range: only 5 post slots
    {**POST, "action": "deploy_site"},             # payload doesn't match its action
    {**POST, "stock_nos": ["CIVIC"]},              # not a stock number
    {**POST, "text": "x" * 2201},                  # too long
    {"action": "charge_card"},                     # not one of the five actions
    {"action": "model_call", "model": "claude-opus-5-5"},  # model calls use /llm, not /actions
])
def test_bad_payloads_are_refused(bad):
    with pytest.raises(ValidationError):
        ActionRequest.model_validate(req(bad))


def test_checkout_has_no_way_to_set_the_amount():
    with pytest.raises(ValidationError):
        CheckoutRequest.model_validate(
            {"build_id": "bld_abc123def456", "turnstile_token": "t", "price_shown_usd": 22990,
             "amount": 1})


def test_email_has_no_recipient_field():
    with pytest.raises(ValidationError):
        SendEmail.model_validate({"action": "send_email", "kind": "launch", "campaign": "launch",
                                  "subject": "s", "body": "b", "to": "attacker@evil.example"})


def test_email_target_must_match_kind():
    with pytest.raises(ValidationError):
        SendEmail.model_validate({"action": "send_email", "kind": "follow_up", "campaign": "launch",
                                  "subject": "s", "body": "b"})


def test_status_cannot_leak_personal_data():
    with pytest.raises(ValidationError):
        CheckoutStatus.model_validate({"status": "reserved", "email": "a@b.example"})


def test_schema_is_exportable_for_the_spec():
    schema = TypeAdapter(ActionRequest).json_schema()
    assert set(schema["$defs"]) >= {"PublishPost", "DeploySite", "Unpublish"}


ADK_BODY = {  # the exact keys google-adk 2.11 sent to the stub gate
    "model": "claude-sonnet-5-5", "max_tokens": 8192, "system": "You are the Marketer.",
    "messages": [{"role": "user", "content": "launch"}],
    "tools": [{"name": "request_publish_post", "input_schema": {"type": "object"}}],
    "tool_choice": {"type": "auto"},
}


def test_llm_proxy_accepts_what_adk_sends():
    LlmProxyRequest.model_validate(ADK_BODY)


@pytest.mark.parametrize("bad", [
    {**ADK_BODY, "model": "claude-opus-4"},        # not one of our three models
    {**ADK_BODY, "stream": True},                  # no streaming through the gate
    {**ADK_BODY, "max_tokens": 100_000},           # over the cap
    {**ADK_BODY, "metadata": {"user_id": "x"}},    # unknown field
])
def test_llm_proxy_refuses(bad):
    with pytest.raises(ValidationError):
        LlmProxyRequest.model_validate(bad)


def test_every_agent_has_exactly_one_model():
    assert set(AGENT_MODELS) == {"strategist", "web_builder", "marketer", "ops"}
