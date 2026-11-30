"""Studio policy checks, deduplication, ordering, deadlines and channels."""

import asyncio
from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.orchestrator_harness import (
    CHOICE_NOT_UNDERSTOOD,
    OrchestratorHarness,
)
from whatsapp_ai.models.domain import AttentionReason, Intent, SuppressionReason, WorkflowState
from whatsapp_ai.orchestration.orchestrator import MessageRejectedError, RejectionReason

pytestmark = pytest.mark.anyio


async def test_unknown_studio_is_rejected(harness: OrchestratorHarness) -> None:
    request = harness.build_request("hi").model_copy(update={"business_id": "studio_999"})

    with pytest.raises(MessageRejectedError) as rejection:
        await harness.orchestrator.process(request)

    assert rejection.value.reason is RejectionReason.STUDIO_NOT_AUTHORIZED


async def test_policy_version_mismatch_is_rejected(harness: OrchestratorHarness) -> None:
    with pytest.raises(MessageRejectedError) as rejection:
        await harness.send("hi", studio_policy_version="policy-v0")

    assert rejection.value.reason is RejectionReason.STUDIO_POLICY_MISMATCH


async def test_unavailable_studio_config_is_rejected(harness: OrchestratorHarness) -> None:
    harness.studio_config.available = False

    with pytest.raises(MessageRejectedError) as rejection:
        await harness.send("hi")

    assert rejection.value.reason is RejectionReason.STUDIO_CONFIG_UNAVAILABLE


async def test_completed_duplicate_returns_stored_response_without_work(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("greeting"))
    first = await harness.send("hi", message_id="wamid.dup")

    second = await harness.send("hi", message_id="wamid.dup")

    assert second == first
    assert harness.llm.purposes() == ["classification"]


async def test_parallel_duplicates_process_once(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("greeting"))
    request = harness.build_request("hi", message_id="wamid.parallel")

    responses = await asyncio.gather(
        harness.orchestrator.process(request), harness.orchestrator.process(request)
    )

    suppression = {response.suppression_reason for response in responses}
    assert suppression == {None, SuppressionReason.DUPLICATE_IN_PROGRESS}
    assert harness.llm.purposes() == ["classification"]


async def test_rapid_messages_in_one_conversation_are_serialized(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications += [classification("greeting"), classification("greeting")]

    responses = await asyncio.gather(harness.send("hi"), harness.send("hello"))

    assert all(response.intents == [Intent.GREETING] for response in responses)


async def test_failed_processing_releases_claim_for_retry(harness: OrchestratorHarness) -> None:
    harness.studio_config.available = True
    original_decide = harness.orchestrator._conversation_graph.decide

    async def crash(context):
        raise RuntimeError("boom")

    harness.orchestrator._conversation_graph.decide = crash
    with pytest.raises(RuntimeError):
        await harness.send("hi", message_id="wamid.retry")

    harness.orchestrator._conversation_graph.decide = original_decide
    harness.llm.classifications.append(classification("greeting"))
    retried = await harness.send("hi", message_id="wamid.retry")
    assert retried.intents == [Intent.GREETING]


async def test_decision_deadline_hands_off_with_tool_failure(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(tmp_path, decision_timeout_seconds=0.05).start()

    async def slow_classification(**_kwargs):
        await asyncio.sleep(1)

    harness.llm.complete_json = slow_classification

    response = await harness.send("hello")

    assert response.attention_reason is AttentionReason.TOOL_FAILURE


@pytest.mark.parametrize(
    "channel", ["whatsapp", "facebook_messenger", "instagram_messenger", "web_chat"]
)
async def test_identical_inputs_on_every_channel_produce_equivalent_decisions(
    harness: OrchestratorHarness, channel: str
) -> None:
    menu = await harness.send("MENU", channel=channel)
    staff = await harness.send("STAFF", channel=channel)

    assert menu.workflow_state is WorkflowState.AWAITING_MENU_SELECTION
    assert staff.attention_reason is AttentionReason.HUMAN_REQUESTED


async def test_same_conversation_id_on_two_channels_does_not_collide(
    harness: OrchestratorHarness,
) -> None:
    await harness.send("MENU", channel="whatsapp", message_id="m1")

    other_channel = await harness.send("1", channel="web_chat", message_id="m1")

    assert CHOICE_NOT_UNDERSTOOD in other_channel.response.text


async def test_rejections_are_logged_with_studio_and_reason(
    harness: OrchestratorHarness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("WARNING")
    request = harness.build_request("hi").model_copy(update={"business_id": "studio_999"})

    with pytest.raises(MessageRejectedError):
        await harness.orchestrator.process(request)

    [record] = [r for r in caplog.records if r.getMessage() == "message_rejected"]
    assert record.structured_fields["studio_id"] == "studio_999"
    assert record.structured_fields["reason"] == "studio_not_authorized"
