"""LLM output schemas and the validated results the rest of the service uses (FR-02).

Raw model output is parsed leniently (unknown keys ignored) and then narrowed to fixed
allow-lists. Nothing the model returns grants authority on its own.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from whatsapp_ai.models.domain import Intent, LanguageCode, Sentiment, normalize_language_code

MAX_EXTRACTED_VALUE_LENGTH = 100
# More than enough for every intent there is; longer lists are invalid output.
MAX_RAW_INTENTS = 20


class LLMFailure(StrEnum):
    """Why a model call produced no usable result."""

    TIMEOUT = "timeout"
    PROVIDER_ERROR = "provider_error"
    INVALID_OUTPUT = "invalid_output"


class RawClassification(BaseModel):
    """What the classification prompt asks the model to return."""

    model_config = ConfigDict(extra="ignore")

    # Every distinct thing the message asks for, most important first.
    intents: list[str] = Field(min_length=1, max_length=MAX_RAW_INTENTS)
    language: str | None = None
    sentiment: str | None = None
    requires_human: bool = False
    needs_clarification: bool = False
    suspected_prompt_injection: bool = False
    class_name: str | None = Field(default=None, max_length=MAX_EXTRACTED_VALUE_LENGTH)
    date: str | None = Field(default=None, max_length=MAX_EXTRACTED_VALUE_LENGTH)
    time: str | None = Field(default=None, max_length=MAX_EXTRACTED_VALUE_LENGTH)
    location: str | None = Field(default=None, max_length=MAX_EXTRACTED_VALUE_LENGTH)


@dataclass(frozen=True)
class ExtractedDetails:
    """Unvalidated strings proposed by the model; dates are checked before use."""

    class_name: str | None = None
    date: str | None = None
    time: str | None = None
    location: str | None = None


@dataclass(frozen=True)
class ClassificationResult:
    """The validated classification of one customer message.

    `intents` holds every distinct allow-listed intent the message asks for, most
    important first, and is never empty. `failure` is set when the model call gave no
    usable result; the intents are then (UNKNOWN,).
    """

    intents: tuple[Intent, ...]
    language: LanguageCode | None = None
    sentiment: Sentiment = Sentiment.NEUTRAL
    requires_human: bool = False
    needs_clarification: bool = False
    # The model's view, for languages the pattern guard has no patterns for.
    suspected_prompt_injection: bool = False
    details: ExtractedDetails = field(default_factory=ExtractedDetails)
    failure: LLMFailure | None = None

    @property
    def intent(self) -> Intent:
        """The most important intent (intents[0])."""
        return self.intents[0]

    @classmethod
    def failed(cls, failure: LLMFailure) -> "ClassificationResult":
        """Return a result for a model call that failed, with intent UNKNOWN."""
        return cls(intents=(Intent.UNKNOWN,), failure=failure)


def interpret_classification(output: dict[str, Any]) -> ClassificationResult:
    """Narrow raw model output to allow-listed values. Invalid output becomes unknown."""
    try:
        raw = RawClassification.model_validate(output)
    except ValidationError:
        return ClassificationResult.failed(LLMFailure.INVALID_OUTPUT)

    return ClassificationResult(
        intents=narrow_intents(raw.intents),
        language=normalize_language_code(raw.language),
        sentiment=_parse_enum(Sentiment, raw.sentiment) or Sentiment.NEUTRAL,
        requires_human=raw.requires_human,
        needs_clarification=raw.needs_clarification,
        suspected_prompt_injection=raw.suspected_prompt_injection,
        details=ExtractedDetails(
            class_name=_clean(raw.class_name),
            date=_clean(raw.date),
            time=_clean(raw.time),
            location=_clean(raw.location),
        ),
    )


def narrow_intents(values: list[str]) -> tuple[Intent, ...]:
    """Return the allow-listed intents in order, without duplicates, never empty.

    Unknown values are dropped. A greeting, a thank-you or "unknown" alongside a real
    request is dropped too, since the request is what needs an answer; nothing usable is
    (UNKNOWN,).
    """
    intents = tuple(
        dict.fromkeys(intent for value in values if (intent := _parse_enum(Intent, value)))
    )
    requests = tuple(
        intent
        for intent in intents
        if intent not in (Intent.GREETING, Intent.THANK_YOU, Intent.UNKNOWN)
    )
    if requests:
        return requests
    return intents[:1] or (Intent.UNKNOWN,)


def _parse_enum[E](enum_type: type[E], value: str | None) -> E | None:
    """Return the enum member for a trimmed, lowercased value, or None if it is not one."""
    if value is None:
        return None
    try:
        return enum_type(value.strip().lower())
    except ValueError:
        return None


def _clean(value: str | None) -> str | None:
    """Return the trimmed value, or None when it is missing or blank."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class RawGeneratedReply(BaseModel):
    """What the reply prompt asks the model to return."""

    model_config = ConfigDict(extra="ignore")

    reply: str = Field(min_length=1, max_length=2_000)
    # May be empty: the grounding guard then rejects the reply as no_cited_facts.
    fact_ids: list[str] = Field(max_length=50)
    # The language the model says it wrote in; checked where the script cannot tell.
    language: str | None = Field(default=None, max_length=35)
