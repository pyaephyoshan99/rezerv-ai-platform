"""LLM adapter for Claude models through Anthropic's Messages API, using the official SDK.

The service's only LLM adapter. It implements the LLMClient protocol (whatsapp_ai/llm/client.py),
so the classifier, reply generator and copy translator never depend on the SDK.

The prompts already ask for exactly one JSON object, and every caller validates the
shape with Pydantic, so the reply text is parsed as JSON here (a Markdown code fence
around it is tolerated). A reply that did not finish normally (max_tokens, refusal) is
never trusted. There are no retries on the request path, no temperature (Claude models
accept only their default) and prompts, replies and keys are never logged.
"""

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Literal

import anthropic
from anthropic.types import Message

from rezerv_common.anthropic_usage import provider_error_details, token_usage
from rezerv_common.structured_logging import log_fields
from whatsapp_ai.llm.client import LLMError
from whatsapp_ai.llm.usage import LlmPricing, record_call_usage
from whatsapp_ai.models.classification import LLMFailure

logger = logging.getLogger(__name__)

Effort = Literal["low", "medium", "high", "xhigh", "max"]

# ```json ... ``` around the whole reply; the content inside is what gets parsed.
_CODE_FENCE = re.compile(r"\A```(?:json)?\s*(?P<body>.*?)\s*```\Z", re.DOTALL)


@dataclass(frozen=True)
class AnthropicSettings:
    """Model and request settings for the Claude Messages API.

    max_output_tokens includes the model's thinking, so it must leave room for both.
    effort None keeps the model's default effort. base_url None uses Anthropic's API.
    """

    model: str
    api_key: str
    timeout_seconds: float
    max_output_tokens: int
    effort: Effort | None = None
    base_url: str | None = None
    # None leaves the estimated cost out of the logs.
    pricing: LlmPricing | None = None


def build_sdk_client(settings: AnthropicSettings) -> anthropic.AsyncAnthropic:
    """Return the SDK client: explicit key, the configured timeout and no automatic retries.

    Retries are left to the gateway, which resends the same message_id; a retry inside
    the 20-second decision deadline would only make the customer wait longer.
    """
    return anthropic.AsyncAnthropic(
        api_key=settings.api_key,
        base_url=settings.base_url,
        timeout=settings.timeout_seconds,
        max_retries=0,
    )


class AnthropicClient:
    """LLMClient over Claude's Messages API: one request per call, JSON object back.

    Records token usage into the active usage meter and logs one `llm_call_completed`
    line per call with tokens, cost, status and latency, and no content.
    """

    def __init__(self, settings: AnthropicSettings, sdk_client: anthropic.AsyncAnthropic) -> None:
        self._settings = settings
        self._sdk_client = sdk_client

    def build_request(
        self,
        system_prompt: str,
        user_content: str,
        max_output_tokens: int | None = None,
        output_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return the keyword arguments for one `messages.create` call.

        With `output_schema`, the response is constrained to one JSON object of that
        shape (`output_config.format`, structured outputs).
        """
        request: dict[str, Any] = {
            "model": self._settings.model,
            "max_tokens": max_output_tokens or self._settings.max_output_tokens,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_content}],
        }
        output_config: dict[str, Any] = {}
        if self._settings.effort is not None:
            output_config["effort"] = self._settings.effort
        if output_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": output_schema}
        if output_config:
            request["output_config"] = output_config
        return request

    async def complete_json(
        self,
        *,
        purpose: str,
        system_prompt: str,
        user_content: str,
        max_output_tokens: int | None = None,
        output_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one request and return the model's JSON object.

        Args:
            purpose: Short label for logs and usage, e.g. "classification".
            system_prompt: The instructions.
            user_content: The data for this call, usually a JSON string.
            max_output_tokens: Overrides the configured output limit when given.
            output_schema: A JSON schema the response must follow, or None.

        Raises:
            LLMError: TIMEOUT when the request times out; PROVIDER_ERROR for an error
                response or a connection problem; INVALID_OUTPUT when the reply did not
                finish normally or is not a single JSON object.
        """
        started_at = time.perf_counter()
        status = "ok"
        error_details: dict[str, str] = {}
        usage_details: dict[str, object] = {}
        try:
            message = await self._sdk_client.messages.create(
                **self.build_request(system_prompt, user_content, max_output_tokens, output_schema)
            )
            # Recorded before the answer is checked: a rejected answer is still billed.
            usage_details = record_call_usage(
                self._settings.model, token_usage(message), self._settings.pricing
            )
            if message.stop_reason != "end_turn":
                status = f"stop_{message.stop_reason}"
                raise LLMError(LLMFailure.INVALID_OUTPUT)
            return parse_message_json(message)
        except anthropic.APITimeoutError:
            status = "timeout"
            raise LLMError(LLMFailure.TIMEOUT) from None
        except anthropic.APIStatusError as error:
            status = f"http_{error.status_code}"
            error_details = provider_error_details(error)
            raise LLMError(LLMFailure.PROVIDER_ERROR) from None
        except anthropic.APIError:
            # Connection problems and responses the SDK could not read.
            status = "transport_error"
            raise LLMError(LLMFailure.PROVIDER_ERROR) from None
        except LLMError as error:
            if status == "ok":
                status = error.failure.value
            raise
        finally:
            logger.info(
                "llm_call_completed",
                extra=log_fields(
                    purpose=purpose,
                    model=self._settings.model,
                    status=status,
                    latency_ms=round((time.perf_counter() - started_at) * 1000),
                    **usage_details,
                    **error_details,
                ),
            )


class _DuplicateKeyError(ValueError):
    """A JSON object in model output names the same key twice."""


def _without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, refusing repeated keys.

    Plain json.loads keeps the last value, so '"suspected_prompt_injection": true, ...,
    "suspected_prompt_injection": false' would silently clear the model's own flag.
    """
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise _DuplicateKeyError
    return dict(pairs)


def parse_message_json(message: Message) -> dict[str, Any]:
    """Return the JSON object written in the reply's text blocks.

    Thinking blocks are skipped. A code fence around the whole object is removed; any
    other text, JSON that is not an object, or an object with a repeated key is rejected.

    Raises:
        LLMError: INVALID_OUTPUT when the text is not exactly one JSON object.
    """
    text = "".join(block.text for block in message.content if block.type == "text").strip()
    if fenced := _CODE_FENCE.match(text):
        text = fenced.group("body")
    try:
        # strict=False accepts raw line breaks inside strings: a reply written in
        # paragraphs often puts real newlines in its "reply" value instead of \n.
        parsed = json.loads(text, strict=False, object_pairs_hook=_without_duplicate_keys)
    except (json.JSONDecodeError, _DuplicateKeyError):
        raise LLMError(LLMFailure.INVALID_OUTPUT) from None
    if not isinstance(parsed, dict):
        raise LLMError(LLMFailure.INVALID_OUTPUT)
    return parsed
