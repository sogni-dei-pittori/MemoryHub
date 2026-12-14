"""多 agent 写入：agent 标签 + 相似度查重 + 命中后更新原笔记。"""
from __future__ import annotations


def total(client) -> int:
    return int(client.get("/v1/notes").headers["X-Total-Count"])


def write(client, text, **extra):
    body = {"text": text, **extra}
    r = client.post("/v1/ingest", json=body)
    assert r.status_code == 200, r.text
    return r.json()


NOTE_A = "健康饮食的几条建议：少油少盐，多喝水。"
NOTE_A_MORE = "健康饮食的几条建议：少油少盐，多喝水，规律作息。"


def test_agent_is_tagged(client):
    data = write(client, NOTE_A, agent="Claude Code")
    assert data["action"] == "created"
    assert "agent:claude-code" in data["tags"]

    note = client.get(f"/v1/notes/{data['id']}").json()
    assert "agent:claude-code" in note["tags"]
    assert note["source"] == "agent:claude-code"


def test_near_duplicate_updates_existing_note(client):
    first = write(client, NOTE_A, agent="agent-a")
    second = write(client, NOTE_A_MORE, agent="agent-b")

    assert second["action"] == "updated"
    assert second["id"] == first["id"], "高度相似时必须在原笔记上更新，不能新建"
    assert second["matched_note_id"] == first["id"]
    assert second["similarity"] >= 0.85
    assert total(client) == 1

    note = client.get(f"/v1/notes/{first['id']}").json()
    assert NOTE_A_MORE in note["content"]
    assert "更新" in note["content"], "追加模式应留下带时间戳的更新段落"
    assert {"agent:agent-a", "agent:agent-b"} <= set(note["tags"]), "每个写过这张卡的 agent 都要留名"


def test_replace_merge_overwrites_body(client):
    first = write(client, NOTE_A, agent="agent-a")
    second = write(client, NOTE_A_MORE, agent="agent-b", merge="replace")

    assert second["action"] == "updated"
    note = client.get(f"/v1/notes/{first['id']}").json()
    assert note["content"].strip() == NOTE_A_MORE
    assert "agent:agent-b" in note["tags"]


def test_dry_run_previews_without_writing(client):
    first = write(client, NOTE_A, agent="agent-a")
    data = write(client, NOTE_A_MORE, agent="agent-b", dry_run=True)

    assert data["action"] == "preview"
    assert data["matched_note_id"] == first["id"]
    assert data["candidates"][0]["id"] == first["id"]
    assert total(client) == 1
    note = client.get(f"/v1/notes/{first['id']}").json()
    assert "agent:agent-b" not in note["tags"], "dry_run 不能落盘"


def test_dry_run_without_match_does_not_create(client):
    """没有命中重复时，dry_run 也必须是纯预演。"""
    write(client, NOTE_A, agent="agent-a")
    data = write(client, "FastAPI 部署笔记：用 uvicorn 起服务，反向代理交给 nginx。",
                 agent="agent-b", dry_run=True)

    assert data["action"] == "preview"
    assert data["matched_note_id"] is None
    assert data["id"] is None
    assert total(client) == 1


def test_skip_policy_keeps_original(client):
    first = write(client, NOTE_A, agent="agent-a")
    data = write(client, NOTE_A_MORE, agent="agent-b", on_duplicate="skip")

    assert data["action"] == "skipped"
    assert data["id"] == first["id"]
    assert total(client) == 1
    note = client.get(f"/v1/notes/{first['id']}").json()
    assert note["content"].strip() == NOTE_A


def test_create_policy_forces_new_note(client):
    first = write(client, NOTE_A, agent="agent-a")
    data = write(client, NOTE_A_MORE, agent="agent-b", on_duplicate="create")

    assert data["action"] == "created"
    assert data["id"] != first["id"]
    assert total(client) == 2


def test_threshold_is_respected(client):
    first = write(client, NOTE_A, agent="agent-a")

    # 0.9 左右的相似度：默认 0.85 会更新，0.99 必须新建
    updated = write(client, NOTE_A_MORE, agent="agent-b")
    assert updated["action"] == "updated"
    assert updated["id"] == first["id"]

    created = write(client, NOTE_A_MORE, agent="agent-b", threshold=0.99)
    assert created["action"] == "created"
    assert total(client) == 2


def test_unrelated_text_creates_new_note(client):
    write(client, NOTE_A, agent="agent-a")
    data = write(client, "FastAPI 部署笔记：用 uvicorn 起服务，反向代理交给 nginx。", agent="agent-b")
    assert data["action"] == "created"
    assert total(client) == 2


def test_without_agent_behaviour_is_unchanged(client):
    """旧调用（不带 agent、不带 dedupe）不能被查重逻辑改变。"""
    first = write(client, NOTE_A)
    second = write(client, NOTE_A)

    assert first["action"] == "created" and second["action"] == "created"
    assert first["id"] != second["id"]
    assert total(client) == 2
    assert not any(t.startswith("agent:") for t in second["tags"])
