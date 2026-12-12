"""Shared fixtures: every test gets an isolated temporary database and settings."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

TEST_KEY = "test_key_0123456789abcdef"


def make_settings() -> dict:
    return {
        "llm": {"enabled": False, "provider": "custom", "base_url": "", "api_key": "", "model": ""},
        "embedding": {"provider": "none", "base_url": "", "api_key": "", "model": "", "dim": 0},
        "sync": {"enabled": False, "url": "", "username": "", "password": "",
                 "remote_dir": "memory-hub-notes", "interval": 0},
        "client_api_key": TEST_KEY,
    }


@pytest.fixture()
def app(tmp_path, monkeypatch):
    # Redirect settings I/O so tests never touch the real data/settings.json
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps(make_settings()), encoding="utf-8")
    monkeypatch.setenv("MEMORY_HUB_SETTINGS", str(settings_path))

    from main import create_app

    application = create_app(settings=make_settings(), db_path=tmp_path / "test.db")
    yield application
    application.state.db.close()


@pytest.fixture()
def client(app):
    # base_url must match an allowed host, TrustedHostMiddleware rejects the
    # default "testserver" on purpose.
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.headers.update({"Authorization": f"Bearer {TEST_KEY}"})
        yield c


@pytest.fixture(autouse=True)
def reset_auth_throttle():
    """Rate-limit state is process-wide; keep tests independent."""
    from backend import auth as auth_mod

    auth_mod._FAILURES.clear()
    auth_mod._BLOCKED_UNTIL.clear()
    yield
    auth_mod._FAILURES.clear()
    auth_mod._BLOCKED_UNTIL.clear()


@pytest.fixture()
def auth():
    return {"Authorization": f"Bearer {TEST_KEY}"}
