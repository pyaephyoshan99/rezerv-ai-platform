"""Node names, the shared setup of every node class, and `decided`."""

from enum import StrEnum

from whatsapp_ai.llm.classifier import IntentClassifier
from whatsapp_ai.localization.fixed_text_translations import FixedTextTranslations
from whatsapp_ai.models.decisions import Decision
from whatsapp_ai.orchestration.conversation_graph.state import TurnUpdate
from whatsapp_ai.orchestration.information.answers import InformationAnswers


class Node(StrEnum):
    """Node names, as they appear in the graph and its diagram."""

    # Entry: every message passes through these in order until one decides.
    COMMANDS = "commands"
    INPUT_GUARDRAILS = "input_guardrails"
    PENDING_REPLY = "pending_reply"
    CLASSIFY = "classify"
    MENU_SELECTION = "menu_selection"
    # Fixed replies and handoffs.
    GREETING = "greeting"
    THANK_YOU = "thank_you"
    INTENT_HANDOFF = "intent_handoff"
    INFORMATION_NOT_SHARED = "information_not_shared"
    CHOICE_NOT_UNDERSTOOD = "choice_not_understood"
    # Every information question of the message, answered in one reply.
    INFORMATION_ANSWER = "information_answer"
    # Booking flow.
    BOOKING_START = "booking_start"
    BOOKING_SELECT = "booking_select"
    BOOKING_CONFIRM = "booking_confirm"
    BOOKING_DECLINE = "booking_decline"
    # Cancellation flow.
    CANCELLATION_START = "cancellation_start"
    CANCELLATION_SELECT = "cancellation_select"
    CANCELLATION_CONFIRM = "cancellation_confirm"
    CANCELLATION_DECLINE = "cancellation_decline"
    # YES to a booking or cancellation question that timed out: check again, ask anew.
    CHECK_AGAIN = "check_again"
    # Credit purchase flow.
    CREDITS_START = "credits_start"
    CREDITS_SELECT = "credits_select"
    # New lead flow (unknown numbers); its first step replaces a lead_pending handoff.
    LEAD_CONSENT_GIVEN = "lead_consent_given"
    LEAD_CONSENT_REFUSED = "lead_consent_refused"
    LEAD_NAME = "lead_name"
    LEAD_EMAIL = "lead_email"


def decided(decision: Decision) -> TurnUpdate:
    """Return the update that records the turn's decision, which ends the graph."""
    return {"decision": decision}


class NodesBase:
    """What every area's nodes share: the classifier, the information answers and fixed text.

    Every node method takes the turn state and returns only the keys it changed, or None
    when it changed nothing.
    """

    def __init__(
        self,
        classifier: IntentClassifier,
        information_answers: InformationAnswers,
        fixed_text: FixedTextTranslations,
    ) -> None:
        self._classifier = classifier
        self._information_answers = information_answers
        self._fixed_text = fixed_text
