"""Global exception handlers and structured logging."""
from __future__ import annotations

import logging
import sys
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stdout,
    )


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        logger = logging.getLogger("http")
        logger.info(f"{request.method} {request.url.path}")
        try:
            response = await call_next(request)
            logger.info(f"  -> {response.status_code}")
            return response
        except Exception as e:  # noqa: BLE001 - log then re-raise to the handler
            logger.exception(f"  -> ERROR: {e}")
            raise


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Minimal hardening headers. The page is same-origin and inline-styled."""

    _CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'none'; "
        "form-action 'self'"
    )

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Content-Security-Policy", self._CSP)
        return response


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(Exception)
    async def unhandled_exception(request: Request, exc: Exception):
        # Never leak paths, SQL fragments or upstream responses to the client.
        error_id = uuid.uuid4().hex[:12]
        logging.getLogger("error").exception(f"[{error_id}] {request.method} {request.url.path}")
        return JSONResponse(
            status_code=500,
            content={
                "error": "internal_server_error",
                "error_id": error_id,
                "message": "服务内部错误，详情见服务端日志",
            },
        )
