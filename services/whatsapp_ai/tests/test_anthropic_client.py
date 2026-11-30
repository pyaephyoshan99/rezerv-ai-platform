"""The Claude (Anthropic Messages API) adapter, against a mock HTTP transport."""

import json
from contextlib import AsyncExitStack
from decimal import Decimal
from typing import Any

import anthropic
import httpx2
import pytest

from services.whatsapp_ai.tests.conftest import SettingsFactory
from whatsapp_ai.dependencies import build_llm_client
from whatsapp_ai.llm.anthropic_client import AnthropicClient, AnthropicSettings
from whatsapp_ai.llm.client import LLMError, run_smoke_check
from whatsapp_ai.llm.usage import LlmPricing, track_llm_usage
from whatsapp_ai.models.classification import LLMFailure

pytestmark = pytest.mark.anyio

PRICING = LlmPricing(input_usd_per_million=Decimal("0.10"), output_usd_per_million=Decimal("0.50"))


def claude_message(
    text: str,
    stop_reason: str = "end_turn",
    usage: dict[str, Any] | None = None,
    thinking: bool = False,
) -> dict[str, Any]:
    """A Messages API response body with one text block, optionally after a thinking block."""
    content: list[dict[str, Any]] = []
    if thinking:
        content.append({"type": "thinking", "thinking": "", "signature": "sig"})
    content.append({"type": "text", "text": text})
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage or {"input_tokens": 10, "output_tokens": 5},
    }


class RecordingTransport:
    """Answers every request with one fixed response and keeps the requests sent."""

    def __init__(self, response: httpx2.Response | Exception) -> None:
        self.response = response
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        """Record the request and return the response, or raise it."""
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def sent_body(self) -> dict[str, Any]:
        """The decoded JSON body of the last request sent."""
        return json.loads(self.requests[-1].content)


def build_client(
    response: httpx2.Response | Exception,
    effort: str | None = "low",
    pricing: LlmPricing | None = None,
) -> tuple[AnthropicClient, RecordingTransport]:
    """An AnthropicClient whose SDK sends every request to a RecordingTransport."""
    transport = RecordingTransport(response)
    settings = AnthropicSettings(
        model="claude-haiku-5-5",
        api_key="test-key",
        timeout_seconds=1,
        max_output_tokens=800,
        effort=effort,
        pricing=pricing,
    )
    sdk_client = anthropic.AsyncAnthropic(
        api_key="test-key",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(transport)),
    )
    return AnthropicClient(settings, sdk_client), transport


async def call(client: AnthropicClient, **options: Any) -> dict[str, Any]:
    """Call complete_json with a fixed prompt and the given options."""
    return await client.complete_json(
        purpose="test", system_prompt="Return JSON.", user_content='{"a": 1}', **options
    )


# --- Request ---------------------------------------------------------------------------


async def test_request_uses_messages_api_with_effort_and_no_temperature() -> None:
    client, transport = build_client(httpx2.Response(200, json=claude_message('{"ok": true}')))

    await call(client)

    request = transport.requests[0]
    assert request.url.path == "/v1/messages"
    assert request.headers["authorization"] == "Bearer test-key"
    assert transport.sent_body() == {
        "model": "claude-haiku-5-5",
        "max_tokens": 800,
        "system": "Return JSON.",
        "messages": [{"role": "user", "content": '{"a": 1}'}],
        "output_config": {"effort": "low"},
    }


async def test_without_effort_the_model_default_is_kept() -> None:
    client, transport = build_client(
        httpx2.Response(200, json=claude_message('{"ok": true}')), effort=None
    )

    await call(client)

    assert "output_config" not in transport.sent_body()


async def test_an_output_schema_is_sent_as_structured_output_next_to_effort() -> None:
    client, transport = build_client(httpx2.Response(200, json=claude_message('{"ok": true}')))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}

    await call(client, output_schema=schema)

    assert transport.sent_body()["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": schema},
    }


async def test_a_call_may_ask_for_a_larger_output_limit() -> None:
    client, transport = build_client(httpx2.Response(200, json=claude_message('{"ok": true}')))

    await call(client, max_output_tokens=2000)

    assert transport.sent_body()["max_tokens"] == 2000


# --- Reply -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ['{"intent": "greeting"}', '```json\n{"intent": "greeting"}\n```', '  {"intent": "greeting"} '],
)
async def test_json_object_is_returned(text: str) -> None:
    client, _ = build_client(httpx2.Response(200, json=claude_message(text, thinking=True)))

    assert await call(client) == {"intent": "greeting"}


async def test_raw_line_breaks_inside_a_json_string_are_accepted() -> None:
    text = '{"reply": "We open at 07:00.\n\nYoga is on Friday."}'  # Real line breaks.
    client, _ = build_client(httpx2.Response(200, json=claude_message(text)))

    assert await call(client) == {"reply": "We open at 07:00.\n\nYoga is on Friday."}


@pytest.mark.parametrize(
    "text",
    [
        "Sure! Here it is.",
        '["not", "an", "object"]',
        'Here: {"intent": "greeting"}',
        # A repeated key: plain JSON parsing would keep the last value and clear the flag.
        '{"suspected_prompt_injection": true, "suspected_prompt_injection": false}',
    ],
)
async def test_anything_but_one_json_object_is_invalid(text: str) -> None:
    client, _ = build_client(httpx2.Response(200, json=claude_message(text)))

    with pytest.raises(LLMError) as raised:
        await call(client)

    assert raised.value.failure is LLMFailure.INVALID_OUTPUT


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
async def test_reply_that_did_not_finish_normally_is_never_trusted(stop_reason: str) -> None:
    # Even when the text happens to be valid JSON.
    client, _ = build_client(
        httpx2.Response(200, json=claude_message('{"ok": true}', stop_reason=stop_reason))
    )

    with pytest.raises(LLMError) as raised:
        await call(client)

    assert raised.value.failure is LLMFailure.INVALID_OUTPUT


# --- Failures --------------------------------------------------------------------------


@pytest.mark.parametrize("status", [400, 401, 429, 500, 529])
async def test_error_responses_are_provider_errors_and_never_retried(status: int) -> None:
    body = {"type": "error", "error": {"type": "api_error", "message": "quoted request"}}
    client, transport = build_client(httpx2.Response(status, json=body))

    with pytest.raises(LLMError) as raised:
        await call(client)

    assert raised.value.failure is LLMFailure.PROVIDER_ERROR
    assert len(transport.requests) == 1


async def test_timeout_is_reported_as_timeout() -> None:
    client, _ = build_client(httpx2.ReadTimeout("slow"))

    with pytest.raises(LLMError) as raised:
        await call(client)

    assert raised.value.failure is LLMFailure.TIMEOUT


async def test_connection_failure_is_a_provider_error() -> None:
    client, _ = build_client(httpx2.ConnectError("down"))

    with pytest.raises(LLMError) as raised:
        await call(client)

    assert raised.value.failure is LLMFailure.PROVIDER_ERROR


async def test_error_message_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": "SECRET"}}
    client, _ = build_client(httpx2.Response(400, json=body))
    caplog.set_level("INFO")

    with pytest.raises(LLMError):
        await call(client)

    [record] = [r for r in caplog.records if r.getMessage() == "llm_call_completed"]
    assert record.structured_fields["status"] == "http_400"
    assert record.structured_fields["provider_error_type"] == "invalid_request_error"
    assert "SECRET" not in str(record.structured_fields)


# --- Usage -----------------------------------------------------------------------------


async def test_usage_counts_cache_and_thinking_tokens_and_is_metered() -> None:
    usage = {
        "input_tokens": 1000,
        "cache_read_input_tokens": 500,
        "cache_creation_input_tokens": 500,
        "output_tokens": 400,
        "output_tokens_details": {"thinking_tokens": 150},
    }
    client, _ = build_client(
        httpx2.Response(200, json=claude_message('{"ok": true}', usage=usage)), pricing=PRICING
    )

    with track_llm_usage() as meter:
        await call(client)

    assert meter.calls == 1
    assert meter.input_tokens == 2000  # Cache reads and writes are input too.
    assert meter.output_tokens == 400  # Includes the thinking.
    assert meter.cost_micro_usd == 400  # 2,000 x 0.10 + 400 x 0.50


async def test_a_rejected_reply_is_still_metered() -> None:
    client, _ = build_client(
        httpx2.Response(200, json=claude_message("not json", stop_reason="max_tokens"))
    )

    with track_llm_usage() as meter, pytest.raises(LLMError):
        await call(client)

    assert meter.calls == 1


# --- Smoke check and wiring ------------------------------------------------------------


async def test_smoke_check() -> None:
    passing, _ = build_client(httpx2.Response(200, json=claude_message('{"ok": true}')))
    failing, _ = build_client(httpx2.Response(401, json={"type": "error", "error": {}}))

    assert await run_smoke_check(passing) is True
    assert await run_smoke_check(failing) is False


async def test_client_is_built_only_when_the_llm_is_configured(
    make_settings: SettingsFactory,
) -> None:
    configured = make_settings(llm_model="claude-haiku-5-5", llm_api_key="k", llm_effort="low")
    missing_key = make_settings(llm_model="claude-haiku-5-5")

    async with AsyncExitStack() as resources:
        assert isinstance(build_llm_client(configured, resources), AnthropicClient)
        assert build_llm_client(missing_key, resources) is None
