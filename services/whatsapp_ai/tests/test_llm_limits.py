"""LLM limits: per-conversation rate limits and the studio's daily budget."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.llm.usage import TokenUsage
from whatsapp_ai.models.domain import SuppressionReason
from whatsapp_ai.orchestration.llm_limits import LlmLimits
from whatsapp_ai.storage.conversation_store import LlmUsageCounts

pytestmark = pytest.mark.anyio

LIMITS = LlmLimits(
    messages_per_minute=2,
    messages_per_hour=3,
    messages_per_day=4,
    studio_daily_budget_micro_usd=1000,
)


def usage(minute: int = 0, hour: int = 0, day: int = 0, cost: int = 0) -> LlmUsageCounts:
    """Usage counts: messages this minute, hour and day, and the studio's cost in micro-USD."""
    return LlmUsageCounts(minute, hour, day, cost)


# --- The rules ---------------------------------------------------------------------------


def test_usage_below_every_limit_is_allowed() -> None:
    assert LIMITS.reached_by(usage(minute=1, hour=2, day=3, cost=999)) is None


@pytest.mark.parametrize(
    ("current", "reason"),
    [
        (usage(minute=2, hour=2), SuppressionReason.RATE_LIMITED),
        (usage(minute=0, hour=3), SuppressionReason.RATE_LIMITED),
        (usage(minute=0, hour=0, day=4), SuppressionReason.RATE_LIMITED),
        (usage(cost=1000), SuppressionReason.LLM_BUDGET_EXCEEDED),
        # The studio budget wins: it applies to every conversation of the studio.
        (usage(minute=2, hour=3, cost=1000), SuppressionReason.LLM_BUDGET_EXCEEDED),
    ],
)
def test_a_reached_limit_names_its_reason(
    current: LlmUsageCounts, reason: SuppressionReason
) -> None:
    assert LIMITS.reached_by(current) is reason


def test_no_limits_are_inactive_and_allow_everything() -> None:
    limits = LlmLimits()

    assert not limits.is_active
    assert limits.reached_by(usage(minute=10**6, hour=10**6, day=10**6, cost=10**9)) is None


# --- In the pipeline ---------------------------------------------------------------------


async def limited_harness(tmp_path: Path, limits: LlmLimits) -> OrchestratorHarness:
    """A started harness with the given limits whose LLM calls each report token usage."""
    harness = await OrchestratorHarness(tmp_path, llm_limits=limits).start()
    harness.llm.usage_per_call = TokenUsage(input_tokens=600, output_tokens=80)
    return harness


def script_hours_answers(harness: OrchestratorHarness, count: int) -> None:
    """Script `count` grounded opening-hours answers."""
    for _ in range(count):
        harness.llm.classifications.append(classification("business_hours"))
        harness.llm.replies.append({"reply": "We open at 05:00 daily.", "fact_ids": ["hours_0"]})


async def test_conversation_over_the_minute_limit_gets_silence_without_an_llm_call(
    tmp_path: Path,
) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_minute=2))
    script_hours_answers(harness, 2)

    await harness.send("When do you open?")
    await harness.send("And on Sunday?")
    calls_before = len(harness.llm.calls)
    limited = await harness.send("Hello??")

    assert limited.response.type == "no_action"
    assert limited.suppression_reason == SuppressionReason.RATE_LIMITED
    assert not limited.needs_attention
    assert len(harness.llm.calls) == calls_before


async def test_commands_still_work_while_rate_limited(tmp_path: Path) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_minute=1))
    script_hours_answers(harness, 1)
    await harness.send("When do you open?")

    menu = await harness.send("MENU")
    staff = await harness.send("STAFF")

    assert menu.response.type == "text"
    assert staff.needs_attention


async def test_a_menu_pick_answered_by_the_llm_respects_the_limit(tmp_path: Path) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_minute=1))
    script_hours_answers(harness, 1)
    await harness.send("When do you open?")
    await harness.send("MENU")  # 7 = Opening hours, answered from facts by the LLM.
    calls_before = len(harness.llm.calls)

    picked = await harness.send("7")

    assert picked.response.type == "no_action"
    assert picked.suppression_reason == SuppressionReason.RATE_LIMITED
    assert len(harness.llm.calls) == calls_before


async def test_the_limit_lifts_in_the_next_minute(tmp_path: Path) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_minute=1))
    script_hours_answers(harness, 2)
    await harness.send("When do you open?")
    assert (await harness.send("Hello??")).suppression_reason == SuppressionReason.RATE_LIMITED

    harness.now += timedelta(minutes=1)
    answered = await harness.send("When do you open on Sunday?")

    assert answered.response.type == "text"


async def test_the_daily_limit_holds_across_hours(tmp_path: Path) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_day=2))
    script_hours_answers(harness, 2)
    # The harness starts at 21:30 in Singapore: three messages an hour apart, same day.
    await harness.send("When do you open?")
    harness.now += timedelta(hours=1)
    await harness.send("And on Sunday?")
    harness.now += timedelta(hours=1)
    calls_before = len(harness.llm.calls)

    limited = await harness.send("And on Monday?")

    assert limited.response.type == "no_action"
    assert limited.suppression_reason == SuppressionReason.RATE_LIMITED
    assert len(harness.llm.calls) == calls_before


async def test_the_daily_limit_lifts_at_studio_midnight_not_utc_midnight(
    tmp_path: Path,
) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_day=1))
    script_hours_answers(harness, 2)
    # 23:58 in Singapore is 15:58 UTC: the UTC day does not change at Singapore midnight.
    harness.now = datetime(2026, 11, 3, 15, 58, tzinfo=UTC)
    await harness.send("When do you open?")

    harness.now = datetime(2026, 11, 3, 15, 59, tzinfo=UTC)  # 23:59 in Singapore.
    calls_before = len(harness.llm.calls)
    before_midnight = await harness.send("And on Sunday?")
    assert before_midnight.suppression_reason == SuppressionReason.RATE_LIMITED
    assert len(harness.llm.calls) == calls_before

    harness.now = datetime(2026, 11, 3, 16, 1, tzinfo=UTC)  # 00:01 in Singapore.
    after_midnight = await harness.send("And on Monday?")
    assert after_midnight.response.type == "text"
    assert after_midnight.suppression_reason is None
    assert len(harness.llm.calls) == calls_before + 2  # Classification and reply.


async def test_the_daily_limit_counts_per_conversation_not_per_customer(
    tmp_path: Path,
) -> None:
    # A conversation is one WhatsApp number at one studio. The same verified customer
    # in another conversation has its own count; the studio budget caps the total.
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_day=1))
    script_hours_answers(harness, 2)
    await harness.send("When do you open?")

    same_conversation = await harness.send("And on Sunday?")
    other_conversation = await harness.send("When do you open?", conversation_id="conv_other")

    assert same_conversation.suppression_reason == SuppressionReason.RATE_LIMITED
    assert other_conversation.response.type == "text"


async def test_other_conversations_are_not_rate_limited(tmp_path: Path) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_minute=1))
    script_hours_answers(harness, 2)
    await harness.send("When do you open?")

    other = await harness.send("When do you open?", conversation_id="conv_other")

    assert other.response.type == "text"


async def test_studio_over_its_daily_budget_gets_silence(tmp_path: Path) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(studio_daily_budget_micro_usd=100))
    harness.llm.cost_micro_usd_per_call = 60  # Two calls per answer: 120, over the budget.
    script_hours_answers(harness, 1)
    await harness.send("When do you open?")

    other_customer = await harness.send("Hi, are you open?", conversation_id="conv_other")

    assert other_customer.suppression_reason == SuppressionReason.LLM_BUDGET_EXCEEDED


async def test_a_retried_message_is_counted_once(tmp_path: Path) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_minute=2))
    # A third answer is scripted so that, if counting broke, the third message would be
    # answered and fail the assertion below instead of running out of scripted answers.
    script_hours_answers(harness, 3)
    first = harness.build_request("When do you open?")

    await harness.orchestrator.process(first)
    await harness.orchestrator.process(first)  # Replayed from the stored response.
    second = await harness.send("And on Sunday?")
    third = await harness.send("And on Monday?")

    # Counted once: the second message still fits the limit of two...
    assert second.response.type == "text"
    # ...and counted at all: the third one is over it.
    assert third.suppression_reason == SuppressionReason.RATE_LIMITED


async def test_a_failure_to_count_usage_does_not_fail_the_reply(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    harness = await limited_harness(tmp_path, LlmLimits(messages_per_minute=5))
    script_hours_answers(harness, 1)

    async def broken_record(*_: object) -> None:
        raise RuntimeError("database unavailable")

    harness.store.record_llm_usage = broken_record  # type: ignore[method-assign]

    response = await harness.send("When do you open?")

    assert response.response.type == "text"
    assert "llm_usage_recording_failed" in caplog.messages
