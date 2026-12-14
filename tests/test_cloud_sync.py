"""云端同步：WebDAV 客户端 / 同步引擎 / API 端点。

远端用内存实现的假 WebDAV（httpx.MockTransport），不联网。
"""
from __future__ import annotations

import time
from urllib.parse import quote
from xml.sax.saxutils import escape

import httpx
import pytest


# --------------------------------------------------------------------- fake

class FakeWebDAV:
    """内存 WebDAV：支持 PROPFIND / GET / PUT / MKCOL。"""

    def __init__(self):
        # dirs: set of "a/b"；files: {"a/b/name.md": {"etag","content","mtime"}}
        self.dirs: set[str] = set()
        self.files: dict[str, dict] = {}
        self.reject_auth = False
        self._seq = 0

    def _etag(self) -> str:
        self._seq += 1
        return f"etag-{self._seq}"

    def put(self, key: str, content: bytes, mtime: float | None = None) -> None:
        self.files[key] = {
            "etag": self._etag(),
            "content": content,
            "mtime": mtime if mtime is not None else time.time(),
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.reject_auth:
            return httpx.Response(401)
        path = request.url.path
        assert path.startswith("/dav/")
        rel = path[len("/dav/"):]
        method = request.method.upper()

        if method == "PROPFIND":
            clean = rel.strip("/")
            if (clean and clean not in self.dirs
                    and not any(k.startswith(clean + "/") for k in self.files)):
                return httpx.Response(404)
            body = self._propfind(rel)
            return httpx.Response(207, text=body,
                                  headers={"Content-Type": "application/xml"})
        if method == "GET":
            f = self.files.get(rel)
            if not f:
                return httpx.Response(404)
            return httpx.Response(200, content=f["content"])
        if method == "PUT":
            self.put(rel, request.content)
            return httpx.Response(204)
        if method == "DELETE":
            if rel not in self.files:
                return httpx.Response(404)
            self.files.pop(rel)
            return httpx.Response(204)
        if method == "MKCOL":
            if rel.rstrip("/") in self.dirs:
                return httpx.Response(405)
            self.dirs.add(rel.rstrip("/"))
            return httpx.Response(201)
        return httpx.Response(405)

    def _propfind(self, rel: str) -> str:
        rel = rel.strip("/")
        rows = []
        if rel:
            rows.append(self._entry(rel, is_dir=True))
        prefix = f"{rel}/" if rel else ""
        for d in sorted(self.dirs):
            if d != rel and d.startswith(prefix) and "/" not in d[len(prefix):]:
                rows.append(self._entry(d, is_dir=True))
        for key, f in self.files.items():
            if key.startswith(prefix) and "/" not in key[len(prefix):]:
                rows.append(self._entry(key, is_dir=False, etag=f["etag"],
                                         size=len(f["content"]),
                                         mtime=f["mtime"]))
        return (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<d:multistatus xmlns:d="DAV:">' + "".join(rows) + "</d:multistatus>"
        )

    @staticmethod
    def _entry(name: str, is_dir: bool, etag: str = "", size: int = 0,
               mtime: float | None = None) -> str:
        href = "/dav/" + quote(name)
        if is_dir:
            return (
                f'<d:response><d:href>{href}/</d:href>'
                "<d:propstat><d:prop>"
                "<d:resourcetype><d:collection/></d:resourcetype>"
                "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
                "</d:response>"
            )
        import datetime as _dt
        mod = _dt.datetime.fromtimestamp(
            mtime or 0, _dt.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        return (
            f'<d:response><d:href>{href}</d:href>'
            "<d:propstat><d:prop>"
            f"<d:resourcetype/><d:getetag>&quot;{escape(etag)}&quot;</d:getetag>"
            f"<d:getcontentlength>{size}</d:getcontentlength>"
            f"<d:getlastmodified>{mod}</d:getlastmodified>"
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>"
            "</d:response>"
        )


@pytest.fixture()
def fake_dav():
    return FakeWebDAV()


def make_client(fake: FakeWebDAV, url="http://dav.test/dav/") -> "httpx.Client":
    return httpx.Client(transport=httpx.MockTransport(fake.handler),
                        base_url=url, auth=httpx.BasicAuth("u", "p"))


# ------------------------------------------------------------------- client

def test_client_list_get_put(fake_dav):
    fake_dav.put("notes/a.md", b"hello")
    fake_dav.dirs.add("notes")
    fake_dav.put("notes/中文 名.md", b"world")

    from backend.webdav import WebDAVClient

    with WebDAVClient("http://dav.test/dav/", "u", "p", client=make_client(fake_dav)) as c:
        files = c.list_files("notes")
        assert set(files) == {"a.md", "中文 名.md"}
        assert c.get("notes/a.md") == b"hello"
        c.put("notes/b.md", b"new")
        assert c.get("notes/b.md") == b"new"
        c.ensure_dir("notes/x/y")  # 逐级 MKCOL
        assert "notes/x/y" in fake_dav.dirs


def test_client_probe_rejects_bad_auth(fake_dav):
    from backend.webdav import WebDAVClient, WebDAVError

    fake_dav.reject_auth = True
    with WebDAVClient("http://dav.test/dav/", "u", "p", client=make_client(fake_dav)) as c:
        with pytest.raises(WebDAVError, match="认证失败"):
            c.probe()


def test_client_dir_exists_and_list_dirs(fake_dav):
    from backend.webdav import WebDAVClient

    fake_dav.dirs.update({"notes", "我的坚果云", "我的坚果云/memory-hub-notes"})
    with WebDAVClient("http://dav.test/dav/", "u", "p", client=make_client(fake_dav)) as c:
        assert c.dir_exists("notes") is True
        assert c.dir_exists("不存在的目录") is False
        assert c.list_dirs("") == ["notes", "我的坚果云"]
        assert c.list_dirs("我的坚果云") == ["memory-hub-notes"]


# ------------------------------------------------------------------- engine

def make_engine(tmp_path):
    from backend.sync_engine import SyncEngine

    notes = tmp_path / "notes"
    notes.mkdir()
    return SyncEngine(notes, tmp_path / "sync_state.json",
                      tmp_path / "backups" / "conflicts"), notes


def engine_client(fake_dav, tmp_path):
    from backend.webdav import WebDAVClient

    return WebDAVClient("http://dav.test/dav/", "u", "p", client=make_client(fake_dav))


def test_engine_uploads_local_new(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    (notes / "00001-a.md").write_bytes(b"local")
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["uploaded"] == 1
    assert fake_dav.files["notes/00001-a.md"]["content"] == b"local"
    # 快照有 etag：下轮无变化时全部跳过
    with engine_client(fake_dav, tmp_path) as c:
        r2 = engine.run(c, "notes")
    assert r2["uploaded"] == 0 and r2["skipped"] == 1


def test_engine_downloads_remote_new(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    fake_dav.dirs.add("notes")
    fake_dav.put("notes/00001-r.md", b"remote")
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["downloaded"] == 1
    assert (notes / "00001-r.md").read_bytes() == b"remote"


def test_engine_local_change_uploads(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    p = notes / "00001-a.md"
    p.write_bytes(b"v1")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    p.write_bytes(b"v2")
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["uploaded"] == 1
    assert fake_dav.files["notes/00001-a.md"]["content"] == b"v2"


def test_engine_remote_change_downloads(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    (notes / "00001-a.md").write_bytes(b"v1")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    fake_dav.put("notes/00001-a.md", b"v2")
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["downloaded"] == 1
    assert (notes / "00001-a.md").read_bytes() == b"v2"


def test_engine_conflict_backs_up_loser(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    p = notes / "00001-a.md"
    p.write_bytes(b"local-v1")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    # 两边都改：远端更新的 mtime 让远端获胜
    p.write_bytes(b"local-v2")
    fake_dav.put("notes/00001-a.md", b"remote-v2", mtime=time.time() + 100)
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["conflicts"] == 1
    assert p.read_bytes() == b"remote-v2"
    backups = list((tmp_path / "backups" / "conflicts").glob("*.md"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == b"local-v2"


def test_engine_remote_delete_propagates(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    p = notes / "00001-a.md"
    p.write_bytes(b"v1")
    other = notes / "00002-b.md"
    other.write_bytes(b"other")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    # 只删一篇（不是本地全部）：属于正常删除，照常传播
    fake_dav.files.pop("notes/00001-a.md")
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["deleted"] == 1
    assert r["uploaded"] == 0  # 单轮收敛：远端已删+本地未动，绝不能先传回去
    assert not p.exists()
    assert other.exists()


def test_engine_refuses_mass_remote_delete(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    for i in range(4):
        (notes / f"0000{i}-a.md").write_bytes(f"v{i}".encode())
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    # 远端一次性少 3 个（> 4/2）：删除被安全闸拦下
    for i in range(3):
        fake_dav.files.pop(f"notes/0000{i}-a.md")
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["deleted"] == 0
    assert any("删除保护" in e for e in r["errors"])
    assert len(list(notes.glob("*.md"))) == 4


def test_engine_single_note_remote_wipe_is_blocked(fake_dav, tmp_path):
    """本地只剩 1 篇时「超过一半」判断会失效（1 > 1 为假），全丢必须无条件刹车。"""
    engine, notes = make_engine(tmp_path)
    p = notes / "00001-only.md"
    p.write_bytes(b"only")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")

    fake_dav.files.clear()  # 网盘抖动：目录列表不完整

    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["deleted"] == 0
    assert p.exists(), "唯一一篇本地笔记不能被删"
    assert any("删除保护" in e for e in r["errors"])
    assert r["uploaded"] == 1, "拦截后应把本地这份补传回远端"
    assert "notes/00001-only.md" in fake_dav.files


def test_engine_remote_wipe_of_all_notes_is_blocked(fake_dav, tmp_path):
    """删除数等于本地总数时同样刹车，不能只对单篇生效。"""
    engine, notes = make_engine(tmp_path)
    for i in range(2):
        (notes / f"0000{i}-a.md").write_bytes(f"v{i}".encode())
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")

    fake_dav.files.clear()

    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["deleted"] == 0
    assert len(list(notes.glob("*.md"))) == 2
    assert any("删除保护" in e for e in r["errors"])


def test_engine_half_remote_delete_still_propagates(fake_dav, tmp_path):
    """恰好一半是正常删除，保护不能过度拦截。"""
    engine, notes = make_engine(tmp_path)
    for i in range(4):
        (notes / f"0000{i}-a.md").write_bytes(f"v{i}".encode())
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    for i in range(2):
        fake_dav.files.pop(f"notes/0000{i}-a.md")
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["deleted"] == 2
    assert len(list(notes.glob("*.md"))) == 2


def test_engine_protection_keeps_snapshot_consistent(fake_dav, tmp_path):
    """拦截一轮后，远端恢复时不能再删，也不能重复上传。"""
    engine, notes = make_engine(tmp_path)
    p = notes / "00001-only.md"
    p.write_bytes(b"only")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    fake_dav.files.clear()
    with engine_client(fake_dav, tmp_path) as c:
        first = engine.run(c, "notes")
    assert first["deleted"] == 0 and first["uploaded"] == 1

    with engine_client(fake_dav, tmp_path) as c:
        second = engine.run(c, "notes")
    assert second["deleted"] == 0
    assert second["uploaded"] == 0
    assert second["skipped"] == 1


def test_engine_local_delete_propagates_to_remote(fake_dav, tmp_path):
    """本地删笔记 → 远端也要删，且下轮不能复活。"""
    engine, notes = make_engine(tmp_path)
    p = notes / "00001-a.md"
    p.write_bytes(b"v1")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    assert "notes/00001-a.md" in fake_dav.files

    p.unlink()  # 本地删除
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["remote_deleted"] == 1
    assert "notes/00001-a.md" not in fake_dav.files

    # 再跑一轮：远端已删、快照已清，绝不能复活
    with engine_client(fake_dav, tmp_path) as c:
        r2 = engine.run(c, "notes")
    assert r2["downloaded"] == 0
    assert not p.exists()
    assert "notes/00001-a.md" not in fake_dav.files


def test_engine_remote_changed_while_local_deleted_downloads(fake_dav, tmp_path):
    """本地删了，但远端在删除期间又改出新版本 → 视为远端新内容，下载回来。"""
    engine, notes = make_engine(tmp_path)
    p = notes / "00001-a.md"
    p.write_bytes(b"v1")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")

    p.unlink()
    fake_dav.put("notes/00001-a.md", b"v2-remote")  # etag 变了
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["remote_deleted"] == 0
    assert r["downloaded"] == 1
    assert p.read_bytes() == b"v2-remote"


def test_engine_refuses_mass_local_delete(fake_dav, tmp_path):
    """本地一次性消失超一半（目录配错/误删目录）→ 不把删除扩散到远端。"""
    engine, notes = make_engine(tmp_path)
    for i in range(4):
        (notes / f"0000{i}-a.md").write_bytes(f"v{i}".encode())
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    for i in range(3):
        (notes / f"0000{i}-a.md").unlink()
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")
    assert r["remote_deleted"] == 0
    assert len(fake_dav.files) == 4  # 远端一个都没被删


# ---------------------------------------------------------------------- API

def test_settings_sync_roundtrip(client, tmp_path):
    r = client.put("/v1/settings", json={"sync": {
        "enabled": True, "url": "https://dav.jianguoyun.com/dav/",
        "username": "me@example.com", "password": "app-pass-123",
        "remote_dir": "memory-hub-notes", "interval": 15,
    }})
    assert r.status_code == 200
    body = r.json()
    assert body["sync"]["username"] == "me@example.com"
    assert body["sync"]["has_key"] is True
    assert "password" not in body["sync"]
    # 持久化到了 settings.json
    import json as _json
    stored = _json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert stored["sync"]["password"] == "app-pass-123"
    assert stored["sync"]["interval"] == 15


def test_sync_test_endpoint(client):
    # 空地址：直接校验失败，不发起请求
    r = client.post("/v1/sync/test", json={"url": "", "username": "", "password": ""})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert "地址" in body["message"]

    # 配置了账号密码但指向不存在的服务：连接错误被转成 ok=False，而不是 500
    r2 = client.post("/v1/sync/test", json={
        "url": "http://dav.invalid.test/dav/",
        "username": "u", "password": "p",
    })
    assert r2.status_code == 200
    assert r2.json()["ok"] is False


def test_sync_run_requires_url(client):
    r = client.post("/v1/sync/run")
    assert r.status_code == 200
    body = r.json()
    # 测试环境没配 URL -> 提示先配置
    assert body["ok"] is False
    assert "WebDAV" in body["message"]


def test_settings_sync_partial_update_keeps_other_fields(client):
    """只传 remote_dir 不能把 url / username / 密码 / 开关冲掉。"""
    r = client.put("/v1/settings", json={"sync": {
        "enabled": True, "url": "https://dav.jianguoyun.com/dav/",
        "username": "me@example.com", "password": "app-pass-123",
        "interval": 15,
    }})
    assert r.status_code == 200
    r2 = client.put("/v1/settings", json={"sync": {"remote_dir": "other-dir"}})
    assert r2.status_code == 200
    body = r2.json()["sync"]
    assert body["remote_dir"] == "other-dir"
    assert body["url"] == "https://dav.jianguoyun.com/dav"
    assert body["username"] == "me@example.com"
    assert body["enabled"] is True
    assert body["interval"] == 15
    assert body["has_key"] is True


def test_sync_test_honours_request_remote_dir(client, monkeypatch):
    """请求体里的 remote_dir 要优先于已保存配置：页面上可以边填边测。"""
    from backend.routes import cloud as cloud_route

    checked: list[str] = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def probe(self):
            return None

        def dir_exists(self, path):
            checked.append(path)
            return path == "new-dir"

    monkeypatch.setattr(cloud_route, "_client_of", lambda cfg, timeout=60.0: FakeClient())

    client.put("/v1/settings", json={"sync": {
        "url": "https://dav.example.com/dav/", "username": "u", "password": "p",
        "remote_dir": "saved-dir",
    }})

    r = client.post("/v1/sync/test", json={"remote_dir": "new-dir"})
    body = r.json()
    assert body["ok"] is True
    assert "new-dir" in body["message"] and "已存在" in body["message"]
    assert checked == ["new-dir"]

    # 不传 remote_dir 时回落到已保存的目录
    r2 = client.post("/v1/sync/test", json={})
    assert "saved-dir" in r2.json()["message"]
    assert checked == ["new-dir", "saved-dir"]


def test_sync_test_strips_leading_slash(client, monkeypatch):
    """手填 /notes/ 这种带斜杠的目录也要能对上。"""
    from backend.routes import cloud as cloud_route

    checked: list[str] = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def probe(self):
            return None

        def dir_exists(self, path):
            checked.append(path)
            return True

    monkeypatch.setattr(cloud_route, "_client_of", lambda cfg, timeout=60.0: FakeClient())
    client.put("/v1/settings", json={"sync": {
        "url": "https://dav.example.com/dav/", "username": "u", "password": "p",
    }})
    client.post("/v1/sync/test", json={"remote_dir": "/notes/"})
    assert checked == ["notes"]


def test_chinese_phrase_search_falls_back_to_bigrams(client):
    """「怎么检索记忆」这类无空格长查询应通过 2 字滑窗命中。"""
    client.post("/v1/notes", json={
        "title": "检索方案讨论",
        "content": "今天开会讨论了记忆库的检索方案，先做关键词再做向量",
    })
    r = client.post("/v1/search", json={"q": "怎么检索记忆", "top_k": 5})
    assert r.status_code == 200
    titles = [x["title"] for x in r.json()["results"]]
    assert any("检索" in t for t in titles)


def test_search_circuit_breaker_skips_vector_after_failures(client, app):
    """向量模型连续失败后进入熔断，不再为每次搜索付出失败调用的延迟。"""
    class BadEmbedder:
        enabled = True
        name = "bad"
        model = "x"
        calls = 0

        def embed_one(self, text):
            BadEmbedder.calls += 1
            raise RuntimeError("api down")

    app.state.embedder = BadEmbedder()
    app.state.embed_failures = 0
    app.state.embed_breaker_until = 0.0

    for _ in range(3):
        r = client.post("/v1/search", json={"q": "你好", "top_k": 3})
        assert r.status_code == 200
        body = r.json()
        assert body["mode"] == "keyword"
        assert body["degraded_reason"]

    # 两次失败触发熔断，第三次搜索不再调用 embed_one
    assert BadEmbedder.calls == 2



# ------------------------------------------------------- 可靠性：预览 / 备份 / 状态

def test_engine_dry_run_changes_nothing(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    (notes / "00001-local.md").write_bytes(b"local-only")
    fake_dav.dirs.add("notes")
    fake_dav.put("notes/00002-remote.md", b"remote-only")

    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes", dry_run=True)

    assert r["dry_run"] is True
    assert r["uploaded"] == 1 and r["downloaded"] == 1
    assert {p["action"] for p in r["planned"]} == {"upload", "download"}
    # 远端没有被写入，本地没有多出文件，快照没有落盘
    assert "notes/00001-local.md" not in fake_dav.files
    assert not (notes / "00002-remote.md").exists()
    assert not engine.state_file.exists()
    assert (notes / "00001-local.md").read_bytes() == b"local-only"


def test_engine_backs_up_before_remote_delete(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    path = notes / "00001-a.md"
    path.write_bytes(b"keep-me")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")
    assert "notes/00001-a.md" in fake_dav.files

    path.unlink()  # 本地删除 → 应传播到远端，但删前要留档
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")

    assert r["remote_deleted"] == 1
    assert "notes/00001-a.md" not in fake_dav.files
    backups = list((tmp_path / "backups" / "sync-deletions").glob("*00001-a.md"))
    assert backups and backups[0].read_bytes() == b"keep-me"


def test_engine_backs_up_before_local_delete(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    fake_dav.dirs.add("notes")
    fake_dav.put("notes/00001-r.md", b"remote-content")
    fake_dav.put("notes/00002-keep.md", b"keep")
    with engine_client(fake_dav, tmp_path) as c:
        engine.run(c, "notes")          # 建立快照
    assert (notes / "00001-r.md").exists()

    # 另一台设备删了一篇；还剩一篇，不会触发「删空」保护
    fake_dav.files.pop("notes/00001-r.md")
    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")

    assert r["deleted"] == 1
    assert not (notes / "00001-r.md").exists()
    assert (notes / "00002-keep.md").exists()
    backups = list((tmp_path / "backups" / "sync-deletions").glob("*00001-r.md"))
    assert backups and backups[0].read_bytes() == b"remote-content"


def test_engine_corrupt_state_is_reported_not_silent(fake_dav, tmp_path):
    engine, notes = make_engine(tmp_path)
    (notes / "00001-a.md").write_bytes(b"local")
    engine.state_file.write_text("{not json", encoding="utf-8")

    with engine_client(fake_dav, tmp_path) as c:
        r = engine.run(c, "notes")

    assert r["warnings"] and "快照损坏" in r["warnings"][0]
    assert list(tmp_path.glob("sync_state.corrupt-*.json")), "损坏的快照应改名留档，不能直接覆盖"
    assert r["uploaded"] == 1          # 重建基线后照常上传
    assert r["ok"] is True


def test_sync_preview_endpoint_does_not_upload(client, fake_dav, monkeypatch):
    from backend.routes import cloud as cloud_route
    from backend.webdav import WebDAVClient

    client.put("/v1/settings", json={"sync": {
        "enabled": True, "url": "http://dav.test/dav/", "username": "u",
        "password": "p", "remote_dir": "notes", "interval": 15,
    }})
    client.post("/v1/notes", json={"title": "预览用", "content": "只预览不落盘"})

    monkeypatch.setattr(
        cloud_route, "_client_of",
        lambda cfg, timeout=60.0: WebDAVClient(
            "http://dav.test/dav/", "u", "p", client=make_client(fake_dav)))

    r = client.post("/v1/sync/preview")
    body = r.json()
    assert body["ok"] is True and body["dry_run"] is True
    assert body["summary"]["upload"] == 1
    assert body["planned"][0]["action"] == "upload"
    assert fake_dav.files == {}        # 预览不写远端


def test_instance_lock_blocks_second_process(tmp_path):
    import pathlib
    import subprocess
    import sys

    from backend.instance_lock import InstanceLock

    repo_root = pathlib.Path(__file__).resolve().parents[1]
    lock_path = tmp_path / ".instance.lock"
    code = ("import sys; from backend.instance_lock import InstanceLock; "
            f"sys.exit(0 if InstanceLock(r'{lock_path}').acquire() else 3)")

    holder = InstanceLock(lock_path)
    assert holder.acquire() is True
    second = subprocess.run([sys.executable, "-c", code], cwd=repo_root,
                            capture_output=True, text=True)
    assert second.returncode == 3, second.stderr

    holder.release()
    third = subprocess.run([sys.executable, "-c", code], cwd=repo_root,
                           capture_output=True, text=True)
    assert third.returncode == 0, third.stderr
