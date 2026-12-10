"""Conversation state: saving with revisions, expiry, and isolation between conversations."""

from datetime import timedelta

import pytest

from services.whatsapp_ai.tests.storage.helpers import (
    CONVERSATION,
    MESSAGE,
    NOW,
    build_response,
)
from whatsapp_ai.models.domain import (
    Channel,
    ConversationKey,
    ConversationState,
    MessageKey,
    WorkflowState,
)
from whatsapp_ai.storage.conversation_store import (
    ClaimStatus,
    ConcurrentModificationError,
)
from whatsapp_ai.storage.sql_store import SqlConversationStore

pytestmark = pytest.mark.anyio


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
