"""Release Bundle Export (Admin) & One-Click Safe-Merge Update (Client) REST endpoints."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.services.bundle_updater import (
    apply_bundle_zip_bytes,
    apply_remote_update,
    check_remote_update,
    export_release_bundle,
    get_local_update_status,
)

router = APIRouter(tags=["updates"])


class ExportBundleReq(BaseModel):
    github_repo: Optional[str] = None
    include_icons: bool = True
    release_notes: str = ""


class UpdateSourceReq(BaseModel):
    manifest_url: Optional[str] = None


@router.get("/api/updates/status")
def api_update_status(db: Session = Depends(get_db)):
    return get_local_update_status(db)


@router.post("/api/updates/check")
def api_check_update(req: Optional[UpdateSourceReq] = None, db: Session = Depends(get_db)):
    return check_remote_update(db, manifest_url_override=req.manifest_url if req else None)


@router.post("/api/updates/apply")
def api_apply_remote_update(req: Optional[UpdateSourceReq] = None, db: Session = Depends(get_db)):
    try:
        res = apply_remote_update(db, manifest_url_override=req.manifest_url if req else None)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "更新失败"))
    return res


@router.post("/api/updates/import-zip")
async def api_import_bundle_zip(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Offline safe-merge import for a `.zip` release bundle received directly (e.g. via WeChat/QQ)."""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传的更新包为空")
    try:
        return apply_bundle_zip_bytes(db, raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"导入更新包失败：{exc}")


@router.post("/api/updates/export")
def api_export_bundle(req: Optional[ExportBundleReq] = None, db: Session = Depends(get_db)):
    """Admin action: export portable cross-platform release bundle + manifest.json to `data/releases/`."""
    try:
        return export_release_bundle(
            db,
            github_repo=req.github_repo if req else None,
            include_icons=req.include_icons if req else True,
            release_notes=req.release_notes if req else "",
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"导出更新包失败：{exc}")
