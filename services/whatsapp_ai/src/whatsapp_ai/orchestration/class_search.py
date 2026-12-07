"""Finding the classes a customer asked about, shared by schedule, availability and booking.

The requested date and time are validated first; when either is unusable the search
returns None and callers suggest other upcoming classes.
Only this studio's future classes are ever shown, earliest first.
"""

import asyncio
import re

from whatsapp_ai.integrations.business_tools import BusinessToolError, BusinessToolErrorKind
from whatsapp_ai.language.dates import parse_clock_time, parse_iso_date, validate_requested_moment
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.business import (
    Availability,
    BusinessOperation,
    ClassOccurrence,
    ScheduleQuery,
    TrustedFact,
)
from whatsapp_ai.models.classification import ExtractedDetails
from whatsapp_ai.models.decisions import Decision
from whatsapp_ai.models.domain import ChoicePurpose, Intent, WorkflowState
from whatsapp_ai.orchestration.formatting import format_occurrence
from whatsapp_ai.orchestration.turn_context import MAX_OFFERED_CHOICES, TurnContext

# The same cap as a numbered list, so availability for many classes stays readable.
MAX_CLASSES_CHECKED = MAX_OFFERED_CHOICES


def build_schedule_query(context: TurnContext, details: ExtractedDetails) -> ScheduleQuery | None:
    """Return a schedule query from validated details, or None when date or time is unusable."""
    moment = validate_requested_moment(
        details.date,
        details.time,
        context.policy.zone,
        context.now,
        context.booking_horizon_days,
    )
    if not moment.is_valid:
        return None
    return ScheduleQuery(
        studio_id=context.studio_id,
        starts_after=context.now,
        requested_date=moment.requested_date,
        class_name=details.class_name,
        location=details.location,
    )


def upcoming_occurrences(
    occurrences: list[ClassOccurrence], context: TurnContext
) -> list[ClassOccurrence]:
    """Return future occurrences of this studio only, earliest first.

    Defense in depth: never show past occurrences or another studio's classes.
    """
    return sorted(
        (
            occurrence
            for occurrence in occurrences
            if occurrence.starts_at > context.now and occurrence.studio_id == context.studio_id
        ),
        key=lambda occurrence: occurrence.starts_at,
    )


def matches_requested_time(
    occurrence: ClassOccurrence, context: TurnContext, details: ExtractedDetails
) -> bool:
    """Whether the occurrence starts at the requested HH:MM studio time; True without one."""
    if details.time is None:
        return True
    return f"{occurrence.starts_at.astimezone(context.policy.zone):%H:%M}" == details.time


async def find_requested_classes(
    context: TurnContext, details: ExtractedDetails
) -> list[ClassOccurrence] | None:
    """Return the upcoming classes matching the requested date, class, location and time.

    Calls list_schedule. Returns None when the requested date or time is unusable (answer
    with `other_upcoming_classes`), and an empty list when nothing matches.
    """
    query = build_schedule_query(context, details)
    if query is None:
        return None
    return [
        occurrence
        for occurrence in upcoming_occurrences(
            await context.business_tools.list_schedule(query), context
        )
        if matches_requested_time(occurrence, context, details)
    ]


async def upcoming_schedule(
    context: TurnContext, details: ExtractedDetails
) -> list[ClassOccurrence] | None:
    """Return the upcoming classes for the requested date, class and location.

    Calls list_schedule. Unlike `find_requested_classes`, a requested time does not
    filter the list, so "what's on Saturday at 6?" still shows the whole day. Returns
    None when the requested date or time is unusable.
    """
    query = build_schedule_query(context, details)
    if query is None:
        return None
    return upcoming_occurrences(await context.business_tools.list_schedule(query), context)


async def other_upcoming_classes(
    context: TurnContext, details: ExtractedDetails
) -> list[ClassOccurrence]:
    """Return upcoming classes to suggest when the requested date, time or class has none.

    Calls list_schedule without the date: the same class (and location) on any day first,
    then any class when that finds nothing. Earliest first, this studio only.
    """
    same_class = ExtractedDetails(class_name=details.class_name, location=details.location)
    occurrences = await upcoming_schedule(context, same_class) or []
    if not occurrences and (details.class_name or details.location):
        occurrences = await upcoming_schedule(context, ExtractedDetails()) or []
    return occurrences


# A class name as a customer writes it: words of letters joined by spaces, "'" or "-".
# No digits (the grounding guard trusts every number in a fact) and nothing that can form
# a link, an email or an instruction-like sentence (".", "@", "/", ":").
_SAFE_CLASS_NAME = re.compile(r"[^\W\d_]+(?:[ '\-][^\W\d_]+){0,5}")
_MAX_CLASS_NAME_LENGTH = 40


def no_match_fact(details: ExtractedDetails, subject: str = "class") -> TrustedFact:
    """Return the trusted fact that nothing matches what the customer asked for.

    It repeats the request so an explanation may mention it ("no yoga on 22 Dec"): the
    date and time only when they parse, normalized, and the class name only when it looks
    like a plain name (_SAFE_CLASS_NAME). The name is customer text, and every link, email
    and number in a fact is trusted by the grounding guard.
    """
    asked = []
    if (name := (details.class_name or "").strip()) and is_safe_class_name(name):
        asked.append(f"class {name}")
    if details.date and (requested_date := parse_iso_date(details.date)):
        asked.append(f"date {requested_date.isoformat()}")
    if details.time and (requested_time := parse_clock_time(details.time)):
        asked.append(f"time {requested_time:%H:%M}")
    request = f": {', '.join(asked)}" if asked else ""
    owner = "The customer has" if subject == "booking" else "The studio has"
    return TrustedFact(
        "no_match",
        f"{owner} no {subject} matching what was asked for{request}. This is certain, so "
        f"the reply says plainly that there is none, never that it is not sure.",
    )


def is_safe_class_name(name: str) -> bool:
    """Whether a customer-written class name may be repeated in a trusted fact."""
    return len(name) <= _MAX_CLASS_NAME_LENGTH and _SAFE_CLASS_NAME.fullmatch(name) is not None


async def check_availabilities(
    context: TurnContext, occurrences: list[ClassOccurrence]
) -> list[Availability]:
    """Check the first nine occurrences together with check_availability.

    Raises:
        BusinessToolError: CROSS_TENANT_RESULT when the backend returns another studio's
            class; the graph turns it into a tool_failure handoff.
    """
    availabilities = await asyncio.gather(
        *(
            context.business_tools.check_availability(context.studio_id, occurrence.occurrence_id)
            for occurrence in occurrences[:MAX_CLASSES_CHECKED]
        )
    )
    _require_this_studio(context, availabilities)
    return availabilities


async def checked_availability(context: TurnContext, occurrence_id: str) -> Availability:
    """check_availability for one class, refusing a class of another studio.

    Raises:
        BusinessToolError: CROSS_TENANT_RESULT when the backend returns another studio's
            class; the graph turns it into a tool_failure handoff.
    """
    availability = await context.business_tools.check_availability(context.studio_id, occurrence_id)
    _require_this_studio(context, [availability])
    return availability


def _require_this_studio(context: TurnContext, availabilities: list[Availability]) -> None:
    """Raise CROSS_TENANT_RESULT when any class belongs to another studio.

    The MCP adapter checks this too; the workflows check again before showing or booking
    a class, so a wrong backend result never reaches a customer.
    """
    if any(item.occurrence.studio_id != context.studio_id for item in availabilities):
        raise BusinessToolError(
            BusinessToolErrorKind.CROSS_TENANT_RESULT, BusinessOperation.CHECK_AVAILABILITY
        )


def offer_class_choice(
    context: TurnContext,
    intent: Intent,
    purpose: ChoicePurpose,
    occurrences: list[ClassOccurrence],
    heading: Copy | str = Copy.SELECT_CLASS,
) -> Decision:
    """Reply with the classes as a numbered list (up to 9) and wait for the customer's pick.

    Leaves the conversation in awaiting_class_selection; the picked number is handled by
    the workflow that `purpose` names. `heading` is fixed text, or text written at runtime.
    """
    offered = occurrences[:MAX_OFFERED_CHOICES]
    zone = context.policy.zone
    heading_text = localized(heading, context.language) if isinstance(heading, Copy) else heading
    options = [
        (occurrence.occurrence_id, format_occurrence(occurrence, context.language, zone))
        for occurrence in offered
    ]
    return context.offer_choices(
        intent,
        heading_text,
        options,
        WorkflowState.AWAITING_CLASS_SELECTION,
        purpose,
        Copy.SEE_CLASSES_BUTTON,
    )


def no_matching_classes_reply(context: TurnContext, intent: Intent) -> Decision:
    """Return the fixed "no class matches your request" reply, leaving the state idle."""
    return context.reply(intent, localized(Copy.NO_MATCHING_CLASSES, context.language))
