"""McpClient against an in-process MCP server (the SDK's mocked protocol transport).

The tool names and schemas here are synthetic test contracts, not Rezerv's.
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from mcp import MCPError
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel

from whatsapp_ai.integrations.business_tools import BusinessToolError, BusinessToolErrorKind
from whatsapp_ai.integrations.mcp_client import ApprovedTool, McpClient
from whatsapp_ai.models.business import BusinessOperation

pytestmark = pytest.mark.anyio


class ScheduleResult(BaseModel):
    """Structured output of the synthetic schedule tool."""

    studio_id: str
    occurrences: list[str]


class BookingResult(BaseModel):
    """Structured output of the synthetic booking tool."""

    status: str
    idempotency_key: str


class FakeRezervServer:
    """In-process MCP server with synthetic tools that counts calls and keeps idempotency keys."""

    def __init__(self, version: str = "toolset-1") -> None:
        self.server = MCPServer("rezerv-test", version=version)
        self.calls: dict[str, int] = {"schedule": 0, "book": 0, "slow": 0}
        self.received_keys: list[str] = []
        self._register_tools()

    def _register_tools(self) -> None:
        """Register the synthetic schedule, booking, failing, unstructured and slow tools."""
        server = self.server

        @server.tool()
        def test_list_schedule(studio_id: str) -> ScheduleResult:
            self.calls["schedule"] += 1
            return ScheduleResult(studio_id=studio_id, occurrences=["occ_1"])

        @server.tool()
        def test_create_booking(occurrence_id: str, idempotency_key: str) -> BookingResult:
            self.calls["book"] += 1
            self.received_keys.append(idempotency_key)
            return BookingResult(status="confirmed", idempotency_key=idempotency_key)

        @server.tool()
        def test_failing_tool(studio_id: str) -> ScheduleResult:
            raise ValueError("backend rejected the request")

        @server.tool(structured_output=False)
        def test_unstructured_tool(studio_id: str) -> str:
            return "plain text"

        @server.tool()
        async def test_slow_tool(studio_id: str) -> ScheduleResult:
            self.calls["slow"] += 1
            await asyncio.sleep(5)
            return ScheduleResult(studio_id=studio_id, occurrences=[])

    def client(self, timeout: float = 2, required_version: str | None = None) -> McpClient:
        """An McpClient connected to this server."""
        return McpClient(
            lambda: self.server,
            timeout_seconds=timeout,
            catalog_cache_seconds=300,
            required_toolset_version=required_version,
        )


async def approved(
    test_server: FakeRezervServer, name: str, operation: BusinessOperation, read_only: bool = True
) -> ApprovedTool:
    """Build a contract from the server's own listing, as Rezerv's would be recorded."""
    from mcp import Client

    async with Client(test_server.server) as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
    tool = listed[name]
    return ApprovedTool(
        operation=operation,
        name=name,
        input_schema=tool.input_schema,
        output_schema=tool.output_schema,
        is_read_only=read_only,
    )


@pytest.fixture
def test_server() -> FakeRezervServer:
    return FakeRezervServer()


async def test_catalog_with_matching_schemas_is_verified(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)

    verification = await test_server.client(required_version="toolset-1").verify_catalog([tool])

    assert verification.is_verified


async def test_missing_tool_fails_verification(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)
    missing = ApprovedTool(
        BusinessOperation.GET_PRICING, "test_get_pricing", tool.input_schema, None, True
    )

    verification = await test_server.client().verify_catalog([tool, missing])

    assert not verification.is_verified
    assert verification.missing_tools == ["test_get_pricing"]


async def test_schema_mismatch_fails_verification(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)
    changed = ApprovedTool(
        tool.operation,
        tool.name,
        {**tool.input_schema, "required": ["studio_id", "date"]},
        tool.output_schema,
        True,
    )

    verification = await test_server.client().verify_catalog([changed])

    assert verification.mismatched_tools == ["test_list_schedule"]


async def test_toolset_version_mismatch_fails_verification(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)

    verification = await test_server.client(required_version="toolset-2").verify_catalog([tool])

    assert not verification.is_verified
    assert not verification.toolset_version_matches


async def test_nothing_approved_means_not_ready(test_server: FakeRezervServer) -> None:
    assert await test_server.client().catalog_is_verified([]) is False


async def test_catalog_verification_is_cached(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)
    clock = [0.0]
    client = McpClient(
        lambda: test_server.server,
        timeout_seconds=2,
        catalog_cache_seconds=300,
        monotonic_clock=lambda: clock[0],
    )

    assert await client.catalog_is_verified([tool])
    client._target_factory = lambda: (_ for _ in ()).throw(ConnectionError())  # Server gone.
    assert await client.catalog_is_verified([tool])  # Served from cache.
    clock[0] = 301
    assert await client.catalog_is_verified([tool]) is False


async def test_one_verified_tool_set_does_not_vouch_for_another(
    test_server: FakeRezervServer,
) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)
    missing = ApprovedTool(
        BusinessOperation.GET_PRICING, "test_get_pricing", tool.input_schema, None, True
    )
    client = test_server.client()

    assert await client.catalog_is_verified([tool])  # The smaller set passes and is cached.

    # The full set has a tool the server does not list: still not verified.
    assert await client.catalog_is_verified([tool, missing]) is False


async def test_structured_result_is_returned(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)

    result = await test_server.client().call_tool(tool, {"studio_id": "studio_101"})

    assert result == {"studio_id": "studio_101", "occurrences": ["occ_1"]}


async def test_idempotency_key_reaches_the_tool_unchanged(test_server: FakeRezervServer) -> None:
    tool = await approved(
        test_server, "test_create_booking", BusinessOperation.CREATE_BOOKING, read_only=False
    )
    key = "booking:studio_101:whatsapp:wamid.1"

    await test_server.client().call_tool(tool, {"occurrence_id": "occ_1", "idempotency_key": key})

    assert test_server.received_keys == [key]


async def test_tool_error_is_wrapped(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_failing_tool", BusinessOperation.LIST_SCHEDULE)

    with pytest.raises(BusinessToolError) as error:
        await test_server.client().call_tool(tool, {"studio_id": "studio_101"})

    assert error.value.kind is BusinessToolErrorKind.TOOL_ERROR


async def test_protocol_error_is_a_transport_failure_not_a_tool_answer(
    test_server: FakeRezervServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # TOOL_ERROR would read as "unknown studio" in studio config and be cached.
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)

    class ProtocolErrorSession:
        """An MCP session whose every call fails at the protocol level."""

        async def call_tool(self, *_: object, **__: object) -> None:
            """Raise the JSON-RPC error a broken server would send."""
            raise MCPError(-32603, "internal error")

    @asynccontextmanager
    async def open_failing_session(_: McpClient) -> AsyncGenerator[ProtocolErrorSession]:
        yield ProtocolErrorSession()

    client = test_server.client()
    await client.verify_catalog([tool])  # Verified, so the failing call itself is reached.
    monkeypatch.setattr(McpClient, "_open", open_failing_session)
    with pytest.raises(BusinessToolError) as error:
        await client.call_tool(tool, {"studio_id": "studio_101"})

    assert error.value.kind is BusinessToolErrorKind.TRANSPORT


async def test_result_without_structured_content_is_schema_mismatch(
    test_server: FakeRezervServer,
) -> None:
    tool = await approved(test_server, "test_unstructured_tool", BusinessOperation.LIST_SCHEDULE)

    with pytest.raises(BusinessToolError) as error:
        await test_server.client().call_tool(tool, {"studio_id": "studio_101"})

    assert error.value.kind is BusinessToolErrorKind.SCHEMA_MISMATCH


async def test_timed_out_read_is_retried_once(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_slow_tool", BusinessOperation.LIST_SCHEDULE)

    with pytest.raises(BusinessToolError) as error:
        await test_server.client(timeout=0.2).call_tool(tool, {"studio_id": "studio_101"})

    assert error.value.kind is BusinessToolErrorKind.TIMEOUT
    assert test_server.calls["slow"] == 2


async def test_timed_out_write_is_never_retried(test_server: FakeRezervServer) -> None:
    read_contract = await approved(test_server, "test_slow_tool", BusinessOperation.CREATE_BOOKING)
    write_contract = ApprovedTool(
        read_contract.operation,
        read_contract.name,
        read_contract.input_schema,
        read_contract.output_schema,
        is_read_only=False,
    )

    with pytest.raises(BusinessToolError) as error:
        await test_server.client(timeout=0.2).call_tool(write_contract, {"studio_id": "s"})

    assert test_server.calls["slow"] == 1
    # The server received the write: whether it happened is unknown.
    assert error.value.request_sent is True


async def test_transport_failure_is_wrapped(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)

    def unreachable() -> Any:
        raise ConnectionError("network down")

    client = McpClient(unreachable, timeout_seconds=1, catalog_cache_seconds=300)
    with pytest.raises(BusinessToolError) as error:
        await client.call_tool(tool, {"studio_id": "studio_101"})

    assert error.value.kind is BusinessToolErrorKind.TRANSPORT
    # The catalog check failed first, so the tool was never called.
    assert error.value.request_sent is False


async def test_logs_never_contain_arguments_or_results(
    test_server: FakeRezervServer, caplog: pytest.LogCaptureFixture
) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)
    caplog.set_level("INFO")

    await test_server.client().call_tool(tool, {"studio_id": "secret_studio_value"})

    logged = " ".join(f"{record.getMessage()} {record.__dict__}" for record in caplog.records)
    assert "mcp_tool_called" in logged
    assert "secret_studio_value" not in logged


# --- Calls are gated on the catalog (review SEC-01) ----------------------------------------


async def test_changed_tool_is_never_called(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_create_booking", BusinessOperation.CREATE_BOOKING)
    approved_long_ago = ApprovedTool(
        tool.operation,
        tool.name,
        {**tool.input_schema, "required": ["occurrence_id"]},  # The server's schema changed.
        tool.output_schema,
        is_read_only=False,
    )

    with pytest.raises(BusinessToolError) as error:
        await test_server.client().call_tool(
            approved_long_ago, {"occurrence_id": "occ_1", "idempotency_key": "k"}
        )

    assert error.value.kind is BusinessToolErrorKind.SCHEMA_MISMATCH
    assert test_server.calls["book"] == 0


async def test_wrong_toolset_version_is_never_called(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)

    with pytest.raises(BusinessToolError) as error:
        await test_server.client(required_version="toolset-2").call_tool(
            tool, {"studio_id": "studio_101"}
        )

    assert error.value.kind is BusinessToolErrorKind.SCHEMA_MISMATCH
    assert test_server.calls["schedule"] == 0


async def test_one_listing_serves_every_approved_tool(test_server: FakeRezervServer) -> None:
    schedule = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)
    booking = await approved(
        test_server, "test_create_booking", BusinessOperation.CREATE_BOOKING, read_only=False
    )
    sessions = [0]

    def counting_target() -> MCPServer:
        sessions[0] += 1
        return test_server.server

    client = McpClient(
        counting_target,
        timeout_seconds=2,
        catalog_cache_seconds=300,
        approved_tools=[schedule, booking],
    )

    await client.call_tool(schedule, {"studio_id": "studio_101"})
    await client.call_tool(booking, {"occurrence_id": "occ_1", "idempotency_key": "k"})
    await client.call_tool(schedule, {"studio_id": "studio_101"})

    assert sessions[0] == 4  # One catalog listing, then the three calls.


async def test_stale_verification_is_checked_again(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_list_schedule", BusinessOperation.LIST_SCHEDULE)
    clock = [0.0]
    client = McpClient(
        lambda: test_server.server,
        timeout_seconds=2,
        catalog_cache_seconds=300,
        monotonic_clock=lambda: clock[0],
    )
    await client.call_tool(tool, {"studio_id": "studio_101"})

    clock[0] = 301
    client._target_factory = lambda: (_ for _ in ()).throw(ConnectionError())  # Server gone.
    with pytest.raises(BusinessToolError) as error:
        await client.call_tool(tool, {"studio_id": "studio_101"})

    assert error.value.kind is BusinessToolErrorKind.TRANSPORT
    assert test_server.calls["schedule"] == 1


async def test_failed_call_clears_the_verification(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_unstructured_tool", BusinessOperation.LIST_SCHEDULE)
    client = test_server.client()

    with pytest.raises(BusinessToolError):
        await client.call_tool(tool, {"studio_id": "studio_101"})

    assert tool.name not in client._verified_at


async def test_tool_error_answer_keeps_the_verification(test_server: FakeRezervServer) -> None:
    tool = await approved(test_server, "test_failing_tool", BusinessOperation.LIST_SCHEDULE)
    client = test_server.client()

    with pytest.raises(BusinessToolError):
        await client.call_tool(tool, {"studio_id": "studio_101"})

    assert tool.name in client._verified_at  # The backend answered; the catalog is fine.
