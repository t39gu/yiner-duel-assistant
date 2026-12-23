"""Matches history, Battle Search (`战报搜索`), Draft Map (`对局导图`), and Stats endpoints."""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.db.models import Match
from backend.services.stats_engine import (
    build_draft_map_tree,
    get_shikigami_leaderboard_stats,
    recompute_stats_daily,
    search_battles,
)

router = APIRouter(tags=["matches"])


@router.get("/api/matches")
def api_search_matches(
    ally: Optional[str] = Query(default=None, description="Comma-separated ally shikigami IDs"),
    enemy: Optional[str] = Query(default=None, description="Comma-separated enemy shikigami IDs"),
    ban: Optional[str] = None,
    rank: Optional[str] = None,
    server: Optional[str] = None,
    result: Optional[str] = None,
    source: Optional[str] = None,
    player_id: Optional[str] = Query(default=None, description="Filter by player ID/name on either side"),
    date_preset: Optional[str] = Query(default=None, description="1d | 3d | 7d | before_7d"),
    start_date: Optional[str] = Query(default=None, description="Start date YYYY-MM-DD (local timezone, inclusive)"),
    end_date: Optional[str] = Query(default=None, description="End date YYYY-MM-DD (local timezone, inclusive)"),
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    ally_list = [x.strip() for x in ally.split(",") if x.strip()] if ally else None
    enemy_list = [x.strip() for x in enemy.split(",") if x.strip()] if enemy else None
    return search_battles(
        db=db,
        ally_contains=ally_list,
        enemy_contains=enemy_list,
        ban_query=ban,
        rank=rank,
        server=server,
        result=result,
        source=source,
        player_id=player_id,
        date_preset=date_preset,
        start_date=start_date,
        end_date=end_date,
        limit=min(limit, 200),
        offset=max(0, offset),
    )


@router.delete("/api/matches/demo/clear")
def clear_demo_matches(db: Session = Depends(get_db)):
    deleted = db.query(Match).filter(Match.source == "seed_demo").delete(synchronize_session=False)
    db.commit()
    recompute_stats_daily(db)
    return {"deleted": deleted}


class BatchDeleteMatchesReq(BaseModel):
    match_ids: list[str]


@router.post("/api/matches/batch-delete")
def batch_delete_matches(req: BatchDeleteMatchesReq, db: Session = Depends(get_db)):
    ids = [str(mid).strip() for mid in req.match_ids if str(mid).strip()]
    if not ids:
        return {"deleted": 0, "deleted_ids": []}
    rows = db.query(Match).filter(Match.id.in_(ids)).all()
    deleted_ids = [r.id for r in rows]
    for r in rows:
        db.delete(r)
    if deleted_ids:
        db.commit()
        recompute_stats_daily(db)
    return {"deleted": len(deleted_ids), "deleted_ids": deleted_ids}


@router.delete("/api/matches/{match_id}")
def delete_match(match_id: str, db: Session = Depends(get_db)):
    row = db.get(Match, match_id)
    if row is None:
        raise HTTPException(status_code=404, detail="对局不存在")
    db.delete(row)
    db.commit()
    recompute_stats_daily(db)
    return {"deleted": match_id}


@router.get("/api/stats/shikigami")
def api_shikigami_stats(
    season: Optional[str] = None,
    ban_env: Optional[str] = None,
    min_picks: int = 1,
    db: Session = Depends(get_db),
):
    return get_shikigami_leaderboard_stats(db=db, season=season, ban_env=ban_env, min_picks=min_picks)


@router.get("/api/draft-map")
def api_draft_map(
    ban_filter: Optional[str] = None,
    first_pick_id: Optional[str] = None,
    max_depth: int = 4,
    min_count: int = 2,
    db: Session = Depends(get_db),
):
    return build_draft_map_tree(
        db=db,
        ban_filter=ban_filter,
        first_pick_id=first_pick_id,
        max_depth=max(2, min(max_depth, 5)),
        min_count=max(1, min_count),
    )
