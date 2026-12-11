"""The message request and response models: validation rules."""

import copy
from typing import Any

import pytest
from pydantic import ValidationError

from services.whatsapp_ai.tests.support.factories import build_request_payload
from whatsapp_ai.models.domain import WorkflowState
from whatsapp_ai.models.requests import IncomingMessageRequest
from whatsapp_ai.models.responses import MessageResponse, ResponseContent


def validate(payload: dict[str, Any]) -> IncomingMessageRequest:
    """Validate a payload as an IncomingMessageRequest."""
    return IncomingMessageRequest.model_validate(payload)


def error_types(payload: dict[str, Any]) -> set[str]:
    """The error types of a payload that must fail validation."""
    with pytest.raises(ValidationError) as error:
        validate(payload)
    return {item["type"] for item in error.value.errors()}


def test_specification_example_is_accepted() -> None:
    request = validate(build_request_payload())

    assert request.business_id == "studio_101"
    assert request.conversation_key.conversation_id == "conv_8f3a2c"
    assert request.message.text == "And on Saturday?"
    assert len(request.recent_messages) == 2


def test_strings_are_trimmed() -> None:
    payload = build_request_payload(text="   hello   ")

    assert validate(payload).message.text == "hello"


def test_unknown_fields_are_rejected() -> None:
    payload = build_request_payload()
    payload["unexpected"] = True

    assert "extra_forbidden" in error_types(payload)


def test_unknown_nested_fields_are_rejected() -> None:
    payload = build_request_payload()
    payload["message"]["buttons"] = [{"id": "1"}]

    assert "extra_forbidden" in error_types(payload)


@pytest.mark.parametrize("message_type", ["image", "interactive", "audio", "button", "location"])
def test_non_text_messages_are_unsupported_input(message_type: str) -> None:
    payload = build_request_payload()
    payload["message"]["type"] = message_type

    assert "unsupported_input" in error_types(payload)


@pytest.mark.parametrize("text", ["", "   ", "x" * 10_001])
def test_message_text_bounds(text: str) -> None:
    assert error_types(build_request_payload(text=text))


def test_timestamps_need_an_offset() -> None:
    payload = build_request_payload()
    payload["received_at"] = "2026-11-03T21:30:00"

    assert "timezone_aware" in error_types(payload)


@pytest.mark.parametrize("field", ["conversation_id", "external_id"])
@pytest.mark.parametrize("phone_number", ["+6598765432", "65 9876 5432", "(02) 123-4567"])
def test_references_must_not_be_phone_numbers(field: str, phone_number: str) -> None:
    payload = build_request_payload()
    if field == "external_id":
        payload["customer"]["external_id"] = phone_number
    else:
        payload["conversation_id"] = phone_number

    assert error_types(payload)


def test_verified_customer_requires_rezerv_customer_id() -> None:
    payload = build_request_payload()
    del payload["customer"]["rezerv_customer_id"]

    assert error_types(payload)


def test_unverified_customer_must_not_carry_rezerv_customer_id() -> None:
    payload = build_request_payload()
    payload["customer"]["customer_verified"] = False

    assert error_types(payload)


def test_history_out_of_order_is_sorted_oldest_first(caplog: pytest.LogCaptureFixture) -> None:
    # A phone that was offline delivers its messages late, stamped with the time they
    # were typed: the gateway's history then arrives out of order. It is sorted, not
    # rejected, so the customer still gets a reply.
    payload = build_request_payload()
    in_order = [message["text"] for message in payload["recent_messages"]]
    payload["recent_messages"].reverse()

    request = validate(payload)

    assert [message.text for message in request.recent_messages] == in_order
    assert "history_reordered" in caplog.text


def test_history_with_equal_times_keeps_the_gateway_order(
    caplog: pytest.LogCaptureFixture,
) -> None:
    payload = build_request_payload()
    same_time = payload["recent_messages"][0]["sent_at"]
    payload["recent_messages"] = [
        {"role": "customer", "text": "first", "sent_at": same_time},
        {"role": "ai", "text": "second", "sent_at": same_time},
    ]

    request = validate(payload)

    assert [message.text for message in request.recent_messages] == ["first", "second"]
    assert "history_reordered" not in caplog.text


def test_history_text_is_bounded() -> None:
    payload = build_request_payload()
    payload["recent_messages"][0]["text"] = "x" * 2_001

    assert error_types(payload)


def test_empty_history_is_valid_for_a_new_conversation() -> None:
    payload = build_request_payload()
    payload["recent_messages"] = []

    assert validate(payload).recent_messages == []


def test_unknown_channel_is_rejected() -> None:
    payload = build_request_payload()
    payload["channel"] = "telegram"

    assert error_types(payload)


def test_negative_state_version_is_rejected() -> None:
    payload = copy.deepcopy(build_request_payload())
    payload["policy_context"]["state_version"] = -1

    assert error_types(payload)


def test_no_action_response_cannot_carry_text_or_ai_flags() -> None:
    with pytest.raises(ValidationError):
        ResponseContent(type="no_action", text="hello")
    with pytest.raises(ValidationError):
        MessageResponse(
            conversation_id="conv_1",
            correlation_id="req_1",
            state_version=1,
            intents=[],
            language=None,
            response=ResponseContent(type="no_action", text=None),
            workflow_state=WorkflowState.IDLE,
            requires_human=False,
            needs_attention=False,
            attention_reason=None,
            ai_generated=True,
            disclosure_required=False,
            suppression_reason=None,
            marker_preference=None,
        )


@pytest.mark.parametrize(
    ("saved_intent", "loaded_intents"),
    [("greeting", ["greeting"]), (None, []), (["pricing", "faq"], ["pricing", "faq"])],
)
def test_response_saved_with_the_old_intent_field_still_loads(
    saved_intent: str | list[str] | None, loaded_intents: list[str]
) -> None:
    saved = {
        "conversation_id": "conv_1",
        "correlation_id": "req_1",
        "state_version": 1,
        "intent": saved_intent,
        "language": "en",
        "response": {"type": "text", "text": "Hi!"},
        "workflow_state": "idle",
        "requires_human": False,
        "needs_attention": False,
        "attention_reason": None,
        "ai_generated": True,
        "disclosure_required": False,
        "suppression_reason": None,
        "marker_preference": None,
    }

    assert MessageResponse.model_validate(saved).intents == loaded_intents
