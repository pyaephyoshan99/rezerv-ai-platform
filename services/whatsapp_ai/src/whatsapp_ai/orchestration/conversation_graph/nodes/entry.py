"""Entry nodes: every message passes through these in order until one decides.

commands -> input_guardrails -> pending_reply -> classify; menu_selection turns a picked
menu option into an intent, as classify would.
"""

import logging

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.guardrails.injection_guard import detect_prompt_injection
from whatsapp_ai.language.detection import resolve_language
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.classification import ClassificationResult, ExtractedDetails
from whatsapp_ai.models.decisions import Decision, HandoffStyle
from whatsapp_ai.models.domain import CONFIRMATION_STATES, AttentionReason, Intent, WorkflowState
from whatsapp_ai.orchestration.conversation_graph.intent_rules import (
    escalation_reason,
    first_escalating_intent,
    gets_a_second_chance,
)
from whatsapp_ai.orchestration.conversation_graph.main_menu import menu_choice_intent, show_menu
from whatsapp_ai.orchestration.conversation_graph.nodes.base import NodesBase, decided
from whatsapp_ai.orchestration.conversation_graph.state import TurnState, TurnUpdate
from whatsapp_ai.orchestration.conversation_graph.text_commands import (
    Command,
    Confirmation,
    parse_command,
    parse_confirmation,
    parse_menu_number,
)
from whatsapp_ai.orchestration.turn_context import TurnContext

logger = logging.getLogger(__name__)


class EntryNodes(NodesBase):
    """The entry steps, in the order every message passes through them."""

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
        pending. A YES/NO to a booking or cancellation question that timed out returns
        `expired_yes` or `confirmation` (see `_number_or_yes_with_nothing_pending`). Any
        other text clears pending steps (idle state) so classify starts fresh.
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
        # Any other free text closes a pending menu or confirmation. Whether the last
        # message was not understood is kept for classify (a second one goes to staff).
        idle = context.idle_state().model_copy(
            update={"last_message_unclear": conversation.last_message_unclear}
        )
        return {"context": context.with_state(idle)}

    async def classify(self, state: TurnState) -> TurnUpdate:
        """Entry step 4: classify free text with the LLM and settle the reply language.

        Decides silence without calling the model when an LLM limit is reached, and a
        handoff when the model suspects prompt injection or `escalation_reason` applies. A
        message that was only not understood is first answered with "say it another way";
        the second in a row goes to staff. Otherwise returns the updated context, `intents`
        and `details` for the intent routing.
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
            if _asks_to_rephrase(context, classification):
                return decided(_rephrase_reply(context))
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
    the team has their message (and the chat stays handed off). A YES/NO to a booking or
    cancellation question that timed out is passed on: `expired_yes` for YES (checked
    again and asked anew), `confirmation` for NO. Any other number or expired YES/NO gets
    "that list has expired". Returns None for any other text.
    """
    conversation = context.state
    number = parse_menu_number(context.text)
    confirmation = _confirmation_in(context)
    if conversation.workflow_state is WorkflowState.HUMAN_HANDOFF and (
        number is not None or confirmation is not None
    ):
        body = localized(Copy.HANDOFF_WAITING, context.language)
        return decided(context.reply(None, body, conversation))
    expired_confirmation = confirmation is not None and conversation.choices_have_expired(
        context.now
    )
    if expired_confirmation and _can_check_again(context):
        # YES: check the class or booking again and ask anew. NO: nothing was going to
        # happen anyway, so the flow's usual "not made" reply fits.
        if confirmation is Confirmation.YES:
            return {"expired_yes": True}
        return {"confirmation": confirmation}
    if number is not None or expired_confirmation:
        return decided(context.reply(None, localized(Copy.CHOICES_EXPIRED, context.language)))
    return None


def _can_check_again(context: TurnContext) -> bool:
    """Whether the timed-out question was about a booking or cancellation still remembered."""
    conversation = context.state
    match conversation.workflow_state:
        case WorkflowState.AWAITING_BOOKING_CONFIRMATION:
            return conversation.selected_occurrence_id is not None
        case WorkflowState.AWAITING_CANCELLATION_CONFIRMATION:
            return conversation.selected_booking_id is not None
        case _:
            return False


def _asks_to_rephrase(context: TurnContext, classification: ClassificationResult) -> bool:
    """Whether a not-understood message gets "say it another way" instead of staff.

    Only the first in a row. While a payment is awaited, the payment step replaces either
    answer with "payment not received yet" (payments.while_payment_pending).
    """
    return (
        gets_a_second_chance(classification, context.policy.handover_when_upset)
        and not context.state.last_message_unclear
    )


def _rephrase_reply(context: TurnContext) -> Decision:
    """Ask the customer to say it another way, remembering it for the next message."""
    next_state = context.state.model_copy(update={"last_message_unclear": True})
    body = localized(Copy.MESSAGE_NOT_UNDERSTOOD, context.language)
    return context.reply(Intent.UNKNOWN, body, next_state)
