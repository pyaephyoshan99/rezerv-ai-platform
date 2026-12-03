"""Answers to the information questions of one message (FR-06, FR-24).

A message may ask one question or several ("when do you open and how many spots are
left?"). Several questions get one reply, written by the LLM from the facts of every
topic (facts.py), so a message costs one reply call however many it asks.

One question alone keeps its own behavior: availability, the credit balance and the
customer's own bookings are answered with fixed text without the LLM. When the
requested date, time or class has nothing (or the date is unusable, for example beyond
the booking horizon), schedule and availability list the upcoming classes instead, under
a short LLM-written line saying the request had no match. When no relevant fact exists,
or the written reply fails grounding, the customer is handed to staff instead of being
given a guess.
"""

import asyncio
import logging

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.guardrails.grounding import GroundingRejection
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.business import Availability, ClassOccurrence, TrustedFact
from whatsapp_ai.models.classification import ExtractedDetails
from whatsapp_ai.models.decisions import Decision
from whatsapp_ai.models.domain import AttentionReason, Intent
from whatsapp_ai.orchestration.class_search import (
    MAX_CLASSES_CHECKED,
    check_availabilities,
    find_requested_classes,
    no_match_fact,
    no_matching_classes_reply,
    other_upcoming_classes,
    upcoming_schedule,
)
from whatsapp_ai.orchestration.formatting import format_booking, format_occurrence
from whatsapp_ai.orchestration.information.bookings import upcoming_bookings
from whatsapp_ai.orchestration.information.facts import (
    assistant_identity_fact,
    collect_facts,
    schedule_facts,
    topic_is_supported,
)
from whatsapp_ai.orchestration.turn_context import TurnContext

logger = logging.getLogger(__name__)


class InformationAnswers:
    """Decides the reply to a message's information questions.

    Written answers come from the turn context's `written_reply`, the same LLM writer the
    workflows use for their explanations.
    """

    async def answer(
        self, context: TurnContext, intents: tuple[Intent, ...], details: ExtractedDetails
    ) -> Decision:
        """Answer the information questions of one message.

        A topic whose business operation is missing is left out of a combined answer;
        alone, it hands off with unsupported_request.

        Args:
            context: The turn context.
            intents: One or more information intents (INFORMATION_INTENTS in
                conversation_graph/intent_rules.py), most important first.
            details: The class, date, time and location the customer named, shared by
                every topic.
        """
        if len(intents) == 1:
            return await self._answer_one(context, intents[0], details)
        facts_per_topic = await asyncio.gather(
            *(collect_facts(context, intent, details) for intent in intents)
        )
        facts = [fact for topic_facts in facts_per_topic for fact in topic_facts]
        return await self._grounded_reply(context, intents, facts)

    async def _answer_one(
        self, context: TurnContext, intent: Intent, details: ExtractedDetails
    ) -> Decision:
        """Answer a single question, with the fixed replies schedule and availability have."""
        if not topic_is_supported(context, intent):
            return context.handoff(AttentionReason.UNSUPPORTED_REQUEST, intent)
        if intent is Intent.CLASS_SCHEDULE:
            return await self._answer_schedule(context, details)
        if intent is Intent.CLASS_AVAILABILITY:
            return await _answer_availability(context, details)
        if intent is Intent.CREDIT_BALANCE:
            return await _answer_credit_balance(context)
        if intent is Intent.MY_BOOKINGS:
            return await _answer_my_bookings(context)
        facts = await collect_facts(context, intent, details)
        return await self._grounded_reply(context, (intent,), facts)

    async def _answer_schedule(self, context: TurnContext, details: ExtractedDetails) -> Decision:
        """Answer a schedule question; suggest upcoming classes for an unusable date or no match."""
        occurrences = await upcoming_schedule(context, details)
        if not occurrences:
            return await _suggest_schedule(
                context, details, await other_upcoming_classes(context, details)
            )
        facts = schedule_facts(occurrences, context)
        return await self._grounded_reply(context, (Intent.CLASS_SCHEDULE,), facts)

    async def _grounded_reply(
        self, context: TurnContext, intents: tuple[Intent, ...], facts: list[TrustedFact]
    ) -> Decision:
        """Return an LLM reply grounded in `facts`, or a handoff.

        The decision's `intents` holds only the first of `intents`; the graph adds the
        others. Stays silent (suppressed) when an LLM limit applies, hands off with
        unsupported_request when there are no facts or the reply cites none (the facts do
        not answer the question), and with tool_failure when the model fails or the reply
        breaks another grounding rule. The facts always include the assistant's identity,
        so "are you a real person?" is answered.
        """
        intent = intents[0]
        if context.llm_limit is not None:
            # A menu pick reaches here without classify, which checks the limits for
            # written messages: check them here too, so no path calls the LLM past them.
            logger.warning("llm_limit_reached", extra=log_fields(reason=context.llm_limit.value))
            return context.suppressed(context.llm_limit)
        if not facts:
            # The trusted source has nothing relevant: never improvise an answer.
            return context.handoff(AttentionReason.UNSUPPORTED_REQUEST, intent)
        draft = await context.reply_draft(intents, [*facts, assistant_identity_fact(context)])
        if draft is not None and draft.rejection == GroundingRejection.NO_CITED_FACTS:
            return context.handoff(AttentionReason.UNSUPPORTED_REQUEST, intent)
        if draft is None or draft.text is None or not draft.is_accepted:
            return context.handoff(AttentionReason.TOOL_FAILURE, intent)
        return context.reply(intent, draft.text)


async def _answer_availability(context: TurnContext, details: ExtractedDetails) -> Decision:
    """Answer availability for every matching class with fixed text, without the LLM.

    An unusable date or no match gets the availability of the upcoming classes instead
    (the same class on other days first); nothing is booked.
    """
    occurrences = await find_requested_classes(context, details)
    suggested = not occurrences
    if suggested:
        occurrences = await other_upcoming_classes(context, details)
        if not occurrences:
            return no_matching_classes_reply(context, Intent.CLASS_AVAILABILITY)
    availabilities = await check_availabilities(context, occurrences)
    body = "\n\n".join(describe_availability(item, context) for item in availabilities)
    if suggested and (intro := await _no_match_intro(context, Intent.CLASS_AVAILABILITY, details)):
        body = f"{intro}\n\n{body}"
    return context.reply(Intent.CLASS_AVAILABILITY, body)


async def _suggest_schedule(
    context: TurnContext, details: ExtractedDetails, occurrences: list[ClassOccurrence]
) -> Decision:
    """Reply with upcoming classes (up to 9) when the requested ones were not found."""
    if not occurrences:
        return no_matching_classes_reply(context, Intent.CLASS_SCHEDULE)
    zone = context.policy.zone
    lines = [
        format_occurrence(occurrence, context.language, zone)
        for occurrence in occurrences[:MAX_CLASSES_CHECKED]
    ]
    if intro := await _no_match_intro(context, Intent.CLASS_SCHEDULE, details):
        lines.insert(0, intro)
    return context.reply(Intent.CLASS_SCHEDULE, "\n".join(lines))


async def _no_match_intro(
    context: TurnContext, intent: Intent, details: ExtractedDetails
) -> str | None:
    """Return an LLM-written line saying the request had no match, or None.

    Upcoming classes follow the line; with None the list is sent on its own.
    """
    facts = [
        no_match_fact(details),
        TrustedFact(
            "upcoming",
            "Upcoming classes follow this reply as a list, so the reply does not list them.",
        ),
    ]
    return await context.written_reply((intent,), facts)


async def _answer_credit_balance(context: TurnContext) -> Decision:
    """Answer "how many credits do I have" with fixed text from get_credit_balance.

    The balance is personal, so an unverified sender is handed to staff (lead_pending).
    """
    if not context.is_verified_customer:
        return context.handoff(AttentionReason.LEAD_PENDING, Intent.CREDIT_BALANCE)
    balance = await context.business_tools.get_credit_balance(
        context.studio_id, context.customer_id
    )
    body = localized(Copy.CREDITS_LEFT, context.language, credits=str(balance.credits))
    return context.reply(Intent.CREDIT_BALANCE, body)


async def _answer_my_bookings(context: TurnContext) -> Decision:
    """Answer "which classes did I book?" with fixed text from list_customer_bookings.

    Bookings are personal, so an unverified sender is handed to staff (lead_pending).
    """
    if not context.is_verified_customer:
        return context.handoff(AttentionReason.LEAD_PENDING, Intent.MY_BOOKINGS)
    bookings = await upcoming_bookings(context)
    if not bookings:
        body = localized(Copy.NO_UPCOMING_BOOKINGS, context.language)
        return context.reply(Intent.MY_BOOKINGS, body)
    zone = context.policy.zone
    lines = "\n".join(format_booking(booking, context.language, zone) for booking in bookings)
    body = localized(Copy.MY_BOOKINGS, context.language, bookings=lines)
    return context.reply(Intent.MY_BOOKINGS, body)


def describe_availability(availability: Availability, context: TurnContext) -> str:
    """Return the fixed availability text for one class: full, spots left, or open."""
    summary = format_occurrence(availability.occurrence, context.language, context.policy.zone)
    if not availability.is_bookable:
        return localized(Copy.AVAILABILITY_FULL, context.language, summary=summary)
    if availability.spots_available is not None:
        return localized(
            Copy.AVAILABILITY_SPOTS,
            context.language,
            summary=summary,
            spots=str(availability.spots_available),
        )
    return localized(Copy.AVAILABILITY_OPEN, context.language, summary=summary)
