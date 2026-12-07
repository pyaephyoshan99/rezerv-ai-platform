"""Typed inputs and outputs of the internal business operations (FR-08).

These models describe what the orchestrator needs. They are not claims about the Rezerv
MCP tool schemas: the MCP adapter maps each approved tool's verified schema onto them.
Every timestamp must carry an offset.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import (
    AliasChoices,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
)


class BusinessOperation(StrEnum):
    """The internal business operations the orchestrator may ask for.

    Each maps to at most one approved MCP tool; `BusinessTools.supports` says which ones the
    current deployment can perform. The writes are create_booking, cancel_booking,
    create_checkout, create_lead and update_lead.
    """

    LIST_SCHEDULE = "list_schedule"
    CHECK_AVAILABILITY = "check_availability"
    LIST_MEMBERSHIPS = "list_memberships"
    GET_PRICING = "get_pricing"
    CHECK_BOOKING_ELIGIBILITY = "check_booking_eligibility"
    CREATE_BOOKING = "create_booking"
    LIST_CUSTOMER_BOOKINGS = "list_customer_bookings"
    CANCEL_BOOKING = "cancel_booking"
    LIST_CREDIT_PACKAGES = "list_credit_packages"
    CREATE_CHECKOUT = "create_checkout"
    GET_CHECKOUT_STATUS = "get_checkout_status"
    GET_CREDIT_BALANCE = "get_credit_balance"
    CREATE_LEAD = "create_lead"
    UPDATE_LEAD = "update_lead"
    # Read by the studio policy source (mcp_studio_config.py), not by the workflows.
    GET_STUDIO_PROFILE = "get_studio_profile"


@dataclass(frozen=True)
class TrustedFact:
    """One piece of trusted information a generated reply may use and must cite."""

    fact_id: str
    text: str


class BusinessModel(BaseModel):
    """Base for business results: unknown fields are ignored and instances are immutable."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class Money(BusinessModel):
    """An amount in a three-letter currency code, for example "THB"."""

    amount: Decimal
    currency: str = Field(min_length=3, max_length=3)

    def display(self) -> str:
        """Return the currency and the amount, e.g. "THB 1500" or "SGD 12.50".

        Whole amounts drop the ".00"; there is no thousands separator, so the grounding
        number check reads the amount as one number.
        """
        whole = self.amount == self.amount.to_integral_value()
        amount = f"{self.amount:.0f}" if whole else f"{self.amount:.2f}"
        return f"{self.currency} {amount}"


@dataclass(frozen=True)
class ScheduleQuery:
    """Filters for listing one studio's upcoming classes.

    Built by the orchestrator from validated customer details. A None filter means "any".
    """

    studio_id: str
    starts_after: datetime  # Normally "now": past occurrences are never returned.
    requested_date: date | None = None  # Studio-local date.
    class_name: str | None = None
    location: str | None = None


class ClassOccurrence(BusinessModel):
    """One scheduled class session; `occurrence_id` is the id used to check and book it."""

    occurrence_id: str
    studio_id: str = Field(validation_alias=AliasChoices("business_id", "studio_id"))
    class_name: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime | None = None
    location: str | None = None


class Availability(BusinessModel):
    """Whether an occurrence can be booked now; `spots_available` is None when not reported."""

    occurrence: ClassOccurrence
    is_bookable: bool
    spots_available: int | None = None


class BookingEligibility(BusinessModel):
    """Whether the backend allows the customer to book a given occurrence.

    `reason` is optional and provisional: the mock MCP server returns values such as
    already_booked or class_is_full; Rezerv's tool contract is still open (D-03).
    """

    is_eligible: bool
    reason: str | None = None
    credits_available: int | None = None


class BookingResult(BusinessModel):
    """The backend's answer to a create-booking request; only "confirmed" counts as booked."""

    status: str
    booking_id: str | None = None

    @property
    def is_confirmed(self) -> bool:
        """Whether the backend reported the booking as "confirmed"."""
        return self.status == "confirmed"


class LeadResult(BusinessModel):
    """The backend's answer to a create- or update-lead request: the sender's pending lead."""

    lead_id: str
    status: str = "pending"


class CustomerBooking(BusinessModel):
    """One of a verified customer's existing bookings, as offered for cancellation."""

    booking_id: str
    studio_id: str = Field(validation_alias=AliasChoices("business_id", "studio_id"))
    customer_id: str
    class_name: str
    starts_at: AwareDatetime
    location: str | None = None
    is_cancellable: bool
    # Backend-provided policy or fee text shown before a cancellation (FR-11).
    cancellation_terms: str | None = None


class CancellationResult(BusinessModel):
    """The backend's answer to a cancel request; only "cancelled" counts as done."""

    status: str
    booking_id: str

    @property
    def is_cancelled(self) -> bool:
        """Whether the backend reported the booking as "cancelled"."""
        return self.status == "cancelled"


class MembershipOption(BusinessModel):
    """A membership the studio sells, quoted as a trusted fact."""

    membership_id: str
    name: str
    price: Money
    description: str | None = None


class PriceItem(BusinessModel):
    """One priced item from the studio's price list, quoted as a trusted fact."""

    item_id: str
    name: str
    price: Money


class CreditPackage(BusinessModel):
    """A purchasable bundle of class credits (at least one)."""

    package_id: str
    name: str
    credits: int = Field(ge=1)
    price: Money


class CheckoutResult(BusinessModel):
    """The backend's answer to a checkout request.

    `checkout_url` is the payment link sent to the customer; None means no link was issued and
    the conversation is handed to staff. `checkout_id` lets the payment be checked later.
    """

    checkout_url: HttpUrl | None = None
    checkout_id: str | None = None
    expires_at: AwareDatetime | None = None

    @field_validator("checkout_url")
    @classmethod
    def _payment_link_is_https(cls, url: HttpUrl | None) -> HttpUrl | None:
        """A payment link sent to a customer must be https, never plain http."""
        if url is not None and url.scheme != "https":
            raise ValueError("checkout_url must be https")
        return url


class CheckoutStatus(StrEnum):
    """Payment state of a checkout, as the backend reports it."""

    PENDING = "pending"
    PAID = "paid"
    EXPIRED = "expired"


class CheckoutState(BusinessModel):
    """The backend's current state of one checkout; only PAID means the credits were added."""

    checkout_id: str
    status: CheckoutStatus
    credits: int
    expires_at: AwareDatetime


class CreditBalance(BusinessModel):
    """A customer's class-credit balance at one studio."""

    studio_id: str = Field(validation_alias=AliasChoices("business_id", "studio_id"))
    customer_id: str
    credits: int = Field(ge=0)
