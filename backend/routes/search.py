"""Hybrid search: FTS5 + vector, fused with Reciprocal Rank Fusion."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request

from ..auth import verify_api_key
from ..models import SearchRequest

router = APIRouter(prefix="/v1/search", tags=["search"])


def _rrf_fuse(*hit_lists: list[tuple[int, float]], k: int = 60) -> dict[int, float]:
    scores: dict[int, float] = {}
    for hits in hit_lists:
        for rank, (nid, _) in enumerate(hits):
            scores[nid] = scores.get(nid, 0.0) + 1.0 / (k + rank + 1)
    return scores


@router.post("")
def search(
    body: SearchRequest,
    request: Request,
    _: str = Depends(verify_api_key),
):
    app = request.app
    db = app.state.db

    # Pull a wider candidate pool than requested so category/tag filters
    # cannot empty the page after truncation.
    pool = max(body.top_k * 6, 60)
    fts_hits = db.fts_search(body.q, limit=pool)

    vec_hits: list[tuple[int, float]] = []
    vector_used = False
    if app.state.embedder.enabled:
        try:
            vec = app.state.embedder.embed_one(body.q)
            vec_hits = db.vec_search(vec, limit=pool)
            vector_used = bool(vec_hits)
        except Exception as e:  # noqa: BLE001 - degrade to keyword search
            print(f"[warn] 向量检索失败，退回关键词: {type(e).__name__}: {e}")

    fused = _rrf_fuse(fts_hits, vec_hits)
    ranked = sorted(fused.items(), key=lambda x: -x[1])

    # Filter inside SQL so the candidate order is preserved
    allowed = db.get_notes_by_ids([nid for nid, _ in ranked], category=body.category, tag=body.tag)
    matched = [(nid, score) for nid, score in ranked if nid in allowed]

    page = matched[: body.top_k]
    results = []
    for nid, score in page:
        note = allowed[nid]
        tags = note.get("tags")
        try:
            tags = json.loads(tags) if isinstance(tags, str) else tags
        except (json.JSONDecodeError, TypeError):
            tags = []
        results.append({
            "id": note["id"],
            "title": note["title"],
            "summary": note["summary"],
            "category": note["category"],
            "tags": tags,
            "score": round(score, 5),
            "created_at": note["created_at"],
        })

    return {
        "results": results,
        "total": len(matched),
        "returned": len(results),
        "mode": "hybrid" if vector_used else "keyword",
    }
