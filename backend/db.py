"""SQLite + FTS5 + sqlite-vec database layer.

Concurrency model: one connection per thread (thread-local) plus a process-wide
write lock. WAL lets readers proceed while a writer holds the lock, and
busy_timeout absorbs the remaining contention with other processes.
"""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

import sqlite_vec


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS notes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',
    summary    TEXT NOT NULL DEFAULT '',
    category   TEXT NOT NULL DEFAULT 'inbox',
    tags       TEXT NOT NULL DEFAULT '[]',
    source     TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    path       TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

FTS_SCHEMA_VERSION = "2"

# Characters that must not reach a LIKE pattern or an FTS phrase verbatim.
_CONTROL_CHARS = {chr(i) for i in range(0x00, 0x09)} | {chr(i) for i in range(0x0B, 0x20)} | {"\x7f"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def like_escape(value: str) -> str:
    """Escape LIKE wildcards so `%` and `_` are treated literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def strip_control(value: str) -> str:
    return "".join(ch for ch in value if ch not in _CONTROL_CHARS)


class Database:
    def __init__(self, db_path: Path, vec_dim: int = 0):
        self.db_path = str(db_path)
        self.vec_dim = int(vec_dim or 0)
        self.has_fts = False

        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._init_lock = threading.Lock()
        self._initialized = False

    # ------------------------------------------------------------------ setup

    def connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            # timeout=5 works together with busy_timeout for cross-process access
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            # Keep the main .db current instead of letting the WAL grow to MBs;
            # copying memory.db alone must not produce an empty database.
            conn.execute("PRAGMA wal_autocheckpoint=100")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(SCHEMA_SQL)
            conn.commit()
            self._local.conn = conn
            self._ensure_ready(conn)
        return conn

    def _ensure_ready(self, conn: sqlite3.Connection) -> None:
        with self._init_lock:
            if self._initialized:
                return
            self._ensure_columns(conn)
            self._sync_fts_table(conn)
            self._sync_vec_table(conn)
            self._initialized = True

    def _ensure_columns(self, conn: sqlite3.Connection) -> None:
        """Add columns that older databases are missing.

        Without this, an old file opens fine and only fails on the first write.
        """
        wanted = {
            "title": "TEXT NOT NULL DEFAULT ''",
            "content": "TEXT NOT NULL DEFAULT ''",
            "summary": "TEXT NOT NULL DEFAULT ''",
            "category": "TEXT NOT NULL DEFAULT 'inbox'",
            "tags": "TEXT NOT NULL DEFAULT '[]'",
            "source": "TEXT NOT NULL DEFAULT 'manual'",
            "created_at": "TEXT NOT NULL DEFAULT ''",
            "updated_at": "TEXT NOT NULL DEFAULT ''",
            "path": "TEXT NOT NULL DEFAULT ''",
            "content_hash": "TEXT NOT NULL DEFAULT ''",
        }
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(notes)").fetchall()}
        for name, ddl in wanted.items():
            if name not in existing:
                print(f"[info] 迁移：notes 表补列 {name}")
                conn.execute(f"ALTER TABLE notes ADD COLUMN {name} {ddl}")
        conn.commit()

    def _fts_exists(self, conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notes_fts'"
        ).fetchone()
        return row is not None

    def _sync_fts_table(self, conn: sqlite3.Connection) -> None:
        row = conn.execute("SELECT value FROM meta WHERE key='fts_schema'").fetchone()
        # The version marker alone is not proof: the table may have been dropped
        # manually or by a failed migration, and then every query would 500.
        if row and row["value"] == FTS_SCHEMA_VERSION and self._fts_exists(conn):
            self.has_fts = True
            return

        conn.execute("DROP TABLE IF EXISTS notes_fts")
        created = False

        # trigram gives usable substring search for Chinese; fall back to default
        for tokenizer in ("trigram", ""):
            try:
                if tokenizer:
                    conn.execute(
                        "CREATE VIRTUAL TABLE notes_fts USING fts5("
                        "title, content, summary, category, tags, "
                        f"tokenize='{tokenizer}')"
                    )
                else:
                    conn.execute(
                        "CREATE VIRTUAL TABLE notes_fts USING fts5("
                        "title, content, summary, category, tags)"
                    )
                created = True
                break
            except sqlite3.OperationalError as e:
                print(f"[warn] FTS tokenizer '{tokenizer or 'default'}' 不可用: {e}")

        if not created:
            self.has_fts = False
            print("[warn] 无法创建全文索引，搜索将退化为 LIKE 匹配")
            return

        self._populate_fts(conn)
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('fts_schema', ?)",
            (FTS_SCHEMA_VERSION,),
        )
        conn.commit()
        self.has_fts = True

    def _populate_fts(self, conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM notes_fts")
        rows = conn.execute(
            "SELECT id, title, content, summary, category, tags FROM notes"
        ).fetchall()
        conn.executemany(
            "INSERT INTO notes_fts (rowid, title, content, summary, category, tags)"
            " VALUES (?,?,?,?,?,?)",
            [(r["id"], r["title"], r["content"], r["summary"], r["category"], r["tags"]) for r in rows],
        )

    def rebuild_fts(self) -> dict:
        """Repair index drift: every note must have exactly one FTS row."""
        conn = self.connect()
        with self._write_lock, conn:
            if not self.has_fts or not self._fts_exists(conn):
                self.has_fts = False
                self._sync_fts_table(conn)
                if not self.has_fts:
                    return {"ok": False, "message": "全文索引不可用", "notes": self.count_notes(), "fts": 0, "missing": 0}
            self._populate_fts(conn)
        notes = self.count_notes()
        fts = self.count_fts()
        return {"ok": True, "notes": notes, "fts": fts, "missing": max(0, notes - fts)}

    # ---- vector table ----

    @property
    def has_vec(self) -> bool:
        return self.vec_dim > 0

    def _stored_dim(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT value FROM meta WHERE key='vec_dim'").fetchone()
        try:
            return int(row["value"]) if row else 0
        except (TypeError, ValueError):
            return 0

    def _vec_table_exists(self, conn: sqlite3.Connection | None = None) -> bool:
        conn = conn or self.connect()
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='notes_vec'"
        ).fetchone()
        return row is not None

    def _sync_vec_table(self, conn: sqlite3.Connection) -> None:
        exists = self._vec_table_exists(conn)
        if exists and self._stored_dim(conn) != self.vec_dim:
            self._backup_locked(conn, prefix="before-vec-dim")
            conn.execute("DROP TABLE notes_vec")
            exists = False

        if not exists and self.vec_dim > 0:
            conn.execute(
                "CREATE VIRTUAL TABLE notes_vec USING vec0("
                f"note_id INTEGER PRIMARY KEY, embedding float[{self.vec_dim}])"
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('vec_dim', ?)",
                (str(self.vec_dim),),
            )
        conn.commit()

    def set_vec_dim(self, dim: int) -> int:
        dim = int(dim or 0)
        conn = self.connect()
        with self._write_lock:
            if dim == self.vec_dim and self._vec_table_exists(conn) == (dim > 0):
                return self.vec_dim
            self.vec_dim = dim
            self._sync_vec_table(conn)
        return self.vec_dim

    # ------------------------------------------------------------------- CRUD

    @staticmethod
    def _passive_checkpoint(conn: sqlite3.Connection) -> None:
        """Fold committed WAL frames into memory.db without blocking readers.

        Cheap enough to run after each write; keeps a plain file copy usable.
        """
        try:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error:
            pass

    def create_note(self, title: str, content: str, summary: str,
                    category: str, tags: list[str], source: str = "manual") -> dict:
        conn = self.connect()
        ts = utc_now()
        tags_json = json.dumps(tags, ensure_ascii=False)
        with self._write_lock, conn:
            cursor = conn.execute(
                "INSERT INTO notes (title, content, summary, category, tags, source, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (title, content, summary, category, tags_json, source, ts, ts),
            )
            note_id = cursor.lastrowid
            if self.has_fts:
                conn.execute(
                    "INSERT INTO notes_fts (rowid, title, content, summary, category, tags)"
                    " VALUES (?,?,?,?,?,?)",
                    (note_id, title, content, summary, category, tags_json),
                )
        self._passive_checkpoint(conn)
        return self.get_note(note_id)

    def get_note(self, note_id: int) -> dict | None:
        row = self.connect().execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
        return dict(row) if row else None

    # ---- index maintenance (Markdown files are the source of truth) ----

    def max_note_id(self) -> int:
        row = self.connect().execute("SELECT MAX(id) AS m FROM notes").fetchone()
        return int(row["m"] or 0) if row else 0

    def insert_note(self, note: dict) -> dict:
        """Insert with an explicit id, used when importing Markdown files."""
        conn = self.connect()
        tags_json = json.dumps(note.get("tags") or [], ensure_ascii=False)
        with self._write_lock, conn:
            conn.execute(
                "INSERT INTO notes (id, title, content, summary, category, tags, source,"
                " created_at, updated_at, path, content_hash)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    int(note["id"]),
                    note.get("title") or "",
                    note.get("content") or "",
                    note.get("summary") or "",
                    note.get("category") or "inbox",
                    tags_json,
                    note.get("source") or "manual",
                    note.get("created_at") or utc_now(),
                    note.get("updated_at") or utc_now(),
                    note.get("path") or "",
                    note.get("content_hash") or "",
                ),
            )
            if self.has_fts:
                conn.execute("DELETE FROM notes_fts WHERE rowid=?", (int(note["id"]),))
                conn.execute(
                    "INSERT INTO notes_fts (rowid, title, content, summary, category, tags)"
                    " VALUES (?,?,?,?,?,?)",
                    (int(note["id"]), note.get("title") or "", note.get("content") or "",
                     note.get("summary") or "", note.get("category") or "inbox", tags_json),
                )
        self._passive_checkpoint(conn)
        return self.get_note(int(note["id"]))

    def set_note_path(self, note_id: int, path: str, content_hash: str) -> None:
        conn = self.connect()
        with self._write_lock, conn:
            conn.execute(
                "UPDATE notes SET path=?, content_hash=? WHERE id=?",
                (path, content_hash, note_id),
            )
        self._passive_checkpoint(conn)

    def delete_index_only(self, note_id: int) -> bool:
        conn = self.connect()
        with self._write_lock, conn:
            if self._vec_table_exists(conn):
                conn.execute("DELETE FROM notes_vec WHERE note_id=?", (note_id,))
            if self.has_fts:
                conn.execute("DELETE FROM notes_fts WHERE rowid=?", (note_id,))
            cur = conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
        self._passive_checkpoint(conn)
        return cur.rowcount > 0

    def all_full(self) -> list[dict]:
        rows = self.connect().execute("SELECT * FROM notes ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def clear_all(self) -> None:
        conn = self.connect()
        with self._write_lock, conn:
            if self._vec_table_exists(conn):
                conn.execute("DELETE FROM notes_vec")
            if self.has_fts:
                conn.execute("DELETE FROM notes_fts")
            conn.execute("DELETE FROM notes")
        self._passive_checkpoint(conn)

    def update_note(self, note_id: int, **fields) -> dict | None:
        allowed = {"title", "content", "summary", "category", "tags", "source"}
        if "tags" in fields and isinstance(fields["tags"], list):
            fields["tags"] = json.dumps(fields["tags"], ensure_ascii=False)

        sets, vals = [], []
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k}=?")
                vals.append(v)
        if not sets:
            return self.get_note(note_id)

        sets.append("updated_at=?")
        vals.append(utc_now())
        vals.append(note_id)

        conn = self.connect()
        with self._write_lock, conn:
            cur = conn.execute(f"UPDATE notes SET {', '.join(sets)} WHERE id=?", vals)
            if cur.rowcount == 0:
                return None
            if self.has_fts:
                conn.execute("DELETE FROM notes_fts WHERE rowid=?", (note_id,))
                note = conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
                conn.execute(
                    "INSERT INTO notes_fts (rowid, title, content, summary, category, tags)"
                    " VALUES (?,?,?,?,?,?)",
                    (note_id, note["title"], note["content"], note["summary"], note["category"], note["tags"]),
                )
        self._passive_checkpoint(conn)
        return self.get_note(note_id)

    def delete_note(self, note_id: int) -> bool:
        conn = self.connect()
        with self._write_lock, conn:
            if self._vec_table_exists(conn):
                conn.execute("DELETE FROM notes_vec WHERE note_id=?", (note_id,))
            if self.has_fts:
                conn.execute("DELETE FROM notes_fts WHERE rowid=?", (note_id,))
            cur = conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
        self._passive_checkpoint(conn)
        return cur.rowcount > 0

    # ------------------------------------------------------------------ query

    def list_notes(self, category: str | None = None, tag: str | None = None,
                   limit: int = 50, offset: int = 0) -> list[dict]:
        conn = self.connect()
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))

        sql = (
            "SELECT n.id, n.title, substr(n.content, 1, 200) AS content,"
            " n.summary, n.category, n.tags, n.source, n.created_at, n.updated_at,"
            " n.path, n.content_hash FROM notes n"
        )
        conds, args = [], []
        if category:
            conds.append("n.category = ?")
            args.append(category)
        if tag:
            conds.append("EXISTS (SELECT 1 FROM json_each("
                         "CASE WHEN n.tags IS NULL OR n.tags = '' THEN '[]' ELSE n.tags END)"
                         " WHERE json_each.value = ?)")
            args.append(tag)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY n.updated_at DESC LIMIT ? OFFSET ?"
        args.extend([limit, offset])
        return [dict(r) for r in conn.execute(sql, args).fetchall()]

    def get_notes_by_ids(self, ids: list[int], category: str | None = None,
                         tag: str | None = None) -> dict[int, dict]:
        """Fetch + filter in SQL so filters never shrink a truncated page."""
        if not ids:
            return {}
        conn = self.connect()
        placeholders = ",".join("?" * len(ids))
        sql = f"SELECT n.* FROM notes n WHERE n.id IN ({placeholders})"
        args: list = list(ids)
        if category:
            sql += " AND n.category = ?"
            args.append(category)
        if tag:
            sql += (" AND EXISTS (SELECT 1 FROM json_each("
                    "CASE WHEN n.tags IS NULL OR n.tags = '' THEN '[]' ELSE n.tags END)"
                    " WHERE json_each.value = ?)")
            args.append(tag)
        return {r["id"]: dict(r) for r in conn.execute(sql, args).fetchall()}

    def all_notes(self) -> list[dict]:
        rows = self.connect().execute(
            "SELECT id, title, content FROM notes ORDER BY id"
        ).fetchall()
        return [dict(r) for r in rows]

    def count_notes(self, category: str | None = None, tag: str | None = None) -> int:
        """Count notes with the same filters the list endpoint applies."""
        sql = "SELECT COUNT(*) AS c FROM notes n"
        conds, args = [], []
        if category:
            conds.append("n.category = ?")
            args.append(category)
        if tag:
            conds.append("EXISTS (SELECT 1 FROM json_each("
                         "CASE WHEN n.tags IS NULL OR n.tags = '' THEN '[]' ELSE n.tags END)"
                         " WHERE json_each.value = ?)")
            args.append(tag)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        row = self.connect().execute(sql, args).fetchone()
        return int(row["c"]) if row else 0

    def count_fts(self) -> int:
        if not self.has_fts:
            return 0
        try:
            row = self.connect().execute("SELECT COUNT(*) AS c FROM notes_fts").fetchone()
            return int(row["c"]) if row else 0
        except sqlite3.Error:
            return 0

    # ----------------------------------------------------------------- vector

    def upsert_embedding(self, note_id: int, embedding: list[float]) -> None:
        if not self.has_vec:
            return
        if len(embedding) != self.vec_dim:
            raise ValueError(
                f"向量维度不匹配：模型输出 {len(embedding)} 维，数据库是 {self.vec_dim} 维"
            )
        conn = self.connect()
        with self._write_lock, conn:
            conn.execute("DELETE FROM notes_vec WHERE note_id=?", (note_id,))
            conn.execute(
                "INSERT INTO notes_vec (note_id, embedding) VALUES (?, ?)",
                (note_id, sqlite_vec.serialize_float32(embedding)),
            )

    def clear_embeddings(self) -> None:
        conn = self.connect()
        if not self._vec_table_exists(conn):
            return
        with self._write_lock, conn:
            conn.execute("DELETE FROM notes_vec")

    def count_embeddings(self) -> int:
        conn = self.connect()
        if not self._vec_table_exists(conn):
            return 0
        row = conn.execute("SELECT COUNT(*) AS c FROM notes_vec").fetchone()
        return int(row["c"]) if row else 0

    # ----------------------------------------------------------------- search

    def _like_search(self, query: str, limit: int) -> list[tuple[int, float]]:
        q = strip_control(query).strip()
        if not q:
            return []
        pattern = f"%{like_escape(q)}%"
        rows = self.connect().execute(
            "SELECT id FROM notes"
            " WHERE title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\'"
            "    OR content LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\'"
            " ORDER BY CASE WHEN title LIKE ? ESCAPE '\\' THEN 0"
            "               WHEN summary LIKE ? ESCAPE '\\' THEN 1 ELSE 2 END,"
            "          updated_at DESC LIMIT ?",
            (pattern, pattern, pattern, pattern, pattern, pattern, min(int(limit), 100)),
        ).fetchall()
        return [(r["id"], 0.0) for r in rows]

    def fts_search(self, query: str, limit: int = 20) -> list[tuple[int, float]]:
        q = strip_control(query).strip()
        limit = min(int(limit), 100)
        if not q:
            return []

        hits: list[tuple[int, float]] = []
        terms = [t for t in q.split() if len(t) >= 3]
        if terms and self.has_fts:
            try:
                safe_query = " OR ".join(f'"{t.replace(chr(34), " ")}"' for t in terms)
                rows = self.connect().execute(
                    "SELECT rowid, bm25(notes_fts) AS score FROM notes_fts "
                    "WHERE notes_fts MATCH ? ORDER BY score LIMIT ?",
                    (safe_query, limit),
                ).fetchall()
                hits = [(r["rowid"], -r["score"]) for r in rows]
            except sqlite3.Error:
                hits = []

        if len(hits) < limit:
            seen = {h[0] for h in hits}
            for nid, score in self._like_search(q, limit):
                if nid not in seen:
                    hits.append((nid, score))

        # 中文连续短语兜底：「怎么检索记忆」这类无空格长查询整串进不了
        # trigram 索引，按 2 字滑窗拆词逐词 LIKE，命中窗口越多越靠前。
        if len(hits) < limit:
            seen = {h[0] for h in hits}
            for nid, score in self._cjk_bigram_search(q, limit):
                if nid not in seen:
                    hits.append((nid, score))

        return hits[:limit]

    def _cjk_bigram_search(self, query: str, limit: int) -> list[tuple[int, float]]:
        runs = re.findall(r"[一-鿿]{2,}", query)
        if not runs:
            return []
        grams: list[str] = []
        for run in runs[:8]:
            if len(run) == 2:
                grams.append(run)
            else:
                grams.extend(run[i:i + 2] for i in range(len(run) - 1))
        grams = grams[:24]  # 上限防慢查询
        if not grams:
            return []

        conn = self.connect()
        counts: dict[int, int] = {}
        for gram in grams:
            like = f"%{like_escape(gram)}%"
            try:
                rows = conn.execute(
                    "SELECT id FROM notes WHERE (title LIKE ? ESCAPE '\\' "
                    "OR content LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\') "
                    "LIMIT 200",
                    (like, like, like),
                ).fetchall()
            except sqlite3.Error:
                continue
            for r in rows:
                counts[r["id"]] = counts.get(r["id"], 0) + 1
        # 分数排在整串 LIKE 之后，避免盖过精确命中
        ranked = sorted(counts.items(), key=lambda x: -x[1])[:limit]
        return [(nid, -1000.0 + cnt) for nid, cnt in ranked]

    def vec_search(self, embedding: list[float], limit: int = 20) -> list[tuple[int, float]]:
        conn = self.connect()
        if not self.has_vec or not self._vec_table_exists(conn):
            return []
        if len(embedding) != self.vec_dim:
            return []
        try:
            rows = conn.execute(
                "SELECT note_id, distance FROM notes_vec WHERE embedding MATCH ? AND k=?",
                (sqlite_vec.serialize_float32(embedding), int(limit)),
            ).fetchall()
        except sqlite3.Error:
            return []
        return [(r["note_id"], r["distance"]) for r in rows]

    # ----------------------------------------------------------------- safety

    def _backup_locked(self, conn: sqlite3.Connection, prefix: str = "auto") -> Path | None:
        """Best-effort consistent snapshot. Never raise into the caller."""
        try:
            backup_dir = Path(self.db_path).parent / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            # A random suffix keeps two backups in the same second distinct;
            # returning an existing path would report ok for stale content.
            dest = backup_dir / (
                f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}.db"
            )
            conn.execute("VACUUM INTO ?", (str(dest),))
            print(f"[info] 已自动备份到 {dest}")
            return dest
        except sqlite3.Error as e:
            print(f"[warn] 自动备份失败: {e}")
            return None

    def checkpoint(self, mode: str = "TRUNCATE") -> None:
        """Fold the WAL back into the main database file.

        Without this the .db stays at 4096 bytes while all rows live in
        -wal, so copying memory.db alone yields an unreadable database.
        """
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            try:
                conn.execute(f"PRAGMA wal_checkpoint({mode})")
            finally:
                conn.close()
        except sqlite3.Error as e:
            print(f"[warn] WAL checkpoint 失败: {e}")

    def backup(self, prefix: str = "manual") -> Path:
        conn = self.connect()
        with self._write_lock:
            # Fold the WAL first so the snapshot is taken from a settled file
            try:
                conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except sqlite3.Error:
                pass
            dest = self._backup_locked(conn, prefix=prefix)
        if dest is None:
            raise RuntimeError("备份失败，详见服务日志")
        return dest

    def integrity_check(self) -> str:
        row = self.connect().execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"

    def close(self):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            conn.close()
            self._local.conn = None
        # One fresh connection is enough: the WAL is per-database
        self.checkpoint("TRUNCATE")
