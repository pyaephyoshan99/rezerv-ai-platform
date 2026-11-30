"""Studio configuration caching (FR-19)."""

import pytest

from services.whatsapp_ai.tests.fakes.fake_studio_config import FakeStudioConfig
from services.whatsapp_ai.tests.support.factories import build_policy
from whatsapp_ai.integrations.studio_config import CachedStudioConfigProvider


@pytest.mark.anyio
async def test_studio_config_is_cached_briefly() -> None:
    clock = [0.0]
    source = FakeStudioConfig({"studio_101": build_policy()})
    cached = CachedStudioConfigProvider(source, ttl_seconds=60, monotonic_clock=lambda: clock[0])

    await cached.get_policy("studio_101")
    await cached.get_policy("studio_101")
    assert source.lookups == 1

    clock[0] = 61
    await cached.get_policy("studio_101")
    assert source.lookups == 2


@pytest.mark.anyio
async def test_studio_config_failures_are_not_cached() -> None:
    from whatsapp_ai.integrations.studio_config import StudioConfigUnavailableError

    source = FakeStudioConfig({"studio_101": build_policy()}, available=False)
    cached = CachedStudioConfigProvider(source, ttl_seconds=60)

    with pytest.raises(StudioConfigUnavailableError):
        await cached.get_policy("studio_101")
    source.available = True
    assert await cached.get_policy("studio_101") is not None
