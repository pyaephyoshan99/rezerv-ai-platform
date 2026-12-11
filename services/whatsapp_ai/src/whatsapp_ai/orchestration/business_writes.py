"""Knowing, when a turn fails, whether a business write may already have happened.

A turn can fail after a booking, cancellation, checkout or lead change was sent to Rezerv:
the call times out or its connection drops after the request left, its answer cannot be
read, or the decision deadline cancels the turn mid-call. The change may then exist
although the customer was never told. Staff must check Rezerv before they reply, so such
a turn is handed off with write_outcome_unknown, not tool_failure.

`TrackedBusinessTools` wraps the business tools for one turn and records in its
`WriteTracker` every write that may have reached the backend. The conversation graph and
the orchestrator's deadline read the tracker when they turn a failure into a handoff
(`TurnContext.failure_reason`).

A write counts as possibly done from the moment it is called, and stops counting only
when the backend's answer shows it was not done: the tool's own error answer
(TOOL_ERROR), or a failure before the request was sent. A write that succeeded still
counts: if the turn fails afterwards, the customer never heard about it either.
"""

from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import datetime

from whatsapp_ai.integrations.business_tools import (
    BusinessToolError,
    BusinessToolErrorKind,
    BusinessTools,
)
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


@dataclass
class WriteTracker:
    """The writes of one turn that may have changed business data, in call order.

    Mutable on purpose: one tracker is shared by every copy of the turn's context.
    """

    possibly_done: list[BusinessOperation] = field(default_factory=list)

    @property
    def outcome_unknown(self) -> bool:
        """Whether a failure now would leave a business change the customer was not told."""
        return bool(self.possibly_done)


class TrackedBusinessTools:
    """Business tools that record every write that may have happened in a `WriteTracker`.

    Reads pass straight through. See the module docstring for when a write counts.
    """

    def __init__(self, tools: BusinessTools, tracker: WriteTracker) -> None:
        self._tools = tools
        self._tracker = tracker

    async def _write[ResultT](
        self, operation: BusinessOperation, call: Awaitable[ResultT]
    ) -> ResultT:
        """Await one write, recording it unless the backend's answer shows it was not done."""
        self._tracker.possibly_done.append(operation)
        try:
            return await call
        except BusinessToolError as error:
            if error.kind is BusinessToolErrorKind.TOOL_ERROR or not error.request_sent:
                self._tracker.possibly_done.remove(operation)
            raise

    # --- Writes ----------------------------------------------------------------------

    async def create_booking(
        self, studio_id: str, customer_id: str, occurrence_id: str, idempotency_key: str
    ) -> BookingResult:
        """Book the occurrence; see `BusinessTools.create_booking`."""
        return await self._write(
            BusinessOperation.CREATE_BOOKING,
            self._tools.create_booking(studio_id, customer_id, occurrence_id, idempotency_key),
        )

    async def cancel_booking(
        self, studio_id: str, customer_id: str, booking_id: str, idempotency_key: str
    ) -> CancellationResult:
        """Cancel the booking; see `BusinessTools.cancel_booking`."""
        return await self._write(
            BusinessOperation.CANCEL_BOOKING,
            self._tools.cancel_booking(studio_id, customer_id, booking_id, idempotency_key),
        )

    async def create_checkout(
        self, studio_id: str, customer_id: str, package_id: str, idempotency_key: str
    ) -> CheckoutResult:
        """Start a credit purchase; see `BusinessTools.create_checkout`."""
        return await self._write(
            BusinessOperation.CREATE_CHECKOUT,
            self._tools.create_checkout(studio_id, customer_id, package_id, idempotency_key),
        )

    async def create_lead(
        self, studio_id: str, external_id: str, consent_at: datetime, interest: str | None
    ) -> LeadResult:
        """Save a pending lead; see `BusinessTools.create_lead`."""
        return await self._write(
            BusinessOperation.CREATE_LEAD,
            self._tools.create_lead(studio_id, external_id, consent_at, interest),
        )

    async def update_lead(
        self, studio_id: str, external_id: str, name: str | None = None, email: str | None = None
    ) -> LeadResult:
        """Add a name or email to the lead; see `BusinessTools.update_lead`."""
        return await self._write(
            BusinessOperation.UPDATE_LEAD,
            self._tools.update_lead(studio_id, external_id, name=name, email=email),
        )

    # --- Reads -----------------------------------------------------------------------

    def supports(self, operation: BusinessOperation) -> bool:
        """Whether the wrapped tools support the operation."""
        return self._tools.supports(operation)

    async def list_schedule(self, query: ScheduleQuery) -> list[ClassOccurrence]:
        """See `BusinessTools.list_schedule`."""
        return await self._tools.list_schedule(query)

    async def check_availability(self, studio_id: str, occurrence_id: str) -> Availability:
        """See `BusinessTools.check_availability`."""
        return await self._tools.check_availability(studio_id, occurrence_id)

    async def list_memberships(self, studio_id: str) -> list[MembershipOption]:
        """See `BusinessTools.list_memberships`."""
        return await self._tools.list_memberships(studio_id)

    async def get_pricing(self, studio_id: str) -> list[PriceItem]:
        """See `BusinessTools.get_pricing`."""
        return await self._tools.get_pricing(studio_id)

    async def check_booking_eligibility(
        self, studio_id: str, customer_id: str, occurrence_id: str
    ) -> BookingEligibility:
        """See `BusinessTools.check_booking_eligibility`."""
        return await self._tools.check_booking_eligibility(studio_id, customer_id, occurrence_id)

    async def list_customer_bookings(
        self, studio_id: str, customer_id: str
    ) -> list[CustomerBooking]:
        """See `BusinessTools.list_customer_bookings`."""
        return await self._tools.list_customer_bookings(studio_id, customer_id)

    async def list_credit_packages(self, studio_id: str) -> list[CreditPackage]:
        """See `BusinessTools.list_credit_packages`."""
        return await self._tools.list_credit_packages(studio_id)

    async def get_checkout_status(
        self, studio_id: str, customer_id: str, checkout_id: str
    ) -> CheckoutState:
        """See `BusinessTools.get_checkout_status`."""
        return await self._tools.get_checkout_status(studio_id, customer_id, checkout_id)

    async def get_credit_balance(self, studio_id: str, customer_id: str) -> CreditBalance:
        """See `BusinessTools.get_credit_balance`."""
        return await self._tools.get_credit_balance(studio_id, customer_id)
