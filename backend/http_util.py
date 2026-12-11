"""HTTP helpers shared by the LLM and embedding clients."""
from __future__ import annotations

import httpx

_STRIP_SUFFIXES = ("/chat/completions", "/embeddings", "/models", "/completions")


def normalize_base_url(url: str) -> str:
    """Accept messy user input and return a usable API root.

    Handles: missing scheme, trailing slash, and users pasting the full
    endpoint (https://host/v1/chat/completions) instead of the root.
    """
    u = (url or "").strip().rstrip("/")
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    changed = True
    while changed:
        changed = False
        for suffix in _STRIP_SUFFIXES:
            if u.endswith(suffix):
                u = u[: -len(suffix)].rstrip("/")
                changed = True
    return u


def base_url_candidates(url: str) -> list[str]:
    """Most vendors expose /v1, some relays expose the root directly."""
    u = normalize_base_url(url)
    if not u:
        return []
    out = [u]
    if not u.endswith("/v1"):
        out.append(u + "/v1")
    return out


_STATUS_HINTS = {
    400: "请求格式不被接受",
    401: "API Key 无效或已过期",
    403: "无权限访问该模型",
    404: "接口地址或模型不存在",
    413: "请求内容过大",
    422: "参数不被接受",
    429: "请求过于频繁或额度用尽",
    500: "服务端内部错误",
    502: "网关错误（中转站上游异常）",
    503: "服务暂不可用",
    504: "网关超时",
}


def human_http_error(r: httpx.Response) -> str:
    """Turn an HTTP error response into a readable Chinese message."""
    msg = ""
    try:
        data = r.json()
    except Exception:
        data = None

    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or err.get("code") or "")
        elif isinstance(err, str):
            msg = err
        if not msg:
            for key in ("message", "msg", "detail"):
                if data.get(key):
                    msg = str(data[key])
                    break
    if not msg:
        msg = (r.text or "").strip()[:200]

    hint = _STATUS_HINTS.get(r.status_code, f"HTTP {r.status_code}")
    if msg:
        return f"{hint}｜{msg}"
    return hint


def auth_headers(api_key: str) -> dict:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers
