"""The Gradio page: a chat box on the left, the service's decision on the right."""

import functools
from typing import Any

import gradio as gr
import httpx2

from services.whatsapp_ai.tools.test_console.fake_gateway import (
    ConsoleConversation,
    ConsoleOptions,
    ConversationControl,
    FakeGateway,
    GatewayResult,
)

ChatMessages = list[dict[str, str]]

_CONTROL_NOTES = {
    ConversationControl.AI: "AI is on again",
    ConversationControl.STAFF: "Staff took over: the AI stays silent",
    ConversationControl.AI_PAUSED: "AI paused: no one answers automatically",
}


def describe_decision(result: GatewayResult) -> str:
    """Return Markdown summarizing the decision (or the error) for the right-hand panel."""
    if not result.is_success:
        message = result.body.get("error", {}).get("message", "")
        return f"**Error {result.status_code}: `{result.error_code}`**\n\n{message}"
    body = result.body
    if body["response"]["type"] == "no_action":
        decision = f"Silent (`{body['suppression_reason']}`)"
    elif body["requires_human"]:
        decision = f"Handoff to staff (`{body['attention_reason']}`)"
    else:
        decision = "Reply"
    lines = [
        f"**Decision:** {decision}",
        f"**Intents:** `{', '.join(body['intents']) or '-'}` · **Language:** `{body['language']}`",
        f"**Workflow state:** `{body['workflow_state']}`",
    ]
    usage = body.get("llm_usage")
    if usage:
        lines.append(
            f"**LLM:** `{usage['model']}`, {usage['calls']} call(s), "
            f"{usage['input_tokens']} in / {usage['output_tokens']} out tokens"
        )
    return "\n\n".join(lines)


def chat_reply(result: GatewayResult) -> str:
    """What the customer would see; a silent decision is shown as a note."""
    if result.reply_text is not None:
        return result.reply_text
    return f"(no reply sent: {result.body['suppression_reason']})"


def send_customer_message(
    gateway: FakeGateway,
    text: str,
    chat: ChatMessages,
    conversation: ConsoleConversation | None,
    business_id: str,
    policy_version: str,
    customer_verified: bool,
) -> tuple[str, ChatMessages, ConsoleConversation | None, str, dict[str, Any] | None]:
    """Send the customer message and show the reply and decision; keep the text on error."""
    text = text.strip()
    if not text:
        return text, chat, conversation, "Type a message first.", None
    conversation = conversation or ConsoleConversation()
    options = ConsoleOptions(
        business_id=business_id.strip(),
        studio_policy_version=policy_version.strip(),
        customer_verified=customer_verified,
    )
    try:
        result = gateway.send(conversation, text, options)
    except httpx2.HTTPError as error:
        status = f"**Cannot reach the service:** {type(error).__name__}. Is it running?"
        return text, chat, conversation, status, None
    if not result.is_success:
        # Keep the text so the tester can fix the setting and send again.
        return text, chat, conversation, describe_decision(result), result.body
    chat = [
        *chat,
        {"role": "user", "content": text},
        {"role": "assistant", "content": chat_reply(result)},
    ]
    return "", chat, conversation, describe_decision(result), result.body


def change_control(
    control: str, chat: ChatMessages, conversation: ConsoleConversation | None
) -> tuple[ChatMessages, ConsoleConversation, Any]:
    """Change who answers, note it in the chat, and show the staff box only for staff."""
    conversation = conversation or ConsoleConversation()
    new_control = ConversationControl(control)
    if conversation.hand_control_to(new_control):
        note = f"— {_CONTROL_NOTES[new_control]} (state_version {conversation.state_version}) —"
        chat = [*chat, {"role": "assistant", "content": note}]
    staff_box = gr.update(visible=new_control is ConversationControl.STAFF)
    return chat, conversation, staff_box


def send_staff_reply(
    text: str, chat: ChatMessages, conversation: ConsoleConversation | None
) -> tuple[str, ChatMessages, ConsoleConversation | None]:
    """Record a staff reply as delivered history; it is not sent to the service."""
    text = text.strip()
    if not text or conversation is None:
        return text, chat, conversation
    # Staff replies go out through the gateway, never the AI, but the AI sees them
    # in recent_messages once it is back on.
    conversation.record_delivered("staff", text)
    return "", [*chat, {"role": "assistant", "content": f"**Staff:** {text}"}], conversation


def start_new_conversation() -> tuple[ChatMessages, None, str, None, str, Any]:
    """Clear the chat and state and put the AI back in control."""
    return (
        [],
        None,
        "New conversation started.",
        None,
        ConversationControl.AI.value,
        gr.update(visible=False),
    )


def build_console(gateway: FakeGateway) -> gr.Blocks:
    """Build the console page and wire its events to `gateway`; the caller launches it."""
    send = functools.partial(send_customer_message, gateway)

    with gr.Blocks(title="WhatsApp AI Test Console") as console:
        gr.Markdown(
            "## WhatsApp AI Test Console\n"
            "Internal testing only. Plays the gateway: calls the real "
            "`POST /api/v1/ai/messages` with the settings on the right."
        )
        conversation = gr.State(None)
        with gr.Row():
            with gr.Column(scale=3):
                chat = gr.Chatbot(label="Conversation", height=520)
                message = gr.Textbox(
                    label="Customer message", placeholder="e.g. What time do you open?"
                )
                with gr.Row():
                    send_button = gr.Button("Send", variant="primary")
                    new_button = gr.Button("New conversation")
                with gr.Group(visible=False) as staff_box:
                    staff_message = gr.Textbox(
                        label="Staff reply (sent by staff, not the AI)",
                        placeholder="e.g. Hi, this is Mai from the front desk.",
                    )
                    staff_send_button = gr.Button("Send as staff")
            with gr.Column(scale=2):
                control = gr.Radio(
                    [option.value for option in ConversationControl],
                    value=ConversationControl.AI.value,
                    label="Who answers this conversation",
                )
                business_id = gr.Textbox(label="Business ID", value="studio_101")
                policy_version = gr.Textbox(label="Studio policy version", value="policy-v1")
                customer_verified = gr.Checkbox(label="Customer verified", value=True)
                decision = gr.Markdown("Send a message to see the decision.")
                with gr.Accordion("Full response", open=False):
                    response_json = gr.JSON()

        inputs = [
            message,
            chat,
            conversation,
            business_id,
            policy_version,
            customer_verified,
        ]
        outputs = [message, chat, conversation, decision, response_json]
        send_button.click(send, inputs, outputs)
        message.submit(send, inputs, outputs)
        control.input(
            change_control, [control, chat, conversation], [chat, conversation, staff_box]
        )
        staff_inputs = [staff_message, chat, conversation]
        staff_send_button.click(send_staff_reply, staff_inputs, staff_inputs)
        staff_message.submit(send_staff_reply, staff_inputs, staff_inputs)
        new_button.click(
            start_new_conversation,
            None,
            [chat, conversation, decision, response_json, control, staff_box],
        )
    return console
