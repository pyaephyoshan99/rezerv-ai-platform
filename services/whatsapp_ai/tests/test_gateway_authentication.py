"""Gateway bearer-token authentication of /api/ routes."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from services.whatsapp_ai.tests.conftest import AUTHORIZATION_HEADERS, SettingsFactory
from whatsapp_ai.main import create_app

PROTECTED_TEST_PATH = "/api/v1/test-echo"


class EchoRequest(BaseModel):
    """The request body of the test-only protected route."""

    text: str


def build_client_with_protected_route(app: FastAPI) -> TestClient:
    """Adds a test-only route under /api/ so authentication can be exercised.

    Production code has no test routes.
    """

    @app.post(PROTECTED_TEST_PATH)
    async def echo(payload: EchoRequest) -> dict[str, str]:
        return {"text": payload.text}

    return TestClient(app)


def test_missing_credential_is_rejected(app: FastAPI) -> None:
    client = build_client_with_protected_route(app)

    response = client.post(PROTECTED_TEST_PATH, json={"text": "hello"})

    assert response.status_code == 401
    assert response.json() == {
        "error": {"code": "unauthorized", "message": "Missing or invalid credential."}
    }
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_wrong_token_is_rejected(app: FastAPI) -> None:
    client = build_client_with_protected_route(app)

    response = client.post(
        PROTECTED_TEST_PATH,
        json={"text": "hello"},
        headers={"Authorization": "Bearer wrong-token-wrong-token-wrong-token"},
    )

    assert response.status_code == 401


def test_non_bearer_scheme_is_rejected(app: FastAPI) -> None:
    client = build_client_with_protected_route(app)

    response = client.post(
        PROTECTED_TEST_PATH, json={"text": "hello"}, headers={"Authorization": "Basic abc"}
    )

    assert response.status_code == 401


def test_valid_token_is_accepted(app: FastAPI) -> None:
    client = build_client_with_protected_route(app)

    response = client.post(
        PROTECTED_TEST_PATH, json={"text": "hello"}, headers=AUTHORIZATION_HEADERS
    )

    assert response.status_code == 200
    assert response.json() == {"text": "hello"}


def test_authentication_runs_before_body_validation(app: FastAPI) -> None:
    client = build_client_with_protected_route(app)

    response = client.post(
        PROTECTED_TEST_PATH,
        content=b"{not valid json",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 401


def test_unconfigured_token_fails_closed(make_settings: SettingsFactory) -> None:
    app = create_app(make_settings(internal_api_token=None))
    client = build_client_with_protected_route(app)

    response = client.post(PROTECTED_TEST_PATH, json={"text": "hello"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "authentication_not_configured"


def test_explicit_local_bypass_skips_authentication(make_settings: SettingsFactory) -> None:
    app = create_app(make_settings(internal_api_auth_mode="disabled", internal_api_token=None))
    client = build_client_with_protected_route(app)

    response = client.post(PROTECTED_TEST_PATH, json={"text": "hello"})

    assert response.status_code == 200


def test_probes_do_not_require_authentication(client: TestClient) -> None:
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code in (200, 503)
