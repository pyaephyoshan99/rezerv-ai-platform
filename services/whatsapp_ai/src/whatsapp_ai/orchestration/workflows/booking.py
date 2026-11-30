"""Class booking workflow (FR-10).

list occurrences -> numbered choice (skipped for exactly one match; other upcoming
classes when nothing matches) -> availability and eligibility -> summary and YES/NO ->
revalidate -> create_booking with an idempotency key -> confirm only when the backend
says confirmed. Explanations (why a class cannot be booked, why other classes are
suggested) are written by the LLM from trusted facts, with fixed text as the fallback.
A customer without enough credits is offered credit packages, and the class is offered
again once the payment arrives (payments.py). Every failure or ambiguous outcome hands
off with tool_failure.

An unknown sender (new lead, leads.py) may search and pick a class too; the pick then asks
for consent to save their details instead of booking, with the class as their interest.
"""

from dataclasses import dataclass

from whatsapp_ai.integrations.business_tools import BusinessToolError, BusinessToolErrorKind
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.business import BusinessOperation, ClassOccurrence, TrustedFact
from whatsapp_ai.models.classification import ExtractedDetails
from whatsapp_ai.models.decisions import Decision
from whatsapp_ai.models.domain import AttentionReason, ChoicePurpose, Intent, WorkflowState
from whatsapp_ai.models.studio import AllowedAction
from whatsapp_ai.orchestration.class_search import (
    check_availabilities,
    find_requested_classes,
    no_match_fact,
    no_matching_classes_reply,
    offer_class_choice,
    other_upcoming_classes,
)
from whatsapp_ai.orchestration.formatting import format_occurrence, yes_no_choices
from whatsapp_ai.orchestration.turn_context import TurnContext
from whatsapp_ai.orchestration.workflows import leads
from whatsapp_ai.orchestration.workflows.credits import (
    checkout_blocker,
    start_credit_purchase,
    with_credits_left,
)

INTENT = Intent.BOOK_CLASS
REQUIRED_OPERATIONS = (
    BusinessOperation.LIST_SCHEDULE,
    BusinessOperation.CHECK_AVAILABILITY,
    BusinessOperation.CHECK_BOOKING_ELIGIBILITY,
    BusinessOperation.CREATE_BOOKING,
)
# What an unknown sender needs to search and pick a class before the lead questions.
BROWSE_OPERATIONS = (BusinessOperation.LIST_SCHEDULE, BusinessOperation.CHECK_AVAILABILITY)

# Why a class cannot be booked, as trusted facts for the written explanation.
# Provisional: the eligibility reasons are the mock MCP server's values; Rezerv's tool may
# return none or others (D-03). Any other reason gets the general CLASS_NOT_BOOKABLE text.
_CLASS_FULL_FACT = "This class is fully booked."
_REFUSAL_FACT_BY_REASON = {
    "already_booked": "The customer is already booked into this class.",
    "class_is_full": _CLASS_FULL_FACT,
}
_NOT_ENOUGH_CREDITS_REASON = "insufficient_credits"
_NOT_ENOUGH_CREDITS_FACT = "The customer does not have enough class credits to book this class."
_PACKAGES_FOLLOW_FACT = (
    "Credit packages the customer can buy follow this reply as a numbered list; once the "
    "payment is received the class can be booked. The reply does not list the packages."
)
_SUGGESTIONS_FACT = (
    "Other upcoming classes with space follow this reply as a numbered list for the "
    "customer to choose from, so the reply does not list them."
)


@dataclass(frozen=True)
class _BookableCheck:
    """The outcome of checking one class for this customer.

    `summary` is the formatted class. `refusal_fact` says why the class cannot be booked,
    when known, and `needs_credits` that buying credits would make it bookable.
    """

    summary: str
    bookable: bool = True
    refusal_fact: str | None = None
    needs_credits: bool = False


def booking_blocker(context: TurnContext) -> AttentionReason | None:
    """Return why this customer cannot book through the AI right now, or None.

    See `TurnContext.action_blocker`; this action needs the booking_writes flag.
    """
    return context.action_blocker(
        AllowedAction.BOOKING, context.flags.booking_writes, REQUIRED_OPERATIONS
    )


def browses_as_new_lead(context: TurnContext) -> bool:
    """Whether an unknown sender may search and pick a class before the lead questions.

    The sender may get studio information, may be asked the lead questions
    (`leads.lead_capture_available`), and the schedule tools are approved.
    """
    return (
        not context.is_verified_customer
        and context.may_share_information
        and leads.lead_capture_available(context)
        and context.supports_all(*BROWSE_OPERATIONS)
    )


async def start_booking(context: TurnContext, details: ExtractedDetails) -> Decision:
    """Booking step 1: find the class to book.

    Calls list_schedule with the requested details and keeps classes at the requested
    time. Exactly one match goes straight to step 2 (availability check and YES/NO).
    Several matches are offered as a numbered choice, up to 9, leaving the conversation
    in awaiting_class_selection. When nothing matches, or the date or time is unusable,
    offers the upcoming bookable classes instead (see `_offer_other_classes`). Hands off
    when booking is blocked, unless an unknown sender may browse as a new lead.
    """
    if not browses_as_new_lead(context) and (blocker := booking_blocker(context)):
        return context.handoff(blocker, INTENT)
    occurrences = await find_requested_classes(context, details)
    if not occurrences:
        return await _offer_other_classes(context, details)
    if len(occurrences) == 1:
        # The customer named one class: check it and ask YES/NO, without a one-item list.
        return await select_booking_occurrence(context, occurrences[0].occurrence_id)
    return offer_class_choice(context, INTENT, ChoicePurpose.BOOKING, occurrences)


async def select_booking_occurrence(context: TurnContext, occurrence_id: str) -> Decision:
    """Booking step 2: check the picked class and ask the customer to confirm it.

    Calls check_availability and check_booking_eligibility. When bookable, leaves the
    conversation in awaiting_booking_confirmation with the selected occurrence; otherwise
    replies why the class cannot be booked (see `_refusal_reply`), which may offer credit
    packages when credits are short. An unknown sender browsing as a new lead is asked
    for consent to save their details, with the class as their interest.
    """
    if browses_as_new_lead(context):
        return await _ask_new_lead_about_class(context, occurrence_id)
    if blocker := booking_blocker(context):
        return context.handoff(blocker, INTENT)
    check = await _check_bookable(context, occurrence_id)
    if not check.bookable:
        return await _refusal_reply(context, check, occurrence_id)
    next_state = context.confirmation_state(
        WorkflowState.AWAITING_BOOKING_CONFIRMATION, selected_occurrence_id=occurrence_id
    )
    return context.reply(
        INTENT,
        localized(Copy.CONFIRM_BOOKING, context.language, summary=check.summary),
        next_state,
        choices=yes_no_choices(
            localized(Copy.CONFIRM_BOOKING_BUTTONS, context.language, summary=check.summary),
            context.language,
        ),
    )


async def confirm_booking(context: TurnContext) -> Decision:
    """Booking step 3 (YES): revalidate, then book with create_booking.

    Only a confirmed result is reported as booked, leaving the state completed. A class
    no longer bookable gets the reason (see `_refusal_reply`); a missing selection or any
    unconfirmed result hands off with tool_failure.
    """
    if blocker := booking_blocker(context):
        return context.handoff(blocker, INTENT)
    occurrence_id = context.state.selected_occurrence_id
    if occurrence_id is None:
        return context.handoff(AttentionReason.TOOL_FAILURE, INTENT)

    # Revalidate: capacity or eligibility may have changed while the customer decided.
    check = await _check_bookable(context, occurrence_id)
    if not check.bookable:
        return await _refusal_reply(context, check, occurrence_id)
    summary = check.summary

    result = await context.business_tools.create_booking(
        context.studio_id,
        context.customer_id,
        occurrence_id,
        idempotency_key=context.idempotency_key("booking"),
    )
    if not result.is_confirmed:
        # Pending, waitlisted or unknown outcomes are never reported as success.
        return context.handoff(AttentionReason.TOOL_FAILURE, INTENT)
    completed = context.completed_state()
    body = localized(Copy.BOOKING_CONFIRMED, context.language, summary=summary)
    return context.reply(INTENT, await with_credits_left(context, body), completed)


def decline_booking(context: TurnContext) -> Decision:
    """Booking step 3 (NO): reply that no booking was made, leaving the state idle."""
    return context.reply(INTENT, localized(Copy.BOOKING_NOT_MADE, context.language))


async def _ask_new_lead_about_class(context: TurnContext, occurrence_id: str) -> Decision:
    """Show the class an unknown sender picked and ask for consent to save their details.

    Raises:
        BusinessToolError: CROSS_TENANT_RESULT when the backend returns another studio's
            class; the graph turns it into a tool_failure handoff.
    """
    availability = await context.business_tools.check_availability(context.studio_id, occurrence_id)
    occurrence = availability.occurrence
    if occurrence.studio_id != context.studio_id:
        raise BusinessToolError(
            BusinessToolErrorKind.CROSS_TENANT_RESULT, BusinessOperation.CHECK_AVAILABILITY
        )
    summary = format_occurrence(occurrence, context.language, context.policy.zone)
    return leads.ask_consent(context, INTENT, class_summary=summary, occurrence_id=occurrence_id)


async def _check_bookable(context: TurnContext, occurrence_id: str) -> _BookableCheck:
    """Check whether this customer can book the class, and why not when they cannot.

    Bookable means this studio's class, in the future, with space, and the customer is
    eligible (check_availability, then check_booking_eligibility).

    Raises:
        BusinessToolError: CROSS_TENANT_RESULT when the backend returns another studio's
            class, as `check_availabilities` does; the graph turns it into a tool_failure
            handoff.
    """
    tools = context.business_tools
    availability = await tools.check_availability(context.studio_id, occurrence_id)
    occurrence = availability.occurrence
    if occurrence.studio_id != context.studio_id:
        raise BusinessToolError(
            BusinessToolErrorKind.CROSS_TENANT_RESULT, BusinessOperation.CHECK_AVAILABILITY
        )
    summary = format_occurrence(occurrence, context.language, context.policy.zone)
    if occurrence.starts_at <= context.now:
        return _BookableCheck(summary, bookable=False)
    if not availability.is_bookable:
        full = availability.spots_available == 0
        return _BookableCheck(
            summary, bookable=False, refusal_fact=_CLASS_FULL_FACT if full else None
        )
    eligibility = await tools.check_booking_eligibility(
        context.studio_id, context.customer_id, occurrence_id
    )
    if not eligibility.is_eligible:
        if eligibility.reason == _NOT_ENOUGH_CREDITS_REASON:
            return _BookableCheck(
                summary, bookable=False, refusal_fact=_NOT_ENOUGH_CREDITS_FACT, needs_credits=True
            )
        reason = _REFUSAL_FACT_BY_REASON.get(eligibility.reason or "")
        return _BookableCheck(summary, bookable=False, refusal_fact=reason)
    return _BookableCheck(summary)


async def _refusal_reply(
    context: TurnContext, check: _BookableCheck, occurrence_id: str
) -> Decision:
    """Reply why the class cannot be booked.

    Without enough credits, and when credits can be bought here, the credit packages are
    offered and the class is remembered for after the payment. Otherwise the state goes
    idle: with a known reason the LLM explains it from the class and the reason; without
    one, or when no written reply is usable, the general CLASS_NOT_BOOKABLE text is sent.
    """
    if check.needs_credits and checkout_blocker(context) is None:
        facts = [
            TrustedFact("class", check.summary),
            TrustedFact("reason", _NOT_ENOUGH_CREDITS_FACT),
            TrustedFact("packages", _PACKAGES_FOLLOW_FACT),
        ]
        return await start_credit_purchase(
            context,
            heading=await context.written_reply(INTENT, facts),
            class_to_book=occurrence_id,
            intent=INTENT,
        )
    if check.refusal_fact is not None:
        facts = [TrustedFact("class", check.summary), TrustedFact("reason", check.refusal_fact)]
        if written := await context.written_reply(INTENT, facts):
            return context.reply(INTENT, written)
    return context.reply(INTENT, localized(Copy.CLASS_NOT_BOOKABLE, context.language))


async def _offer_other_classes(context: TurnContext, details: ExtractedDetails) -> Decision:
    """Offer upcoming bookable classes when the requested date, time or class has none.

    Suggests the same class on other days first, then any class (`other_upcoming_classes`).
    Only classes with space are offered, up to 9, as a numbered choice in
    awaiting_class_selection, under an LLM-written line saying the request had no match
    (the SELECT_CLASS text when none is usable). With none at all, replies that nothing
    matches.
    """
    bookable = await _with_space(context, await other_upcoming_classes(context, details))
    if not bookable:
        return no_matching_classes_reply(context, INTENT)
    facts = [no_match_fact(details), TrustedFact("suggestions", _SUGGESTIONS_FACT)]
    heading = await context.written_reply(INTENT, facts) or Copy.SELECT_CLASS
    return offer_class_choice(context, INTENT, ChoicePurpose.BOOKING, bookable, heading=heading)


async def _with_space(
    context: TurnContext, occurrences: list[ClassOccurrence]
) -> list[ClassOccurrence]:
    """Return those of the first nine occurrences that still have space (check_availability)."""
    availabilities = await check_availabilities(context, occurrences)
    return [item.occurrence for item in availabilities if item.is_bookable]
