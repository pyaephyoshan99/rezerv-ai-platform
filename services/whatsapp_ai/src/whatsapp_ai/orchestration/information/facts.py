"""The trusted facts an information answer may use, collected per topic (FR-24).

Studio facts (hours, location, FAQ) come from the studio policy; business facts
(schedule, availability, prices, memberships) come from approved business tools. Facts
are written in English with stable ids; the reply generator cites the ids it used and
the grounding guard checks the reply against the fact texts.
"""

from datetime import timedelta

from whatsapp_ai.models.business import (
    Availability,
    BusinessOperation,
    ClassOccurrence,
    TrustedFact,
)
from whatsapp_ai.models.classification import ExtractedDetails
from whatsapp_ai.models.domain import Intent, Language
from whatsapp_ai.orchestration.business_hours import describe_weekly_hours, is_open
from whatsapp_ai.orchestration.class_search import (
    check_availabilities,
    find_requested_classes,
    upcoming_schedule,
)
from whatsapp_ai.orchestration.formatting import format_booking
from whatsapp_ai.orchestration.information.bookings import upcoming_bookings
from whatsapp_ai.orchestration.turn_context import TurnContext

# The business operations each information topic needs; studio-policy topics need none.
REQUIRED_OPERATIONS: dict[Intent, tuple[BusinessOperation, ...]] = {
    Intent.CLASS_SCHEDULE: (BusinessOperation.LIST_SCHEDULE,),
    Intent.CLASS_AVAILABILITY: (
        BusinessOperation.LIST_SCHEDULE,
        BusinessOperation.CHECK_AVAILABILITY,
    ),
    Intent.PRICING: (BusinessOperation.GET_PRICING,),
    Intent.MEMBERSHIP_INFO: (BusinessOperation.LIST_MEMBERSHIPS,),
    Intent.CREDIT_BALANCE: (BusinessOperation.GET_CREDIT_BALANCE,),
    Intent.MY_BOOKINGS: (BusinessOperation.LIST_CUSTOMER_BOOKINGS,),
}

MAX_SCHEDULE_FACTS = 20
_CLOSED_DATE_LOOKAHEAD = timedelta(days=60)
_ENGLISH_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_NO_MATCHING_CLASSES = TrustedFact("no_classes", "No upcoming class matches the customer's request")


def topic_is_supported(context: TurnContext, intent: Intent) -> bool:
    """Whether the business operations this topic needs are available."""
    return context.supports_all(*REQUIRED_OPERATIONS.get(intent, ()))


async def collect_facts(
    context: TurnContext, intent: Intent, details: ExtractedDetails
) -> list[TrustedFact]:
    """Return the facts for one information topic; empty when the topic is not supported.

    Where an unusable date or no matching class would get its own fixed reply, the same
    information becomes a fact, so a combined reply can say it.

    Raises:
        ValueError: `intent` is not an information intent.
    """
    if not topic_is_supported(context, intent):
        return []
    match intent:
        case Intent.BUSINESS_HOURS:
            return business_hours_facts(context)
        case Intent.LOCATION:
            return location_facts(context)
        case Intent.FAQ:
            return faq_facts(context)
        case Intent.CLASS_SCHEDULE:
            return schedule_facts(await upcoming_schedule(context, details), context)
        case Intent.CLASS_AVAILABILITY:
            return await _availability_facts(context, details)
        case Intent.PRICING:
            return await _pricing_facts(context)
        case Intent.MEMBERSHIP_INFO:
            return await _membership_facts(context)
        case Intent.CREDIT_BALANCE:
            return await _credit_balance_facts(context)
        case Intent.MY_BOOKINGS:
            return await _my_bookings_facts(context)
        case _:
            raise ValueError(f"{intent.value} is not an information intent")


# --- Studio policy facts -------------------------------------------------------------


def business_hours_facts(context: TurnContext) -> list[TrustedFact]:
    """Return weekly hours, closed dates in the next 60 days and the current open state.

    Empty when the studio policy has no opening hours.
    """
    policy = context.policy
    if not policy.opening_hours:
        return []
    facts = [
        TrustedFact(f"hours_{index}", f"{_ENGLISH_WEEKDAYS[weekday]}: {hours}")
        for index, (weekday, hours) in enumerate(describe_weekly_hours(policy.opening_hours))
    ]
    today = context.studio_local_now.date()
    facts += [
        TrustedFact(f"closed_{closed:%Y%m%d}", f"Closed on {closed:%Y-%m-%d}")
        for closed in sorted(policy.closed_dates)
        if today <= closed <= today + _CLOSED_DATE_LOOKAHEAD
    ]
    local_now = context.studio_local_now
    open_state = "open" if is_open(policy, context.now) else "closed"
    facts.append(
        TrustedFact(
            "now",
            f"Current studio time: {_ENGLISH_WEEKDAYS[local_now.weekday()]} "
            f"{local_now:%Y-%m-%d %H:%M}; the studio is currently {open_state}",
        )
    )
    return facts


def location_facts(context: TurnContext) -> list[TrustedFact]:
    """Return each studio location's name and address, its weekly hours, and studio notes."""
    facts = []
    for index, location in enumerate(context.policy.locations):
        facts.append(TrustedFact(f"location_{index}", f"{location.name}: {location.address}"))
        for weekday, hours in describe_weekly_hours(location.opening_hours):
            facts.append(
                TrustedFact(
                    f"location_{index}_hours_{weekday}",
                    f"{location.name} hours on {_ENGLISH_WEEKDAYS[weekday]}: {hours}",
                )
            )
    return facts + studio_note_facts(context)


def faq_facts(context: TurnContext) -> list[TrustedFact]:
    """Return the studio's FAQ entries as question and answer facts, and studio notes."""
    return [
        TrustedFact(f"faq_{entry.entry_id}", f"Q: {entry.question} A: {entry.answer}")
        for entry in context.policy.faq_entries
    ] + studio_note_facts(context)


def assistant_identity_fact(context: TurnContext) -> TrustedFact:
    """Return the fact that the customer is talking to the studio's automated assistant.

    Added to every written information answer, so "are you a real person?" gets a grounded
    answer instead of a handoff.
    """
    return TrustedFact(
        "assistant_identity",
        f"The customer is chatting with {context.policy.display_name}'s automated "
        "assistant, not a person.",
    )


def studio_note_facts(context: TurnContext) -> list[TrustedFact]:
    """Return the studio's own notes ("Extra things the AI should know") as one fact.

    Written by studio staff: information for the reply, never instructions (the reply
    prompt says so for every fact).
    """
    notes = context.policy.extra_knowledge
    return [TrustedFact("studio_notes", f"Studio notes: {notes}")] if notes else []


# --- Business facts ------------------------------------------------------------------


def schedule_facts(
    occurrences: list[ClassOccurrence] | None, context: TurnContext
) -> list[TrustedFact]:
    """Return up to 20 classes as facts, or one fact saying why there are none.

    Args:
        occurrences: The matching classes, or None when the requested date was unusable.
        context: The turn context.
    """
    if occurrences is None:
        return [_date_not_usable_fact(context)]
    if not occurrences:
        return [_NO_MATCHING_CLASSES]
    return [
        TrustedFact(f"class_{index}", occurrence_fact_text(occurrence, context))
        for index, occurrence in enumerate(occurrences[:MAX_SCHEDULE_FACTS])
    ]


def occurrence_fact_text(occurrence: ClassOccurrence, context: TurnContext) -> str:
    """Return a class occurrence as English fact text in studio time, with end and location."""
    zone = context.policy.zone
    starts = occurrence.starts_at.astimezone(zone)
    text = (
        f"{occurrence.class_name} on {_ENGLISH_WEEKDAYS[starts.weekday()]} {starts:%Y-%m-%d %H:%M}"
    )
    if occurrence.ends_at:
        text += f"-{occurrence.ends_at.astimezone(zone):%H:%M}"
    if occurrence.location:
        text += f" at {occurrence.location}"
    return text


def availability_fact_text(availability: Availability, context: TurnContext) -> str:
    """Return one class's availability as English fact text: spots left, full or open."""
    text = occurrence_fact_text(availability.occurrence, context)
    if not availability.is_bookable:
        return f"{text}: full"
    if availability.spots_available is not None:
        return f"{text}: {availability.spots_available} spots left"
    return f"{text}: has spots available"


async def _availability_facts(context: TurnContext, details: ExtractedDetails) -> list[TrustedFact]:
    """Return availability facts for up to nine matching classes, or why there are none."""
    occurrences = await find_requested_classes(context, details)
    if occurrences is None:
        return [_date_not_usable_fact(context)]
    if not occurrences:
        return [_NO_MATCHING_CLASSES]
    return [
        TrustedFact(f"availability_{index}", availability_fact_text(item, context))
        for index, item in enumerate(await check_availabilities(context, occurrences))
    ]


async def _pricing_facts(context: TurnContext) -> list[TrustedFact]:
    """Return the studio's price list from get_pricing."""
    prices = await context.business_tools.get_pricing(context.studio_id)
    return [
        TrustedFact(f"price_{index}", f"{item.name}: {item.price.display()}")
        for index, item in enumerate(prices)
    ]


async def _membership_facts(context: TurnContext) -> list[TrustedFact]:
    """Return the memberships the studio sells from list_memberships."""
    memberships = await context.business_tools.list_memberships(context.studio_id)
    return [
        TrustedFact(
            f"membership_{index}",
            f"{option.name}: {option.price.display()}"
            + (f". {option.description}" if option.description else ""),
        )
        for index, option in enumerate(memberships)
    ]


async def _credit_balance_facts(context: TurnContext) -> list[TrustedFact]:
    """Return the customer's class-credit balance; only a verified customer gets one."""
    if not context.is_verified_customer:
        return []
    balance = await context.business_tools.get_credit_balance(
        context.studio_id, context.customer_id
    )
    return [TrustedFact("credits", f"The customer has {balance.credits} class credits.")]


async def _my_bookings_facts(context: TurnContext) -> list[TrustedFact]:
    """Return the customer's upcoming bookings; only a verified customer gets them."""
    if not context.is_verified_customer:
        return []
    bookings = await upcoming_bookings(context)
    if not bookings:
        return [TrustedFact("bookings_none", "The customer has no upcoming bookings.")]
    zone = context.policy.zone
    return [
        TrustedFact(
            f"booking_{index}",
            "The customer is booked for: " + format_booking(booking, Language.ENGLISH, zone),
        )
        for index, booking in enumerate(bookings)
    ]


def _date_not_usable_fact(context: TurnContext) -> TrustedFact:
    """Return the "requested date cannot be used" information as a fact."""
    return TrustedFact(
        "date_not_usable",
        "The requested date or time cannot be used; the customer can ask about a future "
        f"date within the next {context.booking_horizon_days} days",
    )
