"""Grounded reply generation (FR-13, FR-24).

The model writes a reply from trusted facts only. The reply is returned only when the
grounding guard accepts it; otherwise the caller falls back to a fixed handoff.
"""

import json
import logging
from dataclasses import dataclass

from pydantic import ValidationError

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.guardrails.grounding import check_reply_grounding
from whatsapp_ai.llm.client import LLMClient, LLMError
from whatsapp_ai.llm.prompt_templates import REPLY_GENERATION_PROMPT, load_prompt
from whatsapp_ai.models.business import TrustedFact
from whatsapp_ai.models.classification import RawGeneratedReply
from whatsapp_ai.models.domain import Intent, LanguageCode
from whatsapp_ai.models.requests import HistoryMessage
from whatsapp_ai.models.studio import Tone

logger = logging.getLogger(__name__)

# The reply's shape, enforced by the provider (structured output) so the model cannot
# write a draft around the JSON. Lengths are checked afterwards by RawGeneratedReply.
REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "fact_ids": {"type": "array", "items": {"type": "string"}},
        "language": {"type": "string"},
    },
    "required": ["reply", "fact_ids", "language"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class ReplyRequest:
    """Everything the model may use to write one reply.

    intents are the topics the customer asked about, most important first. facts are the
    only trusted information the reply may state; the grounding guard checks the reply
    against them. customer_text and recent_messages are context only.
    """

    intents: tuple[Intent, ...]
    language: LanguageCode
    tone: Tone
    facts: list[TrustedFact]
    customer_text: str
    recent_messages: list[HistoryMessage]


class GroundedReplyGenerator:
    """Writes a reply with the LLM and keeps it only if the grounding guard accepts it."""

    def __init__(self, llm_client: LLMClient) -> None:
        self._llm_client = llm_client

    async def generate(self, request: ReplyRequest) -> str | None:
        """Return an accepted reply, or None when generation or grounding fails."""
        try:
            output = await self._llm_client.complete_json(
                purpose="reply_generation",
                system_prompt=load_prompt(REPLY_GENERATION_PROMPT),
                user_content=_build_user_content(request),
                output_schema=REPLY_SCHEMA,
            )
            generated = RawGeneratedReply.model_validate(output)
        except (LLMError, ValidationError):
            logger.info("generated_reply_unusable", extra=log_fields(intents=_names(request)))
            return None

        reply = generated.reply.strip()
        grounding = check_reply_grounding(
            reply,
            generated.fact_ids,
            request.facts,
            request.language,
            customer_text=request.customer_text,
            declared_language=generated.language,
        )
        if not grounding.is_accepted:
            logger.info(
                "generated_reply_rejected",
                extra=log_fields(intents=_names(request), reason=grounding.rejection),
            )
            return None
        return reply


def _names(request: ReplyRequest) -> str:
    """Return the request's intents as one comma-separated log value."""
    return ",".join(intent.value for intent in request.intents)


def _build_user_content(request: ReplyRequest) -> str:
    """Return the request as the JSON data the model receives (facts with their ids)."""
    return json.dumps(
        {
            "language": request.language,
            "tone": request.tone.value,
            "intents": [intent.value for intent in request.intents],
            "facts": [{"id": fact.fact_id, "text": fact.text} for fact in request.facts],
            "recent_messages": [
                {"role": message.role.value, "text": message.text}
                for message in request.recent_messages
            ],
            "customer_message": request.customer_text,
        },
        ensure_ascii=False,
    )
