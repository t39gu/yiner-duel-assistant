"""Model Arena ("模型赛马"), version registry, and rollback endpoints (P4 & P6)."""
from __future__ import annotations

import json
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.db.models import Match, ModelVersion, to_local_iso
from backend.services.model_arena import (
    describe_data_tier,
    rollback_model_version,
    run_model_arena,
)

router = APIRouter(tags=["models"])


class TrainReq(BaseModel):
    season: Optional[str] = None
    force_all_candidates: bool = False


@router.get("/api/models")
def list_models(db: Session = Depends(get_db)):
    n_val = (
        db.query(Match)
        .filter(Match.source != "live_screen", Match.result.in_(["ally_win", "enemy_win"]))
        .count()
    )
    tier = describe_data_tier(n_val)
    rows = db.query(ModelVersion).order_by(ModelVersion.trained_at.desc()).limit(30).all()
    items = []
    for r in rows:
        try:
            metrics = json.loads(r.metrics_json)
        except Exception:
            metrics = {}
        items.append(
            {
                "id": r.id,
                "trained_at": to_local_iso(r.trained_at),
                "window": r.window,
                "model_type": r.model_type,
                "n_val": r.n_val,
                "n_seq": r.n_seq,
                "status": r.status,
                "metrics": metrics,
            }
        )
    champion = next((x for x in items if x["status"] == "champion"), None)
    return {
        "n_val_current": n_val,
        "tier": tier,
        "champion": champion,
        "versions": items,
    }


@router.post("/api/models/train")
def train_and_race(req: TrainReq, db: Session = Depends(get_db)):
    res = run_model_arena(db=db, season=req.season, force_all_candidates=req.force_all_candidates)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("reason", "训练失败"))
    return res


@router.post("/api/models/{version_id}/rollback")
def api_rollback(version_id: str, db: Session = Depends(get_db)):
    res = rollback_model_version(db=db, version_id=version_id)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error", "回滚失败"))
    return res
