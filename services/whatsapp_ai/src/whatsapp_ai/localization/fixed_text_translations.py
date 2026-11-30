"""Fixed customer text in languages without prewritten text: when to translate and reuse.

For a language without prewritten text, the first conversation in it triggers one
translation of every fixed message (menu, confirmations, handoff, disclosure, weekday
names) by copy_translator.py. A prewritten language (customer_copy.yaml) comes here only
for the messages the file leaves out in it, and only those are translated.

Translations are saved in the fixed_text_translations table, keyed by language and a
hash of the English text: every replica uses the same wording, a restart costs no model
call, and a change to the English text is translated again. A person may correct a row
and mark it 'reviewed'; replicas load it on their next start. Until a usable translation
exists, fixed text is sent in English.

Each wait for a translation lasts at most WAIT_SECONDS; a slower translation finishes in
the background for the next message. A turn can wait twice (before the graph, and again
when classification finds a new language), so at most 2 x WAIT_SECONDS of the 20-second
decision deadline.
A failed language is not retried for RETRY_AFTER_SECONDS, so a broken provider does not
slow every message down.
"""

import asyncio
import hashlib
import json
import logging
import time
from datetime import UTC, datetime

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.language.detection import dominant_script
from whatsapp_ai.localization.copy_translator import CopyTranslator, source_texts
from whatsapp_ai.localization.customer_copy import (
    MISSING_PREWRITTEN,
    Copy,
    TranslatedCopy,
    add_gap_translation,
    add_translation,
    has_fixed_text,
    missing_prewritten_messages,
)
from whatsapp_ai.models.domain import LanguageCode, has_prewritten_text
from whatsapp_ai.storage.conversation_store import TranslationStore

logger = logging.getLogger(__name__)

WAIT_SECONDS = 8.0
RETRY_AFTER_SECONDS = 300.0

# Changes whenever the English fixed text changes, or which messages a prewritten language
# leaves out, so stale translations are not used.
SOURCE_VERSION = hashlib.sha256(
    json.dumps(
        {
            "english": source_texts(),
            "missing": {
                language.value: [key.value for key in keys]
                for language, keys in MISSING_PREWRITTEN.items()
            },
        },
        sort_keys=True,
    ).encode("utf-8")
).hexdigest()[:16]


class FixedTextTranslations:
    """Makes sure fixed text exists in a conversation's language before it is needed."""

    def __init__(
        self,
        translator: CopyTranslator,
        store: TranslationStore,
        wait_seconds: float = WAIT_SECONDS,
        retry_after_seconds: float = RETRY_AFTER_SECONDS,
    ) -> None:
        self._translator = translator
        self._store = store
        self._wait_seconds = wait_seconds
        self._retry_after_seconds = retry_after_seconds
        self._in_progress: dict[str, asyncio.Task[None]] = {}
        self._failed_at: dict[str, float] = {}

    async def prepare(self, language: LanguageCode, customer_text: str) -> None:
        """Wait briefly for `language` to have fixed text; never raises."""
        if has_fixed_text(language):
            return
        failed_at = self._failed_at.get(language)
        if failed_at is not None and time.monotonic() - failed_at < self._retry_after_seconds:
            return
        task = self._in_progress.get(language)
        if task is None:
            task = asyncio.create_task(self._load_or_translate(language, customer_text))
            self._in_progress[language] = task
        try:
            # shield: a turn that stops waiting must not cancel the translation.
            await asyncio.wait_for(asyncio.shield(task), self._wait_seconds)
        except TimeoutError:
            logger.info("fixed_text_translation_pending", extra=log_fields(language=language))

    async def _load_or_translate(self, language: LanguageCode, customer_text: str) -> None:
        """Load the saved translation, or make and save one, then put it in use.

        customer_text is used only to find the script the customer writes in. Never
        raises: any failure is logged and the language is marked failed for the retry wait.
        """
        try:
            stored = await self._store.load_fixed_text_translation(language, SOURCE_VERSION)
            source = "database"
            if stored is None:
                translation_json = await self._translate(language, dominant_script(customer_text))
                if translation_json is None:
                    self._failed_at[language] = time.monotonic()
                    return
                await self._store.save_fixed_text_translation(
                    language, SOURCE_VERSION, translation_json, datetime.now(UTC)
                )
                # Another replica may have saved first; everyone uses the saved row.
                stored = await self._store.load_fixed_text_translation(language, SOURCE_VERSION)
                source = "model"
            if stored is None:
                raise RuntimeError("saved translation could not be read back")
            # Checked again: a row a person edited must still follow the rules.
            _put_in_use(language, stored.translation_json)
            self._failed_at.pop(language, None)
            logger.info(
                "fixed_text_translated",
                extra=log_fields(
                    language=language, source=source, review_status=stored.review_status
                ),
            )
        except Exception:
            # Fixed text in English is always a safe answer; never fail the turn for it.
            logger.exception("fixed_text_translation_error", extra=log_fields(language=language))
            self._failed_at[language] = time.monotonic()
        finally:
            self._in_progress.pop(language, None)

    async def _translate(self, language: LanguageCode, script: str | None) -> str | None:
        """Translate what `language` is missing and return it as saved JSON, or None.

        Everything for a language without prewritten text; only the messages
        customer_copy.yaml leaves out for a prewritten one.
        """
        if has_prewritten_text(language):
            missing = missing_prewritten_messages(language)
            messages = await self._translator.translate_messages(language, missing, script)
            return None if messages is None else gap_translation_to_json(messages)
        translation = await self._translator.translate(language, script)
        return None if translation is None else translation_to_json(translation)


def _put_in_use(language: LanguageCode, translation_json: str) -> None:
    """Use a saved translation from now on; raises when it breaks the rules."""
    if has_prewritten_text(language):
        add_gap_translation(language, gap_translation_from_json(translation_json))
    else:
        add_translation(language, translation_from_json(translation_json))


def gap_translation_to_json(messages: dict[Copy, str]) -> str:
    """Serialize the translated missing messages of a prewritten language."""
    return json.dumps(
        {"messages": {key.value: text for key, text in messages.items()}}, ensure_ascii=False
    )


def gap_translation_from_json(translation_json: str) -> dict[Copy, str]:
    """Rebuild a prewritten language's translated missing messages from saved JSON."""
    data = json.loads(translation_json)
    return {Copy(key): text for key, text in data["messages"].items() if key in Copy}


def translation_to_json(translation: TranslatedCopy) -> str:
    """Serialize a translation for the fixed_text_translations table."""
    return json.dumps(
        {
            "messages": {key.value: text for key, text in translation.messages.items()},
            "weekday_names": list(translation.weekday_names),
        },
        ensure_ascii=False,
    )


def translation_from_json(translation_json: str) -> TranslatedCopy:
    """Rebuild a translation from its saved JSON, dropping message ids that no longer exist."""
    data = json.loads(translation_json)
    return TranslatedCopy(
        messages={Copy(key): text for key, text in data["messages"].items() if key in Copy},
        weekday_names=tuple(data["weekday_names"]),
    )
