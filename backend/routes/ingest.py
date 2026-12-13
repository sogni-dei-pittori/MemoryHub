"""AI ingest: raw text -> classified note, with agent tagging and dedupe.

Agents should pass `agent` so the note is tagged `agent:<name>`; in that case
the store looks for a near-duplicate first and updates it instead of creating a
second note.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool

from ..ai.classifier import RuleBasedClassifier
from ..auth import verify_api_key
from ..models import IngestRequest
from ..tags import parse_tags

router = APIRouter(prefix="/v1/ingest", tags=["ingest"])


@router.post("")
async def ingest(
    body: IngestRequest,
    request: Request,
    _: str = Depends(verify_api_key),
):
    app = request.app
    db = app.state.db

    # Give the model a hint about tags that already exist
    existing_tags: list[str] = []
    for note in db.list_notes(limit=200):
        for t in parse_tags(note.get("tags")):
            if t and t not in existing_tags:
                existing_tags.append(t)

    classifier = app.state.classifier
    llm_error = ""
    try:
        meta = await run_in_threadpool(classifier.classify, body.text, existing_tags)
    except Exception as e:  # noqa: BLE001 - never lose the user's text
        llm_error = f"{type(e).__name__}: {e}"
        print(f"[warn] LLM 分类失败，改用本地规则: {llm_error}")
        classifier = RuleBasedClassifier()
        meta = classifier.classify(body.text, existing_tags)

    # 必须走 store：文件和索引要在同一条路径上写入，
    # 否则这条笔记在磁盘上不存在，同步到网盘时会丢。
    # 查重与写入在同一把锁内完成，避免多个 agent 同时写入建出两张卡。
    result = await run_in_threadpool(
        app.state.store.ingest,
        content=body.text,
        title=body.title,
        summary=meta["summary"],
        category=body.category,
        tags=body.tags if body.tags is not None else meta["tags"],
        fallback_title=meta["title"],
        fallback_category=meta["category"],
        source="ai_ingest",
        agent=body.agent,
        dedupe=body.dedupe_enabled,
        threshold=body.threshold,
        on_duplicate=body.on_duplicate,
        merge=body.merge,
        dry_run=body.dry_run,
    )

    action = result["action"]
    note = result["note"] or {}

    if action in ("created", "updated") and app.state.embedder.enabled and note:
        try:
            vec = await run_in_threadpool(
                app.state.embedder.embed_one,
                f"{note.get('title', '')}\n{note.get('content', '')}"[:2000],
            )
            db.upsert_embedding(note["id"], vec)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 入库向量化失败: {type(e).__name__}: {e}")

    return {
        "id": note.get("id"),
        "title": note.get("title", ""),
        "summary": note.get("summary", ""),
        "category": note.get("category", ""),
        "tags": parse_tags(note.get("tags")),
        "created_at": note.get("created_at", ""),
        "updated_at": note.get("updated_at", ""),
        "classifier_used": getattr(classifier, "name", type(classifier).__name__),
        "llm_error": llm_error,
        # 多 agent 写入
        "action": action,                 # created | updated | skipped | preview
        "agent": body.agent,
        "dedupe": body.dedupe_enabled,
        "similarity": result["similarity"],
        "matched_note_id": result["matched_note_id"],
        "threshold": result["threshold"],
        "candidates": result["candidates"],
        "dry_run": body.dry_run,
    }
