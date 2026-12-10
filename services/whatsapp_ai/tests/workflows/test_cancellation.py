"""Cancelling a booking (FR-11): picking it, the backend's terms, confirming."""

from datetime import timedelta
from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import (
    build_booking,
)
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness, english
from services.whatsapp_ai.tests.workflows.helpers import facts_sent, written
from whatsapp_ai.llm.client import LLMError
from whatsapp_ai.localization.customer_copy import Copy
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.classification import LLMFailure
from whatsapp_ai.models.domain import AttentionReason, WorkflowState

pytestmark = pytest.mark.anyio


async def test_cancellation_happy_path_shows_backend_terms(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("cancel_class"))
    menu = await harness.send("Cancel my class")
    assert menu.workflow_state is WorkflowState.AWAITING_CANCELLATION_SELECTION

    summary = await harness.send("1")
    assert "Free cancellation." in summary.response.text
    assert summary.workflow_state is WorkflowState.AWAITING_CANCELLATION_CONFIRMATION

    confirmed = await harness.send("YES", message_id="wamid.cancel")
    assert confirmed.workflow_state is WorkflowState.COMPLETED
    [call] = harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING)
    assert call.arguments == {
        "booking_id": "bk_1",
        "idempotency_key": "cancellation:studio_101:whatsapp:wamid.cancel",
    }


async def test_yes_after_the_question_timed_out_shows_the_terms_again_without_cancelling(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("cancel_class"))
    await harness.send("Cancel my class")
    await harness.send("1")
    harness.now += timedelta(minutes=11)

    response = await harness.send("YES")

    assert harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING) == []
    assert english(Copy.CHECKED_AGAIN) in response.response.text
    assert "Free cancellation." in response.response.text
    assert response.workflow_state is WorkflowState.AWAITING_CANCELLATION_CONFIRMATION

    confirmed = await harness.send("YES", message_id="wamid.cancel_again")
    assert confirmed.workflow_state is WorkflowState.COMPLETED
    assert len(harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING)) == 1


async def test_no_after_the_question_timed_out_says_nothing_was_cancelled(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("cancel_class"))
    await harness.send("Cancel my class")
    await harness.send("1")
    harness.now += timedelta(minutes=11)

    response = await harness.send("NO")

    assert english(Copy.CANCELLATION_NOT_MADE) in response.response.text
    assert harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING) == []


async def test_a_picked_booking_that_can_no_longer_be_cancelled_is_explained(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("cancel_class"))
    await harness.send("Cancel my class")
    harness.tools.bookings[0] = build_booking("bk_1", 20, cancellable=False)
    harness.llm.replies.append(
        {
            "reply": "That booking can no longer be cancelled here; our team can help.",
            "fact_ids": ["not_cancellable"],
            "language": "en",
        }
    )

    response = await harness.send("1")

    # Not "no upcoming bookings you can cancel": the customer still has one (bk_2).
    assert english(Copy.NO_CANCELLABLE_BOOKINGS) not in response.response.text
    assert "can no longer be cancelled" in response.response.text
    assert harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING) == []


async def test_yes_for_a_booking_that_became_uncancellable_is_explained_not_a_failure(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("cancel_class"))
    await harness.send("Cancel my class")
    await harness.send("1")
    harness.tools.bookings[0] = build_booking("bk_1", 20, cancellable=False)
    harness.llm.replies.append(
        {
            "reply": "That booking can no longer be cancelled here; our team can help.",
            "fact_ids": ["not_cancellable"],
            "language": "en",
        }
    )

    response = await harness.send("YES")

    assert response.attention_reason is not AttentionReason.TOOL_FAILURE
    assert harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING) == []


async def test_cancellation_naming_one_booking_skips_the_list(tmp_path: Path) -> None:
    # NOW is 2026-11-03 21:30 in Singapore: +20h is 11-04 17:30, +44h is 11-05 17:30.
    tools = FakeBusinessTools(
        bookings=[
            build_booking("bk_1", 20),
            build_booking("bk_2", 44),
            build_booking("bk_3", 45, class_name="Boxing Fundamentals"),
        ]
    )
    harness = await OrchestratorHarness(tmp_path, tools=tools).start()
    harness.llm.classifications.append(
        classification("cancel_class", class_name="yoga flow", date="2026-11-05", time="17:30")
    )

    summary = await harness.send("Cancel my Yoga Flow on the 5th at 17:30")

    assert summary.workflow_state is WorkflowState.AWAITING_CANCELLATION_CONFIRMATION
    assert "Thu 5 Nov, 17:30" in summary.response.text
    assert "Free cancellation." in summary.response.text

    await harness.send("YES", message_id="wamid.cancel")
    [call] = harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING)
    assert call.arguments["booking_id"] == "bk_2"


async def test_cancellation_lists_only_matching_bookings(tmp_path: Path) -> None:
    tools = FakeBusinessTools(
        bookings=[
            build_booking("bk_1", 20),
            build_booking("bk_2", 44),
            build_booking("bk_3", 45, class_name="Boxing Fundamentals"),
        ]
    )
    harness = await OrchestratorHarness(tmp_path, tools=tools).start()
    harness.llm.classifications.append(classification("cancel_class", class_name="Yoga"))

    menu = await harness.send("Cancel my yoga class")

    assert menu.workflow_state is WorkflowState.AWAITING_CANCELLATION_SELECTION
    assert "2. Yoga Flow" in menu.response.text
    assert "Boxing" not in menu.response.text


async def test_cancellation_lists_every_booking_when_nothing_matches(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("cancel_class", class_name="Pilates"))
    harness.llm.replies.append(written("I can't find a Pilates booking.", "no_match"))

    menu = await harness.send("Cancel my pilates class")

    assert menu.workflow_state is WorkflowState.AWAITING_CANCELLATION_SELECTION
    assert "1. Yoga Flow" in menu.response.text
    assert "2. Yoga Flow" in menu.response.text


async def test_cancellation_naming_no_booking_says_so(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("cancel_class", class_name="Pilates"))
    harness.llm.replies.append(
        written("I can't find a Pilates booking. Which one should I cancel?", "no_match")
    )

    menu = await harness.send("Cancel my pilates class")

    assert "I can't find a Pilates booking. Which one should I cancel?" in menu.response.text
    assert "1. Yoga Flow" in menu.response.text
    assert menu.workflow_state is WorkflowState.AWAITING_CANCELLATION_SELECTION


async def test_cancellation_no_match_uses_the_fixed_heading_when_the_llm_fails(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("cancel_class", class_name="Pilates"))
    harness.llm.replies.append(LLMError(LLMFailure.TIMEOUT))

    menu = await harness.send("Cancel my pilates class")

    assert english(Copy.SELECT_BOOKING_TO_CANCEL) in menu.response.text
    assert "1. Yoga Flow" in menu.response.text


async def test_matches_that_cannot_be_cancelled_are_not_called_no_match(tmp_path: Path) -> None:
    tools = FakeBusinessTools(
        bookings=[
            build_booking("bk_1", 20, cancellable=False),
            build_booking("bk_2", 44, cancellable=False),
            build_booking("bk_3", 45, class_name="Boxing Fundamentals"),
        ]
    )
    harness = await OrchestratorHarness(tmp_path, tools=tools).start()
    harness.llm.classifications.append(classification("cancel_class", class_name="Yoga"))
    harness.llm.replies.append(
        written("Those yoga bookings can't be cancelled here.", "not_cancellable")
    )

    menu = await harness.send("Cancel my yoga class")

    facts = facts_sent(harness)
    assert "no_match" not in facts
    assert facts["not_cancellable"].startswith("The bookings that match")
    assert "1. Boxing Fundamentals" in menu.response.text


async def test_cancellation_of_a_booking_past_its_deadline_says_so(tmp_path: Path) -> None:
    tools = FakeBusinessTools(
        bookings=[
            build_booking("bk_1", 20, cancellable=False),
            build_booking("bk_2", 45, class_name="Boxing Fundamentals"),
        ]
    )
    harness = await OrchestratorHarness(tmp_path, tools=tools).start()
    harness.llm.classifications.append(classification("cancel_class", class_name="Yoga Flow"))
    harness.llm.replies.append(
        written("Your Yoga Flow booking can't be cancelled here anymore.", "not_cancellable")
    )

    response = await harness.send("Cancel my yoga flow")

    assert "can't be cancelled here anymore" in response.response.text
    assert "Yoga Flow · Wed 4 Nov, 17:30" in facts_sent(harness)["booking"]
    assert response.workflow_state is WorkflowState.IDLE
    assert harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING) == []


async def test_not_cancellable_booking_goes_to_staff_when_the_llm_fails(tmp_path: Path) -> None:
    tools = FakeBusinessTools(bookings=[build_booking("bk_1", 20, cancellable=False)])
    harness = await OrchestratorHarness(tmp_path, tools=tools).start()
    harness.llm.classifications.append(classification("cancel_class", class_name="Yoga Flow"))
    harness.llm.replies.append(LLMError(LLMFailure.TIMEOUT))

    response = await harness.send("Cancel my yoga flow")

    assert response.attention_reason is AttentionReason.UNSUPPORTED_REQUEST


async def test_cancellation_without_backend_terms_hands_off(tmp_path: Path) -> None:
    tools = FakeBusinessTools(bookings=[build_booking("bk_1", 20, terms=None)])
    harness = await OrchestratorHarness(tmp_path, tools=tools).start()
    harness.llm.classifications.append(classification("cancel_class"))
    await harness.send("Cancel my class")

    response = await harness.send("1")

    assert response.attention_reason is AttentionReason.UNSUPPORTED_REQUEST


async def test_cancellation_no_keeps_booking(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("cancel_class"))
    await harness.send("Cancel my class")
    await harness.send("1")

    response = await harness.send("NO")

    assert "your booking stays as it is" in response.response.text
    assert harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING) == []


async def test_unconfirmed_cancellation_hands_off(harness: OrchestratorHarness) -> None:
    harness.tools.cancellation_status = "pending"
    harness.llm.classifications.append(classification("cancel_class"))
    await harness.send("Cancel my class")
    await harness.send("1")

    response = await harness.send("YES")

    assert response.attention_reason is AttentionReason.TOOL_FAILURE


async def test_booking_gone_before_confirmation_hands_off(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("cancel_class"))
    await harness.send("Cancel my class")
    await harness.send("1")
    harness.tools.bookings = []

    response = await harness.send("YES")

    assert response.attention_reason is AttentionReason.TOOL_FAILURE
    assert harness.tools.calls_to(BusinessOperation.CANCEL_BOOKING) == []
