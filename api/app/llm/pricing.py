"""USD prices per 1M tokens (input, output). Local models cost 0.

Prices change; check the provider's pricing page and update this table. Unknown models
are counted as 0 and flagged in the run record as ``price_known: false``.
"""

PRICES: dict[str, tuple[float, float]] = {
    # Anthropic (first-party API)
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
    # OpenAI (verify current prices before quoting results)
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4o-mini": (0.15, 0.60),
}


def price_for(provider: str, model: str) -> tuple[float, float] | None:
    if provider in ("ollama", "fake"):
        return (0.0, 0.0)
    return PRICES.get(model)


def cost_usd(provider: str, model: str, input_tokens: int, output_tokens: int) -> tuple[float, bool]:
    p = price_for(provider, model)
    if p is None:
        return 0.0, False
    return (input_tokens * p[0] + output_tokens * p[1]) / 1_000_000, True
