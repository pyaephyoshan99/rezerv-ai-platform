"""Streamable HTTP transports for the Rezerv MCP server, shared by the services."""

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp.client.streamable_http import streamable_http_client

# Whatever mcp.Client accepts: a Transport in production, an in-process server in tests.
McpTargetFactory = Callable[[], Any]


def bearer_transport_factory(
    url: str, auth_token: str | None, timeout_seconds: float
) -> McpTargetFactory:
    """Streamable HTTP transport with a server-to-server bearer token (pending D-02)."""

    @asynccontextmanager
    async def transport() -> AsyncGenerator[Any]:
        """Open an HTTP client and the streamable HTTP streams over it."""
        headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=timeout_seconds) as http_client,
            streamable_http_client(url, http_client=http_client) as streams,
        ):
            yield streams

    return transport
