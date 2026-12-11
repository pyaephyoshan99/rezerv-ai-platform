"""Tappable choices: numbered options and YES/NO as WhatsApp lists and buttons."""

from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import (
    NOW,
    build_occurrence,
    build_policy,
    build_request_payload,
)
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.localization.customer_copy import Copy
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.decisions import Decision, DecisionKind
from whatsapp_ai.models.domain import ConversationState, Language, WorkflowState
from whatsapp_ai.models.requests import IncomingMessageRequest
from whatsapp_ai.models.responses import ResponseContent
from whatsapp_ai.orchestration.formatting import (
    LIST_ROW_DESCRIPTION_LIMIT,
    LIST_ROW_TITLE_LIMIT,
    list_choices,
    yes_no_choices,
)
from whatsapp_ai.orchestration.response_builder import INTERACTIVE_TEXT_LIMIT, build_response

pytestmark = pytest.mark.anyio


@pytest.fixture
async def harness(tmp_path: Path) -> OrchestratorHarness:
    """The harness with two classes to book."""
    tools = FakeBusinessTools(
        occurrences=[build_occurrence("occ_1", 12), build_occurrence("occ_2", 36)]
    )
    return await OrchestratorHarness(tmp_path, tools=tools).start()


async def class_list(harness: OrchestratorHarness):
    """Start a booking and return the class list reply."""
    harness.llm.classifications.append(classification("book_class"))
    return await harness.send("I want to book yoga")


# --- In conversations -----------------------------------------------------------------


async def test_the_menu_comes_with_a_list_of_its_options(harness: OrchestratorHarness) -> None:
    response = await harness.send("MENU")
    choices = response.response.choices

    assert choices is not None
    assert choices.style == "list"
    assert choices.button_label == "See options"
    assert [option.id for option in choices.options] == [
        str(number) for number in range(1, len(choices.options) + 1)
    ]
    # The numbered text stays, for channels that cannot show the list.
    assert "1. " in response.response.text
    # The text sent with the list has no numbers and no "reply with a number".
    assert "1. " not in choices.text
    assert "Just reply with the number" not in choices.text
    assert "What would you like to do today?" in choices.text


async def test_a_class_list_shows_the_class_as_title_and_the_rest_as_description(
    harness: OrchestratorHarness,
) -> None:
    response = await class_list(harness)
    first = response.response.choices.options[0]

    assert response.workflow_state is WorkflowState.AWAITING_CLASS_SELECTION
    assert (first.id, first.title) == ("1", "Yoga Flow")
    assert first.description == "Wed 4 Nov, 09:30 · Main Studio"


async def test_the_booking_question_comes_with_yes_and_no_buttons(
    harness: OrchestratorHarness,
) -> None:
    await class_list(harness)

    response = await harness.send("1")
    choices = response.response.choices

    assert choices.style == "buttons"
    assert [(option.id, option.title) for option in choices.options] == [("1", "Yes"), ("2", "No")]
    # With buttons, the question does not tell the customer to type YES or NO.
    assert "Shall I book it for you?" in choices.text
    assert "Reply YES" not in choices.text
    assert "Reply YES" in response.response.text  # The plain-text fallback still does.


async def test_tapping_yes_sends_1_and_books(harness: OrchestratorHarness) -> None:
    await class_list(harness)
    await harness.send("1")

    response = await harness.send("1")  # What the gateway forwards for the Yes button.

    assert response.workflow_state is WorkflowState.COMPLETED
    assert len(harness.tools.calls_to(BusinessOperation.CREATE_BOOKING)) == 1


async def test_a_handoff_staff_must_handle_offers_no_choices(
    harness: OrchestratorHarness,
) -> None:
    # A handoff the customer may leave offers only "Back to assistant" (test_back_to_assistant).
    harness.llm.classifications.append(classification("complaint"))

    response = await harness.send("I want to complain")

    assert response.response.choices is None


async def test_an_answer_without_options_offers_no_choices(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("hi")

    assert response.response.choices is None


# --- Building the choices -------------------------------------------------------------


def test_long_parts_are_cut_to_whatsapps_limits() -> None:
    label = f"{'Very Long Class Name ' * 3}· {'Somewhere far away ' * 6}"

    [option] = list_choices("Pick one", [label], Copy.SEE_OPTIONS_BUTTON, Language.ENGLISH).options

    assert len(option.title) <= LIST_ROW_TITLE_LIMIT
    assert option.title.endswith("…")
    assert len(option.description) <= LIST_ROW_DESCRIPTION_LIMIT


def test_a_cut_label_without_parts_keeps_its_full_text_in_the_description() -> None:
    label = "An unusually long menu option label"

    [option] = list_choices("Pick one", [label], Copy.SEE_OPTIONS_BUTTON, Language.ENGLISH).options

    assert option.description == label


def test_buttons_are_in_the_customers_language() -> None:
    choices = yes_no_choices("ok?", Language.THAI)

    assert [option.title for option in choices.options] == ["ใช่", "ไม่"]
    assert (
        list_choices("ok?", ["x"], Copy.SEE_CLASSES_BUTTON, Language.THAI).button_label == "ดูคลาส"
    )


def reply_with_choices(body: str) -> Decision:
    """A reply decision whose body offers the YES/NO buttons."""
    return Decision(
        kind=DecisionKind.REPLY,
        intents=(),
        language=Language.ENGLISH,
        next_state=ConversationState(),
        body=body,
        choices=yes_no_choices(body, Language.ENGLISH),
    )


@pytest.mark.parametrize(
    ("body_length", "has_choices"), [(100, True), (INTERACTIVE_TEXT_LIMIT + 1, False)]
)
def test_choices_are_dropped_when_the_text_is_too_long_for_an_interactive_message(
    body_length: int, has_choices: bool
) -> None:
    request = IncomingMessageRequest.model_validate(build_request_payload())

    response, _state = build_response(
        reply_with_choices("x" * body_length), request, build_policy(), NOW, timedelta(hours=24)
    )

    assert (response.response.choices is not None) is has_choices


# --- The response contract ------------------------------------------------------------


def test_no_action_cannot_carry_choices() -> None:
    choices = {"style": "buttons", "options": [{"id": "1", "title": "Yes"}]}

    with pytest.raises(ValidationError):
        ResponseContent(type="no_action", text=None, choices=choices)


def test_at_most_ten_options() -> None:
    options = [{"id": str(number), "title": "x"} for number in range(11)]

    with pytest.raises(ValidationError):
        ResponseContent(type="text", text="pick", choices={"style": "list", "options": options})


def test_text_put_before_a_reply_also_goes_before_its_choices() -> None:
    decision = reply_with_choices("Shall I book it?").with_text_before("A class is 25 SGD.")

    assert decision.body == "A class is 25 SGD.\n\nShall I book it?"
    assert decision.choices.text == "A class is 25 SGD.\n\nShall I book it?"
