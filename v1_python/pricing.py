"""Token counting and cost calculation."""

from __future__ import annotations

from v1_python import contract as c


def count_tokens(text: str) -> int:
    """Approximate tokens as ceil(code points / CHARS_PER_TOKEN). Code points, not bytes."""
    return (len(text) + c.CHARS_PER_TOKEN - 1) // c.CHARS_PER_TOKEN


def cost_microdollars(model: str, input_tokens: int, output_tokens: int) -> int:
    price = c.MODEL_PRICES[model]
    raw_cost = input_tokens * price.input_per_token + output_tokens * price.output_per_token
    # Python's round() is round-half-to-even ("banker's rounding"): round(2.5) == 2.
    return round(raw_cost)
