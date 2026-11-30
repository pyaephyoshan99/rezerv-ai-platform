"""The new lead flow for unknown numbers: pick a class, consent, name, email (D-16)."""

from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_occurrence, build_policy
from services.whatsapp_ai.tests.support.orchestrator_harness import (
    ALL_WRITES_ENABLED,
    HANDOFF,
    OrchestratorHarness,
    english,
    numbered_lines,
)
from whatsapp_ai.localization.customer_copy import Copy
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.domain import AttentionReason, WorkflowState
from whatsapp_ai.models.studio import AllowedAction, Audience
from whatsapp_ai.orchestration.turn_context import FeatureFlags

pytestmark = pytest.mark.anyio

LEADS_ON = FeatureFlags(
    booking_writes=True, cancellation_writes=True, credit_checkout=True, lead_capture=True
)
PRIVACY_URL = "https://test.example.com/privacy"
CONSENT = english(Copy.LEAD_CONSENT, studio="Test Studio")
ASK_NAME = english(Copy.LEAD_ASK_NAME)
ASK_EMAIL = english(Copy.LEAD_ASK_EMAIL)
LEAD_SAVED = english(Copy.LEAD_SAVED)
NAME = "Mya Thida"
EMAIL = "mya@example.com"
LEAD_WRITES = (BusinessOperation.CREATE_LEAD, BusinessOperation.UPDATE_LEAD)


def one_class(**fields: object) -> FakeBusinessTools:
    """Business tools whose schedule has one Yoga Flow class tomorrow."""
    return FakeBusinessTools(occurrences=[build_occurrence("occ_yoga", 24)], **fields)


async def started(
    tmp_path: Path, policy: dict[str, object] | None = None, **harness_options: object
) -> OrchestratorHarness:
    """A started harness with lead capture on, for a studio that answers everyone."""
    settings = {"audience": Audience.EVERYONE, "privacy_url": PRIVACY_URL, **(policy or {})}
    options = {"flags": LEADS_ON, "tools": one_class(), **harness_options}
    return await OrchestratorHarness(tmp_path, policy=build_policy(**settings), **options).start()


async def ask_to_book(harness: OrchestratorHarness):
    """Send an unknown sender's booking request; the one class goes straight to consent."""
    harness.llm.classifications.append(classification("book_class"))
    return await harness.send("Can I book a class?", verified=False)


def calls(harness: OrchestratorHarness, operation: BusinessOperation) -> list[dict[str, object]]:
    """The arguments of every call to one operation."""
    return [call.arguments for call in harness.tools.calls_to(operation)]


def lead_writes(harness: OrchestratorHarness) -> list[BusinessOperation]:
    """Every create_lead and update_lead call, in order."""
    return [call.operation for call in harness.tools.calls if call.operation in LEAD_WRITES]


async def test_an_unknown_sender_who_wants_to_book_sees_the_class_then_the_consent_question(
    tmp_path: Path,
) -> None:
    harness = await started(tmp_path)

    response = await ask_to_book(harness)

    text = response.response.text or ""
    assert text.index("Yoga Flow") < text.index(CONSENT)
    assert f"Privacy: {PRIVACY_URL}" in text
    assert response.workflow_state is WorkflowState.AWAITING_LEAD_CONSENT
    assert response.attention_reason is None
    assert response.response.choices is not None
    assert [option.title for option in response.response.choices.options] == ["Yes", "No"]
    assert lead_writes(harness) == []
    assert calls(harness, BusinessOperation.CHECK_BOOKING_ELIGIBILITY) == []


async def test_an_unknown_sender_picks_from_several_classes_first(tmp_path: Path) -> None:
    classes = [build_occurrence("occ_yoga", 24), build_occurrence("occ_spin", 26, name="Spin")]
    harness = await started(tmp_path, tools=FakeBusinessTools(occurrences=classes))
    listed = await ask_to_book(harness)

    picked = await harness.send("2", verified=False)

    assert len(numbered_lines(listed.response.text or "")) == 2
    assert listed.workflow_state is WorkflowState.AWAITING_CLASS_SELECTION
    assert "Spin" in (picked.response.text or "")
    assert CONSENT in (picked.response.text or "")
    assert picked.workflow_state is WorkflowState.AWAITING_LEAD_CONSENT


async def test_the_picked_class_becomes_the_leads_interest(tmp_path: Path) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)

    await harness.send("YES", verified=False)

    [created] = calls(harness, BusinessOperation.CREATE_LEAD)
    assert str(created["interest"]).startswith("book_class: Yoga Flow · ")
    assert len(str(created["interest"])) <= 100


async def test_a_request_without_a_class_keeps_the_intent_as_interest(tmp_path: Path) -> None:
    harness = await started(tmp_path)
    harness.llm.classifications.append(classification("buy_credits"))
    asked = await harness.send("I want to buy credits", verified=False)

    await harness.send("YES", verified=False)

    assert asked.workflow_state is WorkflowState.AWAITING_LEAD_CONSENT
    assert calls(harness, BusinessOperation.CREATE_LEAD)[0]["interest"] == "buy_credits"


@pytest.mark.parametrize(
    ("intent", "text"),
    [("credit_balance", "How many credits do I have?"), ("cancel_class", "Cancel my booking")],
)
async def test_a_question_about_an_existing_account_goes_straight_to_staff(
    tmp_path: Path, intent: str, text: str
) -> None:
    harness = await started(tmp_path)
    harness.llm.classifications.append(classification(intent))

    response = await harness.send(text, verified=False)

    assert response.attention_reason is AttentionReason.LEAD_PENDING
    assert response.workflow_state is WorkflowState.HUMAN_HANDOFF
    assert harness.tools.calls == []


async def test_the_menu_offers_booking_to_an_unknown_sender(tmp_path: Path) -> None:
    harness = await started(tmp_path)

    response = await harness.send("MENU", verified=False)

    assert english(Copy.MENU_BOOK_CLASS) in (response.response.text or "")


async def test_without_public_information_the_sender_is_asked_without_seeing_classes(
    tmp_path: Path,
) -> None:
    harness = await started(tmp_path, policy={"audience": None, "public_faq_for_unverified": False})

    response = await ask_to_book(harness)

    assert CONSENT in (response.response.text or "")
    assert "Yoga Flow" not in (response.response.text or "")
    assert harness.tools.calls == []


async def test_the_whole_flow_saves_consent_name_and_email_then_hands_off(tmp_path: Path) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)

    asked_name = await harness.send("YES", verified=False)
    asked_email = await harness.send(NAME, verified=False)
    done = await harness.send(EMAIL, verified=False)

    [created] = calls(harness, BusinessOperation.CREATE_LEAD)
    assert created["studio_id"] == "studio_101"
    assert created["external_id"] == "wa_anon"
    assert created["consent_at"] == harness.now
    assert calls(harness, BusinessOperation.UPDATE_LEAD) == [
        {"studio_id": "studio_101", "external_id": "wa_anon", "name": NAME, "email": None},
        {"studio_id": "studio_101", "external_id": "wa_anon", "name": None, "email": EMAIL},
    ]
    assert ASK_NAME in (asked_name.response.text or "")
    assert asked_name.workflow_state is WorkflowState.AWAITING_LEAD_NAME
    assert ASK_EMAIL in (asked_email.response.text or "")
    assert asked_email.workflow_state is WorkflowState.AWAITING_LEAD_EMAIL
    assert done.attention_reason is AttentionReason.LEAD_PENDING
    assert done.workflow_state is WorkflowState.HUMAN_HANDOFF
    assert LEAD_SAVED in (done.response.text or "")


async def test_the_name_and_email_are_never_stored_or_repeated(tmp_path: Path) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)
    responses = [await harness.send(text, verified=False) for text in ("YES", NAME, EMAIL)]

    request = harness.build_request("anything", verified=False)
    stored = await harness.store.load_state(request.conversation_key, harness.now)

    assert stored is not None
    saved = stored.state.model_dump_json()
    assert NAME not in saved
    assert EMAIL not in saved
    assert stored.state.lead_capture_done
    for response in responses:
        assert NAME not in response.model_dump_json()
        assert EMAIL not in response.model_dump_json()


@pytest.mark.parametrize("answer", ["SKIP", "skip", "No"])
async def test_the_email_can_be_skipped(tmp_path: Path, answer: str) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)
    await harness.send("YES", verified=False)
    await harness.send(NAME, verified=False)

    done = await harness.send(answer, verified=False)

    assert [call["email"] for call in calls(harness, BusinessOperation.UPDATE_LEAD)] == [None]
    assert done.attention_reason is AttentionReason.LEAD_PENDING
    assert LEAD_SAVED in (done.response.text or "")


@pytest.mark.parametrize("answer", ["What time do you open?", "12345", "me@example.com"])
async def test_an_answer_that_is_not_a_name_is_asked_again(tmp_path: Path, answer: str) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)
    await harness.send("YES", verified=False)

    response = await harness.send(answer, verified=False)

    assert english(Copy.LEAD_NAME_INVALID) in (response.response.text or "")
    assert response.workflow_state is WorkflowState.AWAITING_LEAD_NAME
    assert calls(harness, BusinessOperation.UPDATE_LEAD) == []


async def test_an_answer_that_is_not_an_email_is_asked_again(tmp_path: Path) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)
    await harness.send("YES", verified=False)
    await harness.send(NAME, verified=False)

    response = await harness.send("mya at example", verified=False)

    assert english(Copy.LEAD_EMAIL_INVALID) in (response.response.text or "")
    assert response.workflow_state is WorkflowState.AWAITING_LEAD_EMAIL
    assert len(calls(harness, BusinessOperation.UPDATE_LEAD)) == 1


async def test_no_to_consent_saves_nothing_and_is_not_asked_again(tmp_path: Path) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)

    refused = await harness.send("NO", verified=False)
    again = await ask_to_book(harness)

    assert refused.attention_reason is AttentionReason.LEAD_PENDING
    assert HANDOFF in (refused.response.text or "")
    assert again.attention_reason is AttentionReason.LEAD_PENDING
    assert lead_writes(harness) == []


async def test_a_sender_who_answered_is_not_asked_again(tmp_path: Path) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)
    for text in ("YES", NAME, "SKIP"):
        await harness.send(text, verified=False)

    again = await ask_to_book(harness)

    assert again.attention_reason is AttentionReason.LEAD_PENDING
    assert len(calls(harness, BusinessOperation.CREATE_LEAD)) == 1


async def test_staff_still_works_in_the_middle_of_the_flow(tmp_path: Path) -> None:
    harness = await started(tmp_path)
    await ask_to_book(harness)
    await harness.send("YES", verified=False)

    response = await harness.send("STAFF", verified=False)

    assert response.attention_reason is AttentionReason.HUMAN_REQUESTED
    assert calls(harness, BusinessOperation.UPDATE_LEAD) == []


async def test_the_privacy_line_is_left_out_without_a_privacy_link(tmp_path: Path) -> None:
    harness = await started(tmp_path, policy={"privacy_url": None})

    response = await ask_to_book(harness)

    assert CONSENT in (response.response.text or "")
    assert "Privacy:" not in (response.response.text or "")


async def test_a_failed_lead_save_hands_off_with_tool_failure(tmp_path: Path) -> None:
    harness = await started(tmp_path, tools=one_class(failing={BusinessOperation.CREATE_LEAD}))
    await ask_to_book(harness)

    response = await harness.send("YES", verified=False)

    assert response.attention_reason is AttentionReason.TOOL_FAILURE


@pytest.mark.parametrize(
    ("policy", "harness_options"),
    [
        pytest.param(
            {"allowed_actions": frozenset(AllowedAction) - {AllowedAction.LEAD_CAPTURE}},
            {},
            id="studio_action_off",
        ),
        pytest.param({"audience": Audience.MEMBERS_ONLY}, {}, id="members_only"),
        pytest.param({}, {"flags": ALL_WRITES_ENABLED}, id="flag_off"),
        pytest.param(
            {},
            {
                "tools": one_class(
                    supported=set(BusinessOperation) - {BusinessOperation.UPDATE_LEAD}
                )
            },
            id="tool_not_approved",
        ),
    ],
)
async def test_without_lead_capture_an_unknown_sender_is_handed_off_as_before(
    tmp_path: Path, policy: dict[str, object], harness_options: dict[str, object]
) -> None:
    harness = await started(tmp_path, policy=policy, **harness_options)

    response = await ask_to_book(harness)

    assert response.attention_reason is AttentionReason.LEAD_PENDING
    assert response.workflow_state is WorkflowState.HUMAN_HANDOFF
    assert harness.tools.calls == []
