"""STAFF and MENU commands and numbered menu replies."""

from datetime import timedelta

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.orchestrator_harness import (
    CHOICE_NOT_UNDERSTOOD,
    CHOICES_EXPIRED,
    HANDOFF,
    HANDOFF_WAITING,
    OrchestratorHarness,
    numbered_lines,
)
from whatsapp_ai.models.domain import AttentionReason, Intent, WorkflowState

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("text", ["STAFF", "staff", " Staff! ", "ＳＴＡＦＦ"])
async def test_staff_command_hands_off_without_model(
    harness: OrchestratorHarness, text: str
) -> None:
    response = await harness.send(text)

    assert response.attention_reason is AttentionReason.HUMAN_REQUESTED
    assert response.requires_human and response.needs_attention
    assert response.workflow_state is WorkflowState.HUMAN_HANDOFF
    assert HANDOFF in response.response.text
    assert harness.llm.calls == []


async def test_phrase_containing_staff_is_not_a_command(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("faq"))
    harness.llm.replies.append({"reply": "Towels are free.", "fact_ids": ["faq_towels"]})

    response = await harness.send("Do your staff provide towels?")

    assert response.attention_reason is None
    assert harness.llm.purposes() == ["classification", "reply_generation"]


async def test_menu_lists_permitted_options_and_staff_last(harness: OrchestratorHarness) -> None:
    response = await harness.send("MENU")
    text = response.response.text

    assert response.workflow_state is WorkflowState.AWAITING_MENU_SELECTION
    assert response.intents == []  # The menu answers no intent.
    assert "1. Class schedule" in text
    assert numbered_lines(text)[-1].endswith("Speak to our team")
    assert harness.llm.calls == []


async def test_menu_hides_writes_for_unverified_customers(harness: OrchestratorHarness) -> None:
    response = await harness.send("MENU", verified=False)

    assert "Book a class" not in response.response.text
    assert "Speak to our team" in response.response.text


@pytest.mark.parametrize("number_text", ["7", "๗", "７"])
async def test_localized_digits_select_menu_options(
    harness: OrchestratorHarness, number_text: str
) -> None:
    await harness.send("MENU")  # 7 = Opening hours.
    harness.llm.replies.append({"reply": "We open at 07:00.", "fact_ids": ["hours_0"]})

    response = await harness.send(number_text)

    assert response.intents == [Intent.BUSINESS_HOURS]
    assert "We open at 07:00." in response.response.text
    assert harness.llm.purposes() == ["reply_generation"]  # No classification call.


async def test_out_of_range_number_keeps_menu_pending(harness: OrchestratorHarness) -> None:
    await harness.send("MENU")

    response = await harness.send("42")

    assert CHOICE_NOT_UNDERSTOOD in response.response.text
    assert response.workflow_state is WorkflowState.AWAITING_MENU_SELECTION


async def test_number_without_pending_choice_says_the_list_expired(
    harness: OrchestratorHarness,
) -> None:
    response = await harness.send("2")

    assert CHOICES_EXPIRED in response.response.text
    assert harness.llm.calls == []


# "1" is the handoff's own "Back to assistant" button (test_back_to_assistant.py).
@pytest.mark.parametrize("text", ["2", "No"])
async def test_old_button_after_handoff_says_the_team_has_the_message(
    harness: OrchestratorHarness, text: str
) -> None:
    await harness.send("STAFF")

    response = await harness.send(text)

    assert HANDOFF_WAITING in response.response.text
    assert response.attention_reason is None
    assert response.workflow_state is WorkflowState.HUMAN_HANDOFF
    assert harness.llm.calls == []


async def test_free_text_after_handoff_is_answered_as_usual(
    harness: OrchestratorHarness,
) -> None:
    await harness.send("STAFF")
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("hello again")

    assert response.intents == [Intent.GREETING]


async def test_expired_menu_number_gets_fixed_text(harness: OrchestratorHarness) -> None:
    await harness.send("MENU")
    harness.now += timedelta(minutes=16)

    response = await harness.send("1")

    assert "expired" in response.response.text
    assert response.workflow_state is WorkflowState.IDLE


async def test_free_text_closes_pending_menu(harness: OrchestratorHarness) -> None:
    await harness.send("MENU")
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("hello there")

    assert response.intents == [Intent.GREETING]
    assert response.workflow_state is WorkflowState.IDLE


async def test_menu_staff_option_hands_off(harness: OrchestratorHarness) -> None:
    menu = await harness.send("MENU")
    staff_number = numbered_lines(menu.response.text)[-1].split(".")[0]

    response = await harness.send(staff_number)

    assert response.attention_reason is AttentionReason.HUMAN_REQUESTED
