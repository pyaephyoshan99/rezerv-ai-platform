"""In-memory BusinessTools for tests. Synthetic data only; never imported by whatsapp_ai/."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from whatsapp_ai.integrations.business_tools import BusinessToolError, BusinessToolErrorKind
from whatsapp_ai.models.business import (
    Availability,
    BookingEligibility,
    BookingResult,
    BusinessOperation,
    CancellationResult,
    CheckoutResult,
    CheckoutState,
    CheckoutStatus,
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
class ToolCall:
    """One recorded BusinessTools call: the operation and its notable arguments."""

    operation: BusinessOperation
    arguments: dict[str, Any]


@dataclass
class FakeBusinessTools:
    """In-memory BusinessTools scripted through its fields.

    Set the fields to the results a test needs. `supported` and `failing` control which
    operations exist and which raise a BusinessToolError of `failure_kind` (transport by
    default); `calls` records every call in order.
    """

    occurrences: list[ClassOccurrence] = field(default_factory=list)
    spots_by_occurrence: dict[str, int] = field(default_factory=dict)
    eligible: bool = True
    eligibility_reason: str | None = None
    booking_status: str = "confirmed"
    bookings: list[CustomerBooking] = field(default_factory=list)
    cancellation_status: str = "cancelled"
    packages: list[CreditPackage] = field(default_factory=list)
    checkout_url: str | None = "https://pay.example.invalid/checkout/abc"
    checkout_id: str | None = "chk_abc"
    checkout_expires_at: datetime | None = None
    checkout_status: CheckoutStatus = CheckoutStatus.PENDING
    credits: int = 5
    prices: list[PriceItem] = field(default_factory=list)
    memberships: list[MembershipOption] = field(default_factory=list)
    supported: set[BusinessOperation] = field(default_factory=lambda: set(BusinessOperation))
    failing: set[BusinessOperation] = field(default_factory=set)
    failure_kind: BusinessToolErrorKind = BusinessToolErrorKind.TRANSPORT
    calls: list[ToolCall] = field(default_factory=list)

    def supports(self, operation: BusinessOperation) -> bool:
        """Whether `operation` is in `supported`."""
        return operation in self.supported

    def _record(self, operation: BusinessOperation, **arguments: Any) -> None:
        """Record the call; raise a `failure_kind` error when the operation is in `failing`."""
        self.calls.append(ToolCall(operation, arguments))
        if operation in self.failing:
            raise BusinessToolError(self.failure_kind, operation)

    def calls_to(self, operation: BusinessOperation) -> list[ToolCall]:
        """The recorded calls to one operation."""
        return [call for call in self.calls if call.operation is operation]

    async def list_schedule(self, query: ScheduleQuery) -> list[ClassOccurrence]:
        """Record the call and return the occurrences matching the class name and date."""
        self._record(BusinessOperation.LIST_SCHEDULE, query=query)
        return [
            occurrence
            for occurrence in self.occurrences
            if (
                query.class_name is None
                or query.class_name.lower() in occurrence.class_name.lower()
            )
            and (
                query.requested_date is None or occurrence.starts_at.date() == query.requested_date
            )
        ]

    async def check_availability(self, studio_id: str, occurrence_id: str) -> Availability:
        """Record the call and return the occurrence with its scripted spots (default 5)."""
        self._record(BusinessOperation.CHECK_AVAILABILITY, occurrence_id=occurrence_id)
        occurrence = next(o for o in self.occurrences if o.occurrence_id == occurrence_id)
        spots = self.spots_by_occurrence.get(occurrence_id, 5)
        return Availability(occurrence=occurrence, is_bookable=spots > 0, spots_available=spots)

    async def list_memberships(self, studio_id: str) -> list[MembershipOption]:
        """Record the call and return the scripted memberships."""
        self._record(BusinessOperation.LIST_MEMBERSHIPS)
        return self.memberships

    async def get_pricing(self, studio_id: str) -> list[PriceItem]:
        """Record the call and return the scripted prices."""
        self._record(BusinessOperation.GET_PRICING)
        return self.prices

    async def check_booking_eligibility(
        self, studio_id: str, customer_id: str, occurrence_id: str
    ) -> BookingEligibility:
        """Record the call and return the scripted eligibility."""
        self._record(BusinessOperation.CHECK_BOOKING_ELIGIBILITY, occurrence_id=occurrence_id)
        return BookingEligibility(is_eligible=self.eligible, reason=self.eligibility_reason)

    async def create_booking(
        self, studio_id: str, customer_id: str, occurrence_id: str, idempotency_key: str
    ) -> BookingResult:
        """Record the call and return the scripted booking status for booking_1."""
        self._record(
            BusinessOperation.CREATE_BOOKING,
            occurrence_id=occurrence_id,
            idempotency_key=idempotency_key,
        )
        return BookingResult(status=self.booking_status, booking_id="booking_1")

    async def list_customer_bookings(
        self, studio_id: str, customer_id: str
    ) -> list[CustomerBooking]:
        """Record the call and return the scripted bookings."""
        self._record(BusinessOperation.LIST_CUSTOMER_BOOKINGS)
        return self.bookings

    async def cancel_booking(
        self, studio_id: str, customer_id: str, booking_id: str, idempotency_key: str
    ) -> CancellationResult:
        """Record the call and return the scripted cancellation status."""
        self._record(
            BusinessOperation.CANCEL_BOOKING, booking_id=booking_id, idempotency_key=idempotency_key
        )
        return CancellationResult(status=self.cancellation_status, booking_id=booking_id)

    async def list_credit_packages(self, studio_id: str) -> list[CreditPackage]:
        """Record the call and return the scripted credit packages."""
        self._record(BusinessOperation.LIST_CREDIT_PACKAGES)
        return self.packages

    async def create_checkout(
        self, studio_id: str, customer_id: str, package_id: str, idempotency_key: str
    ) -> CheckoutResult:
        """Record the call and return the scripted checkout URL, ID and expiry."""
        self._record(
            BusinessOperation.CREATE_CHECKOUT,
            package_id=package_id,
            idempotency_key=idempotency_key,
        )
        return CheckoutResult(
            checkout_url=self.checkout_url,
            checkout_id=self.checkout_id,
            expires_at=self.checkout_expires_at,
        )

    async def get_checkout_status(
        self, studio_id: str, customer_id: str, checkout_id: str
    ) -> CheckoutState:
        """Record the call and return the scripted checkout status with 10 credits."""
        self._record(BusinessOperation.GET_CHECKOUT_STATUS, checkout_id=checkout_id)
        return CheckoutState(
            checkout_id=checkout_id,
            status=self.checkout_status,
            credits=10,  # Balance after the purchase; no test needs another value.
            expires_at=self.checkout_expires_at
            or datetime.fromisoformat("2026-11-03T14:00:00+00:00"),
        )

    async def get_credit_balance(self, studio_id: str, customer_id: str) -> CreditBalance:
        """Record the call and return the scripted credits."""
        self._record(BusinessOperation.GET_CREDIT_BALANCE)
        return CreditBalance(studio_id=studio_id, customer_id=customer_id, credits=self.credits)

    async def create_lead(
        self, studio_id: str, external_id: str, consent_at: datetime, interest: str | None
    ) -> LeadResult:
        """Record the call and return a pending lead."""
        self._record(
            BusinessOperation.CREATE_LEAD,
            studio_id=studio_id,
            external_id=external_id,
            consent_at=consent_at,
            interest=interest,
        )
        return LeadResult(lead_id="lead_abc", status="pending")

    async def update_lead(
        self, studio_id: str, external_id: str, name: str | None = None, email: str | None = None
    ) -> LeadResult:
        """Record the call and return the pending lead."""
        self._record(
            BusinessOperation.UPDATE_LEAD,
            studio_id=studio_id,
            external_id=external_id,
            name=name,
            email=email,
        )
        return LeadResult(lead_id="lead_abc", status="pending")
