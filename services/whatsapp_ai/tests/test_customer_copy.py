"""The fixed customer copy must be complete and safe to format in every language."""

import copy
import re
from datetime import datetime

import pytest
import yaml

from whatsapp_ai.localization.customer_copy import (
    COPY_FILE,
    COPY_TABLE,
    WEEKDAY_NAMES,
    Copy,
    class_date_time,
    localized,
    validate_copy,
)
from whatsapp_ai.models.domain import Language

PLACEHOLDER = re.compile(r"\{(\w+)\}")


@pytest.mark.parametrize("key", list(Copy))
def test_every_message_has_english(key: Copy) -> None:
    assert COPY_TABLE[key][Language.ENGLISH].strip()


@pytest.mark.parametrize("key", list(Copy))
def test_every_translation_uses_the_same_placeholders(key: Copy) -> None:
    english = set(PLACEHOLDER.findall(COPY_TABLE[key][Language.ENGLISH]))
    for language, text in COPY_TABLE[key].items():
        assert set(PLACEHOLDER.findall(text)) == english, f"{key} [{language}]"


@pytest.mark.parametrize("key", list(Copy))
def test_commands_stay_in_english_in_every_language(key: Copy) -> None:
    """Customers must type STAFF / MENU / YES / NO exactly, so translations keep them."""
    english = COPY_TABLE[key][Language.ENGLISH]
    for command in ("STAFF", "MENU", "YES", "NO"):
        if re.search(rf"\b{command}\b", english):
            for language, text in COPY_TABLE[key].items():
                assert command in text, f"{key} [{language}] lost {command}"


def test_weekday_names_exist_for_every_language() -> None:
    assert set(WEEKDAY_NAMES) == set(Language)
    assert all(len(names) == 7 for names in WEEKDAY_NAMES.values())


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("en", "Tue 8 Dec, 09:00"),
        ("th", "อ. 8 ธ.ค. 09:00"),
        ("zh", "12月8日（周二）09:00"),
        ("ja", "12月8日（火）09:00"),
        ("id", "Sel 8 Des, 09:00"),
        ("sw", "Tuesday 2026-12-08, 09:00"),  # No prewritten text and no translation yet.
    ],
)
def test_class_dates_are_written_the_local_way(language: str, expected: str) -> None:
    assert class_date_time(language, datetime(2026, 12, 8, 9, 0)) == expected


def test_localized_formats_values() -> None:
    template = COPY_TABLE[Copy.DISCLOSURE][Language.INDONESIAN]

    text = localized(Copy.DISCLOSURE, Language.INDONESIAN, studio="Test Studio")

    assert "{studio}" in template
    assert text == template.replace("{studio}", "Test Studio")


# --- Validation of customer_copy.yaml ---------------------------------------------------


def load_copy_file() -> dict:
    """The parsed customer_copy.yaml."""
    return yaml.safe_load(COPY_FILE.read_text(encoding="utf-8"))


def test_shipped_copy_file_is_valid() -> None:
    assert validate_copy(load_copy_file()) == []


def test_message_without_english_is_reported() -> None:
    data = copy.deepcopy(load_copy_file())
    del data["messages"]["handoff"]["en"]

    assert "messages.handoff.en: missing text" in validate_copy(data)


def test_message_left_out_of_another_language_is_allowed() -> None:
    """It is machine-translated from English at runtime, so English alone is enough."""
    data = copy.deepcopy(load_copy_file())
    for language in ("th", "zh", "ja", "id", "ms", "fil"):
        del data["messages"]["handoff"][language]

    assert validate_copy(data) == []


def test_blank_translation_is_reported() -> None:
    data = copy.deepcopy(load_copy_file())
    data["messages"]["handoff"]["ms"] = " "

    assert validate_copy(data) == ["messages.handoff.ms: missing text"]


def test_changed_placeholder_is_reported() -> None:
    data = copy.deepcopy(load_copy_file())
    data["messages"]["disclosure"]["id"] = "Asisten AI {studio_name}. Ketik STAFF."

    assert validate_copy(data) == ["messages.disclosure.id: placeholders differ from English"]


def test_translated_command_word_is_reported() -> None:
    data = copy.deepcopy(load_copy_file())
    data["messages"]["staff_instruction"]["fil"] = "I-reply ang TAUHAN"

    assert "messages.staff_instruction.fil: must keep the command word STAFF" in validate_copy(data)


def test_unquoted_yes_parsed_as_boolean_is_reported() -> None:
    data = yaml.safe_load(
        "approved_for_production: false\nconfirmation_words:\n  affirmative: [yes]\n"
    )

    assert "confirmation_words.affirmative: needs a list of quoted words" in validate_copy(data)


def test_short_date_pattern_without_the_day_is_reported() -> None:
    data = load_copy_file()
    data["short_dates"]["th"]["pattern"] = "{weekday} {month} {time}"
    del data["short_dates"]["ms"]["months"][0]

    assert validate_copy(data) == [
        "short_dates.th.pattern: needs {weekday}, {day}, {month}, {time}",
        "short_dates.ms.months: needs twelve names, January first",
    ]


def test_unknown_message_key_is_reported() -> None:
    data = copy.deepcopy(load_copy_file())
    data["messages"]["handof"] = data["messages"]["handoff"]

    assert validate_copy(data) == ["messages.handof: unknown message"]


def test_a_command_word_inside_another_word_does_not_count() -> None:
    from whatsapp_ai.localization.customer_copy import validate_copy

    data = {
        "approved_for_production": False,
        "messages": {"handoff": {"en": "Reply NO to stop.", "th": "NOW stop"}},
    }

    assert any("must keep the command word NO" in problem for problem in validate_copy(data))
