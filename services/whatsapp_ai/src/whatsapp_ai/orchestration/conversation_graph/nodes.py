"""The steps of the conversation graph (FR-01 steps 6 to 11).

Each node reads the turn state and returns only what it changed. A node that decides
the turn returns a `decision`, and the graph then ends. Entry nodes run in order:
commands -> input guardrails -> pending reply -> classification. Flow nodes are thin:
the business rules stay in `orchestration/workflows` and `orchestration/information`, and
the intent rules (escalation, information, flows) in `intent_rules.py`.

A message may ask several things: classification returns every intent in it. All
information questions are answered in one reply; at most one flow starts per message,
with the answers placed before its numbered list.

The LLM is called by `classify`, the information answers and the short explanations
workflows write (`TurnContext.written_reply`). Fixed-text translation is prepared before
the graph runs (see graph.py) and again in `classify` for a newly detected language.
Every routing choice is made in code (see edges.py); model output never picks a step on
its own.
"""

import logging
from enum import StrEnum

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.guardrails.injection_guard import detect_prompt_injection
from whatsapp_ai.integrations.business_tools import BusinessToolError
from whatsapp_ai.language.detection import resolve_language
from whatsapp_ai.llm.classifier import IntentClassifier
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.localization.fixed_text_translations import FixedTextTranslations
from whatsapp_ai.models.classification import ClassificationResult, ExtractedDetails
from whatsapp_ai.models.decisions import Decision, DecisionKind, HandoffStyle
from whatsapp_ai.models.domain import (
    CONFIRMATION_STATES,
    AttentionReason,
    Intent,
    Sentiment,
    WorkflowState,
)
from whatsapp_ai.orchestration.conversation_graph.intent_rules import (
    ESCALATING_INTENTS,
    answer_escalation_reason,
    escalation_reason,
    first_escalating_intent,
    information_intents,
)
from whatsapp_ai.orchestration.conversation_graph.main_menu import menu_choice_intent, show_menu
from whatsapp_ai.orchestration.conversation_graph.state import TurnState, TurnUpdate
from whatsapp_ai.orchestration.conversation_graph.text_commands import (
    Command,
    Confirmation,
    is_skip,
    parse_command,
    parse_confirmation,
    parse_menu_number,
)
from whatsapp_ai.orchestration.information.answers import InformationAnswers
from whatsapp_ai.orchestration.turn_context import TurnContext
from whatsapp_ai.orchestration.workflows import booking, cancellation, credits, leads

logger = logging.getLogger(__name__)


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


class ConversationNodes:
    """The node functions of the conversation graph, one method per `Node` name.

    Every method takes the turn state and returns only the keys it changed, or None when
    it changed nothing.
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

    # --- Entry -----------------------------------------------------------------------

    async def commands(self, state: TurnState) -> TurnUpdate | None:
        """Entry step 1: handle the exact STAFF and MENU commands.

        STAFF decides a handoff (human_requested) and MENU decides the numbered menu.
        Anything else returns None, and the turn goes on to input_guardrails.
        """
        context = state["context"]
        command = parse_command(context.text)
        if command is Command.STAFF:
            return decided(context.handoff(AttentionReason.HUMAN_REQUESTED, Intent.HUMAN_REQUEST))
        if command is Command.MENU:
            return decided(show_menu(context))
        return None

    async def input_guardrails(self, state: TurnState) -> TurnUpdate | None:
        """Entry step 2: hand off neutrally when the text looks like prompt injection.

        Runs before any model call. Returns None when the text passes, and the turn goes
        on to pending_reply.
        """
        context = state["context"]
        if pattern_name := detect_prompt_injection(context.text):
            logger.warning("prompt_injection_suspected", extra=log_fields(pattern=pattern_name))
            return decided(
                context.handoff(
                    AttentionReason.SUSPECTED_PROMPT_INJECTION, None, style=HandoffStyle.NEUTRAL
                )
            )
        return None

    async def pending_reply(self, state: TurnState) -> TurnUpdate:
        """Entry step 3: match a number or YES/NO against what was offered, without a model call.

        Returns `lead_detail` while a new lead's name or email is asked for (any text is
        the answer), `confirmation` while a confirmation is pending, or `choice_id` for a
        valid number while choices are pending. Decides a fixed reply for a number out of
        range, a number or confirmation after its choices expired, or a number with nothing
        pending. Any other text clears pending steps (idle state) so classify starts fresh.
        """
        context = state["context"]
        conversation = context.state
        if conversation.is_awaiting_lead_detail(context.now):
            return {"lead_detail": True}
        if conversation.is_awaiting_confirmation(context.now):
            update = _answer_to_pending_confirmation(context)
        elif conversation.has_pending_choices(context.now):
            update = _answer_to_pending_choices(context)
        else:
            update = _number_or_yes_with_nothing_pending(context)
        if update is not None:
            return update
        # Any other free text closes a pending menu or confirmation.
        return {"context": context.with_state(context.idle_state())}

    async def classify(self, state: TurnState) -> TurnUpdate:
        """Entry step 4: classify free text with the LLM and settle the reply language.

        Decides silence without calling the model when an LLM limit is reached, and a
        handoff when the model suspects prompt injection or `escalation_reason` applies.
        Otherwise returns the updated context, `intents` and `details` for the intent routing.
        """
        context = state["context"]
        if context.llm_limit is not None:
            logger.warning("llm_limit_reached", extra=log_fields(reason=context.llm_limit.value))
            return decided(context.suppressed(context.llm_limit))
        classification = await self._classifier.classify(
            context.text,
            context.request.recent_messages,
            context.state.language,
            context.studio_local_now,
        )
        context = context.with_language(
            resolve_language(context.text, classification.language, context.state.language)
        )
        # Before any later node or the response builder needs fixed text in it.
        await self._fixed_text.prepare(context.language, context.text)
        if classification.suspected_prompt_injection:
            # The pattern guard covers the prewritten languages; the model covers the rest.
            logger.warning("prompt_injection_suspected", extra=log_fields(pattern="model"))
            return decided(
                context.handoff(
                    AttentionReason.SUSPECTED_PROMPT_INJECTION, None, style=HandoffStyle.NEUTRAL
                )
            )
        if reason := escalation_reason(classification, context.policy.handover_when_upset):
            intent = first_escalating_intent(classification.intents) or classification.intent
            # The intents are kept so the response still reports every one of them.
            return {
                **decided(context.handoff(reason, intent)),
                "intents": classification.intents,
            }
        return {
            "context": context,
            "intents": classification.intents,
            "details": classification.details,
        }

    async def menu_selection(self, state: TurnState) -> TurnUpdate:
        """Turn a picked main-menu option into an intent, as classify would.

        Clears the menu (idle state) and sets empty `details`, so the intent routing sends
        the turn to the chosen answer or flow.
        """
        context = state["context"]
        return {
            "context": context.with_state(context.idle_state()),
            "intents": (menu_choice_intent(state["choice_id"]),),
            "details": ExtractedDetails(),
        }

    # --- Fixed replies and handoffs --------------------------------------------------

    async def greeting(self, state: TurnState) -> TurnUpdate:
        """Decide the fixed greeting reply."""
        context = state["context"]
        return decided(context.reply(Intent.GREETING, localized(Copy.GREETING, context.language)))

    async def thank_you(self, state: TurnState) -> TurnUpdate:
        """Decide the fixed reply to a message that only says thanks (no staff needed)."""
        context = state["context"]
        body = localized(Copy.THANK_YOU, context.language)
        return decided(context.reply(Intent.THANK_YOU, body))

    async def intent_handoff(self, state: TurnState) -> TurnUpdate:
        """Decide a handoff for an intent the AI does not handle.

        Uses the first escalating intent's reason, or unsupported_request otherwise.
        """
        intents = state["intents"]
        intent = first_escalating_intent(intents) or intents[0]
        reason = ESCALATING_INTENTS.get(intent, AttentionReason.UNSUPPORTED_REQUEST)
        return decided(state["context"].handoff(reason, intent))

    async def information_not_shared(self, state: TurnState) -> TurnUpdate:
        """Decide a handoff for an information question this sender may not be answered.

        The reason is lead_pending for an unverified sender, unsupported_request otherwise.
        """
        context = state["context"]
        reason = (
            AttentionReason.UNSUPPORTED_REQUEST
            if context.is_verified_customer
            else AttentionReason.LEAD_PENDING
        )
        return decided(context.handoff(reason, state["intents"][0]))

    async def choice_not_understood(self, state: TurnState) -> TurnUpdate:
        """Decide the fixed reply for a picked choice no selection step handles."""
        context = state["context"]
        return decided(context.reply(None, localized(Copy.CHOICE_NOT_UNDERSTOOD, context.language)))

    # --- Information answers ---------------------------------------------------------

    async def information_answer(self, state: TurnState) -> TurnUpdate:
        """Decide one answer to every information question in the message."""
        intents = information_intents(state["intents"])
        return decided(
            await self._information_answers.answer(state["context"], intents, state["details"])
        )

    async def _with_information_answer(self, state: TurnState, workflow: Decision) -> Decision:
        """Put the answers to the message's information questions before a flow's reply.

        For "how much is a pack, and book yoga": the price answer comes first, then the
        booking list. Only a flow reply is combined. A flow handoff, a sender who may not
        get studio information, an answer that is not a reply, or a business tool failure
        while answering leaves the flow decision as it is (the answers are extra).
        """
        intents = information_intents(state["intents"])
        context = state["context"]
        if not intents or workflow.kind is not DecisionKind.REPLY:
            return workflow
        if not context.may_share_information:
            return workflow
        try:
            answer = await self._information_answers.answer(context, intents, state["details"])
        except BusinessToolError as error:
            logger.warning(
                "extra_answer_skipped",
                extra=log_fields(operation=error.operation.value, kind=error.kind.value),
            )
            return workflow
        if answer.kind is not DecisionKind.REPLY:
            return workflow
        return workflow.with_text_before(answer.body)

    # --- Booking ---------------------------------------------------------------------

    async def booking_start(self, state: TurnState) -> TurnUpdate:
        """Booking step 1: decide a numbered list of matching classes, or a handoff.

        Information questions in the same message are answered first, in the same reply.
        """
        workflow = await booking.start_booking(state["context"], state["details"])
        return decided(await self._with_information_answer(state, workflow))

    async def booking_select(self, state: TurnState) -> TurnUpdate:
        """Booking step 2: decide the YES/NO question for the class the customer picked."""
        context, choice_id = state["context"], state["choice_id"]
        return decided(await booking.select_booking_occurrence(context, choice_id))

    async def booking_confirm(self, state: TurnState) -> TurnUpdate:
        """Booking step 3 (YES): create the booking and decide the outcome reply."""
        return decided(await booking.confirm_booking(state["context"]))

    async def booking_decline(self, state: TurnState) -> TurnUpdate:
        """Booking step 3 (NO): decide the "booking not made" reply."""
        return decided(booking.decline_booking(state["context"]))

    # --- Cancellation ----------------------------------------------------------------

    async def cancellation_start(self, state: TurnState) -> TurnUpdate:
        """Cancellation step 1: decide the booking question, or a handoff.

        A numbered list, or straight to YES/NO when the message names exactly one booking.
        Information questions in the same message are answered first, in the same reply.
        """
        workflow = await cancellation.start_cancellation(state["context"], state["details"])
        return decided(await self._with_information_answer(state, workflow))

    async def cancellation_select(self, state: TurnState) -> TurnUpdate:
        """Cancellation step 2: decide the terms and YES/NO question for the picked booking."""
        context, choice_id = state["context"], state["choice_id"]
        return decided(await cancellation.select_booking_to_cancel(context, choice_id))

    async def cancellation_confirm(self, state: TurnState) -> TurnUpdate:
        """Cancellation step 3 (YES): cancel the booking and decide the outcome reply."""
        return decided(await cancellation.confirm_cancellation(state["context"]))

    async def cancellation_decline(self, state: TurnState) -> TurnUpdate:
        """Cancellation step 3 (NO): decide the "cancellation not made" reply."""
        return decided(cancellation.decline_cancellation(state["context"]))

    # --- Credit purchase -------------------------------------------------------------

    async def credits_start(self, state: TurnState) -> TurnUpdate:
        """Credit purchase step 1: decide a numbered list of credit packages, or a handoff.

        Information questions in the same message are answered first, in the same reply.
        """
        workflow = await credits.start_credit_purchase(state["context"])
        return decided(await self._with_information_answer(state, workflow))

    async def credits_select(self, state: TurnState) -> TurnUpdate:
        """Credit purchase step 2: decide the checkout link for the picked package."""
        context, choice_id = state["context"], state["choice_id"]
        return decided(await credits.select_credit_package(context, choice_id))

    # --- New lead ----------------------------------------------------------------------

    async def lead_consent_given(self, state: TurnState) -> TurnUpdate:
        """Lead step 2 (YES): create the lead and decide the name question."""
        return decided(await leads.consent_given(state["context"]))

    async def lead_consent_refused(self, state: TurnState) -> TurnUpdate:
        """Lead step 2 (NO): decide the usual handoff; nothing is saved."""
        return decided(leads.consent_refused(state["context"]))

    async def lead_name(self, state: TurnState) -> TurnUpdate:
        """Lead step 3: save the name and decide the email question.

        A message for staff instead of a name ("this is so annoying") is handed off and
        never saved as the name. When the studio does not hand upset clients over, a
        negative answer is asked again instead: it is not a name either.
        """
        context = state["context"]
        classification = await self._classify_lead_answer(context)
        if handoff := _lead_answer_handoff(context, classification):
            return decided(handoff)
        if classification is not None and classification.sentiment is Sentiment.NEGATIVE:
            return decided(leads.ask_name_again(context))
        return decided(await leads.name_given(context))

    async def lead_email(self, state: TurnState) -> TurnUpdate:
        """Lead step 4: save the email (or skip it) and decide the handoff with the lead.

        Text that is neither an email address nor SKIP is handed off when it is a message
        for staff, instead of asking for the email again.
        """
        context = state["context"]
        skipped = is_skip(context.text)
        if not skipped and not leads.is_plausible_email(context.text.strip()):
            classification = await self._classify_lead_answer(context)
            if handoff := _lead_answer_handoff(context, classification):
                return decided(handoff)
        return decided(await leads.email_given(context, skipped=skipped))

    async def _classify_lead_answer(self, context: TurnContext) -> ClassificationResult | None:
        """Classify the answer to a lead question, or None when an LLM limit is reached.

        The reply language is kept: a name says nothing about the language.
        """
        if context.llm_limit is not None:
            return None
        return await self._classifier.classify(
            context.text,
            context.request.recent_messages,
            context.state.language,
            context.studio_local_now,
        )


# --- pending_reply cases ---------------------------------------------------------------


def _confirmation_in(context: TurnContext) -> Confirmation | None:
    """Return the YES/NO in the text; 1 and 2 count only in a confirmation step."""
    return parse_confirmation(
        context.text, accept_numbers=context.state.workflow_state in CONFIRMATION_STATES
    )


def _answer_to_pending_confirmation(context: TurnContext) -> TurnUpdate | None:
    """A YES/NO is pending: pass the answer on, or None when the text is not an answer."""
    confirmation = _confirmation_in(context)
    return {"confirmation": confirmation} if confirmation is not None else None


def _answer_to_pending_choices(context: TurnContext) -> TurnUpdate | None:
    """A numbered list is pending: pass on the picked choice id.

    A number outside the list gets the fixed "not understood" reply and keeps the list
    open. Returns None when the text is not a number.
    """
    number = parse_menu_number(context.text)
    if number is None:
        return None
    offered = context.state.offered_choices
    if not 1 <= number <= len(offered):
        body = localized(Copy.CHOICE_NOT_UNDERSTOOD, context.language)
        return decided(context.reply(None, body, context.state))
    return {"choice_id": offered[number - 1]}


def _number_or_yes_with_nothing_pending(context: TurnContext) -> TurnUpdate | None:
    """Nothing is pending: answer a number or YES/NO with fixed text, never a guess.

    Usually a tap on an old list or button. Right after a handoff the customer is told
    the team has their message (and the chat stays handed off); otherwise that the list
    has expired, for any number and for a YES/NO whose question expired. Returns None
    for any other text.
    """
    conversation = context.state
    number = parse_menu_number(context.text)
    is_confirmation = _confirmation_in(context) is not None
    if conversation.workflow_state is WorkflowState.HUMAN_HANDOFF and (
        number is not None or is_confirmation
    ):
        body = localized(Copy.HANDOFF_WAITING, context.language)
        return decided(context.reply(None, body, conversation))
    expired_confirmation = is_confirmation and conversation.choices_have_expired(context.now)
    if number is not None or expired_confirmation:
        return decided(context.reply(None, localized(Copy.CHOICES_EXPIRED, context.language)))
    return None


def _lead_answer_handoff(
    context: TurnContext, classification: ClassificationResult | None
) -> Decision | None:
    """A handoff when the answer to a lead question is a message for staff, else None.

    The answer was classified like any message: suspected prompt injection, a request for
    a person, another always-staff topic or negative sentiment (when the studio hands
    upset clients over) stops the flow. Without a classification (an LLM limit, or a
    failed call) the answer is used as before.
    """
    if classification is None:
        return None
    if classification.suspected_prompt_injection:
        logger.warning("prompt_injection_suspected", extra=log_fields(pattern="model"))
        return leads.stopped_for_staff(
            context, AttentionReason.SUSPECTED_PROMPT_INJECTION, None, style=HandoffStyle.NEUTRAL
        )
    reason = answer_escalation_reason(classification, context.policy.handover_when_upset)
    if reason is None:
        return None
    logger.info("lead_answer_handed_off", extra=log_fields(reason=reason.value))
    return leads.stopped_for_staff(context, reason, first_escalating_intent(classification.intents))
