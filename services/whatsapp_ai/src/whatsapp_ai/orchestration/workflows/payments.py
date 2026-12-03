"""Following up on a checkout link once the backend reports the payment (FR-12).

While a conversation is in checkout_link_issued, each new message first asks the backend
for the checkout's state (get_checkout_status). A member saying "I paid" is never
trusted on its own:

- paid: the payment is confirmed with the new credit balance, and a class the member
  wanted to book before running out of credits is offered again with YES/NO;
- pending: the message is handled as usual and the checkout stays tracked; a message the
  AI cannot place gets "payment not received yet" instead of a handoff;
- expired: the checkout is forgotten and the message is handled as usual;
- the state cannot be read: the message is handled as usual (logged) and the checkout
  stays tracked, so the next message asks again.

The conversation graph skips the check for the STAFF and MENU commands, which always work.
"""

import logging
from dataclasses import replace

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.integrations.business_tools import BusinessToolError
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.business import BusinessOperation, CheckoutState, CheckoutStatus
from whatsapp_ai.models.decisions import Decision, DecisionKind
from whatsapp_ai.models.domain import AttentionReason, Intent, WorkflowState
from whatsapp_ai.orchestration.formatting import format_local_time
from whatsapp_ai.orchestration.turn_context import TurnContext
from whatsapp_ai.orchestration.workflows import booking
from whatsapp_ai.orchestration.workflows.credits import with_credits_left

logger = logging.getLogger(__name__)


async def awaited_checkout(context: TurnContext) -> CheckoutState | None:
    """Return the state of the checkout this conversation waits on, or None.

    None when no checkout is awaited, the operation is not supported, or the backend
    cannot be asked (logged).
    """
    state = context.state
    if (
        state.workflow_state is not WorkflowState.CHECKOUT_LINK_ISSUED
        or state.checkout_id is None
        or not context.is_verified_customer
        or not context.supports_all(BusinessOperation.GET_CHECKOUT_STATUS)
    ):
        return None
    try:
        return await context.business_tools.get_checkout_status(
            context.studio_id, context.customer_id, state.checkout_id
        )
    except BusinessToolError as error:
        logger.warning("checkout_status_unavailable", extra=log_fields(kind=error.kind.value))
        return None


async def payment_received(context: TurnContext) -> Decision:
    """Confirm the payment with the credit balance, and offer the awaited class again.

    The class is checked as usual (availability, eligibility) and the outcome is added
    under the confirmation: the YES/NO question when it is bookable, otherwise the reason
    it is not (see `select_booking_occurrence`). Only a handoff sends the confirmation
    alone.
    """
    class_to_book = context.state.selected_occurrence_id
    idle = context.with_state(context.state.without_pending_steps())
    body = await with_credits_left(idle, localized(Copy.PAYMENT_RECEIVED, context.language))
    if class_to_book is not None:
        offer = await booking.select_booking_occurrence(idle, class_to_book)
        if offer.kind is DecisionKind.REPLY and offer.body:
            return offer.with_text_before(body)
    return idle.reply(Intent.BUY_CREDITS, body)


def while_payment_pending(
    context: TurnContext, checkout: CheckoutState, decision: Decision
) -> Decision:
    """Keep tracking a pending checkout after the message was handled as usual.

    A message the AI could not place (not understood: asked to say it another way, or
    sent to staff as unsupported) gets the "payment not received yet" reply instead.
    Otherwise see `with_checkout_tracked`.
    """
    not_placed = decision.kind is DecisionKind.REPLY or (
        decision.kind is DecisionKind.HANDOFF
        and decision.attention_reason is AttentionReason.UNSUPPORTED_REQUEST
    )
    if not_placed and tuple(decision.intents) == (Intent.UNKNOWN,):
        time = format_local_time(checkout.expires_at, context.policy.zone)
        body = localized(Copy.PAYMENT_PENDING, context.language, time=time)
        return context.reply(Intent.BUY_CREDITS, body, context.state)
    return with_checkout_tracked(context, decision)


def with_checkout_tracked(context: TurnContext, decision: Decision) -> Decision:
    """Keep the awaited checkout in the state the decision saves.

    Used while the payment is pending or its state could not be read. Silence keeps the
    conversation exactly as it was; a reply that started nothing else keeps the checkout
    tracked, so the next message checks the payment again. A flow that started or a
    handoff replaces it.
    """
    if decision.kind is DecisionKind.SUPPRESSED:
        return replace(decision, next_state=context.state)
    if decision.kind is DecisionKind.REPLY and (
        decision.next_state.workflow_state is WorkflowState.IDLE
    ):
        tracked = decision.next_state.model_copy(
            update={
                "workflow_state": WorkflowState.CHECKOUT_LINK_ISSUED,
                "checkout_id": context.state.checkout_id,
                "selected_package_id": context.state.selected_package_id,
                "selected_occurrence_id": context.state.selected_occurrence_id,
            }
        )
        return replace(decision, next_state=tracked)
    return decision


def without_expired_checkout(context: TurnContext, checkout: CheckoutState) -> TurnContext:
    """Return the context without the awaited checkout when it has expired."""
    if checkout.status is CheckoutStatus.EXPIRED:
        return context.with_state(context.state.without_pending_steps())
    return context
