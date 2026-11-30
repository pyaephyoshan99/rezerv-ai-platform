"""Token usage and safe error details from Anthropic Messages API responses.

Shared by every service that calls Claude, so token counts and logged error fields are
the same everywhere. Nothing here logs or returns prompt or reply content.
"""

from dataclasses import dataclass
from typing import Any

import anthropic


@dataclass(frozen=True)
class TokenUsage:
    """Tokens of one LLM call as reported by the provider."""

    input_tokens: int
    output_tokens: int  # includes thinking tokens
    cached_input_tokens: int = 0  # part of input_tokens: read from the prompt cache
    thinking_tokens: int = 0  # part of output_tokens


def token_usage(message: Any) -> TokenUsage:
    """Return one call's tokens from a Message (or BetaMessage).

    Anthropic reports cache reads and writes separately from input_tokens, so all three
    are added for the total input. Thinking is part of output_tokens.
    """
    usage = message.usage
    cache_read = usage.cache_read_input_tokens or 0
    cache_write = usage.cache_creation_input_tokens or 0
    details = usage.output_tokens_details
    return TokenUsage(
        input_tokens=usage.input_tokens + cache_read + cache_write,
        output_tokens=usage.output_tokens,
        cached_input_tokens=cache_read,
        thinking_tokens=(details.thinking_tokens or 0) if details else 0,
    )


def provider_error_details(error: anthropic.APIStatusError) -> dict[str, str]:
    """Return the API's error type and request id, for diagnosing failed calls.

    Only these short identifiers are logged (e.g. invalid_request_error); the error
    message is not, as it may quote request content.
    """
    details: dict[str, str] = {}
    body = error.body if isinstance(error.body, dict) else {}
    error_object = body.get("error")
    error_type = error_object.get("type") if isinstance(error_object, dict) else None
    if isinstance(error_type, str) and error_type.replace("_", "").isalnum():
        details["provider_error_type"] = error_type[:64]
    if error.request_id:
        details["provider_request_id"] = error.request_id[:64]
    return details
