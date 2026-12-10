"""Values and builders shared by the store tests."""

from datetime import UTC, datetime, timedelta

from whatsapp_ai.models.domain import Channel, ConversationKey, MessageKey, WorkflowState
from whatsapp_ai.models.responses import MessageResponse, ResponseContent
from whatsapp_ai.storage.sql_store import StoreTimings

TIMINGS = StoreTimings(
    workflow_session_ttl=timedelta(hours=24),
    message_dedup_retention=timedelta(days=7),
    processing_lease=timedelta(seconds=30),
)
NOW = datetime(2026, 11, 3, 13, 30, tzinfo=UTC)
CONVERSATION = ConversationKey("studio_101", Channel.WHATSAPP, "conv_1")
MESSAGE = MessageKey("studio_101", Channel.WHATSAPP, "wamid.1")


def build_response(text: str = "Hello") -> MessageResponse:
    """A text MessageResponse for CONVERSATION with the given reply text."""
    return MessageResponse(
        conversation_id=CONVERSATION.conversation_id,
        correlation_id="req_1",
        state_version=1,
        intents=[],
        language=None,
        response=ResponseContent(type="text", text=text),
        workflow_state=WorkflowState.IDLE,
        requires_human=False,
        needs_attention=False,
        attention_reason=None,
        ai_generated=True,
        disclosure_required=True,
        suppression_reason=None,
        marker_preference=None,
    )
