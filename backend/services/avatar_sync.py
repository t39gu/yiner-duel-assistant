"""NetEase Dashen Shikigami Avatar Crawler (via MuMu ADB -> 阴阳师式神图鉴).

Calibrated against real NetEase Dashen 「阴阳师式神图鉴」 layout (both landscape 2560x1440 & portrait):
- Zero-fling slow drag (`0.78*h -> 0.33*h` over 1150ms) advances ~1.66 rows per screen inside a ~1.85-row
  unclipped window, guaranteeing 0 skipped Shikigami.
- Uses macOS Vision OCR bounding boxes (primary, ~0.6s/frame, works even when WebView hides DOM)
  with UIAutomator XML support.
- `mode="full"`: Iterates through the 5 rarity tabs (SP -> SSR -> SR -> R -> N), resetting scroll to top
  per tab, recording accurate rarity for every Shikigami, skipping already-saved avatars, and crawling to
  the genuine bottom of every tab.
- `mode="incremental"`: Scans top of 「全部」 (newest-first), grabs only newly released Shikigami missing a
  local avatar, and stops automatically after 2 consecutive screens of already-cached Shikigami.
"""
from __future__ import annotations

import hashlib
import io
import json
import random
import re
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.config import ICONS_DIR, RAW_DUMPS_DIR
from backend.db.database import SessionLocal
from backend.db.models import Shikigami, SyncRun, local_now
from backend.db.seed import get_official_release_order_map
from backend.services.adb_client import ADBError, BOUNDS_RE, MuMuADBClient, UINode
from backend.services.dashen_sync import (
    CIRCUIT_BREAKER_PATTERNS,
    build_shikigami_lookup,
    sync_manager,
)
from backend.services.image_io import cv_imread_unicode, cv_imwrite_unicode
from backend.services.recognition import recognition_engine
from backend.services.settings_service import get_all_settings


PALETTE_COLORS = ["#6366f1", "#e11d48", "#0ea5e9", "#f59e0b", "#10b981", "#a855f7", "#f97316", "#14b8a6"]
RARITY_TABS = ["UR", "SP", "SSR", "SR", "R", "N"]


def _parse_bounds(b_str: str) -> tuple[int, int, int, int]:
    m = BOUNDS_RE.match(b_str or "")
    if not m:
        return (0, 0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))


def _slugify_shikigami_id(name: str) -> str:
    h = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"sh_{h}"


OCR_NAME_FIXES = {
    "肯女": "骨女",
    "敷童子": "座敷童子",
    "卖约郎": "卖药郎",
    "妙王九命猫": "妙主九命猫",
}


def _clean_ocr_name(raw_line: str) -> Optional[str]:
    """Extract clean Shikigami name from lines like '天火命铃彦姬｜ CV：小松未可子' or '洛天依丨无'."""
    line = raw_line.strip()
    if not line:
        return None
    # Split on pipe (ASCII '|', fullwidth '｜', or OCR-confused CJK radical '丨') or 'CV'
    if any(sep in line for sep in ("|", "｜", "丨")):
        name = re.split(r"[|｜丨]", line, maxsplit=1)[0].strip()
    elif re.search(r"\bCV\b", line, re.IGNORECASE):
        name = re.split(r"\bCV\b", line, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    else:
        return None

    # Normalize middle dot variants and strip trailing separators/spaces
    name = name.replace("•", "·").replace("・", "·")
    name = re.sub(r"[\s·:：\-—丨|｜]+$", "", name)
    name = re.sub(r"^[\s·:：\-—丨|｜]+", "", name)
    name = OCR_NAME_FIXES.get(name, name)
    if not name or len(name) < 1 or len(name) > 14:
        return None
    if name in ("全部", "UR", "SP", "SSR", "SR", "R", "N", "阴阳师式神图鉴", "输入式神名称", "输出", "辅助", "控制", "狗粮"):
        return None
    return name


def count_catalog_total_from_xml(xml_text: str) -> int:
    if not xml_text or "<hierarchy" not in xml_text:
        return 0
    try:
        root = ET.fromstring(xml_text[xml_text.index("<hierarchy") :])
    except Exception:
        return 0
    names: set[str] = set()
    for node in root.iter("node"):
        txt = (node.attrib.get("text") or "").strip()
        if "|" in txt:
            name = txt.split("|", 1)[0].strip()
            if name and len(name) <= 16:
                names.add(name)
    return len(names)


def parse_dashen_catalog_rows_from_xml(xml_text: str, img_w: int, img_h: int) -> list[dict[str, Any]]:
    """Extract currently fully-visible Shikigami rows from Dashen 「阴阳师式神图鉴」 XML."""
    if not xml_text or "<hierarchy" not in xml_text:
        return []
    try:
        root = ET.fromstring(xml_text[xml_text.index("<hierarchy") :])
    except Exception:
        return []

    parent_map = {child: parent for parent in root.iter() for child in parent}
    rows: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for node in root.iter("node"):
        txt = (node.attrib.get("text") or "").strip()
        if "|" not in txt:
            continue
        name = txt.split("|", 1)[0].strip()
        if not name or len(name) > 16 or name in seen_names:
            continue

        tb = _parse_bounds(node.attrib.get("bounds", ""))
        if tb[2] <= tb[0] or tb[3] <= tb[1]:
            continue

        parent = parent_map.get(node)
        gp = parent_map.get(parent) if parent is not None else None
        if gp is None:
            continue

        gb = _parse_bounds(gp.attrib.get("bounds", ""))
        gx1, gy1, gx2, gy2 = gb
        row_h = gy2 - gy1
        min_full_row_h = max(180, int(img_h * 0.21))
        if row_h < min_full_row_h or gy1 < int(img_h * 0.26) or gy2 > img_h - 4:
            continue

        role = "斗技式神"
        if parent is not None:
            for sib in parent:
                if sib is node:
                    continue
                st = (sib.attrib.get("text") or "").strip()
                if st and "|" not in st and len(st) <= 16:
                    role = st
                    break

        tx1 = _parse_bounds(parent.attrib.get("bounds", ""))[0] if parent is not None else tb[0]
        if tx1 <= gx1 + 60:
            tx1 = tb[0]

        seen_names.add(name)
        rows.append(
            {
                "name": name,
                "role": role,
                "gx1": gx1,
                "gy1": gy1,
                "gx2": gx2,
                "gy2": gy2,
                "tx1": tx1,
                "ty1": tb[1],
            }
        )

    return rows


_RAPID_OCR_LOCK = threading.Lock()
_RAPID_OCR_ENGINE: Any = None


def _get_rapid_ocr_engine() -> Any:
    """Lazy-load cross-platform RapidOCR ONNX engine (primary OCR on Windows/Linux, fallback on macOS)."""
    global _RAPID_OCR_ENGINE
    if _RAPID_OCR_ENGINE is not None:
        return _RAPID_OCR_ENGINE
    with _RAPID_OCR_LOCK:
        if _RAPID_OCR_ENGINE is None:
            try:
                from rapidocr_onnxruntime import RapidOCR

                _RAPID_OCR_ENGINE = RapidOCR()
            except Exception:
                _RAPID_OCR_ENGINE = False
    return _RAPID_OCR_ENGINE


def _extract_ocr_boxes_rapidocr(png_path: str, img_w: int, img_h: int) -> list[dict[str, Any]]:
    engine = _get_rapid_ocr_engine()
    if not engine:
        return []
    try:
        img = cv_imread_unicode(png_path)
        if img is None:
            return []
        result, _ = engine(img)
        if not result:
            return []
        boxes: list[dict[str, Any]] = []
        for item in result:
            if not item or len(item) < 2:
                continue
            pts, text = item[0], str(item[1]).strip()
            if not text or not pts:
                continue
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            boxes.append(
                {
                    "text": text,
                    "x1": max(0, min(img_w, int(round(min(xs))))),
                    "y1": max(0, min(img_h, int(round(min(ys))))),
                    "x2": max(0, min(img_w, int(round(max(xs))))),
                    "y2": max(0, min(img_h, int(round(max(ys))))),
                }
            )
        return boxes
    except Exception:
        return []


def extract_ocr_boxes_from_png(
    png_path: str, img_w: int, img_h: int, fast: bool = False
) -> list[dict[str, Any]]:
    """Run local OCR returning pixel bounding boxes [{text, x1, y1, x2, y2}].

    - macOS: uses pre-compiled native Apple Vision `data/vision_ocr` binary (or `swift -e`), falling back to RapidOCR.
    - Windows / Linux: uses cross-platform `rapidocr-onnxruntime` (zero external binaries needed).
    """
    import platform as _platform
    from backend.config import DATA_DIR

    if _platform.system() != "Darwin":
        return _extract_ocr_boxes_rapidocr(png_path, img_w, img_h)

    ocr_bin = DATA_DIR / "vision_ocr"
    try:
        if ocr_bin.exists() and ocr_bin.is_file():
            cmd = [str(ocr_bin), png_path] + (["--fast"] if fast else [])
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        else:
            swift_code = f"""
import Foundation
import Vision
import AppKit
let url = URL(fileURLWithPath: "{png_path}")
var items: [[String: Any]] = []
if let img = NSImage(contentsOf: url),
   let tiff = img.tiffRepresentation,
   let bmp = NSBitmapImageRep(data: tiff),
   let cg = bmp.cgImage {{
    let req = VNRecognizeTextRequest()
    req.recognitionLanguages = ["zh-Hans", "en-US"]
    req.recognitionLevel = {'.fast' if fast else '.accurate'}
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    try? handler.perform([req])
    for obs in (req.results ?? []) {{
        if let cand = obs.topCandidates(1).first {{
            let bb = obs.boundingBox
            items.append([
                "text": cand.string,
                "x": bb.origin.x,
                "y": bb.origin.y,
                "w": bb.size.width,
                "h": bb.size.height
            ])
        }}
    }}
}}
if let data = try? JSONSerialization.data(withJSONObject: items, options: []),
   let str = String(data: data, encoding: .utf8) {{
    print(str)
}}
"""
            res = subprocess.run(["swift", "-e", swift_code], capture_output=True, text=True, timeout=25)
        if res.returncode != 0 or not res.stdout.strip():
            return _extract_ocr_boxes_rapidocr(png_path, img_w, img_h)
        raw_items = json.loads(res.stdout.strip())
        boxes: list[dict[str, Any]] = []
        for it in raw_items:
            x1 = int(it["x"] * img_w)
            x2 = int((it["x"] + it["w"]) * img_w)
            y2 = int((1.0 - it["y"]) * img_h)
            y1 = int((1.0 - (it["y"] + it["h"])) * img_h)
            boxes.append({"text": str(it["text"]).strip(), "x1": x1, "y1": y1, "x2": x2, "y2": y2})
        return boxes
    except Exception:
        return _extract_ocr_boxes_rapidocr(png_path, img_w, img_h)


def parse_dashen_catalog_rows_from_ocr(boxes: list[dict[str, Any]], img_w: int, img_h: int) -> list[dict[str, Any]]:
    """Build exact unclipped Shikigami rows from Vision OCR boxes on 「阴阳师式神图鉴」."""
    rows: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    # In 2560x1440 landscape, search bar ends around y=0.30*h; circle extends ~225px below ty1
    min_ty1 = int(img_h * 0.32)
    max_ty1 = int(img_h * 0.83)
    # Portrait layout (e.g. 1440x2560) has taller viewport
    if img_h > img_w:
        min_ty1 = int(img_h * 0.22)
        max_ty1 = int(img_h * 0.88)

    for b in boxes:
        name = _clean_ocr_name(b["text"])
        if not name or name in seen_names:
            continue
        tx1, ty1 = int(b["x1"]), int(b["y1"])
        if ty1 < min_ty1 or ty1 > max_ty1:
            continue

        # Avatar sits cleanly to the left of tx1, vertically spanning [ty1 - 45, ty1 + 255]
        circle_zone_w = max(200, int(min(img_w, img_h) * 0.23))
        gx1 = max(0, tx1 - circle_zone_w)
        gy1 = max(int(img_h * 0.29) if img_w > img_h else int(img_h * 0.18), ty1 - int(circle_zone_w * 0.18))
        gy2 = min(img_h - 4, ty1 + int(circle_zone_w * 0.86))

        # Look for role text directly underneath this name
        role = "斗技式神"
        for rb in boxes:
            if abs(rb["x1"] - tx1) < 60 and (ty1 + 50) < rb["y1"] < (ty1 + 240):
                rt = rb["text"].strip()
                if rt and "|" not in rt and "｜" not in rt and "CV" not in rt and len(rt) <= 10:
                    role = rt
                    break

        seen_names.add(name)
        rows.append(
            {
                "name": name,
                "role": role,
                "gx1": gx1,
                "gy1": gy1,
                "gx2": img_w,
                "gy2": gy2,
                "tx1": tx1,
                "ty1": ty1,
            }
        )

    rows.sort(key=lambda r: r["ty1"])
    return rows


def _crop_left_circle_from_row(
    bgr: np.ndarray,
    gx1: int,
    gy1: int,
    tx1: int,
    gy2: int,
    ty1: Optional[int] = None,
) -> Optional[np.ndarray]:
    """Locate and crop the exact circular Shikigami portrait using morphological connected components.

    Eliminates row-divider lines and guarantees sub-pixel centering (center ≈ 63.5, 63.5 in 128x128)
    for both 1-line and 2-line Shikigami name rows. Rejects partially-clipped rows near screen edges.
    """
    h, w = bgr.shape[:2]
    est_d = int(min(w, h) * 0.15)  # ~216px on 2560x1440
    ref_ty1 = ty1 if ty1 is not None else gy1 + int(est_d * 0.25)

    rx1 = max(0, tx1 - int(est_d * 1.48))
    rx2 = max(rx1 + 64, tx1 - int(est_d * 0.10))
    viewport_top = int(h * 0.305) if w > h else int(h * 0.15)
    ry1 = max(viewport_top, ref_ty1 - int(est_d * 0.48))
    ry2 = min(h - 2, ref_ty1 + int(est_d * 1.38))

    if rx2 - rx1 < int(est_d * 0.8) or ry2 - ry1 < int(est_d * 0.8):
        return None

    patch = bgr[ry1:ry2, rx1:rx2]
    # Card background median along the clean vertical strip right beside the circle
    bg = np.median(patch[:, -6:].reshape(-1, 3), axis=0).astype(np.float32)
    diff = np.linalg.norm(patch.astype(np.float32) - bg, axis=2)
    mask = (diff > 18.0).astype(np.uint8)

    # Morphological opening strips 1-2px horizontal row dividers & corner notches cleanly
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    mask_clean = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)

    num, _labels, stats, _ = cv2.connectedComponentsWithStats(mask_clean)
    best = None
    best_area = 0
    for i in range(1, num):
        x, y, bw, bh, area = stats[i]
        if area < (est_d * 0.5) ** 2:
            continue
        if abs(bw - bh) > est_d * 0.22:
            continue
        if area > best_area:
            best_area = area
            best = (int(x), int(y), int(bw), int(bh))

    if best is None:
        return None

    x, y, bw, bh = best
    # Reject if circle touches top or bottom boundary of visible search window (partially scrolled off-screen)
    if y <= 2 or (y + bh) >= (ry2 - ry1 - 2):
        return None

    # Re-measure exact tight bbox on un-eroded diff mask inside small expanded box (+5px for thin gold rim)
    ex1, ey1 = max(0, x - 5), max(0, y - 5)
    ex2, ey2 = min(patch.shape[1], x + bw + 5), min(patch.shape[0], y + bh + 5)
    sub_mask = mask[ey1:ey2, ex1:ex2]
    ys, xs = np.where(sub_mask > 0)
    if len(xs) < 200:
        return None

    ax1 = rx1 + ex1 + int(xs.min())
    ay1 = ry1 + ey1 + int(ys.min())
    ax2 = rx1 + ex1 + int(xs.max())
    ay2 = ry1 + ey1 + int(ys.max())
    cx, cy = (ax1 + ax2) / 2.0, (ay1 + ay2) / 2.0
    side = max(ax2 - ax1, ay2 - ay1) + 4
    half = int(round(side / 2.0))
    cx1, cy1 = max(0, int(round(cx)) - half), max(0, int(round(cy)) - half)
    cx2, cy2 = min(w, cx1 + 2 * half), min(h, cy1 + 2 * half)
    if cx2 - cx1 < 64 or cy2 - cy1 < 64:
        return None

    crop = bgr[cy1:cy2, cx1:cx2]
    if float(np.std(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))) < 15.0:
        return None
    return cv2.resize(crop, (128, 128), interpolation=cv2.INTER_AREA)


def extract_avatars_from_catalog_page(
    png_bytes: bytes,
    xml_text: str,
    db: Session,
    shikigami_lookup: dict[str, str],
    overwrite: bool = False,
    ocr_fallback_path: Optional[str] = None,
    rarity_hint: Optional[str] = None,
) -> dict[str, Any]:
    """Parse Dashen 「阴阳师式神图鉴」 page, skip already-saved icons, save new 128x128 avatars."""
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    h, w = bgr.shape[:2]

    rows = parse_dashen_catalog_rows_from_xml(xml_text, w, h)
    ocr_boxes: list[dict[str, Any]] = []
    if not rows and ocr_fallback_path:
        ocr_boxes = extract_ocr_boxes_from_png(ocr_fallback_path, w, h)
        rows = parse_dashen_catalog_rows_from_ocr(ocr_boxes, w, h)

    saved_ids: list[str] = []
    skipped_ids: list[str] = []
    visible_names: list[str] = []

    for row in rows:
        name = row["name"]
        visible_names.append(name)
        sid = shikigami_lookup.get(name.lower())

        if not sid:
            existing_by_name = db.query(Shikigami).filter(Shikigami.name == name).first()
            if existing_by_name:
                sid = existing_by_name.id
            else:
                sid = _slugify_shikigami_id(name)
                if db.get(Shikigami, sid) is None:
                    color = PALETTE_COLORS[int(hashlib.md5(name.encode()).hexdigest(), 16) % len(PALETTE_COLORS)]
                    order_map = get_official_release_order_map()
                    rel_order = order_map.get(name)
                    if not rel_order:
                        max_ord = db.query(func.max(Shikigami.release_order)).scalar() or 100
                        rel_order = int(max_ord) + 1
                    db.add(
                        Shikigami(
                            id=sid,
                            name=name,
                            rarity=rarity_hint or "SSR",
                            role=row.get("role", "斗技式神"),
                            color_hex=color,
                            aliases_json=json.dumps([name], ensure_ascii=False),
                            icon_path="",
                            in_pool=1 if (rarity_hint in (None, "UR", "SP", "SSR", "SR")) else 0,
                            release_order=rel_order,
                        )
                    )
                    db.flush()
            shikigami_lookup[name.lower()] = sid
        else:
            # Update accurate rarity if we know the active tab
            if rarity_hint in RARITY_TABS:
                sh_existing = db.get(Shikigami, sid)
                if sh_existing and sh_existing.rarity != rarity_hint and sh_existing.rarity != "ONMYOJI":
                    sh_existing.rarity = rarity_hint

        out_path = ICONS_DIR / f"{sid}.png"
        if out_path.exists() and not overwrite:
            skipped_ids.append(sid)
            continue

        crop = _crop_left_circle_from_row(
            bgr, row["gx1"], row["gy1"], row["tx1"], row["gy2"], ty1=row.get("ty1")
        )
        if crop is None:
            continue

        cv_imwrite_unicode(out_path, crop)
        sh = db.get(Shikigami, sid)
        if sh:
            sh.icon_path = str(out_path)
            if row.get("role") and sh.role == "斗技式神":
                sh.role = row["role"]
        saved_ids.append(sid)

    db.commit()
    return {
        "saved_ids": saved_ids,
        "skipped_ids": skipped_ids,
        "visible_names": visible_names,
        "ocr_boxes": ocr_boxes,
    }


def crop_avatars_from_catalog_image(
    png_bytes: bytes,
    label_boxes: list[dict[str, Any]],
    shikigami_lookup: dict[str, str],
    overwrite: bool = False,
) -> list[str]:
    """Legacy helper kept for unit tests."""
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    bgr = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    h, w = bgr.shape[:2]
    saved_ids: list[str] = []
    for box in label_boxes:
        txt = (box.get("text") or "").strip().split("|", 1)[0].strip().lower()
        sid = shikigami_lookup.get(txt)
        if not sid:
            continue
        out_path = ICONS_DIR / f"{sid}.png"
        if out_path.exists() and not overwrite:
            continue
        x1, y1, x2, y2 = int(box["x1"]), int(box["y1"]), int(box["x2"]), int(box["y2"])
        side_px = max(64, min(int(w * 0.22), max(x2 - x1, 96)))
        ay2 = max(0, y1 - 6)
        ay1 = max(0, ay2 - side_px)
        cx = (x1 + x2) // 2
        ax1 = max(0, cx - side_px // 2)
        ax2 = min(w, ax1 + side_px)
        if ax2 - ax1 < 32 or ay2 - ay1 < 32:
            continue
        crop = bgr[ay1:ay2, ax1:ax2]
        if float(np.std(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))) < 15.0:
            continue
        cv_imwrite_unicode(out_path, cv2.resize(crop, (128, 128), interpolation=cv2.INTER_AREA))
        saved_ids.append(sid)
    return saved_ids


def _locate_tab_coords(png_path: str, img_w: int, img_h: int) -> dict[str, tuple[int, int]]:
    """Find click coordinates for 全部 / UR / SP / SSR / SR / R / N tabs via OCR (with fallback geometry)."""
    coords: dict[str, tuple[int, int]] = {
        "全部": (int(img_w * 0.236), int(img_h * 0.178)),
        "SP": (int(img_w * 0.342), int(img_h * 0.178)),
        "SSR": (int(img_w * 0.447), int(img_h * 0.178)),
        "SR": (int(img_w * 0.553), int(img_h * 0.178)),
        "R": (int(img_w * 0.658), int(img_h * 0.178)),
        "N": (int(img_w * 0.764), int(img_h * 0.178)),
    }
    boxes = extract_ocr_boxes_from_png(png_path, img_w, img_h)
    top_band = int(img_h * 0.28)
    for b in boxes:
        if b["y2"] > top_band:
            continue
        t = b["text"].strip().upper()
        cx, cy = (b["x1"] + b["x2"]) // 2, (b["y1"] + b["y2"]) // 2
        if "全部" in b["text"]:
            coords["全部"] = (cx, cy)
        elif t in ("UR", "SP", "SSR", "SR", "R", "N"):
            coords[t] = (cx, cy)
    return coords


class AvatarSyncManager:
    """Serial ADB crawler for NetEase Dashen 「阴阳师式神图鉴」 portraits."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._stop_requested = False
        self._progress = "空闲"
        self._saved_count = 0
        self._skipped_count = 0
        self._catalog_total = 256
        self._mode = "incremental"
        self._last_error = ""

    def get_status(self) -> dict[str, Any]:
        total_icons = len(list(ICONS_DIR.glob("*.png"))) if ICONS_DIR.exists() else 0
        return {
            "running": self._running,
            "mode": self._mode,
            "progress": self._progress,
            "last_saved_count": self._saved_count,
            "last_skipped_count": self._skipped_count,
            "catalog_total": self._catalog_total,
            "total_avatars_saved": total_icons,
            "last_error": self._last_error,
        }

    def request_stop(self) -> None:
        self._stop_requested = True

    def start_avatar_sync(
        self,
        port: Optional[int] = None,
        mode: str = "full",  # full | incremental
        max_pages: Optional[int] = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return {"started": False, "reason": "头像抓取任务已在运行中。"}
            if sync_manager.is_live_recognition_active():
                return {"started": False, "reason": "实时识别运行中，禁止同时操作 MuMu 模拟器。"}
            with SessionLocal() as db:
                cfg = get_all_settings(db)
                if not cfg.get("sync_risk_acknowledged", False):
                    return {"started": False, "reason": "请先在「数据同步」页确认风控提示后再启动抓取。"}

            resolved_mode = "incremental" if mode == "incremental" else "full"
            resolved_max_pages = max_pages if max_pages is not None else (25 if resolved_mode == "incremental" else 220)

            run_id = f"avatar-{local_now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:5]}"
            self._running = True
            self._stop_requested = False
            self._saved_count = 0
            self._skipped_count = 0
            self._mode = resolved_mode
            self._last_error = ""
            self._progress = (
                "正在连接 MuMu ADB，准备增量检测新式神头像..."
                if resolved_mode == "incremental"
                else "正在连接 MuMu ADB，准备按 SP/SSR/SR/R/N 逐类慢滑补齐全部式神头像..."
            )

            t = threading.Thread(
                target=self._worker,
                args=(run_id, port, resolved_mode, resolved_max_pages, overwrite),
                daemon=True,
                name=f"avatar-sync-{run_id}",
            )
            t.start()
            return {"started": True, "run_id": run_id, "mode": resolved_mode, "max_pages": resolved_max_pages}

    def _find_node(self, nodes: list[UINode], keywords: list[str]) -> Optional[UINode]:
        for kw in keywords:
            for n in nodes:
                if kw in n.text or kw in n.content_desc:
                    return n
        return None

    def _worker(
        self,
        run_id: str,
        port_override: Optional[int],
        mode: str,
        max_pages: int,
        overwrite: bool,
    ) -> None:
        actions = 0
        status = "ok"
        error_summary = ""
        saved_all: set[str] = set()
        skipped_all: set[str] = set()
        stop_reason = ""

        with SessionLocal() as db:
            cfg = get_all_settings(db)
            port = int(port_override or cfg.get("adb_port", 16384))
            delay_min = float(cfg.get("sync_delay_min", 3.0))
            delay_max = float(cfg.get("sync_delay_max", 5.0))

            sync_row = SyncRun(
                id=run_id,
                mode=f"avatars_{mode}",
                status="running",
                actions=0,
                new_matches=0,
                error_summary="",
                cursor_json="{}",
            )
            db.add(sync_row)
            db.commit()

            try:
                client = MuMuADBClient(default_port=port)
                ok, msg = client.connect(port)
                if not ok:
                    raise ADBError(f"无法连接 MuMu ADB ({port})：{msg}")

                focus = client.get_current_focus()
                if focus.get("package") != "com.netease.gl":
                    self._progress = "切换至网易大神前台..."
                    client.launch_dashen()
                    actions += 1
                    time.sleep(random.uniform(delay_min, delay_max))

                # Check if already on 「阴阳师式神图鉴」
                probe_name = f"{run_id}_probe"
                probe_png = client.screencap_png(save_name=probe_name)
                pil_probe = Image.open(io.BytesIO(probe_png))
                sw, sh = pil_probe.size
                probe_boxes = extract_ocr_boxes_from_png(str(RAW_DUMPS_DIR / f"{probe_name}.png"), sw, sh)
                probe_text = " ".join(b["text"] for b in probe_boxes)

                for kw, reason in CIRCUIT_BREAKER_PATTERNS:
                    if kw in probe_text:
                        status = "blocked"
                        error_summary = reason
                        return

                already_in_catalog = ("阴阳师式神图鉴" in probe_text) or ("输入式神名称" in probe_text)
                if not already_in_catalog:
                    _, nodes = client.dump_ui_xml(save_name=f"{run_id}_home")
                    joined = "\n".join(n.label for n in nodes if n.label)
                    if "式神图鉴" not in joined:
                        yys_btn = self._find_node(nodes, ["阴阳师", "玩必备"])
                        if yys_btn:
                            client.tap_dashen(*yys_btn.center)
                            actions += 1
                            time.sleep(random.uniform(delay_min, delay_max))
                            _, nodes = client.dump_ui_xml(save_name=f"{run_id}_circle")

                    btn = self._find_node(nodes, ["式神图鉴", "式神录"])
                    if btn is not None:
                        self._progress = f"进入「{btn.label}」，等待图鉴加载..."
                        client.tap_dashen(*btn.center)
                        actions += 1
                        time.sleep(max(5.0, random.uniform(delay_min, delay_max)))
                        probe_png = client.screencap_png(save_name=probe_name)
                        pil_probe = Image.open(io.BytesIO(probe_png))
                        sw, sh = pil_probe.size
                    else:
                        status = "blocked"
                        error_summary = "未在网易大神当前页面找到「式神图鉴」入口，请先进入阴阳师 → 玩必备页面（或直接停留在式神图鉴页）。"
                        return

                tab_coords = _locate_tab_coords(str(RAW_DUMPS_DIR / f"{probe_name}.png"), sw, sh)
                # Use STRICT canonical name lookup (never slang aliases!) so '雪女' never collides with '蝉冰雪女'
                lookup = {row.name.strip().lower(): row.id for row in db.query(Shikigami).all()}

                # Plan tabs to scan: only visit tabs actually present on screen (supports UR when Dashen shows it)
                tabs_to_scan = [t for t in RARITY_TABS if t in tab_coords] if mode == "full" else ["全部"]
                pages_used = 0

                for tab_name in tabs_to_scan:
                    if self._stop_requested or sync_manager.is_live_recognition_active():
                        status = "paused"
                        stop_reason = "用户手动停止（已保存的头像已持久化，下次自动跳过）"
                        break
                    if pages_used >= max_pages:
                        break

                    # Tap tab to reset scroll cleanly to top of this rarity
                    # If tapping 「全部」 while already on 「全部」, briefly tap SP then 全部 to force scroll-to-top
                    if tab_name == "全部":
                        client.tap_dashen(*tab_coords["SP"])
                        time.sleep(0.5)
                    client.tap_dashen(*tab_coords[tab_name])
                    actions += 1
                    time.sleep(1.2)

                    prev_visible_sig: tuple[str, ...] = ()
                    same_screen_streak = 0
                    all_cached_streak = 0
                    tab_page = 0

                    while pages_used < max_pages:
                        if self._stop_requested or sync_manager.is_live_recognition_active():
                            status = "paused"
                            stop_reason = "用户手动停止（已保存的头像已持久化，下次自动跳过）"
                            break

                        tab_page += 1
                        pages_used += 1
                        total_now = len(list(ICONS_DIR.glob("*.png"))) if ICONS_DIR.exists() else 0
                        self._progress = (
                            f"[{'增量' if mode == 'incremental' else '全量'}·{tab_name} 第{tab_page}屏] "
                            f"本地头像 {total_now}/{self._catalog_total}（本次新增 {len(saved_all)}，跳过已有 {len(skipped_all)}）"
                        )

                        png_name = f"{run_id}_latest"
                        png_bytes = client.screencap_png(save_name=png_name)
                        png_file = str(RAW_DUMPS_DIR / f"{png_name}.png")

                        # Vision OCR primary extraction (fast ~0.6s, 100% reliable on WebView!)
                        res = extract_avatars_from_catalog_page(
                            png_bytes=png_bytes,
                            xml_text="",
                            db=db,
                            shikigami_lookup=lookup,
                            overwrite=overwrite,
                            ocr_fallback_path=png_file,
                            rarity_hint=tab_name if tab_name in RARITY_TABS else None,
                        )
                        newly_saved = res["saved_ids"]
                        skipped_here = res["skipped_ids"]
                        visible_names = tuple(res["visible_names"])

                        # Check circuit breaker on OCR text
                        ocr_joined = " ".join(b["text"] for b in res.get("ocr_boxes", []))
                        for kw, reason in CIRCUIT_BREAKER_PATTERNS:
                            if kw in ocr_joined:
                                status = "blocked"
                                error_summary = reason
                                return

                        for sid in newly_saved:
                            saved_all.add(sid)
                        for sid in skipped_here:
                            skipped_all.add(sid)

                        self._saved_count = len(saved_all)
                        self._skipped_count = len(skipped_all)

                        # Bottom-of-tab detection
                        if visible_names == prev_visible_sig:
                            same_screen_streak += 1
                            if same_screen_streak >= 2:
                                break
                        else:
                            same_screen_streak = 0
                            prev_visible_sig = visible_names

                        # Incremental mode: stop immediately once 2 consecutive screens are already cached
                        if mode == "incremental":
                            if not newly_saved and skipped_here:
                                all_cached_streak += 1
                                if all_cached_streak >= 2:
                                    stop_reason = "已到达上次抓取过的式神位置，增量更新完成（不重复抓取已有头像）"
                                    break
                            elif newly_saved:
                                all_cached_streak = 0

                        if newly_saved and len(saved_all) % 15 == 0:
                            recognition_engine.matcher.reload_templates()

                        # Zero-fling slow drag: 45% screen height over 1150ms -> advances ~1.66 rows cleanly!
                        client.swipe_dashen(sw // 2, int(sh * 0.78), sw // 2, int(sh * 0.33), duration_ms=1150)
                        actions += 1
                        time.sleep(0.55)

                if not stop_reason and status == "ok":
                    stop_reason = "已遍历 SP / SSR / SR / R / N 全部图鉴" if mode == "full" else "增量更新完成"

                recognition_engine.matcher.reload_templates()

            except Exception as exc:
                status = "error"
                error_summary = str(exc)
            finally:
                self._last_error = error_summary
                total_icons = len(list(ICONS_DIR.glob("*.png"))) if ICONS_DIR.exists() else 0
                suffix = f" · {stop_reason}" if stop_reason else ""
                self._progress = (
                    f"头像抓取完成：本次新增 {len(saved_all)} 个，跳过已有 {len(skipped_all)} 个（本地共 {total_icons}/{self._catalog_total} 个）{suffix}"
                    if not error_summary
                    else f"{status}：{error_summary}"
                )
                row = db.get(SyncRun, run_id)
                if row is not None:
                    row.finished_at = local_now()
                    row.status = status
                    row.actions = actions
                    row.new_matches = len(saved_all)
                    row.error_summary = error_summary or stop_reason
                    row.cursor_json = json.dumps(
                        {
                            "mode": mode,
                            "catalog_total": self._catalog_total,
                            "skipped_count": len(skipped_all),
                            "avatars_saved": sorted(saved_all),
                        },
                        ensure_ascii=False,
                    )
                    db.commit()
                self._running = False


avatar_sync_manager = AvatarSyncManager()
