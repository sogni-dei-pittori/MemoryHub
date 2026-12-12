"""APIKey Bearer authentication with constant-time compare and failure throttling.

Throttling only ever blocks *failed* attempts: a valid key is always accepted,
otherwise a legitimate user could lock themselves out with typos.
"""
from __future__ import annotations

import hmac
import threading
import time

from fastapi import HTTPException, Request, status

_LOCK = threading.Lock()
_FAILURES: dict[str, list[float]] = {}
_BLOCKED_UNTIL: dict[str, float] = {}

_MAX_FAILURES = 20        # per window
_WINDOW_SECONDS = 60.0
_BLOCK_SECONDS = 60.0


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _prune(now: float, ip: str) -> list[float]:
    stamps = [t for t in _FAILURES.get(ip, []) if now - t < _WINDOW_SECONDS]
    if stamps:
        _FAILURES[ip] = stamps
    else:
        _FAILURES.pop(ip, None)
    return stamps


def _matches(token: str, expected: str) -> bool:
    """Constant-time compare that tolerates non-ASCII input.

    hmac.compare_digest raises TypeError when either str contains non-ASCII
    characters, which used to surface as HTTP 500 instead of a clean 401.
    """
    try:
        return hmac.compare_digest(token.encode("utf-8", "surrogatepass"),
                                   expected.encode("utf-8", "surrogatepass"))
    except (UnicodeError, TypeError):
        return False


def verify_api_key(request: Request) -> str:
    expected = getattr(request.app.state, "api_key", None)
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="服务未配置访问密钥",
        )

    ip = _client_ip(request)
    now = time.time()

    auth = request.headers.get("Authorization", "")
    scheme, _, token = auth.partition(" ")
    token = token.strip()

    ok = scheme.lower() == "bearer" and bool(token) and _matches(token, expected)

    if ok:
        # A correct key always wins, even if this IP is throttled
        with _LOCK:
            _FAILURES.pop(ip, None)
            _BLOCKED_UNTIL.pop(ip, None)
        return token

    with _LOCK:
        blocked_until = _BLOCKED_UNTIL.get(ip, 0)
    if blocked_until > now:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="认证失败次数过多，请稍后再试",
        )

    _record_failure(ip, now)
    if not token or scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="需要在 Authorization 头中提供 Bearer 密钥",
        )
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="访问密钥无效")


def _record_failure(ip: str, now: float) -> None:
    with _LOCK:
        stamps = _prune(now, ip)
        stamps.append(now)
        _FAILURES[ip] = stamps
        if len(stamps) >= _MAX_FAILURES:
            _BLOCKED_UNTIL[ip] = now + _BLOCK_SECONDS
            _FAILURES.pop(ip, None)
        # 顺便清掉已经过期的封禁，避免长期运行后字典只增不减
        for key in [k for k, until in _BLOCKED_UNTIL.items() if until <= now]:
            _BLOCKED_UNTIL.pop(key, None)
