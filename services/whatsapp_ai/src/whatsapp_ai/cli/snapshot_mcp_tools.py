r"""Operator command: snapshot the MCP server's tool contracts as the approved list.

    python -m whatsapp_ai.cli.snapshot_mcp_tools \
        --output services/whatsapp_ai/dev/mcp_approved_tools.json

Lists the tools of the server at MCP_URL (with MCP_AUTH_TOKEN) and writes the contracts
of the tools the orchestrator knows (one per business operation). Review the file, then
point MCP_APPROVED_TOOLS_FILE at it. The server's catalog is compared with it by
readiness (GET /ready) and before every tool call (verified at most
MCP_CATALOG_CACHE_SECONDS earlier), so a changed tool is never called.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from rezerv_common.mcp_transport import bearer_transport_factory
from whatsapp_ai.config import ConfigurationError, load_settings
from whatsapp_ai.integrations.mcp_client import McpClient
from whatsapp_ai.models.business import BusinessOperation


async def snapshot(output: Path) -> str:
    """Write the known tools' contracts to `output`; return a confirmation line.

    Raises:
        ConfigurationError: Settings are invalid or MCP_URL is not set.
    """
    settings = load_settings()
    if not settings.mcp_url:
        raise ConfigurationError("MCP_URL is not configured")
    token = settings.mcp_auth_token.get_secret_value() if settings.mcp_auth_token else None
    client = McpClient(
        bearer_transport_factory(settings.mcp_url, token, settings.mcp_timeout_seconds),
        timeout_seconds=settings.mcp_timeout_seconds,
        catalog_cache_seconds=settings.mcp_catalog_cache_seconds,
    )
    known = {operation.value for operation in BusinessOperation}
    contracts = [tool for tool in await client.list_tool_contracts() if tool["name"] in known]
    output.write_text(json.dumps(contracts, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    names = ", ".join(tool["name"] for tool in contracts)
    return f"Wrote {len(contracts)} tool contracts to {output}: {names}"


def main(arguments: list[str] | None = None) -> None:
    """Parse the command line and write the snapshot; exit with the reason on failure."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, required=True)
    parsed = parser.parse_args(arguments)
    try:
        print(asyncio.run(snapshot(parsed.output)))
    except ConfigurationError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
