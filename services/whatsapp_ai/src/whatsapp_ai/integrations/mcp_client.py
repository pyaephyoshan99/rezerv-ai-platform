"""Rezerv MCP client: session lifecycle, auth, timeouts, retries and errors (FR-09).

What this module does NOT contain: Rezerv tool names or schemas. Those come only from
the reviewed snapshot of a server's list_tools() output (MCP_APPROVED_TOOLS_FILE, written
by cli/snapshot_mcp_tools.py; today the local MCP server's, until D-03 confirms Rezerv's)
and are passed in as `ApprovedTool` contracts. Without them no tool is called and the
service reports not ready.

Every tool call is gated on the catalog (review SEC-01): the tool must have been
verified unchanged on the server within MCP_CATALOG_CACHE_SECONDS, or it is verified
first. A missing or changed tool, a wrong toolset version or an unreachable catalog fails
the call closed, before anything is sent to the tool. One listing refreshes every
approved tool, so a call waits for a listing only when the cache is stale.

Each call opens a short-lived session. That is the simplest correct lifecycle; measure
real latency before adding a pooled session (spec section 9, Performance).
"""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx2
from mcp import Client, MCPError

from rezerv_common.mcp_catalog import canonical_schema, list_all_tools
from rezerv_common.mcp_transport import McpTargetFactory
from rezerv_common.structured_logging import log_fields
from whatsapp_ai.integrations.business_tools import BusinessToolError, BusinessToolErrorKind
from whatsapp_ai.models.business import BusinessOperation

logger = logging.getLogger(__name__)


MAX_READ_ATTEMPTS = 2  # One retry, for idempotent reads only.


@dataclass(frozen=True)
class ApprovedTool:
    """One approved MCP tool contract, copied from Rezerv's verified list_tools() output."""

    operation: BusinessOperation
    name: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    is_read_only: bool


@dataclass(frozen=True)
class CatalogVerification:
    """The outcome of comparing the server's tool catalog with the approved tools.

    `missing_tools` and `mismatched_tools` hold tool names; mismatched means the input schema
    (or an approved output schema) differs from the approved one.
    """

    is_verified: bool
    missing_tools: list[str] = field(default_factory=list)
    mismatched_tools: list[str] = field(default_factory=list)
    toolset_version_matches: bool = True


class McpClient:
    """Calls approved Rezerv MCP tools, opening a short-lived session per call.

    Args:
        target_factory: Builds what mcp.Client connects to, once per session.
        timeout_seconds: Limit for each whole call or catalog listing, and the read timeout.
        catalog_cache_seconds: How long a successful catalog verification counts as fresh.
        required_toolset_version: The server version the catalog must report; None skips it.
        approved_tools: Every tool this service may call. A call verifies them all at once,
            so one listing serves every tool until the cache expires.
        monotonic_clock: Clock for the verification cache; replaceable in tests.
    """

    def __init__(
        self,
        target_factory: McpTargetFactory,
        timeout_seconds: float,
        catalog_cache_seconds: float,
        required_toolset_version: str | None = None,
        approved_tools: list[ApprovedTool] | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._target_factory = target_factory
        self._timeout_seconds = timeout_seconds
        self._catalog_cache_seconds = catalog_cache_seconds
        self._required_toolset_version = required_toolset_version
        self._approved_tools = list(approved_tools or [])
        self._clock = monotonic_clock
        # When each tool was last verified unchanged, by name. Per tool, so a verified
        # get_studio_profile never vouches for another tool.
        self._verified_at: dict[str, float] = {}

    # --- Tool catalog verification -------------------------------------------------

    async def verify_catalog(self, approved_tools: list[ApprovedTool]) -> CatalogVerification:
        """Every approved tool must exist with exactly the approved schemas."""
        async with asyncio.timeout(self._timeout_seconds), self._open() as client:
            listed = await list_all_tools(client)
            server_version = client.server_info.version if client.server_info else None

        missing = [tool.name for tool in approved_tools if tool.name not in listed]
        mismatched = [
            tool.name
            for tool in approved_tools
            if tool.name in listed
            and (
                canonical_schema(listed[tool.name].input_schema)
                != canonical_schema(tool.input_schema)
                or (
                    tool.output_schema is not None
                    and canonical_schema(listed[tool.name].output_schema)
                    != canonical_schema(tool.output_schema)
                )
            )
        ]
        # Where Rezerv publishes the toolset version is still open (D-03); the server
        # version reported at initialization is compared until that is confirmed.
        version_matches = (
            self._required_toolset_version is None
            or server_version == self._required_toolset_version
        )
        verification = CatalogVerification(
            is_verified=not missing and not mismatched and version_matches,
            missing_tools=missing,
            mismatched_tools=mismatched,
            toolset_version_matches=version_matches,
        )
        now = self._clock()
        for tool in approved_tools:
            if version_matches and tool.name in listed and tool.name not in mismatched:
                self._verified_at[tool.name] = now
            else:
                self._verified_at.pop(tool.name, None)
        if not version_matches:
            self._verified_at.clear()
        if not verification.is_verified:
            logger.warning(
                "mcp_catalog_verification_failed",
                extra=log_fields(
                    missing=",".join(missing),
                    mismatched=",".join(mismatched),
                    toolset_version_matches=version_matches,
                ),
            )
        return verification

    async def list_tool_contracts(self) -> list[dict[str, Any]]:
        """Return every tool the server lists as {name, input_schema, output_schema}.

        For writing the approved-tools snapshot (whatsapp_ai/cli/snapshot_mcp_tools.py).
        """
        async with asyncio.timeout(self._timeout_seconds), self._open() as client:
            listed = await list_all_tools(client)
        return [
            {
                "name": name,
                "input_schema": tool.input_schema,
                "output_schema": tool.output_schema,
            }
            for name, tool in sorted(listed.items())
        ]

    async def catalog_is_verified(self, approved_tools: list[ApprovedTool]) -> bool:
        """Readiness check: re-verifies only when the cached verification is stale."""
        if not approved_tools:
            return False  # Nothing approved yet: there is no business-tool capability.
        if all(self._is_fresh(tool) for tool in approved_tools):
            return True
        try:
            return (await self.verify_catalog(approved_tools)).is_verified
        except Exception:
            logger.warning("mcp_catalog_unreachable")
            return False

    def _is_fresh(self, tool: ApprovedTool) -> bool:
        """Whether the tool was verified unchanged within the cache time."""
        verified_at = self._verified_at.get(tool.name)
        return verified_at is not None and self._clock() - verified_at < self._catalog_cache_seconds

    async def _require_verified(self, tool: ApprovedTool) -> None:
        """Gate a call: the tool must be freshly verified, or is verified now.

        Raises:
            BusinessToolError: SCHEMA_MISMATCH when the tool is missing or changed, or the
                toolset version differs; TRANSPORT when the catalog cannot be read. Both
                with request_sent False: the tool itself was not called.
        """
        if self._is_fresh(tool):
            return
        tools = {item.name: item for item in [*self._approved_tools, tool]}
        try:
            await self.verify_catalog(list(tools.values()))
        except Exception:
            logger.warning("mcp_catalog_unreachable")
            raise BusinessToolError(
                BusinessToolErrorKind.TRANSPORT, tool.operation, request_sent=False
            ) from None
        if not self._is_fresh(tool):
            logger.warning("mcp_call_refused_unverified", extra=log_fields(tool=tool.name))
            raise BusinessToolError(
                BusinessToolErrorKind.SCHEMA_MISMATCH, tool.operation, request_sent=False
            )

    # --- Tool calls ------------------------------------------------------------------

    async def call_tool(self, tool: ApprovedTool, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call one approved tool and return its structured result.

        The tool's contract is verified first (`_require_verified`). Any failure other
        than the tool's own error answer clears its verification, so the next call checks
        the catalog again.

        Raises BusinessToolError for every failure. Reads are retried once on transport
        failures or timeouts; writes are never retried here.
        """
        attempts = MAX_READ_ATTEMPTS if tool.is_read_only else 1
        for attempt in range(1, attempts + 1):
            try:
                await self._require_verified(tool)
                return await self._call_once(tool, arguments)
            except BusinessToolError as error:
                if error.kind is not BusinessToolErrorKind.TOOL_ERROR:
                    self._verified_at.pop(tool.name, None)
                retryable = error.kind in (
                    BusinessToolErrorKind.TRANSPORT,
                    BusinessToolErrorKind.TIMEOUT,
                )
                if not retryable or attempt == attempts:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    async def _call_once(self, tool: ApprovedTool, arguments: dict[str, Any]) -> dict[str, Any]:
        """Make one tool call and log its name, status and latency.

        Raises:
            BusinessToolError: For a tool error, a non-dict result, a timeout, an HTTP or MCP
                protocol failure, or any other transport problem.
        """
        started_at = time.perf_counter()
        status = "ok"
        try:
            async with asyncio.timeout(self._timeout_seconds), self._open() as client:
                result = await client.call_tool(tool.name, arguments)
            if result.is_error:
                status = "tool_error"
                raise BusinessToolError(BusinessToolErrorKind.TOOL_ERROR, tool.operation)
            if not isinstance(result.structured_content, dict):
                status = "schema_mismatch"
                raise BusinessToolError(BusinessToolErrorKind.SCHEMA_MISMATCH, tool.operation)
            return result.structured_content
        except BusinessToolError:
            raise
        except TimeoutError:
            status = "timeout"
            raise BusinessToolError(BusinessToolErrorKind.TIMEOUT, tool.operation) from None
        except httpx2.HTTPStatusError as error:
            unauthorized = error.response.status_code in (401, 403)
            status = "unauthorized" if unauthorized else "transport_error"
            kind = (
                BusinessToolErrorKind.UNAUTHORIZED
                if unauthorized
                else BusinessToolErrorKind.TRANSPORT
            )
            raise BusinessToolError(kind, tool.operation) from None
        except MCPError:
            # A protocol failure, not the tool's own answer: TOOL_ERROR would read as
            # "unknown studio" in studio config and be cached, so it counts as transport.
            status = "protocol_error"
            raise BusinessToolError(BusinessToolErrorKind.TRANSPORT, tool.operation) from None
        except Exception:
            status = "transport_error"
            raise BusinessToolError(BusinessToolErrorKind.TRANSPORT, tool.operation) from None
        finally:
            # Tool name, latency and status only: never arguments or results.
            logger.info(
                "mcp_tool_called",
                extra=log_fields(
                    tool=tool.name,
                    status=status,
                    latency_ms=round((time.perf_counter() - started_at) * 1000),
                ),
            )

    @asynccontextmanager
    async def _open(self) -> AsyncGenerator[Client]:
        """Open an MCP client session on a fresh target."""
        async with Client(
            self._target_factory(), read_timeout_seconds=self._timeout_seconds
        ) as client:
            yield client
