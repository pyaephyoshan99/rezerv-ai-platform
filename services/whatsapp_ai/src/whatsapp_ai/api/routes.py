"""Thin HTTP route handlers. Business logic lives outside this module."""

from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from rezerv_common.http.errors import ApiError, ErrorCode
from rezerv_common.structured_logging import correlation_id_var
from whatsapp_ai.models.requests import IncomingMessageRequest
from whatsapp_ai.models.responses import MessageResponse
from whatsapp_ai.orchestration.orchestrator import (
    MessageRejectedError,
    Orchestrator,
    RejectionReason,
)
from whatsapp_ai.readiness import ReadinessProbe

router = APIRouter()

_REJECTION_STATUS: dict[RejectionReason, tuple[int, ErrorCode]] = {
    RejectionReason.STUDIO_NOT_AUTHORIZED: (403, ErrorCode.STUDIO_NOT_AUTHORIZED),
    RejectionReason.STUDIO_POLICY_MISMATCH: (409, ErrorCode.STUDIO_POLICY_MISMATCH),
    RejectionReason.STUDIO_CONFIG_UNAVAILABLE: (503, ErrorCode.NOT_READY),
    RejectionReason.CONVERSATION_BUSY: (503, ErrorCode.CONVERSATION_BUSY),
    RejectionReason.MESSAGE_ID_CONFLICT: (409, ErrorCode.MESSAGE_ID_CONFLICT),
}
_CONVERSATION_BUSY_RETRY_AFTER_SECONDS = 1


class HealthResponse(BaseModel):
    """Body of the /health liveness response."""

    status: Literal["ok"]


class ReadinessResponse(BaseModel):
    """Body of the /ready response: 200 with `ready`, 503 with `not_ready`."""

    status: Literal["ready", "not_ready"]


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Liveness only: the process is running and serving requests."""
    return HealthResponse(status="ok")


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse}},
)
async def ready(request: Request) -> JSONResponse:
    """Readiness: all required dependencies are configured and healthy (FR-26)."""
    readiness_probe: ReadinessProbe = request.app.state.readiness_probe
    if await readiness_probe.is_ready():
        return JSONResponse(status_code=200, content={"status": "ready"})
    return JSONResponse(status_code=503, content={"status": "not_ready"})


@router.post("/api/v1/ai/messages", response_model=MessageResponse)
async def process_message(payload: IncomingMessageRequest, request: Request) -> MessageResponse:
    """Process one normalized text message from the gateway (FR-01)."""
    # The body's correlation ID is authoritative for this endpoint: it is used for the
    # remaining log lines and echoed in X-Correlation-ID, including on errors.
    correlation_id_var.set(payload.correlation_id)

    settings = request.app.state.settings
    if len(payload.recent_messages) > settings.conversation_max_messages:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR)

    orchestrator: Orchestrator | None = request.app.state.orchestrator
    if orchestrator is None:
        raise ApiError(503, ErrorCode.NOT_READY)
    try:
        return await orchestrator.process(payload)
    except MessageRejectedError as rejection:
        status_code, code = _REJECTION_STATUS[rejection.reason]
        retry_after = (
            _CONVERSATION_BUSY_RETRY_AFTER_SECONDS if code is ErrorCode.CONVERSATION_BUSY else None
        )
        raise ApiError(status_code, code, retry_after_seconds=retry_after) from None
