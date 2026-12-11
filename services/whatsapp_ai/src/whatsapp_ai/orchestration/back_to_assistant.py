"""Back to assistant: a customer waiting for staff may return to the AI.

A handoff the customer may leave (they asked for staff, or the AI did not understand
them) ends with "Want to keep chatting with the assistant in the meantime? Reply MENU."
and a "Back to assistant" button. The gateway then gives the chat to staff
(human_takeover), and the AI stays silent as usual, except for this one way back:

    MENU, or 1 (the button), while staff own the chat
      and no staff member has replied since the handoff, staff are not active,
      and the AI would be allowed to answer once the chat is released
    -> "You're back with the assistant!" with release_human_takeover: true

When the gateway did not take the chat over, the AI is answering anyway: the button
still gets "You're back with the assistant!" (without the release), and MENU simply
shows the menu.

The gateway owns ownership: it clears human_takeover only if no staff member picked the
chat up meanwhile, and otherwise drops the reply (its final veto). Handoffs staff must
handle (complaints, refunds, medical questions, payment problems, suspected prompt
injection, failures) never offer the way back.
"""

from dataclasses import replace
from datetime import datetime

from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.decisions import Decision, DecisionKind
from whatsapp_ai.models.domain import (
    AttentionReason,
    ConversationState,
    MessageRole,
    SuppressionReason,
)
from whatsapp_ai.models.requests import IncomingMessageRequest
from whatsapp_ai.models.studio import Audience, StudioPolicy
from whatsapp_ai.orchestration.conversation_gate import evaluate_conversation_gate
from whatsapp_ai.orchestration.conversation_graph.text_commands import (
    Command,
    parse_command,
    parse_menu_number,
)
from whatsapp_ai.orchestration.formatting import BACK_TO_ASSISTANT_CHOICE_ID
from whatsapp_ai.orchestration.turn_context import TurnContext

# Handoffs the customer may leave: they asked for a person, or were not understood.
RETURNABLE_REASONS = frozenset(
    {AttentionReason.HUMAN_REQUESTED, AttentionReason.UNSUPPORTED_REQUEST}
)


def offers_back_to_assistant(
    decision: Decision, request: IncomingMessageRequest, policy: StudioPolicy
) -> bool:
    """Whether this handoff offers the way back to the assistant.

    Only for a returnable reason, and never for an unknown sender of a members-only
    studio, whom the AI does not answer anyway.
    """
    if decision.kind is not DecisionKind.HANDOFF:
        return False
    if decision.attention_reason not in RETURNABLE_REASONS:
        return False
    return policy.audience is not Audience.MEMBERS_ONLY or request.customer.customer_verified


def asks_back_to_assistant(text: str) -> bool:
    """Whether the text is MENU or 1 (a tap on the "Back to assistant" button)."""
    number = parse_menu_number(text)
    return parse_command(text) is Command.MENU or (
        number is not None and str(number) == BACK_TO_ASSISTANT_CHOICE_ID
    )


def returns_to_assistant(
    request: IncomingMessageRequest,
    policy: StudioPolicy,
    state: ConversationState,
    text: str,
    now: datetime,
    suppression: SuppressionReason | None,
    staff_reply_overdue: bool,
) -> bool:
    """Whether this message takes the customer back to the assistant.

    The way back was offered, the text asks for it, staff are not active, no staff
    message came after the offer, and the AI would be allowed to answer once
    human_takeover is cleared (not paused, not off, not the team's hours).

    Args:
        request: The incoming message.
        policy: The studio policy.
        state: The stored conversation state, with the offer.
        text: The normalized message text.
        now: The current time.
        suppression: What the conversation gate said: only HUMAN_TAKEOVER or None (the
            AI answers anyway; then only the button counts, as MENU shows the menu).
        staff_reply_overdue: Whether the team let the message wait past its backup time.
    """
    offered_at = state.back_to_assistant_offered_at
    if offered_at is None or not asks_back_to_assistant(text):
        return False
    if suppression is None:
        return parse_command(text) is not Command.MENU
    if suppression is not SuppressionReason.HUMAN_TAKEOVER:
        return False
    policy_context = request.policy_context
    if policy_context.staff_active:
        return False
    if any(
        message.role is MessageRole.STAFF and message.sent_at >= offered_at
        for message in request.recent_messages
    ):
        return False
    released = policy_context.model_copy(update={"human_takeover": False})
    return (
        evaluate_conversation_gate(
            released, state, policy, now, staff_reply_overdue=staff_reply_overdue
        )
        is None
    )


def back_with_assistant(context: TurnContext) -> Decision:
    """Reply that the customer is back with the assistant.

    Asks the gateway to release the chat when staff own it. The conversation starts again
    from idle, so nothing pending from before the handoff can act.
    """
    body = localized(Copy.BACK_WITH_ASSISTANT, context.language)
    release = context.request.policy_context.human_takeover
    return replace(context.reply(None, body), release_human_takeover=release)
