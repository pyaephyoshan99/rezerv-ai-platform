r"""Operator command: let a native speaker review a machine-translated language.

    python -m whatsapp_ai.cli.review_translations list
    python -m whatsapp_ai.cli.review_translations export --language ko --output ko-review.yaml
    python -m whatsapp_ai.cli.review_translations approve --file ko-review.yaml

`export` writes every fixed message with its English source, so the reviewer edits only
the `translation` lines. `approve` checks the edited file with the same rules as machine
translations (all messages present, {placeholders} and STAFF/MENU/YES/NO kept, seven
weekday names) and saves it with review_status 'reviewed'. Replicas use the reviewed
wording after their next restart (they keep the version they already loaded).

The file is tied to the current English text (source_version): if customer_copy.yaml
changes, the old file is refused and the language is exported and reviewed again.

A prewritten language (en, th, zh, ja, id, ms, fil) appears here only for the messages
customer_copy.yaml leaves out in it. `export` then lists those machine translations; the
reviewer copies the checked text into customer_copy.yaml, where prewritten text lives,
instead of running `approve`.
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from whatsapp_ai.config import ConfigurationError, load_settings
from whatsapp_ai.localization.customer_copy import (
    Copy,
    TranslatedCopy,
    english_source_texts,
    translation_problems,
)
from whatsapp_ai.localization.fixed_text_translations import (
    SOURCE_VERSION,
    gap_translation_from_json,
    translation_from_json,
    translation_to_json,
)
from whatsapp_ai.models.domain import has_prewritten_text
from whatsapp_ai.storage.sql_store import SqlConversationStore
from whatsapp_ai.storage.store_factory import open_conversation_store

REVIEWER_NOTE = (
    "Edit only the 'translation' lines. Keep every {placeholder} and the words STAFF, "
    "MENU, YES and NO exactly as they are. Then run: "
    "python -m whatsapp_ai.cli.review_translations approve --file <this file>"
)


class ReviewError(Exception):
    """The review cannot go ahead; the message says why and what to do."""


def review_document(language: str, translation: TranslatedCopy) -> dict[str, Any]:
    """Return the review file content: each English text next to its translation."""
    english_messages, english_weekdays = english_source_texts()
    return {
        "note": REVIEWER_NOTE,
        "language": language,
        "source_version": SOURCE_VERSION,
        "messages": {
            key.value: {"english": english_messages[key], "translation": translation.messages[key]}
            for key in Copy
        },
        "weekday_names": [
            {"english": english, "translation": translated}
            for english, translated in zip(english_weekdays, translation.weekday_names, strict=True)
        ],
    }


PREWRITTEN_REVIEWER_NOTE = (
    "Machine translations of the messages customer_copy.yaml leaves out in this language. "
    "Check each 'translation', then add it to customer_copy.yaml as "
    "messages.<message>.<language>. Keep every {placeholder} and the words STAFF, MENU, "
    "YES and NO exactly as they are."
)


def missing_messages_document(language: str, messages: dict[Copy, str]) -> dict[str, Any]:
    """Return the review file for a prewritten language's machine-translated messages."""
    english_messages, _ = english_source_texts()
    return {
        "note": PREWRITTEN_REVIEWER_NOTE,
        "language": language,
        "messages": {
            key.value: {"english": english_messages[key], "translation": text}
            for key, text in messages.items()
        },
    }


def reviewed_translation(document: dict[str, Any]) -> tuple[str, TranslatedCopy]:
    """Return the language and translation from an edited review file.

    Raises:
        ReviewError: The file is for older English text, for a prewritten language, or
            the translation breaks the rules (each problem is listed).
    """
    language = str(document.get("language", ""))
    if has_prewritten_text(language):
        raise ReviewError(f"{language} has prewritten text in customer_copy.yaml; edit it there")
    if document.get("source_version") != SOURCE_VERSION:
        raise ReviewError("The English text changed since this file was exported; export it again")
    try:
        translation = TranslatedCopy(
            messages={
                Copy(key): str(entry["translation"])
                for key, entry in (document.get("messages") or {}).items()
            },
            weekday_names=tuple(
                str(day["translation"]) for day in document.get("weekday_names") or []
            ),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ReviewError(f"The file's layout was changed ({error}); export it again") from None
    if problems := translation_problems(translation):
        raise ReviewError("The translation breaks these rules:\n  " + "\n  ".join(problems))
    return language, translation


async def list_languages(store: SqlConversationStore) -> str:
    """Return one line per translated language with its review status."""
    rows = await store.list_fixed_text_translations(SOURCE_VERSION)
    if not rows:
        return "No machine-translated languages yet for the current English text."
    return "\n".join(
        f"{language:<6}{status}"
        + (" (messages left out of customer_copy.yaml)" if has_prewritten_text(language) else "")
        for language, status in rows
    )


async def export_language(store: SqlConversationStore, language: str, output: Path) -> str:
    """Write the review file for `language`; return a confirmation line.

    Raises:
        ReviewError: There is no translation of the current English text for the language.
    """
    stored = await store.load_fixed_text_translation(language, SOURCE_VERSION)
    if stored is None:
        raise ReviewError(
            f"No translation for {language} yet. It is made when the first customer "
            "writes in that language."
        )
    if has_prewritten_text(language):
        messages = gap_translation_from_json(stored.translation_json)
        document = missing_messages_document(language, messages)
    else:
        document = review_document(language, translation_from_json(stored.translation_json))
    output.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False, width=1000),
        encoding="utf-8",
    )
    return f"Exported {language} ({stored.review_status}) to {output}"


async def approve_file(store: SqlConversationStore, review_file: Path) -> str:
    """Check the edited review file and save it as reviewed; return a confirmation line."""
    document = yaml.safe_load(review_file.read_text(encoding="utf-8")) or {}
    language, translation = reviewed_translation(document)
    await store.save_reviewed_translation(
        language, SOURCE_VERSION, translation_to_json(translation), datetime.now(UTC)
    )
    return f"Saved the reviewed {language} text. Replicas use it after their next restart."


async def run(arguments: argparse.Namespace) -> str:
    """Open the configured store, run the chosen subcommand and close the store.

    Raises:
        ConfigurationError: Settings are invalid or DATABASE_URL is not set.
        ReviewError: The subcommand cannot go ahead.
    """
    store = await open_conversation_store(load_settings())
    if store is None:
        raise ConfigurationError("DATABASE_URL is not configured")
    try:
        if arguments.command == "list":
            return await list_languages(store)
        if arguments.command == "export":
            return await export_language(store, arguments.language, arguments.output)
        return await approve_file(store, arguments.file)
    finally:
        await store.close()


def main(arguments: list[str] | None = None) -> None:
    """Parse the command line and run the subcommand; exit with the reason on failure."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="languages with machine or reviewed translations")
    export = commands.add_parser("export", help="write a language's review file")
    export.add_argument("--language", required=True, help="ISO 639 code, e.g. ko")
    export.add_argument("--output", type=Path, required=True)
    approve = commands.add_parser("approve", help="check an edited file and save it as reviewed")
    approve.add_argument("--file", type=Path, required=True)
    parsed = parser.parse_args(arguments)
    try:
        print(asyncio.run(run(parsed)))
    except (ConfigurationError, ReviewError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
