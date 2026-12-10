"""Cleanup of expired rows and deleting one conversation's data."""

from datetime import timedelta

import pytest

from services.whatsapp_ai.tests.storage.helpers import (
    CONVERSATION,
    MESSAGE,
    NOW,
    build_response,
)
from whatsapp_ai.models.domain import (
    ConversationState,
)
from whatsapp_ai.storage.cleanup import run_cleanup_once
from whatsapp_ai.storage.conversation_store import (
    ClaimStatus,
)
from whatsapp_ai.storage.sql_store import SqlConversationStore

pytestmark = pytest.mark.anyio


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
