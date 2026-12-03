"""Classification, escalation rules and customer verification."""

from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_policy
from services.whatsapp_ai.tests.support.orchestrator_harness import (
    OrchestratorHarness,
    english,
)
from whatsapp_ai.llm.client import LLMError
from whatsapp_ai.localization.customer_copy import Copy
from whatsapp_ai.models.classification import LLMFailure
from whatsapp_ai.models.domain import AttentionReason, Intent, WorkflowState

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("intent", "reason"),
    [
        ("human_request", AttentionReason.HUMAN_REQUESTED),
        ("complaint", AttentionReason.COMPLAINT),
        ("refund_request", AttentionReason.REFUND_REQUEST),
        ("medical_question", AttentionReason.MEDICAL_QUESTION),
        ("unknown", AttentionReason.UNSUPPORTED_REQUEST),
        ("made_up_intent", AttentionReason.UNSUPPORTED_REQUEST),
    ],
)
async def test_escalating_intents(harness: OrchestratorHarness, intent: str, reason) -> None:
    harness.llm.classifications.append(classification(intent))

    response = await harness.send("some text")

    assert response.attention_reason is reason
    assert response.workflow_state is WorkflowState.HUMAN_HANDOFF


async def test_negative_sentiment_escalates(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("business_hours", sentiment="negative"))

    response = await harness.send("Why are you never open?!")

    assert response.attention_reason is AttentionReason.NEGATIVE_SENTIMENT


async def test_positive_sentiment_does_not_escalate(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("greeting", sentiment="positive"))

    response = await harness.send("Hi, love the studio!")

    assert response.attention_reason is None


@pytest.mark.parametrize("failure", list(LLMFailure))
async def test_classifier_failure_hands_off_with_tool_failure(
    harness: OrchestratorHarness, failure: LLMFailure
) -> None:
    harness.llm.classifications.append(LLMError(failure))

    response = await harness.send("hello")

    assert response.attention_reason is AttentionReason.TOOL_FAILURE


async def test_extra_model_fields_grant_no_authority(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(
        classification("greeting", grant_refund=True, approved_by="system")
    )

    response = await harness.send("hello")

    assert response.intents == [Intent.GREETING]
    assert response.attention_reason is None


async def test_script_overrules_model_language(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("greeting", language="ja"))

    response = await harness.send("สวัสดี")

    assert response.language == "th"


async def test_unverified_sender_private_action_is_lead_pending(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("book_class"))

    response = await harness.send("Book me in", verified=False)

    assert response.attention_reason is AttentionReason.LEAD_PENDING
    assert harness.tools.calls == []


async def test_unverified_sender_gets_public_faq_only_when_allowed(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(
        tmp_path, policy=build_policy(public_faq_for_unverified=True)
    ).start()
    harness.llm.classifications.append(classification("faq"))
    harness.llm.replies.append({"reply": "Towels are free.", "fact_ids": ["faq_towels"]})

    response = await harness.send("Do you have towels?", verified=False)

    assert response.attention_reason is None


async def test_unverified_sender_faq_is_lead_pending_by_default(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("faq"))

    response = await harness.send("Do you have towels?", verified=False)

    assert response.attention_reason is AttentionReason.LEAD_PENDING


async def test_thanks_gets_a_fixed_reply_and_no_staff(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("thank_you", sentiment="positive"))

    response = await harness.send("thanks!")

    assert english(Copy.THANK_YOU) in response.response.text
    assert response.attention_reason is None
    assert response.workflow_state is not WorkflowState.HUMAN_HANDOFF
    assert harness.llm.purposes() == ["classification"]  # Fixed text, no reply call.


async def test_thanks_with_a_question_answers_the_question(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("thank_you", "business_hours"))
    harness.llm.replies.append(
        {"reply": "We close at 21:00 today.", "fact_ids": ["hours_0"], "language": "en"}
    )

    response = await harness.send("thanks! what time do you close today?")

    assert english(Copy.THANK_YOU) not in response.response.text
    assert response.intents == [Intent.BUSINESS_HOURS]
