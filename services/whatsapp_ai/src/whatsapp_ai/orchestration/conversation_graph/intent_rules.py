"""Which intents go to staff, which are answered, and which start a flow (FR-07).

A message may ask several things, so every rule here works on the message's intents,
most important first. The conversation graph routes with these rules; the evaluation
tool uses the same rules to score handoffs.
"""

from whatsapp_ai.models.classification import ClassificationResult
from whatsapp_ai.models.domain import AttentionReason, Intent, Sentiment

# Intents a person must handle, with the reason staff see. Any of them anywhere in a
# message sends the whole message to staff.
ESCALATING_INTENTS: dict[Intent, AttentionReason] = {
    Intent.HUMAN_REQUEST: AttentionReason.HUMAN_REQUESTED,
    Intent.COMPLAINT: AttentionReason.COMPLAINT,
    Intent.REFUND_REQUEST: AttentionReason.REFUND_REQUEST,
    Intent.MEMBERSHIP_FREEZE: AttentionReason.MEMBERSHIP_FREEZE,
    Intent.PAYMENT_PROBLEM: AttentionReason.PAYMENT_PROBLEM,
    Intent.MEDICAL_QUESTION: AttentionReason.MEDICAL_QUESTION,
    Intent.UNKNOWN: AttentionReason.UNSUPPORTED_REQUEST,
}

# Questions answered from trusted facts; all of them in one message get one reply.
INFORMATION_INTENTS = frozenset(
    {
        Intent.BUSINESS_HOURS,
        Intent.LOCATION,
        Intent.FAQ,
        Intent.CLASS_SCHEDULE,
        Intent.CLASS_AVAILABILITY,
        Intent.PRICING,
        Intent.MEMBERSHIP_INFO,
        Intent.CREDIT_BALANCE,
        Intent.MY_BOOKINGS,
    }
)

# Multi-step flows that change business data; at most one starts per message.
FLOW_INTENTS = frozenset({Intent.BOOK_CLASS, Intent.CANCEL_CLASS, Intent.BUY_CREDITS})


def escalation_reason(
    classification: ClassificationResult, handover_when_upset: bool = True
) -> AttentionReason | None:
    """Return why a classified message must go to staff, or None.

    Fixed, predictable rules, checked in order: classifier failure, a model request for a
    human, an escalating intent anywhere in the message, then negative sentiment (only
    when the studio hands upset clients over, `handover_when_upset`). Neutral or positive
    sentiment never escalates.
    """
    if classification.failure is not None:
        return AttentionReason.TOOL_FAILURE
    if classification.requires_human:
        return AttentionReason.HUMAN_REQUESTED
    if escalating := first_escalating_intent(classification.intents):
        return ESCALATING_INTENTS[escalating]
    if handover_when_upset and classification.sentiment is Sentiment.NEGATIVE:
        return AttentionReason.NEGATIVE_SENTIMENT
    return None


def answer_escalation_reason(
    classification: ClassificationResult, handover_when_upset: bool = True
) -> AttentionReason | None:
    """Return why an answer to the AI's own question (a lead's name) must go to staff, or None.

    Like `escalation_reason`, but for text that is expected to be no request at all: a
    name classifies as unknown, so unknown does not escalate, and a failed classification
    is no reason to stop the answer from being used.
    """
    if classification.failure is not None:
        return None
    if classification.requires_human:
        return AttentionReason.HUMAN_REQUESTED
    known = tuple(intent for intent in classification.intents if intent is not Intent.UNKNOWN)
    if escalating := first_escalating_intent(known):
        return ESCALATING_INTENTS[escalating]
    if handover_when_upset and classification.sentiment is Sentiment.NEGATIVE:
        return AttentionReason.NEGATIVE_SENTIMENT
    return None


def gets_a_second_chance(
    classification: ClassificationResult, handover_when_upset: bool = True
) -> bool:
    """Whether a message goes to staff only because it was not understood.

    True for a message classified as unknown and nothing else, with no failure, no request
    for a person and no upset to hand over: the customer is asked to say it another way
    once before staff are involved.
    """
    return (
        classification.failure is None
        and classification.intents == (Intent.UNKNOWN,)
        and answer_escalation_reason(classification, handover_when_upset) is None
    )


def first_escalating_intent(intents: tuple[Intent, ...]) -> Intent | None:
    """Return the first intent a person must handle, or None when there is none."""
    return next((intent for intent in intents if intent in ESCALATING_INTENTS), None)


def first_flow_intent(intents: tuple[Intent, ...]) -> Intent | None:
    """Return the flow to start for this message (the first one asked), or None."""
    return next((intent for intent in intents if intent in FLOW_INTENTS), None)


def information_intents(intents: tuple[Intent, ...]) -> tuple[Intent, ...]:
    """Return the information questions among `intents`, in the order asked."""
    return tuple(intent for intent in intents if intent in INFORMATION_INTENTS)
