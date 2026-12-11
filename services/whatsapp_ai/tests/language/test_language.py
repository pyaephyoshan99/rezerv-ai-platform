"""Text normalization, language detection and validation of studio-local dates."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from whatsapp_ai.language.dates import DateProblem, validate_requested_moment
from whatsapp_ai.language.detection import (
    detect_script_language,
    reply_matches_language,
    resolve_language,
)
from whatsapp_ai.language.normalization import normalize_text
from whatsapp_ai.models.domain import Language

# --- Normalization ------------------------------------------------------------------


def test_normalization_removes_invisible_characters_and_collapses_spaces() -> None:
    assert normalize_text("  he​llo\u0007   there﻿  ") == "hello there"


def test_normalization_applies_nfc() -> None:
    decomposed = "café"
    assert normalize_text(decomposed) == "café"


def test_normalization_keeps_paragraphs_but_limits_blank_lines() -> None:
    assert normalize_text("a\r\n\r\n\r\n\r\nb") == "a\n\nb"


# --- Language detection ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("What time do you open?", Language.ENGLISH),
        ("เปิดกี่โมง", Language.THAI),
        ("你们几点开门", Language.CHINESE),
        ("何時に開きますか", Language.JAPANESE),
        ("Yoga คลาสพรุ่งนี้", Language.THAI),
        ("12", None),
        ("\U0001f44d", None),
    ],
)
def test_script_detection(text: str, expected: Language | None) -> None:
    assert detect_script_language(text) == expected


def test_script_overrules_contradicting_model_language() -> None:
    assert resolve_language("What time?", Language.THAI, None) is Language.ENGLISH


def test_han_only_text_is_japanese_when_the_model_says_so() -> None:
    han_only = "東京"
    assert resolve_language(han_only, Language.JAPANESE, None) is Language.JAPANESE
    assert resolve_language(han_only, Language.ENGLISH, None) is Language.CHINESE


def test_digit_only_reply_keeps_conversation_language() -> None:
    assert resolve_language("2", Language.ENGLISH, Language.THAI) is Language.THAI


@pytest.mark.parametrize(
    ("text", "model_language"),
    [
        ("Jam berapa studio buka hari Sabtu?", Language.INDONESIAN),
        ("Pukul berapa studio dibuka pada hari Sabtu?", Language.MALAY),
        ("Anong oras kayo bukas sa Sabado?", Language.FILIPINO),
    ],
)
def test_model_chooses_among_latin_script_languages(text: str, model_language: Language) -> None:
    assert resolve_language(text, model_language, None) is model_language


def test_latin_text_is_never_labeled_with_a_non_latin_language() -> None:
    assert resolve_language("Jam berapa buka?", Language.THAI, None) is Language.ENGLISH
    assert resolve_language("Jam berapa buka?", Language.THAI, Language.INDONESIAN) is (
        Language.INDONESIAN
    )


def test_language_switch_follows_the_new_script() -> None:
    assert resolve_language("Hello", None, Language.THAI) is Language.ENGLISH


@pytest.mark.parametrize(
    ("reply", "language", "matches"),
    [
        ("We open at 07:00.", Language.ENGLISH, True),
        ("เราเปิด 07:00", Language.ENGLISH, False),
        ("เราเปิด 07:00", Language.THAI, True),
        ("We open at 07:00.", Language.THAI, False),
        ("我们早上7点开门", Language.CHINESE, True),
        ("我们早上7点开门", Language.JAPANESE, False),
        ("午前7時に開きます", Language.JAPANESE, True),
        ("07:00", Language.ENGLISH, False),
        ("Kami buka pukul 08:00.", Language.INDONESIAN, True),
        ("Kami dibuka pada 08:00.", Language.MALAY, True),
        ("Bukas kami ng 08:00.", Language.FILIPINO, True),
        ("\u0e40\u0e23\u0e32\u0e40\u0e1b\u0e34\u0e14 08:00", Language.INDONESIAN, False),
    ],
)
def test_reply_language_check(reply: str, language: Language, matches: bool) -> None:
    assert reply_matches_language(reply, language) is matches


@pytest.mark.parametrize(
    ("reply", "declared", "matches"),
    [
        # A short Japanese answer in kanji only: Japanese when the model says so.
        ("土曜日: 08:00-18:00", "ja", True),
        ("土曜日: 08:00-18:00", "JA", True),
        ("土曜日: 08:00-18:00", None, False),
        # Han without kana that the model calls Chinese is not a Japanese reply.
        ("我们早上7点开门", "zh", False),
        # Kana still identifies Japanese whatever the model declares.
        ("午前7時に開きます", None, True),
        # A declared language never makes a Latin reply Japanese.
        ("Saturday: 08:00-18:00", "ja", False),
    ],
)
def test_japanese_reply_without_kana_needs_declared_japanese(
    reply: str, declared: str | None, matches: bool
) -> None:
    assert reply_matches_language(reply, Language.JAPANESE, declared_language=declared) is matches


# --- Studio-local dates ---------------------------------------------------------------

SINGAPORE = ZoneInfo("Asia/Singapore")
NEW_YORK = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 3, 13, 30, tzinfo=UTC)  # 21:30 in Singapore.


def validate(date_text, time_text, timezone=SINGAPORE, now=NOW, horizon=30):
    """Validate a requested date and time, by default in Singapore at NOW with 30 days ahead."""
    return validate_requested_moment(date_text, time_text, timezone, now, horizon)


def test_valid_future_date_and_time() -> None:
    result = validate("2026-11-08", "09:00")

    assert result.is_valid
    assert str(result.requested_date) == "2026-11-08"
    assert str(result.requested_time) == "09:00:00"


@pytest.mark.parametrize(
    ("date_text", "time_text", "problem"),
    [
        ("08/11/2026", None, DateProblem.MALFORMED_DATE),
        ("20261108", None, DateProblem.MALFORMED_DATE),
        ("2026-02-30", None, DateProblem.MALFORMED_DATE),
        ("2026-11-08", "9am", DateProblem.MALFORMED_TIME),
        ("2026-11-08", "25:00", DateProblem.MALFORMED_TIME),
        ("2026-11-02", None, DateProblem.PAST_DATE),
        ("2026-11-03", "20:00", DateProblem.PAST_TIME),
        ("2026-12-31", None, DateProblem.BEYOND_BOOKING_HORIZON),
    ],
)
def test_rejected_values(date_text: str, time_text: str | None, problem: DateProblem) -> None:
    assert validate(date_text, time_text).problem is problem


def test_today_uses_studio_timezone_not_utc() -> None:
    # 13:30 UTC on Nov 3 is already 21:30 in Singapore; 22:00 local is still ahead.
    assert validate("2026-11-03", "22:00").is_valid


def test_wall_time_skipped_by_dst_is_rejected() -> None:
    now = datetime(2027, 3, 1, tzinfo=UTC)
    result = validate("2027-03-14", "02:30", timezone=NEW_YORK, now=now, horizon=60)

    assert result.problem is DateProblem.NONEXISTENT_LOCAL_TIME


def test_wall_time_repeated_by_dst_is_rejected() -> None:
    now = datetime(2026, 10, 20, tzinfo=UTC)
    result = validate("2026-11-01", "01:30", timezone=NEW_YORK, now=now, horizon=60)

    assert result.problem is DateProblem.AMBIGUOUS_LOCAL_TIME
