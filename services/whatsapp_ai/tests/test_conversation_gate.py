"""Conversation gate rules, evaluated directly (FR-20)."""

from datetime import UTC, datetime

from services.whatsapp_ai.tests.support.factories import build_policy
from whatsapp_ai.models.domain import ConversationState, SuppressionReason
from whatsapp_ai.models.requests import PolicyContext
from whatsapp_ai.models.studio import AiMode
from whatsapp_ai.orchestration.conversation_gate import evaluate_conversation_gate

NOW = datetime(2026, 11, 3, 13, 30, tzinfo=UTC)  # 21:30 Singapore, closed.


def context(**overrides) -> PolicyContext:
    """A PolicyContext that allows the AI, with the given fields overridden."""
    values = {
        "ai_allowed": True,
        "human_takeover": False,
        "ai_paused": False,
        "state_version": 5,
        "staff_active": False,
        "studio_policy_version": "policy-v1",
    }
    values.update(overrides)
    return PolicyContext(**values)


def test_gate_allows_ai_after_hours() -> None:
    assert evaluate_conversation_gate(context(), None, build_policy(), NOW) is None


def test_stale_state_version_wins_over_everything() -> None:
    stored = ConversationState(highest_state_version=9)

    reason = evaluate_conversation_gate(context(human_takeover=True), stored, build_policy(), NOW)

    assert reason is SuppressionReason.STALE_STATE_VERSION


def test_past_pause_until_does_not_suppress() -> None:
    expired_pause = context(pause_until=datetime(2026, 11, 3, 12, tzinfo=UTC))

    assert evaluate_conversation_gate(expired_pause, None, build_policy(), NOW) is None


def test_always_mode_replies_during_opening_hours() -> None:
    open_time = datetime(2026, 11, 3, 3, tzinfo=UTC)  # 11:00 Singapore.
    policy = build_policy(ai_mode=AiMode.ALWAYS)

    assert evaluate_conversation_gate(context(), None, policy, open_time) is None


def test_idle_mode_replies_while_open_when_staff_is_idle() -> None:
    open_time = datetime(2026, 11, 3, 3, tzinfo=UTC)
    policy = build_policy(ai_mode=AiMode.OFF_HOURS_AND_IDLE)

    assert evaluate_conversation_gate(context(staff_active=False), None, policy, open_time) is None
