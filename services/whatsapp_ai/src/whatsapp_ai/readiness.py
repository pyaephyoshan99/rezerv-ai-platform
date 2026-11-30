"""Readiness: is every required dependency present and healthy (FR-26)?

The service is ready only when every required component has registered a check and
that check passes. A component that is not wired in yet counts as not ready, so the
service fails closed instead of reporting ready without its real dependencies.

Checks must be cheap. They must never call the LLM; the MCP check reports a tool
catalog verification cached by the MCP client.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from enum import StrEnum

from rezerv_common.structured_logging import log_fields

logger = logging.getLogger(__name__)

DependencyCheck = Callable[[], Awaitable[bool]]

_CHECK_TIMEOUT_SECONDS = 2.0


class RequiredComponent(StrEnum):
    """The dependencies that must all pass a check before the service reports ready."""

    CONVERSATION_STORE = "conversation_store"
    STUDIO_CONFIG = "studio_config"
    LLM = "llm"
    MCP_TOOL_CATALOG = "mcp_tool_catalog"


class ReadinessProbe:
    """Holds one health check per required component and answers the /ready probe.

    Each check runs with its own timeout (2 seconds unless registered with another). A
    missing, failing, slow or raising check makes the service not ready.
    """

    def __init__(self) -> None:
        self._checks: dict[RequiredComponent, tuple[DependencyCheck, float]] = {}

    def register(
        self,
        component: RequiredComponent,
        check: DependencyCheck,
        timeout_seconds: float = _CHECK_TIMEOUT_SECONDS,
    ) -> None:
        """Set the check for a component, replacing any earlier one.

        A check that talks to a slower dependency (the MCP server's catalog) is given that
        dependency's own timeout: cut short, it would never finish and fill its cache, and
        the service would stay not ready.
        """
        self._checks[component] = (check, timeout_seconds)

    async def is_ready(self) -> bool:
        """Run every component's check concurrently and return whether all passed.

        Logs one `service_not_ready` line naming the failing components and their status.
        """
        components = list(RequiredComponent)
        statuses = await asyncio.gather(
            *(self._component_status(component) for component in components)
        )
        problems = [
            f"{component.value}:{status}"
            for component, status in zip(components, statuses, strict=True)
            if status != "ok"
        ]
        if problems:
            # One line per probe; component names and status only, never error detail.
            logger.info("service_not_ready", extra=log_fields(components=",".join(problems)))
        return not problems

    async def _component_status(self, component: RequiredComponent) -> str:
        """Return "ok", "missing", "unhealthy", "timeout" or "error" for one component."""
        registered = self._checks.get(component)
        if registered is None:
            return "missing"
        check, timeout_seconds = registered
        try:
            async with asyncio.timeout(timeout_seconds):
                is_healthy = await check()
        except TimeoutError:
            return "timeout"
        except Exception:
            return "error"
        return "ok" if is_healthy else "unhealthy"
