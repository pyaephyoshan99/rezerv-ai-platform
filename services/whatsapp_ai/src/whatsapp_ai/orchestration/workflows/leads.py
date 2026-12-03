"""New lead workflow for unknown numbers (FR-21, D-16).

Where an unverified sender would be handed to staff (lead_pending), the AI first asks:
consent (YES/NO) -> create_lead with the consent time and interest -> name -> update_lead
-> email, or SKIP -> update_lead -> handoff (lead_pending), so staff see the new lead.
NO hands off as before and saves nothing. An unknown sender who wants to book first picks
a class (booking.py), which becomes the lead's interest. A question about an existing
account (the credit balance, cancelling a booking) goes straight to staff: it is a member
on another number. An answer to the name or email question that is really a message for
staff (a complaint, a request for a person, an upset message) is classified first and
handed off (`stopped_for_staff`), never saved as a name.

Each answer goes straight to the backend. The name and email are never stored here and
never repeated in a reply (replies are kept for retries); the conversation state only
records the step, the interest (an intent, and the picked class) and that the questions
were answered.
"""

import logging
import re
from dataclasses import replace

from whatsapp_ai.integrations.business_tools import BusinessToolError
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.decisions import Decision, DecisionKind, HandoffStyle
from whatsapp_ai.models.domain import AttentionReason, ConversationState, Intent, WorkflowState
from whatsapp_ai.models.studio import AllowedAction, Audience
from whatsapp_ai.orchestration.class_search import checked_availability
from whatsapp_ai.orchestration.formatting import format_occurrence, yes_no_choices
from whatsapp_ai.orchestration.turn_context import TurnContext

logger = logging.getLogger(__name__)

REQUIRED_OPERATIONS = (BusinessOperation.CREATE_LEAD, BusinessOperation.UPDATE_LEAD)
MAX_NAME_LENGTH = 100
MAX_NAME_WORDS = 5
MAX_EMAIL_LENGTH = 254
# The backend's limit for the interest text.
MAX_INTEREST_LENGTH = 100
# Questions about an existing account: the sender is a member writing from another number.
_EXISTING_ACCOUNT_INTENTS = frozenset(
    {Intent.CREDIT_BALANCE, Intent.CANCEL_CLASS, Intent.MY_BOOKINGS}
)
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def lead_capture_available(context: TurnContext) -> bool:
    """Whether the AI may ask this sender the lead questions.

    An unverified sender who has not answered them yet, ENABLE_LEAD_CAPTURE on, the
    studio's lead_capture action on, an audience other than members_only (those senders
    go straight to staff), and approved create_lead and update_lead tools.
    """
    return (
        not context.is_verified_customer
        and not context.state.lead_capture_done
        and context.flags.lead_capture
        and context.policy.allows(AllowedAction.LEAD_CAPTURE)
        and context.policy.audience is not Audience.MEMBERS_ONLY
        and context.supports_all(*REQUIRED_OPERATIONS)
    )


def ask_consent_instead_of_handoff(context: TurnContext, decision: Decision) -> Decision:
    """Lead step 1: turn a lead_pending handoff into the consent question, when allowed.

    Any other decision, the flow's own closing handoff (it marks lead_capture_done), a
    question about an existing account, or a sender who may not be asked
    (`lead_capture_available`) is returned unchanged.
    """
    interest = decision.intents[0] if decision.intents else None
    if (
        decision.kind is not DecisionKind.HANDOFF
        or decision.attention_reason is not AttentionReason.LEAD_PENDING
        or decision.next_state.lead_capture_done
        or interest in _EXISTING_ACCOUNT_INTENTS
        or not lead_capture_available(context)
    ):
        return decision
    return replace(ask_consent(context, interest), intents=decision.intents)


def ask_consent(
    context: TurnContext,
    interest: Intent | None,
    class_summary: str | None = None,
    occurrence_id: str | None = None,
) -> Decision:
    """Ask for consent to save the sender's name and email (YES/NO, with the privacy link).

    Waits in awaiting_lead_consent with the interest and, for a picked class, its
    occurrence id, which `consent_given` turns into the lead's interest text.

    Args:
        context: The turn context.
        interest: What the sender asked for.
        class_summary: The class the sender picked, shown above the question.
        occurrence_id: That class's occurrence id.
    """
    studio = context.policy.display_name
    parts = [localized(Copy.LEAD_CONSENT, context.language, studio=studio)]
    question = [localized(Copy.LEAD_CONSENT_BUTTONS, context.language, studio=studio)]
    if class_summary is not None:
        parts.insert(0, class_summary)
        question.insert(0, class_summary)
    if context.policy.privacy_url is not None:
        privacy = localized(
            Copy.LEAD_PRIVACY, context.language, url=str(context.policy.privacy_url)
        )
        parts.append(privacy)
        question.append(privacy)
    next_state = context.confirmation_state(WorkflowState.AWAITING_LEAD_CONSENT).model_copy(
        update={"lead_interest": interest, "selected_occurrence_id": occurrence_id}
    )
    return context.reply(
        interest,
        "\n\n".join(parts),
        next_state,
        choices=yes_no_choices("\n\n".join(question), context.language),
    )


async def consent_given(context: TurnContext) -> Decision:
    """Lead step 2 (YES): create the lead with the consent time, then ask for the name."""
    interest = context.state.lead_interest
    if not lead_capture_available(context):
        return context.handoff(AttentionReason.LEAD_PENDING, interest)
    await context.business_tools.create_lead(
        context.studio_id,
        context.request.customer.external_id,
        consent_at=context.now,
        interest=await _interest_text(context, interest),
    )
    return context.reply(
        interest,
        localized(Copy.LEAD_ASK_NAME, context.language),
        _detail_state(context, WorkflowState.AWAITING_LEAD_NAME),
    )


async def _interest_text(context: TurnContext, interest: Intent | None) -> str | None:
    """Return the lead's interest: the intent, with the picked class when there is one.

    For example "book_class: Morning Yoga · Tuesday 2026-12-01, 09:00 · Main Studio", cut
    to the backend's limit. When the class cannot be read, the intent alone is used.
    """
    if interest is None:
        return None
    occurrence_id = context.state.selected_occurrence_id
    if occurrence_id is None:
        return interest.value
    try:
        availability = await checked_availability(context, occurrence_id)
    except BusinessToolError:
        logger.warning("lead_class_unavailable")
        return interest.value
    summary = format_occurrence(availability.occurrence, context.language, context.policy.zone)
    return f"{interest.value}: {summary}"[:MAX_INTEREST_LENGTH]


def consent_refused(context: TurnContext) -> Decision:
    """Lead step 2 (NO): hand off as before, save nothing, and do not ask again."""
    return _handoff_done(context, HandoffStyle.STANDARD)


async def name_given(context: TurnContext) -> Decision:
    """Lead step 3: save the name and ask for the email; ask again when it is not a name."""
    name = context.text.strip()
    if not is_plausible_name(name):
        return ask_name_again(context)
    await context.business_tools.update_lead(
        context.studio_id, context.request.customer.external_id, name=name
    )
    return context.reply(
        context.state.lead_interest,
        localized(Copy.LEAD_ASK_EMAIL, context.language),
        _detail_state(context, WorkflowState.AWAITING_LEAD_EMAIL),
    )


def ask_name_again(context: TurnContext) -> Decision:
    """Ask for the name again: the answer was not a name."""
    body = localized(Copy.LEAD_NAME_INVALID, context.language)
    return context.reply(context.state.lead_interest, body, context.state)


async def email_given(context: TurnContext, skipped: bool) -> Decision:
    """Lead step 4: save the email (or skip it) and hand off to staff with the new lead.

    Args:
        context: The turn context; its text is the email.
        skipped: The sender answered SKIP or NO. Otherwise text that is not an email
            address is asked for again.
    """
    text = context.text.strip()
    if not skipped:
        if not is_plausible_email(text):
            body = localized(Copy.LEAD_EMAIL_INVALID, context.language)
            return context.reply(context.state.lead_interest, body, context.state)
        await context.business_tools.update_lead(
            context.studio_id, context.request.customer.external_id, email=text
        )
    return _handoff_done(context, HandoffStyle.LEAD_SAVED)


def is_plausible_name(text: str) -> bool:
    """Whether the text reads as a name: letters, no digits, links, @ or question marks."""
    return (
        0 < len(text) <= MAX_NAME_LENGTH
        and len(text.split()) <= MAX_NAME_WORDS
        and any(character.isalpha() for character in text)
        and not any(character.isdigit() for character in text)
        and not any(mark in text for mark in ("@", "?", "://"))
    )


def is_plausible_email(text: str) -> bool:
    """Whether the text is one email address (the backend validates it again)."""
    return len(text) <= MAX_EMAIL_LENGTH and _EMAIL.fullmatch(text) is not None


def _detail_state(context: TurnContext, workflow_state: WorkflowState) -> ConversationState:
    """A state that waits for the name or email, keeping the interest."""
    return context.confirmation_state(workflow_state).model_copy(
        update={"lead_interest": context.state.lead_interest}
    )


def stopped_for_staff(
    context: TurnContext,
    reason: AttentionReason,
    intent: Intent | None,
    style: HandoffStyle = HandoffStyle.STANDARD,
) -> Decision:
    """Hand off mid-flow when the answer to the name or email question is a message for staff.

    For example "this is so annoying" instead of a name: nothing is saved from it, and the
    sender is not asked the lead questions again (the lead already exists).
    """
    handoff = context.handoff(reason, intent, style)
    return replace(
        handoff, next_state=handoff.next_state.model_copy(update={"lead_capture_done": True})
    )


def _handoff_done(context: TurnContext, style: HandoffStyle) -> Decision:
    """Hand off as lead_pending and remember that the lead questions were answered."""
    return stopped_for_staff(
        context, AttentionReason.LEAD_PENDING, context.state.lead_interest, style
    )
