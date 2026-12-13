"""双向同步引擎：本地 notes 目录 <-> WebDAV 远端目录。

对账模型（快照存 data/sync_state.json，每次同步后更新）：

    快照[name] = {"etag": 上次远端 etag, "hash": 上次对齐时本地内容 sha1}

- 只本地有          → 上传
- 只远端有          → 下载
- 远端 etag 没变    → 本地有变就上传
- 远端变了、本地没变 → 下载
- 两边都变          → 冲突：修改时间新者胜，输的一份备份到 data/backups/sync-conflicts/
- 远端被删、本地没动 → 删本地（另一台设备删了笔记，要能传播过来）
                       但删除数超过本地文件一半、或会把本地删空时拒绝执行
                       （防网盘故障 / 目录列表不完整导致清库）

同步完成后调用 store.scan() 让索引和文件对齐，调用方无需再触发。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from .webdav import WebDAVClient, WebDAVError


def _file_hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def _atomic_write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class SyncEngine:
    def __init__(self, notes_dir: Path, state_file: Path, conflict_dir: Path):
        self.notes_dir = Path(notes_dir)
        self.state_file = Path(state_file)
        self.conflict_dir = Path(conflict_dir)

    # ------------------------------------------------------------------ state

    def _load_state(self) -> dict:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            # 首次同步 / 状态文件损坏：当作全新对账，宁可多传一次也不丢数据
            return {}

    def _save_state(self, state: dict) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(self.state_file, state)

    # ------------------------------------------------------------------- run

    def run(self, client: WebDAVClient, remote_dir: str) -> dict:
        remote_dir = remote_dir.strip("/")
        report = {
            "ok": True, "uploaded": 0, "downloaded": 0, "deleted": 0,
            "remote_deleted": 0, "conflicts": 0, "skipped": 0,
            "errors": [], "conflict_files": [],
        }

        local: dict[str, Path] = {
            p.name: p for p in sorted(self.notes_dir.glob("*.md"))
            if not p.name.endswith(".tmp")
        }
        snap = self._load_state()
        new_state: dict = {}

        # 远端目录不存在：建目录后按“全部上传”处理
        try:
            remote = client.list_files(remote_dir)
            if not remote and local:
                client.ensure_dir(remote_dir)
        except WebDAVError as e:
            report["ok"] = False
            report["errors"].append(str(e))
            return report

        # ---- 删除保护：远端大规模消失时不做删除传播 ----
        deleted_candidates = [n for n in snap if n not in remote and n in local]
        # 本地只剩 1 篇时「超过一半」的比例判断会失效（1 > 1 为假），
        # 所以「会把本地删空」必须无条件刹车。坚果云在密集请求下会返回
        # 不完整目录列表，宁可少删一轮，也不能把本地笔记清掉。
        if deleted_candidates and (
            len(deleted_candidates) >= len(local)
            or len(deleted_candidates) > max(1, len(local) // 2)
        ):
            report["errors"].append(
                f"远端一次性少了 {len(deleted_candidates)} 个文件"
                f"（本地共 {len(local)} 个，已触发删除保护），"
                "已跳过删除以防网盘故障，只上传不下删"
            )
            deleted_candidates = []
            snap = {k: v for k, v in snap.items() if k in remote or k not in local}

        # ---- 本地删除传播（墓碑逻辑）：快照有、远端自上次同步后没变过、
        # 本地没了 → 这是本地删除，应删掉远端，否则下次同步会“复活”。----
        local_deleted = [n for n in snap if n in remote and n not in local]
        if local_deleted and len(local_deleted) > max(1, len(snap) // 2):
            report["errors"].append(
                f"本地一次性少了 {len(local_deleted)} 个文件（超过快照的一半），"
                "已跳过远端删除以防目录配置错误，如需删除请逐条操作"
            )
            local_deleted = []

        remote_delete_set: set[str] = set()
        for name in local_deleted:
            info = snap.get(name) or {}
            if remote[name].etag == info.get("etag"):
                try:
                    client.delete(f"{remote_dir}/{name}")
                    remote_delete_set.add(name)
                    report["remote_deleted"] += 1
                except WebDAVError as e:
                    report["errors"].append(f"{name}: {e}")
            # 远端在本地删除期间又被改过：视为远端有新版本，照常下载回来

        # ---- 逐文件对账 ----
        for name, path in local.items():
            try:
                self._sync_one(name, path, remote.get(name), snap.get(name),
                               client, remote_dir, new_state, report)
            except WebDAVError as e:
                report["errors"].append(f"{name}: {e}")
            except OSError as e:
                report["errors"].append(f"{name}: {e}")

        # ---- 只远端有的新文件 ----
        for name, rf in remote.items():
            if name in local or name in new_state or name in remote_delete_set:
                continue
            try:
                data = client.get(f"{remote_dir}/{name}")
                (self.notes_dir / name).write_bytes(data)
                new_state[name] = {"etag": rf.etag,
                                   "hash": hashlib.sha1(data).hexdigest()}
                report["downloaded"] += 1
            except (WebDAVError, OSError) as e:
                report["errors"].append(f"{name}: {e}")

        # ---- 删除传播：远端删了、本地也没改过的 ----
        for name in deleted_candidates:
            info = snap.get(name) or {}
            try:
                if _file_hash(self.notes_dir / name) == info.get("hash"):
                    (self.notes_dir / name).unlink()
                    report["deleted"] += 1
                # 本地改过：保留本地并重新上传（复活），new_state 在上面已记
            except OSError as e:
                report["errors"].append(f"{name}: {e}")

        # PUT 之后的 etag 未知，补一次目录列表把新 etag 记进快照，
        # 否则下一轮会把刚上传的文件当成“远端有变化”再下载一遍。
        if report["uploaded"]:
            try:
                remote_after = client.list_files(remote_dir)
                for name, info in new_state.items():
                    if not info.get("etag") and name in remote_after:
                        info["etag"] = remote_after[name].etag
            except WebDAVError:
                pass  # etag 缺失只影响下次比对多一次下载，不影响正确性

        # 快照里已不在远端也不在本地的条目自然淘汰
        self._save_state(new_state)
        report["ok"] = not report["errors"]
        return report

    # ------------------------------------------------------------ per-file

    def _sync_one(self, name: str, path: Path, remote, snap, client,
                  remote_dir: str, new_state: dict, report: dict) -> None:
        local_hash = _file_hash(path)
        local_mtime = path.stat().st_mtime

        if remote is None:
            # 远端已删、本地未动：这是「另一台设备删的」，交给删除传播分支，
            # 不要传回去复活它（否则要靠下轮墓碑才能收敛，中间还会扩散）。
            if snap and local_hash == snap.get("hash"):
                return
            # 只本地有（新文件），或远端被删但本地动过 → 上传/复活
            client.put(f"{remote_dir}/{name}", path.read_bytes())
            new_state[name] = {"etag": "", "hash": local_hash}
            report["uploaded"] += 1
            return

        snap_etag = (snap or {}).get("etag", "")
        snap_hash = (snap or {}).get("hash", "")
        remote_changed = remote.etag != snap_etag and (snap is not None)
        local_changed = local_hash != snap_hash
        if snap is None:
            # 首次见到这个文件但两边都有：无法判断谁新，按 mtime 定方向
            remote_changed = local_changed = True

        if not remote_changed and not local_changed:
            new_state[name] = {"etag": remote.etag, "hash": local_hash}
            report["skipped"] += 1
            return

        if remote_changed and local_changed:
            # 冲突：修改时间新者胜；输家进冲突备份目录（不算错误，单独列出来）
            report["conflicts"] += 1
            self.conflict_dir.mkdir(parents=True, exist_ok=True)
            ts = time.strftime("%Y%m%d-%H%M%S")
            if remote.modified > local_mtime:
                loser = self.conflict_dir / f"{path.stem}.本地-{ts}.md"
                loser.write_bytes(path.read_bytes())
                data = client.get(f"{remote_dir}/{name}")
                path.write_bytes(data)
                new_state[name] = {"etag": remote.etag,
                                   "hash": hashlib.sha1(data).hexdigest()}
                report["downloaded"] += 1
                report["conflict_files"].append(f"{name}: 保留远端，本地旧版 → {loser.name}")
            else:
                loser = self.conflict_dir / f"{path.stem}.远端-{ts}.md"
                loser.write_bytes(client.get(f"{remote_dir}/{name}"))
                client.put(f"{remote_dir}/{name}", path.read_bytes())
                new_state[name] = {"etag": "", "hash": local_hash}
                report["uploaded"] += 1
                report["conflict_files"].append(f"{name}: 保留本地，远端旧版 → {loser.name}")
            return

        if remote_changed:
            data = client.get(f"{remote_dir}/{name}")
            path.write_bytes(data)
            new_state[name] = {"etag": remote.etag,
                               "hash": hashlib.sha1(data).hexdigest()}
            report["downloaded"] += 1
            return

        # 本地变了 → 上传
        client.put(f"{remote_dir}/{name}", path.read_bytes())
        new_state[name] = {"etag": "", "hash": local_hash}
        report["uploaded"] += 1
