"""Reading a Rezerv MCP server's tool catalog.

A service checks that the server still lists the tools it reviewed, with exactly the
schemas it reviewed: `list_all_tools` follows every page of the listing, and
`canonical_schema` makes two equal schemas compare equal whatever their key order.
"""

import json
from typing import Any

from mcp import Client


async def list_all_tools(client: Client) -> dict[str, Any]:
    """Every tool the server lists, by name, following pages (never a cached listing)."""
    tools: dict[str, Any] = {}
    cursor: str | None = None
    while True:
        page = await client.list_tools(cursor=cursor, cache_mode="refresh")
        tools.update({tool.name: tool for tool in page.tools})
        cursor = page.next_cursor
        if not cursor:
            return tools


def canonical_schema(schema: dict[str, Any] | None) -> str:
    """The schema as canonical JSON, so equal schemas compare equal."""
    return json.dumps(schema, sort_keys=True, separators=(",", ":"))
