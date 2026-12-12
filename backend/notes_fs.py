"""Markdown files are the storage format: one note = one .md with front matter.

The database only keeps an index (and vectors) that can be rebuilt from these
files at any time.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

import yaml

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_slug(title: str, limit: int = 30) -> str:
    s = _ILLEGAL.sub(" ", title or "").strip().strip(".")
    s = re.sub(r"\s+", "-", s)
    return s[:limit] or "untitled"


def note_filename(note: dict) -> str:
    return f"{int(note['id']):05d}-{safe_slug(note.get('title') or '')}.md"


def render(note: dict) -> str:
    """Serialize a note to Markdown with YAML front matter."""
    front = {
        "id": int(note["id"]),
        "title": note.get("title") or "",
        "category": note.get("category") or "inbox",
        "tags": list(note.get("tags") or []),
        "source": note.get("source") or "manual",
        "created": note.get("created_at") or "",
        "updated": note.get("updated_at") or "",
    }
    if note.get("summary"):
        front["summary"] = note["summary"]
    head = yaml.safe_dump(front, allow_unicode=True, sort_keys=False).strip()
    body = note.get("content") or ""
    return f"---\n{head}\n---\n\n{body}\n"


def parse(path: Path) -> tuple[dict, str] | None:
    """Return (front_matter, body) or None when the file is unreadable."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    meta: dict = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            raw = text[3:end].strip()
            body = text[end + 4:].lstrip("\n")
            try:
                loaded = yaml.safe_load(raw)
                meta = loaded if isinstance(loaded, dict) else {}
            except yaml.YAMLError:
                meta = {}

    # 兼容 YAML 把时间解析成 datetime 的情况
    for key in ("created", "updated"):
        if isinstance(meta.get(key), datetime):
            meta[key] = meta[key].isoformat()

    tags = meta.get("tags") or []
    meta["tags"] = [str(t) for t in tags] if isinstance(tags, list) else [str(tags)]
    return meta, body.rstrip("\n")


def content_hash(meta: dict, body: str) -> str:
    payload = json.dumps(
        {
            "title": meta.get("title") or "",
            "summary": meta.get("summary") or "",
            "category": meta.get("category") or "inbox",
            "tags": meta.get("tags") or [],
            "content": body,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def write(path: Path, note: dict) -> None:
    """Atomic write so a crash or sync conflict cannot truncate a note."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(render(note), encoding="utf-8")
    tmp.replace(path)
