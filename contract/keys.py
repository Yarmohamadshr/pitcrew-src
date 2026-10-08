"""Idempotency keys: the one correct name for each action. DESIGN §5, SPEC §4.

The key names the SLOT an action fills, never its content. A model writes different words every
run; if the key were the post's text, a re-run would make a new key and publish a sixth post.
"launch:post-3" stays the same whatever words post 3 has, so a re-run REPLACES post 3.

Shared by both sides, which is why it lives in contract/, not gate/:
  - the crew calls derive_key() to fill ActionRequest.idempotency_key
  - the gate calls check_key() and refuses a request whose key isn't the one it derives itself,
    so a buggy or tricked agent can't invent a fresh key to sneak a duplicate through.
"""

from __future__ import annotations

from contract.models import (
    ActionRequest, DeploySite, EnableCheckout, PublishPost, SendEmail, Unpublish,
)

DEALER = "copper-mile"  # one dealer (multi-tenant is out of scope, DESIGN §1)


def derive_key(payload: DeploySite | PublishPost | EnableCheckout | SendEmail | Unpublish) -> str:
    match payload:
        case DeploySite():
            # Same files → same key → nothing deployed twice. New files → a new deploy
            # of the SAME Vercel project (the project itself is fixed in config).
            return f"{DEALER}:site:{payload.bundle_sha256}"
        case PublishPost():
            return f"{DEALER}:{payload.campaign}:post-{payload.slot}"
        case EnableCheckout():
            return f"{DEALER}:checkout"
        case SendEmail(kind="launch"):
            return f"{DEALER}:{payload.campaign}:email"
        case SendEmail(kind="follow_up"):
            return f"{DEALER}:followup:{payload.order_id}"
        case Unpublish():
            return f"{DEALER}:unpublish:{payload.stock_no.lower()}"  # keys are lowercase (contract)
    raise ValueError(f"no idempotency key rule for {type(payload).__name__}")


def key_matches(request: ActionRequest) -> tuple[bool, str]:
    """(does the agent's key equal the derived one?, the derived key)."""
    expected = derive_key(request.payload)
    return request.idempotency_key == expected, expected
