"""Structured JSON logging configuration via structlog.

PII masking: phone and email fields are redacted in all log output.
"""

from __future__ import annotations

import logging
import re
import uuid

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

# Regex patterns for PII redaction in log values
_PHONE_RE = re.compile(r"\+?7[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}")
_EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")


def _mask_pii(event_dict: dict[str, object]) -> dict[str, object]:
    """Structlog processor: redact phone and email from log values (152-ФЗ)."""
    for key, value in event_dict.items():
        if isinstance(value, str):
            value = _PHONE_RE.sub("[PHONE]", value)
            value = _EMAIL_RE.sub("[EMAIL]", value)
            event_dict[key] = value
    return event_dict


def configure_logging(log_level: str = "INFO") -> None:
    """Configure structlog with JSON output and PII masking."""
    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        _mask_pii,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, log_level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

    # Suppress noisy third-party loggers in production
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Log every request with method, path, status, and latency."""

    async def dispatch(self, request: Request, call_next: object) -> Response:
        import time  # noqa: PLC0415

        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        logger = structlog.get_logger(__name__)
        start = time.monotonic()

        response: Response = await call_next(request)  # type: ignore[arg-type, assignment]

        latency_ms = int((time.monotonic() - start) * 1000)
        logger.info(
            "http_request",
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            latency_ms=latency_ms,
        )
        response.headers["X-Request-ID"] = request_id
        return response
