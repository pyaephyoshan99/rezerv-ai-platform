"""Creating the store's tables: on first use, and safely more than once."""

import pytest

from services.whatsapp_ai.tests.storage.helpers import (
    CONVERSATION,
    MESSAGE,
    NOW,
)
from whatsapp_ai.storage.cleanup import run_cleanup_once
from whatsapp_ai.storage.conversation_store import (
    ClaimStatus,
)
from whatsapp_ai.storage.sql_store import SqlConversationStore

pytestmark = pytest.mark.anyio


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
