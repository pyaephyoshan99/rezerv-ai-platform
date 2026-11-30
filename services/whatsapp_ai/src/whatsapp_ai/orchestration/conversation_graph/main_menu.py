"""The numbered MENU of options this customer is permitted to use (FR-04).

Only options that would actually work are offered: studio policy, verification, feature
flags and available business operations are all checked. Speaking to staff is always
the last option.
"""

from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.decisions import Decision
from whatsapp_ai.models.domain import ChoicePurpose, Intent, WorkflowState
from whatsapp_ai.orchestration.turn_context import MENU_CHOICE_TTL, TurnContext
from whatsapp_ai.orchestration.workflows.booking import booking_blocker, browses_as_new_lead
from whatsapp_ai.orchestration.workflows.cancellation import cancellation_blocker
from whatsapp_ai.orchestration.workflows.credits import checkout_blocker

STAFF_CHOICE = "staff"
_INTENT_CHOICE_PREFIX = "intent:"

_MENU_LABELS: dict[Intent, Copy] = {
    Intent.CLASS_SCHEDULE: Copy.MENU_CLASS_SCHEDULE,
    Intent.BOOK_CLASS: Copy.MENU_BOOK_CLASS,
    Intent.CANCEL_CLASS: Copy.MENU_CANCEL_CLASS,
    Intent.BUY_CREDITS: Copy.MENU_BUY_CREDITS,
    Intent.PRICING: Copy.MENU_PRICING,
    Intent.MEMBERSHIP_INFO: Copy.MENU_MEMBERSHIPS,
    Intent.BUSINESS_HOURS: Copy.MENU_BUSINESS_HOURS,
    Intent.LOCATION: Copy.MENU_LOCATION,
}


def available_menu_intents(context: TurnContext) -> list[Intent]:
    """Return the intents whose menu option would work for this customer, in menu order."""
    information_ok = context.may_share_information
    candidates = [
        (
            Intent.CLASS_SCHEDULE,
            information_ok and context.supports_all(BusinessOperation.LIST_SCHEDULE),
        ),
        (Intent.BOOK_CLASS, booking_blocker(context) is None or browses_as_new_lead(context)),
        (Intent.CANCEL_CLASS, cancellation_blocker(context) is None),
        (Intent.BUY_CREDITS, checkout_blocker(context) is None),
        (Intent.PRICING, information_ok and context.supports_all(BusinessOperation.GET_PRICING)),
        (
            Intent.MEMBERSHIP_INFO,
            information_ok and context.supports_all(BusinessOperation.LIST_MEMBERSHIPS),
        ),
        (Intent.BUSINESS_HOURS, information_ok and bool(context.policy.opening_hours)),
        (Intent.LOCATION, information_ok and bool(context.policy.locations)),
    ]
    return [intent for intent, is_available in candidates if is_available]


def show_menu(context: TurnContext) -> Decision:
    """Return the numbered MENU reply and wait for a choice (awaiting_menu_selection).

    The available options come first and speaking to staff is always last. The choices
    stay valid for MENU_CHOICE_TTL.
    """
    intents = available_menu_intents(context)
    labels = [localized(_MENU_LABELS[intent], context.language) for intent in intents]
    labels.append(localized(Copy.MENU_STAFF, context.language))
    choice_ids = [f"{_INTENT_CHOICE_PREFIX}{intent.value}" for intent in intents] + [STAFF_CHOICE]
    return context.offer_choices(
        None,
        localized(Copy.MENU_HEADER, context.language),
        list(zip(choice_ids, labels, strict=True)),
        WorkflowState.AWAITING_MENU_SELECTION,
        ChoicePurpose.MAIN_MENU,
        Copy.SEE_OPTIONS_BUTTON,
        ttl=MENU_CHOICE_TTL,
    )


def menu_choice_intent(choice_id: str) -> Intent:
    """Return the intent a menu choice stands for; the staff choice maps to human_request."""
    if choice_id == STAFF_CHOICE:
        return Intent.HUMAN_REQUEST
    return Intent(choice_id.removeprefix(_INTENT_CHOICE_PREFIX))
