r"""Opt-in staging MCP read checks. Never runs in CI.

Blocked until Rezerv provides the staging endpoint, service credentials and the approved
tool contracts (docs/decisions-and-open-questions.md, D-01 to D-03). With the approved
contracts in MCP_APPROVED_TOOLS_FILE:

    RUN_STAGING_MCP_TESTS=1 MCP_URL=... MCP_AUTH_MODE=bearer MCP_AUTH_TOKEN=... \
        MCP_APPROVED_TOOLS_FILE=... uv run pytest services/whatsapp_ai/tests/live -m live
"""

import os
from pathlib import Path

import pytest

from rezerv_common.mcp_transport import bearer_transport_factory
from whatsapp_ai.config import load_settings
from whatsapp_ai.integrations.mcp_business_tools import load_approved_tools
from whatsapp_ai.integrations.mcp_client import McpClient

pytestmark = [
    pytest.mark.live,
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.environ.get("RUN_STAGING_MCP_TESTS") != "1", reason="set RUN_STAGING_MCP_TESTS=1"
    ),
]


async def test_staging_catalog_matches_approved_contracts() -> None:
    settings = load_settings()
    if not settings.mcp_approved_tools_file:
        pytest.skip("no approved MCP tool contracts yet (D-03)")
    approved_tools = load_approved_tools(Path(settings.mcp_approved_tools_file))
    token = settings.mcp_auth_token.get_secret_value() if settings.mcp_auth_token else None
    client = McpClient(
        bearer_transport_factory(settings.mcp_url, token, settings.mcp_timeout_seconds),
        timeout_seconds=settings.mcp_timeout_seconds,
        catalog_cache_seconds=settings.mcp_catalog_cache_seconds,
        required_toolset_version=settings.mcp_required_toolset_version,
    )

    verification = await client.verify_catalog(approved_tools)

    assert verification.is_verified, verification
