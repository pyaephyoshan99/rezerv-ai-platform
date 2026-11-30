"""What the service needs from a language model (FR-13), independent of the provider.

The implementation is the Claude adapter in whatsapp_ai/llm/anthropic_client.py. Callers depend
only on the LLMClient protocol, so tests use a fake (tests/fakes/fake_llm.py).
"""

from typing import Any, Protocol

from whatsapp_ai.models.classification import LLMFailure


class LLMError(Exception):
    """A model call gave no usable result; `failure` says why (timeout, provider, output)."""

    def __init__(self, failure: LLMFailure) -> None:
        super().__init__(failure.value)
        self.failure = failure


class LLMClient(Protocol):
    """What the service needs from a language model: one JSON object per call.

    Implementations must return a parsed JSON object (dict) and signal every failure,
    including timeouts, provider errors and output that is not a JSON object, by raising
    LLMError. They must not log prompts, customer text or replies.
    """

    async def complete_json(
        self,
        *,
        purpose: str,
        system_prompt: str,
        user_content: str,
        max_output_tokens: int | None = None,
        output_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return the model's JSON object, or raise LLMError.

        max_output_tokens overrides the configured limit for a call that needs a longer
        answer; the model's thinking uses part of it before any output is written.
        output_schema, a JSON schema, makes the provider return exactly one object of
        that shape (structured output), so no text can surround the JSON.
        """
        ...


async def run_smoke_check(client: LLMClient) -> bool:
    """Send one tiny JSON request to verify the model accepts our parameters."""
    try:
        result = await client.complete_json(
            purpose="smoke_check",
            system_prompt='Reply with the JSON object {"ok": true} and nothing else.',
            user_content="{}",
        )
    except LLMError:
        return False
    return result.get("ok") is True
