"""Maintenance endpoints: consistent backup and index self-repair."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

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
    }
