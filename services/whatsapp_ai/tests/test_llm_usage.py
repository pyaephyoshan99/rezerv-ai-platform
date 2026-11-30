"""Token usage, cost estimation and per-message totals (monitoring only)."""

from decimal import Decimal

import pytest

from services.whatsapp_ai.tests.conftest import SettingsFactory
from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.config import ConfigurationError
from whatsapp_ai.llm.usage import LlmPricing, TokenUsage, record_call_usage, track_llm_usage
from whatsapp_ai.models.responses import LlmUsage

pytestmark = pytest.mark.anyio

# Example prices only; real prices come from settings.
PRICING = LlmPricing(input_usd_per_million=Decimal("0.10"), output_usd_per_million=Decimal("0.50"))

USAGE = TokenUsage(
    input_tokens=2000, output_tokens=400, cached_input_tokens=1024, thinking_tokens=128
)


def test_cost_is_whole_micro_dollars_rounded_up() -> None:
    # 2,000 x 0.10 + 400 x 0.50 = 400 micro-dollars exactly.
    assert PRICING.cost_micro_usd(TokenUsage(input_tokens=2000, output_tokens=400)) == 400
    # 3 x 0.10 = 0.3 micro-dollars rounds up to 1.
    assert PRICING.cost_micro_usd(TokenUsage(input_tokens=3, output_tokens=0)) == 1


def test_call_usage_is_returned_as_log_fields() -> None:
    assert record_call_usage("test-model", USAGE, PRICING) == {
        "input_tokens": 2000,
        "cached_input_tokens": 1024,
        "output_tokens": 400,
        "thinking_tokens": 128,
        "cost_micro_usd": 400,
    }


def test_cost_is_left_out_without_pricing() -> None:
    assert record_call_usage("test-model", USAGE, pricing=None)["cost_micro_usd"] is None


def test_calls_inside_a_meter_are_added_up() -> None:
    with track_llm_usage() as meter:
        record_call_usage("test-model", USAGE, PRICING)
        record_call_usage("test-model", USAGE, PRICING)

    assert meter.log_fields() == {
        "llm_calls": 2,
        "llm_input_tokens": 4000,
        "llm_output_tokens": 800,
        "llm_cost_micro_usd": 800,
    }


def test_response_usage_carries_the_estimated_cost_in_usd() -> None:
    with track_llm_usage() as meter:
        record_call_usage("test-model", USAGE, PRICING)
        record_call_usage("test-model", USAGE, PRICING)

    assert meter.summary() == LlmUsage(
        model="test-model",
        calls=2,
        input_tokens=4000,
        output_tokens=800,
        estimated_cost_usd=0.0008,
    )


def test_response_usage_has_no_cost_without_pricing() -> None:
    with track_llm_usage() as meter:
        record_call_usage("test-model", USAGE, pricing=None)

    summary = meter.summary()
    assert summary is not None
    assert summary.estimated_cost_usd is None


def test_calls_outside_a_meter_are_not_counted() -> None:
    record_call_usage("test-model", USAGE, PRICING)  # e.g. the startup smoke check

    with track_llm_usage() as meter:
        pass

    assert meter.calls == 0


async def test_message_log_reports_the_totals_of_every_call_in_the_turn(
    harness: OrchestratorHarness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    harness.llm.usage_per_call = TokenUsage(input_tokens=1200, output_tokens=150)
    harness.llm.classifications.append(classification("business_hours"))
    harness.llm.replies.append({"reply": "We open at 05:00 daily.", "fact_ids": ["hours_0"]})

    response = await harness.send("When do you open?")

    [record] = [r for r in caplog.records if r.getMessage() == "message_processed"]
    assert record.structured_fields["llm_calls"] == 2
    assert record.structured_fields["llm_input_tokens"] == 2400
    assert record.structured_fields["llm_output_tokens"] == 300
    assert response.llm_usage == LlmUsage(
        model="test-model", calls=2, input_tokens=2400, output_tokens=300
    )


async def test_a_retried_message_returns_the_same_usage(harness: OrchestratorHarness) -> None:
    harness.llm.usage_per_call = TokenUsage(input_tokens=1200, output_tokens=150)
    harness.llm.classifications.append(classification("business_hours"))
    harness.llm.replies.append({"reply": "We open at 05:00 daily.", "fact_ids": ["hours_0"]})
    request = harness.build_request("When do you open?")

    first = await harness.orchestrator.process(request)
    retried = await harness.orchestrator.process(request)

    assert retried.llm_usage == first.llm_usage
    assert harness.llm.purposes() == ["classification", "reply_generation"]


async def test_commands_use_no_tokens(
    harness: OrchestratorHarness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    harness.llm.usage_per_call = TokenUsage(input_tokens=1200, output_tokens=150)

    response = await harness.send("MENU")

    assert response.llm_usage is None
    [record] = [r for r in caplog.records if r.getMessage() == "message_processed"]
    assert record.structured_fields["llm_calls"] == 0
    assert record.structured_fields["llm_cost_micro_usd"] is None


def test_prices_must_be_set_together(make_settings: SettingsFactory) -> None:
    with pytest.raises(ConfigurationError, match="must be set together"):
        make_settings(llm_input_price_per_million="0.10")

    settings = make_settings(
        llm_input_price_per_million="0.10", llm_output_price_per_million="0.50"
    )
    assert settings.llm_output_price_per_million == Decimal("0.50")
