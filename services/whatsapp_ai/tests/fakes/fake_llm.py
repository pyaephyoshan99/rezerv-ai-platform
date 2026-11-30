"""Scripted LLM client for tests. Never imported by whatsapp_ai/."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from whatsapp_ai.llm.client import LLMError
from whatsapp_ai.llm.usage import TokenUsage, add_to_active_meter
from whatsapp_ai.models.classification import LLMFailure


@dataclass
class RecordedCall:
    """One LLM call as received: purpose, decoded user payload and requested schema."""

    purpose: str
    payload: dict[str, Any]
    output_schema: dict[str, Any] | None = None


@dataclass
class FakeLLMClient:
    """Returns the next scripted output for each purpose, or raises a scripted error."""

    classifications: list[dict[str, Any] | LLMError] = field(default_factory=list)
    replies: list[dict[str, Any] | LLMError] = field(default_factory=list)
    # Answers copy_translation calls from their payload; None makes them fail.
    translate: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    calls: list[RecordedCall] = field(default_factory=list)
    # When set, every call reports this usage, as the real client does from the provider.
    usage_per_call: TokenUsage | None = None
    # The estimated cost each call reports with usage_per_call; None when prices are unset.
    cost_micro_usd_per_call: int | None = None

    async def complete_json(
        self,
        *,
        purpose: str,
        system_prompt: str,
        user_content: str,
        max_output_tokens: int | None = None,
        output_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record the call and return the next scripted output for its purpose, or raise it.

        copy_translation calls are answered by `translate`. Raises AssertionError when no
        output is scripted for the purpose.
        """
        self.calls.append(RecordedCall(purpose, json.loads(user_content), output_schema))
        if self.usage_per_call is not None:
            add_to_active_meter("test-model", self.usage_per_call, self.cost_micro_usd_per_call)
        if purpose == "copy_translation":
            if self.translate is None:
                raise LLMError(LLMFailure.PROVIDER_ERROR)
            return self.translate(self.calls[-1].payload)
        queue = self.classifications if purpose == "classification" else self.replies
        if not queue:
            raise AssertionError(f"unexpected LLM call for {purpose}")
        outcome = queue.pop(0)
        if isinstance(outcome, LLMError):
            raise outcome
        return outcome

    def purposes(self) -> list[str]:
        """The purpose of every call so far, in order."""
        return [call.purpose for call in self.calls]


def classification(intent: str, *more_intents: str, **fields: Any) -> dict[str, Any]:
    """Scripted classifier output: the given intents in order, English and neutral."""
    return {"intents": [intent, *more_intents], "language": "en", "sentiment": "neutral", **fields}
