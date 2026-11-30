"""The test console's fake gateway must send requests the service accepts."""

import httpx2
import pytest

from services.whatsapp_ai.tools.test_console.console_ui import (
    build_console,
    change_control,
    send_customer_message,
    start_new_conversation,
)
from services.whatsapp_ai.tools.test_console.fake_gateway import (
    MAX_HISTORY_MESSAGES,
    ConsoleConversation,
    ConsoleOptions,
    ConversationControl,
    FakeGateway,
    GatewayResult,
    build_message_request,
)
from whatsapp_ai.models.requests import IncomingMessageRequest

_OPTIONS = ConsoleOptions(
    business_id="studio_101",
    studio_policy_version="policy-v1",
    customer_verified=True,
)


def test_request_matches_the_gateway_contract() -> None:
    conversation = ConsoleConversation()
    conversation.record_delivered("customer", "What time do you open?")
    conversation.record_delivered("ai", "We open at 07:00.")

    payload = build_message_request(conversation, "And on Saturday?", _OPTIONS)

    request = IncomingMessageRequest.model_validate(payload)
    assert request.conversation_id == conversation.conversation_id
    assert [message.role for message in request.recent_messages] == ["customer", "ai"]


def test_unverified_customer_has_no_rezerv_id() -> None:
    options = ConsoleOptions(
        business_id="studio_101",
        studio_policy_version="policy-v1",
        customer_verified=False,
    )

    payload = build_message_request(ConsoleConversation(), "hello", options)

    request = IncomingMessageRequest.model_validate(payload)
    assert request.customer.rezerv_customer_id is None


@pytest.mark.parametrize(
    ("control", "human_takeover", "ai_paused"),
    [
        (ConversationControl.AI, False, False),
        (ConversationControl.STAFF, True, False),
        (ConversationControl.AI_PAUSED, False, True),
    ],
)
def test_control_sets_the_ownership_flags(
    control: ConversationControl, human_takeover: bool, ai_paused: bool
) -> None:
    conversation = ConsoleConversation()
    conversation.hand_control_to(control)

    request = IncomingMessageRequest.model_validate(
        build_message_request(conversation, "hello", _OPTIONS)
    )

    assert request.policy_context.human_takeover is human_takeover
    assert request.policy_context.ai_paused is ai_paused


def test_each_ownership_change_raises_the_state_version() -> None:
    conversation = ConsoleConversation()

    assert conversation.hand_control_to(ConversationControl.STAFF)
    assert conversation.hand_control_to(ConversationControl.AI)
    assert not conversation.hand_control_to(ConversationControl.AI)

    assert conversation.state_version == 2


def test_every_request_gets_a_new_message_id() -> None:
    conversation = ConsoleConversation()

    first = build_message_request(conversation, "hello", _OPTIONS)
    second = build_message_request(conversation, "hello", _OPTIONS)

    assert first["message_id"] != second["message_id"]


def test_history_keeps_only_the_latest_messages() -> None:
    conversation = ConsoleConversation()

    for number in range(MAX_HISTORY_MESSAGES + 3):
        conversation.record_delivered("customer", f"message {number}")

    texts = [message["text"] for message in conversation.delivered_messages]
    assert len(texts) == MAX_HISTORY_MESSAGES
    assert texts[-1] == f"message {MAX_HISTORY_MESSAGES + 2}"


def test_error_result_exposes_the_error_code() -> None:
    result = GatewayResult(409, {"error": {"code": "studio_policy_mismatch", "message": "x"}})

    assert not result.is_success
    assert result.error_code == "studio_policy_mismatch"
    assert result.reply_text is None


@pytest.mark.parametrize("status", [200, 502])
def test_non_json_answer_is_an_error_not_a_crash(status: int) -> None:
    gateway = FakeGateway("http://service.invalid", api_token=None)
    gateway._http = httpx2.Client(  # Swap in a canned transport.
        base_url="http://service.invalid",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(status, text="<html>Bad</html>")),
    )
    conversation = ConsoleConversation()

    result = gateway.send(conversation, "hi", _OPTIONS)

    assert not result.is_success
    assert result.error_code == "unknown_error"
    assert conversation.delivered_messages == []


# --- The page's event handlers ------------------------------------------------------


def gateway_answering(body: dict) -> FakeGateway:
    """A fake gateway whose service always answers 200 with `body`."""
    gateway = FakeGateway("http://service.invalid", api_token=None)
    gateway._http = httpx2.Client(
        base_url="http://service.invalid",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=body)),
    )
    return gateway


SILENT_RESPONSE = {
    "response": {"type": "no_action", "text": None},
    "suppression_reason": "human_takeover",
    "requires_human": False,
    "intents": [],
    "language": "en",
    "workflow_state": "idle",
}


def test_console_page_builds_with_its_handlers() -> None:
    assert build_console(gateway_answering(SILENT_RESPONSE)) is not None


def test_empty_message_is_not_sent() -> None:
    gateway = gateway_answering(SILENT_RESPONSE)

    text, chat, _, status, _ = send_customer_message(
        gateway, "   ", [], None, "studio_101", "policy-v1", True
    )

    assert (text, chat, status) == ("", [], "Type a message first.")


def test_sent_message_and_silent_decision_appear_in_the_chat() -> None:
    gateway = gateway_answering(SILENT_RESPONSE)

    text, chat, conversation, status, _ = send_customer_message(
        gateway, "Hi", [], None, "studio_101", "policy-v1", True
    )

    assert text == ""
    assert chat == [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "(no reply sent: human_takeover)"},
    ]
    assert conversation is not None
    assert "Silent" in status


def test_handing_control_to_staff_notes_it_and_shows_the_staff_box() -> None:
    chat, conversation, staff_box = change_control(ConversationControl.STAFF.value, [], None)

    assert "Staff took over" in chat[-1]["content"]
    assert conversation.state_version == 1
    assert staff_box["visible"] is True


def test_new_conversation_resets_everything() -> None:
    chat, conversation, _, response, control, staff_box = start_new_conversation()

    assert (chat, conversation, response) == ([], None, None)
    assert control == ConversationControl.AI.value
    assert staff_box["visible"] is False
