"""The narrow business-tool boundary the orchestrator depends on (FR-08).

These are internal Python operations, not MCP tool names. The MCP implementation maps
each supported operation to one approved, schema-verified MCP tool. An operation whose
tool is not approved is simply unsupported, and the related intents hand off to staff.
The model never selects, names or invokes an operation.
"""

from datetime import datetime
from enum import StrEnum
from typing import Protocol

from whatsapp_ai.models.business import (
    Availability,
    BookingEligibility,
    BookingResult,
    BusinessOperation,
    CancellationResult,
    CheckoutResult,
    CheckoutState,
    ClassOccurrence,
    CreditBalance,
    CreditPackage,
    CustomerBooking,
    LeadResult,
    MembershipOption,
    PriceItem,
    ScheduleQuery,
)


class BusinessToolErrorKind(StrEnum):
    """Why a business-tool call failed; the orchestrator hands any failure to staff."""

    TRANSPORT = "transport"
    TIMEOUT = "timeout"
    UNAUTHORIZED = "unauthorized"
    SCHEMA_MISMATCH = "schema_mismatch"
    CROSS_TENANT_RESULT = "cross_tenant_result"
    TOOL_ERROR = "tool_error"
    UNSUPPORTED = "unsupported"


# Operations that change business data. A failure part-way through one may leave it done
# or not done (orchestration/business_writes.py).
WRITE_OPERATIONS = frozenset(
    {
        BusinessOperation.CREATE_BOOKING,
        BusinessOperation.CANCEL_BOOKING,
        BusinessOperation.CREATE_CHECKOUT,
        BusinessOperation.CREATE_LEAD,
        BusinessOperation.UPDATE_LEAD,
    }
)


class BusinessToolError(Exception):
    """The single error family every business-tool failure is wrapped in.

    Attributes:
        kind: Why the call failed.
        operation: The operation that was called.
        request_sent: False only when the call certainly never reached the backend (the
            tool is not approved, or its contract could not be verified first). True
            otherwise, including when it is not known.
    """

    def __init__(
        self,
        kind: BusinessToolErrorKind,
        operation: BusinessOperation,
        *,
        request_sent: bool = True,
    ) -> None:
        super().__init__(f"{operation.value}: {kind.value}")
        self.kind = kind
        self.operation = operation
        self.request_sent = request_sent


class BusinessTools(Protocol):
    """The business operations the orchestrator may call, all scoped to one studio.

    Implementations report every failure as BusinessToolError; a result belonging to another
    studio is a CROSS_TENANT_RESULT failure. `customer_id` is the gateway-verified Rezerv
    customer id.
    """

    def supports(self, operation: BusinessOperation) -> bool:
        """Whether this operation is backed by an approved tool. Callers check before calling."""
        ...

    async def list_schedule(self, query: ScheduleQuery) -> list[ClassOccurrence]:
        """Return upcoming class occurrences matching the query."""
        ...

    async def check_availability(self, studio_id: str, occurrence_id: str) -> Availability:
        """Return whether one occurrence can be booked now."""
        ...

    async def list_memberships(self, studio_id: str) -> list[MembershipOption]:
        """Return the memberships the studio sells."""
        ...

    async def get_pricing(self, studio_id: str) -> list[PriceItem]:
        """Return the studio's price list."""
        ...

    async def check_booking_eligibility(
        self, studio_id: str, customer_id: str, occurrence_id: str
    ) -> BookingEligibility:
        """Return whether the customer may book the occurrence."""
        ...

    async def create_booking(
        self, studio_id: str, customer_id: str, occurrence_id: str, idempotency_key: str
    ) -> BookingResult:
        """Book the occurrence for the customer.

        Args:
            studio_id: The studio the occurrence belongs to.
            customer_id: The verified Rezerv customer id.
            occurrence_id: The class occurrence to book.
            idempotency_key: Stable per inbound message; a repeated key must not book twice.
        """
        ...

    async def list_customer_bookings(
        self, studio_id: str, customer_id: str
    ) -> list[CustomerBooking]:
        """Return the customer's existing bookings."""
        ...

    async def cancel_booking(
        self, studio_id: str, customer_id: str, booking_id: str, idempotency_key: str
    ) -> CancellationResult:
        """Cancel one of the customer's bookings.

        Args:
            studio_id: The studio the booking belongs to.
            customer_id: The verified Rezerv customer id.
            booking_id: The booking to cancel.
            idempotency_key: Stable per inbound message; a repeated key must not cancel twice.
        """
        ...

    async def list_credit_packages(self, studio_id: str) -> list[CreditPackage]:
        """Return the credit packages the studio sells."""
        ...

    async def create_checkout(
        self, studio_id: str, customer_id: str, package_id: str, idempotency_key: str
    ) -> CheckoutResult:
        """Start a purchase of a credit package and return the payment link.

        Args:
            studio_id: The studio selling the package.
            customer_id: The verified Rezerv customer id.
            package_id: The credit package to buy.
            idempotency_key: Stable per inbound message; a repeated key must not start a second
                checkout.
        """
        ...

    async def get_checkout_status(
        self, studio_id: str, customer_id: str, checkout_id: str
    ) -> CheckoutState:
        """Return the payment state of one of the customer's checkouts."""
        ...

    async def get_credit_balance(self, studio_id: str, customer_id: str) -> CreditBalance:
        """Return the customer's class-credit balance at the studio."""
        ...

    async def create_lead(
        self, studio_id: str, external_id: str, consent_at: datetime, interest: str | None
    ) -> LeadResult:
        """Save an unverified sender who agreed to be contacted as a pending lead.

        Args:
            studio_id: The studio the sender wrote to.
            external_id: The gateway's opaque reference for the sender; repeated calls with
                the same reference return the same lead.
            consent_at: When the sender agreed to be contacted.
            interest: What the sender asked for (an intent, such as book_class), if known.
        """
        ...

    async def update_lead(
        self, studio_id: str, external_id: str, name: str | None = None, email: str | None = None
    ) -> LeadResult:
        """Add the name or email the sender gave to their pending lead.

        Args:
            studio_id: The studio the sender wrote to.
            external_id: The gateway's opaque reference for the sender.
            name: The sender's name, or None to leave it unchanged.
            email: The sender's email, or None to leave it unchanged.
        """
        ...
