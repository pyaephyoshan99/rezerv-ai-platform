"""Language-neutral rendering of trusted business data for fixed-text replies.

Class dates are written the way each prewritten language writes them ("Tue 8 Dec, 09:00"
in English; short_dates in customer_copy.yaml). Other languages get the ISO date
with a translated weekday ("martes 2026-12-08, 09:00"), so no month names are translated.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from whatsapp_ai.localization.customer_copy import Copy, class_date_time, localized
from whatsapp_ai.models.business import ClassOccurrence, CreditPackage, CustomerBooking
from whatsapp_ai.models.decisions import ChoiceOption, ChoiceStyle, ReplyChoices
from whatsapp_ai.models.domain import LanguageCode

# WhatsApp's limits for tappable choices (characters).
LIST_ROW_TITLE_LIMIT = 24
LIST_ROW_DESCRIPTION_LIMIT = 72
BUTTON_TITLE_LIMIT = 20  # Also the list's open button.
# Option labels join their parts with this; the first part becomes a list row's title.
_LABEL_SEPARATOR = " · "
# The choice ids a YES/NO tap sends back: 1 and 2 count as YES and NO while a
# confirmation is pending, in every language.
_YES_CHOICE_ID = "1"
_NO_CHOICE_ID = "2"


def format_local_moment(moment: datetime, language: LanguageCode, zone: ZoneInfo) -> str:
    """Return the moment's studio-local date and time in `language`, e.g. "Tue 8 Dec, 09:00"."""
    return class_date_time(language, moment.astimezone(zone))


def format_local_time(moment: datetime, zone: ZoneInfo) -> str:
    """Return the moment's studio-local clock time as HH:MM, e.g. for a link's expiry."""
    return f"{moment.astimezone(zone):%H:%M}"


def format_occurrence(occurrence: ClassOccurrence, language: LanguageCode, zone: ZoneInfo) -> str:
    """Return "class · start · location" for a class occurrence; location when known."""
    return _class_line(
        occurrence.class_name, occurrence.starts_at, occurrence.location, language, zone
    )


def format_booking(booking: CustomerBooking, language: LanguageCode, zone: ZoneInfo) -> str:
    """Return "class · start · location" for a customer booking; location when known."""
    return _class_line(booking.class_name, booking.starts_at, booking.location, language, zone)


def _class_line(
    class_name: str,
    starts_at: datetime,
    location: str | None,
    language: LanguageCode,
    zone: ZoneInfo,
) -> str:
    """Return "class · start · location", leaving out an unknown location."""
    parts = [class_name, format_local_moment(starts_at, language, zone)]
    if location:
        parts.append(location)
    return _LABEL_SEPARATOR.join(parts)


def format_credit_package(package: CreditPackage) -> str:
    """Return "name (credits) · price" for a credit package."""
    return _LABEL_SEPARATOR.join((f"{package.name} ({package.credits})", package.price.display()))


def numbered_list(heading: str, option_labels: list[str], language: LanguageCode) -> str:
    """Return the given heading text, options numbered from 1, and the reply-with-number line.

    The heading is fixed text or text written at runtime (an AI-written explanation).
    """
    lines = [heading]
    lines += [f"{number}. {label}" for number, label in enumerate(option_labels, start=1)]
    lines.append(localized(Copy.REPLY_WITH_NUMBER, language))
    return "\n".join(lines)


def list_choices(
    question: str, option_labels: list[str], button: Copy, language: LanguageCode
) -> ReplyChoices:
    """Return the options of a numbered list as tappable list rows, numbered from 1.

    Args:
        question: The text shown with the list (the list's heading), without the options.
        option_labels: The labels of the numbered list, in order. A label's first part
            ("Yoga Flow" of "Yoga Flow · Wed 4 Nov, 18:30 · Studio B") becomes
            the row title and the rest its description, both cut to WhatsApp's limits.
        button: The fixed text of the button that opens the list, such as "See classes".
        language: The reply language.

    Tapping a row sends its number, like typing it.
    """
    options = tuple(
        ChoiceOption(str(number), *_row_title_and_description(label))
        for number, label in enumerate(option_labels, start=1)
    )
    return ReplyChoices(
        style=ChoiceStyle.LIST,
        text=question,
        options=options,
        button_label=_button_title(button, language),
    )


def yes_no_choices(question: str, language: LanguageCode) -> ReplyChoices:
    """Return YES and NO as two buttons under `question`.

    `question` is the confirmation without "reply YES or NO". A tap sends 1 or 2, which a
    pending confirmation reads as YES or NO.
    """
    return ReplyChoices(
        style=ChoiceStyle.BUTTONS,
        text=question,
        options=(
            ChoiceOption(_YES_CHOICE_ID, _button_title(Copy.YES_BUTTON, language)),
            ChoiceOption(_NO_CHOICE_ID, _button_title(Copy.NO_BUTTON, language)),
        ),
    )


# A tap on "Back to assistant" sends 1, like typing it; MENU works the same way.
BACK_TO_ASSISTANT_CHOICE_ID = "1"


def back_to_assistant_choices(language: LanguageCode) -> ReplyChoices:
    """Return the one "Back to assistant" button offered under a handoff.

    The handoff text itself goes with it (the response builder adds it), so `text` is
    empty here.
    """
    return ReplyChoices(
        style=ChoiceStyle.BUTTONS,
        text="",
        options=(
            ChoiceOption(
                BACK_TO_ASSISTANT_CHOICE_ID,
                _button_title(Copy.BACK_TO_ASSISTANT_BUTTON, language),
            ),
        ),
    )


def _row_title_and_description(label: str) -> tuple[str, str | None]:
    """Split an option label into a list row's title and description, within the limits.

    When the title had to be cut and the label has no other parts, the whole label becomes
    the description, so nothing is lost.
    """
    first, _, rest = label.partition(_LABEL_SEPARATOR)
    title = _shorten(first, LIST_ROW_TITLE_LIMIT)
    if not rest and title != first:
        rest = label
    return title, _shorten(rest, LIST_ROW_DESCRIPTION_LIMIT) if rest else None


def _button_title(key: Copy, language: LanguageCode) -> str:
    """Return the fixed text for a button, cut to WhatsApp's button limit."""
    return _shorten(localized(key, language), BUTTON_TITLE_LIMIT)


def _shorten(text: str, limit: int) -> str:
    """Return the text, cut with an ellipsis when it is longer than `limit` characters."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
