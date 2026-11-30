"""Outermost middleware: correlation ID, request completion log and last-resort errors.

The correlation ID comes from the gateway's X-Correlation-ID header when it is a safe
opaque value, otherwise one is generated. It is echoed on every response, including
errors, and attached to every log line written while the request is processed.
"""

import logging
import re
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rezerv_common.http.errors import ErrorCode, error_response
from rezerv_common.structured_logging import correlation_id_var, log_fields

logger = logging.getLogger(__name__)

CORRELATION_ID_HEADER = "X-Correlation-ID"
# Restricting the character set keeps gateway-supplied IDs safe to log.
_SAFE_CORRELATION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def resolve_correlation_id(header_value: str | None) -> str:
    """Return the gateway's correlation ID when it is safe, otherwise a new `gen_` ID.

    Safe means 1 to 128 characters of letters, digits, `.`, `_`, `:` or `-`.
    """
    if header_value and _SAFE_CORRELATION_ID.fullmatch(header_value):
        return header_value
    return f"gen_{uuid.uuid4().hex}"


class RequestContextMiddleware:
    """Outermost ASGI middleware: sets the correlation ID, logs each request, catches crashes.

    The correlation ID is stored in `correlation_id_var` for the request and returned in the
    X-Correlation-ID response header. Every request ends with one `request_completed` log
    line. An unhandled exception becomes a 500 `internal_error` if no response has started.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI call; non-HTTP scopes pass through untouched."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming_header = _read_header(scope, CORRELATION_ID_HEADER)
        correlation_id = resolve_correlation_id(incoming_header)
        context_token = correlation_id_var.set(correlation_id)
        started_at = time.perf_counter()
        response_status: int | None = None

        async def send_with_correlation_id(message: Message) -> None:
            """Send one response message, adding the correlation ID header to its start."""
            nonlocal response_status
            if message["type"] == "http.response.start":
                response_status = message["status"]
                # A route may have adopted a more specific ID (the message body's).
                current_id = correlation_id_var.get() or correlation_id
                MutableHeaders(scope=message)[CORRELATION_ID_HEADER] = current_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_correlation_id)
        except Exception:
            logger.exception("unhandled_error")
            if response_status is None:
                response = error_response(500, ErrorCode.INTERNAL_ERROR)
                await response(scope, receive, send_with_correlation_id)
        finally:
            duration_ms = round((time.perf_counter() - started_at) * 1000, 1)
            logger.info(
                "request_completed",
                extra=log_fields(
                    method=scope["method"],
                    path=scope["path"],
                    status=response_status,
                    duration_ms=duration_ms,
                ),
            )
            correlation_id_var.reset(context_token)


def _read_header(scope: Scope, name: str) -> str | None:
    """Return the first value of a request header from the ASGI scope, or None."""
    wanted = name.lower().encode("latin-1")
    for header_name, header_value in scope.get("headers", []):
        if header_name == wanted:
            return header_value.decode("latin-1")
    return None
