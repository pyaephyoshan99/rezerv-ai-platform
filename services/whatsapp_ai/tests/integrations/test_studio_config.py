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


@pytest.mark.anyio
async def test_refresh_skips_a_fresh_cached_policy() -> None:
    clock = [0.0]
    source = FakeStudioConfig({"studio_101": build_policy()})
    cached = CachedStudioConfigProvider(source, ttl_seconds=60, monotonic_clock=lambda: clock[0])
    await cached.get_policy("studio_101")
    source.policies["studio_101"] = build_policy(policy_version="policy-v2")
    clock[0] = 10

    policy = await cached.get_policy("studio_101", refresh=True)

    assert policy is not None and policy.policy_version == "policy-v2"
    # The refreshed copy is what later ordinary lookups get.
    assert (await cached.get_policy("studio_101")).policy_version == "policy-v2"
    assert source.lookups == 2


@pytest.mark.anyio
async def test_refresh_reaches_the_source_at_most_once_per_interval() -> None:
    clock = [0.0]
    source = FakeStudioConfig({"studio_101": build_policy()})
    cached = CachedStudioConfigProvider(
        source, ttl_seconds=60, monotonic_clock=lambda: clock[0], min_refresh_interval_seconds=5
    )
    await cached.get_policy("studio_101")

    clock[0] = 4
    await cached.get_policy("studio_101", refresh=True)
    assert source.lookups == 1

    clock[0] = 5
    await cached.get_policy("studio_101", refresh=True)
    clock[0] = 9
    await cached.get_policy("studio_101", refresh=True)
    assert source.lookups == 2


@pytest.mark.anyio
async def test_refresh_never_caches_longer_than_the_ttl() -> None:
    source = FakeStudioConfig({"studio_101": build_policy()})
    cached = CachedStudioConfigProvider(source, ttl_seconds=0, monotonic_clock=lambda: 0.0)

    await cached.get_policy("studio_101")
    await cached.get_policy("studio_101", refresh=True)

    assert source.lookups == 2


@pytest.mark.anyio
async def test_refresh_finds_a_studio_cached_as_unknown() -> None:
    clock = [0.0]
    source = FakeStudioConfig({})
    cached = CachedStudioConfigProvider(source, ttl_seconds=60, monotonic_clock=lambda: clock[0])
    assert await cached.get_policy("studio_101") is None
    source.policies["studio_101"] = build_policy()
    clock[0] = 10

    assert await cached.get_policy("studio_101", refresh=True) is not None
