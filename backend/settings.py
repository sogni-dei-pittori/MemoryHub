"""Runtime settings store (data/settings.json) layered over config.yaml.

config.yaml keeps the bootstrap defaults (server / storage).
Everything the user can change in the UI lives in data/settings.json so we
never destroy the comments in config.yaml.

All reads/writes go through one lock and use an atomic replace: a concurrent
PUT must never resurrect a stale key, and a crash mid-write must not truncate
the file.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "config.yaml"
DATA_DIR = ROOT / "data"

PLACEHOLDER_KEY = "CHANGE_ME_TO_A_RANDOM_LONG_STRING"

_SETTINGS_LOCK = threading.RLock()


class SettingsError(RuntimeError):
    """Raised when settings.json exists but cannot be parsed."""


def settings_file() -> Path:
    """Resolve the settings path at call time so tests can redirect it."""
    override = os.environ.get("MEMORY_HUB_SETTINGS")
    return Path(override) if override else (DATA_DIR / "settings.json")


def key_file() -> Path:
    """The access-key file lives next to the settings file."""
    return settings_file().parent / "API_KEY.txt"


def write_key_file(key: str) -> Path:
    """Keep API_KEY.txt in sync with the key actually in use."""
    path = key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(key, encoding="utf-8")
    os.replace(tmp, path)
    return path


DEFAULT_LLM = {
    "enabled": False,
    "provider": "custom",
    "base_url": "",
    "api_key": "",
    "model": "",
}

DEFAULT_EMBEDDING = {
    "provider": "none",  # none | openai_compatible | ollama | local
    "base_url": "",
    "api_key": "",
    "model": "",
    "dim": 0,
}

DEFAULT_SYNC = {
    "enabled": False,    # 总开关：关掉后自动同步线程不跑
    "url": "",           # https://dav.jianguoyun.com/dav/
    "username": "",
    "password": "",      # 坚果云要用「应用密码」，不是登录密码
    "remote_dir": "memory-hub-notes",
    "interval": 0,       # 自动同步间隔（分钟），0 = 仅手动
}


def _pick(raw: dict, template: dict) -> dict:
    out = {}
    if not isinstance(raw, dict):
        return out
    for k in template:
        if k in raw and raw[k] is not None:
            out[k] = raw[k]
    return out


def _read_yaml() -> dict:
    if not CONFIG_FILE.exists():
        return {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}


def _read_json() -> dict:
    """Parse settings.json. A corrupt file is preserved, never silently reset."""
    path = settings_file()
    if not path.exists():
        return {}

    try:
        # utf-8-sig tolerates a BOM written by some editors
        text = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise SettingsError(f"无法读取 {path.name}: {e}") from e

    if not text.strip():
        return {}

    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        try:
            path.replace(backup)
            kept = f"已改名为 {backup.name}"
        except OSError:
            kept = "改名失败"
        raise SettingsError(
            f"{path.name} 不是合法 JSON（{e.msg}），{kept}。"
            "请检查该文件后重启服务，避免配置被静默清空。"
        ) from e

    return data if isinstance(data, dict) else {}


def _write_json(data: dict) -> None:
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_settings() -> dict:
    """Merge config.yaml defaults with the runtime settings.json overrides."""
    with _SETTINGS_LOCK:
        y = _read_yaml()
        j = _read_json()

        llm = dict(DEFAULT_LLM)
        llm.update(_pick(y.get("llm") or {}, DEFAULT_LLM))
        llm.update(_pick(j.get("llm") or {}, DEFAULT_LLM))
        # Legacy config.yaml had no "enabled" flag: treat a filled key as enabled
        if "enabled" not in (j.get("llm") or {}) and "enabled" not in (y.get("llm") or {}):
            llm["enabled"] = bool(str(llm.get("api_key") or "").strip())

        emb = dict(DEFAULT_EMBEDDING)
        emb.update(_pick(y.get("embedding") or {}, DEFAULT_EMBEDDING))
        emb.update(_pick(j.get("embedding") or {}, DEFAULT_EMBEDDING))
        if str(emb.get("provider") or "") == "":
            emb["provider"] = "none"

        sync = dict(DEFAULT_SYNC)
        sync.update(_pick(y.get("sync") or {}, DEFAULT_SYNC))
        sync.update(_pick(j.get("sync") or {}, DEFAULT_SYNC))

        client_key = str(j.get("client_api_key") or "").strip()
        if not client_key or client_key == PLACEHOLDER_KEY:
            # A single source of truth: settings.json. Never resurrect the
            # placeholder that used to live in config.yaml.
            client_key = "mk_" + secrets.token_urlsafe(32)

        settings = {
            "llm": llm,
            "embedding": emb,
            "sync": sync,
            "client_api_key": client_key,
        }

        # Persist so a generated key stays stable across restarts
        if j.get("client_api_key") != client_key:
            stored = dict(j)
            stored["client_api_key"] = client_key
            _write_json(stored)

        return settings


def save_settings(patch: dict) -> dict:
    """Persist a partial patch and return the merged settings.

    Serialised with a re-entrant lock: two concurrent PUTs must not both read
    the old value and write it back, which would drop one rotation.
    """
    with _SETTINGS_LOCK:
        current = load_settings()

        if isinstance(patch.get("llm"), dict):
            current["llm"].update(_pick(patch["llm"], DEFAULT_LLM))
        if isinstance(patch.get("embedding"), dict):
            current["embedding"].update(_pick(patch["embedding"], DEFAULT_EMBEDDING))
        if isinstance(patch.get("sync"), dict):
            current["sync"].update(_pick(patch["sync"], DEFAULT_SYNC))
            current["sync"]["url"] = str(current["sync"].get("url") or "").strip().rstrip("/")
            current["sync"]["username"] = str(current["sync"].get("username") or "").strip()
            current["sync"]["password"] = str(current["sync"].get("password") or "").strip()
            current["sync"]["remote_dir"] = str(
                current["sync"].get("remote_dir") or "memory-hub-notes"
            ).strip("/") or "memory-hub-notes"
            try:
                current["sync"]["interval"] = max(0, min(1440, int(
                    current["sync"].get("interval") or 0)))
            except (TypeError, ValueError):
                current["sync"]["interval"] = 0
        if isinstance(patch.get("client_api_key"), str) and patch["client_api_key"].strip():
            current["client_api_key"] = patch["client_api_key"].strip()

        # Normalise types
        current["llm"]["enabled"] = bool(current["llm"].get("enabled"))
        current["llm"]["base_url"] = str(current["llm"].get("base_url") or "").strip()
        current["llm"]["model"] = str(current["llm"].get("model") or "").strip()
        current["llm"]["api_key"] = str(current["llm"].get("api_key") or "").strip()
        current["llm"]["provider"] = str(current["llm"].get("provider") or "custom").strip()

        current["embedding"]["base_url"] = str(current["embedding"].get("base_url") or "").strip()
        current["embedding"]["model"] = str(current["embedding"].get("model") or "").strip()
        current["embedding"]["api_key"] = str(current["embedding"].get("api_key") or "").strip()
        current["embedding"]["provider"] = str(current["embedding"].get("provider") or "none").strip()
        try:
            current["embedding"]["dim"] = int(current["embedding"].get("dim") or 0)
        except (TypeError, ValueError):
            current["embedding"]["dim"] = 0

        _write_json({
            "llm": current["llm"],
            "embedding": current["embedding"],
            "sync": current["sync"],
            "client_api_key": current["client_api_key"],
        })
        return current


def db_path(settings: dict | None = None) -> Path:
    y = _read_yaml()
    rel = (y.get("storage") or {}).get("db_path") or "data/memory.db"
    p = Path(rel)
    if not p.is_absolute():
        p = ROOT / p
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def notes_dir(settings: dict | None = None) -> Path:
    """Markdown files live here; this directory is what gets synced."""
    y = _read_yaml()
    rel = (y.get("storage") or {}).get("notes_dir") or "data/notes"
    p = Path(rel)
    if not p.is_absolute():
        p = ROOT / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def server_config() -> dict:
    y = _read_yaml()
    return y.get("server") or {}
