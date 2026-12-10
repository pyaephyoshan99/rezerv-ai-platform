"""Booking, cancellation and credit purchase steps.

Thin on purpose: the business rules live in `orchestration/workflows`. A flow's first
step also answers the message's information questions, in the same reply.
"""

import logging

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.integrations.business_tools import BusinessToolError
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.decisions import Decision, DecisionKind
from whatsapp_ai.models.domain import WorkflowState
from whatsapp_ai.orchestration.conversation_graph.intent_rules import information_intents
from whatsapp_ai.orchestration.conversation_graph.nodes.base import NodesBase, decided
from whatsapp_ai.orchestration.conversation_graph.state import TurnState, TurnUpdate
from whatsapp_ai.orchestration.workflows import booking, cancellation, credits

logger = logging.getLogger(__name__)


class FlowNodes(NodesBase):
    """The steps of the booking, cancellation and credit purchase flows."""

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

    # --- A YES after the question timed out -----------------------------------------

    async def check_again(self, state: TurnState) -> TurnUpdate:
        """YES to a booking or cancellation question that timed out: check it and ask anew.

        Nothing is booked or cancelled on a YES the customer gave to old information. The
        remembered class or booking is checked again as in step 2 of its flow, and the
        reply (a fresh YES/NO, or why it is no longer possible) starts by saying so.
        """
        context = state["context"]
        conversation = context.state
        if conversation.workflow_state is WorkflowState.AWAITING_BOOKING_CONFIRMATION:
            occurrence_id = conversation.selected_occurrence_id or ""
            decision = await booking.select_booking_occurrence(context, occurrence_id)
        else:
            booking_id = conversation.selected_booking_id or ""
            decision = await cancellation.select_booking_to_cancel(context, booking_id)
        if decision.kind is DecisionKind.REPLY and decision.body:
            checked = localized(Copy.CHECKED_AGAIN, context.language)
            decision = decision.with_text_before(checked)
        return decided(decision)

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
