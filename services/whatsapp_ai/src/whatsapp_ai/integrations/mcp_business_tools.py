"""Business tools over the Rezerv MCP server (FR-08, FR-09).

Each internal operation calls the approved MCP tool of the same name. The approved tool
contracts (names and schemas) come from a reviewed snapshot of the server's list_tools()
output, MCP_APPROVED_TOOLS_FILE (see whatsapp_ai/cli/snapshot_mcp_tools.py); an operation without
an approved tool is unsupported and its intents hand off to staff.

Every result is validated against the internal models. Results that name their studio
or customer (the schedule, availability, the customer's bookings and credit balance) are
rejected as CROSS_TENANT_RESULT when they belong to another one; the other results carry
no such ids yet (D-03). Arguments and results are never logged.

Provisional (D-03): the argument names (`business_id`, `customer_id`) and result keys
(`occurrences`, `bookings`, `prices`, ...) are those of the local MCP server's snapshot
(dev/mcp_approved_tools.json). Rezerv's staging server takes the business from the
caller's token and names its tools differently, so these change when Rezerv's contract
for the WhatsApp AI is confirmed; they are not renamed on a guess.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from whatsapp_ai.integrations.business_tools import BusinessToolError, BusinessToolErrorKind
from whatsapp_ai.integrations.mcp_client import ApprovedTool, McpClient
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

# Operations that change data; their tools are never retried by the MCP client.
_WRITE_OPERATIONS = frozenset(
    {
        BusinessOperation.CREATE_BOOKING,
        BusinessOperation.CANCEL_BOOKING,
        BusinessOperation.CREATE_CHECKOUT,
        BusinessOperation.CREATE_LEAD,
        BusinessOperation.UPDATE_LEAD,
    }
)


class ApprovedToolsFileError(Exception):
    """MCP_APPROVED_TOOLS_FILE is unreadable or not a valid list of tool contracts."""


def load_approved_tools(path: Path) -> list[ApprovedTool]:
    """Read the approved tool contracts, keeping only tools for known operations.

    A tool whose name is not an internal operation (for example a development-only payment
    callback) is ignored, so the orchestrator can never call it.

    Raises:
        ApprovedToolsFileError: When the file cannot be read or an entry is malformed.
    """
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
        known = {operation.value for operation in BusinessOperation}
        return [
            ApprovedTool(
                operation=BusinessOperation(entry["name"]),
                name=entry["name"],
                input_schema=entry["input_schema"],
                output_schema=entry.get("output_schema"),
                is_read_only=BusinessOperation(entry["name"]) not in _WRITE_OPERATIONS,
            )
            for entry in entries
            if entry["name"] in known
        ]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ApprovedToolsFileError(f"{path}: {error}") from None


class McpBusinessTools:
    """`BusinessTools` backed by approved Rezerv MCP tools.

    Args:
        client: The MCP client that makes the calls.
        approved_tools: The approved tool contracts; one per supported operation.
    """

    def __init__(self, client: McpClient, approved_tools: list[ApprovedTool]) -> None:
        self._client = client
        self._tools = {tool.operation: tool for tool in approved_tools}

    def supports(self, operation: BusinessOperation) -> bool:
        """Whether an approved tool exists for the operation."""
        return operation in self._tools

    # --- Reads ---------------------------------------------------------------------

    async def list_schedule(self, query: ScheduleQuery) -> list[ClassOccurrence]:
        """Return upcoming classes matching the query (list_schedule)."""
        arguments = _without_none(
            business_id=query.studio_id,
            starts_after=query.starts_after.isoformat(),
            requested_date=query.requested_date.isoformat() if query.requested_date else None,
            class_name=query.class_name,
            location=query.location,
        )
        operation = BusinessOperation.LIST_SCHEDULE
        result = await self._call(operation, arguments)
        occurrences = _parse_list(result, "occurrences", ClassOccurrence, operation)
        _require_studio(operation, query.studio_id, *(o.studio_id for o in occurrences))
        return occurrences

    async def check_availability(self, studio_id: str, occurrence_id: str) -> Availability:
        """Return whether one class can be booked now (check_availability)."""
        operation = BusinessOperation.CHECK_AVAILABILITY
        result = await self._call(
            operation, {"business_id": studio_id, "occurrence_id": occurrence_id}
        )
        availability = _parse(result, Availability, operation)
        _require_studio(operation, studio_id, availability.occurrence.studio_id)
        return availability

    async def list_memberships(self, studio_id: str) -> list[MembershipOption]:
        """Return the memberships the studio sells (list_memberships)."""
        operation = BusinessOperation.LIST_MEMBERSHIPS
        result = await self._call(operation, {"business_id": studio_id})
        return _parse_list(result, "memberships", MembershipOption, operation)

    async def get_pricing(self, studio_id: str) -> list[PriceItem]:
        """Return the studio's price list (get_pricing)."""
        operation = BusinessOperation.GET_PRICING
        result = await self._call(operation, {"business_id": studio_id})
        return _parse_list(result, "prices", PriceItem, operation)

    async def check_booking_eligibility(
        self, studio_id: str, customer_id: str, occurrence_id: str
    ) -> BookingEligibility:
        """Return whether the customer may book the class (check_booking_eligibility)."""
        operation = BusinessOperation.CHECK_BOOKING_ELIGIBILITY
        arguments = {
            "business_id": studio_id,
            "customer_id": customer_id,
            "occurrence_id": occurrence_id,
        }
        return _parse(await self._call(operation, arguments), BookingEligibility, operation)

    async def list_customer_bookings(
        self, studio_id: str, customer_id: str
    ) -> list[CustomerBooking]:
        """Return the customer's active bookings (list_customer_bookings)."""
        operation = BusinessOperation.LIST_CUSTOMER_BOOKINGS
        result = await self._call(operation, {"business_id": studio_id, "customer_id": customer_id})
        bookings = _parse_list(result, "bookings", CustomerBooking, operation)
        _require_studio(operation, studio_id, *(booking.studio_id for booking in bookings))
        _require_customer(operation, customer_id, *(booking.customer_id for booking in bookings))
        return bookings

    async def list_credit_packages(self, studio_id: str) -> list[CreditPackage]:
        """Return the credit packages the studio sells (list_credit_packages)."""
        operation = BusinessOperation.LIST_CREDIT_PACKAGES
        result = await self._call(operation, {"business_id": studio_id})
        return _parse_list(result, "packages", CreditPackage, operation)

    async def get_checkout_status(
        self, studio_id: str, customer_id: str, checkout_id: str
    ) -> CheckoutState:
        """Return the payment state of one of the customer's checkouts (get_checkout_status)."""
        operation = BusinessOperation.GET_CHECKOUT_STATUS
        arguments = {
            "business_id": studio_id,
            "customer_id": customer_id,
            "checkout_id": checkout_id,
        }
        state = _parse(await self._call(operation, arguments), CheckoutState, operation)
        if state.checkout_id != checkout_id:
            raise BusinessToolError(BusinessToolErrorKind.CROSS_TENANT_RESULT, operation)
        return state

    async def get_credit_balance(self, studio_id: str, customer_id: str) -> CreditBalance:
        """Return the customer's class-credit balance (get_credit_balance)."""
        operation = BusinessOperation.GET_CREDIT_BALANCE
        result = await self._call(operation, {"business_id": studio_id, "customer_id": customer_id})
        balance = _parse(result, CreditBalance, operation)
        _require_studio(operation, studio_id, balance.studio_id)
        _require_customer(operation, customer_id, balance.customer_id)
        return balance

    # --- Writes (each with the caller's idempotency key) ----------------------------

    async def create_booking(
        self, studio_id: str, customer_id: str, occurrence_id: str, idempotency_key: str
    ) -> BookingResult:
        """Book the class for the customer (create_booking)."""
        operation = BusinessOperation.CREATE_BOOKING
        arguments = {
            "business_id": studio_id,
            "customer_id": customer_id,
            "occurrence_id": occurrence_id,
            "idempotency_key": idempotency_key,
        }
        return _parse(await self._call(operation, arguments), BookingResult, operation)

    async def cancel_booking(
        self, studio_id: str, customer_id: str, booking_id: str, idempotency_key: str
    ) -> CancellationResult:
        """Cancel one of the customer's bookings (cancel_booking)."""
        operation = BusinessOperation.CANCEL_BOOKING
        arguments = {
            "business_id": studio_id,
            "customer_id": customer_id,
            "booking_id": booking_id,
            "idempotency_key": idempotency_key,
        }
        return _parse(await self._call(operation, arguments), CancellationResult, operation)

    async def create_checkout(
        self, studio_id: str, customer_id: str, package_id: str, idempotency_key: str
    ) -> CheckoutResult:
        """Start a credit package purchase and return its payment link (create_checkout)."""
        operation = BusinessOperation.CREATE_CHECKOUT
        arguments = {
            "business_id": studio_id,
            "customer_id": customer_id,
            "package_id": package_id,
            "idempotency_key": idempotency_key,
        }
        return _parse(await self._call(operation, arguments), CheckoutResult, operation)

    async def create_lead(
        self, studio_id: str, external_id: str, consent_at: datetime, interest: str | None
    ) -> LeadResult:
        """Save an unverified sender who agreed to be contacted as a pending lead (create_lead).

        The tool repeats the gateway's verification status; only unverified senders become
        leads, so it is always false here.
        """
        operation = BusinessOperation.CREATE_LEAD
        arguments = _without_none(
            business_id=studio_id,
            external_id=external_id,
            customer_verified=False,
            consent_at=consent_at.isoformat(),
            interest=interest,
        )
        return _parse(await self._call(operation, arguments), LeadResult, operation)

    async def update_lead(
        self, studio_id: str, external_id: str, name: str | None = None, email: str | None = None
    ) -> LeadResult:
        """Add the sender's name or email to their pending lead (update_lead)."""
        operation = BusinessOperation.UPDATE_LEAD
        arguments = _without_none(
            business_id=studio_id, external_id=external_id, name=name, email=email
        )
        return _parse(await self._call(operation, arguments), LeadResult, operation)

    # --- Helpers -----------------------------------------------------------------------

    async def _call(
        self, operation: BusinessOperation, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Call the operation's approved tool.

        Raises:
            BusinessToolError: UNSUPPORTED without an approved tool, or any call failure.
        """
        tool = self._tools.get(operation)
        if tool is None:
            raise BusinessToolError(
                BusinessToolErrorKind.UNSUPPORTED, operation, request_sent=False
            )
        return await self._client.call_tool(tool, arguments)


def _without_none(**arguments: Any) -> dict[str, Any]:
    """Return the arguments that have a value; optional tool inputs are left out."""
    return {name: value for name, value in arguments.items() if value is not None}


def _parse[ModelT: BaseModel](
    result: dict[str, Any], model: type[ModelT], operation: BusinessOperation
) -> ModelT:
    """Validate a tool result against an internal model, or raise SCHEMA_MISMATCH."""
    try:
        return model.model_validate(result)
    except ValidationError:
        raise BusinessToolError(BusinessToolErrorKind.SCHEMA_MISMATCH, operation) from None


def _parse_list[ModelT: BaseModel](
    result: dict[str, Any], key: str, model: type[ModelT], operation: BusinessOperation
) -> list[ModelT]:
    """Validate the list under `key` of a tool result, or raise SCHEMA_MISMATCH."""
    items = result.get(key)
    if not isinstance(items, list):
        raise BusinessToolError(BusinessToolErrorKind.SCHEMA_MISMATCH, operation)
    return [_parse(item, model, operation) for item in items]


def _require_studio(operation: BusinessOperation, studio_id: str, *returned: str) -> None:
    """Reject a result that belongs to another studio."""
    if any(value != studio_id for value in returned):
        raise BusinessToolError(BusinessToolErrorKind.CROSS_TENANT_RESULT, operation)


def _require_customer(operation: BusinessOperation, customer_id: str, *returned: str) -> None:
    """Reject a result that belongs to another customer."""
    if any(value != customer_id for value in returned):
        raise BusinessToolError(BusinessToolErrorKind.CROSS_TENANT_RESULT, operation)
