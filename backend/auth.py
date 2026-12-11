"""APIKey Bearer authentication with constant-time compare and basic throttling."""
from __future__ import annotations

import hmac
import threading
import time

from fastapi import HTTPException, Request, status

_LOCK = threading.Lock()
_FAILURES: dict[str, list[float]] = {}

_MAX_FAILURES = 20        # per window
_WINDOW_SECONDS = 60.0
_BLOCK_SECONDS = 60.0
_hits: dict[str, float] = {}


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _prune(now: float, ip: str) -> list[float]:
    stamps = [t for t in _FAILURES.get(ip, []) if now - t < _WINDOW_SECONDS]
    if stamps:
        _FAILURES[ip] = stamps
    else:
        _FAILURES.pop(ip, None)
    return stamps


def verify_api_key(request: Request) -> str:
    """Extract and verify the Bearer token from the Authorization header."""
    expected = getattr(request.app.state, "api_key", None)
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="服务未配置访问密钥",
        )

    ip = _client_ip(request)
    now = time.time()

    with _LOCK:
        blocked_until = _hits.get(ip, 0)
        if blocked_until > now:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="认证失败次数过多，请稍后再试",
            )

    auth = request.headers.get("Authorization", "")
    scheme, _, token = auth.partition(" ")
    token = token.strip()

    if scheme.lower() != "bearer" or not token:
        _record_failure(ip, now)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="需要在 Authorization 头中提供 Bearer 密钥",
        )

    if not hmac.compare_digest(token, expected):
        _record_failure(ip, now)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="访问密钥无效")

    with _LOCK:
        _FAILURES.pop(ip, None)
    return token


def _record_failure(ip: str, now: float) -> None:
    with _LOCK:
        stamps = _prune(now, ip)
        stamps.append(now)
        _FAILURES[ip] = stamps
        if len(stamps) >= _MAX_FAILURES:
            _hits[ip] = now + _BLOCK_SECONDS
            _FAILURES.pop(ip, None)
