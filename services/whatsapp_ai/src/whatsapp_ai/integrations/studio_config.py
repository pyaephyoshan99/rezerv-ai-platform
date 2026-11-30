"""Studio configuration provider interface and a short-lived cache (FR-06, FR-19).

The source is the MCP server's get_studio_profile tool (mcp_studio_config.py). A Rezerv
API source is not written (docs/decisions-and-open-questions.md, D-05). Without a source
the service reports not ready and answers 503 not_ready.
"""

import time
from collections.abc import Callable
from typing import Protocol

from whatsapp_ai.models.studio import StudioPolicy


class StudioConfigUnavailableError(Exception):
    """The configuration source could not be reached or returned invalid data."""


class StudioConfigProvider(Protocol):
    """A source of per-studio policy; implementations adapt one configuration backend."""

    async def get_policy(self, studio_id: str) -> StudioPolicy | None:
        """Return the studio's policy, or None for an unknown studio.

        Raises:
            StudioConfigUnavailableError: When the source cannot be reached or returns
                invalid data.
        """
        ...

    async def is_available(self) -> bool:
        """Cheap readiness check of the underlying source."""
        ...


class CachedStudioConfigProvider:
    """Caches successful lookups briefly. Failures are never cached."""

    def __init__(
        self,
        source: StudioConfigProvider,
        ttl_seconds: float,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._ttl_seconds = ttl_seconds
        self._clock = monotonic_clock
        self._entries: dict[str, tuple[float, StudioPolicy | None]] = {}

    async def get_policy(self, studio_id: str) -> StudioPolicy | None:
        """Return the cached policy while fresh, otherwise ask the source and cache it.

        An unknown studio (None) is cached too. StudioConfigUnavailableError from the
        source propagates and leaves the cache unchanged.
        """
        cached = self._entries.get(studio_id)
        if cached is not None and self._clock() - cached[0] < self._ttl_seconds:
            return cached[1]
        policy = await self._source.get_policy(studio_id)
        self._entries[studio_id] = (self._clock(), policy)
        return policy

    async def is_available(self) -> bool:
        """Whether the underlying source is available; never cached."""
        return await self._source.is_available()
