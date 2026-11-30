"""Business tools and studio policy over MCP, against an in-process MCP server.

The server below returns the same result shapes as the local Rezerv MCP server (lists
wrapped in an object, checkout id and expiry, credit balance), with synthetic data.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from whatsapp_ai.integrations.business_tools import BusinessToolError, BusinessToolErrorKind
from whatsapp_ai.integrations.mcp_business_tools import (
    ApprovedToolsFileError,
    McpBusinessTools,
    load_approved_tools,
)
from whatsapp_ai.integrations.mcp_client import ApprovedTool, McpClient
from whatsapp_ai.integrations.mcp_studio_config import McpStudioConfigProvider
from whatsapp_ai.integrations.studio_config import StudioConfigUnavailableError
from whatsapp_ai.models.business import (
    BusinessOperation,
    CheckoutResult,
    CheckoutStatus,
    ScheduleQuery,
)
from whatsapp_ai.models.studio import AiMode

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 21, 9, 0, tzinfo=UTC)
STUDIO = "studio_101"
CUSTOMER = "customer_123"


def occurrence(business_id: str = STUDIO) -> dict[str, Any]:
    """A schedule occurrence payload for Morning Yoga tomorrow."""
    return {
        "occurrence_id": "occ_yoga",
        "business_id": business_id,
        "class_name": "Morning Yoga",
        "starts_at": (NOW + timedelta(days=1)).isoformat(),
        "ends_at": None,
        "location": "Main Studio",
    }


def build_server(*, schedule_studio: str = STUDIO, balance_customer: str = CUSTOMER) -> MCPServer:
    """An in-process MCP server with synthetic Rezerv tools.

    `schedule_studio` and `balance_customer` set the IDs the tools answer with, so tests
    can return data for the wrong studio or customer. Arguments the tools receive are
    kept in `server.received`.
    """
    server = MCPServer("rezerv-test", version="toolset-test")
    received: dict[str, Any] = {}
    server.received = received  # type: ignore[attr-defined]

    @server.tool()
    def get_studio_profile(business_id: str) -> dict[str, Any]:
        if business_id != STUDIO:
            raise ValueError("studio was not found")
        return {
            "business_id": STUDIO,
            "display_name": "Example Yoga Studio",
            "policy_version": "policy-v1",
            "timezone": "Asia/Singapore",
            "ai_mode": "always",
            "opening_hours": [{"weekday": 0, "opens_at": "07:00", "closes_at": "21:00"}],
            "closed_dates": [],
            "locations": [{"name": "Main Studio", "address": "1 Example Road"}],
            "allowed_actions": ["faq", "booking", "cancellation", "credit_checkout"],
            "public_faq_for_unverified": True,
            "tone": "short_friendly",
            "opening_lines": {"en": "Welcome!", "ko": "환영합니다"},
            "ai_marker": "Rezerv AI",
            "faq_entries": [{"entry_id": "faq_1", "question": "Parking?", "answer": "Yes."}],
        }

    @server.tool()
    def list_schedule(
        business_id: str,
        starts_after: str,
        requested_date: str | None = None,
        class_name: str | None = None,
        location: str | None = None,
    ) -> dict[str, Any]:
        received["list_schedule"] = {
            "starts_after": starts_after,
            "requested_date": requested_date,
            "class_name": class_name,
        }
        return {"occurrences": [occurrence(schedule_studio)]}

    @server.tool()
    def check_booking_eligibility(
        business_id: str, customer_id: str, occurrence_id: str
    ) -> dict[str, Any]:
        return {
            "is_eligible": False,
            "reason": "insufficient_credits",
            "credits_available": 0,
            "credits_required": 1,
        }

    @server.tool()
    def create_checkout(
        business_id: str, customer_id: str, package_id: str, idempotency_key: str
    ) -> dict[str, Any]:
        received["create_checkout"] = idempotency_key
        return {
            "checkout_id": "chk_1",
            "checkout_url": "https://pay.example.invalid/chk_1",
            "expires_at": (NOW + timedelta(minutes=30)).isoformat(),
            "status": "pending",
        }

    @server.tool()
    def get_checkout_status(business_id: str, customer_id: str, checkout_id: str) -> dict[str, Any]:
        return {
            "checkout_id": checkout_id,
            "package_id": "credits_10_101",
            "credits": 10,
            "expires_at": (NOW + timedelta(minutes=30)).isoformat(),
            "status": "paid",
        }

    @server.tool()
    def get_credit_balance(business_id: str, customer_id: str) -> dict[str, Any]:
        return {"business_id": business_id, "customer_id": balance_customer, "credits": 10}

    @server.tool()
    def create_lead(
        business_id: str,
        external_id: str,
        customer_verified: bool,
        consent_at: str,
        interest: str | None = None,
    ) -> dict[str, Any]:
        received["create_lead"] = {
            "external_id": external_id,
            "verified": customer_verified,
            "consent_at": consent_at,
            "interest": interest,
        }
        return {"lead_id": "lead_1", "status": "pending"}

    @server.tool()
    def update_lead(
        business_id: str, external_id: str, name: str | None = None, email: str | None = None
    ) -> dict[str, Any]:
        received.setdefault("update_lead", []).append({"name": name, "email": email})
        return {"lead_id": "lead_1", "status": "pending"}

    @server.tool()
    def record_checkout_payment(checkout_id: str) -> dict[str, Any]:
        return {"status": "paid"}

    return server


async def snapshot(server: MCPServer, path: Path) -> Path:
    """Write the approved-tools file the way whatsapp_ai/cli/snapshot_mcp_tools.py does."""
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    contracts = [
        {"name": tool.name, "input_schema": tool.input_schema, "output_schema": tool.output_schema}
        for tool in tools
    ]
    path.write_text(json.dumps(contracts), encoding="utf-8")
    return path


async def tools_for(server: MCPServer, tmp_path: Path) -> tuple[McpClient, list[ApprovedTool]]:
    """An McpClient for the server and the approved tools snapshotted from it."""
    approved = load_approved_tools(await snapshot(server, tmp_path / "approved.json"))
    client = McpClient(lambda: server, timeout_seconds=2, catalog_cache_seconds=300)
    return client, approved


# --- Approved tools file ------------------------------------------------------------------


async def test_approved_tools_file_keeps_only_known_operations(tmp_path: Path) -> None:
    _, approved = await tools_for(build_server(), tmp_path)

    names = {tool.name for tool in approved}
    assert "record_checkout_payment" not in names  # Development-only: never callable.
    assert {"get_credit_balance", "get_checkout_status", "create_checkout"} <= names
    writes = {tool.name for tool in approved if not tool.is_read_only}
    assert writes == {"create_checkout", "create_lead", "update_lead"}


def test_unreadable_approved_tools_file_is_reported(tmp_path: Path) -> None:
    broken = tmp_path / "approved.json"
    broken.write_text("[{}]", encoding="utf-8")

    with pytest.raises(ApprovedToolsFileError):
        load_approved_tools(broken)


# --- Business tools -----------------------------------------------------------------------


async def test_schedule_is_parsed_and_optional_filters_left_out(tmp_path: Path) -> None:
    server = build_server()
    client, approved = await tools_for(server, tmp_path)
    tools = McpBusinessTools(client, approved)

    occurrences = await tools.list_schedule(
        ScheduleQuery(studio_id=STUDIO, starts_after=NOW, class_name="yoga")
    )

    assert [item.occurrence_id for item in occurrences] == ["occ_yoga"]
    sent = server.received["list_schedule"]  # type: ignore[attr-defined]
    assert sent == {"starts_after": NOW.isoformat(), "requested_date": None, "class_name": "yoga"}


async def test_another_studios_class_is_rejected(tmp_path: Path) -> None:
    client, approved = await tools_for(build_server(schedule_studio="studio_202"), tmp_path)

    with pytest.raises(BusinessToolError) as error:
        await McpBusinessTools(client, approved).list_schedule(
            ScheduleQuery(studio_id=STUDIO, starts_after=NOW)
        )

    assert error.value.kind is BusinessToolErrorKind.CROSS_TENANT_RESULT


async def test_eligibility_reports_missing_credits(tmp_path: Path) -> None:
    client, approved = await tools_for(build_server(), tmp_path)

    eligibility = await McpBusinessTools(client, approved).check_booking_eligibility(
        STUDIO, CUSTOMER, "occ_yoga"
    )

    assert not eligibility.is_eligible
    assert eligibility.reason == "insufficient_credits"
    assert eligibility.credits_available == 0


async def test_checkout_returns_its_id_and_expiry(tmp_path: Path) -> None:
    server = build_server()
    client, approved = await tools_for(server, tmp_path)

    checkout = await McpBusinessTools(client, approved).create_checkout(
        STUDIO, CUSTOMER, "credits_10_101", idempotency_key="checkout:studio_101:wa:m1"
    )

    assert checkout.checkout_id == "chk_1"
    assert checkout.expires_at == NOW + timedelta(minutes=30)
    assert server.received["create_checkout"] == "checkout:studio_101:wa:m1"  # type: ignore[attr-defined]


async def test_a_lead_is_created_with_consent_then_given_name_and_email(tmp_path: Path) -> None:
    server = build_server()
    client, approved = await tools_for(server, tmp_path)
    tools = McpBusinessTools(client, approved)

    lead = await tools.create_lead(STUDIO, "wa_anon", consent_at=NOW, interest="book_class")
    await tools.update_lead(STUDIO, "wa_anon", name="Mya")
    await tools.update_lead(STUDIO, "wa_anon", email="mya@example.com")

    assert lead.lead_id == "lead_1"
    assert lead.status == "pending"
    received = server.received  # type: ignore[attr-defined]
    assert received["create_lead"] == {
        "external_id": "wa_anon",
        "verified": False,
        "consent_at": NOW.isoformat(),
        "interest": "book_class",
    }
    # Left-out details are not sent, so the backend keeps what it already has.
    assert received["update_lead"] == [
        {"name": "Mya", "email": None},
        {"name": None, "email": "mya@example.com"},
    ]


async def test_checkout_status_and_credit_balance(tmp_path: Path) -> None:
    client, approved = await tools_for(build_server(), tmp_path)
    tools = McpBusinessTools(client, approved)

    state = await tools.get_checkout_status(STUDIO, CUSTOMER, "chk_1")
    balance = await tools.get_credit_balance(STUDIO, CUSTOMER)

    assert state.status is CheckoutStatus.PAID
    assert state.credits == 10
    assert balance.credits == 10


async def test_another_customers_balance_is_rejected(tmp_path: Path) -> None:
    client, approved = await tools_for(build_server(balance_customer="customer_999"), tmp_path)

    with pytest.raises(BusinessToolError) as error:
        await McpBusinessTools(client, approved).get_credit_balance(STUDIO, CUSTOMER)

    assert error.value.kind is BusinessToolErrorKind.CROSS_TENANT_RESULT


async def test_operation_without_an_approved_tool_is_unsupported(tmp_path: Path) -> None:
    client, approved = await tools_for(build_server(), tmp_path)
    tools = McpBusinessTools(client, approved)

    assert not tools.supports(BusinessOperation.CREATE_BOOKING)
    with pytest.raises(BusinessToolError) as error:
        await tools.create_booking(STUDIO, CUSTOMER, "occ_yoga", idempotency_key="k" * 8)

    assert error.value.kind is BusinessToolErrorKind.UNSUPPORTED


# --- Studio policy --------------------------------------------------------------------------


async def studio_source(tmp_path: Path) -> McpStudioConfigProvider:
    """A studio config provider that reads the policy from the server's profile tool."""
    client, approved = await tools_for(build_server(), tmp_path)
    [profile_tool] = [t for t in approved if t.operation is BusinessOperation.GET_STUDIO_PROFILE]
    return McpStudioConfigProvider(client, profile_tool)


async def test_studio_profile_becomes_the_policy(tmp_path: Path) -> None:
    source = await studio_source(tmp_path)

    policy = await source.get_policy(STUDIO)

    assert policy is not None
    assert policy.display_name == "Example Yoga Studio"
    assert policy.ai_mode is AiMode.ALWAYS
    assert policy.opening_hours[0].opens_at.hour == 7
    assert dict(policy.opening_lines) == {"en": "Welcome!"}  # Only prewritten languages.
    assert await source.is_available()


async def test_unknown_studio_has_no_policy(tmp_path: Path) -> None:
    source = await studio_source(tmp_path)

    assert await source.get_policy("studio_unknown") is None


async def test_unreachable_server_makes_the_studio_source_unavailable(tmp_path: Path) -> None:
    source = await studio_source(tmp_path)
    # Swap in a server that cannot be reached.
    source._client = McpClient(
        lambda: (_ for _ in ()).throw(OSError("connection refused")),
        timeout_seconds=1,
        catalog_cache_seconds=300,
    )

    with pytest.raises(StudioConfigUnavailableError):
        await source.get_policy(STUDIO)


@pytest.mark.parametrize("url", ["http://pay.example.invalid/chk_1", "ftp://pay.example.invalid/x"])
def test_payment_links_must_be_https(url: str) -> None:
    with pytest.raises(ValidationError):
        CheckoutResult(checkout_url=url)  # type: ignore[arg-type]

    assert CheckoutResult(checkout_url="https://pay.example.invalid/chk_1").checkout_url  # type: ignore[arg-type]
