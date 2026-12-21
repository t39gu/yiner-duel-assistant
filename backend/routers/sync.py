"""MuMu ADB connection, NetEase Dashen sync, and manual import endpoints (P2)."""
from __future__ import annotations

from typing import Any, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.db.models import SyncRun, to_local_iso
from backend.services.adb_client import MuMuADBClient, clear_raw_dumps
from backend.services.avatar_sync import avatar_sync_manager
from backend.services.dashen_sync import sync_manager
from backend.services.importer import (
    generate_practice_sample_matches,
    import_matches_json,
    import_matches_text,
)
from backend.services.settings_service import get_setting, set_setting
from backend.services.stats_engine import recompute_stats_daily

router = APIRouter(tags=["sync"])


class AdbConnectReq(BaseModel):
    port: int = 16384


class SyncStartReq(BaseModel):
    mode: str = "leaderboard"  # leaderboard | personal
    port: Optional[int] = None
    top_n: int = 50  # 50 | 100 | 200 | 500
    max_pages: Optional[int] = None
    days_window: int = 7  # 1 | 3 | 7 | 14
    auto_train: bool = True
    matches_per_player: int = 30


class AvatarSyncReq(BaseModel):
    port: Optional[int] = None
    mode: str = "full"  # full | incremental
    max_pages: Optional[int] = None
    overwrite: bool = False


class RiskAckReq(BaseModel):
    acknowledged: bool = True


class ManualJsonImportReq(BaseModel):
    matches: list[dict[str, Any]]


class ManualTextImportReq(BaseModel):
    text: str
    season: str = "2026-S4"
    server: str = "手动粘贴"


class DemoGenerateReq(BaseModel):
    count: int = 160


@router.get("/api/sync/adb/status")
def adb_status(port: Optional[int] = None, db: Session = Depends(get_db)):
    target_port = int(port or get_setting(db, "adb_port", 16384))
    client = MuMuADBClient(default_port=target_port)
    return client.detect_dashen_login_status()


@router.post("/api/sync/adb/connect")
def adb_connect(req: AdbConnectReq, db: Session = Depends(get_db)):
    set_setting(db, "adb_port", int(req.port))
    client = MuMuADBClient(default_port=int(req.port))
    ok, msg = client.connect(int(req.port))
    status = client.detect_dashen_login_status()
    return {"connected": ok, "connect_message": msg, "status": status}


@router.get("/api/sync/status")
def get_sync_status(db: Session = Depends(get_db)):
    return sync_manager.get_status(db)


@router.post("/api/sync/risk-ack")
def ack_risk(req: RiskAckReq, db: Session = Depends(get_db)):
    set_setting(db, "sync_risk_acknowledged", bool(req.acknowledged))
    return sync_manager.get_status(db)


@router.post("/api/sync/start")
def start_sync(req: SyncStartReq, db: Session = Depends(get_db)):
    top_n = max(1, min(req.top_n, 1000))
    if top_n >= 50:
        set_setting(db, "sync_top_n", top_n)
    res = sync_manager.start_sync(
        mode=req.mode,
        port=req.port,
        max_pages=req.max_pages,
        top_n=top_n,
        days_window=max(1, min(req.days_window, 90)),
        auto_train=req.auto_train,
        matches_per_player=max(1, min(req.matches_per_player, 20)),
    )
    if not res.get("started"):
        raise HTTPException(status_code=409, detail=res.get("reason", "无法启动同步"))
    return res


@router.get("/api/sync/avatars/status")
def get_avatar_sync_status():
    return avatar_sync_manager.get_status()


@router.post("/api/sync/avatars/start")
def start_avatar_sync(req: AvatarSyncReq):
    res = avatar_sync_manager.start_avatar_sync(
        port=req.port,
        mode=req.mode,
        max_pages=req.max_pages,
        overwrite=req.overwrite,
    )
    if not res.get("started"):
        raise HTTPException(status_code=409, detail=res.get("reason", "无法启动头像抓取"))
    return res


@router.post("/api/sync/avatars/stop")
def stop_avatar_sync():
    avatar_sync_manager.request_stop()
    return avatar_sync_manager.get_status()


@router.post("/api/sync/pause")
def pause_sync(db: Session = Depends(get_db)):
    set_setting(db, "sync_paused", True)
    sync_manager.request_pause()
    return sync_manager.get_status(db)


@router.post("/api/sync/resume")
def resume_sync(db: Session = Depends(get_db)):
    set_setting(db, "sync_paused", False)
    return sync_manager.get_status(db)


@router.post("/api/sync/clear-circuit-breaker")
def clear_cb(db: Session = Depends(get_db)):
    sync_manager.clear_circuit_breaker()
    return sync_manager.get_status(db)


@router.get("/api/sync/runs")
def list_sync_runs(limit: int = 30, db: Session = Depends(get_db)):
    rows = db.query(SyncRun).order_by(SyncRun.started_at.desc()).limit(limit).all()
    return [
        {
            "id": r.id,
            "started_at": to_local_iso(r.started_at),
            "finished_at": to_local_iso(r.finished_at),
            "status": r.status,
            "mode": r.mode,
            "actions": r.actions,
            "new_matches": r.new_matches,
            "error_summary": r.error_summary,
            "cursor_json": r.cursor_json,
        }
        for r in rows
    ]


@router.post("/api/sync/clear-dumps")
def api_clear_dumps():
    deleted = clear_raw_dumps()
    return {"deleted_files": deleted}


@router.post("/api/import/json")
def api_import_json(req: ManualJsonImportReq, db: Session = Depends(get_db)):
    res = import_matches_json(db, req.matches, source="manual_import")
    stats = recompute_stats_daily(db)
    return {**res, "stats": stats}


@router.post("/api/import/text")
def api_import_text(req: ManualTextImportReq, db: Session = Depends(get_db)):
    res = import_matches_text(db, req.text, season=req.season, server=req.server)
    stats = recompute_stats_daily(db)
    return {**res, "stats": stats}


@router.post("/api/import/demo")
def api_import_demo(req: DemoGenerateReq, db: Session = Depends(get_db)):
    res = generate_practice_sample_matches(db, count=max(30, min(req.count, 1200)))
    stats = recompute_stats_daily(db)
    return {**res, "stats": stats}
