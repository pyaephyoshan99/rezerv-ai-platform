"""One message asking several things: every question is answered in one reply."""

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_occurrence, build_price
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.llm.reply_generator import REPLY_SCHEMA
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.domain import AttentionReason, Intent, WorkflowState

pytestmark = pytest.mark.anyio


@pytest.fixture
async def harness(harness: OrchestratorHarness) -> OrchestratorHarness:
    """The harness with two classes, one of them full, and a drop-in price."""
    harness.tools.occurrences = [build_occurrence("occ_1", 20), build_occurrence("occ_2", 44)]
    harness.tools.spots_by_occurrence = {"occ_1": 3, "occ_2": 0}
    harness.tools.prices = [build_price("drop_in", "Drop-in class", "25.00")]
    return harness


async def test_several_questions_get_one_grounded_reply(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(
        classification("business_hours", "class_schedule", "class_availability")
    )
    harness.llm.replies.append({"reply": "We open at 07:00 on weekdays.", "fact_ids": ["hours_0"]})

    response = await harness.send("When do you open, which classes are on and any spots left?")

    assert response.intents == [
        Intent.BUSINESS_HOURS,
        Intent.CLASS_SCHEDULE,
        Intent.CLASS_AVAILABILITY,
    ]
    assert "We open at 07:00 on weekdays." in response.response.text
    # One classification and one reply, however many questions the message asks.
    assert harness.llm.purposes() == ["classification", "reply_generation"]
    assert harness.llm.calls[1].output_schema == REPLY_SCHEMA  # JSON only, no draft around it.
    payload = harness.llm.calls[1].payload
    assert payload["intents"] == ["business_hours", "class_schedule", "class_availability"]
    fact_texts = [fact["text"] for fact in payload["facts"]]
    assert any(text.startswith("Monday:") for text in fact_texts)
    assert any(fact["id"].startswith("class_") for fact in payload["facts"])
    assert any(text.endswith(": 3 spots left") for text in fact_texts)
    assert any(text.endswith(": full") for text in fact_texts)


async def test_unsupported_topic_is_left_out_of_a_combined_answer(
    harness: OrchestratorHarness,
) -> None:
    harness.tools.supported.discard(BusinessOperation.GET_PRICING)
    harness.llm.classifications.append(classification("business_hours", "pricing"))
    harness.llm.replies.append({"reply": "We open at 07:00 on weekdays.", "fact_ids": ["hours_0"]})

    response = await harness.send("When do you open and how much is a class?")

    assert response.attention_reason is None
    assert harness.tools.calls_to(BusinessOperation.GET_PRICING) == []
    facts = harness.llm.calls[1].payload["facts"]
    assert not any(fact["id"].startswith("price_") for fact in facts)


async def test_no_matching_class_becomes_a_fact_in_a_combined_answer(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(
        classification("business_hours", "class_schedule", class_name="Boxing")
    )
    harness.llm.replies.append({"reply": "We open at 07:00 on weekdays.", "fact_ids": ["hours_0"]})

    await harness.send("When do you open and when is boxing?")

    facts = harness.llm.calls[1].payload["facts"]
    assert {"id": "no_classes", "text": "No upcoming class matches the customer's request"} in (
        facts
    )


async def test_question_and_booking_answer_first_then_offer_the_classes(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("pricing", "book_class"))
    harness.llm.replies.append({"reply": "A drop-in class is 25.00 SGD.", "fact_ids": ["price_0"]})

    response = await harness.send("How much is a class? Also book me into yoga")

    text = response.response.text
    assert text.index("A drop-in class is 25.00 SGD.") < text.index(
        "Just reply with the number of your choice."
    )
    assert response.intents == [Intent.BOOK_CLASS, Intent.PRICING]  # The acted-on intent first.
    assert response.workflow_state is WorkflowState.AWAITING_CLASS_SELECTION


async def test_only_the_first_flow_starts(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("book_class", "cancel_class"))

    response = await harness.send("Book yoga and cancel my boxing")

    assert response.intents == [Intent.BOOK_CLASS, Intent.CANCEL_CLASS]
    assert harness.tools.calls_to(BusinessOperation.LIST_CUSTOMER_BOOKINGS) == []


async def test_flow_handoff_is_not_mixed_with_answers(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("pricing", "book_class"))

    response = await harness.send("How much is a class? Book me in", verified=False)

    assert response.workflow_state is WorkflowState.HUMAN_HANDOFF
    assert harness.llm.purposes() == ["classification"]  # No answer was generated.


async def test_any_escalating_question_sends_the_whole_message_to_staff(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("pricing", "refund_request"))

    response = await harness.send("How much is a class, and I want my money back")

    assert response.attention_reason is AttentionReason.REFUND_REQUEST
    assert response.intents == [Intent.REFUND_REQUEST, Intent.PRICING]
    assert harness.llm.purposes() == ["classification"]


async def test_single_availability_question_still_uses_fixed_text(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("class_availability"))

    response = await harness.send("Any spots left?")

    assert "Spots left: 3" in response.response.text
    assert "Fully booked" in response.response.text
    assert harness.llm.purposes() == ["classification"]


async def test_failed_extra_answer_still_offers_the_classes(harness: OrchestratorHarness) -> None:
    """The price answer is extra: a pricing failure must not turn the booking into a handoff."""
    harness.tools.failing.add(BusinessOperation.GET_PRICING)
    harness.llm.classifications.append(classification("pricing", "book_class"))

    response = await harness.send("How much is a class? Also book me into yoga")

    assert response.attention_reason is None
    assert response.workflow_state is WorkflowState.AWAITING_CLASS_SELECTION
    assert "1. Yoga Flow" in response.response.text
