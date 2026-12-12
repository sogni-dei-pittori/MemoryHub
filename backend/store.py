"""File-first note store.

Markdown files under data/notes/ are the source of truth; SQLite is only an
index (plus the vector table) that can be rebuilt from those files at any time.
"""
from __future__ import annotations

import io
import json
import threading
import zipfile
from pathlib import Path

from . import notes_fs
from .db import Database, utc_now
from .tags import parse_tags


def _meta_of(note: dict) -> dict:
    return {
        "title": note.get("title") or "",
        "summary": note.get("summary") or "",
        "category": note.get("category") or "inbox",
        "tags": parse_tags(note.get("tags")),
    }


class NoteStore:
    def __init__(self, notes_dir: Path, db: Database):
        self.notes_dir = Path(notes_dir)
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.db = db
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ paths

    def _abs(self, name: str) -> Path:
        return self.notes_dir / name

    def _unique_name(self, note: dict) -> str:
        """Pick a filename that is not taken by a different note id."""
        name = (note.get("path") or "").strip() or notes_fs.note_filename(note)
        path = self._abs(name)
        if not path.exists():
            return name
        parsed = notes_fs.parse(path)
        if parsed is not None:
            try:
                if int(parsed[0].get("id")) == int(note["id"]):
                    return name
            except (TypeError, ValueError):
                pass
        return f"{path.stem}-{int(note['id'])}.md"

    def _write_file(self, note: dict) -> str:
        name = self._unique_name(note)
        notes_fs.write(self._abs(name), note)
        return name

    # ------------------------------------------------------------------- CRUD

    def create(self, title: str, content: str, summary: str,
               category: str, tags: list[str], source: str = "manual") -> dict:
        with self._lock:
            note_id = self.db.max_note_id() + 1
            ts = utc_now()
            note = {
                "id": note_id,
                "title": title,
                "content": content,
                "summary": summary,
                "category": category or "inbox",
                "tags": list(tags or []),
                "source": source,
                "created_at": ts,
                "updated_at": ts,
                "path": "",
            }
            name = self._write_file(note)
            note["path"] = name
            note["content_hash"] = notes_fs.content_hash(_meta_of(note), content)
            return self.db.insert_note(note)

    def update(self, note_id: int, **fields) -> dict | None:
        with self._lock:
            current = self.db.get_note(note_id)
            if not current:
                return None

            merged = dict(current)
            for key, value in fields.items():
                if value is not None:
                    merged[key] = value
            merged["tags"] = parse_tags(merged.get("tags"))
            merged["updated_at"] = utc_now()

            # File first: if the index write fails, a rescan recovers it
            name = self._write_file(merged)
            chash = notes_fs.content_hash(_meta_of(merged), merged.get("content") or "")

            row = self.db.update_note(
                note_id,
                title=merged.get("title") or "",
                content=merged.get("content") or "",
                summary=merged.get("summary") or "",
                category=merged.get("category") or "inbox",
                tags=merged["tags"],
                source=merged.get("source") or "manual",
            )
            self.db.set_note_path(note_id, name, chash)
            return row

    def delete(self, note_id: int) -> bool:
        with self._lock:
            row = self.db.get_note(note_id)
            if not row:
                return False
            name = row.get("path") or notes_fs.note_filename(row)
            try:
                self._abs(name).unlink(missing_ok=True)
            except OSError as e:
                print(f"[warn] 删除文件失败 {name}: {e}")
            return self.db.delete_index_only(note_id)

    def get(self, note_id: int) -> dict | None:
        return self.db.get_note(note_id)

    # ------------------------------------------------------------------ sync

    def scan(self) -> dict:
        """Import external edits, remove deleted files, export missing ones."""
        with self._lock:
            files = [p for p in sorted(self.notes_dir.glob("*.md")) if not p.name.endswith(".tmp")]
            indexed = {int(r["id"]): r for r in self.db.all_full()}

            # 安全闸：目录为空、索引里的行又都已经有文件路径，通常意味着同步盘没挂载。
            # 这时绝不能按「文件已删除」处理，否则一次误操作就清库。
            # 反之，若还有 path 为空的旧数据，说明是首次迁移，应当继续导出。
            if not files and indexed:
                unexported = [r for r in indexed.values() if not (r.get("path") or "").strip()]
                if not unexported:
                    return {
                        "ok": False,
                        "files": 0,
                        "imported": 0,
                        "updated": 0,
                        "removed": 0,
                        "exported": 0,
                        "errors": ["笔记目录为空但索引仍有数据，已跳过删除（防止同步盘未挂载时清库）"],
                    }

            seen: set[int] = set()
            imported = updated = removed = exported = 0
            errors: list[str] = []
            next_id = max(indexed, default=0)

            for path in files:
                parsed = notes_fs.parse(path)
                if parsed is None:
                    errors.append(f"{path.name}: 无法读取")
                    continue
                meta, body = parsed

                try:
                    nid = int(meta.get("id"))
                except (TypeError, ValueError):
                    nid = None
                if nid is None or nid <= 0 or nid in seen:
                    next_id += 1
                    nid = next_id
                    meta["id"] = nid
                    # 外部新建的文件：补上 id 写回，之后就能被稳定跟踪
                    notes_fs.write(path, self._note_from(meta, body, path.name))

                seen.add(nid)
                chash = notes_fs.content_hash(meta, body)
                existing = indexed.get(nid)

                if existing is None:
                    self.db.insert_note(self._note_from(meta, body, path.name, chash))
                    imported += 1
                elif existing.get("content_hash") != chash:
                    self._apply_external(existing, meta, body, path.name, chash)
                    updated += 1
                elif existing.get("path") != path.name:
                    self.db.set_note_path(nid, path.name, chash)

            # 数据库里有、文件里没有的：
            #   - path 为空 = 旧库还没导出过 → 先写文件，绝不删索引
            #   - path 有值但文件不见了 = 外部删除 → 才移除索引
            for nid, row in list(indexed.items()):
                if nid in seen:
                    continue
                name = (row.get("path") or "").strip()
                if name and self._abs(name).exists():
                    continue
                if not name:
                    note = dict(row)
                    note["tags"] = parse_tags(row.get("tags"))
                    written = self._write_file(note)
                    self.db.set_note_path(
                        nid,
                        written,
                        notes_fs.content_hash(_meta_of(note), row.get("content") or ""),
                    )
                    exported += 1
                    seen.add(nid)
                else:
                    self.db.delete_index_only(nid)
                    removed += 1

            return {
                "ok": True,
                "files": len(files),
                "imported": imported,
                "updated": updated,
                "removed": removed,
                "exported": exported,
                "errors": errors,
            }

    def rebuild(self) -> dict:
        """Throw the index away and recreate it from the files."""
        with self._lock:
            self.db.clear_all()
            result = self.scan()
            result["rebuilt"] = True
            return result

    # ----------------------------------------------------------------- export

    def export_zip(self) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            for path in sorted(self.notes_dir.glob("*.md")):
                zf.write(path, arcname=f"notes/{path.name}")
        return buffer.getvalue()

    # ----------------------------------------------------------------- helper

    @staticmethod
    def _note_from(meta: dict, body: str, name: str, chash: str | None = None) -> dict:
        tags = meta.get("tags") or []
        if not isinstance(tags, list):
            tags = [str(tags)]
        return {
            "id": int(meta["id"]),
            "title": str(meta.get("title") or ""),
            "content": body,
            "summary": str(meta.get("summary") or ""),
            "category": str(meta.get("category") or "inbox"),
            "tags": [str(t) for t in tags],
            "source": str(meta.get("source") or "manual"),
            "created_at": str(meta.get("created") or utc_now()),
            "updated_at": str(meta.get("updated") or utc_now()),
            "path": name,
            "content_hash": chash or notes_fs.content_hash(meta, body),
        }

    def _apply_external(self, existing: dict, meta: dict, body: str,
                        name: str, chash: str) -> None:
        note = self._note_from(meta, body, name, chash)
        self.db.update_note(
            int(existing["id"]),
            title=note["title"],
            content=note["content"],
            summary=note["summary"],
            category=note["category"],
            tags=note["tags"],
            source=note["source"],
        )
        self.db.set_note_path(int(existing["id"]), name, chash)
