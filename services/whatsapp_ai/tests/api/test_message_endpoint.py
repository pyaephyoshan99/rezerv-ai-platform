"""POST /api/v1/ai/messages through the full HTTP stack with injected dependencies."""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from rezerv_common.sql import SqliteDatabase
from services.whatsapp_ai.tests.conftest import AUTHORIZATION_HEADERS, SettingsFactory
from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.fakes.fake_llm import FakeLLMClient, classification
from services.whatsapp_ai.tests.fakes.fake_studio_config import FakeStudioConfig
from services.whatsapp_ai.tests.support.factories import build_policy, build_request_payload
from services.whatsapp_ai.tests.support.orchestrator_harness import CHOICES_EXPIRED
from whatsapp_ai.dependencies import ServiceDependencies
from whatsapp_ai.main import create_app
from whatsapp_ai.models.studio import AiMode
from whatsapp_ai.storage.sql_store import SqlConversationStore, StoreTimings

ENDPOINT = "/api/v1/ai/messages"


class Services:
    """Fakes and a SQLite store, with its schema created, for the message endpoint."""

    def __init__(self, tmp_path: Path) -> None:
        self.llm = FakeLLMClient()
        self.studio_config = FakeStudioConfig({"studio_101": build_policy(ai_mode=AiMode.ALWAYS)})
        self.store = SqlConversationStore(
            SqliteDatabase(str(tmp_path / "api.db")),
            StoreTimings(timedelta(hours=24), timedelta(days=7), timedelta(seconds=30)),
        )
        asyncio.run(self.store.create_schema())

    def dependencies(self) -> ServiceDependencies:
        """The service dependencies built from these fakes and store."""
        return ServiceDependencies(
            store=self.store,
            studio_config=self.studio_config,
            llm_client=self.llm,
            business_tools=FakeBusinessTools(),
        )


@pytest.fixture
def services(tmp_path: Path) -> Services:
    """The fakes and store behind the `api` client."""
    return Services(tmp_path)


@pytest.fixture
def api(make_settings: SettingsFactory, services: Services) -> Iterator[TestClient]:
    """A test client over the services that runs the app lifespan."""
    app = create_app(make_settings(), services.dependencies())
    with TestClient(app) as client:  # Runs the lifespan.
        yield client


def post(client: TestClient, payload: dict, headers: dict | None = None):
    """Post a payload to the message endpoint, with valid authorization by default."""
    return client.post(ENDPOINT, json=payload, headers=headers or AUTHORIZATION_HEADERS)


def test_happy_path_returns_the_contract(api: TestClient, services: Services) -> None:
    services.llm.classifications.append(classification("greeting"))

    response = post(api, build_request_payload(text="hello"))

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "conversation_id",
        "correlation_id",
        "state_version",
        "intents",
        "language",
        "response",
        "workflow_state",
        "requires_human",
        "needs_attention",
        "attention_reason",
        "ai_generated",
        "disclosure_required",
        "suppression_reason",
        "marker_preference",
        "release_human_takeover",
        "llm_usage",
    }
    assert body["intents"] == ["greeting"]
    assert body["state_version"] == 18
    assert body["response"]["type"] == "text"
    assert response.headers["X-Correlation-ID"] == "req_01JEXAMPLE"


def test_ready_when_every_dependency_is_healthy(api: TestClient) -> None:
    assert api.get("/ready").json() == {"status": "ready"}


def test_not_ready_without_real_dependencies(make_settings: SettingsFactory) -> None:
    with TestClient(create_app(make_settings())) as client:
        response = post(client, build_request_payload())
        readiness = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "not_ready"
    assert readiness.status_code == 503


def test_authentication_runs_before_validation(api: TestClient) -> None:
    response = api.post(ENDPOINT, content=b"{broken", headers={"Content-Type": "application/json"})

    assert response.status_code == 401


def test_non_text_message_is_unsupported_input(api: TestClient) -> None:
    payload = build_request_payload()
    payload["message"]["type"] = "image"

    response = post(api, payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unsupported_input"


def test_malformed_payload_is_validation_error(api: TestClient) -> None:
    payload = build_request_payload()
    del payload["policy_context"]

    response = post(api, payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_history_longer_than_configured_limit_is_rejected(api: TestClient) -> None:
    payload = build_request_payload()
    payload["recent_messages"] = payload["recent_messages"] * 6  # 12 > 10.
    for index, message in enumerate(payload["recent_messages"]):
        message["sent_at"] = f"2026-11-03T21:{index:02d}:00+08:00"

    response = post(api, payload)

    assert response.status_code == 422


def test_unknown_studio_is_403(api: TestClient) -> None:
    response = post(api, build_request_payload(business_id="studio_999"))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "studio_not_authorized"
    assert response.headers["X-Correlation-ID"] == "req_01JEXAMPLE"


def test_policy_version_mismatch_is_409(api: TestClient) -> None:
    payload = build_request_payload()
    payload["policy_context"]["studio_policy_version"] = "policy-v0"

    response = post(api, payload)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "studio_policy_mismatch"


def test_unavailable_studio_configuration_is_503(api: TestClient, services: Services) -> None:
    services.studio_config.available = False

    response = post(api, build_request_payload())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "not_ready"


def test_duplicate_message_returns_the_same_response(api: TestClient, services: Services) -> None:
    services.llm.classifications.append(classification("greeting"))
    payload = build_request_payload(text="hello")

    first = post(api, payload).json()
    second = post(api, payload).json()

    assert first == second
    assert services.llm.purposes() == ["classification"]


def test_message_id_reused_in_another_conversation_is_409(
    api: TestClient, services: Services
) -> None:
    """Regression (review SEC-02): conversation B must never get conversation A's answer."""
    services.llm.classifications.append(classification("greeting"))
    first = post(api, build_request_payload(text="hello", conversation_id="conv_a"))
    # Same message_id as the first request (the example payload's), other conversation.
    response = post(api, build_request_payload(text="hello", conversation_id="conv_b"))

    assert first.status_code == 200
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "message_id_conflict"
    assert "conv_a" not in response.text
    assert services.llm.purposes() == ["classification"]  # Nothing processed again.


def test_oversized_body_is_413(make_settings: SettingsFactory, services: Services) -> None:
    app = create_app(make_settings(max_request_body_bytes=4_096), services.dependencies())
    with TestClient(app) as client:
        response = post(client, build_request_payload(text="x" * 5_000))

    assert response.status_code == 413
    assert services.llm.calls == []


def test_cross_studio_requests_do_not_share_state(api: TestClient, services: Services) -> None:
    services.studio_config.policies["studio_202"] = build_policy(
        studio_id="studio_202", ai_mode=AiMode.ALWAYS
    )
    post(api, build_request_payload(text="MENU"))

    other_studio = post(api, build_request_payload(text="1", business_id="studio_202")).json()

    assert CHOICES_EXPIRED in other_studio["response"]["text"]
