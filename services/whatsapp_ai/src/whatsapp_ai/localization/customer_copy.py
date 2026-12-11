"""Fixed customer-facing text, loaded from customer_copy.yaml (FR-03, FR-07, FR-23).

Translators edit the YAML file; code refers to messages through the `Copy` enum. The
file is validated when this module is imported, so a missing translation, a broken
placeholder or a lost command word stops startup instead of reaching a customer.

Every message needs English. The other prewritten languages (`Language`) may leave a
message out: it is then machine-translated from English at runtime (add_gap_translation,
see fixed_text_translations.py), so adding a message only takes an English line. Any other
language uses a machine translation of all the English text once one has been added with
add_translation. Until a translation exists, English is used.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from whatsapp_ai.models.domain import Language, LanguageCode, has_prewritten_text

COPY_FILE = Path(__file__).with_name("customer_copy.yaml")
COMMAND_WORDS = ("STAFF", "MENU", "YES", "NO", "SKIP")
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


class Copy(StrEnum):
    """Ids of the fixed customer messages; each value is a key under `messages` in the YAML."""

    DISCLOSURE = "disclosure"
    STAFF_INSTRUCTION = "staff_instruction"
    HANDOFF = "handoff"
    FOLLOW_UP_AT_OPENING = "follow_up_at_opening"
    FOLLOW_UP_WHEN_AVAILABLE = "follow_up_when_available"
    GREETING = "greeting"
    THANK_YOU = "thank_you"
    MY_BOOKINGS = "my_bookings"
    NO_UPCOMING_BOOKINGS = "no_upcoming_bookings"
    WELCOME_LINE = "welcome_line"
    WELCOME = "welcome"
    MENU_HEADER = "menu_header"
    REPLY_WITH_NUMBER = "reply_with_number"
    SEE_OPTIONS_BUTTON = "see_options_button"
    SEE_CLASSES_BUTTON = "see_classes_button"
    SEE_BOOKINGS_BUTTON = "see_bookings_button"
    SEE_PACKAGES_BUTTON = "see_packages_button"
    YES_BUTTON = "yes_button"
    NO_BUTTON = "no_button"
    CHOICE_NOT_UNDERSTOOD = "choice_not_understood"
    MESSAGE_NOT_UNDERSTOOD = "message_not_understood"
    CHOICES_EXPIRED = "choices_expired"
    CHECKED_AGAIN = "checked_again"
    HANDOFF_WAITING = "handoff_waiting"
    FOLLOW_UP_WHEN_TEAM_BACK = "follow_up_when_team_back"
    BACK_TO_ASSISTANT_OFFER = "back_to_assistant_offer"
    BACK_TO_ASSISTANT_BUTTON = "back_to_assistant_button"
    BACK_WITH_ASSISTANT = "back_with_assistant"
    NO_MATCHING_CLASSES = "no_matching_classes"
    SELECT_CLASS = "select_class"
    CLASS_NOT_BOOKABLE = "class_not_bookable"
    AVAILABILITY_SPOTS = "availability_spots"
    AVAILABILITY_OPEN = "availability_open"
    AVAILABILITY_FULL = "availability_full"
    CONFIRM_BOOKING = "confirm_booking"
    CONFIRM_BOOKING_BUTTONS = "confirm_booking_buttons"
    BOOKING_CONFIRMED = "booking_confirmed"
    BOOKING_NOT_MADE = "booking_not_made"
    SELECT_BOOKING_TO_CANCEL = "select_booking_to_cancel"
    NO_CANCELLABLE_BOOKINGS = "no_cancellable_bookings"
    CONFIRM_CANCELLATION = "confirm_cancellation"
    CONFIRM_CANCELLATION_BUTTONS = "confirm_cancellation_buttons"
    CANCELLATION_CONFIRMED = "cancellation_confirmed"
    CANCELLATION_NOT_MADE = "cancellation_not_made"
    SELECT_CREDIT_PACKAGE = "select_credit_package"
    CHECKOUT_LINK = "checkout_link"
    CHECKOUT_LINK_UNAVAILABLE = "checkout_link_unavailable"
    CHECKOUT_LINK_EXPIRY = "checkout_link_expiry"
    PAYMENT_RECEIVED = "payment_received"
    PAYMENT_PENDING = "payment_pending"
    CREDITS_LEFT = "credits_left"
    MENU_CLASS_SCHEDULE = "menu_class_schedule"
    MENU_BOOK_CLASS = "menu_book_class"
    MENU_CANCEL_CLASS = "menu_cancel_class"
    MENU_BUY_CREDITS = "menu_buy_credits"
    MENU_PRICING = "menu_pricing"
    MENU_MEMBERSHIPS = "menu_memberships"
    MENU_BUSINESS_HOURS = "menu_business_hours"
    MENU_LOCATION = "menu_location"
    MENU_STAFF = "menu_staff"
    LEAD_CONSENT = "lead_consent"
    LEAD_CONSENT_BUTTONS = "lead_consent_buttons"
    LEAD_PRIVACY = "lead_privacy"
    LEAD_ASK_NAME = "lead_ask_name"
    LEAD_NAME_INVALID = "lead_name_invalid"
    LEAD_ASK_EMAIL = "lead_ask_email"
    LEAD_EMAIL_INVALID = "lead_email_invalid"
    LEAD_SAVED = "lead_saved"


class CopyFileError(Exception):
    """customer_copy.yaml is missing a translation or breaks an editing rule."""


def validate_copy(data: Any) -> list[str]:
    """Return every rule the copy data breaks; an empty list means it is valid."""
    if not isinstance(data, dict):
        return ["the file must contain a mapping"]
    problems: list[str] = []
    if not isinstance(data.get("approved_for_production"), bool):
        problems.append("approved_for_production must be true or false")
    problems += _message_problems(data.get("messages"))
    problems += _weekday_problems(data.get("weekday_names"))
    problems += _short_date_problems(data.get("short_dates"))
    problems += _confirmation_word_problems(data.get("confirmation_words"))
    return problems


def _text_problems(location: str, text: Any, english: str) -> list[str]:
    """Return what is wrong with one translation of an English message."""
    if not isinstance(text, str) or not text.strip():
        return [f"{location}: missing text"]
    problems = []
    if set(_PLACEHOLDER.findall(text)) != set(_PLACEHOLDER.findall(english)):
        problems.append(f"{location}: placeholders differ from English")
    for word in COMMAND_WORDS:
        if re.search(rf"\b{word}\b", english) and not re.search(rf"\b{word}\b", text):
            problems.append(f"{location}: must keep the command word {word}")
    return problems


def _message_problems(messages: Any) -> list[str]:
    """Check every Copy message: English is required, other languages are checked if present.

    A prewritten language may leave a message out; it is machine-translated at runtime.
    """
    if not isinstance(messages, dict):
        return ["messages must be a mapping"]
    problems = [f"messages.{key}: unknown message" for key in set(messages) - set(Copy)]
    for key in Copy:
        translations = messages.get(key.value)
        if not isinstance(translations, dict):
            problems.append(f"messages.{key.value}: missing")
            continue
        english = translations.get(Language.ENGLISH.value)
        for language in Language:
            text = translations.get(language.value)
            if text is None and language is not Language.ENGLISH:
                continue  # Left out on purpose: machine-translated from English.
            location = f"messages.{key.value}.{language.value}"
            problems += _text_problems(location, text, english if isinstance(english, str) else "")
    return problems


def _weekday_problems(weekday_names: Any) -> list[str]:
    """Check that every prewritten language has seven weekday names, Monday first."""
    if not isinstance(weekday_names, dict):
        return ["weekday_names must be a mapping"]
    return [
        f"weekday_names.{language.value}: needs seven names, Monday first"
        for language in Language
        if not _is_list_of_text(weekday_names.get(language.value), length=7)
    ]


_SHORT_DATE_FIELDS = ("{weekday}", "{day}", "{month}", "{time}")


def _short_date_problems(short_dates: Any) -> list[str]:
    """Check every prewritten language's date pattern, short weekdays and short months."""
    if not isinstance(short_dates, dict):
        return ["short_dates must be a mapping"]
    problems = []
    for language in Language:
        entry = short_dates.get(language.value)
        location = f"short_dates.{language.value}"
        if not isinstance(entry, dict):
            problems.append(f"{location}: missing")
            continue
        pattern = entry.get("pattern")
        if not isinstance(pattern, str) or not all(f in pattern for f in _SHORT_DATE_FIELDS):
            problems.append(f"{location}.pattern: needs {', '.join(_SHORT_DATE_FIELDS)}")
        if not _is_list_of_text(entry.get("weekdays"), length=7):
            problems.append(f"{location}.weekdays: needs seven names, Monday first")
        if not _is_list_of_text(entry.get("months"), length=12):
            problems.append(f"{location}.months: needs twelve names, January first")
    return problems


def _confirmation_word_problems(words: Any) -> list[str]:
    """Check that the affirmative and negative confirmation words are non-empty lists."""
    if not isinstance(words, dict):
        return ["confirmation_words must be a mapping"]
    return [
        f"confirmation_words.{group}: needs a list of quoted words"
        for group in ("affirmative", "negative")
        if not _is_list_of_text(words.get(group))
    ]


def _is_list_of_text(value: Any, length: int | None = None) -> bool:
    """Whether value is a non-empty list of non-blank strings, of `length` items if given."""
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, str) and item.strip() for item in value)
        and (length is None or len(value) == length)
    )


def _load_copy_file() -> dict[str, Any]:
    """Read and validate customer_copy.yaml.

    Raises:
        CopyFileError: When the file breaks any rule in validate_copy.
    """
    data = yaml.safe_load(COPY_FILE.read_text(encoding="utf-8"))
    problems = validate_copy(data)
    if problems:
        raise CopyFileError(f"{COPY_FILE.name} is invalid: " + "; ".join(problems))
    return data


_COPY_DATA = _load_copy_file()

COPY_APPROVED_FOR_PRODUCTION: bool = _COPY_DATA["approved_for_production"]
# The prewritten text; a language that leaves a message out has no entry for it.
COPY_TABLE: dict[Copy, dict[Language, str]] = {
    key: {
        language: text
        for language in Language
        if (text := _COPY_DATA["messages"][key.value].get(language.value)) is not None
    }
    for key in Copy
}
# Messages each prewritten language leaves out, to machine-translate from English.
MISSING_PREWRITTEN: dict[Language, tuple[Copy, ...]] = {
    language: missing
    for language in Language
    if (missing := tuple(key for key in Copy if language not in COPY_TABLE[key]))
}
WEEKDAY_NAMES: dict[Language, tuple[str, ...]] = {
    language: tuple(_COPY_DATA["weekday_names"][language.value]) for language in Language
}


@dataclass(frozen=True)
class ShortDateFormat:
    """How one prewritten language writes a class date, e.g. "Tue 8 Dec, 09:00"."""

    pattern: str
    weekdays: tuple[str, ...]
    months: tuple[str, ...]


SHORT_DATES: dict[Language, ShortDateFormat] = {
    language: ShortDateFormat(
        pattern=entry["pattern"],
        weekdays=tuple(entry["weekdays"]),
        months=tuple(entry["months"]),
    )
    for language in Language
    if (entry := _COPY_DATA["short_dates"][language.value])
}
# Accepted only while a confirmation is pending. English YES/NO always work.
CONFIRMATION_WORDS: dict[str, frozenset[str]] = {
    "yes": frozenset(word.casefold() for word in _COPY_DATA["confirmation_words"]["affirmative"]),
    "no": frozenset(word.casefold() for word in _COPY_DATA["confirmation_words"]["negative"]),
}


# --- Machine translations for languages without prewritten text ------------------------


@dataclass(frozen=True)
class TranslatedCopy:
    """Every fixed message and weekday name in one language without prewritten text."""

    messages: dict[Copy, str]
    weekday_names: tuple[str, ...]


# Filled at runtime, one entry per language; never holds customer text.
_TRANSLATIONS: dict[str, TranslatedCopy] = {}
# Machine translations of the messages a prewritten language leaves out, by language.
_GAP_TRANSLATIONS: dict[str, dict[Copy, str]] = {}


def english_source_texts() -> tuple[dict[Copy, str], tuple[str, ...]]:
    """Return the English text that translations are made from: messages, weekday names."""
    english = {key: COPY_TABLE[key][Language.ENGLISH] for key in Copy}
    return english, WEEKDAY_NAMES[Language.ENGLISH]


def message_problems(key: Copy, text: Any) -> list[str]:
    """Return what one machine-translated message breaks (placeholders, command words)."""
    return _text_problems(key.value, text, COPY_TABLE[key][Language.ENGLISH])


def translation_problems(translation: TranslatedCopy) -> list[str]:
    """Return what a machine translation breaks; same rules as the file. Empty means valid."""
    problems = [f"{key.value}: missing" for key in Copy if key not in translation.messages]
    for key, text in translation.messages.items():
        problems += _text_problems(key.value, text, COPY_TABLE[key][Language.ENGLISH])
    if not _is_list_of_text(list(translation.weekday_names), length=7):
        problems.append("weekday_names: needs seven names, Monday first")
    return problems


def add_translation(language: LanguageCode, translation: TranslatedCopy) -> None:
    """Use `translation` for `language` from now on, in this process only.

    Raises:
        ValueError: When `language` is a prewritten language.
        CopyFileError: When the translation breaks the same rules as the file.
    """
    if has_prewritten_text(language):
        raise ValueError(f"{language} has prewritten text; it is never machine-translated")
    if problems := translation_problems(translation):
        raise CopyFileError(f"translation to {language} is invalid: " + "; ".join(problems))
    _TRANSLATIONS[language] = translation


def missing_prewritten_messages(language: LanguageCode) -> tuple[Copy, ...]:
    """Return the messages a prewritten language leaves out; empty for any other language."""
    return MISSING_PREWRITTEN.get(language, ()) if has_prewritten_text(language) else ()


def gap_translation_problems(language: LanguageCode, messages: dict[Copy, str]) -> list[str]:
    """Return what a translation of a prewritten language's missing messages breaks.

    Every missing message must be there, with the same rules as the file. Messages that
    are no longer missing are ignored. Empty means valid.
    """
    problems = []
    for key in missing_prewritten_messages(language):
        if key not in messages:
            problems.append(f"{key.value}: missing")
        else:
            problems += _text_problems(key.value, messages[key], COPY_TABLE[key][Language.ENGLISH])
    return problems


def add_gap_translation(language: LanguageCode, messages: dict[Copy, str]) -> None:
    """Use `messages` for the messages prewritten `language` leaves out, in this process only.

    Raises:
        ValueError: When `language` has no prewritten text.
        CopyFileError: When the translation breaks the same rules as the file.
    """
    if not has_prewritten_text(language):
        raise ValueError(f"{language} has no prewritten text; use add_translation")
    if problems := gap_translation_problems(language, messages):
        raise CopyFileError(f"translation to {language} is invalid: " + "; ".join(problems))
    missing = missing_prewritten_messages(language)
    _GAP_TRANSLATIONS[language] = {key: messages[key] for key in missing}


def has_fixed_text(language: LanguageCode) -> bool:
    """Whether every fixed message exists in `language`, prewritten or machine-translated.

    False means some messages are still sent in English.
    """
    if has_prewritten_text(language):
        return not missing_prewritten_messages(language) or language in _GAP_TRANSLATIONS
    return language in _TRANSLATIONS


def localized(key: Copy, language: LanguageCode, **values: str) -> str:
    """Return message `key` in `language` with its placeholders filled from `values`.

    Uses the prewritten text, then a machine translation, then English.
    """
    english = COPY_TABLE[key][Language.ENGLISH]
    if has_prewritten_text(language):
        template = (
            COPY_TABLE[key].get(Language(language))
            or _GAP_TRANSLATIONS.get(language, {}).get(key)
            or english
        )
    elif translation := _TRANSLATIONS.get(language):
        template = translation.messages[key]
    else:
        template = english
    return template.format(**values)


def class_date_time(language: LanguageCode, local: datetime) -> str:
    """Return a studio-local date and time the way `language` writes it, e.g. "Tue 8 Dec, 09:00".

    A language without prewritten text gets "weekday YYYY-MM-DD, HH:MM" with the
    translated weekday name, so no month names need translating.
    """
    time = f"{local:%H:%M}"
    if has_prewritten_text(language):
        short = SHORT_DATES[Language(language)]
        return short.pattern.format(
            weekday=short.weekdays[local.weekday()],
            day=str(local.day),
            month=short.months[local.month - 1],
            time=time,
        )
    return f"{weekday_name(language, local.weekday())} {local:%Y-%m-%d}, {time}"


def weekday_name(language: LanguageCode, weekday: int) -> str:
    """Return the weekday's name in `language`; Monday is 0, as in datetime.weekday()."""
    if has_prewritten_text(language):
        return WEEKDAY_NAMES[Language(language)][weekday]
    if translation := _TRANSLATIONS.get(language):
        return translation.weekday_names[weekday]
    return WEEKDAY_NAMES[Language.ENGLISH][weekday]
