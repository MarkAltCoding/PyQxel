"""What Claude charges, at base prices, for estimates before a request and for the
token use reported after one (:mod:`app.ai.metering`)."""

MODEL_PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.1, 0.5),
}
"""Dollars per million input and output tokens, by model, at base prices."""

CACHE_WRITE_PRICE: float = 1.25
"""What a token written to the prompt cache costs, as a share of an input token's price."""

CACHE_READ_PRICE: float = 0.1
"""What a token read from the prompt cache costs, as a share of an input token's price."""

WEB_SEARCH_DOLLARS: float = 0.01
"""What one web search costs: $10 for 1,000."""


def dollars(model: str, input_tokens: float, output_tokens: float = 0) -> float:
    """About what ``model`` charges for the tokens, at its base prices; an unknown model is
    priced as the dearest, so the estimate never runs low."""
    found = next(
        (price for name, price in MODEL_PRICES.items() if model.startswith(name)),
        max(MODEL_PRICES.values()),
    )
    return (input_tokens * found[0] + output_tokens * found[1]) / 1_000_000
