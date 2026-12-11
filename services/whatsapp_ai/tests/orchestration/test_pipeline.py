"""Studio policy checks, deduplication, ordering, deadlines and channels."""

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_policy
from services.whatsapp_ai.tests.support.orchestrator_harness import (
    CHOICES_EXPIRED,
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


async def test_new_policy_version_is_accepted_while_the_old_one_is_cached(
    tmp_path: Path,
) -> None:
    # The studio changed its settings: the gateway already sends the new version while
    # the cache still holds the old one. The message is processed, not rejected.
    harness = await OrchestratorHarness(tmp_path, studio_config_cache_seconds=60).start()
    harness.llm.classifications.extend([classification("greeting"), classification("greeting")])
    await harness.send("hi")
    harness.studio_config.policies["studio_101"] = build_policy(policy_version="policy-v2")
    harness.cache_clock = 10  # Cached 10 s ago: fresh, but past the refresh interval.

    response = await harness.send("hi", studio_policy_version="policy-v2")

    assert response.intents == [Intent.GREETING]
    assert harness.studio_config.refreshes == 1


async def test_wrong_policy_version_is_rejected_after_one_refresh(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(tmp_path, studio_config_cache_seconds=60).start()

    async def assert_rejected() -> None:
        with pytest.raises(MessageRejectedError) as rejection:
            await harness.send("hi", studio_policy_version="policy-v0")
        assert rejection.value.reason is RejectionReason.STUDIO_POLICY_MISMATCH

    # A policy just read from the source is not read again.
    await assert_rejected()
    assert harness.studio_config.lookups == 1

    # Later, one refresh is made, and messages in the next few seconds reuse it.
    harness.cache_clock = 10
    await assert_rejected()
    harness.cache_clock = 12
    await assert_rejected()
    assert harness.studio_config.lookups == 2
    assert harness.studio_config.refreshes == 1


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


async def test_rapid_messages_in_one_conversation_are_serialized(tmp_path: Path) -> None:
    # Two orchestrators over one database, each with its own connection, like two
    # replicas. The first message is held inside its decision; the second, sent to the
    # other replica, must be refused the conversation lease and not start deciding until
    # the first has finished. Every wait is on an event, bounded by WAIT_SECONDS.
    first_replica = await OrchestratorHarness(tmp_path).start()
    second_replica = await OrchestratorHarness(tmp_path).start()
    events: list[str] = []
    first_started, release_first, second_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    for replica in (first_replica, second_replica):
        replica.llm.classifications.append(classification("greeting"))
    _record_decisions(first_replica, "first", events, started=first_started, hold=release_first)
    _record_decisions(second_replica, "second", events, started=second_started)
    second_refused = _signal_refused_lease(second_replica)

    first = asyncio.create_task(first_replica.send("hi", message_id="wamid.first"))
    await asyncio.wait_for(first_started.wait(), WAIT_SECONDS)
    second = asyncio.create_task(second_replica.send("hello", message_id="wamid.second"))
    # Refused the lease (correct), or started deciding alongside the first (the bug).
    await _first_of(second_refused, second_started)
    assert events == ["first started"]

    release_first.set()
    responses = await asyncio.wait_for(asyncio.gather(first, second), WAIT_SECONDS)

    assert events == ["first started", "first finished", "second started", "second finished"]
    assert all(response.intents == [Intent.GREETING] for response in responses)


WAIT_SECONDS = 5


def _record_decisions(
    harness: OrchestratorHarness,
    name: str,
    events: list[str],
    started: asyncio.Event | None = None,
    hold: asyncio.Event | None = None,
) -> None:
    """Record when the harness's decisions start and finish; optionally hold them open."""
    decide = harness.orchestrator._conversation_graph.decide

    async def recorded(context):
        events.append(f"{name} started")
        if started is not None:
            started.set()
        if hold is not None:
            await hold.wait()
        decision = await decide(context)
        events.append(f"{name} finished")
        return decision

    harness.orchestrator._conversation_graph.decide = recorded


async def _first_of(*events: asyncio.Event) -> None:
    """Wait until any of the events is set, at most WAIT_SECONDS."""
    waits = [asyncio.create_task(event.wait()) for event in events]
    done, pending = await asyncio.wait(
        waits, timeout=WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED
    )
    for wait in pending:
        wait.cancel()
    assert done, f"nothing happened within {WAIT_SECONDS} s"


def _signal_refused_lease(harness: OrchestratorHarness) -> asyncio.Event:
    """Return an event set the first time the harness is refused a conversation lease."""
    refused = asyncio.Event()
    acquire = harness.store.acquire_conversation_lease

    async def watched(*args, **kwargs):
        granted = await acquire(*args, **kwargs)
        if not granted:
            refused.set()
        return granted

    harness.store.acquire_conversation_lease = watched
    return refused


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

    assert CHOICES_EXPIRED in other_channel.response.text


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


async def test_late_message_from_a_phone_that_was_offline_still_gets_a_reply(
    harness: OrchestratorHarness,
) -> None:
    # Field case: the phone queued "Staff" while offline; it arrived 30 minutes later,
    # stamped with the time it was typed, after an AI reply the gateway stamped on
    # delivery. The history is out of order; the message is still answered.
    late_typed_at = harness.now - timedelta(minutes=33)
    ai_replied_at = harness.now - timedelta(minutes=1)
    history = [
        {"role": "ai", "text": "Welcome! How can I help?", "sent_at": ai_replied_at.isoformat()},
        {"role": "customer", "text": "Staff", "sent_at": late_typed_at.isoformat()},
    ]
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("Hi", history=history)

    assert response.response.type == "text"
    assert response.intents == [Intent.GREETING]
