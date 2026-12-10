"""Settings validation (config.py): required values, deployed-environment rules, limits."""

import pytest

from services.whatsapp_ai.tests.conftest import VALID_GATEWAY_TOKEN, SettingsFactory
from whatsapp_ai.config import AppEnvironment, ConfigurationError, InternalApiAuthMode, Settings
from whatsapp_ai.dependencies import llm_limits
from whatsapp_ai.orchestration.llm_limits import LlmLimits

COMPLETE_PRODUCTION_SETTINGS: dict[str, object] = {
    "app_env": "production",
    "internal_api_token": VALID_GATEWAY_TOKEN,
    "database_url": "postgresql://orchestrator:secret@db.internal:5432/orchestrator",
    "llm_model": "test-model",
    "llm_api_key": "test-llm-key",
    "mcp_url": "https://mcp.example.invalid/mcp",
    "mcp_auth_mode": "bearer",
    "mcp_auth_token": "test-mcp-token",
    "studio_config_source": "mcp",
    "mcp_approved_tools_file": "config/mcp_approved_tools.json",
    "llm_input_price_per_million": "0.10",
    "llm_output_price_per_million": "0.50",
    "studio_daily_llm_budget_usd": "5",
}


def test_defaults_are_valid_for_development(make_settings: SettingsFactory) -> None:
    settings = make_settings(app_env="development", internal_api_token=None)

    assert settings.app_env is AppEnvironment.DEVELOPMENT
    assert settings.internal_api_auth_mode is InternalApiAuthMode.TOKEN
    assert settings.llm_effort is None
    assert not settings.enable_booking_writes


def test_complete_production_settings_are_accepted(make_settings: SettingsFactory) -> None:
    settings = make_settings(**COMPLETE_PRODUCTION_SETTINGS)

    assert settings.is_deployed_environment
    assert settings.is_llm_configured


def test_short_gateway_token_is_rejected(make_settings: SettingsFactory) -> None:
    with pytest.raises(ConfigurationError, match="at least 32 characters"):
        make_settings(internal_api_token="too-short")


@pytest.mark.parametrize("app_env", ["staging", "production"])
def test_disabled_authentication_is_rejected_outside_local_environments(
    make_settings: SettingsFactory, app_env: str
) -> None:
    with pytest.raises(ConfigurationError, match="disabled is allowed only"):
        make_settings(
            **{**COMPLETE_PRODUCTION_SETTINGS, "app_env": app_env},
            internal_api_auth_mode="disabled",
        )


def test_disabled_authentication_is_allowed_in_test(make_settings: SettingsFactory) -> None:
    settings = make_settings(internal_api_auth_mode="disabled", internal_api_token=None)

    assert settings.internal_api_auth_mode is InternalApiAuthMode.DISABLED


@pytest.mark.parametrize(
    ("missing_setting", "expected_problem"),
    [
        ("internal_api_token", "INTERNAL_API_TOKEN is required"),
        ("database_url", "DATABASE_URL is required"),
        ("llm_api_key", "LLM_MODEL and LLM_API_KEY are required"),
        ("mcp_url", "MCP_URL is required"),
        ("studio_config_source", "STUDIO_CONFIG_SOURCE is required"),
        ("mcp_auth_mode", "MCP_AUTH_MODE is required"),
        ("studio_daily_llm_budget_usd", "STUDIO_DAILY_LLM_BUDGET_USD is required"),
    ],
)
def test_production_requires_real_integrations(
    make_settings: SettingsFactory, missing_setting: str, expected_problem: str
) -> None:
    production_settings = {**COMPLETE_PRODUCTION_SETTINGS, missing_setting: None}

    with pytest.raises(ConfigurationError, match=expected_problem):
        make_settings(**production_settings)


@pytest.mark.parametrize(
    ("setting_name", "plain_http_url", "expected_problem"),
    [
        ("llm_base_url", "http://llm.example.invalid/v1", "LLM_BASE_URL must use https"),
        ("mcp_url", "http://mcp.example.invalid/mcp", "MCP_URL must use https"),
    ],
)
def test_production_requires_https_integrations(
    make_settings: SettingsFactory,
    setting_name: str,
    plain_http_url: str,
    expected_problem: str,
) -> None:
    with pytest.raises(ConfigurationError, match=expected_problem):
        make_settings(**{**COMPLETE_PRODUCTION_SETTINGS, setting_name: plain_http_url})


def test_sqlite_is_rejected_in_production(make_settings: SettingsFactory) -> None:
    with pytest.raises(ConfigurationError, match="DATABASE_URL must be postgresql"):
        make_settings(**{**COMPLETE_PRODUCTION_SETTINGS, "database_url": "sqlite:///state.db"})


def test_sqlite_is_allowed_in_development(make_settings: SettingsFactory) -> None:
    settings = make_settings(app_env="development", database_url="sqlite:///state.db")

    assert settings.database_url is not None


@pytest.mark.parametrize("database_url", ["sqlite://state.db", "sqlite:///", "sqlite:state.db"])
def test_malformed_sqlite_url_is_a_clear_configuration_error(
    make_settings: SettingsFactory, database_url: str
) -> None:
    with pytest.raises(ConfigurationError, match="DATABASE_URL for SQLite must look like"):
        make_settings(app_env="development", database_url=database_url)


def test_unknown_database_scheme_is_rejected(make_settings: SettingsFactory) -> None:
    with pytest.raises(ConfigurationError, match="DATABASE_URL must be postgresql"):
        make_settings(database_url="mysql://user:pass@host/db")


def test_claim_lease_must_outlive_decision_deadline_and_lock_wait(
    make_settings: SettingsFactory,
) -> None:
    with pytest.raises(ConfigurationError, match="MESSAGE_CLAIM_LEASE_SECONDS must exceed"):
        make_settings(
            ai_request_timeout_seconds=20,
            conversation_lock_timeout_seconds=5,
            message_claim_lease_seconds=25,
        )


@pytest.mark.parametrize(
    "write_flag",
    [
        "enable_booking_writes",
        "enable_cancellation_writes",
        "enable_credit_checkout",
        "enable_lead_capture",
    ],
)
def test_write_flags_cannot_be_enabled_without_approved_tools(
    make_settings: SettingsFactory, write_flag: str
) -> None:
    with pytest.raises(ConfigurationError, match="require approved MCP write tools"):
        make_settings(**{write_flag: True})


@pytest.mark.parametrize(
    "write_flag",
    [
        "enable_booking_writes",
        "enable_cancellation_writes",
        "enable_credit_checkout",
        "enable_lead_capture",
    ],
)
def test_write_flags_are_allowed_with_approved_tools(
    make_settings: SettingsFactory, write_flag: str
) -> None:
    settings = make_settings(
        mcp_url="http://127.0.0.1:8003/mcp",
        mcp_approved_tools_file="dev/mcp_approved_tools.json",
        **{write_flag: True},
    )

    assert getattr(settings, write_flag)


def test_studio_config_from_mcp_needs_the_approved_tools(make_settings: SettingsFactory) -> None:
    with pytest.raises(ConfigurationError, match="requires MCP_URL and MCP_APPROVED_TOOLS_FILE"):
        make_settings(studio_config_source="mcp", mcp_url="http://127.0.0.1:8003/mcp")


def test_configuration_errors_never_contain_secret_values(
    make_settings: SettingsFactory,
) -> None:
    leaked_secret = "short-secret-value"

    with pytest.raises(ConfigurationError) as error:
        make_settings(internal_api_token=leaked_secret, app_port="not-a-port")

    assert leaked_secret not in str(error.value)
    assert "not-a-port" not in str(error.value)
    assert "APP_PORT" in str(error.value)


def test_empty_environment_value_means_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_EFFORT", "")
    monkeypatch.setenv("APP_ENV", "test")

    settings = Settings(_env_file=None)

    assert settings.llm_effort is None


def test_settings_are_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("LLM_EFFORT", "low")
    monkeypatch.setenv("LLM_MAX_OUTPUT_TOKENS", "2000")

    settings = Settings(_env_file=None)

    assert settings.llm_effort == "low"
    assert settings.llm_max_output_tokens == 2000


def test_production_needs_no_llm_base_url(make_settings: SettingsFactory) -> None:
    settings = make_settings(**COMPLETE_PRODUCTION_SETTINGS)

    assert settings.llm_base_url is None
    assert settings.is_llm_configured


def test_llm_rate_limits_default_to_ten_a_minute_sixty_an_hour_and_a_hundred_a_day(
    make_settings: SettingsFactory,
) -> None:
    limits = llm_limits(make_settings())

    assert limits == LlmLimits(
        messages_per_minute=10,
        messages_per_hour=60,
        messages_per_day=100,
        studio_daily_budget_micro_usd=None,
    )


def test_studio_daily_budget_is_converted_to_micro_dollars(make_settings: SettingsFactory) -> None:
    settings = make_settings(
        studio_daily_llm_budget_usd="2.50",
        llm_input_price_per_million="0.10",
        llm_output_price_per_million="0.50",
    )

    assert llm_limits(settings).studio_daily_budget_micro_usd == 2_500_000


def test_studio_daily_budget_needs_llm_prices(make_settings: SettingsFactory) -> None:
    with pytest.raises(ConfigurationError, match="STUDIO_DAILY_LLM_BUDGET_USD requires"):
        make_settings(studio_daily_llm_budget_usd="5")


def test_hourly_rate_limit_must_not_be_below_the_minute_limit(
    make_settings: SettingsFactory,
) -> None:
    with pytest.raises(ConfigurationError, match="LLM_RATE_LIMIT_PER_HOUR"):
        make_settings(llm_rate_limit_per_minute=20, llm_rate_limit_per_hour=10)


def test_daily_rate_limit_must_not_be_below_the_hour_limit(make_settings: SettingsFactory) -> None:
    with pytest.raises(ConfigurationError, match="LLM_RATE_LIMIT_PER_DAY"):
        make_settings(llm_rate_limit_per_hour=60, llm_rate_limit_per_day=50)
