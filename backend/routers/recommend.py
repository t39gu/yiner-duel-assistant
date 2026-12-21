"""Recommendation & optional Ollama explanation endpoints (P4 & P5)."""
from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.db.models import Shikigami
from backend.services.model_arena import recommend_draft
from backend.services.ollama_service import check_ollama_status, explain_recommendation

router = APIRouter(tags=["recommend"])


class RecommendReq(BaseModel):
    ally_picks: list[str] = []
    enemy_picks: list[str] = []
    ally_ban: Optional[str] = None
    enemy_ban: Optional[str] = None
    respect_pool: bool = False
    top_k: int = 5


class ExplainReq(RecommendReq):
    use_fast_model: bool = True
    custom_question: Optional[str] = None


@router.post("/api/recommend")
def api_recommend(req: RecommendReq, db: Session = Depends(get_db)):
    return recommend_draft(
        db=db,
        ally_picks=req.ally_picks,
        enemy_picks=req.enemy_picks,
        ally_ban=req.ally_ban,
        enemy_ban=req.enemy_ban,
        respect_pool=req.respect_pool,
        top_k=req.top_k,
    )


@router.post("/api/explain")
async def api_explain(req: ExplainReq, db: Session = Depends(get_db)):
    rec = recommend_draft(
        db=db,
        ally_picks=req.ally_picks,
        enemy_picks=req.enemy_picks,
        ally_ban=req.ally_ban,
        enemy_ban=req.enemy_ban,
        respect_pool=req.respect_pool,
        top_k=req.top_k,
    )
    name_map = {s.id: s.name for s in db.query(Shikigami).all()}
    ally_names = [name_map.get(sid, sid) for sid in req.ally_picks]
    enemy_names = [name_map.get(sid, sid) for sid in req.enemy_picks]
    ally_ban_name = name_map.get(req.ally_ban, "") if req.ally_ban else ""
    enemy_ban_name = name_map.get(req.enemy_ban, "") if req.enemy_ban else ""

    exp = await explain_recommendation(
        db=db,
        recommendation=rec,
        ally_names=ally_names,
        enemy_names=enemy_names,
        ally_ban_name=ally_ban_name,
        enemy_ban_name=enemy_ban_name,
        use_fast_model=req.use_fast_model,
        custom_question=req.custom_question,
    )
    return {"recommendation": rec, "llm": exp}


@router.get("/api/ollama/status")
async def api_ollama_status(db: Session = Depends(get_db)):
    return await check_ollama_status(db)
