"""In-memory TranslationStore for tests. Never imported by whatsapp_ai/."""

from datetime import datetime

from whatsapp_ai.storage.conversation_store import StoredTranslation


class FakeTranslationStore:
    """In-memory TranslationStore: the first save per (language, version) wins, as 'machine'."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], StoredTranslation] = {}

    async def load_fixed_text_translation(
        self, language: str, source_version: str
    ) -> StoredTranslation | None:
        """Return the saved translation for the language and version, or None."""
        return self.rows.get((language, source_version))

    async def delete_outdated_translations(
        self, current_source_version: str, created_before: datetime
    ) -> int:
        """Delete nothing and return 0; cleanup is tested against the SQL store."""
        return 0

    async def save_fixed_text_translation(
        self, language: str, source_version: str, translation_json: str, now: datetime
    ) -> None:
        """Save the translation as 'machine' unless one is already saved for the key."""
        self.rows.setdefault(
            (language, source_version), StoredTranslation(translation_json, "machine")
        )
