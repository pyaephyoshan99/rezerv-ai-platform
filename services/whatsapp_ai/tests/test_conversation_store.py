r"""Store behavior, run identically on SQLite and PostgreSQL.

PostgreSQL runs when TEST_DATABASE_URL is set (for example in CI), otherwise it is
skipped with a visible reason:

    docker run -d --rm -p 55432:5432 -e POSTGRES_USER=orchestrator \
        -e POSTGRES_PASSWORD=orchestrator -e POSTGRES_DB=orchestrator_test postgres:16-alpine
    TEST_DATABASE_URL=postgresql://orchestrator:orchestrator@localhost:55432/orchestrator_test
"""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rezerv_common.sql import PostgresDatabase, SqliteDatabase
from whatsapp_ai.models.domain import (
    Channel,
    ConversationKey,
    ConversationState,
    MessageKey,
    WorkflowState,
)
from whatsapp_ai.models.responses import MessageResponse, ResponseContent
from whatsapp_ai.storage.cleanup import run_cleanup_once
from whatsapp_ai.storage.conversation_store import (
    ClaimStatus,
    ConcurrentModificationError,
    LlmUsageCounts,
)
from whatsapp_ai.storage.sql_store import SqlConversationStore, StoreTimings

pytestmark = pytest.mark.anyio

TIMINGS = StoreTimings(
    workflow_session_ttl=timedelta(hours=24),
    message_dedup_retention=timedelta(days=7),
    processing_lease=timedelta(seconds=30),
)
NOW = datetime(2026, 11, 3, 13, 30, tzinfo=UTC)
CONVERSATION = ConversationKey("studio_101", Channel.WHATSAPP, "conv_1")
MESSAGE = MessageKey("studio_101", Channel.WHATSAPP, "wamid.1")


def build_response(text: str = "Hello") -> MessageResponse:
    """A text MessageResponse for CONVERSATION with the given reply text."""
    return MessageResponse(
        conversation_id=CONVERSATION.conversation_id,
        correlation_id="req_1",
        state_version=1,
        intents=[],
        language=None,
        response=ResponseContent(type="text", text=text),
        workflow_state=WorkflowState.IDLE,
        requires_human=False,
        needs_attention=False,
        attention_reason=None,
        ai_generated=True,
        disclosure_required=True,
        suppression_reason=None,
        marker_preference=None,
    )


@pytest.fixture(params=["sqlite", "postgres"])
async def empty_store(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[SqlConversationStore]:
    """A store over a database that has no tables yet."""
    if request.param == "sqlite":
        database = SqliteDatabase(str(tmp_path / "store.db"))
    else:
        database_url = os.environ.get("TEST_DATABASE_URL")
        if not database_url:
            pytest.skip("TEST_DATABASE_URL is not set")
        database = PostgresDatabase(database_url, max_pool_size=5)
        await database.open()
        async with database.transaction() as transaction:
            for table in (
                "conversation_states",
                "message_claims",
                "conversation_leases",
                "fixed_text_translations",
                "conversation_llm_windows",
                "studio_llm_spend",
            ):
                await transaction.execute(f"DROP TABLE IF EXISTS {table}")
    conversation_store = SqlConversationStore(database, TIMINGS)
    yield conversation_store
    await conversation_store.close()


@pytest.fixture
async def store(empty_store: SqlConversationStore) -> SqlConversationStore:
    """The store with its schema created."""
    await empty_store.create_schema()
    return empty_store


async def test_cleanup_before_any_other_operation_creates_the_tables(
    empty_store: SqlConversationStore,
) -> None:
    """Regression: the cleanup job used to run before the tables existed."""
    result = await run_cleanup_once(empty_store, NOW, "v1")

    assert result.deleted_states == 0
    assert (await empty_store.claim_message(MESSAGE, "conv_1", NOW)).status is ClaimStatus.CLAIMED


async def test_first_message_before_readiness_creates_the_tables(
    empty_store: SqlConversationStore,
) -> None:
    assert await empty_store.load_state(CONVERSATION, NOW) is None
    assert await empty_store.ping()


async def test_schema_creation_is_idempotent(store: SqlConversationStore) -> None:
    await store.create_schema()
    assert await store.ping()


async def test_first_claim_wins(store: SqlConversationStore) -> None:
    first = await store.claim_message(MESSAGE, "conv_1", NOW)
    second = await store.claim_message(MESSAGE, "conv_1", NOW)

    assert first.status is ClaimStatus.CLAIMED
    assert first.claim_token
    assert second.status is ClaimStatus.IN_PROGRESS


async def test_parallel_duplicates_produce_exactly_one_claim(store: SqlConversationStore) -> None:
    claims = await asyncio.gather(*(store.claim_message(MESSAGE, "conv_1", NOW) for _ in range(10)))

    statuses = [claim.status for claim in claims]
    assert statuses.count(ClaimStatus.CLAIMED) == 1
    assert statuses.count(ClaimStatus.IN_PROGRESS) == 9


async def test_completed_duplicate_returns_stored_response(store: SqlConversationStore) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    response = build_response("Stored reply")
    await store.save_state_and_complete(
        CONVERSATION, ConversationState(), None, MESSAGE, claim.claim_token, response, NOW
    )

    duplicate = await store.claim_message(MESSAGE, "conv_1", NOW + timedelta(minutes=1))

    assert duplicate.status is ClaimStatus.COMPLETED
    assert duplicate.stored_response == response


async def test_failed_claim_can_be_retried(store: SqlConversationStore) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.release_failed_claim(MESSAGE, claim.claim_token)

    retry = await store.claim_message(MESSAGE, "conv_1", NOW)

    assert retry.status is ClaimStatus.CLAIMED
    assert retry.claim_token != claim.claim_token


async def test_abandoned_claim_is_taken_over_after_its_lease(store: SqlConversationStore) -> None:
    await store.claim_message(MESSAGE, "conv_1", NOW)

    takeover = await store.claim_message(MESSAGE, "conv_1", NOW + timedelta(seconds=31))

    assert takeover.status is ClaimStatus.CLAIMED


async def test_completing_a_lost_claim_is_rejected(store: SqlConversationStore) -> None:
    original = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.claim_message(MESSAGE, "conv_1", NOW + timedelta(seconds=31))  # Taken over.

    with pytest.raises(ConcurrentModificationError):
        await store.save_state_and_complete(
            CONVERSATION,
            ConversationState(),
            None,
            MESSAGE,
            original.claim_token,
            build_response(),
            NOW,
        )
    # The transaction rolled back: no state was written for the lost claim.
    assert await store.load_state(CONVERSATION, NOW) is None


async def test_state_round_trip_and_revision(store: SqlConversationStore) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    state = ConversationState(
        workflow_state=WorkflowState.AWAITING_MENU_SELECTION,
        offered_choices=["menu:class_schedule", "menu:staff"],
        choices_expire_at=NOW + timedelta(minutes=15),
        highest_state_version=18,
    )
    await store.save_state_and_complete(
        CONVERSATION, state, None, MESSAGE, claim.claim_token, build_response(), NOW
    )

    stored = await store.load_state(CONVERSATION, NOW)

    assert stored is not None
    assert stored.state == state
    assert stored.revision == 1


async def test_stale_revision_is_rejected(store: SqlConversationStore) -> None:
    first_claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.save_state_and_complete(
        CONVERSATION,
        ConversationState(),
        None,
        MESSAGE,
        first_claim.claim_token,
        build_response(),
        NOW,
    )
    second_message = MessageKey("studio_101", Channel.WHATSAPP, "wamid.2")
    second_claim = await store.claim_message(second_message, "conv_1", NOW)

    with pytest.raises(ConcurrentModificationError):
        await store.save_state_and_complete(
            CONVERSATION,
            ConversationState(),
            None,  # Claims to be a first save although state exists.
            second_message,
            second_claim.claim_token,
            build_response(),
            NOW,
        )


async def test_expired_state_is_invisible_and_can_be_replaced(store: SqlConversationStore) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.save_state_and_complete(
        CONVERSATION, ConversationState(), None, MESSAGE, claim.claim_token, build_response(), NOW
    )
    later = NOW + timedelta(hours=25)

    assert await store.load_state(CONVERSATION, later) is None

    next_message = MessageKey("studio_101", Channel.WHATSAPP, "wamid.2")
    next_claim = await store.claim_message(next_message, "conv_1", later)
    await store.save_state_and_complete(
        CONVERSATION,
        ConversationState(),
        None,
        next_message,
        next_claim.claim_token,
        build_response(),
        later,
    )
    assert await store.load_state(CONVERSATION, later) is not None


async def test_conversation_lease_is_exclusive_until_released(store: SqlConversationStore) -> None:
    assert await store.acquire_conversation_lease(CONVERSATION, "worker-a", NOW)
    assert not await store.acquire_conversation_lease(CONVERSATION, "worker-b", NOW)

    await store.release_conversation_lease(CONVERSATION, "worker-a")

    assert await store.acquire_conversation_lease(CONVERSATION, "worker-b", NOW)


async def test_expired_conversation_lease_can_be_taken_over(store: SqlConversationStore) -> None:
    assert await store.acquire_conversation_lease(CONVERSATION, "worker-a", NOW)

    assert await store.acquire_conversation_lease(
        CONVERSATION, "worker-b", NOW + timedelta(seconds=31)
    )


async def test_releasing_someone_elses_lease_has_no_effect(store: SqlConversationStore) -> None:
    assert await store.acquire_conversation_lease(CONVERSATION, "worker-a", NOW)

    await store.release_conversation_lease(CONVERSATION, "worker-b")

    assert not await store.acquire_conversation_lease(CONVERSATION, "worker-b", NOW)


async def test_state_is_isolated_by_studio_channel_and_conversation(
    store: SqlConversationStore,
) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.save_state_and_complete(
        CONVERSATION,
        ConversationState(workflow_state=WorkflowState.HUMAN_HANDOFF),
        None,
        MESSAGE,
        claim.claim_token,
        build_response(),
        NOW,
    )

    other_keys = [
        ConversationKey("studio_202", Channel.WHATSAPP, "conv_1"),
        ConversationKey("studio_101", Channel.WEB_CHAT, "conv_1"),
        ConversationKey("studio_101", Channel.WHATSAPP, "conv_2"),
    ]
    for other_key in other_keys:
        assert await store.load_state(other_key, NOW) is None
    same_id_other_channel = MessageKey("studio_101", Channel.WEB_CHAT, MESSAGE.message_id)
    other_claim = await store.claim_message(same_id_other_channel, "conv_1", NOW)
    assert other_claim.status is ClaimStatus.CLAIMED


async def test_cleanup_deletes_expired_rows_only(store: SqlConversationStore) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.save_state_and_complete(
        CONVERSATION, ConversationState(), None, MESSAGE, claim.claim_token, build_response(), NOW
    )
    await store.acquire_conversation_lease(CONVERSATION, "worker-a", NOW)

    nothing_expired = await run_cleanup_once(store, NOW + timedelta(seconds=1), "v1")
    assert (nothing_expired.deleted_states, nothing_expired.deleted_claims) == (0, 0)

    after_retention = await run_cleanup_once(store, NOW + timedelta(days=8), "v1")
    assert after_retention.deleted_states == 1
    assert after_retention.deleted_claims == 1
    assert after_retention.deleted_leases == 1


async def test_delete_conversation_removes_state_claims_and_leases(
    store: SqlConversationStore,
) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.save_state_and_complete(
        CONVERSATION, ConversationState(), None, MESSAGE, claim.claim_token, build_response(), NOW
    )
    await store.acquire_conversation_lease(CONVERSATION, "worker-a", NOW)

    await store.delete_conversation(CONVERSATION)

    assert await store.load_state(CONVERSATION, NOW) is None
    assert (await store.claim_message(MESSAGE, "conv_1", NOW)).status is ClaimStatus.CLAIMED
    assert await store.acquire_conversation_lease(CONVERSATION, "worker-b", NOW)


async def test_fixed_text_translation_round_trip(store: SqlConversationStore) -> None:
    await store.save_fixed_text_translation("ko", "v1", '{"saved": "first"}', NOW)

    stored = await store.load_fixed_text_translation("ko", "v1")

    assert stored is not None
    assert stored.translation_json == '{"saved": "first"}'
    assert stored.review_status == "machine"
    assert await store.load_fixed_text_translation("ko", "v2") is None  # Other English.
    assert await store.load_fixed_text_translation("hi", "v1") is None


async def test_first_saved_translation_wins(store: SqlConversationStore) -> None:
    # Two replicas translating at once must end up using the same wording.
    await store.save_fixed_text_translation("ko", "v1", '{"saved": "first"}', NOW)
    await store.save_fixed_text_translation("ko", "v1", '{"saved": "second"}', NOW)

    stored = await store.load_fixed_text_translation("ko", "v1")

    assert stored is not None
    assert stored.translation_json == '{"saved": "first"}'


async def test_cleanup_and_conversation_deletion_keep_current_translations(
    store: SqlConversationStore,
) -> None:
    await store.save_fixed_text_translation("ko", "v1", "{}", NOW)

    await run_cleanup_once(store, NOW + timedelta(days=365), "v1")
    await store.delete_conversation(CONVERSATION)

    assert await store.load_fixed_text_translation("ko", "v1") is not None


async def test_cleanup_deletes_old_text_translations_after_the_grace_period(
    store: SqlConversationStore,
) -> None:
    await store.save_fixed_text_translation("ko", "old", "{}", NOW)
    await store.save_fixed_text_translation("ko", "new", "{}", NOW)

    within_grace = await run_cleanup_once(store, NOW + timedelta(hours=1), "new")
    after_grace = await run_cleanup_once(store, NOW + timedelta(days=2), "new")

    assert within_grace.deleted_translations == 0
    assert after_grace.deleted_translations == 1
    assert await store.load_fixed_text_translation("ko", "old") is None
    assert await store.load_fixed_text_translation("ko", "new") is not None


# --- LLM usage counters (rate limits and the studio's daily budget) ---------------------

DAY = "2026-11-03"


async def test_llm_usage_starts_at_zero(store: SqlConversationStore) -> None:
    usage = await store.load_llm_usage(CONVERSATION, DAY, NOW)

    assert usage == LlmUsageCounts(0, 0, 0, 0)


async def test_llm_usage_counts_messages_and_adds_up_cost(store: SqlConversationStore) -> None:
    await store.record_llm_usage(CONVERSATION, DAY, 300, NOW)
    await store.record_llm_usage(CONVERSATION, DAY, 200, NOW + timedelta(seconds=5))

    usage = await store.load_llm_usage(CONVERSATION, DAY, NOW + timedelta(seconds=10))

    assert usage == LlmUsageCounts(2, 2, 2, 500)


async def test_a_new_minute_starts_again_but_the_hour_keeps_counting(
    store: SqlConversationStore,
) -> None:
    # NOW is 13:30:00, so both messages are in the same hour but different minutes.
    await store.record_llm_usage(CONVERSATION, DAY, 0, NOW)
    await store.record_llm_usage(CONVERSATION, DAY, 0, NOW + timedelta(minutes=1))

    usage = await store.load_llm_usage(CONVERSATION, DAY, NOW + timedelta(minutes=1))

    assert usage.conversation_messages_this_minute == 1
    assert usage.conversation_messages_this_hour == 2


async def test_the_day_keeps_counting_across_hours_and_starts_again_on_a_new_studio_day(
    store: SqlConversationStore,
) -> None:
    await store.record_llm_usage(CONVERSATION, DAY, 0, NOW)
    await store.record_llm_usage(CONVERSATION, DAY, 0, NOW + timedelta(hours=3))

    same_day = await store.load_llm_usage(CONVERSATION, DAY, NOW + timedelta(hours=3))
    next_day = await store.load_llm_usage(CONVERSATION, "2026-11-04", NOW + timedelta(hours=3))

    assert (same_day.conversation_messages_this_hour, same_day.conversation_messages_today) == (
        1,
        2,
    )
    # The studio-local day decides, not the UTC clock: the caller passes it in.
    assert next_day.conversation_messages_today == 0


async def test_old_windows_are_not_read_as_current(store: SqlConversationStore) -> None:
    await store.record_llm_usage(CONVERSATION, DAY, 0, NOW)

    usage = await store.load_llm_usage(CONVERSATION, DAY, NOW + timedelta(hours=1))

    assert (usage.conversation_messages_this_minute, usage.conversation_messages_this_hour) == (
        0,
        0,
    )


async def test_studio_cost_is_shared_by_its_conversations_and_kept_per_day(
    store: SqlConversationStore,
) -> None:
    other_conversation = ConversationKey("studio_101", Channel.WHATSAPP, "conv_2")
    other_studio = ConversationKey("studio_202", Channel.WHATSAPP, "conv_1")
    await store.record_llm_usage(CONVERSATION, DAY, 300, NOW)
    await store.record_llm_usage(other_conversation, DAY, 200, NOW)
    await store.record_llm_usage(other_studio, DAY, 900, NOW)

    same_studio = await store.load_llm_usage(other_conversation, DAY, NOW)
    next_day = await store.load_llm_usage(CONVERSATION, "2026-11-04", NOW)

    assert same_studio.studio_cost_micro_usd_today == 500
    assert same_studio.conversation_messages_this_minute == 1  # Counted per conversation.
    assert next_day.studio_cost_micro_usd_today == 0


async def test_cleanup_deletes_usage_counters_after_their_window(
    store: SqlConversationStore,
) -> None:
    await store.record_llm_usage(CONVERSATION, DAY, 100, NOW)

    within_minute = await run_cleanup_once(store, NOW + timedelta(seconds=30), "v1")
    after_hour = await run_cleanup_once(store, NOW + timedelta(hours=1), "v1")
    after_spend_retention = await run_cleanup_once(store, NOW + timedelta(days=3), "v1")

    assert within_minute.deleted_usage_counters == 0
    assert after_hour.deleted_usage_counters == 2  # The minute and the hour row.
    # The conversation's day row and the studio's day.
    assert after_spend_retention.deleted_usage_counters == 2


async def test_delete_conversation_removes_its_usage_counters_but_not_studio_spend(
    store: SqlConversationStore,
) -> None:
    await store.record_llm_usage(CONVERSATION, DAY, 100, NOW)

    await store.delete_conversation(CONVERSATION)

    usage = await store.load_llm_usage(CONVERSATION, DAY, NOW)
    assert usage.conversation_messages_this_minute == 0
    assert usage.studio_cost_micro_usd_today == 100  # Studio totals hold no customer data.


# --- A message_id reused in another conversation (review SEC-02) ----------------------


async def test_completed_message_is_not_replayed_to_another_conversation(
    store: SqlConversationStore,
) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.save_state_and_complete(
        CONVERSATION, ConversationState(), None, MESSAGE, claim.claim_token, build_response(), NOW
    )

    reused = await store.claim_message(MESSAGE, "conv_2", NOW)

    assert reused.status is ClaimStatus.OTHER_CONVERSATION
    assert reused.stored_response is None


@pytest.mark.parametrize("first_attempt", ["in_progress", "failed"])
async def test_another_conversation_cannot_take_over_a_message_id(
    store: SqlConversationStore, first_attempt: str
) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    if first_attempt == "failed":
        await store.release_failed_claim(MESSAGE, claim.claim_token)

    after_lease = NOW + timedelta(minutes=1)  # Even after the processing lease ran out.
    reused = await store.claim_message(MESSAGE, "conv_2", after_lease)

    assert reused.status is ClaimStatus.OTHER_CONVERSATION
    retried = await store.claim_message(MESSAGE, "conv_1", after_lease)
    assert retried.status is ClaimStatus.CLAIMED  # Its own conversation may still retry.


async def test_message_id_may_be_reused_after_its_retention(store: SqlConversationStore) -> None:
    claim = await store.claim_message(MESSAGE, "conv_1", NOW)
    await store.save_state_and_complete(
        CONVERSATION, ConversationState(), None, MESSAGE, claim.claim_token, build_response(), NOW
    )

    after_retention = NOW + timedelta(days=8)
    reused = await store.claim_message(MESSAGE, "conv_2", after_retention)

    assert reused.status is ClaimStatus.CLAIMED
    assert (await store.claim_message(MESSAGE, "conv_1", after_retention)).status is (
        ClaimStatus.OTHER_CONVERSATION
    )
