"""Regression tests for the issues raised in the review.

Each test maps to a numbered finding, so a future refactor that reintroduces
a bug fails loudly instead of silently degrading.
"""
from __future__ import annotations

import concurrent.futures as futures

import pytest
from fastapi.testclient import TestClient

TEST_KEY = "test_key_0123456789abcdef"


def seed(client, title="测试笔记", content="内容包含关键词与 FastAPI", category="技术", tags=None):
    r = client.post("/v1/notes", json={
        "title": title,
        "content": content,
        "category": category,
        "tags": tags or ["AI"],
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


# --------------------------------------------------------------- P1-4


def test_empty_note_rejected(client):
    assert client.post("/v1/notes", json={}).status_code == 422
    assert client.post("/v1/notes", json={"title": "   ", "content": "  "}).status_code == 422


# --------------------------------------------------------------- P0-2


@pytest.mark.parametrize("q", ["%", "_", "%_%", "__", "%%%"])
def test_like_wildcards_do_not_scan_whole_table(client, q):
    seed(client, title="普通笔记", content="这里没有百分号")
    r = client.post("/v1/search", json={"q": q})
    assert r.status_code == 200, r.text
    assert r.json()["results"] == [], f"通配符 {q!r} 不应匹配任何内容"


def test_literal_percent_matches_only_real_percent(client):
    hit = seed(client, title="涨了 50% 的指标", content="同比增长 50%")
    seed(client, title="无关笔记", content="没有符号")

    r = client.post("/v1/search", json={"q": "50%"})
    assert r.status_code == 200
    ids = [x["id"] for x in r.json()["results"]]
    assert ids == [hit]


def test_control_characters_are_stripped(client):
    seed(client)
    r = client.post("/v1/search", json={"q": "\u0000\u0001"})
    # Either rejected as empty after cleaning, or zero hits - never a full scan
    assert r.status_code == 422 or r.json()["results"] == []


# --------------------------------------------------------------- P0-2 (tags)


def test_tag_match_is_exact_not_substring(client):
    seed(client, title="邮件配置", tags=["MAIL"])
    seed(client, title="模型配置", tags=["AI"])

    r = client.get("/v1/notes", params={"tag": "AI"})
    titles = [n["title"] for n in r.json()]
    assert titles == ["模型配置"], f"标签 AI 不应命中 MAIL，实际: {titles}"


# --------------------------------------------------------------- P0-1


def test_concurrent_writes_keep_fts_in_sync(tmp_path):
    from backend.db import Database

    db = Database(tmp_path / "concurrent.db", vec_dim=0)
    db.connect()

    def worker(i: int):
        return db.create_note(f"并发 {i}", f"正文 {i}", "", "技术", ["并发"])["id"]

    errors = []
    with futures.ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [pool.submit(worker, i) for i in range(8 * 15)]
        for job in jobs:
            try:
                job.result()
            except Exception as e:  # noqa: BLE001
                errors.append(repr(e))

    assert errors == [], f"并发写入出现异常: {errors[:3]}"
    assert db.count_notes() == 120
    assert db.count_fts() == db.count_notes(), "写入后仍有笔记不在全文索引中"
    assert db.integrity_check() == "ok"
    db.close()


# --------------------------------------------------------------- P0-4


def test_key_rotation_takes_effect_immediately(client, auth):
    new_key = "rotated_key_abcdef0123456789"
    r = client.put("/v1/settings", json={"client_api_key": new_key})
    assert r.status_code == 200, r.text

    assert client.get("/v1/health", headers=auth).status_code == 401
    assert client.get("/v1/health", headers={"Authorization": f"Bearer {new_key}"}).status_code == 200


def test_short_client_key_rejected(client):
    r = client.put("/v1/settings", json={"client_api_key": "short"})
    assert r.status_code == 422


# --------------------------------------------------------------- P0-3


def test_settings_never_returns_raw_upstream_key(client):
    client.put("/v1/settings", json={
        "llm": {"enabled": False, "provider": "custom",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-super-secret-value", "model": "m"}
    })
    body = client.get("/v1/settings").text
    assert "sk-super-secret-value" not in body
    data = client.get("/v1/settings").json()
    assert data["llm"]["has_key"] is True
    assert data["llm"]["key_tail"] == "alue"


def test_existing_key_survives_masked_save(client):
    client.put("/v1/settings", json={
        "llm": {"enabled": False, "provider": "custom",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-keep-me-1234", "model": "m"}
    })
    # UI sends an empty api_key because it only ever saw the mask
    client.put("/v1/settings", json={
        "llm": {"enabled": False, "provider": "custom",
                "base_url": "https://api.example.com/v1",
                "api_key": "", "model": "m2"}
    })
    data = client.get("/v1/settings").json()
    assert data["llm"]["has_key"] is True, "留空保存不应该清掉已存在的 Key"


def test_clear_key_flag_removes_key(client):
    client.put("/v1/settings", json={
        "llm": {"enabled": False, "provider": "custom", "base_url": "https://x/v1",
                "api_key": "sk-to-remove", "model": "m"}
    })
    client.put("/v1/settings", json={
        "llm": {"enabled": False, "provider": "custom", "base_url": "https://x/v1",
                "api_key": "", "model": "m", "clear_key": True}
    })
    assert client.get("/v1/settings").json()["llm"]["has_key"] is False


# --------------------------------------------------------------- P1-3


def test_health_requires_authentication(client):
    anon = TestClient(client.app, base_url="http://127.0.0.1:8765")
    assert anon.get("/v1/health").status_code == 401


def test_index_page_does_not_leak_key(client):
    body = client.get("/").text
    assert client.app.state.api_key not in body, "页面不应包含真实密钥"
    assert "{{CLIENT_KEY}}" not in body


# --------------------------------------------------------------- P1-2


def test_foreign_host_header_rejected(client):
    r = client.get("/v1/health", headers={"Host": "evil.example"})
    assert r.status_code == 400


# --------------------------------------------------------------- P1-5


def test_search_filters_do_not_empty_the_page(client):
    for i in range(12):
        seed(client, title=f"技术笔记 {i}", content="同一批关键词", category="技术")
    for i in range(4):
        seed(client, title=f"生活笔记 {i}", content="同一批关键词", category="生活")

    r = client.post("/v1/search", json={"q": "关键词", "category": "生活", "top_k": 5})
    data = r.json()
    assert len(data["results"]) == 4, "过滤不应把结果打空"
    assert all(x["category"] == "生活" for x in data["results"])
    assert data["total"] >= 4


# --------------------------------------------------------------- P0-5


def test_backup_is_restorable(client, tmp_path):
    import shutil
    import sqlite3

    seed(client, title="备份前的笔记")
    r = client.post("/v1/admin/backup")
    assert r.status_code == 200, r.text
    path = r.json()["path"]

    copy = tmp_path / "restored.db"
    shutil.copy(path, copy)
    conn = sqlite3.connect(copy)
    count = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    conn.close()
    assert count == 1


def test_repair_restores_missing_fts_rows(client):
    from backend.db import Database

    nid = seed(client, title="索引漂移")
    db = client.app.state.db
    # Simulate drift
    db.connect().execute("DELETE FROM notes_fts WHERE rowid=?", (nid,))
    db.connect().commit()

    r = client.post("/v1/admin/repair")
    assert r.status_code == 200
    assert r.json()["missing"] == 0


# --------------------------------------------------------------- P1-1


def test_writes_still_work_without_fts(client):
    db = client.app.state.db
    db.has_fts = False
    try:
        nid = seed(client, title="无索引写入", content="仍然可写")
        assert client.get(f"/v1/notes/{nid}").status_code == 200
    finally:
        db.has_fts = True


# --------------------------------------------------------------- XSS 防退化


def test_script_title_is_stored_as_plain_text(client):
    payload = '<img src=x onerror=alert(1)>'
    nid = seed(client, title=payload, content="正文")
    note = client.get(f"/v1/notes/{nid}").json()
    assert note["title"] == payload  # stored verbatim; escaping happens at render


# --------------------------------------------------------------- 分页


def test_pagination_headers(client):
    for i in range(5):
        seed(client, title=f"分页 {i}")
    r = client.get("/v1/notes", params={"limit": 2, "offset": 0})
    assert len(r.json()) == 2
    assert r.headers["X-Total-Count"] == "5"
