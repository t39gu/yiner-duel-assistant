"""Personal Draft Mind-Map Notebooks & Notes (`导图笔记`) CRUD + 7-Day Trash Bin API."""
from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import ICONS_DIR
from backend.db.database import get_db
from backend.db.models import DraftNote, DraftNotebook, Shikigami, local_now, to_local_iso

router = APIRouter(tags=["draft_notes"])

TRASH_RETENTION_DAYS = 7
DEFAULT_NOTEBOOK_ID = "nb-default"
DEFAULT_NOTEBOOK_NAME = "默认笔记本"


class NotebookCreateReq(BaseModel):
    name: str


class NotebookUpdateReq(BaseModel):
    name: str


class DraftNoteCreateReq(BaseModel):
    notebook_id: str = ""
    title: str = ""
    category: str = "未分类"
    tags: list[str] = []
    ally_lineup: list[str] = []
    enemy_lineup: list[str] = []
    ally_onmyoji_id: str = ""
    enemy_onmyoji_id: str = ""
    ally_ban_id: str = ""
    enemy_ban_id: str = ""
    ally_souls: list[str] = []
    enemy_souls: list[str] = []
    result: str = "unknown"
    source_type: str = "manual"
    source_match_id: str = ""
    notes: str = ""


class DraftNoteUpdateReq(BaseModel):
    notebook_id: Optional[str] = None
    title: Optional[str] = None
    category: Optional[str] = None
    tags: Optional[list[str]] = None
    ally_lineup: Optional[list[str]] = None
    enemy_lineup: Optional[list[str]] = None
    ally_onmyoji_id: Optional[str] = None
    enemy_onmyoji_id: Optional[str] = None
    ally_ban_id: Optional[str] = None
    enemy_ban_id: Optional[str] = None
    ally_souls: Optional[list[str]] = None
    enemy_souls: Optional[list[str]] = None
    result: Optional[str] = None
    notes: Optional[str] = None


class DeleteCategoryReq(BaseModel):
    notebook_id: str
    category: str


def _as_local_dt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    local_tz = datetime.now().astimezone().tzinfo
    if dt.tzinfo is None:
        return dt.replace(tzinfo=local_tz)
    return dt.astimezone(local_tz)


def purge_expired_trash(db: Session) -> int:
    """Permanently purge soft-deleted notes & notebooks older than 7 days."""
    cutoff = local_now() - timedelta(days=TRASH_RETENTION_DAYS)
    purged = 0

    trashed_notes = db.query(DraftNote).filter(DraftNote.deleted_at.is_not(None)).all()
    for n in trashed_notes:
        dt = _as_local_dt(n.deleted_at)
        if dt is not None and dt <= cutoff:
            db.delete(n)
            purged += 1

    trashed_nbs = db.query(DraftNotebook).filter(DraftNotebook.deleted_at.is_not(None)).all()
    for nb in trashed_nbs:
        dt = _as_local_dt(nb.deleted_at)
        if dt is not None and dt <= cutoff:
            # Also delete any lingering notes inside this expired notebook
            for n in db.query(DraftNote).filter(DraftNote.notebook_id == nb.id).all():
                db.delete(n)
            db.delete(nb)
            purged += 1

    if purged > 0:
        db.commit()
    return purged


def ensure_active_notebook(db: Session) -> DraftNotebook:
    """Ensure at least one active notebook exists (creates default notebook if none exist)."""
    active = (
        db.query(DraftNotebook)
        .filter(DraftNotebook.deleted_at.is_(None))
        .order_by(DraftNotebook.created_at.asc())
        .first()
    )
    if active is not None:
        return active

    # If nb-default is currently in trash, create a fresh default notebook ID instead of overwriting trash
    existing_default = db.get(DraftNotebook, DEFAULT_NOTEBOOK_ID)
    now = local_now()
    nb_id = DEFAULT_NOTEBOOK_ID if existing_default is None else f"nb-{uuid.uuid4().hex[:8]}"
    nb = DraftNotebook(
        id=nb_id,
        name=DEFAULT_NOTEBOOK_NAME,
        created_at=now,
        updated_at=now,
        deleted_at=None,
    )
    db.add(nb)
    db.commit()
    return nb


def _safe_str_list(raw: str) -> list[str]:
    try:
        arr = json.loads(raw or "[]")
        if isinstance(arr, list):
            return [str(x).strip() for x in arr]
    except Exception:
        pass
    return []


def _ref_for(sid: str, sh_map: dict[str, Shikigami], soul: str = "") -> Optional[dict]:
    clean = (sid or "").strip()
    if not clean:
        return None
    sh = sh_map.get(clean)
    ref = {
        "id": clean,
        "name": sh.name if sh else clean,
        "rarity": sh.rarity if sh else "",
        "color_hex": sh.color_hex if sh else "#6366f1",
        "has_icon_template": (ICONS_DIR / f"{clean}.png").exists(),
    }
    if soul and soul.strip():
        ref["soul"] = soul.strip()
    return ref


def _days_left(deleted_at: datetime | None) -> int:
    dt = _as_local_dt(deleted_at)
    if dt is None:
        return TRASH_RETENTION_DAYS
    expires = dt + timedelta(days=TRASH_RETENTION_DAYS)
    rem_sec = (expires - local_now()).total_seconds()
    return max(0, int(math.ceil(rem_sec / 86400.0)))


def _serialize_note(row: DraftNote, sh_map: dict[str, Shikigami], nb_map: dict[str, DraftNotebook]) -> dict:
    ally_ids = [x for x in _safe_str_list(row.ally_lineup_json) if x][:5]
    enemy_ids = [x for x in _safe_str_list(row.enemy_lineup_json) if x][:5]
    ally_souls = _safe_str_list(row.ally_souls_json)
    enemy_souls = _safe_str_list(row.enemy_souls_json)
    tags = [x for x in _safe_str_list(row.tags_json) if x]

    ally_refs = [
        _ref_for(sid, sh_map, ally_souls[i] if i < len(ally_souls) else "")
        for i, sid in enumerate(ally_ids)
    ]
    enemy_refs = [
        _ref_for(sid, sh_map, enemy_souls[i] if i < len(enemy_souls) else "")
        for i, sid in enumerate(enemy_ids)
    ]
    ally_ban_ref = _ref_for(row.ally_ban_id, sh_map)
    enemy_ban_ref = _ref_for(row.enemy_ban_id, sh_map)
    nb = nb_map.get(row.notebook_id)

    payload = {
        "id": row.id,
        "notebook_id": row.notebook_id or DEFAULT_NOTEBOOK_ID,
        "notebook_name": nb.name if nb else DEFAULT_NOTEBOOK_NAME,
        "title": row.title,
        "category": row.category or "未分类",
        "tags": tags,
        "ally_lineup_ids": ally_ids,
        "enemy_lineup_ids": enemy_ids,
        "ally_lineup": [x for x in ally_refs if x is not None],
        "enemy_lineup": [x for x in enemy_refs if x is not None],
        "ally_souls": ally_souls[: len(ally_ids)],
        "enemy_souls": enemy_souls[: len(enemy_ids)],
        "ally_onmyoji_id": row.ally_onmyoji_id or "",
        "enemy_onmyoji_id": row.enemy_onmyoji_id or "",
        "ally_onmyoji_ref": _ref_for(row.ally_onmyoji_id, sh_map),
        "enemy_onmyoji_ref": _ref_for(row.enemy_onmyoji_id, sh_map),
        "ally_ban_id": row.ally_ban_id or "",
        "enemy_ban_id": row.enemy_ban_id or "",
        "ally_bans": [ally_ban_ref] if ally_ban_ref else [],
        "enemy_bans": [enemy_ban_ref] if enemy_ban_ref else [],
        "result": row.result or "unknown",
        "source_type": row.source_type or "manual",
        "source_match_id": row.source_match_id or "",
        "notes": row.notes or "",
        "created_at": to_local_iso(row.created_at),
        "updated_at": to_local_iso(row.updated_at),
        "deleted_at": to_local_iso(row.deleted_at),
    }
    if row.deleted_at is not None:
        payload["days_left"] = _days_left(row.deleted_at)
    return payload


def _build_notebooks_summary(db: Session) -> list[dict]:
    ensure_active_notebook(db)
    nbs = (
        db.query(DraftNotebook)
        .filter(DraftNotebook.deleted_at.is_(None))
        .order_by(DraftNotebook.created_at.asc())
        .all()
    )
    active_notes = db.query(DraftNote).filter(DraftNote.deleted_at.is_(None)).all()
    counts: dict[str, int] = {}
    for n in active_notes:
        nid = n.notebook_id or DEFAULT_NOTEBOOK_ID
        counts[nid] = counts.get(nid, 0) + 1
    return [
        {
            "id": nb.id,
            "name": nb.name,
            "note_count": counts.get(nb.id, 0),
            "created_at": to_local_iso(nb.created_at),
            "updated_at": to_local_iso(nb.updated_at),
        }
        for nb in nbs
    ]


def _trash_item_count(db: Session) -> int:
    trashed_notes = db.query(DraftNote).filter(DraftNote.deleted_at.is_not(None)).count()
    trashed_nbs = db.query(DraftNotebook).filter(DraftNotebook.deleted_at.is_not(None)).count()
    # Count trashed notes; if a deleted notebook had 0 notes, still reflect it so trash isn't shown as 0
    return trashed_notes if trashed_notes > 0 else trashed_nbs


# ---------- Notebooks CRUD ----------

@router.get("/api/draft-notebooks")
def list_draft_notebooks(db: Session = Depends(get_db)):
    purge_expired_trash(db)
    return {
        "notebooks": _build_notebooks_summary(db),
        "trash_count": _trash_item_count(db),
    }


@router.post("/api/draft-notebooks")
def create_draft_notebook(req: NotebookCreateReq, db: Session = Depends(get_db)):
    purge_expired_trash(db)
    name = (req.name or "").strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="请输入笔记本名称")
    now = local_now()
    nb = DraftNotebook(
        id=f"nb-{uuid.uuid4().hex[:8]}",
        name=name,
        created_at=now,
        updated_at=now,
        deleted_at=None,
    )
    db.add(nb)
    db.commit()
    return {
        "id": nb.id,
        "name": nb.name,
        "note_count": 0,
        "created_at": to_local_iso(nb.created_at),
        "updated_at": to_local_iso(nb.updated_at),
    }


@router.put("/api/draft-notebooks/{notebook_id}")
def rename_draft_notebook(notebook_id: str, req: NotebookUpdateReq, db: Session = Depends(get_db)):
    nb = db.get(DraftNotebook, notebook_id)
    if nb is None or nb.deleted_at is not None:
        raise HTTPException(status_code=404, detail="笔记本不存在")
    name = (req.name or "").strip()[:80]
    if not name:
        raise HTTPException(status_code=400, detail="请输入笔记本名称")
    nb.name = name
    nb.updated_at = local_now()
    db.commit()
    return {
        "id": nb.id,
        "name": nb.name,
        "updated_at": to_local_iso(nb.updated_at),
    }


@router.delete("/api/draft-notebooks/{notebook_id}")
def delete_draft_notebook(notebook_id: str, db: Session = Depends(get_db)):
    """Soft-delete a notebook and all its active notes into the 7-day Trash Bin."""
    nb = db.get(DraftNotebook, notebook_id)
    if nb is None or nb.deleted_at is not None:
        raise HTTPException(status_code=404, detail="笔记本不存在")
    now = local_now()
    nb.deleted_at = now
    notes = (
        db.query(DraftNote)
        .filter(DraftNote.notebook_id == notebook_id, DraftNote.deleted_at.is_(None))
        .all()
    )
    for n in notes:
        n.deleted_at = now
    db.commit()
    # Ensure at least one active notebook always remains available
    ensure_active_notebook(db)
    return {"deleted_notebook_id": notebook_id, "deleted_notes": len(notes)}


# ---------- Trash Bin (7-day retention) ----------

@router.get("/api/draft-notes/trash")
def list_draft_trash(db: Session = Depends(get_db)):
    purge_expired_trash(db)
    sh_map = {s.id: s for s in db.query(Shikigami).all()}
    nb_map = {nb.id: nb for nb in db.query(DraftNotebook).all()}

    trashed_nbs = (
        db.query(DraftNotebook)
        .filter(DraftNotebook.deleted_at.is_not(None))
        .order_by(DraftNotebook.deleted_at.desc())
        .all()
    )
    trashed_notes = (
        db.query(DraftNote)
        .filter(DraftNote.deleted_at.is_not(None))
        .order_by(DraftNote.deleted_at.desc())
        .all()
    )

    nb_note_counts: dict[str, int] = {}
    for n in trashed_notes:
        nb_note_counts[n.notebook_id] = nb_note_counts.get(n.notebook_id, 0) + 1

    return {
        "retention_days": TRASH_RETENTION_DAYS,
        "deleted_notebooks": [
            {
                "id": nb.id,
                "name": nb.name,
                "note_count": nb_note_counts.get(nb.id, 0),
                "deleted_at": to_local_iso(nb.deleted_at),
                "days_left": _days_left(nb.deleted_at),
            }
            for nb in trashed_nbs
        ],
        "deleted_notes": [_serialize_note(n, sh_map, nb_map) for n in trashed_notes],
    }


@router.post("/api/draft-notes/trash/restore-note/{note_id}")
def restore_trashed_note(note_id: str, db: Session = Depends(get_db)):
    purge_expired_trash(db)
    row = db.get(DraftNote, note_id)
    if row is None or row.deleted_at is None:
        raise HTTPException(status_code=404, detail="垃圾箱中未找到该阵容笔记")
    # If parent notebook was soft-deleted, restore it too so the note returns to its original notebook
    nb = db.get(DraftNotebook, row.notebook_id)
    if nb is None:
        fallback = ensure_active_notebook(db)
        row.notebook_id = fallback.id
    elif nb.deleted_at is not None:
        nb.deleted_at = None
        nb.updated_at = local_now()
    row.deleted_at = None
    row.updated_at = local_now()
    db.commit()
    sh_map = {s.id: s for s in db.query(Shikigami).all()}
    nb_map = {b.id: b for b in db.query(DraftNotebook).all()}
    return _serialize_note(row, sh_map, nb_map)


@router.post("/api/draft-notes/trash/restore-notebook/{notebook_id}")
def restore_trashed_notebook(notebook_id: str, db: Session = Depends(get_db)):
    purge_expired_trash(db)
    nb = db.get(DraftNotebook, notebook_id)
    if nb is None or nb.deleted_at is None:
        raise HTTPException(status_code=404, detail="垃圾箱中未找到该笔记本")
    now = local_now()
    nb.deleted_at = None
    nb.updated_at = now
    notes = (
        db.query(DraftNote)
        .filter(DraftNote.notebook_id == notebook_id, DraftNote.deleted_at.is_not(None))
        .all()
    )
    for n in notes:
        n.deleted_at = None
        n.updated_at = now
    db.commit()
    return {"restored_notebook_id": notebook_id, "restored_notes": len(notes)}


@router.delete("/api/draft-notes/trash/note/{note_id}")
def permanently_delete_trashed_note(note_id: str, db: Session = Depends(get_db)):
    row = db.get(DraftNote, note_id)
    if row is None or row.deleted_at is None:
        raise HTTPException(status_code=404, detail="垃圾箱中未找到该阵容笔记")
    db.delete(row)
    db.commit()
    return {"permanently_deleted": note_id}


@router.delete("/api/draft-notes/trash/notebook/{notebook_id}")
def permanently_delete_trashed_notebook(notebook_id: str, db: Session = Depends(get_db)):
    nb = db.get(DraftNotebook, notebook_id)
    if nb is None or nb.deleted_at is None:
        raise HTTPException(status_code=404, detail="垃圾箱中未找到该笔记本")
    notes = (
        db.query(DraftNote)
        .filter(DraftNote.notebook_id == notebook_id, DraftNote.deleted_at.is_not(None))
        .all()
    )
    for n in notes:
        db.delete(n)
    db.delete(nb)
    db.commit()
    return {"permanently_deleted_notebook": notebook_id, "deleted_notes": len(notes)}


@router.delete("/api/draft-notes/trash/empty")
def empty_draft_trash(db: Session = Depends(get_db)):
    notes = db.query(DraftNote).filter(DraftNote.deleted_at.is_not(None)).all()
    nbs = db.query(DraftNotebook).filter(DraftNotebook.deleted_at.is_not(None)).all()
    n_cnt = len(notes)
    b_cnt = len(nbs)
    for n in notes:
        db.delete(n)
    for nb in nbs:
        db.delete(nb)
    db.commit()
    return {"deleted_notes": n_cnt, "deleted_notebooks": b_cnt}


# ---------- Notes CRUD & Category Delete ----------

@router.get("/api/draft-notes")
def list_draft_notes(
    notebook_id: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    shikigami_id: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
):
    purge_expired_trash(db)
    notebooks = _build_notebooks_summary(db)
    active_nb_ids = {nb["id"] for nb in notebooks}
    target_nb_id = notebook_id if (notebook_id and notebook_id in active_nb_ids) else notebooks[0]["id"]

    # Re-attach any legacy orphan notes (pointing to missing notebook_id) to the first active notebook
    rows_all_active = (
        db.query(DraftNote)
        .filter(DraftNote.deleted_at.is_(None))
        .order_by(DraftNote.updated_at.desc(), DraftNote.created_at.desc())
        .all()
    )
    repaired = False
    for r in rows_all_active:
        if r.notebook_id not in active_nb_ids:
            r.notebook_id = notebooks[0]["id"]
            repaired = True
    if repaired:
        db.commit()
        notebooks = _build_notebooks_summary(db)

    rows = [r for r in rows_all_active if r.notebook_id == target_nb_id]
    sh_map = {s.id: s for s in db.query(Shikigami).all()}
    nb_map = {nb.id: nb for nb in db.query(DraftNotebook).all()}

    categories_seen: list[str] = []
    for r in rows:
        c = (r.category or "未分类").strip() or "未分类"
        if c not in categories_seen:
            categories_seen.append(c)

    items = [_serialize_note(r, sh_map, nb_map) for r in rows]
    if category and category != "全部":
        items = [x for x in items if x["category"] == category]
    if shikigami_id and shikigami_id.strip():
        sid = shikigami_id.strip()
        items = [
            x
            for x in items
            if sid in x["ally_lineup_ids"]
            or sid in x["enemy_lineup_ids"]
            or x["ally_ban_id"] == sid
            or x["enemy_ban_id"] == sid
        ]
    if q and q.strip():
        ql = q.strip().lower()

        def _matches(item: dict) -> bool:
            if ql in item["title"].lower() or ql in item["notes"].lower() or ql in item["category"].lower():
                return True
            if any(ql in t.lower() for t in item["tags"]):
                return True
            for ref in item["ally_lineup"] + item["enemy_lineup"] + item["ally_bans"] + item["enemy_bans"]:
                if ql in ref["name"].lower() or ql in (ref.get("soul") or "").lower():
                    return True
            return False

        items = [x for x in items if _matches(x)]

    return {
        "total": len(items),
        "notebook_id": target_nb_id,
        "notebooks": notebooks,
        "categories": categories_seen,
        "trash_count": _trash_item_count(db),
        "items": items,
    }


@router.post("/api/draft-notes/delete-category")
def delete_draft_category(req: DeleteCategoryReq, db: Session = Depends(get_db)):
    """Soft-delete all active notes under a given notebook + category into the 7-day Trash Bin."""
    cat = (req.category or "").strip()
    nb_id = (req.notebook_id or "").strip()
    if not cat or not nb_id:
        raise HTTPException(status_code=400, detail="缺少笔记本或分类参数")
    now = local_now()
    rows = (
        db.query(DraftNote)
        .filter(
            DraftNote.notebook_id == nb_id,
            DraftNote.category == cat,
            DraftNote.deleted_at.is_(None),
        )
        .all()
    )
    for r in rows:
        r.deleted_at = now
    db.commit()
    return {"deleted": len(rows), "notebook_id": nb_id, "category": cat}


@router.post("/api/draft-notes")
def create_draft_note(req: DraftNoteCreateReq, db: Session = Depends(get_db)):
    purge_expired_trash(db)
    ally_ids = [str(x).strip() for x in req.ally_lineup if str(x).strip()][:5]
    enemy_ids = [str(x).strip() for x in req.enemy_lineup if str(x).strip()][:5]
    if not ally_ids and not enemy_ids:
        raise HTTPException(status_code=400, detail="请至少添加一个我方或敌方式神")

    nb_id = (req.notebook_id or "").strip()
    nb = db.get(DraftNotebook, nb_id) if nb_id else None
    if nb is None or nb.deleted_at is not None:
        nb = ensure_active_notebook(db)

    sh_map = {s.id: s for s in db.query(Shikigami).all()}
    nb_map = {b.id: b for b in db.query(DraftNotebook).all()}
    category = (req.category or "未分类").strip()[:64] or "未分类"
    title = (req.title or "").strip()
    if not title:
        ally_names = [sh_map[sid].name if sid in sh_map else sid for sid in ally_ids[:3]]
        enemy_names = [sh_map[sid].name if sid in sh_map else sid for sid in enemy_ids[:2]]
        if ally_names and enemy_names:
            title = f"{'·'.join(ally_names)} vs {'·'.join(enemy_names)}"
        else:
            title = category

    now = local_now()
    note = DraftNote(
        id=f"note-{uuid.uuid4().hex[:10]}",
        notebook_id=nb.id,
        title=title[:160],
        category=category,
        tags_json=json.dumps([t.strip() for t in req.tags if t.strip()][:8], ensure_ascii=False),
        ally_lineup_json=json.dumps(ally_ids, ensure_ascii=False),
        enemy_lineup_json=json.dumps(enemy_ids, ensure_ascii=False),
        ally_onmyoji_id=(req.ally_onmyoji_id or "").strip(),
        enemy_onmyoji_id=(req.enemy_onmyoji_id or "").strip(),
        ally_ban_id=(req.ally_ban_id or "").strip(),
        enemy_ban_id=(req.enemy_ban_id or "").strip(),
        ally_souls_json=json.dumps([str(s).strip() for s in req.ally_souls[: len(ally_ids)]], ensure_ascii=False),
        enemy_souls_json=json.dumps([str(s).strip() for s in req.enemy_souls[: len(enemy_ids)]], ensure_ascii=False),
        result=req.result if req.result in ("ally_win", "enemy_win", "unknown") else "unknown",
        source_type=req.source_type if req.source_type in ("manual", "history", "battle_search") else "manual",
        source_match_id=(req.source_match_id or "").strip(),
        notes=(req.notes or "").strip(),
        created_at=now,
        updated_at=now,
        deleted_at=None,
    )
    db.add(note)
    db.commit()
    return _serialize_note(note, sh_map, nb_map)


@router.put("/api/draft-notes/{note_id}")
def update_draft_note(note_id: str, req: DraftNoteUpdateReq, db: Session = Depends(get_db)):
    row = db.get(DraftNote, note_id)
    if row is None or row.deleted_at is not None:
        raise HTTPException(status_code=404, detail="导图笔记不存在")

    if req.notebook_id is not None and req.notebook_id.strip():
        target_nb = db.get(DraftNotebook, req.notebook_id.strip())
        if target_nb is not None and target_nb.deleted_at is None:
            row.notebook_id = target_nb.id
    if req.title is not None:
        row.title = req.title.strip()[:160] or row.title
    if req.category is not None:
        row.category = req.category.strip()[:64] or "未分类"
    if req.tags is not None:
        row.tags_json = json.dumps([t.strip() for t in req.tags if t.strip()][:8], ensure_ascii=False)
    if req.ally_lineup is not None:
        ally_ids = [str(x).strip() for x in req.ally_lineup if str(x).strip()][:5]
        row.ally_lineup_json = json.dumps(ally_ids, ensure_ascii=False)
    if req.enemy_lineup is not None:
        enemy_ids = [str(x).strip() for x in req.enemy_lineup if str(x).strip()][:5]
        row.enemy_lineup_json = json.dumps(enemy_ids, ensure_ascii=False)
    if req.ally_onmyoji_id is not None:
        row.ally_onmyoji_id = req.ally_onmyoji_id.strip()
    if req.enemy_onmyoji_id is not None:
        row.enemy_onmyoji_id = req.enemy_onmyoji_id.strip()
    if req.ally_ban_id is not None:
        row.ally_ban_id = req.ally_ban_id.strip()
    if req.enemy_ban_id is not None:
        row.enemy_ban_id = req.enemy_ban_id.strip()
    if req.ally_souls is not None:
        row.ally_souls_json = json.dumps([str(s).strip() for s in req.ally_souls[:5]], ensure_ascii=False)
    if req.enemy_souls is not None:
        row.enemy_souls_json = json.dumps([str(s).strip() for s in req.enemy_souls[:5]], ensure_ascii=False)
    if req.result is not None and req.result in ("ally_win", "enemy_win", "unknown"):
        row.result = req.result
    if req.notes is not None:
        row.notes = req.notes.strip()
    row.updated_at = local_now()

    db.commit()
    sh_map = {s.id: s for s in db.query(Shikigami).all()}
    nb_map = {b.id: b for b in db.query(DraftNotebook).all()}
    return _serialize_note(row, sh_map, nb_map)


@router.delete("/api/draft-notes/{note_id}")
def delete_draft_note(note_id: str, db: Session = Depends(get_db)):
    """Soft-delete a single lineup note into the 7-day Trash Bin."""
    row = db.get(DraftNote, note_id)
    if row is None or row.deleted_at is not None:
        raise HTTPException(status_code=404, detail="导图笔记不存在")
    row.deleted_at = local_now()
    db.commit()
    return {"deleted": note_id, "trashed": True}
