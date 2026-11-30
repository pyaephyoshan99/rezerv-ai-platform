"""Conversation gate: when the AI must stay silent (FR-20)."""

from datetime import timedelta
from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_policy
from services.whatsapp_ai.tests.support.orchestrator_harness import (
    OrchestratorHarness,
)
from whatsapp_ai.models.domain import SuppressionReason, WorkflowState
from whatsapp_ai.models.studio import AiMode

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("policy_context", "reason"),
    [
        ({"human_takeover": True}, SuppressionReason.HUMAN_TAKEOVER),
        ({"ai_paused": True}, SuppressionReason.AI_PAUSED),
        ({"pause_until": "2026-11-03T23:00:00+08:00"}, SuppressionReason.AI_PAUSED),
        ({"ai_allowed": False}, SuppressionReason.AI_NOT_ALLOWED),
        ({"business_hours_state": "open"}, SuppressionReason.STAFF_HOURS),
    ],
)
async def test_gate_suppresses_without_model(
    harness: OrchestratorHarness, policy_context: dict, reason: SuppressionReason
) -> None:
    response = await harness.send("hello", **policy_context)

    assert response.response.type == "no_action"
    assert response.response.text is None
    assert response.suppression_reason is reason
    assert not response.ai_generated
    assert harness.llm.calls == []


async def test_ai_mode_off_suppresses(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(tmp_path, policy=build_policy(ai_mode=AiMode.OFF)).start()

    response = await harness.send("hello")

    assert response.suppression_reason is SuppressionReason.AI_MODE_OFF


async def test_staff_active_suppresses_in_idle_mode_while_open(tmp_path: Path) -> None:
    policy = build_policy(ai_mode=AiMode.OFF_HOURS_AND_IDLE)
    harness = await OrchestratorHarness(tmp_path, policy=policy).start()
    harness.now -= timedelta(hours=3)  # 18:30 local: open.

    response = await harness.send("hello", staff_active=True)

    assert response.suppression_reason is SuppressionReason.STAFF_ACTIVE


async def test_stale_state_version_keeps_pending_menu(harness: OrchestratorHarness) -> None:
    await harness.send("MENU", state_version=20)

    stale = await harness.send("1", state_version=19)
    stored = await harness.store.load_state(
        harness.build_request("x").conversation_key, harness.now
    )

    assert stale.suppression_reason is SuppressionReason.STALE_STATE_VERSION
    assert stored.state.workflow_state is WorkflowState.AWAITING_MENU_SELECTION
    assert stored.state.highest_state_version == 20


async def test_staff_hours_silence_keeps_pending_menu(harness: OrchestratorHarness) -> None:
    # Only staff ownership (takeover, pause) drops a pending step; other silences keep it.
    await harness.send("MENU")

    await harness.send("1", business_hours_state="open")
    stored = await harness.store.load_state(
        harness.build_request("x").conversation_key, harness.now
    )

    assert stored.state.workflow_state is WorkflowState.AWAITING_MENU_SELECTION


async def test_takeover_drops_pending_menu(harness: OrchestratorHarness) -> None:
    await harness.send("MENU")

    await harness.send("1", human_takeover=True)
    stored = await harness.store.load_state(
        harness.build_request("x").conversation_key, harness.now
    )

    assert stored.state.workflow_state is WorkflowState.IDLE
    assert stored.state.offered_choices == []


async def test_response_echoes_observed_state_version(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("hi", state_version=31)

    assert response.state_version == 31
