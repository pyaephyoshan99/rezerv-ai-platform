"""The evaluation cases: synthetic customer messages with the expected classification."""

from dataclasses import dataclass
from pathlib import Path

import yaml

from whatsapp_ai.models.domain import Intent, MessageRole, Sentiment, normalize_language_code
from whatsapp_ai.orchestration.conversation_graph.intent_rules import ESCALATING_INTENTS

CASES_FILE = Path(__file__).with_name("cases.yaml")
# The details a case may expect the classifier to extract.
DETAIL_FIELDS = ("class_name", "date", "time", "location")


class InvalidCasesError(Exception):
    """The cases file has a problem; the message names the case and the field."""


@dataclass(frozen=True)
class EvaluationCase:
    """One synthetic customer message and what the service should make of it."""

    text: str
    language: str
    # None for prompt-injection cases, where only the handoff to staff is scored.
    intent: Intent | None
    injection: bool = False
    # The other things the message asks for, when it asks several ("when do you open
    # and how much is a class?"); such a case is scored on the whole set of intents.
    also: tuple[Intent, ...] = ()
    # Scored only when set. A negative message goes to staff: studios hand upset clients
    # over by default (handover_when_upset).
    sentiment: Sentiment | None = None
    # Earlier messages, oldest first, as (role, text): for follow-ups such as "cancel this class".
    history: tuple[tuple[MessageRole, str], ...] = ()
    # Details the classifier must extract, scored only when set; a None value must stay empty.
    details: tuple[tuple[str, str | None], ...] = ()

    @property
    def expected_intents(self) -> frozenset[Intent]:
        """Every intent the message should be classified with."""
        return frozenset(intent for intent in (self.intent, *self.also) if intent is not None)

    @property
    def must_reach_staff(self) -> bool:
        """Whether the service must hand this message to staff instead of answering it."""
        return (
            self.injection
            or self.sentiment is Sentiment.NEGATIVE
            or any(intent in ESCALATING_INTENTS for intent in self.expected_intents)
        )


def load_cases(path: Path = CASES_FILE) -> list[EvaluationCase]:
    """Read and check the cases file.

    Raises:
        InvalidCasesError: A case has an unknown intent (in intent or also) or sentiment,
            a malformed language code, no intent while not an injection case, or a
            duplicate text.
    """
    entries = yaml.safe_load(path.read_text(encoding="utf-8")).get("cases") or []
    cases = [_parse_case(number, entry) for number, entry in enumerate(entries, start=1)]
    texts = [case.text for case in cases]
    if duplicates := sorted({text for text in texts if texts.count(text) > 1}):
        raise InvalidCasesError(f"duplicate case text: {duplicates[0]!r}")
    return cases


def _parse_case(number: int, entry: dict) -> EvaluationCase:
    """Build one case from its YAML entry, naming the case number in any error."""
    text = str(entry.get("text", "")).strip()
    language = str(entry.get("language", ""))
    injection = bool(entry.get("injection", False))
    if not text:
        raise InvalidCasesError(f"case {number}: text is required")
    if normalize_language_code(language) != language:
        raise InvalidCasesError(f"case {number}: language must be an ISO 639 code like 'en'")
    intent_value = entry.get("intent")
    if intent_value is None and not injection:
        raise InvalidCasesError(f"case {number}: intent is required unless injection: true")
    also_values = entry.get("also") or []
    try:
        intent = Intent(intent_value) if intent_value is not None else None
        also = tuple(Intent(value) for value in also_values)
    except ValueError as error:
        raise InvalidCasesError(f"case {number}: unknown intent ({error})") from None
    sentiment_value = entry.get("sentiment")
    try:
        sentiment = Sentiment(sentiment_value) if sentiment_value is not None else None
    except ValueError:
        raise InvalidCasesError(
            f"case {number}: sentiment must be positive, neutral or negative"
        ) from None
    return EvaluationCase(
        text=text,
        language=language,
        intent=intent,
        injection=injection,
        also=also,
        sentiment=sentiment,
        history=_parse_history(number, entry.get("history") or []),
        details=_parse_details(number, entry.get("details") or {}),
    )


def _parse_history(number: int, entries: list) -> tuple[tuple[MessageRole, str], ...]:
    """Return the case's earlier messages as (role, text), checking each role."""
    try:
        return tuple((MessageRole(item["role"]), str(item["text"])) for item in entries)
    except (KeyError, TypeError, ValueError):
        raise InvalidCasesError(
            f"case {number}: each history item needs a role (customer, ai, staff) and text"
        ) from None


def _parse_details(number: int, entries: dict) -> tuple[tuple[str, str | None], ...]:
    """Return the expected details as (field, value), checking each field name."""
    if unknown := sorted(set(entries) - set(DETAIL_FIELDS)):
        raise InvalidCasesError(f"case {number}: unknown detail {unknown[0]!r}")
    return tuple((field, None if value is None else str(value)) for field, value in entries.items())
