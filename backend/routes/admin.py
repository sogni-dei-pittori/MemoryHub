"""Maintenance endpoints: backup, index repair, file sync, export."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from ..auth import verify_api_key

router = APIRouter(prefix="/v1/admin", tags=["admin"])


@router.post("/backup")
def backup(request: Request, _: str = Depends(verify_api_key)):
    db = request.app.state.db
    path = db.backup(prefix="manual")
    return {"ok": True, "path": str(path), "bytes": path.stat().st_size}


@router.post("/repair")
def repair(request: Request, _: str = Depends(verify_api_key)):
    return {"ok": True, **request.app.state.db.rebuild_fts()}


@router.post("/sync")
def sync_files(request: Request, _: str = Depends(verify_api_key)):
    """Import edits made to the Markdown files from another device/editor."""
    return {"ok": True, **request.app.state.store.scan()}


@router.post("/rebuild-index")
def rebuild_index(request: Request, _: str = Depends(verify_api_key)):
    """Drop the whole index and recreate it from the Markdown files."""
    return {"ok": True, **request.app.state.store.rebuild()}


@router.get("/export")
def export_notes(request: Request, _: str = Depends(verify_api_key)):
    data = request.app.state.store.export_zip()
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="memory-hub-notes.zip"'},
    )


@router.get("/stats")
def stats(request: Request, _: str = Depends(verify_api_key)):
    db = request.app.state.db
    notes = db.count_notes()
    fts = db.count_fts()
    return {
        "notes": notes,
        "fts_rows": fts,
        "fts_missing": max(0, notes - fts),
        "fts_ready": db.has_fts,
        "vectors": db.count_embeddings(),
        "vector_dim": db.vec_dim,
        "integrity": db.integrity_check(),
        "notes_dir": str(request.app.state.store.notes_dir),
    }
