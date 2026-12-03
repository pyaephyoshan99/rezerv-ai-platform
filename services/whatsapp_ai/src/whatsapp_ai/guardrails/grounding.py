"""Output guardrail: a generated reply is used only if it is grounded (FR-24).

A reply is accepted only when it:
- cites at least one fact, and only facts that were provided;
- is written in the expected language: by script for the prewritten languages, and for
  any other language by script where it differs from Latin plus the language the model
  declares (the script alone cannot tell Spanish from English);
- contains no link, email address or number absent from the trusted facts. Every number
  counts, single digits too (spots left and credits are usually one digit), and each is
  compared whole: a "5" is not grounded by the "5" inside "15". A clock time is one
  number, so "8:00" is grounded by "08:00".

Customer text is never grounding: a number the customer typed is not trusted just
because the reply repeats it.
"""

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from whatsapp_ai.language.detection import reply_matches_language
from whatsapp_ai.models.business import TrustedFact
from whatsapp_ai.models.domain import has_prewritten_text, normalize_language_code

_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"')\]]+", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# A clock time ("8:00", "08:00") is one number; any other run of digits is one too.
_NUMBER = re.compile(r"\d{1,2}:\d{2}|\d+")
_TRAILING_PUNCTUATION = ".,;:!?"


class GroundingRejection(StrEnum):
    """Why a generated reply failed the grounding check."""

    NO_CITED_FACTS = "no_cited_facts"
    UNKNOWN_FACT_ID = "unknown_fact_id"
    WRONG_LANGUAGE = "wrong_language"
    UNGROUNDED_LINK = "ungrounded_link"
    UNGROUNDED_EMAIL = "ungrounded_email"
    UNGROUNDED_NUMBER = "ungrounded_number"


@dataclass(frozen=True)
class GroundingResult:
    """The outcome of a grounding check; `rejection` is None when accepted."""

    rejection: GroundingRejection | None

    @property
    def is_accepted(self) -> bool:
        """Whether the reply passed every check."""
        return self.rejection is None


def check_reply_grounding(
    reply: str,
    cited_fact_ids: list[str],
    facts: list[TrustedFact],
    expected_language: str,
    *,
    customer_text: str,
    declared_language: str | None,
) -> GroundingResult:
    """Check a generated reply against the facts it was given; the first failure wins.

    Args:
        reply: The generated reply text.
        cited_fact_ids: Fact ids the model says the reply uses.
        facts: The trusted facts provided to the model.
        expected_language: The language code the reply must be written in.
        customer_text: The customer's message, used only to compare scripts for languages
            without prewritten text. Never trusted as grounding.
        declared_language: The language the model says it wrote in; must equal
            `expected_language` when that language has no prewritten text.

    Returns:
        An accepted result, or the first rejection found.
    """
    known_fact_ids = {fact.fact_id for fact in facts}
    if not cited_fact_ids:
        return GroundingResult(GroundingRejection.NO_CITED_FACTS)
    if any(fact_id not in known_fact_ids for fact_id in cited_fact_ids):
        return GroundingResult(GroundingRejection.UNKNOWN_FACT_ID)
    if not reply_matches_language(reply, expected_language, customer_text):
        return GroundingResult(GroundingRejection.WRONG_LANGUAGE)
    if not has_prewritten_text(expected_language) and (
        normalize_language_code(declared_language) != expected_language
    ):
        return GroundingResult(GroundingRejection.WRONG_LANGUAGE)

    trusted_text = " ".join(fact.text for fact in facts)
    trusted_links = {_strip_link(link) for link in _URL.findall(trusted_text)}
    if any(_strip_link(link) not in trusted_links for link in _URL.findall(reply)):
        return GroundingResult(GroundingRejection.UNGROUNDED_LINK)

    trusted_emails = {email.lower() for email in _EMAIL.findall(trusted_text)}
    if any(email.lower() not in trusted_emails for email in _EMAIL.findall(reply)):
        return GroundingResult(GroundingRejection.UNGROUNDED_EMAIL)

    trusted_numbers = _numbers(trusted_text)
    if any(number not in trusted_numbers for number in _numbers(reply)):
        return GroundingResult(GroundingRejection.UNGROUNDED_NUMBER)

    return GroundingResult(None)


def _strip_link(link: str) -> str:
    """Return the link without trailing sentence punctuation, lowercased."""
    return link.rstrip(_TRAILING_PUNCTUATION).lower()


def _numbers(text: str) -> set[str]:
    """Return the text's numbers, with clock times written without a leading zero.

    "08:00" and "8:00" are the same time, so either grounds the other; a "8" on its own
    is still not grounded by the hour of "08:00".
    """
    numbers = set()
    for number in _NUMBER.findall(_ascii_digits(text)):
        if ":" in number:
            hour, minute = number.split(":")
            number = f"{int(hour)}:{minute}"
        numbers.add(number)
    return numbers


def _ascii_digits(text: str) -> str:
    """Map Thai, full-width and other decimal digits to ASCII before comparing."""
    return "".join(
        str(unicodedata.decimal(character)) if character.isdecimal() else character
        for character in text
    )
