"""FastAPI application and Uvicorn entrypoint."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from mainsequence_runtime import install_runtime_layers

from ms_tau_sdk import __version__
from ms_tau_sdk.api import a2a, chat, conversations, health, inspection, local_chat, sessions
from ms_tau_sdk.api.request_identity import install_request_identity
from ms_tau_sdk.application import ApplicationServices
from ms_tau_sdk.errors import TauSDKError
from ms_tau_sdk.logging import RequestContextMiddleware, configure_logging
from ms_tau_sdk.runtime.deployment_health import (
    install_tau_deployment_readiness_adapter,
)
from ms_tau_sdk.settings import TauSDKSettings, get_settings

logger = structlog.get_logger(__name__)
LOCAL_UNSUPPORTED_PATH_PREFIXES = ("/internal/a2a",)
# Response headers a trusted cross-origin chat client must read: the canonical
# session of a `POST /api/chat` stream and the stream protocol marker.
CORS_EXPOSED_HEADERS = ("X-Agent-Session-Uid", "x-vercel-ai-ui-message-stream")


def create_app(
    settings: TauSDKSettings | None = None,
    *,
    services_factory: Callable[[TauSDKSettings], ApplicationServices] = ApplicationServices.create,
) -> FastAPI:
    """Build the ASGI application without starting network dependencies."""
    resolved = settings or get_settings()
    configure_logging(
        resolved.log_level,
        machine_sink=resolved.log_machine_sink,
        human_sink=resolved.log_human_sink,
        file_path=resolved.local_log_path if resolved.local_mode else None,
    )
    if resolved.local_mode and not resolved.loopback_bind:
        logger.warning(
            "local_mode.external_bind",
            message=(
                "Local mode is bound beyond loopback; accepted requests act with the "
                "authenticated Main Sequence user's live platform authority"
            ),
            host=resolved.host,
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "runtime.started",
            message="Main Sequence TAU SDK process started",
            runtime_kind="coding_agent",
            runtime="tau",
            version=__version__,
        )
        services = services_factory(resolved)
        app.state.services = services
        app.state.settings = resolved
        app.state.backend = services.backend
        app.state.provider_factory = services.providers
        app.state.runtime_manager = services.runtime
        task_reconciler: asyncio.Task[None] | None = None
        try:
            await services.start()
            task_reconciler = await a2a.start_local_task_reconciler(
                services.backend,
                services.runtime,
                resolved,
            )
            logger.info(
                "runtime.ready",
                message="Main Sequence TAU SDK process is ready",
                runtime_kind="coding_agent",
                runtime="tau",
                version=__version__,
            )
            yield
        finally:
            logger.info(
                "runtime.shutdown.started",
                message="Main Sequence TAU SDK shutdown started",
                runtime_kind="coding_agent",
                runtime="tau",
            )
            if task_reconciler is not None:
                task_reconciler.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task_reconciler
            await services.aclose()
            logger.info(
                "runtime.shutdown",
                message="Main Sequence TAU SDK stopped",
                runtime_kind="coding_agent",
                runtime="tau",
            )

    app = FastAPI(
        title="Main Sequence TAU SDK",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    install_tau_deployment_readiness_adapter(app)
    # The platform's deployment health answer, `GET /ms-health-deployment`, comes from
    # mainsequence-runtime. Its layer wraps the finished middleware stack when Starlette builds it,
    # so it stays outside every middleware added here or after this function returns, and it is
    # not a route. It reads the readiness check published just above. The request log, CORS and
    # the WebSocket handling stay this SDK's own, so only the health answer is installed.
    install_runtime_layers(
        app,
        component="ms_tau_sdk.http",
        runtime_kind="coding_agent",
        request_log=False,
        cors=False,
        websocket_check=False,
    )
    # Added first, so it is the innermost middleware: request logging and CORS still wrap what it
    # rejects. In hosted mode it admits a request only with the platform's signed assertion.
    install_request_identity(app, resolved)
    if resolved.trusted_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved.trusted_origins),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=list(CORS_EXPOSED_HEADERS),
        )
    app.add_middleware(RequestContextMiddleware)

    @app.middleware("http")
    async def local_mode_capability_boundary(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if resolved.local_mode and request.url.path.startswith(LOCAL_UNSUPPORTED_PATH_PREFIXES):
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "error": "local_mode_capability_unsupported",
                    "message": (
                        "This route requires a registered Main Sequence Agent or AgentSession"
                    ),
                    "detail": {"mode": "local", "path": request.url.path},
                },
            )
        return await call_next(request)

    @app.exception_handler(TauSDKError)
    async def sdk_error_handler(request: Request, error: TauSDKError) -> JSONResponse:
        del request
        return JSONResponse(
            status_code=error.status_code,
            content={
                "ok": False,
                "error": error.code,
                "message": str(error),
                "detail": error.detail,
            },
        )

    app.include_router(health.router)
    app.include_router(chat.router)
    app.include_router(a2a.router)
    app.include_router(conversations.router)
    app.include_router(local_chat.router)
    app.include_router(sessions.router)
    app.include_router(inspection.router)
    return app
