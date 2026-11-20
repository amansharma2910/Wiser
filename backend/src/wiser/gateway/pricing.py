"""The local price table, used only when the provider reports no cost.

ADR 0008 makes the provider's own ``cost`` field authoritative: OpenRouter
returns it on every response, including structured output responses, so it is
what the account was actually charged. This table exists for the case the ADR
names explicitly, a response with the field absent, and for nothing else. The
source is recorded on every ledger row so a later disagreement with the
invoice is explainable rather than mysterious.

Prices are USD per token and were read from the live OpenRouter model list on
2026-11-20, the same fetch that confirmed the identifiers in ADR 0008's
amendment. They go stale the moment the vendor changes them, which is the
whole reason they are the fallback and not the authority. A model missing from
this table prices as unknown, never as zero.
"""

from __future__ import annotations

from decimal import Decimal

# model identifier -> (prompt price per token, completion price per token)
PRICES: dict[str, tuple[Decimal, Decimal]] = {
    "anthropic/claude-sonnet-5.5": (Decimal("0.000002"), Decimal("0.00001")),
    "anthropic/claude-sonnet-5": (Decimal("0.000002"), Decimal("0.00001")),
    "anthropic/claude-haiku-5.5": (Decimal("0.0000001"), Decimal("0.0000005")),
    "anthropic/claude-haiku-4.5": (Decimal("0.000001"), Decimal("0.000005")),
    "anthropic/claude-opus-5.5": (Decimal("0.000004"), Decimal("0.00002")),
    "anthropic/claude-opus-5": (Decimal("0.000005"), Decimal("0.000025")),
}


def price(model: str, *, tokens_in: int | None, tokens_out: int | None) -> Decimal | None:
    """What the table says this call cost, or None when it cannot say.

    None is not zero. A free model genuinely costs zero and must stay
    distinguishable from a model nobody priced, which is why the caller
    records a cost source alongside the number.
    """
    entry = PRICES.get(model)
    if entry is None or tokens_in is None or tokens_out is None:
        return None
    prompt_price, completion_price = entry
    return (prompt_price * tokens_in) + (completion_price * tokens_out)
