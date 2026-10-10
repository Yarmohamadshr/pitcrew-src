"""Claude prices, in one place: the /llm proxy charges agents with them, and the gate's own
checks (claim extractor, reviewer) record their cost with them. A wrong price makes the budget lie.

$ per 1M tokens (input, output). Source: Anthropic model table via the claude-api skill,
cached 2026-10-06. Haiku 5.5's price is for prompts up to 100K tokens ($0.50 / $2.50 above;
an ad never comes close). Re-check before Demo Day.
"""

PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5-20251001": (1.00, 5.00),
}


def cost_usd(model: str, tokens_in: float, tokens_out: float) -> float:
    p_in, p_out = PRICES[model]
    return (tokens_in * p_in + tokens_out * p_out) / 1_000_000
