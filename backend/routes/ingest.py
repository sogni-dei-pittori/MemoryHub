"""AI ingest: raw text -> classified note."""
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
    note = await run_in_threadpool(
        app.state.store.create,
        title=body.title or meta["title"],
        content=body.text,
        summary=meta["summary"],
        category=body.category or meta["category"],
        tags=body.tags if body.tags is not None else meta["tags"],
        source="ai_ingest",
    )

    if app.state.embedder.enabled:
        try:
            vec = await run_in_threadpool(
                app.state.embedder.embed_one, f"{note['title']}\n{body.text}"[:2000]
            )
            db.upsert_embedding(note["id"], vec)
        except Exception as e:  # noqa: BLE001
            print(f"[warn] 入库向量化失败: {type(e).__name__}: {e}")

    return {
        "id": note["id"],
        "title": note["title"],
        "summary": note["summary"],
        "category": note["category"],
        "tags": meta["tags"],
        "created_at": note["created_at"],
        "classifier_used": getattr(classifier, "name", type(classifier).__name__),
        "llm_error": llm_error,
    }
