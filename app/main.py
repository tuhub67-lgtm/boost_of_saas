"""FastAPI application factory.

Initialises Sentry, structlog, and all middleware before routing.
Lifecycle: connect DB pool on startup, dispose on shutdown.
"""

from __future__ import annotations

import sentry_sdk
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration

from app.api.v1.router import v1_router
from app.config import get_settings
from app.database import dispose_engine
from app.limits.rate_limiter import GenerationLimitExceeded
from app.middleware.logging import RequestLoggingMiddleware, configure_logging

settings = get_settings()


def create_app() -> FastAPI:
    """Create and configure the FastAPI application.

    Returns:
        Configured FastAPI instance ready to serve.
    """
    configure_logging(settings.log_level)

    if settings.sentry_dsn:
        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            traces_sample_rate=settings.sentry_traces_sample_rate,
            integrations=[
                FastApiIntegration(transaction_style="endpoint"),
                SqlalchemyIntegration(),
            ],
            environment=settings.app_env,
            send_default_pii=False,  # No PII in Sentry events (152-ФЗ)
        )

    app = FastAPI(
        title="Богатырский Подъём API",
        version="0.1.0",
        description="AI-powered SaaS backend for micro-business content and autopublishing.",
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
        openapi_url="/openapi.json" if not settings.is_production else None,
    )

    # Middleware (order matters: outermost first)
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if not settings.is_production else [],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Routers
    app.include_router(v1_router)

    # Health check (no auth, no rate limit — used by Docker healthcheck and LB)
    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    # Exception handlers
    @app.exception_handler(GenerationLimitExceeded)
    async def generation_limit_handler(
        request: Request, exc: GenerationLimitExceeded
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "code": "generation_limit_exceeded",
                "message": str(exc),
                "plan": exc.plan,
                "used": exc.used,
                "limit": exc.limit,
            },
        )

    # Lifecycle
    @app.on_event("startup")
    async def on_startup() -> None:
        import structlog  # noqa: PLC0415

        structlog.get_logger(__name__).info(
            "app_starting", env=settings.app_env, version="0.1.0"
        )

    @app.on_event("shutdown")
    async def on_shutdown() -> None:
        await dispose_engine()

    return app


app = create_app()
