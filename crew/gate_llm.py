"""claude(agent, token): the "brain" each crew agent talks to. SPEC §10.2.

ADK can talk to Claude through its built-in AnthropicLlm, which uses the normal Anthropic client.
We give that client two changes:

    base_url = the gate's /llm route   instead of api.anthropic.com
    api_key  = this agent's capability token   instead of a real Anthropic key

So every model call the crew makes lands at the gate first. The gate checks the token, checks
that this agent is calling its own model, reserves the cost against the run's budget, and only
then calls Claude with the real key. The crew process never sees that key; it isn't even in
its environment.
"""

from __future__ import annotations

import os

from anthropic import AsyncAnthropic
from google.adk.models.anthropic_llm import AnthropicLlm

from contract.models import AGENT_MODELS

GATE_URL = os.getenv("GATE_URL", "http://127.0.0.1:8080").rstrip("/")


def claude(agent: str, token: str) -> AnthropicLlm:
    """The Claude model for `agent`, reached through the gate with `token` as the key."""
    if agent not in AGENT_MODELS:
        raise ValueError(f"unknown agent {agent!r}; known: {sorted(AGENT_MODELS)}")
    if os.getenv("ANTHROPIC_API_KEY"):
        # Fail loud: if the real key ever leaks into the crew's environment, a bug could use it
        # and skip the gate's budget and model checks. Better to refuse to start.
        raise RuntimeError("ANTHROPIC_API_KEY is set in the crew's environment; only the gate may hold it")
    return AnthropicLlm(
        model=AGENT_MODELS[agent],
        client=AsyncAnthropic(base_url=f"{GATE_URL}/llm", api_key=token, max_retries=1),
    )
