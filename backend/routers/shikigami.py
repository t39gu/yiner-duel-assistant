"""Shikigami catalog & Abbreviations (`简称`) CRUD + icon template upload."""
from __future__ import annotations

import ctypes
import json
from functools import lru_cache
from typing import Optional
import cv2
import numpy as np
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.config import ICONS_DIR
from backend.db.database import get_db
from backend.db.models import DraftAction, Shikigami
from backend.db.seed import get_official_release_order_map
from backend.services.recognition import recognition_engine

router = APIRouter(tags=["shikigami"])

# Polyphonic character overrides common in Onmyoji names (e.g. 神乐 -> sl/sy, 藤原道长 -> tydc/tydz, 重 -> z/c)
_POLYPHONIC_EXTRA: dict[str, str] = {
    "乐": "l",
    "长": "c",
    "重": "z",
    "藏": "z",
    "行": "x",
    "朝": "z",
    "降": "j",
    "禅": "c",
}


def _init_cf_pinyin():
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFStringCreateMutableCopy.restype = ctypes.c_void_p
        cf.CFStringCreateMutableCopy.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringTransform.restype = ctypes.c_bool
        cf.CFStringTransform.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        to_latin = cf.CFStringCreateWithCString(None, b"Any-Latin; Latin-ASCII", 0x08000100)
        return cf, to_latin
    except Exception:
        return None, None


_CF, _CF_TO_LATIN = _init_cf_pinyin()

try:
    from pypinyin import Style as _PY_STYLE, pinyin as _pypinyin_fn
except Exception:
    _PY_STYLE = None
    _pypinyin_fn = None


@lru_cache(maxsize=2048)
def get_pinyin_initials(text: str) -> str:
    """Return lowercase pinyin initials for a Chinese Shikigami name (macOS CoreFoundation + Windows pypinyin)."""
    if not text:
        return ""
    primary: list[str] = []
    alt: list[str] = []
    has_alt = False
    for ch in text:
        low = ch.lower()
        if "a" <= low <= "z":
            primary.append(low)
            alt.append(low)
        elif "\u4e00" <= ch <= "\u9fff":
            init = ""
            if _CF is not None and _CF_TO_LATIN is not None:
                try:
                    s = _CF.CFStringCreateWithCString(None, ch.encode("utf-8"), 0x08000100)
                    m = _CF.CFStringCreateMutableCopy(None, 0, s)
                    _CF.CFStringTransform(m, None, _CF_TO_LATIN, False)
                    buf = ctypes.create_string_buffer(64)
                    ok = _CF.CFStringGetCString(m, buf, 64, 0x08000100)
                    _CF.CFRelease(m)
                    _CF.CFRelease(s)
                    if ok:
                        py = buf.value.decode("utf-8", "ignore").strip().lower()
                        if py and "a" <= py[0] <= "z":
                            init = py[0]
                except Exception:
                    init = ""
            elif _pypinyin_fn is not None and _PY_STYLE is not None:
                try:
                    res = _pypinyin_fn(ch, style=_PY_STYLE.FIRST_LETTER, strict=False)
                    if res and res[0] and res[0][0]:
                        c0 = res[0][0][0].lower()
                        if "a" <= c0 <= "z":
                            init = c0
                except Exception:
                    init = ""
            if init:
                primary.append(init)
                extra = _POLYPHONIC_EXTRA.get(ch)
                if extra and extra != init:
                    alt.append(extra)
                    has_alt = True
                else:
                    alt.append(init)
    p_str = "".join(primary)
    if has_alt:
        a_str = "".join(alt)
        return f"{p_str} {a_str}"
    return p_str


class ShikigamiCreateReq(BaseModel):
    id: str
    name: str
    rarity: str = "SSR"
    role: str = "输出"
    color_hex: str = "#6366f1"
    aliases: list[str] = []
    in_pool: bool = True


class ShikigamiUpdateReq(BaseModel):
    name: Optional[str] = None
    rarity: Optional[str] = None
    role: Optional[str] = None
    color_hex: Optional[str] = None
    aliases: Optional[list[str]] = None
    in_pool: Optional[bool] = None


def _serialize(row: Shikigami, popularity_count: int = 0) -> dict:
    try:
        aliases = json.loads(row.aliases_json)
    except Exception:
        aliases = []
    has_template = (ICONS_DIR / f"{row.id}.png").exists()
    return {
        "id": row.id,
        "name": row.name,
        "rarity": row.rarity,
        "role": row.role,
        "color_hex": row.color_hex,
        "aliases": aliases,
        "pinyin_initials": get_pinyin_initials(row.name),
        "in_pool": bool(row.in_pool),
        "has_icon_template": has_template,
        "avatar_url": f"/api/shikigami/{row.id}/avatar" if has_template else None,
        "release_order": int(row.release_order or 0),
        "popularity_count": int(popularity_count),
    }


RARITY_ORDER = {"UR": 0, "SP": 1, "SSR": 2, "SR": 3, "R": 4, "N": 5, "ONMYOJI": 6}


@router.get("/api/shikigami")
def list_shikigami(q: Optional[str] = None, rarity: Optional[str] = None, db: Session = Depends(get_db)):
    rows = db.query(Shikigami).all()
    pop_rows = (
        db.query(DraftAction.shikigami_id, func.count(DraftAction.id))
        .group_by(DraftAction.shikigami_id)
        .all()
    )
    pop_map = {str(sid): int(cnt) for sid, cnt in pop_rows}
    items = [_serialize(r, pop_map.get(r.id, 0)) for r in rows]
    # Default order for 式神录: newest released Shikigami first (Onmyoji placed at the end of 全部, newest-first in 阴阳师 tab)
    items.sort(
        key=lambda x: (
            1 if x["rarity"] == "ONMYOJI" else 0,
            -x["release_order"],
            RARITY_ORDER.get(x["rarity"], 99),
            x["name"],
        )
    )
    if rarity and rarity != "全部":
        items = [x for x in items if x["rarity"] == rarity]
    if q:
        ql = q.strip().lower()
        items = [
            x
            for x in items
            if ql in x["name"].lower()
            or ql in x["pinyin_initials"].lower()
            or ql in x["id"].lower()
            or ql in x["role"].lower()
            or any(ql in a.lower() for a in x["aliases"])
        ]
    return items


@router.post("/api/shikigami")
def create_shikigami(req: ShikigamiCreateReq, db: Session = Depends(get_db)):
    if db.get(Shikigami, req.id) is not None:
        raise HTTPException(status_code=409, detail="该式神 ID 已存在")
    order_map = get_official_release_order_map()
    clean_name = req.name.strip()
    release_order = order_map.get(clean_name)
    if not release_order:
        max_ord = db.query(func.max(Shikigami.release_order)).scalar() or 100
        release_order = int(max_ord) + 1
    row = Shikigami(
        id=req.id.strip(),
        name=clean_name,
        rarity=req.rarity.strip(),
        role=req.role.strip(),
        color_hex=req.color_hex.strip(),
        aliases_json=json.dumps(req.aliases, ensure_ascii=False),
        in_pool=1 if req.in_pool else 0,
        release_order=release_order,
    )
    db.add(row)
    db.commit()
    return _serialize(row)


@router.put("/api/shikigami/{shikigami_id}")
def update_shikigami(shikigami_id: str, req: ShikigamiUpdateReq, db: Session = Depends(get_db)):
    row = db.get(Shikigami, shikigami_id)
    if row is None:
        raise HTTPException(status_code=404, detail="式神不存在")
    if req.name is not None:
        row.name = req.name.strip()
    if req.rarity is not None:
        row.rarity = req.rarity.strip()
    if req.role is not None:
        row.role = req.role.strip()
    if req.color_hex is not None:
        row.color_hex = req.color_hex.strip()
    if req.aliases is not None:
        row.aliases_json = json.dumps([a.strip() for a in req.aliases if a.strip()], ensure_ascii=False)
    if req.in_pool is not None:
        row.in_pool = 1 if req.in_pool else 0
    db.commit()
    return _serialize(row)


@router.post("/api/shikigami/{shikigami_id}/icon")
async def upload_shikigami_icon(shikigami_id: str, file: UploadFile = File(...), db: Session = Depends(get_db)):
    row = db.get(Shikigami, shikigami_id)
    if row is None:
        raise HTTPException(status_code=404, detail="式神不存在")
    data = await file.read()
    arr = np.frombuffer(data, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        raise HTTPException(status_code=400, detail="无法解码图片文件")
    out_path = recognition_engine.matcher.save_template(shikigami_id, bgr)
    row.icon_path = str(out_path)
    db.commit()
    return {"ok": True, "shikigami_id": shikigami_id, "template_count": recognition_engine.matcher.template_count}


@router.get("/api/shikigami/{shikigami_id}/avatar")
def get_shikigami_avatar(shikigami_id: str):
    icon_path = ICONS_DIR / f"{shikigami_id}.png"
    if not icon_path.exists():
        raise HTTPException(status_code=404, detail="尚未抓取或上传该式神头像")
    return FileResponse(str(icon_path), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
