"""Application factory: HTTP stack, lifespan and middleware order."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from rezerv_common.http.errors import register_error_handlers
from rezerv_common.http.request_context import RequestContextMiddleware
from rezerv_common.http.request_limits import BodySizeLimitMiddleware, ConcurrencyLimitMiddleware
from rezerv_common.structured_logging import configure_logging, log_fields
from whatsapp_ai.api.routes import router
from whatsapp_ai.api.security import GatewayAuthenticationMiddleware
from whatsapp_ai.config import AppEnvironment, ConfigurationError, Settings, load_settings
from whatsapp_ai.dependencies import (
    ServiceDependencies,
    build_dependencies,
    build_orchestrator,
    build_readiness_probe,
)
from whatsapp_ai.localization.customer_copy import COPY_APPROVED_FOR_PRODUCTION
from whatsapp_ai.localization.fixed_text_translations import SOURCE_VERSION
from whatsapp_ai.orchestration.orchestrator import utc_now
from whatsapp_ai.readiness import ReadinessProbe
from whatsapp_ai.storage.cleanup import run_cleanup_loop

logger = logging.getLogger(__name__)

SERVICE_NAME = "rezerv-whatsapp-ai"


def create_app(
    settings: Settings | None = None, dependencies: ServiceDependencies | None = None
) -> FastAPI:
    """Build the app. Tests pass `dependencies`; production builds them in the lifespan."""
    settings = settings or load_settings()
    configure_logging(settings.log_level)
    if settings.app_env is AppEnvironment.PRODUCTION and not COPY_APPROVED_FOR_PRODUCTION:
        raise ConfigurationError(
            "Customer copy is not approved for production (customer_copy.yaml, D-13)"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        """Open the dependencies and start the cleanup loop; close everything on shutdown."""
        logger.info(
            "service_starting",
            extra=log_fields(
                service=SERVICE_NAME,
                app_env=settings.app_env.value,
                auth_mode=settings.internal_api_auth_mode.value,
            ),
        )
        async with AsyncExitStack() as resources:
            wired = dependencies or await build_dependencies(settings, resources)
            app.state.readiness_probe = await build_readiness_probe(settings, wired)
            app.state.orchestrator = build_orchestrator(settings, wired)
            if wired.store is not None:
                cleanup = asyncio.create_task(
                    run_cleanup_loop(
                        wired.store, settings.cleanup_interval_seconds, utc_now, SOURCE_VERSION
                    )
                )
                resources.push_async_callback(_cancel, cleanup)
            yield
        logger.info("service_stopped", extra=log_fields(service=SERVICE_NAME))

    # Interactive docs and the OpenAPI route are disabled: only /health, /ready and the
    # message endpoint may exist (FR-22). The contract is documented in docs/.
    app = FastAPI(
        title="Rezerv WhatsApp AI",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.readiness_probe = ReadinessProbe()
    app.state.orchestrator = None

    register_error_handlers(app)
    app.include_router(router)

    # Starlette runs the middleware added last first. Effective order per request:
    # request context -> concurrency limit -> gateway authentication -> body size -> app.
    # Authentication precedes any body handling, so unauthenticated callers learn nothing
    # about payload rules.
    app.add_middleware(BodySizeLimitMiddleware, max_body_bytes=settings.max_request_body_bytes)
    app.add_middleware(GatewayAuthenticationMiddleware, settings=settings)
    app.add_middleware(
        ConcurrencyLimitMiddleware, max_concurrent_requests=settings.max_concurrent_requests
    )
    app.add_middleware(RequestContextMiddleware)
    return app


async def _cancel(task: asyncio.Task) -> None:
    """Cancel a background task and wait for it to finish."""
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
