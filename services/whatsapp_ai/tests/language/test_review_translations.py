"""Native-speaker review of machine translations (python -m whatsapp_ai.cli.review_translations)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from rezerv_common.sql import SqliteDatabase
from whatsapp_ai.cli.review_translations import (
    ReviewError,
    approve_file,
    export_language,
    list_languages,
)
from whatsapp_ai.localization.customer_copy import Copy, TranslatedCopy, english_source_texts
from whatsapp_ai.localization.fixed_text_translations import (
    SOURCE_VERSION,
    gap_translation_to_json,
    translation_from_json,
    translation_to_json,
)
from whatsapp_ai.storage.cleanup import run_cleanup_once
from whatsapp_ai.storage.sql_store import SqlConversationStore, StoreTimings

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 16, 9, 0, tzinfo=UTC)


def valid_translation() -> TranslatedCopy:
    """Stands in for a machine translation: the English text keeps every rule."""
    messages, weekday_names = english_source_texts()
    return TranslatedCopy(messages=dict(messages), weekday_names=weekday_names)


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SqlConversationStore]:
    """A SQLite store holding a valid Korean machine translation."""
    timings = StoreTimings(timedelta(hours=24), timedelta(days=7), timedelta(seconds=30))
    conversation_store = SqlConversationStore(SqliteDatabase(str(tmp_path / "db")), timings)
    await conversation_store.save_fixed_text_translation(
        "ko", SOURCE_VERSION, translation_to_json(valid_translation()), NOW
    )
    yield conversation_store
    await conversation_store.close()


async def export_and_edit(store: SqlConversationStore, tmp_path: Path, edit) -> Path:
    """Export the Korean review file, apply `edit` to it and return its path."""
    review_file = tmp_path / "ko-review.yaml"
    await export_language(store, "ko", review_file)
    document = yaml.safe_load(review_file.read_text(encoding="utf-8"))
    edit(document)
    review_file.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    return review_file


async def test_reviewed_file_replaces_the_machine_translation(
    store: SqlConversationStore, tmp_path: Path
) -> None:
    def correct_greeting(document: dict) -> None:
        document["messages"]["greeting"]["translation"] = "안녕하세요! 무엇을 도와드릴까요? MENU"

    review_file = await export_and_edit(store, tmp_path, correct_greeting)

    await approve_file(store, review_file)

    stored = await store.load_fixed_text_translation("ko", SOURCE_VERSION)
    assert stored is not None and stored.review_status == "reviewed"
    saved = translation_from_json(stored.translation_json)
    assert saved.messages[Copy.GREETING].startswith("안녕하세요")
    assert await list_languages(store) == "ko    reviewed"


async def test_export_shows_each_english_text_next_to_its_translation(
    store: SqlConversationStore, tmp_path: Path
) -> None:
    review_file = await export_and_edit(store, tmp_path, lambda document: None)

    document = yaml.safe_load(review_file.read_text(encoding="utf-8"))

    assert document["source_version"] == SOURCE_VERSION
    assert set(document["messages"]["disclosure"]) == {"english", "translation"}
    assert len(document["weekday_names"]) == 7


async def test_a_review_that_breaks_a_placeholder_is_refused(
    store: SqlConversationStore, tmp_path: Path
) -> None:
    def drop_placeholder(document: dict) -> None:
        document["messages"]["disclosure"]["translation"] = "Rezerv AI입니다. STAFF"

    review_file = await export_and_edit(store, tmp_path, drop_placeholder)

    with pytest.raises(ReviewError, match="disclosure"):
        await approve_file(store, review_file)
    stored = await store.load_fixed_text_translation("ko", SOURCE_VERSION)
    assert stored is not None and stored.review_status == "machine"


async def test_a_review_of_older_english_text_is_refused(
    store: SqlConversationStore, tmp_path: Path
) -> None:
    def make_old(document: dict) -> None:
        document["source_version"] = "0000000000000000"

    review_file = await export_and_edit(store, tmp_path, make_old)

    with pytest.raises(ReviewError, match="export it again"):
        await approve_file(store, review_file)


async def test_prewritten_languages_are_edited_in_customer_copy_yaml(
    store: SqlConversationStore, tmp_path: Path
) -> None:
    def make_thai(document: dict) -> None:
        document["language"] = "th"

    review_file = await export_and_edit(store, tmp_path, make_thai)

    with pytest.raises(ReviewError, match="has prewritten text"):
        await approve_file(store, review_file)


async def test_export_without_a_translation_explains_when_one_is_made(
    store: SqlConversationStore, tmp_path: Path
) -> None:
    with pytest.raises(ReviewError, match="first customer"):
        await export_language(store, "vi", tmp_path / "vi.yaml")


async def test_cleanup_never_deletes_a_reviewed_translation(
    store: SqlConversationStore, tmp_path: Path
) -> None:
    review_file = await export_and_edit(store, tmp_path, lambda document: None)
    await approve_file(store, review_file)

    # The English text changed long ago: an unreviewed row would be deleted now.
    result = await run_cleanup_once(store, NOW + timedelta(days=30), "newer-version")

    assert result.deleted_translations == 0
    assert await store.load_fixed_text_translation("ko", SOURCE_VERSION) is not None


async def test_export_of_a_prewritten_language_lists_only_its_left_out_messages(
    store: SqlConversationStore, tmp_path: Path
) -> None:
    await store.save_fixed_text_translation(
        "th", SOURCE_VERSION, gap_translation_to_json({Copy.MENU_HEADER: "แปลแล้ว"}), NOW
    )
    review_file = tmp_path / "th-review.yaml"

    await export_language(store, "th", review_file)

    document = yaml.safe_load(review_file.read_text(encoding="utf-8"))
    assert "customer_copy.yaml" in document["note"]
    assert document["messages"] == {
        "menu_header": {
            "english": english_source_texts()[0][Copy.MENU_HEADER],
            "translation": "แปลแล้ว",
        }
    }
    assert "left out of customer_copy.yaml" in await list_languages(store)
