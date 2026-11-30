"""Token usage and estimated cost of LLM calls, for monitoring only (never for billing).

Token counts come from the provider's `usage` block, so nothing is estimated locally.
Cost is an estimate from configured prices, in whole micro-dollars (1 USD = 1,000,000).

One customer message can make several LLM calls (classification, then the reply). The
orchestrator opens a meter per message with `track_llm_usage()`; the LLM client records
each call into whichever meter is active, and the orchestrator logs the totals.
"""

import math
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from decimal import Decimal

from rezerv_common.anthropic_usage import TokenUsage
from whatsapp_ai.models.responses import LlmUsage


@dataclass(frozen=True)
class LlmPricing:
    """USD per one million tokens.

    Cache reads and writes are priced as normal input. Prompt caching is not used, so
    this matches the bill; with caching on, the estimate would drift.
    """

    input_usd_per_million: Decimal
    output_usd_per_million: Decimal

    def cost_micro_usd(self, usage: TokenUsage) -> int:
        """Return the estimated cost of one call in micro-dollars, rounded up."""
        # USD per million tokens equals micro-dollars per token.
        exact = (
            usage.input_tokens * self.input_usd_per_million
            + usage.output_tokens * self.output_usd_per_million
        )
        return math.ceil(exact)


def micro_usd_to_usd(micro_usd: int | None) -> float | None:
    """Return micro-dollars as USD (6 decimal places); None stays None."""
    return None if micro_usd is None else round(micro_usd / 1_000_000, 6)


class LlmUsageMeter:
    """Running totals of the LLM calls made while handling one customer message."""

    def __init__(self) -> None:
        self.model: str | None = None
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost_micro_usd: int | None = None

    def record(self, model: str, usage: TokenUsage, cost_micro_usd: int | None) -> None:
        """Add one call to the totals.

        model is overwritten by each call, so it holds the last model used. The cost stays
        None until a call with a known cost is recorded.
        """
        self.model = model
        self.calls += 1
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        if cost_micro_usd is not None:
            self.cost_micro_usd = (self.cost_micro_usd or 0) + cost_micro_usd

    def summary(self) -> LlmUsage | None:
        """The response's llm_usage: None when no LLM call was made."""
        if self.model is None:
            return None
        return LlmUsage(
            model=self.model,
            calls=self.calls,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            estimated_cost_usd=micro_usd_to_usd(self.cost_micro_usd),
        )

    def log_fields(self) -> dict[str, object]:
        """Return the totals as structured log fields (llm_calls, llm_input_tokens, ...)."""
        return {
            "llm_calls": self.calls,
            "llm_input_tokens": self.input_tokens,
            "llm_output_tokens": self.output_tokens,
            "llm_cost_micro_usd": self.cost_micro_usd,
        }


_active_meter: ContextVar[LlmUsageMeter | None] = ContextVar("llm_usage_meter", default=None)


@contextmanager
def track_llm_usage() -> Generator[LlmUsageMeter]:
    """Collect the usage of every LLM call made inside this block."""
    meter = LlmUsageMeter()
    reset_token = _active_meter.set(meter)
    try:
        yield meter
    finally:
        _active_meter.reset(reset_token)


def add_to_active_meter(model: str, usage: TokenUsage, cost_micro_usd: int | None) -> None:
    """Add one call to the active meter; calls outside a meter (smoke check) are only logged."""
    meter = _active_meter.get()
    if meter is not None:
        meter.record(model, usage, cost_micro_usd)


def record_call_usage(
    model: str, usage: TokenUsage, pricing: LlmPricing | None
) -> dict[str, object]:
    """Record one call's usage in the active meter and return it as log fields.

    cost_micro_usd is None when no pricing is set.
    """
    cost_micro_usd = pricing.cost_micro_usd(usage) if pricing else None
    add_to_active_meter(model, usage, cost_micro_usd)
    return {
        "input_tokens": usage.input_tokens,
        "cached_input_tokens": usage.cached_input_tokens,
        "output_tokens": usage.output_tokens,
        "thinking_tokens": usage.thinking_tokens,
        "cost_micro_usd": cost_micro_usd,
    }
