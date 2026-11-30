"""Readiness probe and the /ready and /health endpoints."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from whatsapp_ai.readiness import ReadinessProbe, RequiredComponent


async def healthy() -> bool:
    """A health check that passes."""
    return True


async def unhealthy() -> bool:
    """A health check that fails."""
    return False


async def broken() -> bool:
    """A health check that raises ConnectionError."""
    raise ConnectionError("database unreachable")


async def hangs() -> bool:
    """A health check that takes 60 seconds, longer than the probe timeout."""
    await asyncio.sleep(60)
    return True


def probe_with_all_components_healthy() -> ReadinessProbe:
    """A probe with a passing check registered for every required component."""
    probe = ReadinessProbe()
    for component in RequiredComponent:
        probe.register(component, healthy)
    return probe


@pytest.mark.anyio
async def test_probe_without_registered_components_is_not_ready() -> None:
    assert await ReadinessProbe().is_ready() is False


@pytest.mark.anyio
async def test_probe_is_ready_when_every_component_is_healthy() -> None:
    assert await probe_with_all_components_healthy().is_ready() is True


@pytest.mark.anyio
@pytest.mark.parametrize("failing_check", [unhealthy, broken])
async def test_one_failing_component_makes_service_not_ready(failing_check) -> None:
    probe = probe_with_all_components_healthy()
    probe.register(RequiredComponent.CONVERSATION_STORE, failing_check)

    assert await probe.is_ready() is False


@pytest.mark.anyio
async def test_hanging_check_times_out_as_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("whatsapp_ai.readiness._CHECK_TIMEOUT_SECONDS", 0.01)
    probe = probe_with_all_components_healthy()
    probe.register(RequiredComponent.MCP_TOOL_CATALOG, hangs)

    assert await probe.is_ready() is False


def test_ready_endpoint_fails_closed_without_real_dependencies(client: TestClient) -> None:
    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}


def test_ready_endpoint_reports_ready_when_probe_passes(client: TestClient) -> None:
    client.app.state.readiness_probe = probe_with_all_components_healthy()

    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_health_is_liveness_only(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.anyio
async def test_a_slower_dependency_gets_its_own_timeout() -> None:
    async def slow_but_fine() -> bool:
        await asyncio.sleep(0.05)
        return True

    probe = probe_with_all_components_healthy()
    probe.register(RequiredComponent.MCP_TOOL_CATALOG, slow_but_fine, timeout_seconds=0.01)
    assert await probe.is_ready() is False  # Cut short: never finishes, never caches.

    probe.register(RequiredComponent.MCP_TOOL_CATALOG, slow_but_fine, timeout_seconds=1)
    assert await probe.is_ready() is True
