""" "Which classes did I book?" answered from the backend."""

from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import (
    build_booking,
)
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness, english
from services.whatsapp_ai.tests.workflows.helpers import facts_sent, written
from whatsapp_ai.localization.customer_copy import Copy
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.domain import AttentionReason

pytestmark = pytest.mark.anyio


async def test_my_bookings_lists_every_upcoming_booking(harness: OrchestratorHarness) -> None:
    harness.tools.bookings = [
        build_booking("bk_late", 50, class_name="Boxing Fundamentals"),
        build_booking("bk_soon", 1, class_name="Morning Yoga", cancellable=False),
        build_booking("bk_past", -5, class_name="Old Class"),
    ]
    harness.llm.classifications.append(classification("my_bookings"))

    response = await harness.send("which classes did i book?")
    text = response.response.text

    assert "Here are your upcoming bookings:" in text
    # Earliest first, including one that can no longer be cancelled; past ones left out.
    assert text.index("Morning Yoga") < text.index("Boxing Fundamentals")
    assert "Old Class" not in text
    assert response.attention_reason is None
    assert harness.llm.purposes() == ["classification"]  # Fixed text, no reply call.


async def test_my_bookings_says_when_there_are_none(harness: OrchestratorHarness) -> None:
    harness.tools.bookings = []
    harness.llm.classifications.append(classification("my_bookings"))

    response = await harness.send("when is my next class?")

    assert english(Copy.NO_UPCOMING_BOOKINGS) in response.response.text


async def test_my_bookings_are_never_shown_to_an_unverified_sender(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(tmp_path, tools=FakeBusinessTools()).start()
    harness.llm.classifications.append(classification("my_bookings"))

    response = await harness.send("which classes did i book?", verified=False)

    assert response.attention_reason is AttentionReason.LEAD_PENDING
    assert harness.tools.calls_to(BusinessOperation.LIST_CUSTOMER_BOOKINGS) == []


async def test_my_bookings_join_a_combined_answer(harness: OrchestratorHarness) -> None:
    harness.tools.credits = 7
    harness.tools.bookings = [build_booking("bk_1", 20, class_name="Morning Yoga")]
    harness.llm.classifications.append(classification("my_bookings", "credit_balance"))
    harness.llm.replies.append(written("You're booked for Morning Yoga.", "booking_0"))

    await harness.send("What did I book and how many credits do I have?")

    facts = facts_sent(harness)
    assert facts["booking_0"].startswith("The customer is booked for: Morning Yoga")
    assert facts["credits"] == "The customer has 7 class credits."
