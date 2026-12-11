"""Gateway request contract for POST /api/v1/ai/messages (FR-01).

Unknown fields are rejected, strings are trimmed and every timestamp needs an offset.
A message type other than "text" raises the dedicated `unsupported_input` error type so
the API can answer with that code instead of a generic validation error.
"""

import logging
import re
from itertools import pairwise
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from rezerv_common.http.errors import UNSUPPORTED_INPUT_ERROR_TYPE
from whatsapp_ai.models.domain import Channel, ConversationKey, MessageKey, MessageRole

# WhatsApp allows at most 4,096 characters per text message.
MAX_MESSAGE_TEXT_LENGTH = 4_096
logger = logging.getLogger(__name__)

MAX_HISTORY_TEXT_LENGTH = 2_000
# A hard ceiling for the schema; the configured CONVERSATION_MAX_MESSAGES is enforced on top.
MAX_HISTORY_MESSAGES_CEILING = 50

# Opaque identifiers: printable ASCII without spaces.
_OPAQUE_ID_PATTERN = r"^[\x21-\x7E]{1,256}$"
_CORRELATION_ID_PATTERN = r"^[A-Za-z0-9._:-]{1,128}$"
# Something that reads like a phone number: optional +, then 7 or more digits with
# common separators. Conversation and customer references must never be phone numbers.
_PHONE_NUMBER_LIKE = re.compile(r"^\+?[\d\s().-]{7,}$")


def _reject_phone_number(value: str) -> str:
    """Return the value unchanged, or raise ValueError when it reads like a phone number."""
    if _PHONE_NUMBER_LIKE.fullmatch(value) and sum(c.isdigit() for c in value) >= 7:
        raise ValueError("must be an opaque reference, not a phone number")
    return value


OpaqueId = Annotated[str, Field(pattern=_OPAQUE_ID_PATTERN)]
OpaqueNonPhoneId = Annotated[OpaqueId, AfterValidator(_reject_phone_number)]


class StrictModel(BaseModel):
    """Base for gateway request models: unknown fields rejected, strings trimmed, immutable."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


class CustomerReference(StrictModel):
    """Who the customer is, as known to the gateway.

    `external_id` is the gateway's opaque customer reference. `rezerv_customer_id` is present
    exactly when the gateway has verified the customer against Rezerv.
    """

    external_id: OpaqueNonPhoneId
    rezerv_customer_id: OpaqueId | None = None
    customer_verified: bool

    @model_validator(mode="after")
    def verified_customers_have_an_id(self) -> "CustomerReference":
        """Require `rezerv_customer_id` for verified customers and forbid it otherwise.

        Raises:
            ValueError: When `customer_verified` and `rezerv_customer_id` disagree.
        """
        if self.customer_verified and self.rezerv_customer_id is None:
            raise ValueError("customer_verified=true requires rezerv_customer_id")
        if not self.customer_verified and self.rezerv_customer_id is not None:
            raise ValueError("rezerv_customer_id must be absent when customer_verified=false")
        return self


class TextMessage(StrictModel):
    """The inbound customer message; only plain text is supported."""

    type: str
    text: str = Field(min_length=1, max_length=MAX_MESSAGE_TEXT_LENGTH)

    @field_validator("type")
    @classmethod
    def only_text_is_supported(cls, value: str) -> str:
        """Reject any message type other than "text".

        Raises:
            PydanticCustomError: With type `unsupported_input`, so the API answers with that code.
        """
        if value != "text":
            raise PydanticCustomError(
                UNSUPPORTED_INPUT_ERROR_TYPE, "only plain-text messages are supported"
            )
        return value


class HistoryMessage(StrictModel):
    """One earlier message in the conversation, sent by the gateway."""

    role: MessageRole
    text: str = Field(max_length=MAX_HISTORY_TEXT_LENGTH)
    sent_at: AwareDatetime


class PolicyContext(StrictModel):
    """Gateway-owned ownership snapshot (FR-20)."""

    ai_allowed: bool
    human_takeover: bool
    ai_paused: bool
    state_version: int = Field(ge=0)
    staff_active: bool
    pause_until: AwareDatetime | None = None
    # Only "open" changes behavior (staff priority). Values pending D-09.
    business_hours_state: Literal["open", "closed"] | None = None
    studio_policy_version: str = Field(min_length=1, max_length=128)


class IncomingMessageRequest(StrictModel):
    """The gateway's request body for POST /api/v1/ai/messages: one customer message to answer.

    `business_id` is the Rezerv business (the studio) the message was sent to.
    """

    business_id: OpaqueId
    channel: Channel
    conversation_id: OpaqueNonPhoneId
    message_id: OpaqueId
    received_at: AwareDatetime
    correlation_id: Annotated[str, Field(pattern=_CORRELATION_ID_PATTERN)]
    customer: CustomerReference
    message: TextMessage
    recent_messages: list[HistoryMessage] = Field(max_length=MAX_HISTORY_MESSAGES_CEILING)
    policy_context: PolicyContext

    @field_validator("recent_messages")
    @classmethod
    def history_oldest_first(cls, messages: list[HistoryMessage]) -> list[HistoryMessage]:
        """Return the history ordered oldest first, by `sent_at`.

        History arrives out of order in normal use: a phone that was offline delivers its
        messages late, stamped with the time they were typed, after replies the gateway
        stamped on delivery. History is only context, so it is sorted, never rejected
        (a rejection would leave the customer without any reply). The sort is stable:
        messages with the same time keep the gateway's order.
        """
        if any(later.sent_at < earlier.sent_at for earlier, later in pairwise(messages)):
            logger.warning("history_reordered")
            return sorted(messages, key=lambda message: message.sent_at)
        return messages

    @property
    def conversation_key(self) -> ConversationKey:
        """The key that scopes stored state to this conversation."""
        return ConversationKey(self.business_id, self.channel, self.conversation_id)

    @property
    def message_key(self) -> MessageKey:
        """The key that identifies this inbound message for duplicate detection."""
        return MessageKey(self.business_id, self.channel, self.message_id)
