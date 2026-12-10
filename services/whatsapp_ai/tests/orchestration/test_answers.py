"""Grounded answers from studio policy and business tools."""

from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_occurrence, build_policy, build_price
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.domain import AttentionReason, Intent

pytestmark = pytest.mark.anyio


async def test_business_hours_answer_is_grounded(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("business_hours"))
    harness.llm.replies.append(
        {"reply": "On Saturday we are open 08:00-18:00.", "fact_ids": ["hours_5"]}
    )

    response = await harness.send("And on Saturday?")

    assert response.intents == [Intent.BUSINESS_HOURS]
    assert "On Saturday we are open 08:00-18:00." in response.response.text
    facts = harness.llm.calls[1].payload["facts"]
    assert {"id": "hours_5", "text": "Saturday: 08:00-18:00"} in facts


async def test_studio_policy_answers_work_without_business_tools(tmp_path: Path) -> None:
    harness = OrchestratorHarness(tmp_path, business_tools_configured=False)
    harness.llm.classifications.append(classification("business_hours"))
    harness.llm.replies.append(
        {"reply": "On Saturday we are open 08:00-18:00.", "fact_ids": ["hours_5"]}
    )

    response = await harness.send("And on Saturday?")

    assert response.attention_reason is None
    assert "On Saturday we are open 08:00-18:00." in response.response.text


async def test_ungrounded_reply_falls_back_to_handoff(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("business_hours"))
    harness.llm.replies.append({"reply": "We open at 05:00 daily.", "fact_ids": ["hours_0"]})

    response = await harness.send("When do you open?")

    assert response.attention_reason is AttentionReason.TOOL_FAILURE
    assert "05:00" not in response.response.text


async def test_are_you_a_person_alone_is_answered_from_the_identity_fact(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("faq"))
    harness.llm.replies.append(
        {
            "reply": "I'm the studio's automated assistant.",
            "fact_ids": ["assistant_identity"],
            "language": "en",
        }
    )

    response = await harness.send("are you a real person?")

    assert response.attention_reason is None
    assert "I'm the studio's automated assistant." in response.response.text
    facts = harness.llm.calls[1].payload["facts"]
    assert {
        "id": "assistant_identity",
        "text": "The customer is chatting with Test Studio's automated assistant, not a person.",
    } in facts


async def test_reply_citing_no_facts_hands_off_as_unsupported_request(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("faq"))
    harness.llm.replies.append(
        {"reply": "I'm not sure about that one.", "fact_ids": [], "language": "en"}
    )

    response = await harness.send("do you have parking for buses?")

    assert response.attention_reason is AttentionReason.UNSUPPORTED_REQUEST
    assert "I'm not sure" not in response.response.text


async def test_missing_studio_information_hands_off(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(tmp_path, policy=build_policy(locations=[])).start()
    harness.llm.classifications.append(classification("location"))

    response = await harness.send("Where are you?")

    assert response.attention_reason is AttentionReason.UNSUPPORTED_REQUEST
    assert harness.llm.purposes() == ["classification"]


async def test_unavailable_business_operation_hands_off(harness: OrchestratorHarness) -> None:
    harness.tools.supported.discard(BusinessOperation.GET_PRICING)
    harness.llm.classifications.append(classification("pricing"))

    response = await harness.send("How much is a class?")

    assert response.attention_reason is AttentionReason.UNSUPPORTED_REQUEST


async def test_pricing_answer_uses_real_prices(harness: OrchestratorHarness) -> None:
    harness.tools.prices = [build_price("drop_in", "Drop-in class", "25.00")]
    harness.llm.classifications.append(classification("pricing"))
    harness.llm.replies.append({"reply": "A drop-in class is SGD 25.", "fact_ids": ["price_0"]})

    response = await harness.send("How much is a class?")

    assert "SGD 25" in response.response.text


async def test_business_tool_failure_hands_off(harness: OrchestratorHarness) -> None:
    harness.tools.failing.add(BusinessOperation.GET_PRICING)
    harness.llm.classifications.append(classification("pricing"))

    response = await harness.send("How much is a class?")

    assert response.attention_reason is AttentionReason.TOOL_FAILURE


async def test_schedule_never_shows_past_occurrences(harness: OrchestratorHarness) -> None:
    harness.tools.occurrences = [build_occurrence("past", -2), build_occurrence("future", 12)]
    harness.llm.classifications.append(classification("class_schedule"))
    harness.llm.replies.append({"reply": "Yoga Flow is on.", "fact_ids": ["class_0"]})

    await harness.send("What classes are on?")

    facts = [
        fact
        for fact in harness.llm.calls[1].payload["facts"]
        if fact["id"] not in ("assistant_identity", "today")
    ]
    assert len(facts) == 1
    assert "2026-11-04" in facts[0]["text"]


async def test_unusable_requested_date_suggests_upcoming_classes(
    harness: OrchestratorHarness,
) -> None:
    harness.tools.occurrences = [build_occurrence("occ_1", 12)]
    harness.llm.classifications.append(classification("class_schedule", date="2020-01-01"))

    harness.llm.replies.append(
        {"reply": "Nothing on that date. Coming up:", "fact_ids": ["no_match"], "language": "en"}
    )

    response = await harness.send("Classes on 1 Jan 2020?")

    assert "Nothing on that date. Coming up:" in response.response.text
    assert "Yoga Flow · Wed 4 Nov" in response.response.text


async def test_every_written_reply_is_told_today_and_tomorrow(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("business_hours"))
    harness.llm.replies.append({"reply": "Saturday 08:00-18:00.", "fact_ids": ["hours_5"]})

    await harness.send("when do you open on saturday?")

    facts = harness.llm.calls[1].payload["facts"]
    assert {
        "id": "today",
        "text": "Today at the studio is Tuesday 2026-11-03; tomorrow is Wednesday 2026-11-04.",
    } in facts
