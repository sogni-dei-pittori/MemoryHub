"""Memory Hub entry point.

Run: python main.py
"""
from __future__ import annotations

import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse

from backend import settings as settings_mod
from backend.ai.classifier import build_classifier
from backend.auth import verify_api_key
from backend.db import Database
from backend.embedding import build_embedding_provider
from backend.errors import (
    RequestLoggingMiddleware,
    SecurityHeadersMiddleware,
    register_exception_handlers,
    setup_logging,
)
from backend.instance_lock import InstanceLock
from backend.store import NoteStore
from backend.routes import admin as admin_route
from backend.routes import cloud as cloud_route
from backend.routes import ingest as ingest_route
from backend.routes import notes as notes_route
from backend.routes import search as search_route
from backend.routes import settings as settings_route




@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    # 退出前把在途的后台向量化任务做完，避免写入半途而废
    try:
        from backend.routes.notes import _PENDING

        if _PENDING:
            import asyncio

            await asyncio.gather(*list(_PENDING), return_exceptions=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 等待后台任务时出错: {e}")

    # Fold the WAL back into memory.db so copying that single file is enough
    try:
        app.state.db.close()
    except Exception as e:  # noqa: BLE001 - shutdown must not raise
        print(f"[warn] 关闭数据库时出错: {e}")


def create_app(settings: dict | None = None, db_path: str | Path | None = None) -> FastAPI:
    setup_logging()
    if settings is None:
        settings = settings_mod.load_settings()
    # 手工传入的 settings（测试 / 嵌入场景）可能缺新块，补上默认值
    settings.setdefault("sync", dict(settings_mod.DEFAULT_SYNC))

    app = FastAPI(
        title="Memory Hub",
        version="0.4.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,   # the schema lists every route; keep it non-public
        lifespan=lifespan,
    )

    server = settings_mod.server_config()
    # Host 白名单：局域网/穿透/公网部署时，把域名或 IP 填进 config.yaml 的 allowed_hosts
    allowed_hosts = server.get("allowed_hosts") or ["127.0.0.1", "localhost"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    port = int(server.get("port", 8765))
    app.add_middleware(
        CORSMiddleware,
        # Exact origins only. A localhost regex would let any page served on
        # another port read this API (and therefore the stored keys).
        allow_origins=[f"http://127.0.0.1:{port}", f"http://localhost:{port}"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["authorization", "content-type"],
    )
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    register_exception_handlers(app)

    app.state.settings = settings
    app.state.api_key = settings["client_api_key"]

    db = Database(
        Path(db_path) if db_path else settings_mod.db_path(settings),
        vec_dim=int(settings["embedding"].get("dim") or 0),
    )
    db.connect()
    app.state.db = db
    # Fold any WAL left behind by a previous crash so a plain file copy works
    db.checkpoint("TRUNCATE")

    # A drifted or missing FTS table must degrade to LIKE, never block startup
    try:
        if not db.has_fts or db.count_fts() != db.count_notes():
            print("[info] 全文索引与笔记不一致，正在重建…")
            print(f"[info] {db.rebuild_fts()}")
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 全文索引修复失败，搜索降级为 LIKE 匹配：{type(e).__name__}: {e}")
        db.has_fts = False

    # Markdown files are the truth; the index is rebuilt/synced from them.
    notes_path = (
        Path(db_path).parent / "notes" if db_path else settings_mod.notes_dir(settings)
    )
    store = NoteStore(notes_path, db)
    app.state.store = store
    try:
        result = store.scan()
        if any(result[k] for k in ("imported", "updated", "removed", "exported")):
            print(f"[info] 笔记文件同步：{result}")
    except Exception as e:  # noqa: BLE001
        print(f"[warn] 笔记文件同步失败：{type(e).__name__}: {e}")

    app.state.embedder = build_embedding_provider(settings["embedding"])
    app.state.classifier = build_classifier(settings["llm"])

    if app.state.embedder.enabled:
        dim = int(settings["embedding"].get("dim") or 0)
        db.set_vec_dim(dim if dim > 0 else 1024)
    else:
        db.set_vec_dim(0)

    # Routes (APIKey protected)
    for module in (notes_route, search_route, ingest_route, settings_route,
                   admin_route, cloud_route):
        app.include_router(module.router, dependencies=[Depends(verify_api_key)])

    # 定时云同步守护线程：interval 分钟一次；关掉同步或 interval=0 时只空转
    scheduler = threading.Thread(
        target=cloud_route.scheduler_loop, args=(app,),
        daemon=True, name="cloud-sync-scheduler",
    )
    scheduler.start()

    @app.get("/v1/health")
    def health(_: str = Depends(verify_api_key)):
        s = app.state.settings
        notes = app.state.db.count_notes()
        indexed = app.state.db.count_embeddings()
        sync_cfg = s.get("sync") or {}
        return {
            "status": "ok",
            "version": app.version,
            "llm": {
                "active": getattr(app.state.classifier, "name", "rules"),
                "model": s["llm"].get("model", ""),
            },
            "embedding": {
                "enabled": app.state.embedder.enabled,
                "provider": app.state.embedder.name,
                "model": getattr(app.state.embedder, "model", ""),
                "dim": app.state.db.vec_dim,
            },
            "notes": notes,
            "indexed": indexed,
            # 向量索引落后于笔记时给出缺口，便于判断要不要重建索引
            "vector_gap": max(0, notes - indexed) if app.state.embedder.enabled else 0,
            "fts_ready": app.state.db.has_fts,
            "sync": {
                "enabled": bool(sync_cfg.get("enabled")),
                "interval": int(sync_cfg.get("interval") or 0),
                "url_set": bool((sync_cfg.get("url") or "").strip()),
            },
        }

    frontend_dir = ROOT / "frontend"
    if frontend_dir.exists():
        @app.get("/")
        def index():
            # The access key itself is never injected: a page on another
            # localhost port could read it. Only the file location is public.
            html = (frontend_dir / "index.html").read_text(encoding="utf-8")
            # 提示一律用绝对路径：相对路径对第一次使用的人没有意义，
            # 复制进文件管理器地址栏也定位不到文件
            html = html.replace("{{KEY_PATH}}", str(settings_mod.key_file()))
            html = html.replace("{{NOTES_DIR}}", str(notes_path))
            return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    return app


app: FastAPI | None = None


if __name__ == "__main__":
    import uvicorn

    # 用 pythonw 启动时没有控制台，sys.stdout/stderr 是 None，任何 print 都会抛异常。
    # 把输出接到 data/logs/memory-hub.log：既不依赖窗口，也给后台运行留下日志。
    if sys.stdout is None or sys.stderr is None:
        log_path = ROOT / "data" / "logs" / "memory-hub.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
            log_path.replace(log_path.with_name("memory-hub.log.1"))
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream

    # 单实例：两个进程写同一份 data 会抢文件、重复分配 id、互相覆盖 sync_state
    lock = InstanceLock(settings_mod.settings_file().parent / ".instance.lock")
    if not lock.acquire():
        print(f"[error] 已有 Memory Hub 实例在运行（锁：{lock.path}）")
        print("        先停掉旧进程：Stop-ScheduledTask -TaskName MemoryHub，或结束占用 8765 端口的进程")
        raise SystemExit(1)

    app = create_app()
    settings = settings_mod.load_settings()
    server = settings_mod.server_config()
    host = server.get("host", "127.0.0.1")
    port = int(server.get("port", 8765))
    key = settings["client_api_key"]

    try:
        key_path = settings_mod.write_key_file(key)
    except OSError as e:
        key_path = settings_mod.key_file()
        print(f"[warn] 无法写入密钥文件 {key_path}: {e}")

    print("=" * 66)
    print(f"  Memory Hub  ->  http://{host}:{port}")
    print(f"  访问密钥: {key}")
    print(f"  已写入:   {key_path}")
    print(f"  直接登录: http://{host}:{port}/#k={key}")
    print(f"  其他 Agent:  Authorization: Bearer {key}")
    print("=" * 66)

    try:
        uvicorn.run(app, host=host, port=port, log_level="info")
    finally:
        lock.release()
