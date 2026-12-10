"""Saved machine translations of the fixed customer text."""

from datetime import timedelta

import pytest

from services.whatsapp_ai.tests.storage.helpers import (
    CONVERSATION,
    NOW,
)
from whatsapp_ai.storage.cleanup import run_cleanup_once
from whatsapp_ai.storage.sql_store import SqlConversationStore

pytestmark = pytest.mark.anyio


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
