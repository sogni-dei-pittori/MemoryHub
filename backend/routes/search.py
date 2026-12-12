"""Hybrid search: FTS5 + vector, fused with Reciprocal Rank Fusion."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Request

from ..auth import verify_api_key
from ..models import SearchRequest
from ..tags import parse_tags

router = APIRouter(prefix="/v1/search", tags=["search"])

# 向量熔断：连续失败后暂停向量调用，避免每次搜索都白白等一次注定失败的请求
_EMBED_FAIL_LIMIT = 2
_EMBED_BREAK_SECONDS = 300.0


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
    degraded_reason = ""
    if app.state.embedder.enabled:
        breaker_until = getattr(app.state, "embed_breaker_until", 0.0)
        if time.time() < breaker_until:
            degraded_reason = "向量模型连续失败，已临时降级为关键词检索"
        else:
            try:
                vec = app.state.embedder.embed_one(body.q)
                vec_hits = db.vec_search(vec, limit=pool)
                vector_used = bool(vec_hits)
                app.state.embed_failures = 0
            except Exception as e:  # noqa: BLE001 - degrade to keyword search
                print(f"[warn] 向量检索失败，退回关键词: {type(e).__name__}: {e}")
                failures = getattr(app.state, "embed_failures", 0) + 1
                app.state.embed_failures = failures
                if failures >= _EMBED_FAIL_LIMIT:
                    app.state.embed_breaker_until = time.time() + _EMBED_BREAK_SECONDS
                    app.state.embed_failures = 0
                    print(f"[warn] 向量模型连续失败 {failures} 次，熔断 {int(_EMBED_BREAK_SECONDS)} 秒")
                degraded_reason = f"向量模型暂不可用，本次使用关键词检索：{type(e).__name__}"

    fused = _rrf_fuse(fts_hits, vec_hits)
    ranked = sorted(fused.items(), key=lambda x: -x[1])

    # Filter inside SQL so the candidate order is preserved
    allowed = db.get_notes_by_ids([nid for nid, _ in ranked], category=body.category, tag=body.tag)
    matched = [(nid, score) for nid, score in ranked if nid in allowed]

    page = matched[: body.top_k]
    results = []
    for nid, score in page:
        note = allowed[nid]
        results.append({
            "id": note["id"],
            "title": note["title"],
            "summary": note["summary"],
            "category": note["category"],
            "tags": parse_tags(note.get("tags")),
            "score": round(score, 5),
            "created_at": note["created_at"],
        })

    return {
        "results": results,
        "total": len(matched),
        "returned": len(results),
        "mode": "hybrid" if vector_used else "keyword",
        "degraded_reason": degraded_reason,
    }
