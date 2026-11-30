"""Consistent, safe error responses.

Every error body has the shape {"error": {"code": "...", "message": "..."}}. Bodies never
contain stack traces, customer text or internal schemas.
"""

import logging
from enum import StrEnum

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from rezerv_common.structured_logging import log_fields

logger = logging.getLogger(__name__)

# The pydantic error type a request model raises for non-text input (see a service's request
# models); it is answered with 422 unsupported_input instead of validation_error.
UNSUPPORTED_INPUT_ERROR_TYPE = "unsupported_input"


class ErrorCode(StrEnum):
    """Machine-readable `error.code` values returned to a service's caller.

    Each code has a fixed, customer-safe message in `_MESSAGES`.
    """

    UNAUTHORIZED = "unauthorized"
    STUDIO_NOT_AUTHORIZED = "studio_not_authorized"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    STUDIO_POLICY_MISMATCH = "studio_policy_mismatch"
    MESSAGE_ID_CONFLICT = "message_id_conflict"
    REQUEST_TOO_LARGE = "request_too_large"
    UNSUPPORTED_INPUT = "unsupported_input"
    VALIDATION_ERROR = "validation_error"
    BAD_REQUEST = "bad_request"
    CONVERSATION_BUSY = "conversation_busy"
    NOT_READY = "not_ready"
    SERVICE_BUSY = "service_busy"
    AUTHENTICATION_NOT_CONFIGURED = "authentication_not_configured"
    INTERNAL_ERROR = "internal_error"


_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.UNAUTHORIZED: "Missing or invalid credential.",
    ErrorCode.STUDIO_NOT_AUTHORIZED: "The studio is not authorized for this service.",
    ErrorCode.NOT_FOUND: "The requested resource does not exist.",
    ErrorCode.METHOD_NOT_ALLOWED: "The HTTP method is not allowed for this resource.",
    ErrorCode.STUDIO_POLICY_MISMATCH: "The gateway studio policy version is out of date.",
    ErrorCode.REQUEST_TOO_LARGE: "The request body is too large.",
    ErrorCode.UNSUPPORTED_INPUT: "Only plain-text messages are supported.",
    ErrorCode.VALIDATION_ERROR: "The request payload is invalid.",
    ErrorCode.BAD_REQUEST: "The request could not be processed.",
    ErrorCode.CONVERSATION_BUSY: "The conversation is busy. Retry later.",
    ErrorCode.MESSAGE_ID_CONFLICT: "The message_id is already used in another conversation.",
    ErrorCode.NOT_READY: "The service is not ready. Retry with backoff.",
    ErrorCode.SERVICE_BUSY: "The service is busy. Retry with backoff.",
    ErrorCode.AUTHENTICATION_NOT_CONFIGURED: "Service authentication is not configured.",
    ErrorCode.INTERNAL_ERROR: "An unexpected error occurred.",
}

_CODES_BY_HTTP_STATUS: dict[int, ErrorCode] = {
    401: ErrorCode.UNAUTHORIZED,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    413: ErrorCode.REQUEST_TOO_LARGE,
}


class ApiError(Exception):
    """An expected failure that maps to a defined HTTP status and error code."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        *,
        retry_after_seconds: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code.value)
        self.status_code = status_code
        self.code = code
        self.headers = dict(headers or {})
        if retry_after_seconds is not None:
            self.headers["Retry-After"] = str(retry_after_seconds)


def error_body(code: ErrorCode) -> dict[str, dict[str, str]]:
    """Return the JSON error body for a code, with its fixed message."""
    return {"error": {"code": code.value, "message": _MESSAGES[code]}}


def error_response(
    status_code: int, code: ErrorCode, headers: dict[str, str] | None = None
) -> JSONResponse:
    """Build a JSON error response; also usable directly from ASGI middleware."""
    return JSONResponse(status_code=status_code, content=error_body(code), headers=headers)


async def _handle_api_error(_request: Request, error: ApiError) -> JSONResponse:
    """Answer an ApiError raised by a route with its status, error code and headers."""
    return error_response(error.status_code, error.code, error.headers)


async def _handle_validation_error(
    _request: Request, error: RequestValidationError
) -> JSONResponse:
    """Answer 422 for an invalid payload, logging only the failing field paths.

    Non-text input gets `unsupported_input`; every other problem gets `validation_error`.
    """
    # Field locations and error types only: never the submitted values.
    errors = error.errors()
    failed_fields = ",".join(".".join(str(part) for part in item["loc"]) for item in errors)
    logger.info("request_validation_failed", extra=log_fields(fields=failed_fields))
    if any(item["type"] == UNSUPPORTED_INPUT_ERROR_TYPE for item in errors):
        return error_response(422, ErrorCode.UNSUPPORTED_INPUT)
    return error_response(422, ErrorCode.VALIDATION_ERROR)


async def _handle_http_exception(_request: Request, error: StarletteHTTPException) -> JSONResponse:
    """Map Starlette's HTTP errors (404, 405 and so on) to the standard error body.

    Statuses without a defined code keep their status and use `bad_request` for 4xx (a
    client problem the gateway must not retry) or `internal_error` for 5xx.
    """
    fallback = ErrorCode.BAD_REQUEST if error.status_code < 500 else ErrorCode.INTERNAL_ERROR
    code = _CODES_BY_HTTP_STATUS.get(error.status_code, fallback)
    return error_response(error.status_code, code, getattr(error, "headers", None))


def register_error_handlers(app: FastAPI) -> None:
    """Install the handlers that turn expected errors into the standard error body."""
    app.add_exception_handler(ApiError, _handle_api_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    # Unexpected exceptions are handled by RequestContextMiddleware, so the 500 response
    # still carries the X-Correlation-ID header.
