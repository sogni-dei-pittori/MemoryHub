"""云端同步 API：立即同步 / 进度查询 / 连接测试。

同步本身在后台线程里跑（一个引擎实例一把锁），HTTP 调用立即返回。
"""
from __future__ import annotations

import threading
import time

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..auth import verify_api_key
from ..settings import settings_file
from ..sync_engine import SyncEngine
from ..webdav import WebDAVClient, WebDAVError

router = APIRouter(prefix="/v1/sync", tags=["sync"])

_SYNC_STATE: dict = {
    "running": False,
    "last_report": None,
    "last_run_at": None,
    "message": "",
}
_SYNC_LOCK = threading.Lock()  # 同一时刻只允许一次同步（手动 / 定时互斥）

RUN_TIMEOUT = 120.0


class SyncTestPayload(BaseModel):
    """测试连接时允许临时覆盖已保存的配置，方便「先试再存」。"""
    url: str = Field(default="", max_length=500)
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=200)
    remote_dir: str = Field(default="", max_length=200)


def _engine(app) -> SyncEngine:
    data_dir = settings_file().parent
    return SyncEngine(
        notes_dir=app.state.store.notes_dir,
        state_file=data_dir / "sync_state.json",
        conflict_dir=data_dir / "backups" / "sync-conflicts",
    )


def _client_of(cfg: dict, timeout: float = 60.0) -> WebDAVClient:
    return WebDAVClient(cfg["url"], cfg["username"], cfg["password"], timeout=timeout)


def run_now(app) -> dict:
    """执行一次同步（可从定时线程或 API 调用），返回报告。"""
    with _SYNC_LOCK:
        _SYNC_STATE.update(running=True, message="同步中…")
        started = time.time()
        try:
            cfg = app.state.settings["sync"]
            report = _engine(app).run(_client_of(cfg), cfg["remote_dir"])
            # 同步动了文件，让索引跟上
            scan = app.state.store.scan()
            report["scan"] = {
                "imported": scan.get("imported", 0),
                "updated": scan.get("updated", 0),
                "removed": scan.get("removed", 0),
            }
            if scan.get("ok") is False:
                report.setdefault("errors", []).append(
                    "索引对账被安全闸拦下：" + "；".join(scan.get("errors") or [])
                )
            _SYNC_STATE.update(
                running=False,
                last_report=report,
                last_run_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                message="",
            )
            return report
        except WebDAVError as e:
            _SYNC_STATE.update(running=False, message=f"同步失败：{e}")
            return {"ok": False, "errors": [str(e)]}
        except Exception as e:  # noqa: BLE001 - 后台线程不允许炸
            _SYNC_STATE.update(running=False, message=f"同步异常：{type(e).__name__}: {e}")
            return {"ok": False, "errors": [f"{type(e).__name__}: {e}"]}
        finally:
            if time.time() - started > RUN_TIMEOUT:
                _SYNC_STATE.update(message="本次同步耗时异常，请检查网络")


@router.post("/run")
def start_sync(request: Request, _: str = Depends(verify_api_key)):
    app = request.app
    cfg = app.state.settings["sync"]
    if not (cfg.get("url") or "").strip():
        return {"ok": False, "message": "请先在「数据与同步」里填写 WebDAV 地址并保存"}
    if _SYNC_STATE["running"] or _SYNC_LOCK.locked():
        return {"ok": True, "message": "同步已在进行中", "status_url": "/v1/sync/status"}

    t = threading.Thread(target=run_now, args=(app,), daemon=True, name="webdav-sync")
    t.start()
    return {"ok": True, "message": "已开始同步", "status_url": "/v1/sync/status"}


@router.get("/status")
def sync_status(_: str = Depends(verify_api_key)):
    return dict(_SYNC_STATE)


@router.get("/browse")
def browse_remote(request: Request, path: str = "", _: str = Depends(verify_api_key)):
    """列出云端某目录下的子目录，供前端「远端目录」选择器用。"""
    cfg = request.app.state.settings["sync"]
    if not (cfg.get("url") or "").strip():
        return {"ok": False, "dirs": [], "message": "请先填写并保存 WebDAV 地址"}
    try:
        with _client_of(cfg, timeout=10.0) as client:
            dirs = client.list_dirs(path.strip("/"))
        return {"ok": True, "path": path.strip("/"), "dirs": dirs}
    except WebDAVError as e:
        return {"ok": False, "dirs": [], "message": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "dirs": [], "message": f"{type(e).__name__}: {e}"}


@router.post("/test")
def test_sync(payload: SyncTestPayload, request: Request, _: str = Depends(verify_api_key)):
    """测试 WebDAV 连通性。密码留空时复用已保存的（这本来就是本服务的凭据）。"""
    started = time.time()
    cfg = dict(request.app.state.settings["sync"])
    if payload.url:
        cfg["url"] = payload.url
    if payload.username:
        cfg["username"] = payload.username
    if payload.password:
        cfg["password"] = payload.password
    if payload.remote_dir.strip():
        # 请求体优先于已保存配置：用户可能正在页面上试填目录，还没点保存
        cfg["remote_dir"] = payload.remote_dir.strip().strip("/")

    if not (cfg.get("url") or "").strip():
        return {"ok": False, "message": "请先填写服务器地址"}
    if not (cfg.get("username") or "").strip() or not (cfg.get("password") or "").strip():
        return {"ok": False, "message": "账号和应用密码都要填写（密码用坚果云网页生成的应用密码）"}

    try:
        with _client_of(cfg, timeout=10.0) as client:
            client.probe()
            remote_dir = (cfg.get("remote_dir") or "").strip("/")
            if remote_dir and client.dir_exists(remote_dir):
                msg = f"连接成功，远端目录「{remote_dir}」已存在"
            elif remote_dir:
                msg = (f"连接成功，远端目录「{remote_dir}」不存在，首次同步时会自动创建；"
                       "如果笔记已在别的目录，请点「浏览云端」直接选择")
            else:
                msg = "连接成功"
        return {
            "ok": True,
            "message": msg,
            "latency_ms": int((time.time() - started) * 1000),
        }
    except WebDAVError as e:
        return {"ok": False, "message": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"{type(e).__name__}: {e}"}


@router.post("/preview")
def preview_sync(request: Request, _: str = Depends(verify_api_key)):
    """只读预览：报告下一次同步会上传/下载/删除/冲突多少，不碰任何文件。"""
    cfg = dict(request.app.state.settings["sync"])
    if not (cfg.get("url") or "").strip():
        return {"ok": False, "message": "请先填写并保存 WebDAV 地址"}
    try:
        with _client_of(cfg, timeout=30.0) as client:
            report = _engine(request.app).run(
                client, cfg.get("remote_dir") or "", dry_run=True)
    except WebDAVError as e:
        return {"ok": False, "message": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"{type(e).__name__}: {e}"}

    planned = report.get("planned") or []
    return {
        "ok": not report.get("errors"),
        "dry_run": True,
        "summary": {
            "upload": report.get("uploaded", 0),
            "download": report.get("downloaded", 0),
            "delete_local": report.get("deleted", 0),
            "delete_remote": report.get("remote_deleted", 0),
            "conflict": report.get("conflicts", 0),
            "skipped": report.get("skipped", 0),
        },
        "planned": planned,
        "warnings": report.get("warnings") or [],
        "errors": report.get("errors") or [],
    }


# ---------------- 定时自动同步（由 main.py 启动守护线程） ----------------
def scheduler_loop(app) -> None:
    last_run = 0.0
    while True:
        time.sleep(30)
        try:
            s = app.state.settings.get("sync") or {}
            interval = int(s.get("interval") or 0)
            if not (s.get("enabled") and (s.get("url") or "").strip() and interval > 0):
                continue
            if time.time() - last_run < interval * 60:
                continue
            last_run = time.time()
            run_now(app)
        except Exception as e:  # noqa: BLE001 - 守护线程永不退出
            print(f"[warn] 自动同步线程异常: {type(e).__name__}: {e}")
