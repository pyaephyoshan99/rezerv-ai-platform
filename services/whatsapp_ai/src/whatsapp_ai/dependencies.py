"""Builds the service's real dependencies from settings and wires the pipeline.

Production builds everything here during the app lifespan. Tests pass a
`ServiceDependencies` with fakes from services/whatsapp_ai/tests/fakes instead.
"""

import functools
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from rezerv_common.mcp_transport import bearer_transport_factory
from rezerv_common.structured_logging import log_fields
from whatsapp_ai.config import Settings, StudioConfigSource
from whatsapp_ai.integrations.business_tools import BusinessTools
from whatsapp_ai.integrations.mcp_business_tools import McpBusinessTools, load_approved_tools
from whatsapp_ai.integrations.mcp_client import ApprovedTool, McpClient
from whatsapp_ai.integrations.mcp_studio_config import McpStudioConfigProvider
from whatsapp_ai.integrations.studio_config import CachedStudioConfigProvider, StudioConfigProvider
from whatsapp_ai.llm.anthropic_client import AnthropicClient, AnthropicSettings, build_sdk_client
from whatsapp_ai.llm.classifier import IntentClassifier
from whatsapp_ai.llm.client import LLMClient, run_smoke_check
from whatsapp_ai.llm.reply_generator import GroundedReplyGenerator
from whatsapp_ai.llm.usage import LlmPricing
from whatsapp_ai.localization.copy_translator import CopyTranslator
from whatsapp_ai.localization.fixed_text_translations import FixedTextTranslations
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.orchestration.conversation_graph import ConversationGraph
from whatsapp_ai.orchestration.llm_limits import LlmLimits
from whatsapp_ai.orchestration.orchestrator import Orchestrator, OrchestratorSettings
from whatsapp_ai.orchestration.turn_context import FeatureFlags
from whatsapp_ai.readiness import DependencyCheck, ReadinessProbe, RequiredComponent
from whatsapp_ai.storage.conversation_store import ConversationStore
from whatsapp_ai.storage.store_factory import open_conversation_store

logger = logging.getLogger(__name__)


@dataclass
class ServiceDependencies:
    """Everything the message pipeline needs. Any missing part means "not ready"."""

    store: ConversationStore | None = None
    studio_config: StudioConfigProvider | None = None
    llm_client: LLMClient | None = None
    business_tools: BusinessTools | None = None
    mcp_client: McpClient | None = None
    # The tool contracts readiness verifies against the server's catalog.
    approved_tools: list[ApprovedTool] = field(default_factory=list)


async def build_dependencies(settings: Settings, resources: AsyncExitStack) -> ServiceDependencies:
    """Build the store, LLM client, MCP client, business tools and studio policy source.

    Each part is built only when its settings are present; a missing part stays None and
    leaves the service not ready. Business tools and the MCP studio source need MCP_URL and
    the approved tool contracts (MCP_APPROVED_TOOLS_FILE). Clean-up of the store and HTTP
    client is registered on `resources`, so it runs when the app lifespan ends.
    """
    store = await open_conversation_store(settings)
    if store is not None:
        resources.push_async_callback(store.close)

    llm_client = build_llm_client(settings, resources)

    mcp_client = None
    approved_tools: list[ApprovedTool] = []
    if settings.mcp_url:
        # Bearer is the only MCP auth mode (MCP_AUTH_MODE is validated in config.py); the
        # token may be empty for a local server without auth.
        token = settings.mcp_auth_token.get_secret_value() if settings.mcp_auth_token else None
        if settings.mcp_approved_tools_file:
            approved_tools = load_approved_tools(Path(settings.mcp_approved_tools_file))
            logger.info(
                "mcp_approved_tools_loaded",
                extra=log_fields(tools=",".join(tool.name for tool in approved_tools)),
            )
        mcp_client = McpClient(
            bearer_transport_factory(settings.mcp_url, token, settings.mcp_timeout_seconds),
            timeout_seconds=settings.mcp_timeout_seconds,
            catalog_cache_seconds=settings.mcp_catalog_cache_seconds,
            required_toolset_version=settings.mcp_required_toolset_version,
            approved_tools=approved_tools,
        )

    business_tools = None
    if mcp_client is not None and approved_tools:
        business_tools = McpBusinessTools(mcp_client, approved_tools)

    return ServiceDependencies(
        store=store,
        llm_client=llm_client,
        mcp_client=mcp_client,
        business_tools=business_tools,
        approved_tools=approved_tools,
        studio_config=build_studio_config_provider(settings, mcp_client, approved_tools),
    )


def build_studio_config_provider(
    settings: Settings, mcp_client: McpClient | None, approved_tools: list[ApprovedTool]
) -> StudioConfigProvider | None:
    """The configured studio policy source, or None when it is not available.

    STUDIO_CONFIG_SOURCE=mcp reads the approved get_studio_profile tool. The Rezerv API
    source is not implemented (docs/decisions-and-open-questions.md, D-05); without a source
    the service stays not ready.
    """
    source = settings.studio_config_source
    if source is StudioConfigSource.MCP:
        profile_tool = next(
            (
                tool
                for tool in approved_tools
                if tool.operation is BusinessOperation.GET_STUDIO_PROFILE
            ),
            None,
        )
        if mcp_client is not None and profile_tool is not None:
            return McpStudioConfigProvider(mcp_client, profile_tool)
    if source is not None:
        logger.warning("studio_config_source_unavailable", extra=log_fields(source=source.value))
    return None


def build_llm_client(settings: Settings, resources: AsyncExitStack) -> LLMClient | None:
    """Return the Claude client, or None when the LLM is not configured.

    Closing its HTTP connections is registered on `resources`.
    """
    if not settings.is_llm_configured:
        return None
    client_settings = llm_settings(settings)
    sdk_client = build_sdk_client(client_settings)
    resources.push_async_callback(sdk_client.close)
    return AnthropicClient(client_settings, sdk_client)


def llm_settings(settings: Settings) -> AnthropicSettings:
    """Copy the LLM settings into the Claude client's settings object.

    Call only when `settings.is_llm_configured` is true; the API key must be set.
    """
    return AnthropicSettings(
        model=settings.llm_model,
        api_key=settings.llm_api_key.get_secret_value(),
        timeout_seconds=settings.llm_timeout_seconds,
        max_output_tokens=settings.llm_max_output_tokens,
        effort=settings.llm_effort,
        base_url=settings.llm_base_url,
        pricing=llm_pricing(settings),
    )


def llm_pricing(settings: Settings) -> LlmPricing | None:
    """Return the token prices used to estimate cost, or None when they are not set."""
    input_price = settings.llm_input_price_per_million
    output_price = settings.llm_output_price_per_million
    if input_price is None or output_price is None:
        return None
    return LlmPricing(input_usd_per_million=input_price, output_usd_per_million=output_price)


async def build_readiness_probe(settings: Settings, wired: ServiceDependencies) -> ReadinessProbe:
    """Register a readiness check for every dependency that was built.

    Components that were not built get no check, so the probe reports them missing. When
    LLM_STARTUP_SMOKE_CHECK is on, the LLM is called once here and its result is reused by
    every later probe; probes themselves never call the LLM.
    """
    probe = ReadinessProbe()
    if wired.store is not None:
        # ping() also migrates the schema on first use (SqlConversationStore.ensure_schema).
        probe.register(RequiredComponent.CONVERSATION_STORE, wired.store.ping)
    if wired.studio_config is not None:
        probe.register(
            RequiredComponent.STUDIO_CONFIG,
            wired.studio_config.is_available,
            timeout_seconds=settings.mcp_timeout_seconds,
        )
    if wired.llm_client is not None:
        llm_ready = True
        if settings.llm_startup_smoke_check:
            llm_ready = await run_smoke_check(wired.llm_client)
            logger.info("llm_smoke_check", extra=log_fields(passed=llm_ready))
        # The startup result is reused: a probe never calls the LLM.
        probe.register(RequiredComponent.LLM, _fixed_result(llm_ready))
    if wired.mcp_client is not None:
        probe.register(
            RequiredComponent.MCP_TOOL_CATALOG,
            functools.partial(wired.mcp_client.catalog_is_verified, wired.approved_tools),
            timeout_seconds=settings.mcp_timeout_seconds,
        )
    elif wired.business_tools is not None:
        # Injected business tools (tests) have no MCP catalog to verify.
        probe.register(RequiredComponent.MCP_TOOL_CATALOG, _fixed_result(True))
    return probe


def _fixed_result(ready: bool) -> DependencyCheck:
    """Return a readiness check that always reports `ready`."""

    async def check() -> bool:
        """Report the fixed result."""
        return ready

    return check


def build_orchestrator(settings: Settings, wired: ServiceDependencies) -> Orchestrator | None:
    """Wire the message pipeline, or return None when a required dependency is missing.

    The store, studio policy source and LLM client are required. Without them the message
    endpoint answers 503 not_ready. Business tools are optional.
    """
    if wired.store is None or wired.studio_config is None or wired.llm_client is None:
        return None
    studio_config = CachedStudioConfigProvider(
        wired.studio_config, settings.studio_config_cache_seconds
    )
    conversation_graph = ConversationGraph(
        IntentClassifier(wired.llm_client),
        GroundedReplyGenerator(wired.llm_client),
        FixedTextTranslations(CopyTranslator(wired.llm_client), wired.store),
    )
    return Orchestrator(
        store=wired.store,
        studio_config=studio_config,
        conversation_graph=conversation_graph,
        business_tools=wired.business_tools,
        settings=OrchestratorSettings(
            decision_timeout_seconds=settings.ai_request_timeout_seconds,
            lease_wait_seconds=settings.conversation_lock_timeout_seconds,
            workflow_session_ttl=timedelta(seconds=settings.workflow_session_ttl_seconds),
            booking_horizon_days=settings.booking_horizon_days,
            flags=FeatureFlags(
                booking_writes=settings.enable_booking_writes,
                cancellation_writes=settings.enable_cancellation_writes,
                credit_checkout=settings.enable_credit_checkout,
                lead_capture=settings.enable_lead_capture,
            ),
            llm_limits=llm_limits(settings),
        ),
    )


def llm_limits(settings: Settings) -> LlmLimits:
    """Return the LLM limits from settings; the daily budget is converted to micro-dollars."""
    budget = settings.studio_daily_llm_budget_usd
    return LlmLimits(
        messages_per_minute=settings.llm_rate_limit_per_minute,
        messages_per_hour=settings.llm_rate_limit_per_hour,
        messages_per_day=settings.llm_rate_limit_per_day,
        studio_daily_budget_micro_usd=int(budget * 1_000_000) if budget is not None else None,
    )
