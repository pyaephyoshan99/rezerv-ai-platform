"""Message claims: one claim per message, duplicates replayed, retries and takeovers."""

import asyncio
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
from whatsapp_ai.storage.conversation_store import (
    ClaimStatus,
    ConcurrentModificationError,
)
from whatsapp_ai.storage.sql_store import SqlConversationStore

pytestmark = pytest.mark.anyio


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
