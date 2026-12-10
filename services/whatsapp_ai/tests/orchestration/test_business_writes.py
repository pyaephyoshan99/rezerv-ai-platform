"""Recording business writes that may have happened, for write_outcome_unknown handoffs."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.support.factories import build_occurrence
from whatsapp_ai.integrations.business_tools import (
    WRITE_OPERATIONS,
    BusinessToolError,
    BusinessToolErrorKind,
)
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.orchestration.business_writes import TrackedBusinessTools, WriteTracker

pytestmark = pytest.mark.anyio

# Arguments for each write; the method has the operation's name.
WRITE_ARGUMENTS: dict[BusinessOperation, dict[str, Any]] = {
    BusinessOperation.CREATE_BOOKING: {
        "studio_id": "studio_101",
        "customer_id": "customer_123",
        "occurrence_id": "occ_1",
        "idempotency_key": "booking:1",
    },
    BusinessOperation.CANCEL_BOOKING: {
        "studio_id": "studio_101",
        "customer_id": "customer_123",
        "booking_id": "bk_1",
        "idempotency_key": "cancellation:1",
    },
    BusinessOperation.CREATE_CHECKOUT: {
        "studio_id": "studio_101",
        "customer_id": "customer_123",
        "package_id": "pkg_5",
        "idempotency_key": "checkout:1",
    },
    BusinessOperation.CREATE_LEAD: {
        "studio_id": "studio_101",
        "external_id": "wa_anon",
        "consent_at": datetime(2026, 11, 4, tzinfo=UTC),
        "interest": None,
    },
    BusinessOperation.UPDATE_LEAD: {
        "studio_id": "studio_101",
        "external_id": "wa_anon",
        "name": "Mai",
    },
}


def tracked(tools: FakeBusinessTools) -> tuple[TrackedBusinessTools, WriteTracker]:
    """Wrap `tools` with a new tracker."""
    tracker = WriteTracker()
    return TrackedBusinessTools(tools, tracker), tracker


async def call_write(tools: TrackedBusinessTools, operation: BusinessOperation) -> object:
    """Call the write for `operation` with its sample arguments."""
    return await getattr(tools, operation.value)(**WRITE_ARGUMENTS[operation])


def test_every_write_operation_has_a_test_call() -> None:
    assert set(WRITE_ARGUMENTS) == WRITE_OPERATIONS


@pytest.mark.parametrize("operation", sorted(WRITE_OPERATIONS))
async def test_a_completed_write_counts_as_possibly_done(operation: BusinessOperation) -> None:
    tools, tracker = tracked(FakeBusinessTools())

    await call_write(tools, operation)

    assert tracker.possibly_done == [operation]


@pytest.mark.parametrize("operation", sorted(WRITE_OPERATIONS))
async def test_a_write_failing_in_transit_counts_as_possibly_done(
    operation: BusinessOperation,
) -> None:
    tools, tracker = tracked(FakeBusinessTools(failing={operation}))

    with pytest.raises(BusinessToolError):
        await call_write(tools, operation)

    assert tracker.outcome_unknown


async def test_a_write_refused_by_the_tool_does_not_count() -> None:
    operation = BusinessOperation.CREATE_BOOKING
    tools, tracker = tracked(
        FakeBusinessTools(failing={operation}, failure_kind=BusinessToolErrorKind.TOOL_ERROR)
    )

    with pytest.raises(BusinessToolError):
        await call_write(tools, operation)

    assert not tracker.outcome_unknown


async def test_a_write_that_was_never_sent_does_not_count() -> None:
    class NotSent(FakeBusinessTools):
        async def create_booking(self, *args: object, **kwargs: object) -> Any:
            raise BusinessToolError(
                BusinessToolErrorKind.TRANSPORT,
                BusinessOperation.CREATE_BOOKING,
                request_sent=False,
            )

    tools, tracker = tracked(NotSent())

    with pytest.raises(BusinessToolError):
        await call_write(tools, BusinessOperation.CREATE_BOOKING)

    assert not tracker.outcome_unknown


async def test_a_write_cancelled_mid_call_counts_as_possibly_done() -> None:
    class Hangs(FakeBusinessTools):
        async def create_booking(self, *args: object, **kwargs: object) -> Any:
            await asyncio.sleep(30)

    tools, tracker = tracked(Hangs())

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await call_write(tools, BusinessOperation.CREATE_BOOKING)

    assert tracker.possibly_done == [BusinessOperation.CREATE_BOOKING]


async def test_reads_never_count() -> None:
    fake = FakeBusinessTools(occurrences=[build_occurrence("occ_1", 12)])
    tools, tracker = tracked(fake)

    await tools.check_availability("studio_101", "occ_1")
    await tools.get_credit_balance("studio_101", "customer_123")
    with pytest.raises(BusinessToolError):
        fake.failing.add(BusinessOperation.LIST_CUSTOMER_BOOKINGS)
        await tools.list_customer_bookings("studio_101", "customer_123")

    assert not tracker.outcome_unknown
    assert tools.supports(BusinessOperation.CREATE_BOOKING)
