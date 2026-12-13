"""Notes CRUD routes."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from ..auth import verify_api_key
from ..models import NoteCreate, NoteUpdate
from ..tags import parse_tags

router = APIRouter(prefix="/v1/notes", tags=["notes"])

# Keep strong references so fire-and-forget tasks are never garbage collected
# before they finish.
_PENDING: set[asyncio.Task] = set()


def spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)


async def _background_embed(app, note_id: int, text: str) -> None:
    def _do():
        try:
            vec = app.state.embedder.embed_one(text[:2000])
            app.state.db.upsert_embedding(note_id, vec)
        except Exception as e:  # noqa: BLE001 - embedding is best effort
            print(f"[warn] 后台向量化失败: {type(e).__name__}: {e}")

    await run_in_threadpool(_do)


@router.get("")
def list_notes(
    request: Request,
    response: Response,
    category: str | None = None,
    tag: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _: str = Depends(verify_api_key),
):
    db = request.app.state.db
    rows = db.list_notes(category=category, tag=tag, limit=limit, offset=offset)
    # Same filters as the page, otherwise the client cannot tell when to stop
    response.headers["X-Total-Count"] = str(db.count_notes(category=category, tag=tag))
    return [{**r, "tags": parse_tags(r.get("tags"))} for r in rows]


@router.post("")
async def create_note(
    body: NoteCreate,
    request: Request,
    _: str = Depends(verify_api_key),
):
    app = request.app
    # SQLite 是阻塞调用，放到线程池里，别卡住事件循环
    note = await run_in_threadpool(
        app.state.store.create,
        title=body.title,
        content=body.content,
        summary=body.summary,
        category=body.category,
        tags=body.tags,
        source=body.source,
    )
    if app.state.embedder.enabled:
        spawn(_background_embed(app, note["id"], f"{body.title}\n{body.content}"))
    return {**note, "tags": parse_tags(note.get("tags"))}


@router.get("/{note_id}")
def get_note(
    note_id: int,
    request: Request,
    _: str = Depends(verify_api_key),
):
    note = request.app.state.db.get_note(note_id)
    if not note:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return {**note, "tags": parse_tags(note.get("tags"))}


@router.put("/{note_id}")
async def update_note(
    note_id: int,
    body: NoteUpdate,
    request: Request,
    _: str = Depends(verify_api_key),
):
    app = request.app
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    note = await run_in_threadpool(app.state.store.update, note_id, **fields)
    if not note:
        raise HTTPException(status_code=404, detail="笔记不存在")
    if app.state.embedder.enabled and ("content" in fields or "title" in fields):
        spawn(_background_embed(app, note_id, f"{note['title']}\n{note['content']}"))
    return {**note, "tags": parse_tags(note.get("tags"))}


@router.delete("/{note_id}")
async def delete_note(
    note_id: int,
    request: Request,
    _: str = Depends(verify_api_key),
):
    try:
        ok = await run_in_threadpool(request.app.state.store.delete, note_id)
    except OSError as e:
        # 文件删不掉时索引必须保留，否则下次 scan 会让笔记复活
        raise HTTPException(status_code=500, detail=f"删除失败：{e}")
    if not ok:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return {"deleted": note_id}
