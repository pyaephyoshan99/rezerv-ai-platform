"""The conversation lease: one message of a conversation at a time."""

from datetime import timedelta

import pytest

from services.whatsapp_ai.tests.storage.helpers import (
    CONVERSATION,
    NOW,
)
from whatsapp_ai.storage.sql_store import SqlConversationStore

pytestmark = pytest.mark.anyio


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
