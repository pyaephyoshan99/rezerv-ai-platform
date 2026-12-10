"""Request body size and concurrency limits."""

from collections.abc import Iterator

import anyio
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.types import Receive, Scope, Send

from rezerv_common.http.request_limits import ConcurrencyLimitMiddleware
from services.whatsapp_ai.tests.conftest import AUTHORIZATION_HEADERS, SettingsFactory
from whatsapp_ai.main import create_app

MAX_BODY_BYTES = 2_048
UPLOAD_TEST_PATH = "/api/v1/test-upload"


@pytest.fixture
def upload_client(make_settings: SettingsFactory) -> TestClient:
    """A test client for an app with a small body limit and a test-only upload route."""
    app = create_app(make_settings(max_request_body_bytes=MAX_BODY_BYTES))

    @app.post(UPLOAD_TEST_PATH)
    async def upload(request: Request) -> dict[str, int]:
        return {"received_bytes": len(await request.body())}

    return TestClient(app)


def test_body_within_limit_is_accepted(upload_client: TestClient) -> None:
    response = upload_client.post(
        UPLOAD_TEST_PATH, content=b"x" * MAX_BODY_BYTES, headers=AUTHORIZATION_HEADERS
    )

    assert response.status_code == 200
    assert response.json() == {"received_bytes": MAX_BODY_BYTES}


def test_body_above_declared_length_is_rejected(upload_client: TestClient) -> None:
    response = upload_client.post(
        UPLOAD_TEST_PATH, content=b"x" * (MAX_BODY_BYTES + 1), headers=AUTHORIZATION_HEADERS
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


def test_chunked_body_above_limit_is_rejected(upload_client: TestClient) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(4):
            yield b"x" * 1_024

    response = upload_client.post(UPLOAD_TEST_PATH, content=chunks(), headers=AUTHORIZATION_HEADERS)

    assert response.status_code == 413


def test_chunked_body_above_limit_is_413_on_the_message_endpoint(
    make_settings: SettingsFactory,
) -> None:
    """Regression (review SEC-09): FastAPI's own body parsing used to turn this into 400."""
    client = TestClient(create_app(make_settings(max_request_body_bytes=MAX_BODY_BYTES)))

    def chunks() -> Iterator[bytes]:
        for _ in range(4):
            yield b"x" * 1_024

    response = client.post("/api/v1/ai/messages", content=chunks(), headers=AUTHORIZATION_HEADERS)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


@pytest.mark.anyio
async def test_requests_above_concurrency_limit_are_rejected() -> None:
    first_request_started = anyio.Event()
    release_first_request = anyio.Event()

    async def slow_app(scope: Scope, receive: Receive, send: Send) -> None:
        first_request_started.set()
        await release_first_request.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = ConcurrencyLimitMiddleware(slow_app, max_concurrent_requests=1)
    statuses: list[int] = []

    async def call(path: str) -> None:
        scope = {"type": "http", "method": "POST", "path": path, "headers": []}

        async def receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict) -> None:
            if message["type"] == "http.response.start":
                statuses.append(message["status"])

        await middleware(scope, receive, send)

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(call, "/api/v1/ai/messages")
        await first_request_started.wait()
        await call("/api/v1/ai/messages")
        assert statuses == [503]
        release_first_request.set()

    assert statuses == [503, 200]
    assert middleware.active_requests == 0


def test_busy_response_has_retry_after(make_settings: SettingsFactory) -> None:
    app: FastAPI = create_app(make_settings(max_concurrent_requests=1))
    client = TestClient(app)
    client.get("/health")  # Builds the middleware stack.
    limiter = _find_concurrency_limiter(app)
    assert limiter is not None
    limiter.active_requests = 1  # Simulate one request already in flight.

    busy_response = client.get("/ready")
    health_response = client.get("/health")

    assert busy_response.status_code == 503
    assert busy_response.json()["error"]["code"] == "service_busy"
    assert busy_response.headers["Retry-After"] == "1"
    assert health_response.status_code == 200, "liveness must stay exempt"


def _find_concurrency_limiter(app: FastAPI) -> ConcurrencyLimitMiddleware | None:
    """Walk the built middleware stack and return the concurrency limiter, or None."""
    layer = app.middleware_stack
    while layer is not None:
        if isinstance(layer, ConcurrencyLimitMiddleware):
            return layer
        layer = getattr(layer, "app", None)
    return None
