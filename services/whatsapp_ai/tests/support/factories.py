"""Builders for request payloads, studio policies and business data used across tests.

Synthetic values only.
"""

import copy
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from whatsapp_ai.models.business import (
    ClassOccurrence,
    CreditPackage,
    CustomerBooking,
    Money,
    PriceItem,
)
from whatsapp_ai.models.studio import (
    AiMode,
    AllowedAction,
    FaqEntry,
    OpeningInterval,
    StudioLocation,
    StudioPolicy,
)

SPECIFICATION_EXAMPLE: dict[str, Any] = {
    "business_id": "studio_101",
    "channel": "whatsapp",
    "conversation_id": "conv_8f3a2c",
    "message_id": "wamid.HBgLNjU5ODc2NTQzMjEVAgARGBI",
    "received_at": "2026-11-03T21:30:00+08:00",
    "correlation_id": "req_01JEXAMPLE",
    "customer": {
        "external_id": "wa_7c1e9b0d",
        "rezerv_customer_id": "customer_123",
        "customer_verified": True,
    },
    "message": {"type": "text", "text": "And on Saturday?"},
    "recent_messages": [
        {
            "role": "customer",
            "text": "What time do you open?",
            "sent_at": "2026-11-03T21:28:00+08:00",
        },
        {
            "role": "ai",
            "text": "We are open Monday to Friday 07:00-21:00. Reply STAFF to speak to our team.",
            "sent_at": "2026-11-03T21:28:05+08:00",
        },
    ],
    "policy_context": {
        "ai_allowed": True,
        "human_takeover": False,
        "ai_paused": False,
        "state_version": 18,
        "staff_active": False,
        "pause_until": None,
        "business_hours_state": None,
        "studio_policy_version": "policy-v1",
    },
}


def build_request_payload(text: str | None = None, **overrides: Any) -> dict[str, Any]:
    """A copy of SPECIFICATION_EXAMPLE with `text` and top-level fields replaced."""
    payload = copy.deepcopy(SPECIFICATION_EXAMPLE)
    if text is not None:
        payload["message"]["text"] = text
    payload.update(overrides)
    return payload


# --- Synthetic studio and business data ------------------------------------------------

STUDIO_ID = "studio_101"
CUSTOMER_ID = "customer_123"
# Tuesday 2026-11-03 21:30 in Singapore: after closing time, so off_hours mode replies.
NOW = datetime(2026, 11, 3, 13, 30, tzinfo=UTC)
SINGAPORE_OFFSET = "+08:00"


def build_policy(**overrides: Any) -> StudioPolicy:
    """Test Studio's policy (Singapore, off_hours, every action allowed), with overrides."""
    weekday_hours = [
        OpeningInterval(weekday=day, opens_at=time(7), closes_at=time(21)) for day in range(5)
    ]
    values: dict[str, Any] = {
        "studio_id": STUDIO_ID,
        "display_name": "Test Studio",
        "policy_version": "policy-v1",
        "timezone": "Asia/Singapore",
        "opening_hours": [
            *weekday_hours,
            OpeningInterval(weekday=5, opens_at=time(8), closes_at=time(18)),
        ],
        "locations": [StudioLocation(name="Main Studio", address="1 Example Road")],
        "ai_mode": AiMode.OFF_HOURS,
        "allowed_actions": frozenset(AllowedAction),
        "public_faq_for_unverified": False,
        "faq_entries": [FaqEntry(entry_id="towels", question="Towels?", answer="Towels are free.")],
        "ai_marker": "Rezerv AI",
    }
    values.update(overrides)
    return StudioPolicy(**values)


def build_occurrence(
    occurrence_id: str, hours_from_now: float, name: str = "Yoga Flow"
) -> ClassOccurrence:
    """A one-hour Yoga Flow class (or `name`) at Main Studio, `hours_from_now` after NOW."""
    starts_at = NOW + timedelta(hours=hours_from_now)
    return ClassOccurrence(
        occurrence_id=occurrence_id,
        studio_id=STUDIO_ID,
        class_name=name,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(hours=1),
        location="Main Studio",
    )


def build_booking(
    booking_id: str,
    hours_from_now: float,
    terms: str | None = "Free cancellation.",
    class_name: str = "Yoga Flow",
    cancellable: bool = True,
) -> CustomerBooking:
    """The test customer's booking `hours_from_now` after NOW."""
    return CustomerBooking(
        booking_id=booking_id,
        studio_id=STUDIO_ID,
        customer_id=CUSTOMER_ID,
        class_name=class_name,
        starts_at=NOW + timedelta(hours=hours_from_now),
        location="Main Studio",
        is_cancellable=cancellable,
        cancellation_terms=terms,
    )


def build_package(package_id: str, credits: int, amount: str) -> CreditPackage:
    """A credit package priced in SGD."""
    return CreditPackage(
        package_id=package_id,
        name=f"{credits} class pack",
        credits=credits,
        price=Money(amount=Decimal(amount), currency="SGD"),
    )


def build_price(item_id: str, name: str, amount: str) -> PriceItem:
    """A price list item in SGD."""
    return PriceItem(
        item_id=item_id, name=name, price=Money(amount=Decimal(amount), currency="SGD")
    )
