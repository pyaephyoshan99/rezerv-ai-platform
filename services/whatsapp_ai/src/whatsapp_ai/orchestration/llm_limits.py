"""Limits on LLM use: messages per conversation and estimated cost per studio per day.

Every message that called the LLM counts. Commands, YES/NO and numbered replies in a flow
never need it (a written explanation falls back to fixed text when a limit is reached),
so they always work. When a limit is reached, a message that needs the LLM (a written
question, or a main-menu pick answered from facts) gets no AI reply: the AI stays silent
and the response says why (suppression_reason rate_limited or llm_budget_exceeded).

`LlmLimits` holds the configured limits and the rule; `LlmLimiter` reads and counts the
usage in the shared database for the orchestrator.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from whatsapp_ai.models.domain import ConversationKey, SuppressionReason
from whatsapp_ai.models.studio import StudioPolicy
from whatsapp_ai.storage.conversation_store import ConversationStore, LlmUsageCounts

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LlmLimits:
    """The configured limits; None turns a limit off (as in tests).

    In a deployment the per-minute, per-hour and per-day limits are always set
    (config.py); only the studio budget can be left off.

    Attributes:
        messages_per_minute: LLM messages one conversation may send per clock minute.
        messages_per_hour: LLM messages one conversation may send per clock hour.
        messages_per_day: LLM messages one conversation may send per studio-local day.
        studio_daily_budget_micro_usd: Estimated LLM cost one studio may reach per
            studio-local day, in micro-dollars.
    """

    messages_per_minute: int | None = None
    messages_per_hour: int | None = None
    messages_per_day: int | None = None
    studio_daily_budget_micro_usd: int | None = None

    @property
    def is_active(self) -> bool:
        """Whether any limit is set; without one, usage is neither read nor counted."""
        return any(
            limit is not None
            for limit in (
                self.messages_per_minute,
                self.messages_per_hour,
                self.messages_per_day,
                self.studio_daily_budget_micro_usd,
            )
        )

    def reached_by(self, usage: LlmUsageCounts) -> SuppressionReason | None:
        """Return why one more LLM message is not allowed, or None when it is.

        The studio budget is checked first: it applies to every conversation of the studio.
        """
        budget = self.studio_daily_budget_micro_usd
        if budget is not None and usage.studio_cost_micro_usd_today >= budget:
            return SuppressionReason.LLM_BUDGET_EXCEEDED
        if _is_reached(usage.conversation_messages_this_minute, self.messages_per_minute):
            return SuppressionReason.RATE_LIMITED
        if _is_reached(usage.conversation_messages_this_hour, self.messages_per_hour):
            return SuppressionReason.RATE_LIMITED
        if _is_reached(usage.conversation_messages_today, self.messages_per_day):
            return SuppressionReason.RATE_LIMITED
        return None


def _is_reached(count: int, limit: int | None) -> bool:
    """Whether `count` messages already use up `limit`; never when there is no limit."""
    return limit is not None and count >= limit


class LlmLimiter:
    """Applies the LLM limits to one conversation, using the counters in the store.

    Every replica shares the counters. The orchestrator asks before the conversation graph
    runs (`blocking_reason`) and counts a message after it called the LLM (`count`).
    """

    def __init__(self, store: ConversationStore, limits: LlmLimits) -> None:
        self._store = store
        self._limits = limits

    async def blocking_reason(
        self, conversation: ConversationKey, policy: StudioPolicy, now: datetime
    ) -> SuppressionReason | None:
        """Return why this conversation may not call the LLM now, or None when it may.

        Reads nothing when no limit is set.
        """
        if not self._limits.is_active:
            return None
        usage = await self._store.load_llm_usage(conversation, studio_day(policy, now), now)
        return self._limits.reached_by(usage)

    async def count(
        self,
        conversation: ConversationKey,
        policy: StudioPolicy,
        cost_micro_usd: int,
        now: datetime,
    ) -> None:
        """Count one message that called the LLM, and its estimated cost, for the limits.

        A failure is logged, not raised: the LLM was already paid for, and failing the
        message would make the gateway retry it and pay again.
        """
        if not self._limits.is_active:
            return
        try:
            await self._store.record_llm_usage(
                conversation, studio_day(policy, now), cost_micro_usd, now
            )
        except Exception:
            logger.exception("llm_usage_recording_failed")


def studio_day(policy: StudioPolicy, now: datetime) -> str:
    """Return the studio-local date (YYYY-MM-DD) that the daily LLM budget counts against."""
    return now.astimezone(policy.zone).date().isoformat()
