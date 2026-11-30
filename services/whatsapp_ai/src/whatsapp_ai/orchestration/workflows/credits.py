"""Buy credits workflow (FR-12).

list packages with real prices -> numbered choice -> create_checkout with an idempotency
key -> send only a backend-issued URL, with its expiry. The AI never collects card
details, claims a payment or changes balances. checkout_link_issued keeps the checkout id
(and a class the customer wanted to book, if any) so payments.py can follow up once the
backend reports the payment.
"""

import logging

from whatsapp_ai.integrations.business_tools import BusinessToolError
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.decisions import Decision, HandoffStyle
from whatsapp_ai.models.domain import AttentionReason, ChoicePurpose, Intent, WorkflowState
from whatsapp_ai.models.studio import AllowedAction
from whatsapp_ai.orchestration.formatting import (
    format_credit_package,
    format_local_time,
)
from whatsapp_ai.orchestration.turn_context import MAX_OFFERED_CHOICES, TurnContext

logger = logging.getLogger(__name__)

INTENT = Intent.BUY_CREDITS
REQUIRED_OPERATIONS = (BusinessOperation.LIST_CREDIT_PACKAGES, BusinessOperation.CREATE_CHECKOUT)


def checkout_blocker(context: TurnContext) -> AttentionReason | None:
    """Return why this customer cannot buy credits through the AI right now, or None.

    See `TurnContext.action_blocker`; this action needs the credit_checkout flag.
    """
    return context.action_blocker(
        AllowedAction.CREDIT_CHECKOUT, context.flags.credit_checkout, REQUIRED_OPERATIONS
    )


async def start_credit_purchase(
    context: TurnContext,
    heading: str | None = None,
    class_to_book: str | None = None,
    intent: Intent = INTENT,
) -> Decision:
    """Credit purchase step 1: offer credit packages with prices as a numbered choice.

    Calls list_credit_packages and offers up to 9, leaving the conversation in
    awaiting_credit_package_selection. Hands off when checkout is blocked or there are
    no packages.

    Args:
        context: The turn context.
        heading: Text above the list (for example why credits are needed); the
            SELECT_CREDIT_PACKAGE text when None.
        class_to_book: The occurrence the customer wanted to book, offered again once the
            payment arrives.
        intent: The intent the reply answers (book_class when booking ran out of credits).
    """
    if blocker := checkout_blocker(context):
        return context.handoff(blocker, intent)
    packages = (await context.business_tools.list_credit_packages(context.studio_id))[
        :MAX_OFFERED_CHOICES
    ]
    if not packages:
        return context.handoff(AttentionReason.UNSUPPORTED_REQUEST, intent)

    return context.offer_choices(
        intent,
        heading or localized(Copy.SELECT_CREDIT_PACKAGE, context.language),
        [(package.package_id, format_credit_package(package)) for package in packages],
        WorkflowState.AWAITING_CREDIT_PACKAGE_SELECTION,
        ChoicePurpose.CREDIT_PACKAGE,
        Copy.SEE_PACKAGES_BUTTON,
        selected_occurrence_id=class_to_book,
    )


async def select_credit_package(context: TurnContext, package_id: str) -> Decision:
    """Credit purchase step 2: send a checkout link for the picked package.

    Calls create_checkout and sends only the URL the backend issued, with its expiry,
    leaving the state checkout_link_issued with the package, the checkout id and any class
    the customer wanted to book. Without a URL it hands off with tool_failure and the
    checkout-link-pending text.
    """
    if blocker := checkout_blocker(context):
        return context.handoff(blocker, INTENT)
    result = await context.business_tools.create_checkout(
        context.studio_id,
        context.customer_id,
        package_id,
        idempotency_key=context.idempotency_key("checkout"),
    )
    if result.checkout_url is None:
        return context.handoff(
            AttentionReason.TOOL_FAILURE, INTENT, style=HandoffStyle.CHECKOUT_LINK_PENDING
        )
    issued = context.idle_state().model_copy(
        update={
            "workflow_state": WorkflowState.CHECKOUT_LINK_ISSUED,
            "selected_package_id": package_id,
            "checkout_id": result.checkout_id,
            "selected_occurrence_id": context.state.selected_occurrence_id,
        }
    )
    body = localized(Copy.CHECKOUT_LINK, context.language, url=str(result.checkout_url))
    if result.expires_at is not None:
        time = format_local_time(result.expires_at, context.policy.zone)
        body += "\n\n" + localized(Copy.CHECKOUT_LINK_EXPIRY, context.language, time=time)
    return context.reply(INTENT, body, issued)


async def with_credits_left(context: TurnContext, body: str) -> str:
    """Return `body` with the customer's credit balance added, when it can be read.

    After a booking (a credit used) or a cancellation (the credit returned). A failed
    balance lookup leaves the body unchanged: the booking or cancellation already happened.
    """
    if not context.supports_all(BusinessOperation.GET_CREDIT_BALANCE):
        return body
    try:
        balance = await context.business_tools.get_credit_balance(
            context.studio_id, context.customer_id
        )
    except BusinessToolError:
        logger.warning("credit_balance_unavailable")
        return body
    credits = localized(Copy.CREDITS_LEFT, context.language, credits=str(balance.credits))
    return f"{body}\n\n{credits}"
