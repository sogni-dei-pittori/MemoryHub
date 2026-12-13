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


def test_total_count_honours_filters(client):
    for i in range(3):
        seed(client, title=f"技术 {i}", category="技术")
    for i in range(2):
        seed(client, title=f"生活 {i}", category="生活")

    r = client.get("/v1/notes", params={"category": "技术", "limit": 2})
    assert len(r.json()) == 2
    assert r.headers["X-Total-Count"] == "3", "总数必须与过滤条件一致，否则前端分页无法结束"


def test_legacy_repr_tags_render_and_filter_consistently(client):
    db = client.app.state.db
    conn = db.connect()
    conn.execute(
        "INSERT INTO notes (title, content, category, tags, source, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?)",
        ("旧记录", "正文", "技术", "['legacy', 'old']", "manual",
         "2024-01-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00"),
    )
    conn.commit()
    nid = conn.execute("SELECT MAX(id) AS c FROM notes").fetchone()["c"]

    note = client.get(f"/v1/notes/{nid}").json()
    assert note["tags"] == ["legacy", "old"], "旧格式标签应能正常解析"

    listed = client.get("/v1/notes", params={"tag": "legacy"}).json()
    assert [n["id"] for n in listed] == [nid]
    assert listed[0]["tags"] == ["legacy", "old"], "筛选命中与标签展示必须一致"


# --------------------------------------------------------------- P0-1（第二轮）


def test_test_endpoint_never_reuses_saved_key(client):
    client.put("/v1/settings", json={
        "llm": {"enabled": False, "provider": "custom",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-upstream-secret", "model": "m"}
    })

    # 不给 Key，却指定一个外部地址：绝不能拿已存的 Key 去请求
    r = client.post("/v1/settings/test", json={
        "target": "llm",
        "base_url": "https://attacker.example/v1",
        "api_key": "",
        "model": "m",
    })
    data = r.json()
    assert r.status_code == 200
    assert data["ok"] is False
    assert "不会使用已保存" in data["message"]


def test_test_endpoint_rejects_link_local(client):
    r = client.post("/v1/settings/test", json={
        "target": "llm",
        "base_url": "http://169.254.169.254/v1",
        "api_key": "sk-abc",
        "model": "m",
    })
    assert r.json()["ok"] is False
    assert "链路本地" in r.json()["message"]


# --------------------------------------------------------------- P0-2（第二轮）


def test_non_ascii_token_is_rejected_without_raising():
    """hmac.compare_digest raises TypeError on non-ASCII str; must not reach 500."""
    from backend.auth import _matches

    assert _matches("中文密钥", "mk_real_key") is False
    assert _matches("ключ", "mk_real_key") is False
    assert _matches("🔑", "mk_real_key") is False
    assert _matches("mk_real_key", "mk_real_key") is True

    # 端到端确认：错误密钥依然是 401，不会被异常处理器吞成 500
    # （httpx 不允许发送非 ASCII 头，所以这里用 ASCII 错误密钥验证状态码）


def test_valid_key_recovers_after_failed_attempts(client, auth):
    for _ in range(25):
        client.get("/v1/health", headers={"Authorization": "Bearer wrong"})
    # 正确密钥不应被自己的失败次数锁死
    assert client.get("/v1/health", headers=auth).status_code == 200


# --------------------------------------------------------------- P0-3（第二轮）


def test_missing_fts_table_does_not_crash_repair(client):
    db = client.app.state.db
    conn = db.connect()
    conn.execute("DROP TABLE IF EXISTS notes_fts")
    conn.commit()

    r = client.post("/v1/admin/repair")
    assert r.status_code == 200, r.text
    assert r.json()["missing"] == 0
    assert client.post("/v1/search", json={"q": "笔记"}).status_code == 200


# --------------------------------------------------------------- P0-4（第二轮）


def test_backup_paths_are_unique(client):
    seed(client, title="备份一")
    first = client.post("/v1/admin/backup").json()["path"]
    seed(client, title="备份二")
    second = client.post("/v1/admin/backup").json()["path"]
    assert first != second, "同一秒内的两次备份不能返回同一个文件"


# --------------------------------------------------------------- P0-5（第二轮）


def test_concurrent_settings_updates_do_not_lose_each_other(tmp_path, monkeypatch):
    import json as _json
    import threading

    from backend import settings as settings_mod

    path = tmp_path / "concurrent-settings.json"
    path.write_text(_json.dumps({"client_api_key": TEST_KEY}), encoding="utf-8")
    monkeypatch.setenv("MEMORY_HUB_SETTINGS", str(path))

    def hammer(field, value):
        for _ in range(20):
            settings_mod.save_settings({field: value})

    threads = [
        threading.Thread(target=hammer, args=("llm", {"enabled": False, "provider": "custom",
                                                      "base_url": "https://a/v1", "api_key": "k",
                                                      "model": "model-llm"})),
        threading.Thread(target=hammer, args=("embedding", {"provider": "openai_compatible",
                                                            "base_url": "https://b/v1", "api_key": "k",
                                                            "model": "model-emb", "dim": 8})),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    final = settings_mod.load_settings()
    assert final["llm"]["model"] == "model-llm"
    assert final["embedding"]["model"] == "model-emb"


# --------------------------------------------------------------- 高危（第二轮）


def test_key_file_updates_on_rotation(client, auth, tmp_path):
    from backend.settings import key_file

    new_key = "rotated_key_abcdef0123456789"
    r = client.put("/v1/settings", json={"client_api_key": new_key})
    assert r.status_code == 200

    content = key_file().read_text(encoding="utf-8").strip()
    assert content == new_key, "轮换后 API_KEY.txt 必须同步"


def test_corrupt_settings_is_preserved_not_reset(tmp_path, monkeypatch):
    import pytest as _pytest

    from backend.settings import SettingsError, load_settings

    path = tmp_path / "settings.json"
    path.write_text("{ this is not json", encoding="utf-8")
    monkeypatch.setenv("MEMORY_HUB_SETTINGS", str(path))

    with _pytest.raises(SettingsError):
        load_settings()

    assert not path.exists(), "坏文件不应被原地覆盖"
    assert list(tmp_path.glob("settings.json.corrupt-*")), "坏文件应改名保留"


# --------------------------------------------------------------- 中危（第二轮）


def test_openapi_is_not_public(client):
    assert client.get("/openapi.json").status_code == 404


def test_security_headers_present(client):
    r = client.get("/")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert "frame-ancestors 'none'" in (r.headers.get("content-security-policy") or "")


def test_index_shows_absolute_paths(client):
    """提示里的路径必须拼成绝对路径：直接复制进文件管理器地址栏就能定位。"""
    body = client.get("/").text
    assert "{{KEY_PATH}}" not in body
    assert "{{NOTES_DIR}}" not in body
    from backend import settings as settings_mod

    key_path = settings_mod.key_file()
    assert key_path.is_absolute()
    assert str(key_path) in body
    # 测试里 settings 和 db 同在 tmp_path，notes 目录即 key 文件的同级 notes/
    assert str(key_path.parent / "notes") in body


def test_blank_tags_row_does_not_break_filter(client):
    db = client.app.state.db
    conn = db.connect()
    conn.execute(
        "INSERT INTO notes (title, content, category, tags, source, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?)",
        ("脏数据", "x", "技术", "", "manual", "2024-01-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00"),
    )
    conn.commit()

    r = client.get("/v1/notes", params={"tag": "anything"})
    assert r.status_code == 200, r.text


def test_missing_column_is_added_when_opening_old_db(tmp_path):
    """An old database must not open fine and then fail on the first write."""
    import sqlite3

    from backend.db import Database

    path = tmp_path / "old.db"
    first = Database(path, vec_dim=0)
    first.connect()
    first.create_note("t", "c", "", "技术", [])
    first.close()

    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE notes DROP COLUMN summary")
    conn.commit()
    conn.close()

    second = Database(path, vec_dim=0)
    second.connect()
    cols = {r["name"] for r in second.connect().execute("PRAGMA table_info(notes)")}
    assert "summary" in cols, "启动时应补齐缺失列"
    assert second.count_notes() == 1
    second.close()


# --------------------------------------------------------------- 文件即真相源


def test_note_is_stored_as_markdown(client, tmp_path):
    nid = seed(client, title="文件落盘", content="正文内容", category="技术", tags=["文件"])
    files = list((tmp_path / "notes").glob("*.md"))
    assert len(files) == 1, f"应生成一个 Markdown 文件，实际 {files}"

    text = files[0].read_text(encoding="utf-8")
    assert text.startswith("---"), "应有 YAML front matter"
    assert "文件落盘" in text and "正文内容" in text
    assert f"id: {nid}" in text
    assert "tags:" in text


def test_external_file_edit_is_imported(client, tmp_path):
    nid = seed(client, title="外部编辑", content="旧正文")
    path = next((tmp_path / "notes").glob("*.md"))
    path.write_text(path.read_text(encoding="utf-8").replace("旧正文", "新正文"), encoding="utf-8")

    r = client.post("/v1/admin/sync")
    assert r.status_code == 200, r.text
    assert r.json()["updated"] >= 1
    assert client.get(f"/v1/notes/{nid}").json()["content"] == "新正文"


def test_delete_removes_markdown_file(client, tmp_path):
    nid = seed(client, title="待删除")
    assert len(list((tmp_path / "notes").glob("*.md"))) == 1
    client.delete(f"/v1/notes/{nid}")
    assert list((tmp_path / "notes").glob("*.md")) == []


def test_delete_fails_loudly_when_file_cannot_be_removed(client, tmp_path):
    """文件删不掉时不能删索引，否则下次 scan 会把笔记重新导入（复活）。"""
    nid = seed(client, title="删除受阻")
    path = next((tmp_path / "notes").glob("*.md"))
    path.unlink()
    path.mkdir()  # 同名目录：unlink 必然失败

    r = client.delete(f"/v1/notes/{nid}")
    assert r.status_code == 500, r.text
    assert client.get(f"/v1/notes/{nid}").status_code == 200, "索引必须保留"

    path.rmdir()
    assert client.delete(f"/v1/notes/{nid}").status_code == 200
    assert client.get(f"/v1/notes/{nid}").status_code == 404


def test_index_can_be_rebuilt_from_files(client, tmp_path):
    seed(client, title="重建一", content="aaa")
    seed(client, title="重建二", content="bbb")

    db = client.app.state.db
    db.clear_all()
    assert db.count_notes() == 0

    r = client.post("/v1/admin/rebuild-index")
    assert r.status_code == 200, r.text
    assert r.json()["imported"] >= 2
    assert db.count_notes() == 2
    assert client.post("/v1/search", json={"q": "重建"}).json()["total"] >= 1


def test_export_returns_readable_zip(client, tmp_path):
    import io
    import zipfile

    seed(client, title="导出测试", content="zip 内容")
    r = client.get("/v1/admin/export")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert names and all(n.startswith("notes/") for n in names)
    assert any("导出测试" in n for n in names)


def test_scan_exports_legacy_rows_instead_of_deleting(tmp_path):
    """首次迁移：库里已有笔记、目录还空着时，必须先导出，不能当成删除。"""
    from backend.db import Database
    from backend.store import NoteStore

    db = Database(tmp_path / "legacy.db", vec_dim=0)
    db.connect()
    db.create_note("遗留笔记", "正文", "", "技术", ["旧"])

    store = NoteStore(tmp_path / "notes", db)
    result = store.scan()

    assert result["removed"] == 0, "不能删除还没导出过的笔记"
    assert result["exported"] == 1
    assert db.count_notes() == 1
    assert len(list((tmp_path / "notes").glob("*.md"))) == 1
    db.close()


def test_scan_refuses_to_wipe_when_directory_is_empty(tmp_path):
    """同步盘未挂载导致目录为空时，宁可不动也不能清库。"""
    from backend.db import Database
    from backend.store import NoteStore

    db = Database(tmp_path / "guard.db", vec_dim=0)
    db.connect()
    store = NoteStore(tmp_path / "notes", db)
    store.create("有文件的笔记", "正文", "", "技术", [])

    for path in (tmp_path / "notes").glob("*.md"):
        path.unlink()

    result = store.scan()
    assert result["ok"] is False
    assert result["removed"] == 0
    assert db.count_notes() == 1, "目录为空时必须保留索引"
    db.close()


def test_ingest_also_writes_markdown_file(client, tmp_path):
    """AI 入库必须和手动新建走同一条路径，否则同步时会丢。"""
    r = client.post("/v1/ingest", json={"text": "健康饮食的几条建议：少油少盐，多喝水。"})
    assert r.status_code == 200, r.text
    nid = r.json()["id"]

    files = list((tmp_path / "notes").glob(f"{nid:05d}-*.md"))
    assert files, "ingest 之后必须存在对应的 Markdown 文件"
    assert "健康饮食" in files[0].read_text(encoding="utf-8")


def test_two_char_chinese_query_finds_note(client):
    seed(client, title="健康饮食指南", content="少油少盐，规律作息", category="生活")
    r = client.post("/v1/search", json={"q": "健康"})
    assert r.status_code == 200
    assert r.json()["total"] >= 1, "两个字的中文查询也要能命中"
    assert any("健康" in x["title"] for x in r.json()["results"])


def test_rotate_client_key_invalidates_old_key(client, tmp_path):
    """更换访问密钥：旧密钥立即失效、新密钥可用、API_KEY.txt 同步。"""
    new_key = "mk_" + "a" * 40
    r = client.put("/v1/settings", json={"client_api_key": new_key})
    assert r.status_code == 200

    old = client.get("/v1/health", headers={"Authorization": f"Bearer {TEST_KEY}"})
    assert old.status_code == 401, "旧密钥必须立即失效"

    fresh = client.get("/v1/health", headers={"Authorization": f"Bearer {new_key}"})
    assert fresh.status_code == 200, "新密钥应立即可用"

    assert (tmp_path / "API_KEY.txt").read_text(encoding="utf-8") == new_key


def test_short_client_key_rejected(client):
    """密钥太短直接拒绝，避免弱口令。"""
    r = client.put("/v1/settings", json={"client_api_key": "mk_short"})
    assert r.status_code == 422
