"""AI ingest: raw text -> classified note."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request

from ..ai.classifier import RuleBasedClassifier
from ..auth import verify_api_key
from ..models import IngestRequest

router = APIRouter(prefix="/v1/ingest", tags=["ingest"])


@router.post("")
def ingest(
    body: IngestRequest,
    request: Request,
    _: str = Depends(verify_api_key),
):
    app = request.app
    db = app.state.db

    # Give the model a hint about tags that already exist
    existing_tags: list[str] = []
    for note in db.list_notes(limit=200):
        raw = note.get("tags") or "[]"
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            parsed = []
        for t in parsed or []:
            if t and t not in existing_tags:
                existing_tags.append(t)

    classifier = app.state.classifier
    llm_error = ""
    try:
        meta = classifier.classify(body.text, existing_tags)
    except Exception as e:  # noqa: BLE001 - never lose the user's text
        llm_error = f"{type(e).__name__}: {e}"
        print(f"[warn] LLM 分类失败，改用本地规则: {llm_error}")
        classifier = RuleBasedClassifier()
        meta = classifier.classify(body.text, existing_tags)

    note = db.create_note(
        title=body.title or meta["title"],
        content=body.text,
        summary=meta["summary"],
        category=body.category or meta["category"],
        tags=body.tags if body.tags is not None else meta["tags"],
        source="ai_ingest",
    )

    if app.state.embedder.enabled:
        try:
            vec = app.state.embedder.embed_one(f"{note['title']}\n{body.text}"[:2000])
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
