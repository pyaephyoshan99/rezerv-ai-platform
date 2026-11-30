"""Deterministic text commands: STAFF, MENU, YES/NO, SKIP and numbered replies (FR-04).

A confirmation can also be answered 1 (YES) or 2 (NO): the messages no longer offer the
numbers, but customers used to numbered menus still type them, in any language.

Recognition uses NFKC folding, case folding and removal of trailing punctuation. Only an
exact command counts; a sentence that merely contains "staff" is free text. None of
these paths ever call the classification model.
"""

import unicodedata
from enum import StrEnum

from whatsapp_ai.language.normalization import remove_invisible_characters
from whatsapp_ai.localization.customer_copy import CONFIRMATION_WORDS

MAX_MENU_NUMBER_DIGITS = 2


class Command(StrEnum):
    """The exact text commands a customer can send at any time."""

    STAFF = "staff"
    MENU = "menu"


class Confirmation(StrEnum):
    """A customer's answer to a YES/NO question."""

    YES = "yes"
    NO = "no"


# Numbers still accepted in a confirmation step: 1 means YES, 2 means NO.
_NUMBERED_CONFIRMATIONS = {1: Confirmation.YES, 2: Confirmation.NO}


def fold_command_text(text: str) -> str:
    """Return text folded for command matching: NFKC, case-folded, no trailing punctuation.

    Invisible characters and surrounding whitespace are removed too.
    """
    folded = unicodedata.normalize("NFKC", remove_invisible_characters(text)).casefold().strip()
    while folded and unicodedata.category(folded[-1]).startswith("P"):
        folded = folded[:-1].rstrip()
    return folded


def parse_command(text: str) -> Command | None:
    """Return the command when the whole text is exactly STAFF or MENU, otherwise None."""
    folded = fold_command_text(text)
    return Command(folded) if folded in (Command.STAFF.value, Command.MENU.value) else None


def parse_confirmation(text: str, *, accept_numbers: bool = False) -> Confirmation | None:
    """Return YES/NO or a local confirmation word; with accept_numbers, also 1 or 2.

    Numbers count only while a confirmation is the question, so a menu choice "1" is
    never read as YES.
    """
    folded = fold_command_text(text)
    for answer in Confirmation:
        if folded in CONFIRMATION_WORDS[answer.value]:
            return answer
    if accept_numbers:
        return _NUMBERED_CONFIRMATIONS.get(parse_menu_number(text))
    return None


def is_skip(text: str) -> bool:
    """Whether the reply skips an optional question: exactly SKIP, or NO in any language."""
    return fold_command_text(text) == "skip" or parse_confirmation(text) is Confirmation.NO


def parse_menu_number(text: str) -> int | None:
    """Return the number when the reply is only a number from 1 to 99, otherwise None.

    Thai and full-width digits count.
    """
    folded = fold_command_text(text)
    if not folded or len(folded) > MAX_MENU_NUMBER_DIGITS or not folded.isdecimal():
        return None
    # int() understands every Unicode decimal digit, including Thai.
    number = int(folded)
    return number if number >= 1 else None
