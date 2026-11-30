"""Plays the messaging gateway's part for the test console.

Builds each request exactly as the gateway contract says (docs/api-contract.md), sends it
to the running service, and keeps the delivered history the gateway would keep. No
Gradio code here, so this part is tested without the UI.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import httpx2

MESSAGE_ENDPOINT = "/api/v1/ai/messages"
# The service accepts at most CONVERSATION_MAX_MESSAGES (10 by default) of history.
MAX_HISTORY_MESSAGES = 10
REQUEST_TIMEOUT_SECONDS = 60.0


class ConversationControl(StrEnum):
    """Who answers the customer. The gateway owns this and reports it in policy_context."""

    AI = "AI on"
    STAFF = "Staff in control"
    AI_PAUSED = "AI paused"


@dataclass(frozen=True)
class ConsoleOptions:
    """What the tester controls per message: which studio and which customer."""

    business_id: str
    studio_policy_version: str
    customer_verified: bool


@dataclass
class ConsoleConversation:
    """One test conversation, as the gateway would track it."""

    conversation_id: str = field(default_factory=lambda: f"console_{uuid.uuid4().hex[:12]}")
    delivered_messages: list[dict[str, str]] = field(default_factory=list)
    control: ConversationControl = ConversationControl.AI
    state_version: int = 0

    def hand_control_to(self, control: ConversationControl) -> bool:
        """Changes who answers. Returns False when nothing changed.

        Like the gateway, every ownership change raises state_version, so the service
        drops a decision made under the old owner (stale_state_version).
        """
        if control is self.control:
            return False
        self.control = control
        self.state_version += 1
        return True

    def record_delivered(self, role: str, text: str) -> None:
        """Add a delivered message to the history, keeping only the newest ten.

        Args:
            role: "customer", "ai" or "staff", as in the request's recent_messages.
            text: The message as delivered.
        """
        sent_at = datetime.now(UTC).isoformat()
        self.delivered_messages.append({"role": role, "text": text, "sent_at": sent_at})
        del self.delivered_messages[:-MAX_HISTORY_MESSAGES]


@dataclass(frozen=True)
class GatewayResult:
    """The service's HTTP status and JSON body for one message request."""

    status_code: int
    body: dict[str, Any]

    @property
    def is_success(self) -> bool:
        """Whether the service returned HTTP 200 with a response object."""
        return self.status_code == 200 and isinstance(self.body.get("response"), dict)

    @property
    def reply_text(self) -> str | None:
        """The text the gateway would send to the customer, if any."""
        if not self.is_success:
            return None
        return self.body["response"]["text"]

    @property
    def error_code(self) -> str | None:
        """The error code from a failed response, "unknown_error" if absent; None on success."""
        if self.is_success:
            return None
        return self.body.get("error", {}).get("code", "unknown_error")


def json_body(response: httpx2.Response) -> dict[str, Any]:
    """Return the response's JSON object, or {} for anything else (e.g. a proxy's HTML page)."""
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def build_message_request(
    conversation: ConsoleConversation, text: str, options: ConsoleOptions
) -> dict[str, Any]:
    """Return the POST /api/v1/ai/messages body the gateway would send for `text`.

    Uses fixed test customer ids, the conversation's delivered history and a
    policy_context derived from who is in control. Fresh message and correlation ids are
    generated on every call.
    """
    customer: dict[str, Any] = {
        "external_id": "wa_test_console",
        "customer_verified": options.customer_verified,
    }
    if options.customer_verified:
        customer["rezerv_customer_id"] = "customer_test_console"
    return {
        "business_id": options.business_id,
        "channel": "whatsapp",
        "conversation_id": conversation.conversation_id,
        "message_id": f"console_msg_{uuid.uuid4().hex}",
        "received_at": datetime.now(UTC).isoformat(),
        "correlation_id": f"console-{uuid.uuid4().hex[:16]}",
        "customer": customer,
        "message": {"type": "text", "text": text},
        "recent_messages": list(conversation.delivered_messages),
        "policy_context": {
            "ai_allowed": True,
            "human_takeover": conversation.control is ConversationControl.STAFF,
            "ai_paused": conversation.control is ConversationControl.AI_PAUSED,
            "state_version": conversation.state_version,
            "staff_active": False,
            "pause_until": None,
            "business_hours_state": None,
            "studio_policy_version": options.studio_policy_version,
        },
    }


class FakeGateway:
    """Sends console messages to the running service the way the gateway does.

    The bearer token is sent only when one is configured.
    """

    def __init__(self, api_url: str, api_token: str | None) -> None:
        headers = {"Authorization": f"Bearer {api_token}"} if api_token else {}
        self._http = httpx2.Client(
            base_url=api_url, headers=headers, timeout=REQUEST_TIMEOUT_SECONDS
        )

    def send(
        self, conversation: ConsoleConversation, text: str, options: ConsoleOptions
    ) -> GatewayResult:
        """Send `text` in `conversation` and return the service's answer.

        On HTTP 200 the customer message, and the reply if there is one, are added to the
        conversation's delivered history; on any other status the history is unchanged.

        Raises:
            httpx2.HTTPError: When the service cannot be reached or does not answer in time.
        """
        payload = build_message_request(conversation, text, options)
        response = self._http.post(MESSAGE_ENDPOINT, json=payload)
        result = GatewayResult(response.status_code, json_body(response))
        # Like the gateway: history holds delivered messages only, so a failed request
        # leaves it unchanged and the tester can simply send again.
        if result.is_success:
            conversation.record_delivered("customer", text)
            if result.reply_text is not None:
                conversation.record_delivered("ai", result.reply_text)
        return result
