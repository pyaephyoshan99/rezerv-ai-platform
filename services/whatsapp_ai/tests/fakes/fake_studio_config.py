"""In-memory StudioConfigProvider for tests. Never imported by whatsapp_ai/."""

from dataclasses import dataclass, field

from whatsapp_ai.integrations.studio_config import StudioConfigUnavailableError
from whatsapp_ai.models.studio import StudioPolicy


@dataclass
class FakeStudioConfig:
    """In-memory StudioConfigProvider: policies by studio_id.

    `available=False` makes lookups raise StudioConfigUnavailableError; `lookups` counts
    get_policy calls and `refreshes` those that asked to skip a cache.
    """

    policies: dict[str, StudioPolicy] = field(default_factory=dict)
    available: bool = True
    lookups: int = 0
    refreshes: int = 0

    async def get_policy(self, studio_id: str, *, refresh: bool = False) -> StudioPolicy | None:
        """Count the lookup and return the studio's policy, or None when it has none."""
        self.lookups += 1
        self.refreshes += refresh
        if not self.available:
            raise StudioConfigUnavailableError
        return self.policies.get(studio_id)

    async def is_available(self) -> bool:
        """Return `available`."""
        return self.available
