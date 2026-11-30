"""Shared fixtures: isolated settings, the app, a test client and the harness."""

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.config import Settings, load_settings
from whatsapp_ai.main import create_app

VALID_GATEWAY_TOKEN = "test-gateway-token-0123456789abcdef"
AUTHORIZATION_HEADERS = {"Authorization": f"Bearer {VALID_GATEWAY_TOKEN}"}

SettingsFactory = Callable[..., Settings]


@pytest.fixture(autouse=True)
def isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shell variables must not change test outcomes."""
    for field_name in Settings.model_fields:
        monkeypatch.delenv(field_name.upper(), raising=False)


@pytest.fixture
def anyio_backend() -> str:
    """Run async tests on asyncio only."""
    return "asyncio"


@pytest.fixture
def make_settings() -> SettingsFactory:
    """Build settings from explicit values only, never from .env or the shell."""

    def factory(**overrides: object) -> Settings:
        values: dict[str, object] = {
            "app_env": "test",
            "internal_api_token": VALID_GATEWAY_TOKEN,
        }
        values.update(overrides)
        return load_settings(_env_file=None, **values)

    return factory


@pytest.fixture
def app(make_settings: SettingsFactory) -> FastAPI:
    """The app built from default test settings."""
    return create_app(make_settings())


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """A test client for `app` that does not run the lifespan."""
    return TestClient(app)


@pytest.fixture
async def harness(tmp_path: Path) -> OrchestratorHarness:
    """The real Orchestrator over SQLite with fakes. Test modules may override it."""
    return await OrchestratorHarness(tmp_path).start()
