"""The internal outcome of routing one message, before it becomes a gateway response."""

from dataclasses import dataclass, replace
from enum import StrEnum

from whatsapp_ai.models.domain import (
    AttentionReason,
    ConversationState,
    Intent,
    LanguageCode,
    SuppressionReason,
)


class DecisionKind(StrEnum):
    """What the orchestrator decided to do with one message."""

    REPLY = "reply"  # Send `body` to the customer.
    HANDOFF = "handoff"  # Fixed handoff text; the conversation needs staff attention.
    SUPPRESSED = "suppressed"  # Send nothing.


class ChoiceStyle(StrEnum):
    """How a messaging channel may show a reply's choices as something to tap."""

    LIST = "list"  # A list the customer opens and picks one row from (WhatsApp: up to 10).
    BUTTONS = "buttons"  # Buttons under the message (WhatsApp: up to 3).


@dataclass(frozen=True)
class ChoiceOption:
    """One tappable choice.

    `choice_id` is the text a tap sends back as the customer's message ("1", "2"...), so a
    tap is handled exactly like typing that number.
    """

    choice_id: str
    title: str
    description: str | None = None


@dataclass(frozen=True)
class ReplyChoices:
    """The choices of a reply that asks the customer to pick one.

    `text` is the reply to show with the tappable choices: the question alone, without the
    numbered options or "reply with a number / YES / NO". The decision's body keeps the
    numbered version, for channels that cannot show choices. `button_label` opens a LIST.
    """

    style: ChoiceStyle
    text: str
    options: tuple[ChoiceOption, ...]
    button_label: str | None = None


class HandoffStyle(StrEnum):
    """Which fixed text a handoff reply uses."""

    STANDARD = "standard"  # "Thanks for reaching out!..." plus a follow-up line.
    NEUTRAL = "neutral"  # Follow-up line only (suspected prompt injection).
    CHECKOUT_LINK_PENDING = "checkout_link_pending"  # "A team member will send a link."
    LEAD_SAVED = "lead_saved"  # "I've passed your details to our team."


@dataclass(frozen=True)
class Decision:
    """What to do with one message and the workflow state to store afterwards.

    `intents` lists every intent of the message, the one the decision acts on first; it is
    empty when the decision answers no intent (commands, menus, silence).
    `body` is the reply text for REPLY; a HANDOFF gets its text from `handoff_style`.
    `attention_reason` is set when staff must look at the conversation, and
    `suppression_reason` when the decision is SUPPRESSED. `choices` makes a REPLY's
    numbered options or YES/NO tappable. `release_human_takeover` asks the gateway to give
    the chat back to the AI: the customer chose to return to the assistant before staff
    replied.
    """

    kind: DecisionKind
    intents: tuple[Intent, ...]
    language: LanguageCode
    next_state: ConversationState
    body: str | None = None
    attention_reason: AttentionReason | None = None
    suppression_reason: SuppressionReason | None = None
    handoff_style: HandoffStyle = HandoffStyle.STANDARD
    choices: ReplyChoices | None = None
    release_human_takeover: bool = False

    def with_text_before(self, text: str) -> "Decision":
        """Return the decision with `text` put before its reply, and before its choices' text.

        For an answer placed ahead of a flow's list or a payment offer, so both versions of
        the reply (numbered and tappable) carry it.
        """
        choices = self.choices
        if choices is not None:
            choices = replace(choices, text=f"{text}\n\n{choices.text}")
        return replace(self, body=f"{text}\n\n{self.body}", choices=choices)
