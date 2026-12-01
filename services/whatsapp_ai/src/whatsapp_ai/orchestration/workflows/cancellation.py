"""Cancellation workflow (FR-11).

list cancellable bookings -> numbered choice (skipped when the customer's details match
exactly one booking) -> backend cancellation terms -> YES/NO -> revalidate ->
cancel_booking with an idempotency key -> confirm only on "cancelled".
Refunds, waivers and policy exceptions are never promised.
"""

from whatsapp_ai.language.dates import validate_requested_moment
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.business import BusinessOperation, CustomerBooking, TrustedFact
from whatsapp_ai.models.classification import ExtractedDetails
from whatsapp_ai.models.decisions import Decision
from whatsapp_ai.models.domain import AttentionReason, ChoicePurpose, Intent, WorkflowState
from whatsapp_ai.models.studio import AllowedAction
from whatsapp_ai.orchestration.class_search import no_match_fact
from whatsapp_ai.orchestration.formatting import format_booking, yes_no_choices
from whatsapp_ai.orchestration.turn_context import MAX_OFFERED_CHOICES, TurnContext
from whatsapp_ai.orchestration.workflows.credits import with_credits_left

INTENT = Intent.CANCEL_CLASS
REQUIRED_OPERATIONS = (BusinessOperation.LIST_CUSTOMER_BOOKINGS, BusinessOperation.CANCEL_BOOKING)

# Trusted facts for the LLM-written explanations.
_BOOKINGS_LISTED_FACT = (
    "The customer's upcoming bookings follow this reply as a numbered list to choose "
    "from, so the reply asks which one to cancel and does not list them."
)
_NOT_CANCELLABLE_FACT = (
    "This booking can no longer be cancelled through this chat. The studio team can help with it."
)
_MATCHES_NOT_CANCELLABLE_FACT = (
    "The bookings that match what the customer asked for can no longer be cancelled through "
    "this chat. The studio team can help with them."
)


def cancellation_blocker(context: TurnContext) -> AttentionReason | None:
    """Return why this customer cannot cancel through the AI right now, or None.

    See `TurnContext.action_blocker`; this action needs the cancellation_writes flag.
    """
    return context.action_blocker(
        AllowedAction.CANCELLATION, context.flags.cancellation_writes, REQUIRED_OPERATIONS
    )


async def start_cancellation(context: TurnContext, details: ExtractedDetails) -> Decision:
    """Cancellation step 1: find the booking to cancel.

    Calls list_customer_bookings and matches the class, date, time and location in the
    message:
    - exactly one cancellable match: straight to its terms and YES/NO question;
    - one match that can no longer be cancelled: says so (staff can help);
    - several matches: those are offered as a numbered choice;
    - several matches, none cancellable: says so (staff can help) and offers every
      cancellable booking;
    - details given but nothing matches: says so and offers every cancellable booking;
    - no details: offers every cancellable booking.
    A numbered choice offers up to 9 and leaves the conversation in
    awaiting_cancellation_selection. With no cancellable bookings, replies with fixed
    text and the state goes idle. Hands off when cancellation is blocked.
    """
    if blocker := cancellation_blocker(context):
        return context.handoff(blocker, INTENT)
    upcoming = await _upcoming_bookings(context)
    named = _bookings_matching_details(upcoming, context, details)
    matching = [booking for booking in named if booking.is_cancellable]
    if len(matching) == 1:
        return _ask_to_confirm(context, matching[0])
    if len(named) == 1 and not matching:
        return await _not_cancellable_reply(context, named[0])

    cancellable = [booking for booking in upcoming if booking.is_cancellable]
    if not cancellable:
        return context.reply(INTENT, localized(Copy.NO_CANCELLABLE_BOOKINGS, context.language))
    heading = localized(Copy.SELECT_BOOKING_TO_CANCEL, context.language)
    if not matching and _has_details(details):
        # Bookings matched but none can be cancelled, or nothing matched at all.
        reason = (
            TrustedFact("not_cancellable", _MATCHES_NOT_CANCELLABLE_FACT)
            if named
            else no_match_fact(details, "booking")
        )
        facts = [reason, TrustedFact("listed", _BOOKINGS_LISTED_FACT)]
        heading = await context.written_reply((INTENT,), facts) or heading
    offered = (matching or cancellable)[:MAX_OFFERED_CHOICES]

    zone = context.policy.zone
    options = [
        (booking.booking_id, format_booking(booking, context.language, zone)) for booking in offered
    ]
    return context.offer_choices(
        INTENT,
        heading,
        options,
        WorkflowState.AWAITING_CANCELLATION_SELECTION,
        ChoicePurpose.CANCELLATION,
        Copy.SEE_BOOKINGS_BUTTON,
    )


async def _not_cancellable_reply(context: TurnContext, booking: CustomerBooking) -> Decision:
    """Explain that the named booking can no longer be cancelled here.

    The LLM writes the explanation from the booking; when no written reply is usable, the
    customer is handed to staff, who can help with it.
    """
    summary = format_booking(booking, context.language, context.policy.zone)
    facts = [
        TrustedFact("booking", summary),
        TrustedFact("not_cancellable", _NOT_CANCELLABLE_FACT),
    ]
    if written := await context.written_reply((INTENT,), facts):
        return context.reply(INTENT, written)
    return context.handoff(AttentionReason.UNSUPPORTED_REQUEST, INTENT)


async def select_booking_to_cancel(context: TurnContext, booking_id: str) -> Decision:
    """Cancellation step 2: show the backend's terms for the picked booking and ask YES/NO.

    Re-lists bookings with list_customer_bookings. Leaves the conversation in
    awaiting_cancellation_confirmation with the selected booking. A booking that can no
    longer be cancelled is explained; one that is gone offers the cancellable bookings
    again (or says there are none); a booking without terms hands off.
    """
    if blocker := cancellation_blocker(context):
        return context.handoff(blocker, INTENT)
    booking = await _find_upcoming_booking(context, booking_id)
    if booking is None:
        return await start_cancellation(context, ExtractedDetails())
    if not booking.is_cancellable:
        return await _not_cancellable_reply(context, booking)
    return _ask_to_confirm(context, booking)


def _ask_to_confirm(context: TurnContext, booking: CustomerBooking) -> Decision:
    """Show the backend's terms for this booking and ask YES/NO.

    Leaves the conversation in awaiting_cancellation_confirmation with the booking
    selected. A booking without backend terms hands off.
    """
    if not booking.cancellation_terms:
        # The terms must come from the backend; without them a person has to explain.
        return context.handoff(AttentionReason.UNSUPPORTED_REQUEST, INTENT)

    details = {
        "summary": format_booking(booking, context.language, context.policy.zone),
        "terms": booking.cancellation_terms,
    }
    body = localized(Copy.CONFIRM_CANCELLATION, context.language, **details)
    question = localized(Copy.CONFIRM_CANCELLATION_BUTTONS, context.language, **details)
    next_state = context.confirmation_state(
        WorkflowState.AWAITING_CANCELLATION_CONFIRMATION, selected_booking_id=booking.booking_id
    )
    return context.reply(
        INTENT, body, next_state, choices=yes_no_choices(question, context.language)
    )


async def confirm_cancellation(context: TurnContext) -> Decision:
    """Cancellation step 3 (YES): revalidate, then cancel with cancel_booking.

    Only a cancelled result for the same booking is reported, leaving the state
    completed. A booking that can no longer be cancelled is explained; a missing booking,
    or any other result, hands off with tool_failure.
    """
    if blocker := cancellation_blocker(context):
        return context.handoff(blocker, INTENT)
    booking_id = context.state.selected_booking_id
    booking = await _find_upcoming_booking(context, booking_id) if booking_id else None
    if booking is None:
        return context.handoff(AttentionReason.TOOL_FAILURE, INTENT)
    if not booking.is_cancellable:
        return await _not_cancellable_reply(context, booking)

    result = await context.business_tools.cancel_booking(
        context.studio_id,
        context.customer_id,
        booking.booking_id,
        idempotency_key=context.idempotency_key("cancellation"),
    )
    if not result.is_cancelled or result.booking_id != booking.booking_id:
        return context.handoff(AttentionReason.TOOL_FAILURE, INTENT)
    completed = context.completed_state()
    summary = format_booking(booking, context.language, context.policy.zone)
    body = localized(Copy.CANCELLATION_CONFIRMED, context.language, summary=summary)
    return context.reply(INTENT, await with_credits_left(context, body), completed)


def decline_cancellation(context: TurnContext) -> Decision:
    """Cancellation step 3 (NO): reply that nothing was cancelled, leaving the state idle."""
    return context.reply(INTENT, localized(Copy.CANCELLATION_NOT_MADE, context.language))


async def _upcoming_bookings(context: TurnContext) -> list[CustomerBooking]:
    """Return this customer's future bookings at this studio, earliest first.

    Includes bookings that can no longer be cancelled, so a named one can be explained.
    """
    bookings = await context.business_tools.list_customer_bookings(
        context.studio_id, context.customer_id
    )
    return sorted(
        (
            booking
            for booking in bookings
            if booking.starts_at > context.now
            and booking.studio_id == context.studio_id
            and booking.customer_id == context.customer_id
        ),
        key=lambda booking: booking.starts_at,
    )


async def _find_upcoming_booking(context: TurnContext, booking_id: str) -> CustomerBooking | None:
    """Return the customer's upcoming booking with this id (cancellable or not), else None."""
    for booking in await _upcoming_bookings(context):
        if booking.booking_id == booking_id:
            return booking
    return None


def _bookings_matching_details(
    bookings: list[CustomerBooking], context: TurnContext, details: ExtractedDetails
) -> list[CustomerBooking]:
    """Return the bookings that match every class, date, time and location the customer gave.

    Returns an empty list when no detail was given or the date or time is unusable, so the
    caller falls back to offering every booking.
    """
    if not _has_details(details):
        return []
    moment = validate_requested_moment(
        details.date,
        details.time,
        context.policy.zone,
        context.now,
        context.booking_horizon_days,
    )
    if not moment.is_valid:
        return []

    zone = context.policy.zone
    matching = []
    for booking in bookings:
        local_start = booking.starts_at.astimezone(zone)
        if moment.requested_date is not None and local_start.date() != moment.requested_date:
            continue
        if moment.requested_time is not None and (local_start.hour, local_start.minute) != (
            moment.requested_time.hour,
            moment.requested_time.minute,
        ):
            continue
        if details.class_name and not _names_match(details.class_name, booking.class_name):
            continue
        if details.location and not _names_match(details.location, booking.location):
            continue
        matching.append(booking)
    return matching


def _has_details(details: ExtractedDetails) -> bool:
    """Whether the customer named a class, date, time or location."""
    return any((details.class_name, details.date, details.time, details.location))


def _names_match(requested: str, actual: str | None) -> bool:
    """Whether one name contains the other, ignoring case ("yoga" matches "Morning Yoga")."""
    if not actual:
        return False
    requested_name, actual_name = requested.casefold().strip(), actual.casefold().strip()
    return bool(requested_name) and (requested_name in actual_name or actual_name in requested_name)
