"""Settings API: read / update AI providers, test connectivity, reindex."""
from __future__ import annotations

import threading
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..ai.classifier import ClassifierError, RuleBasedClassifier, build_classifier
from ..auth import verify_api_key
from ..embedding import EmbeddingError, build_embedding_provider
from ..settings import save_settings

router = APIRouter(prefix="/v1/settings", tags=["settings"])

_REINDEX_LOCK = threading.Lock()
PROBE_TIMEOUT = 6.0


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


class SettingsPayload(BaseModel):
    llm: LLMConfig | None = None
    embedding: EmbeddingConfig | None = None
    client_api_key: str | None = Field(default=None, max_length=200)


class TestPayload(BaseModel):
    target: Literal["llm", "embedding"]
    base_url: str = Field(default="", max_length=500)
    api_key: str = Field(default="", max_length=500)
    model: str = Field(default="", max_length=200)


def _mask(block: dict) -> dict:
    """Never return upstream secrets; the UI only needs to know one exists."""
    out = dict(block)
    key = str(out.pop("api_key", "") or "")
    out["has_key"] = bool(key)
    out["key_tail"] = key[-4:] if len(key) >= 4 else ""
    return out


def _public(settings: dict) -> dict:
    client = str(settings.get("client_api_key") or "")
    return {
        "llm": _mask(settings["llm"]),
        "embedding": _mask(settings["embedding"]),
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
        # A temporary outage must not wipe the existing index.
        info["embedding_probe"] = {"ok": False, "error": str(e)}
        info["warnings"].append(f"向量模型暂时不可用，检索将退回关键词模式：{e}")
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
        llm = payload.llm.model_dump()
        clear = llm.pop("clear_key", False)
        if not llm["api_key"] and not clear:
            llm["api_key"] = current["llm"].get("api_key", "")
        patch["llm"] = llm

    if payload.embedding is not None:
        emb = payload.embedding.model_dump()
        clear = emb.pop("clear_key", False)
        if not emb["api_key"] and not clear:
            emb["api_key"] = current["embedding"].get("api_key", "")
        patch["embedding"] = emb

    if payload.client_api_key is not None:
        new_key = payload.client_api_key.strip()
        if new_key and len(new_key) < 16:
            raise HTTPException(status_code=422, detail="访问密钥至少 16 位")
        if new_key:
            patch["client_api_key"] = new_key

    app.state.settings = save_settings(patch)
    # Keep the auth layer in sync, otherwise a rotated key stays valid forever.
    app.state.api_key = app.state.settings["client_api_key"]

    info = _rebuild_services(request)
    return {
        **_public(app.state.settings),
        "status": _status(app),
        "probe": info["embedding_probe"],
        "warnings": info["warnings"],
    }


@router.post("/test")
def test_connection(payload: TestPayload, request: Request, _: str = Depends(verify_api_key)):
    """Test credentials without saving them."""
    started = time.time()
    settings = request.app.state.settings

    if payload.target == "llm":
        cfg = dict(settings["llm"])
        if payload.base_url:
            cfg["base_url"] = payload.base_url
        if payload.api_key:
            cfg["api_key"] = payload.api_key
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
    if payload.base_url:
        cfg["base_url"] = payload.base_url
    if payload.api_key:
        cfg["api_key"] = payload.api_key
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


@router.post("/reindex")
def reindex(request: Request, _: str = Depends(verify_api_key)):
    """Re-embed every note with the currently configured model."""
    app = request.app
    if not _REINDEX_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="已有重建任务在运行，请稍候")

    try:
        if not app.state.embedder.enabled:
            return {"ok": False, "message": "向量检索未启用，无需重建", "total": 0, "success": 0, "failed": 0}

        notes = app.state.db.all_notes()
        if not notes:
            return {"ok": True, "message": "没有笔记需要索引", "total": 0, "success": 0, "failed": 0}

        try:
            dim = app.state.embedder.probe(timeout=PROBE_TIMEOUT)
            app.state.db.set_vec_dim(dim)
            app.state.settings["embedding"]["dim"] = dim
            save_settings({"embedding": app.state.settings["embedding"]})
        except EmbeddingError as e:
            return {"ok": False, "message": f"向量模型不可用：{e}", "total": len(notes), "success": 0, "failed": 0}

        success, failed = 0, 0
        first_error = ""
        for note in notes:
            try:
                vec = app.state.embedder.embed_one(f"{note['title']}\n{note['content']}"[:2000])
                app.state.db.upsert_embedding(note["id"], vec)
                success += 1
            except Exception as e:  # noqa: BLE001 - keep going for the rest
                failed += 1
                if not first_error:
                    first_error = f"{type(e).__name__}: {e}"

        message = f"已索引 {success}/{len(notes)} 条"
        if failed:
            message += f"，{failed} 条失败（{first_error}）"
        return {
            "ok": failed == 0,
            "message": message,
            "total": len(notes),
            "success": success,
            "failed": failed,
            "dim": app.state.db.vec_dim,
        }
    finally:
        _REINDEX_LOCK.release()
