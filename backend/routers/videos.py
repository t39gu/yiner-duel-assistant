"""Video battle reports (`视频战报`) CRUD endpoints."""
from __future__ import annotations

import json
import uuid
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import get_db
from backend.db.models import Shikigami, VideoReport, to_local_iso

router = APIRouter(tags=["videos"])


class VideoCreateReq(BaseModel):
    title: str
    url: str
    platform: str = "B站"
    author: str = ""
    season: str = "2026-S4"
    rank_tier: str = "名士以上"
    tags: list[str] = []
    shikigami_ids: list[str] = []
    notes: str = ""


@router.get("/api/videos")
def list_videos(q: Optional[str] = None, shikigami_id: Optional[str] = None, db: Session = Depends(get_db)):
    meta = {s.id: s for s in db.query(Shikigami).all()}
    rows = db.query(VideoReport).order_by(VideoReport.created_at.desc()).all()
    items = []
    for r in rows:
        tags = json.loads(r.tags_json or "[]")
        sids = json.loads(r.shikigami_ids_json or "[]")
        if shikigami_id and shikigami_id not in sids:
            continue
        if q:
            ql = q.strip().lower()
            hay = " ".join([r.title, r.author, r.notes, " ".join(tags)]).lower()
            if ql not in hay:
                continue
        items.append(
            {
                "id": r.id,
                "title": r.title,
                "url": r.url,
                "platform": r.platform,
                "author": r.author,
                "season": r.season,
                "rank_tier": r.rank_tier,
                "tags": tags,
                "shikigami": [
                    {
                        "id": sid,
                        "name": meta[sid].name if sid in meta else sid,
                        "color_hex": meta[sid].color_hex if sid in meta else "#64748b",
                    }
                    for sid in sids
                ],
                "notes": r.notes,
                "created_at": to_local_iso(r.created_at),
            }
        )
    return items


@router.post("/api/videos")
def create_video(req: VideoCreateReq, db: Session = Depends(get_db)):
    row = VideoReport(
        id=f"vid-{uuid.uuid4().hex[:8]}",
        title=req.title.strip(),
        url=req.url.strip(),
        platform=req.platform.strip() or "B站",
        author=req.author.strip(),
        season=req.season.strip(),
        rank_tier=req.rank_tier.strip(),
        tags_json=json.dumps(req.tags, ensure_ascii=False),
        shikigami_ids_json=json.dumps(req.shikigami_ids, ensure_ascii=False),
        notes=req.notes.strip(),
    )
    db.add(row)
    db.commit()
    return {"id": row.id, "ok": True}


@router.delete("/api/videos/{video_id}")
def delete_video(video_id: str, db: Session = Depends(get_db)):
    row = db.get(VideoReport, video_id)
    if row is None:
        raise HTTPException(status_code=404, detail="视频战报不存在")
    db.delete(row)
    db.commit()
    return {"deleted": video_id}
