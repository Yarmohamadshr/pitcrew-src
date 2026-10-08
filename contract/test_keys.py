"""The idempotency key names the slot, not the content. Run: python -m pytest contract -q"""

import pytest
from pydantic import TypeAdapter

from contract.keys import derive_key, key_matches
from contract.models import ActionRequest, Payload

payload = TypeAdapter(Payload).validate_python


def post(slot=3, text="2022 Honda Civic LX, $22,990.", channel="facebook"):
    return payload({"action": "publish_post", "campaign": "launch", "slot": slot,
                    "channel": channel, "text": text, "stock_nos": ["CM-1002"]})


def test_same_slot_different_words_same_key():
    """The trap from DESIGN §5: a re-run writes new text; it must still be post 3."""
    assert derive_key(post(text="Version A")) == derive_key(post(text="Totally different B"))


def test_different_slot_different_key():
    assert derive_key(post(slot=3)) != derive_key(post(slot=4))


@pytest.mark.parametrize("body, key", [
    ({"action": "deploy_site", "build_id": "bld_abc123def456", "bundle_sha256": "a" * 64},
     "copper-mile:site:" + "a" * 64),
    ({"action": "enable_checkout"}, "copper-mile:checkout"),
    ({"action": "send_email", "kind": "launch", "campaign": "launch", "subject": "s", "body": "b"},
     "copper-mile:launch:email"),
    ({"action": "send_email", "kind": "follow_up", "order_id": "ord_abc123def456",
      "subject": "s", "body": "b"}, "copper-mile:followup:ord_abc123def456"),
    ({"action": "unpublish", "stock_no": "CM-1002", "reason": "sold"}, "copper-mile:unpublish:cm-1002"),
])
def test_every_action_has_its_rule(body, key):
    assert derive_key(payload(body)) == key


def test_every_key_fits_the_contract_pattern():
    """Derived keys must pass ActionRequest's own idempotency_key pattern (lowercase, ≤160)."""
    for p in [post(), payload({"action": "unpublish", "stock_no": "CM-1002", "reason": "sold"})]:
        ActionRequest.model_validate({"run_id": "run_abc123def456", "step": "x",
                                      "idempotency_key": derive_key(p), "payload": p.model_dump()})


def test_an_invented_key_is_caught():
    req = ActionRequest.model_validate({"run_id": "run_abc123def456", "step": "marketer.post-3",
                                        "idempotency_key": "copper-mile:launch:post-99",
                                        "payload": post().model_dump()})
    ok, expected = key_matches(req)
    assert not ok and expected == "copper-mile:launch:post-3"
