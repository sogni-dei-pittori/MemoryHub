"""Settings API: read / update AI providers, test connectivity, reindex."""
from __future__ import annotations

import threading
import time
from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..ai.classifier import ClassifierError, RuleBasedClassifier, build_classifier
from ..auth import verify_api_key
from ..embedding import EmbeddingError, build_embedding_provider
from ..settings import save_settings, write_key_file

router = APIRouter(prefix="/v1/settings", tags=["settings"])

_REINDEX_LOCK = threading.Lock()
PROBE_TIMEOUT = 6.0

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
_BLOCKED_HOSTS = {"169.254.169.254", "0.0.0.0", "metadata.google.internal"}


def _host_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_loopback(url: str) -> bool:
    return _host_of(url) in _LOOPBACK_HOSTS


def _blocked_target(url: str) -> str | None:
    host = _host_of(url)
    if host in _BLOCKED_HOSTS or host.startswith("169.254."):
        return "该地址属于链路本地或云元数据地址，已拒绝"
    return None


class LLMConfig(BaseModel):
    enabled: bool = False
    provider: str = Field(default="custom", max_length=50)
    base_url: str = Field(default="", max_length=500)
    api_key: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)
    clear_key: bool = False


class EmbeddingConfig(BaseModel):
    provider: str = Field(default="none", max_length=50)
    base_url: str = Field(default="", max_length=500)
    api_key: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)
    dim: int = Field(default=0, ge=0, le=8192)
    clear_key: bool = False


class SyncConfig(BaseModel):
    enabled: bool = False
    url: str = Field(default="", max_length=500)
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=200)
    remote_dir: str = Field(default="memory-hub-notes", max_length=200)
    interval: int = Field(default=0, ge=0, le=1440)
    clear_key: bool = False


class SettingsPayload(BaseModel):
    llm: LLMConfig | None = None
    embedding: EmbeddingConfig | None = None
    sync: SyncConfig | None = None
    client_api_key: str | None = Field(default=None, max_length=200)


class TestPayload(BaseModel):
    target: Literal["llm", "embedding"]
    base_url: str = Field(default="", max_length=500)
    api_key: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)


def _mask(block: dict) -> dict:
    """Never return upstream secrets; the UI only needs to know one exists."""
    out = dict(block)
    # llm/embedding 用 api_key，sync 用 password；两个都要摘掉再回填状态
    key = str(out.pop("api_key", "") or "")
    key = key or str(out.pop("password", "") or "")
    out["has_key"] = bool(key)
    out["key_tail"] = key[-4:] if len(key) >= 4 else ""
    return out


def _public(settings: dict) -> dict:
    client = str(settings.get("client_api_key") or "")
    return {
        "llm": _mask(settings["llm"]),
        "embedding": _mask(settings["embedding"]),
        "sync": _mask(settings.get("sync") or {}),
        "client_api_key_masked": (client[:6] + "…" + client[-4:]) if len(client) > 12 else "…",
    }


def _status(app) -> dict:
    return {
        "llm_active": getattr(app.state.classifier, "name", "rules"),
        "embedding_enabled": app.state.embedder.enabled,
        "vector_dim": app.state.db.vec_dim,
        "indexed": app.state.db.count_embeddings(),
        "notes": app.state.db.count_notes(),
        "fts_ready": app.state.db.has_fts,
    }


def _rebuild_services(request: Request) -> dict:
    """Re-instantiate providers from the current settings, no restart needed."""
    app = request.app
    settings = app.state.settings
    info = {"embedding_probe": None, "warnings": []}

    app.state.embedder = build_embedding_provider(settings["embedding"])
    app.state.classifier = build_classifier(settings["llm"])

    if not app.state.embedder.enabled:
        app.state.db.set_vec_dim(0)
        return info

    previous_dim = app.state.db.vec_dim
    try:
        dim = app.state.embedder.probe(timeout=PROBE_TIMEOUT)
        info["embedding_probe"] = {"ok": True, "dim": dim}
        settings["embedding"]["dim"] = dim
        save_settings({"embedding": settings["embedding"]})
        app.state.db.set_vec_dim(dim)
        if previous_dim > 0 and previous_dim != dim:
            info["warnings"].append(
                f"向量维度由 {previous_dim} 变为 {dim}，旧索引已备份并清空，请点击「重建索引」"
            )
    except EmbeddingError as e:
        # A temporary outage must not wipe the existing index, but keeping an
        # enabled-but-dead provider would cost every search a doomed API call.
        # 换成禁用的 provider（纯内存，不写配置），下次保存设置会重新探测。
        info["embedding_probe"] = {"ok": False, "error": str(e)}
        info["warnings"].append(f"向量模型暂时不可用，检索将退回关键词模式：{e}")
        app.state.embedder = build_embedding_provider({"provider": "none"})
    except Exception as e:  # noqa: BLE001
        info["embedding_probe"] = {"ok": False, "error": str(e)}
        info["warnings"].append(f"向量模型探测异常：{type(e).__name__}")

    return info


@router.get("")
def get_settings(request: Request, _: str = Depends(verify_api_key)):
    app = request.app
    return {
        **_public(app.state.settings),
        "status": _status(app),
    }


@router.put("")
def put_settings(payload: SettingsPayload, request: Request, _: str = Depends(verify_api_key)):
    app = request.app
    current = app.state.settings

    patch: dict = {}

    if payload.llm is not None:
        # exclude_unset：API 调用方只传想改的字段，未传字段保留旧值
        llm = payload.llm.model_dump(exclude_unset=True)
        clear = llm.pop("clear_key", False)
        if not llm.get("api_key") and not clear:
            llm["api_key"] = current["llm"].get("api_key", "")
        patch["llm"] = llm

    if payload.embedding is not None:
        emb = payload.embedding.model_dump(exclude_unset=True)
        clear = emb.pop("clear_key", False)
        if not emb.get("api_key") and not clear:
            emb["api_key"] = current["embedding"].get("api_key", "")
        patch["embedding"] = emb

    if payload.sync is not None:
        sync = payload.sync.model_dump(exclude_unset=True)
        clear = sync.pop("clear_key", False)
        if not sync.get("password") and not clear:
            sync["password"] = current["sync"].get("password", "")
        patch["sync"] = sync

    if payload.client_api_key is not None:
        new_key = payload.client_api_key.strip()
        if new_key and len(new_key) < 16:
            raise HTTPException(status_code=422, detail="访问密钥至少 16 位")
        if new_key:
            patch["client_api_key"] = new_key

    app.state.settings = save_settings(patch)
    # Keep the auth layer in sync, otherwise a rotated key stays valid forever.
    app.state.api_key = app.state.settings["client_api_key"]
    # ...and keep API_KEY.txt in sync, otherwise the UI points at a dead key.
    try:
        write_key_file(app.state.api_key)
    except OSError as e:
        print(f"[warn] 无法更新 API_KEY.txt: {e}")

    info = _rebuild_services(request)
    return {
        **_public(app.state.settings),
        "status": _status(app),
        "probe": info["embedding_probe"],
        "warnings": info["warnings"],
    }


@router.post("/test")
def test_connection(payload: TestPayload, request: Request, _: str = Depends(verify_api_key)):
    """Test credentials without saving them.

    The saved upstream key is never reused here: otherwise anyone holding the
    client key could point base_url at their own server and receive the paid
    upstream credential.
    """
    started = time.time()
    settings = request.app.state.settings
    saved = settings["llm"] if payload.target == "llm" else settings["embedding"]
    target_url = payload.base_url or str(saved.get("base_url") or "")

    blocked = _blocked_target(target_url)
    if blocked:
        return {"ok": False, "message": blocked}

    # An empty key is only acceptable against a local model (Ollama / LM Studio)
    if not payload.api_key and not _is_loopback(target_url):
        return {
            "ok": False,
            "message": "请填入 API Key 再测试（不会使用已保存的密钥）",
        }

    if payload.target == "llm":
        cfg = dict(settings["llm"])
        cfg["api_key"] = payload.api_key
        if payload.base_url:
            cfg["base_url"] = payload.base_url
        if payload.model:
            cfg["model"] = payload.model
        cfg["enabled"] = True

        classifier = build_classifier(cfg)
        if isinstance(classifier, RuleBasedClassifier):
            return {"ok": False, "message": "地址、模型、API Key 三项都要填写才能测试"}

        try:
            reply = classifier.ping(timeout=PROBE_TIMEOUT)
            return {
                "ok": True,
                "message": f"连接成功，模型回复：{reply or '(空)'}",
                "latency_ms": int((time.time() - started) * 1000),
            }
        except ClassifierError as e:
            msg = str(e)
            if msg.startswith("retryable:"):
                msg = msg[len("retryable:"):]
            return {"ok": False, "message": msg, "latency_ms": int((time.time() - started) * 1000)}
        except Exception as e:  # noqa: BLE001 - surface anything to the UI
            return {"ok": False, "message": f"{type(e).__name__}: {e}"}

    cfg = dict(settings["embedding"])
    cfg["api_key"] = payload.api_key
    if payload.base_url:
        cfg["base_url"] = payload.base_url
    if payload.model:
        cfg["model"] = payload.model
    if cfg.get("provider") in (None, "", "none"):
        cfg["provider"] = "openai_compatible"

    provider = build_embedding_provider(cfg)
    if not provider.enabled:
        return {"ok": False, "message": "该配置无法产生向量，请选择兼容接口或 Ollama"}

    try:
        dim = provider.probe(timeout=PROBE_TIMEOUT)
        if dim == 0:
            return {"ok": False, "message": "接口返回了空向量"}
        return {
            "ok": True,
            "message": f"连接成功，向量维度 {dim}",
            "dim": dim,
            "latency_ms": int((time.time() - started) * 1000),
        }
    except EmbeddingError as e:
        return {"ok": False, "message": str(e), "latency_ms": int((time.time() - started) * 1000)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"{type(e).__name__}: {e}"}


_REINDEX_STATE: dict = {
    "running": False,
    "done": 0,
    "total": 0,
    "failed": 0,
    "message": "",
    "started_at": None,
    "finished_at": None,
}

REINDEX_BATCH = 32


def _run_reindex(app) -> None:
    """Batch re-embedding in a background thread; the HTTP call returns at once."""
    try:
        if not app.state.embedder.enabled:
            _REINDEX_STATE.update(running=False, message="向量检索未启用，无需重建")
            return

        notes = app.state.db.all_notes()
        _REINDEX_STATE.update(total=len(notes), done=0, failed=0)
        if not notes:
            _REINDEX_STATE.update(running=False, message="没有笔记需要索引")
            return

        try:
            dim = app.state.embedder.probe(timeout=PROBE_TIMEOUT)
            app.state.db.set_vec_dim(dim)
            app.state.settings["embedding"]["dim"] = dim
            save_settings({"embedding": app.state.settings["embedding"]})
        except EmbeddingError as e:
            _REINDEX_STATE.update(running=False, message=f"向量模型不可用：{e}")
            return

        first_error = ""
        for start in range(0, len(notes), REINDEX_BATCH):
            chunk = notes[start:start + REINDEX_BATCH]
            texts = [f"{n['title']}\n{n['content']}"[:2000] for n in chunk]

            vectors: list = []
            try:
                vectors = app.state.embedder.embed(texts)
            except Exception:  # noqa: BLE001 - 有些接口不支持批量，退化为逐条
                vectors = []
            if len(vectors) != len(chunk):
                vectors = []
                for text in texts:
                    try:
                        vectors.append(app.state.embedder.embed_one(text))
                    except Exception as e:  # noqa: BLE001
                        vectors.append(None)
                        if not first_error:
                            first_error = f"{type(e).__name__}: {e}"

            for note, vec in zip(chunk, vectors):
                if not vec:
                    _REINDEX_STATE["failed"] += 1
                    continue
                try:
                    app.state.db.upsert_embedding(note["id"], vec)
                    _REINDEX_STATE["done"] += 1
                except Exception as e:  # noqa: BLE001
                    _REINDEX_STATE["failed"] += 1
                    if not first_error:
                        first_error = f"{type(e).__name__}: {e}"

        message = f"已索引 {_REINDEX_STATE['done']}/{len(notes)} 条"
        if _REINDEX_STATE["failed"]:
            message += f"，{_REINDEX_STATE['failed']} 条失败（{first_error}）"
        _REINDEX_STATE.update(running=False, message=message, finished_at=time.time())
    except Exception as e:  # noqa: BLE001 - 后台线程不能静默死掉
        _REINDEX_STATE.update(
            running=False, message=f"重建失败：{type(e).__name__}: {e}", finished_at=time.time()
        )


@router.post("/reindex")
def reindex(request: Request, _: str = Depends(verify_api_key)):
    """启动后台重建，立即返回；进度用 GET /reindex/status 查询。"""
    app = request.app
    with _REINDEX_LOCK:
        if _REINDEX_STATE["running"]:
            raise HTTPException(status_code=409, detail="已有重建任务在运行，请稍候")
        if not app.state.embedder.enabled:
            return {"ok": False, "message": "向量检索未启用，无需重建", "total": 0, "success": 0, "failed": 0}
        _REINDEX_STATE.update(
            running=True,
            done=0,
            total=app.state.db.count_notes(),
            failed=0,
            message="重建中…",
            started_at=time.time(),
            finished_at=None,
        )

    threading.Thread(target=_run_reindex, args=(app,), daemon=True).start()
    return {
        "ok": True,
        "message": "已开始重建，进度见 /v1/settings/reindex/status",
        "status_url": "/v1/settings/reindex/status",
    }


@router.get("/reindex/status")
def reindex_status(_: str = Depends(verify_api_key)):
    return dict(_REINDEX_STATE)
