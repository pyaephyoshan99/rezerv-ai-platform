"""Error response schema and correlation IDs on success and error responses."""

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from rezerv_common.http.request_context import CORRELATION_ID_HEADER, resolve_correlation_id
from services.whatsapp_ai.tests.conftest import AUTHORIZATION_HEADERS


class StrictRequest(BaseModel):
    """A request body with one required integer field."""

    count: int


def test_unknown_route_uses_error_schema(client: TestClient) -> None:
    response = client.get("/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "not_found", "message": "The requested resource does not exist."}
    }


def test_wrong_method_uses_error_schema(client: TestClient) -> None:
    response = client.post("/health")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


@pytest.mark.parametrize(
    ("status", "expected_code"),
    [(400, "bad_request"), (418, "bad_request"), (502, "internal_error")],
)
def test_unmapped_http_status_gets_a_code_matching_its_class(
    app: FastAPI, status: int, expected_code: str
) -> None:
    @app.get("/api/v1/test-status")
    async def raise_status() -> None:
        raise HTTPException(status_code=status, detail="internal detail")

    response = TestClient(app).get("/api/v1/test-status", headers=AUTHORIZATION_HEADERS)

    assert response.status_code == status
    assert response.json()["error"]["code"] == expected_code
    assert "internal detail" not in response.text


def test_validation_error_never_echoes_submitted_values(app: FastAPI) -> None:
    @app.post("/api/v1/test-strict")
    async def strict(payload: StrictRequest) -> dict[str, int]:
        return {"count": payload.count}

    client = TestClient(app)
    response = client.post(
        "/api/v1/test-strict",
        json={"count": "private customer text"},
        headers=AUTHORIZATION_HEADERS,
    )

    assert response.status_code == 422
    assert response.json() == {
        "error": {"code": "validation_error", "message": "The request payload is invalid."}
    }
    assert "private customer text" not in response.text


def test_unexpected_error_returns_safe_500_with_correlation_id(app: FastAPI) -> None:
    @app.get("/api/v1/test-crash")
    async def crash() -> None:
        raise RuntimeError("internal detail that must not leak")

    client = TestClient(app)
    response = client.get(
        "/api/v1/test-crash",
        headers={**AUTHORIZATION_HEADERS, CORRELATION_ID_HEADER: "req_crash_1"},
    )

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "internal detail" not in response.text
    assert response.headers[CORRELATION_ID_HEADER] == "req_crash_1"


def test_safe_gateway_correlation_id_is_echoed(client: TestClient) -> None:
    response = client.get("/health", headers={CORRELATION_ID_HEADER: "req_01JEXAMPLE"})

    assert response.headers[CORRELATION_ID_HEADER] == "req_01JEXAMPLE"


def test_correlation_id_is_echoed_on_error_responses(client: TestClient) -> None:
    response = client.post("/api/v1/ai/messages", headers={CORRELATION_ID_HEADER: "req_401"})

    assert response.status_code == 401
    assert response.headers[CORRELATION_ID_HEADER] == "req_401"


def test_unsafe_correlation_id_is_replaced() -> None:
    generated = resolve_correlation_id("bad value\nwith=injection")

    assert generated.startswith("gen_")
    assert "\n" not in generated


def test_missing_correlation_id_is_generated() -> None:
    assert resolve_correlation_id(None).startswith("gen_")
    assert resolve_correlation_id("x" * 129).startswith("gen_")
