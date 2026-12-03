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


@dataclass(frozen=True)
class ReplyDraft:
    """What the model wrote and whether it may be sent.

    `text` is None when the model gave no usable output; `rejection` says why the draft
    may not be sent ("unusable" or a grounding rejection), and is None when it may.
    """

    text: str | None
    rejection: str | None

    @property
    def is_accepted(self) -> bool:
        """Whether the draft passed every check and may be sent."""
        return self.rejection is None


class GroundedReplyGenerator:
    """Writes a reply with the LLM and keeps it only if the grounding guard accepts it.

    Args:
        llm_client: The model client.
        prompt_name: The versioned reply prompt; the reply evaluation passes an older one
            to compare versions.
    """

    def __init__(self, llm_client: LLMClient, prompt_name: str = REPLY_GENERATION_PROMPT) -> None:
        self._llm_client = llm_client
        self._prompt_name = prompt_name

    async def generate(self, request: ReplyRequest) -> str | None:
        """Return an accepted reply, or None when generation or grounding fails."""
        draft = await self.draft(request)
        return draft.text if draft.is_accepted else None

    async def draft(self, request: ReplyRequest) -> ReplyDraft:
        """Write a reply and check its grounding; logs why a draft is not usable."""
        try:
            output = await self._llm_client.complete_json(
                purpose="reply_generation",
                system_prompt=load_prompt(self._prompt_name),
                user_content=_build_user_content(request),
                output_schema=REPLY_SCHEMA,
            )
            generated = RawGeneratedReply.model_validate(output)
        except (LLMError, ValidationError):
            logger.info("generated_reply_unusable", extra=log_fields(intents=_names(request)))
            return ReplyDraft(text=None, rejection="unusable")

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
            return ReplyDraft(text=reply, rejection=str(grounding.rejection))
        return ReplyDraft(text=reply, rejection=None)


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
