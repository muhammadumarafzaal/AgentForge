"""Cost estimates and starting prices for the model catalog.

Prices belong to each organization's catalog and can be edited there. A model without a price has
an unknown cost, which is reported as unknown and never as zero.
"""

from dataclasses import dataclass
from decimal import Decimal

from agentforge.gateway.types import ProviderKind, Usage


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""

    input: Decimal
    output: Decimal
    cached_input: Decimal | None = None


# Anthropic first-party list prices as of 2026-12-10. Models with tiered pricing are left out
# because a single rate would understate long prompts.
DEFAULT_PRICES: dict[tuple[ProviderKind, str], Price] = {
    (ProviderKind.ANTHROPIC, model): Price(Decimal(input_), Decimal(output))
    for model, input_, output in [
        ("claude-fable-5-2", "8", "40"),
        ("claude-opus-5-6", "4", "20"),
        ("claude-opus-5-5", "4", "20"),
        ("claude-sonnet-5-6", "2", "10"),
        ("claude-sonnet-5-5", "2", "10"),
        ("claude-haiku-4-5", "1", "5"),
    ]
}


def default_price(kind: ProviderKind, model: str) -> Price | None:
    if kind is ProviderKind.MOCK:
        return Price(Decimal(0), Decimal(0))
    return DEFAULT_PRICES.get((kind, model))


def estimate_cost(price: Price | None, usage: Usage) -> Decimal | None:
    if price is None:
        return None
    cached_rate = price.input if price.cached_input is None else price.cached_input
    fresh = usage.input_tokens - usage.cached_input_tokens
    total = (
        fresh * price.input
        + usage.cached_input_tokens * cached_rate
        + usage.output_tokens * price.output
    )
    return total / Decimal(1_000_000)
