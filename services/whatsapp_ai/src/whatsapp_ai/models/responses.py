"""Gateway response contract for POST /api/v1/ai/messages (FR-01)."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from whatsapp_ai.models.decisions import ChoiceStyle
from whatsapp_ai.models.domain import (
    AttentionReason,
    Intent,
    LanguageCode,
    SuppressionReason,
    WorkflowState,
)


class ResponseChoiceOption(BaseModel):
    """One tappable choice; a tap must come back as a message whose text is `id`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    title: str
    description: str | None = None


class ResponseChoices(BaseModel):
    """The text's numbered options or YES/NO, for the gateway to show as tappable.

    `list`: a WhatsApp list message opened with `button_label`. `buttons`: reply buttons.
    `text` is the message to send with them: the reply without the numbered options or
    "reply with a number / YES / NO". `response.text` keeps the numbered version, so a
    gateway may ignore this.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    style: ChoiceStyle
    text: str
    button_label: str | None = None
    options: list[ResponseChoiceOption] = Field(min_length=1, max_length=10)


class ResponseContent(BaseModel):
    """What the gateway should send: text (with optional tappable choices), or nothing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["text", "no_action"]
    text: str | None
    choices: ResponseChoices | None = None

    @model_validator(mode="after")
    def text_matches_type(self) -> "ResponseContent":
        """Require text for a "text" response, and neither text nor choices for "no_action".

        Raises:
            ValueError: When the text or choices do not match the type.
        """
        if self.type == "text" and not self.text:
            raise ValueError("a text response needs text")
        if self.type == "no_action" and (self.text is not None or self.choices is not None):
            raise ValueError("no_action must not carry text or choices")
        return self


NO_ACTION = ResponseContent(type="no_action", text=None)


class LlmUsage(BaseModel):
    """Tokens the LLM provider reported for this message, summed over its calls.

    Informational, for recording next to a credit charge. Null on the response when no
    LLM call was made (commands, numbered and YES/NO replies, suppressed messages).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str
    calls: int
    input_tokens: int
    output_tokens: int
    # Estimated from the configured LLM prices; None when no prices are configured.
    estimated_cost_usd: float | None = None


class MessageResponse(BaseModel):
    """The response body of POST /api/v1/ai/messages, returned to the gateway.

    `intents` lists every intent detected in the message, with the one the reply acts on first;
    it is empty when the reply answers no intent (commands, menus, silence).
    `marker_preference` is the studio's configured AI marker (StudioPolicy.ai_marker), if any.
    `disclosure_required` is true when the reply starts a new AI session and carries the AI
    disclosure. `release_human_takeover` is true when the customer chose to come back to
    the assistant while waiting for staff: the gateway clears human_takeover (unless a
    staff member picked the chat up meanwhile, in which case it drops the reply).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    conversation_id: str
    correlation_id: str
    state_version: int
    intents: list[Intent]
    language: LanguageCode | None
    response: ResponseContent
    workflow_state: WorkflowState
    requires_human: bool
    needs_attention: bool
    attention_reason: AttentionReason | None
    ai_generated: bool
    disclosure_required: bool
    suppression_reason: SuppressionReason | None
    marker_preference: str | None
    # Defaults to false, so responses stored before this field existed still load.
    release_human_takeover: bool = False
    llm_usage: LlmUsage | None = None

    @model_validator(mode="before")
    @classmethod
    def accept_saved_intent_field(cls, data: Any) -> Any:
        """Load responses saved with the old `intent` field (one value, null or a list).

        A retried message replays its saved response, which may predate `intents`.
        """
        if not isinstance(data, dict) or "intent" not in data or "intents" in data:
            return data
        data = dict(data)
        intent = data.pop("intent")
        if intent is None:
            data["intents"] = []
        elif isinstance(intent, str):
            data["intents"] = [intent]
        else:
            data["intents"] = intent
        return data

    @model_validator(mode="after")
    def suppressed_responses_are_silent(self) -> "MessageResponse":
        """Require a suppression reason on "no_action" and forbid AI or disclosure flags on it.

        Raises:
            ValueError: When a "no_action" response breaks either rule.
        """
        if self.response.type == "no_action":
            if self.ai_generated or self.disclosure_required:
                raise ValueError("no_action responses are never AI-generated or disclosed")
            if self.suppression_reason is None:
                raise ValueError("no_action responses need a suppression_reason")
        return self
