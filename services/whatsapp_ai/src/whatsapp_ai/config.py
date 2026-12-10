"""Application settings loaded from the environment and validated at startup.

Invalid settings stop the process with a clear message. Optional integrations that are
simply not configured (in development) leave the service running but not ready; they
are never replaced with substitutes.
"""

from decimal import Decimal
from enum import StrEnum
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from rezerv_common.settings import MINIMUM_API_TOKEN_LENGTH, ConfigurationError
from rezerv_common.sql import sqlite_path_from_url


class AppEnvironment(StrEnum):
    """Deployment environment (APP_ENV); staging and production get the strict rules."""

    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class InternalApiAuthMode(StrEnum):
    """How the gateway authenticates to this service (INTERNAL_API_AUTH_MODE)."""

    TOKEN = "token"  # noqa: S105 - an auth mode name, not a credential.
    DISABLED = "disabled"  # Local development and tests only.


class StudioConfigSource(StrEnum):
    """Where trusted studio policy is loaded from (STUDIO_CONFIG_SOURCE)."""

    MCP = "mcp"  # The get_studio_profile tool (whatsapp_ai/integrations/mcp_studio_config.py).
    REZERV_API = "rezerv_api"  # Not implemented yet (D-05).


# This service's own settings file, relative to the repository root where commands run.
# Each service has its own, so services never read each other's settings or secrets.
# Docker Compose passes the same file to the container (docker-compose.yml).
SETTINGS_FILE = "services/whatsapp_ai/.env"


class Settings(BaseSettings):
    """Every setting the service reads, from environment variables or SETTINGS_FILE.

    Field names match the environment variables in lower case (APP_PORT is `app_port`).
    Cross-field rules are checked in `validate_settings`; use `load_settings` to build an
    instance so failures become a `ConfigurationError`.
    """

    model_config = SettingsConfigDict(
        env_file=SETTINGS_FILE,
        env_file_encoding="utf-8",
        # An empty variable means "not set", so optional values fall back to None.
        env_ignore_empty=True,
        extra="ignore",
        # Validation errors must never echo values such as tokens or database URLs.
        hide_input_in_errors=True,
    )

    # --- Application -------------------------------------------------------------
    app_env: AppEnvironment = AppEnvironment.DEVELOPMENT
    app_host: str = "0.0.0.0"  # noqa: S104 - the container must listen on all interfaces.
    app_port: int = Field(default=8001, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # --- Gateway authentication and request limits -------------------------------
    internal_api_auth_mode: InternalApiAuthMode = InternalApiAuthMode.TOKEN
    internal_api_token: SecretStr | None = None
    max_request_body_bytes: int = Field(default=32_768, ge=1_024)
    max_concurrent_requests: int = Field(default=100, ge=1)
    ai_request_timeout_seconds: float = Field(default=20, gt=0)

    # --- Persistence ---------------------------------------------------------------
    database_url: SecretStr | None = None
    workflow_session_ttl_seconds: int = Field(default=86_400, gt=0)
    message_dedup_retention_seconds: int = Field(default=604_800, gt=0)
    message_claim_lease_seconds: float = Field(default=30, gt=0)
    conversation_lock_timeout_seconds: float = Field(default=5, gt=0)
    conversation_max_messages: int = Field(default=10, ge=1, le=50)
    database_pool_max_size: int = Field(default=10, ge=1)
    cleanup_interval_seconds: float = Field(default=300, gt=0)

    # --- LLM (Claude through Anthropic's SDK) --------------------------------------
    # Empty uses Anthropic's API; set only to route through an approved proxy or gateway.
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: SecretStr | None = None
    llm_timeout_seconds: float = Field(default=30, gt=0)
    # Includes the model's thinking, so it must leave room for both.
    llm_max_output_tokens: int = Field(default=1500, ge=1)
    # Thinking effort (low, medium, high, xhigh, max); empty keeps the model default.
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    # Opt-in: send one tiny JSON request at startup to verify model compatibility.
    llm_startup_smoke_check: bool = False
    # USD per one million tokens, used only to log an estimated cost. Both or neither.
    llm_input_price_per_million: Decimal | None = Field(default=None, ge=0)
    llm_output_price_per_million: Decimal | None = Field(default=None, ge=0)

    # --- LLM limits (only messages that call the LLM count) --------------------------
    # Per conversation and clock minute / hour / studio-local day; a reached limit
    # silences the AI.
    llm_rate_limit_per_minute: int = Field(default=10, ge=1)
    llm_rate_limit_per_hour: int = Field(default=60, ge=1)
    llm_rate_limit_per_day: int = Field(default=100, ge=1)
    # Estimated LLM cost one studio may reach per studio-local day; empty means no cap.
    # Required in staging and production (5 USD is the agreed default). Needs the LLM
    # prices above, since the cost is estimated from them.
    studio_daily_llm_budget_usd: Decimal | None = Field(default=None, gt=0)

    # --- Rezerv MCP and studio configuration -------------------------------------
    mcp_url: str | None = None
    # The approved mechanism is still open (docs/decisions-and-open-questions.md, D-02);
    # "bearer" (a server-to-server token) is the only mechanism implemented so far.
    mcp_auth_mode: Literal["bearer"] | None = None
    mcp_auth_token: SecretStr | None = None
    mcp_timeout_seconds: float = Field(default=10, gt=0)
    mcp_required_toolset_version: str | None = None
    # The reviewed snapshot of the server's tool contracts (python -m
    # whatsapp_ai.cli.snapshot_mcp_tools). Without it no business tool is called. A
    # relative path is read from the working directory (the repository root).
    mcp_approved_tools_file: str | None = None
    studio_config_source: StudioConfigSource | None = None
    studio_config_cache_seconds: float = Field(default=60, ge=0)
    # How long a successful MCP tool catalog verification counts for readiness.
    mcp_catalog_cache_seconds: float = Field(default=300, gt=0)

    # --- Booking rules -------------------------------------------------------------
    # Furthest date a customer may ask to book. Pending Rezerv confirmation (D-05).
    booking_horizon_days: int = Field(default=30, ge=1, le=365)

    # --- Write feature flags (off until each write tool is approved) --------------
    enable_booking_writes: bool = False
    enable_cancellation_writes: bool = False
    enable_credit_checkout: bool = False
    enable_lead_capture: bool = False

    @property
    def is_deployed_environment(self) -> bool:
        """Staging and production get the strict rules; development and test do not."""
        return self.app_env in (AppEnvironment.STAGING, AppEnvironment.PRODUCTION)

    @property
    def is_llm_configured(self) -> bool:
        """Whether the LLM model and API key are set."""
        return bool(self.llm_model and self.llm_api_key)

    @model_validator(mode="after")
    def validate_settings(self) -> "Settings":
        """Check the rules that span several settings and report every problem at once.

        Raises:
            ValueError: One or more rules failed. The message lists each problem, separated
                by "; ", and names settings without their values.
        """
        problems: list[str] = []
        problems += self._authentication_problems()
        problems += self._timing_problems()
        problems += self._database_problems()
        problems += self._deployed_environment_problems()
        problems += self._write_flag_problems()
        problems += self._studio_config_problems()
        if self.mcp_auth_mode == "bearer" and self.mcp_auth_token is None:
            problems.append("MCP_AUTH_MODE=bearer requires MCP_AUTH_TOKEN")
        input_price_set = self.llm_input_price_per_million is not None
        if input_price_set != (self.llm_output_price_per_million is not None):
            problems.append(
                "LLM_INPUT_PRICE_PER_MILLION and LLM_OUTPUT_PRICE_PER_MILLION must be set together"
            )
        if self.studio_daily_llm_budget_usd is not None and not input_price_set:
            problems.append("STUDIO_DAILY_LLM_BUDGET_USD requires the LLM prices to be set")
        if self.llm_rate_limit_per_hour < self.llm_rate_limit_per_minute:
            problems.append("LLM_RATE_LIMIT_PER_HOUR must not be below LLM_RATE_LIMIT_PER_MINUTE")
        if self.llm_rate_limit_per_day < self.llm_rate_limit_per_hour:
            problems.append("LLM_RATE_LIMIT_PER_DAY must not be below LLM_RATE_LIMIT_PER_HOUR")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _authentication_problems(self) -> list[str]:
        """Check the gateway token: long enough, required in staging and production."""
        problems = []
        token = self.internal_api_token.get_secret_value() if self.internal_api_token else ""
        if token and len(token) < MINIMUM_API_TOKEN_LENGTH:
            problems.append(
                f"INTERNAL_API_TOKEN must be at least {MINIMUM_API_TOKEN_LENGTH} characters"
            )
        if (
            self.internal_api_auth_mode is InternalApiAuthMode.DISABLED
            and self.is_deployed_environment
        ):
            problems.append(
                "INTERNAL_API_AUTH_MODE=disabled is allowed only in development or test"
            )
        if (
            self.internal_api_auth_mode is InternalApiAuthMode.TOKEN
            and not token
            and self.is_deployed_environment
        ):
            problems.append("INTERNAL_API_TOKEN is required in staging and production")
        return problems

    def _timing_problems(self) -> list[str]:
        """Check that a message claim outlives the decision deadline plus the lock wait."""
        # A message claim must outlive the decision deadline plus the time spent waiting
        # for the conversation lock, or a slow request could be processed twice.
        minimum_claim_lease = self.ai_request_timeout_seconds + (
            self.conversation_lock_timeout_seconds
        )
        if self.message_claim_lease_seconds <= minimum_claim_lease:
            return [
                "MESSAGE_CLAIM_LEASE_SECONDS must exceed AI_REQUEST_TIMEOUT_SECONDS "
                "plus CONVERSATION_LOCK_TIMEOUT_SECONDS"
            ]
        return []

    def _database_problems(self) -> list[str]:
        """Check DATABASE_URL: PostgreSQL anywhere, SQLite only in development or test."""
        if self.database_url is None:
            return []
        scheme = urlsplit(self.database_url.get_secret_value()).scheme
        if scheme in ("postgresql", "postgres"):
            return []
        if scheme == "sqlite" and not self.is_deployed_environment:
            # The store's own parser, so a typo fails here, clearly, not at first use.
            try:
                path = sqlite_path_from_url(self.database_url.get_secret_value())
            except ValueError:
                path = ""
            if not path:
                return ["DATABASE_URL for SQLite must look like sqlite:///path/to/file.db"]
            return []
        return ["DATABASE_URL must be postgresql:// (sqlite:// only in development or test)"]

    def _deployed_environment_problems(self) -> list[str]:
        """Check that staging and production have every required dependency and limit.

        A database, the LLM, an https and authenticated MCP, a studio LLM budget and a
        studio config source.
        """
        if not self.is_deployed_environment:
            return []
        problems = []
        if self.database_url is None:
            problems.append("DATABASE_URL is required in staging and production")
        if not self.is_llm_configured:
            problems.append("LLM_MODEL and LLM_API_KEY are required")
        elif self.llm_base_url and not _is_https_url(self.llm_base_url):
            problems.append("LLM_BASE_URL must use https")
        if not self.mcp_url:
            problems.append("MCP_URL is required in staging and production")
        elif not _is_https_url(self.mcp_url):
            problems.append("MCP_URL must use https")
        if self.mcp_auth_mode is None:
            problems.append("MCP_AUTH_MODE is required in staging and production")
        if self.studio_daily_llm_budget_usd is None:
            # Without it one studio could run up unlimited LLM cost.
            problems.append("STUDIO_DAILY_LLM_BUDGET_USD is required in staging and production")
        if self.studio_config_source is None:
            problems.append("STUDIO_CONFIG_SOURCE is required in staging and production")
        return problems

    def _studio_config_problems(self) -> list[str]:
        """Studio policy from MCP needs the server and its approved tool contracts."""
        if self.studio_config_source is not StudioConfigSource.MCP:
            return []
        if not self.mcp_url or not self.mcp_approved_tools_file:
            return ["STUDIO_CONFIG_SOURCE=mcp requires MCP_URL and MCP_APPROVED_TOOLS_FILE"]
        return []

    def _write_flag_problems(self) -> list[str]:
        """A write feature flag needs approved MCP tools.

        Each write also needs its own approved tool at runtime: without it the operation is
        unsupported and the request goes to staff.
        """
        if self.mcp_url and self.mcp_approved_tools_file:
            return []
        enabled_flags = [
            name
            for name, enabled in (
                ("ENABLE_BOOKING_WRITES", self.enable_booking_writes),
                ("ENABLE_CANCELLATION_WRITES", self.enable_cancellation_writes),
                ("ENABLE_CREDIT_CHECKOUT", self.enable_credit_checkout),
                ("ENABLE_LEAD_CAPTURE", self.enable_lead_capture),
            )
            if enabled
        ]
        if enabled_flags:
            return [f"{', '.join(enabled_flags)} require approved MCP write tools"]
        return []


def _is_https_url(url: str | None) -> bool:
    """Whether `url` is set and uses https."""
    return bool(url) and urlsplit(url).scheme == "https"


def load_settings(**overrides: object) -> Settings:
    """Load settings, turning validation errors into a readable ConfigurationError."""
    try:
        return Settings(**overrides)
    except ValidationError as error:
        problems = [_describe_validation_error(detail) for detail in error.errors()]
        raise ConfigurationError("Invalid configuration: " + "; ".join(problems)) from None


def _describe_validation_error(detail: dict) -> str:
    """Turn one pydantic error into "FIELD_NAME: message" without the submitted value."""
    field_path = ".".join(str(part) for part in detail["loc"]).upper()
    message = detail["msg"].removeprefix("Value error, ")
    return f"{field_path}: {message}" if field_path else message
