"""Request limits: maximum concurrent requests and maximum request body size.

Both are pure ASGI middleware so they act before FastAPI reads or parses the body.
"""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rezerv_common.http.errors import ErrorCode, error_response

# Liveness must keep answering under load, or the platform would restart a busy but
# healthy process.
_PATHS_EXEMPT_FROM_CONCURRENCY_LIMIT = frozenset({"/health"})
_SERVICE_BUSY_RETRY_AFTER_SECONDS = "1"


class ConcurrencyLimitMiddleware:
    """Rejects requests with 503 service_busy instead of queueing beyond the limit."""

    def __init__(self, app: ASGIApp, max_concurrent_requests: int) -> None:
        self.app = app
        self.max_concurrent_requests = max_concurrent_requests
        self.active_requests = 0  # Safe without a lock: one event loop per process.

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI call; /health and non-HTTP scopes skip the limit."""
        if scope["type"] != "http" or scope["path"] in _PATHS_EXEMPT_FROM_CONCURRENCY_LIMIT:
            await self.app(scope, receive, send)
            return

        if self.active_requests >= self.max_concurrent_requests:
            response = error_response(
                503,
                ErrorCode.SERVICE_BUSY,
                headers={"Retry-After": _SERVICE_BUSY_RETRY_AFTER_SECONDS},
            )
            await response(scope, receive, send)
            return

        self.active_requests += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.active_requests -= 1


class BodySizeLimitMiddleware:
    """Rejects bodies above the limit with 413, by Content-Length and by bytes received.

    The body is read here in full (it is small: at most the limit) before the route sees
    it. That covers chunked requests without a Content-Length, and the 413 is sent before
    FastAPI's body parsing could turn the failure into a 400.
    """

    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI call, answering 413 if the body goes over the limit."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if self._declared_length_exceeds_limit(scope):
            await self._send_too_large(scope, receive, send)
            return

        body = await self._read_body_within_limit(receive)
        if body is None:
            await self._send_too_large(scope, receive, send)
            return
        await self.app(scope, _replay(body, receive), send)

    async def _read_body_within_limit(self, receive: Receive) -> bytes | None:
        """Read the whole body; None as soon as it passes the limit.

        A client that disconnects mid-body yields what was read; the route then sees the
        disconnect on its next receive.
        """
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return bytes(body)
            body += message.get("body", b"")
            if len(body) > self.max_body_bytes:
                return None
            if not message.get("more_body", False):
                return bytes(body)

    def _declared_length_exceeds_limit(self, scope: Scope) -> bool:
        """Whether Content-Length is over the limit; a malformed value counts as over."""
        for header_name, header_value in scope.get("headers", []):
            if header_name == b"content-length":
                try:
                    return int(header_value) > self.max_body_bytes
                except ValueError:
                    # A malformed Content-Length is rejected rather than trusted.
                    return True
        return False

    async def _send_too_large(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer 413 request_too_large."""
        response = error_response(413, ErrorCode.REQUEST_TOO_LARGE)
        await response(scope, receive, send)


def _replay(body: bytes, receive: Receive) -> Receive:
    """Return a receive that hands over the already read body once, then the real receive."""
    body_sent = False

    async def receive_replayed() -> Message:
        """Give the buffered body first; afterwards wait for the client as usual."""
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return receive_replayed
