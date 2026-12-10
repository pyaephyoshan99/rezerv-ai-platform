"""LLM usage counters for the rate limits and the studio's daily budget."""

from datetime import timedelta

import pytest

from services.whatsapp_ai.tests.storage.helpers import (
    CONVERSATION,
    NOW,
)
from whatsapp_ai.models.domain import (
    Channel,
    ConversationKey,
)
from whatsapp_ai.storage.cleanup import run_cleanup_once
from whatsapp_ai.storage.conversation_store import (
    LlmUsageCounts,
)
from whatsapp_ai.storage.sql_store import SqlConversationStore

pytestmark = pytest.mark.anyio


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
