"""Hot Duel Lineups (「热门斗技阵容」 Top-10 Winrate) REST endpoints."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.routers.settings import require_admin
from backend.services.hot_lineups import hot_lineup_sync_manager, list_hot_lineups

router = APIRouter(tags=["hot-lineups"])


class HotLineupSyncReq(BaseModel):
    port: Optional[int] = None
    top_k: int = 10


@router.get("/api/hot-lineups")
def api_list_hot_lineups(limit: int = 10, db: Session = Depends(get_db)):
    data = list_hot_lineups(db, sort_mode="winrate", limit=max(1, min(20, limit)))
    return {**data, "sync": hot_lineup_sync_manager.get_status()}


@router.post("/api/hot-lineups/sync")
def api_sync_hot_lineups(
    req: Optional[HotLineupSyncReq] = None,
    _admin: bool = Depends(require_admin),
):
    port = req.port if req else None
    top_k = req.top_k if req else 10
    return hot_lineup_sync_manager.start_sync(port=port, top_k=top_k)


@router.get("/api/hot-lineups/status")
def api_hot_lineups_status():
    return hot_lineup_sync_manager.get_status()
