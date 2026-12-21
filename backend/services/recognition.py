"""Real-time screen recognition engine & automated BP/Battle/Settlement state machine (PLAN-v0.4 §2).

Skin-independent architecture calibrated on real Onmyoji 名士/大名士 BP screens:
1. Vertical Nameplate OCR (primary for Ally & Enemy Picks — 100% skin-independent!):
   - Reads the vertical white scroll nameplate beside the selected/revealed Shikigami (e.g. 「荒骷髅」, 「灼华桃花妖」),
     segments stacked CJK characters horizontally for macOS Apple Vision OCR, and binds the exact Shikigami name
     to the newly locked top-bar slot regardless of equipped 典藏/臻藏/花合战 skins — AND auto-saves that skin
     crop into `data/icons_skins/` for permanent future recognition.
2. Dedicated Ban Circle Detector (skin-free!):
   - Anchors directly on the vivid red ⊘ prohibition badge on the left/right edges (or configured Ban ROI)
     and matches the base circular avatar with a top-right ⊘ exclusion mask.
3. Dual-Template + Awakened/Skin Visual Matcher (fallback when joining mid-BP).
4. Phase-gated lifecycle: idle -> ban / draft -> battle (locks board) -> settlement (auto-saves win/loss to 「对局历史」).

Strictly read-only on the game: NEVER clicks, taps, or injects into Onmyoji.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image
from sqlalchemy.orm import Session

from backend.config import ICONS_BATTLE_DIR, ICONS_DIR, ICONS_SKINS_DIR, RAW_DUMPS_DIR
from backend.db.database import SessionLocal
from backend.db.models import DraftAction, Match, MatchPlayer, Shikigami, local_now
from backend.services.dashen_sync import sync_manager
from backend.services.image_io import cv_imread_unicode, cv_imwrite_unicode
from backend.services.settings_service import get_setting
from backend.services.stats_engine import recompute_stats_daily


LOW_CONFIDENCE_THRESHOLD = 0.68
MIN_ACCEPT_CONFIDENCE = 0.54
MIN_TOP2_MARGIN = 0.035
MIN_BAN_CONFIDENCE = 0.56
MIN_BAN_MARGIN = 0.040
EMPTY_SLOT_STD_THRESHOLD = 14.0
DIMMED_SLOT_BRIGHTNESS_THRESHOLD = 125.0

BAN_PHASE_KEYWORDS = (
    "禁用",
    "禁选",
    "选择禁用",
    "禁用式神",
    "禁止上阵",
    "双方禁用",
    "禁用阶段",
    "已禁用",
    "BAN",
    "ban",
)
PICK_PHASE_KEYWORDS = (
    "拖动选择上阵式神",
    "对方已确定",
    "对方选择中",
    "对方正在选择",
    "我方正在选择",
    "请等待对方",
    "翻牌",
    "选将",
    "出战",
    "选择出战",
    "锁定阵容",
    "准备",
    "我方回合",
    "对方回合",
    "替补",
    "自动上阵",
    "布阵",
    "选择式神",
    "上阵",
    "更换",
    "预设",
    "确定",
    "已确",
    "已确定",
    "确认",
    "双方确认",
    "选择阴阳师",
    "阴阳师",
)
BATTLE_START_KEYWORDS = (
    "战斗开始",
    "开战",
    "自动",
    "手动",
    "普攻",
    "妖术",
    "鬼火",
    "1倍",
    "2倍",
    "3倍",
    "回合",
    "认输",
    "退出战斗",
)
WIN_SETTLEMENT_KEYWORDS = (
    "大获全胜",
    "斗技胜利",
    "战斗胜利",
    "获得胜利",
    "段位提升",
    "晋级",
    "胜利",
)
LOSE_SETTLEMENT_KEYWORDS = (
    "战斗失败",
    "斗技失败",
    "再接再厉",
    "惜败",
    "胜败乃兵家常事",
    "失败",
)
SETTLEMENT_CONTEXT_KEYWORDS = (
    "点击屏幕继续",
    "点击任意处继续",
    "继续",
    "伤害统计",
    "战斗数据",
    "积分",
    "星级",
    "段位",
    "荣誉",
    "分享战绩",
)
LOBBY_EXIT_KEYWORDS = (
    "开始匹配",
    "匹配中",
    "匹配对手",
    "町中",
    "庭院",
    "式神录",
    "御魂",
    "探索",
    "商店",
    "结界突破",
    "名士录",
    "斗技战绩",
    "本周战绩",
    "游戏中心",
    "网易大神",
)


@dataclass
class SlotState:
    shikigami_id: Optional[str] = None
    confidence: float = 0.0
    low_confidence: bool = False
    manual_override: bool = False
    candidate_id: Optional[str] = None
    stable_count: int = 0
    locked_by_nameplate: bool = False

    def to_dict(self, name_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
        info = name_map.get(self.shikigami_id, {}) if self.shikigami_id else {}
        return {
            "shikigami_id": self.shikigami_id,
            "name": info.get("name", ""),
            "rarity": info.get("rarity", ""),
            "color_hex": info.get("color_hex", "#64748b"),
            "confidence": round(self.confidence, 3),
            "low_confidence": self.low_confidence,
            "manual_override": self.manual_override,
        }


def read_vertical_nameplate(
    game_bgr: np.ndarray,
    all_shikigami: list[tuple[str, str]],
    side: str = "ally",
) -> tuple[Optional[tuple[str, str]], str]:
    """Read Onmyoji's vertical parchment nameplate (e.g. 「荒骷髅」, 「灼华桃花妖」) — 100% skin-independent!

    Locates the cream parchment interior, segments stacked dark-ink CJK characters vertically,
    re-arranges them horizontally on a clean strip, runs compiled macOS Vision OCR, and matches
    against the Shikigami catalog (exact substring first, then 1-char calligraphy-tolerant fuzzy).
    """
    from backend.services.avatar_sync import extract_ocr_boxes_from_png

    if game_bgr is None or game_bgr.size == 0 or not all_shikigami:
        return None, ""
    h, w = game_bgr.shape[:2]

    if side == "ally":
        band = game_bgr[int(h * 0.20) : int(h * 0.54), int(w * 0.118) : int(w * 0.180)]
    else:
        # Real Onmyoji 16:9 layout places enemy vertical nameplate just right of center (x=0.518..0.580)
        band = game_bgr[int(h * 0.20) : int(h * 0.54), int(w * 0.518) : int(w * 0.580)]
    if band.size == 0:
        return None, ""

    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    bh, bw = gray.shape

    # Locate bright cream inner parchment columns (excludes dark brown scroll frame; tolerant of dense CJK ink)
    col_bright = (gray[int(bh * 0.22) : int(bh * 0.82), :] > 175).mean(axis=0)
    cream_cols = np.where(col_bright > 0.45)[0]
    if len(cream_cols) < max(12, int(bw * 0.16)):
        return None, ""
    x1, x2 = int(cream_cols.min()) + 2, int(cream_cols.max()) - 2
    if x2 - x1 < 10:
        return None, ""

    inner = band[:, x1:x2]
    ig = gray[:, x1:x2]
    ih, iw = ig.shape

    row_bright = (ig > 180).mean(axis=1)
    cream_rows = np.where(row_bright > 0.48)[0]
    if len(cream_rows) < 20:
        return None, ""
    # Trim top rarity badge (SSR/SP/UR) and bottom pointed scroll tip
    y_start = int(cream_rows.min()) + int(iw * 0.35)
    y_end = int(cream_rows.max()) - int(iw * 0.35)
    if y_end <= y_start + 15:
        return None, ""

    text_strip = ig[y_start:y_end, :]
    hsv_strip = cv2.cvtColor(inner[y_start:y_end, :], cv2.COLOR_BGR2HSV)
    # Dark calligraphy ink (low brightness + low saturation excludes colored rarity glow)
    ink = ((text_strip < 135) & (hsv_strip[:, :, 1] < 92)).astype(np.uint8)
    row_ink = ink.sum(axis=1)

    in_s, segs, ys = False, [], 0
    for y in range(len(row_ink)):
        if row_ink[y] >= 2 and not in_s:
            in_s, ys = True, y
        elif row_ink[y] < 2 and in_s:
            in_s = False
            segs.append([ys, y])
    if in_s:
        segs.append([ys, len(row_ink)])

    # Merge internal horizontal strokes belonging to the same CJK character
    merged: list[list[int]] = []
    for s0, s1 in segs:
        if merged and (s1 - merged[-1][0]) <= int(iw * 1.18) and (s0 - merged[-1][1]) <= int(iw * 0.28):
            merged[-1][1] = s1
        else:
            merged.append([s0, s1])

    char_crops: list[np.ndarray] = []
    for s0, s1 in merged:
        gh = s1 - s0
        if int(iw * 0.30) <= gh <= int(iw * 1.60):
            pad = max(3, int(iw * 0.08))
            cy1 = max(0, y_start + s0 - pad)
            cy2 = min(ih, y_start + s1 + pad)
            sub = inner[cy1:cy2, :]
            sh_c, sw_c = sub.shape[:2]
            scale = 64.0 / max(1, max(sh_c, sw_c))
            nw, nh = max(8, int(sw_c * scale)), max(8, int(sh_c * scale))
            rz = cv2.resize(sub, (nw, nh), interpolation=cv2.INTER_CUBIC)
            canvas = np.full((72, 72, 3), (232, 236, 240), dtype=np.uint8)
            oy, ox = (72 - nh) // 2, (72 - nw) // 2
            canvas[oy : oy + nh, ox : ox + nw] = rz
            char_crops.append(canvas)

    if not char_crops:
        return None, ""

    pad_side = np.full((72, 24, 3), (232, 236, 240), dtype=np.uint8)
    horiz = np.hstack([pad_side] + char_crops + [pad_side])
    horiz = cv2.copyMakeBorder(horiz, 28, 28, 0, 0, cv2.BORDER_CONSTANT, value=(232, 236, 240))
    tmp_path = str(RAW_DUMPS_DIR / f"_live_nameplate_{side}.png")
    cv_imwrite_unicode(tmp_path, horiz)

    boxes = extract_ocr_boxes_from_png(tmp_path, horiz.shape[1], horiz.shape[0], fast=False)
    boxes.sort(key=lambda b: b["x1"])
    raw_txt = "".join(b["text"] for b in boxes)
    # Normalize common calligraphy OCR confusions on Onmyoji vertical scroll font
    raw_txt = raw_txt.replace("圖", "阎").replace("閻", "阎").replace("骷", "骷")
    cjk = re.sub(r"[^一-龥·]", "", raw_txt)
    if not cjk:
        return None, ""

    # 1) Exact match (longest name first so SP names like 灼华桃花妖 win over 桃花妖)
    for sid, nm in all_shikigami:
        if len(nm) >= 2 and nm in cjk:
            return (sid, nm), cjk
    # Handle 1-char names like 泷 / 季 / 弈 / 薰 only on exact full match
    if len(cjk) == 1:
        for sid, nm in all_shikigami:
            if nm == cjk:
                return (sid, nm), cjk

    # 2) Fuzzy calligraphy-OCR tolerance (handles 1-char miss on 2-3 char names & up to 2-char miss on 4+ char SP/UR names)
    if len(cjk) >= 2:
        scored: list[tuple[float, int, str, str]] = []
        for sid, nm in all_shikigami:
            ln = len(nm)
            if ln < 2:
                continue
            max_len_diff = 1 if ln <= 3 else 2
            if abs(ln - len(cjk)) > max_len_diff:
                continue
            common = sum(1 for ch_c in nm if ch_c in cjk)
            min_common = max(2, ln - 1) if ln <= 3 else max(3, ln - 2)
            if common < min_common:
                continue
            ratio = common / float(max(ln, len(cjk)))
            min_ratio = 0.65 if ln <= 3 else 0.58
            if ratio >= min_ratio:
                scored.append((ratio, common, sid, nm))
        if scored:
            scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
            best_r, _best_c, best_sid, best_nm = scored[0]
            second_r = scored[1][0] if len(scored) > 1 else 0.0
            if best_r >= 0.65 or (best_r - second_r) >= 0.10:
                return (best_sid, best_nm), cjk

    return None, cjk


class IconTemplateMatcher:
    """Dual-template + awakened/skin + dedicated Ban-circle vectorized masked NCC matcher."""

    PATCH_SIZE = 72

    def __init__(self) -> None:
        s = self.PATCH_SIZE
        yy, xx = np.mgrid[0:s, 0:s].astype(np.float32) / float(s)
        # Pick-card mask: excludes borders, bottom 6-star bar, top-left '满' diamond, and left '契' stamp
        self.mask_bool = (
            (((xx - 0.52) ** 2 + (yy - 0.44) ** 2) <= 0.44 ** 2)
            & (yy >= 0.06)
            & (yy <= 0.74)
            & ~((xx < 0.32) & (yy < 0.34))
            & ~((xx < 0.24) & (yy < 0.62))
        )
        # Ban-circle mask: excludes outer wooden ring and top-right red ⊘ badge
        self.ban_mask_bool = (
            (((xx - 0.5) ** 2 + (yy - 0.5) ** 2) <= 0.39 ** 2)
            & ~((xx > 0.56) & (yy < 0.44))
        )
        self._shifts = [(dx, dy) for dy in (-8, -4, 0, 4, 8) for dx in (-8, -4, 0, 4, 8)]
        self._t_matrix: Optional[np.ndarray] = None
        self._t_meta: list[tuple[str, str]] = []
        self._ban_matrix: Optional[np.ndarray] = None
        self._ban_meta: list[str] = []
        self._unique_ids: set[str] = set()
        self._skin_file_count: int = 0
        self._loaded: bool = False
        self._lock = threading.Lock()

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.reload_templates()

    def _encode(self, img: np.ndarray, mask: Optional[np.ndarray] = None) -> np.ndarray:
        s = self.PATCH_SIZE
        m = self.mask_bool if mask is None else mask
        im = cv2.resize(img, (s, s), interpolation=cv2.INTER_AREA)
        v = im[m].astype(np.float32).ravel()
        v -= v.mean()
        return v / (float(np.linalg.norm(v)) + 1e-6)

    def reload_templates(self) -> int:
        vecs: list[np.ndarray] = []
        meta: list[tuple[str, str]] = []
        ban_vecs: list[np.ndarray] = []
        ban_meta: list[str] = []
        unique: set[str] = set()

        def _add(sid: str, tag: str, im: np.ndarray) -> None:
            if im is None or im.size == 0:
                return
            vecs.append(self._encode(im))
            meta.append((sid, tag))
            unique.add(sid)

        ONMYOJI_STATIC_IDS = {"seimei", "kagura", "hiromasa", "yaobikuni", "yorimitsu", "michinaga"}

        if ICONS_DIR.exists():
            for p in ICONS_DIR.glob("*.png"):
                sid = p.stem
                if sid.startswith("_") or sid in ONMYOJI_STATIC_IDS:
                    continue
                img = cv_imread_unicode(p)
                if img is None:
                    continue
                h, w = img.shape[:2]
                _add(sid, "icon", img)
                _add(sid, "icon_zoom", img[0 : int(h * 0.86), int(w * 0.07) : int(w * 0.93)])
                # Base unawakened icons are what Onmyoji uses inside Ban circles!
                ban_vecs.append(self._encode(img, self.ban_mask_bool))
                ban_meta.append(sid)

        if ICONS_BATTLE_DIR.exists():
            for p in ICONS_BATTLE_DIR.glob("*.png"):
                sid = p.stem
                if sid.startswith("_"):
                    continue
                img = cv_imread_unicode(p)
                if img is None:
                    continue
                h, w = img.shape[:2]
                _add(sid, "battle_full", img)
                _add(sid, "battle_head", img[0 : int(h * 0.78), int(w * 0.11) : int(w * 0.89)])
                ban_vecs.append(self._encode(img, self.ban_mask_bool))
                ban_meta.append(sid)

        skin_files = 0
        if ICONS_SKINS_DIR.exists():
            for p in ICONS_SKINS_DIR.glob("*.png"):
                sid = p.stem.split("__", 1)[0]
                if not sid or sid.startswith("_"):
                    continue
                img = cv_imread_unicode(p)
                if img is None:
                    continue
                h, w = img.shape[:2]
                _add(sid, "skin", img)
                _add(sid, "skin_zoom", img[0 : int(h * 0.88), int(w * 0.06) : int(w * 0.94)])
                skin_files += 1

        with self._lock:
            self._t_matrix = np.stack(vecs, axis=0) if vecs else None
            self._t_meta = meta
            self._ban_matrix = np.stack(ban_vecs, axis=0) if ban_vecs else None
            self._ban_meta = ban_meta
            self._unique_ids = unique
            self._skin_file_count = skin_files
            self._loaded = True
            return len(unique)

    @property
    def template_count(self) -> int:
        self._ensure_loaded()
        with self._lock:
            return len(self._unique_ids)

    @property
    def skin_template_count(self) -> int:
        self._ensure_loaded()
        with self._lock:
            return self._skin_file_count

    def save_template(self, shikigami_id: str, bgr_patch: np.ndarray, prefix: str = "live") -> Path:
        """Save calibrated/auto-learned in-game skin crop into data/icons_skins/ (never overwrites base avatar)."""
        ICONS_SKINS_DIR.mkdir(parents=True, exist_ok=True)
        resized = cv2.resize(bgr_patch, (128, 128), interpolation=cv2.INTER_AREA)
        sig = hashlib.md5(resized.tobytes()).hexdigest()[:8]
        out_path = ICONS_SKINS_DIR / f"{shikigami_id}__{prefix}_{sig}.png"
        if not out_path.exists():
            cv_imwrite_unicode(out_path, resized)
            self.reload_templates()
        return out_path

    def match_ban_circle(
        self, full_bgr: np.ndarray, side: str, fallback_roi: Optional[list[float]] = None
    ) -> tuple[Optional[str], float, bool]:
        """Auto-locate Ban circle via connected-component red ⊘ badge and match base avatar."""
        h, w = full_bgr.shape[:2]
        x_lo, x_hi = (int(w * 0.055), int(w * 0.115)) if side == "ally" else (int(w * 0.915), int(w * 0.975))
        y_lo, y_hi = int(h * 0.48), int(h * 0.62)
        zone = full_bgr[y_lo:y_hi, x_lo:x_hi]
        if zone.size == 0:
            return None, 0.0, False

        zb, zg, zr = zone[:, :, 0].astype(int), zone[:, :, 1].astype(int), zone[:, :, 2].astype(int)
        min_px = max(15, int(round((h / 720.0) ** 2 * 30)))

        # Two-pass connected-component red ⊘ detector: vivid red first, dimmed-overlay fallback second
        found_badge: Optional[tuple[int, float, float]] = None
        for r_min, diff_min in ((145, 75), (105, 55)):
            rm = ((zr > r_min) & ((zr - zg) > diff_min) & ((zr - zb) > diff_min)).astype(np.uint8)
            num_l, _labels, stats, centroids = cv2.connectedComponentsWithStats(rm, connectivity=8)
            best_c: Optional[tuple[int, float, float]] = None
            for lid in range(1, num_l):
                area = int(stats[lid, cv2.CC_STAT_AREA])
                cw = int(stats[lid, cv2.CC_STAT_WIDTH])
                ch = int(stats[lid, cv2.CC_STAT_HEIGHT])
                if area >= min_px and 0.55 <= (cw / max(1, ch)) <= 1.80:
                    if best_c is None or area > best_c[0]:
                        best_c = (area, float(centroids[lid][0]), float(centroids[lid][1]))
            if best_c is not None:
                found_badge = best_c
                break

        if found_badge is None:
            return None, 0.0, False

        _area, cx_l, cy_l = found_badge
        rx = x_lo + cx_l
        ry = y_lo + cy_l
        # Calibrated inner Ban avatar circle diameter (0.072*H) relative to red ⊘ badge center
        circ_d = max(36, int(round(h * 0.072)))
        cx = int(rx - circ_d * 0.28)
        cy = int(ry + circ_d * 0.32)
        bx1 = max(0, min(w - circ_d, cx - circ_d // 2))
        by1 = max(0, min(h - circ_d, cy - circ_d // 2))
        patch = full_bgr[by1 : by1 + circ_d, bx1 : bx1 + circ_d]
        if patch is None or patch.size == 0:
            return None, 0.0, False

        # Reject empty dark brown tomoe placeholder circle shown before Ban finishes (std ~11, p90_v ~85 vs filled std ~75, p90_v ~230)
        p_gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        p_v = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)[:, :, 2]
        if float(p_gray.std()) < 24.0 or float(np.percentile(p_v, 90)) < 120.0:
            return None, 0.0, False

        self._ensure_loaded()
        with self._lock:
            b_mat = self._ban_matrix
            b_meta = self._ban_meta
        if b_mat is None or not b_meta:
            return None, 0.25, True

        s = self.PATCH_SIZE
        c = cv2.resize(patch, (s, s), interpolation=cv2.INTER_AREA)
        q_vecs = []
        for dx, dy in self._shifts:
            sh = c if (dx == 0 and dy == 0) else cv2.warpAffine(
                c, np.float32([[1, 0, dx], [0, 1, dy]]), (s, s), borderMode=cv2.BORDER_REPLICATE
            )
            v = sh[self.ban_mask_bool].astype(np.float32).ravel()
            v -= v.mean()
            q_vecs.append(v / (float(np.linalg.norm(v)) + 1e-6))

        scores = (b_mat @ np.stack(q_vecs, axis=0).T).max(axis=1)
        per_sid: dict[str, float] = {}
        for sc, sid in zip(scores, b_meta):
            fsc = float(sc)
            if sid not in per_sid or fsc > per_sid[sid]:
                per_sid[sid] = fsc

        ranked = sorted(per_sid.items(), key=lambda x: x[1], reverse=True)
        if not ranked:
            return None, 0.0, True
        best_id, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else 0.0
        conf = max(0.0, min(1.0, best_score))
        if conf < MIN_BAN_CONFIDENCE or (best_score - second_score) < MIN_BAN_MARGIN:
            return None, conf, True
        return best_id, conf, True

    def match_patch(self, bgr_patch: np.ndarray, require_bright: bool = True) -> tuple[Optional[str], float, bool]:
        """Return (best_shikigami_id, confidence, is_occupied)."""
        if bgr_patch is None or bgr_patch.size == 0:
            return None, 0.0, False

        s = self.PATCH_SIZE
        c = cv2.resize(bgr_patch, (s, s), interpolation=cv2.INTER_AREA)
        gray_center = cv2.cvtColor(c[12 : s - 16, 16 : s - 12], cv2.COLOR_BGR2GRAY)
        if float(np.std(gray_center)) < EMPTY_SLOT_STD_THRESHOLD:
            return None, 0.0, False

        if require_bright:
            mean_v = float(cv2.cvtColor(c, cv2.COLOR_BGR2HSV)[:, :, 2].mean())
            if mean_v < DIMMED_SLOT_BRIGHTNESS_THRESHOLD:
                return None, 0.0, False

        self._ensure_loaded()
        with self._lock:
            t_mat = self._t_matrix
            t_meta = self._t_meta

        if t_mat is None or not t_meta:
            return None, 0.25, True

        q_vecs: list[np.ndarray] = []
        for dx, dy in self._shifts:
            sh = c if (dx == 0 and dy == 0) else cv2.warpAffine(
                c, np.float32([[1, 0, dx], [0, 1, dy]]), (s, s), borderMode=cv2.BORDER_REPLICATE
            )
            v = sh[self.mask_bool].astype(np.float32).ravel()
            v -= v.mean()
            q_vecs.append(v / (float(np.linalg.norm(v)) + 1e-6))

        scores = (t_mat @ np.stack(q_vecs, axis=0).T).max(axis=1)
        per_sid: dict[str, float] = {}
        for sc, (sid, _) in zip(scores, t_meta):
            fsc = float(sc)
            if sid not in per_sid or fsc > per_sid[sid]:
                per_sid[sid] = fsc

        ranked = sorted(per_sid.items(), key=lambda x: x[1], reverse=True)
        if not ranked:
            return None, 0.0, True

        best_id, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else 0.0
        conf = max(0.0, min(1.0, best_score))
        margin = best_score - second_score

        if conf < MIN_ACCEPT_CONFIDENCE or margin < MIN_TOP2_MARGIN:
            return None, conf, True
        return best_id, conf, True


def encode_preview_jpeg(bgr: np.ndarray, max_width: int = 960, quality: int = 72) -> str:
    """Encode BGR image as data-URL JPEG for live browser canvas preview."""
    h, w = bgr.shape[:2]
    if w > max_width:
        nh = max(120, int(round(h * (max_width / float(w)))))
        resized = cv2.resize(bgr, (max_width, nh), interpolation=cv2.INTER_AREA)
    else:
        resized = bgr
    ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")


class LiveRecognitionEngine:
    """Phase-gated live BP/Ban/Battle/Settlement state machine with skin-independent Nameplate OCR."""

    OCR_INTERVAL_SEC = 0.65
    SETTLEMENT_COOLDOWN_SEC = 10.0
    DISCONNECT_ERROR_THRESHOLD = 2
    ONMYOJI_IDS_ORDERED = ("seimei", "kagura", "hiromasa", "yaobikuni", "yorimitsu", "michinaga")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.matcher = IconTemplateMatcher()
        self.active: bool = False
        self.source_mode: str = "adb_screencap"
        self.phase: str = "idle"  # idle | ban | draft | battle | settlement
        self.scene_label: str = "等待进入斗技 BP"
        self.frames_processed: int = 0
        self.completed_matches: int = 0
        self.last_frame_ms: float = 0.0
        self.last_frame_at: Optional[str] = None
        self.last_frame_bgr: Optional[np.ndarray] = None
        self.last_preview_jpeg: Optional[str] = None
        self.ally_slots: list[SlotState] = [SlotState() for _ in range(6)]
        self.enemy_slots: list[SlotState] = [SlotState() for _ in range(6)]
        self.ally_ban: SlotState = SlotState()
        self.enemy_ban: SlotState = SlotState()
        self.draft_history: list[dict[str, Any]] = []
        self.status_hint: str = "连接 MuMu 后自动监测：进入斗技 Ban/翻牌 自动识别阵容与胜负（未捕获胜负画面时记为未知）。"

        # Scene, nameplate & transition state
        self._last_ocr_ts: float = 0.0
        self._last_ocr_text: str = ""
        self._detected_scene: str = "idle"
        self._battle_started_at: Optional[datetime] = None
        self._settlement_candidate: Optional[str] = None
        self._settlement_stable_count: int = 0
        self._settlement_saved_at: float = 0.0
        self._current_match_saved: bool = False
        self._battle_lobby_exit_streak: int = 0
        self._battle_idle_exit_streak: int = 0
        self._non_bp_streak: int = 0
        self._capture_error_streak: int = 0
        self._ally_bright_prev: list[bool] = [False] * 5
        self._enemy_bright_prev: list[bool] = [False] * 5
        self._bp_prev_initialized: bool = False
        self._pending_ally_name: Optional[tuple[str, str]] = None  # (sid, name)
        self._pending_enemy_name: Optional[tuple[str, str]] = None
        self._pending_ally_ban: Optional[tuple[str, str]] = None
        self._pending_enemy_ban: Optional[tuple[str, str]] = None
        self._ally_slot_preview: dict[int, tuple[str, str]] = {}
        self._last_enemy_np_sid: Optional[str] = None
        self._enemy_bright_at_last_np: int = 0
        self._catalog_cache: list[tuple[str, str]] = []
        self._name_map_cache: dict[str, dict[str, Any]] = {}
        self._onmyoji_ids: set[str] = set()
        self._onmyoji_catalog: list[tuple[str, str]] = []
        self._onmyoji_ref_feats: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self._catalog_loaded_at: float = 0.0
        self._np_thumb_cache: dict[str, Optional[np.ndarray]] = {"ally": None, "enemy": None}
        self._np_hit_cache: dict[str, tuple[Optional[tuple[str, str]], str]] = {
            "ally": (None, ""),
            "enemy": (None, ""),
        }
        self._ocr_pool = ThreadPoolExecutor(max_workers=2)
        self._turn6_debug_saved: bool = False
        self.last_auto_saved_match: Optional[dict[str, Any]] = None

    def _get_catalog_sorted(self) -> list[tuple[str, str]]:
        now_t = time.time()
        if not self._catalog_cache or (now_t - self._catalog_loaded_at) > 60.0:
            with SessionLocal() as db:
                all_rows = db.query(Shikigami).all()
                rows = [(sh.id, sh.name) for sh in all_rows]
                self._name_map_cache = {
                    sh.id: {"name": sh.name, "rarity": sh.rarity, "color_hex": sh.color_hex}
                    for sh in all_rows
                }
                self._onmyoji_ids = {sh.id for sh in all_rows if sh.rarity == "ONMYOJI"}
                self._onmyoji_catalog = sorted(
                    [(sh.id, sh.name) for sh in all_rows if sh.rarity == "ONMYOJI"],
                    key=lambda x: len(x[1]),
                    reverse=True,
                )
            rows.sort(key=lambda x: len(x[1]), reverse=True)
            self._catalog_cache = rows
            self._catalog_loaded_at = now_t
        return self._catalog_cache

    def _get_onmyoji_ref_feats(self) -> dict[str, tuple[np.ndarray, np.ndarray]]:
        if not self._onmyoji_ref_feats:
            for oid in self.ONMYOJI_IDS_ORDERED:
                p = ICONS_DIR / f"{oid}.png"
                if p.exists():
                    im = cv_imread_unicode(p)
                    if im is not None and im.size > 0:
                        self._onmyoji_ref_feats[oid] = self._onmyoji_fg_feat(im, is_podium=False)
        return self._onmyoji_ref_feats

    def _read_nameplate_cached(
        self, bgr: np.ndarray, catalog: list[tuple[str, str]], side: str
    ) -> tuple[Optional[tuple[str, str]], str]:
        """Skip expensive Vision OCR (~250ms) when the vertical nameplate band hasn't visually changed."""
        h, w = bgr.shape[:2]
        if side == "ally":
            band = bgr[int(h * 0.20) : int(h * 0.54), int(w * 0.118) : int(w * 0.180)]
        else:
            band = bgr[int(h * 0.20) : int(h * 0.54), int(w * 0.518) : int(w * 0.580)]
        if band.size == 0:
            return None, ""
        thumb = cv2.resize(cv2.cvtColor(band, cv2.COLOR_BGR2GRAY), (24, 48), interpolation=cv2.INTER_AREA)
        prev = self._np_thumb_cache.get(side)
        if prev is not None and float(np.mean(np.abs(thumb.astype(np.float32) - prev.astype(np.float32)))) < 4.5:
            return self._np_hit_cache[side]
        res = read_vertical_nameplate(bgr, catalog, side=side)
        self._np_thumb_cache[side] = thumb
        self._np_hit_cache[side] = res
        return res

    @staticmethod
    def _count_bottom_purple_6star(bgr: np.ndarray) -> int:
        h, w = bgr.shape[:2]
        bot = bgr[int(h * 0.93) : int(h * 0.99), int(w * 0.10) : int(w * 0.86)]
        if bot.size == 0:
            return 0
        bb = bot[:, :, 0].astype(np.int16)
        bg = bot[:, :, 1].astype(np.int16)
        br = bot[:, :, 2].astype(np.int16)
        return int(np.sum((br > 150) & (bb > 150) & ((br - bg) > 55) & ((bb - bg) > 55)))

    @staticmethod
    def _onmyoji_fg_feat(img: np.ndarray, is_podium: bool = False) -> tuple[np.ndarray, np.ndarray]:
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
        mask = (hsv[:, :, 2] > 55) & ~(
            (hsv[:, :, 0] >= 16) & (hsv[:, :, 0] <= 38) & (hsv[:, :, 1] > 110) & (hsv[:, :, 2] > 160)
        )
        if is_podium:
            mask = mask & ~((hsv[:, :, 2] < 120) & (hsv[:, :, 1] < 90))
        m_u8 = mask.astype(np.uint8) * 255
        if int(m_u8.sum()) < 255 * 20:
            m_u8 = None
        h1 = cv2.calcHist([hsv], [0, 1], m_u8, [18, 8], [0, 180, 0, 256]).ravel()
        h1 = h1 / (float(np.linalg.norm(h1)) + 1e-6)
        h2 = cv2.calcHist([lab], [1, 2], m_u8, [12, 12], [60, 200, 60, 200]).ravel()
        h2 = h2 / (float(np.linalg.norm(h2)) + 1e-6)
        return h1, h2

    @staticmethod
    def _onmyoji_feat_sim(f1: tuple[np.ndarray, np.ndarray], f2: tuple[np.ndarray, np.ndarray]) -> float:
        return 0.65 * float(np.dot(f1[0], f2[0])) + 0.35 * float(np.dot(f1[1], f2[1]))

    @staticmethod
    def _fallback_onmyoji_cards_16x9(
        bgr: np.ndarray,
    ) -> tuple[int, list[tuple[str, int, int, int, int]]]:
        """Native 16:9 Turn-6 6-card fallback layout when dynamic valley segmentation is occluded by glow/skins."""
        h, w = bgr.shape[:2]
        y_top = int(h * 0.74)
        y_bot = int(h * 0.985)
        x_left = int(w * 0.045)
        card_w = int(w * 0.118)
        pitch = int(w * 0.136)
        ids = LiveRecognitionEngine.ONMYOJI_IDS_ORDERED
        rects = [
            (ids[k], max(0, x_left + k * pitch), y_top, min(w - 2, x_left + k * pitch + card_w), y_bot)
            for k in range(6)
        ]
        return y_top, rects

    @staticmethod
    def _locate_onmyoji_cards(
        bgr: np.ndarray,
    ) -> tuple[Optional[int], Optional[list[tuple[str, int, int, int, int]]]]:
        """Dynamically locate the 6 bottom Turn-6 Onmyoji selector cards (晴明..藤原道长).

        Uses adaptive lower-card brightness valleys (y=0.80..0.96, safely below golden podium glow)
        so it works across dark/bright stage floors, native uncropped 16:9 MuMu captures, and cropped frames,
        while rejecting Turns 1-5 Shikigami pick trays (4,000-12,000 magenta 6-star pixels), battle, and lobby.
        """
        if bgr is None or bgr.size == 0:
            return None, None
        h, w = bgr.shape[:2]
        if h < 180 or w < 320:
            return None, None

        # Reject if bottom magenta 6-star magatama strip is present (Turns 1-5 Shikigami tray: 4k-12k px vs Turn 6: 0-500 px)
        if LiveRecognitionEngine._count_bottom_purple_6star(bgr) > 1500:
            return None, None

        strip = bgr[int(h * 0.80) : int(h * 0.96), :]
        v_col = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)[:, :, 2].astype(np.float32).mean(axis=0)
        k_sz = max(5, int(w * 0.004) | 1)
        col_s = np.convolve(v_col, np.ones(k_sz) / float(k_sz), mode="same")

        x_start, x_end = int(w * 0.02), int(w * 0.91)
        roi_c = col_s[x_start:x_end]
        p15 = float(np.percentile(roi_c, 15))
        p75 = float(np.percentile(roi_c, 75))
        if (p75 - p15) < 18.0:
            return None, None

        min_cw, max_cw = int(w * 0.068), int(w * 0.175)
        for frac in (0.35, 0.50, 0.25):
            thr = p15 + frac * (p75 - p15)
            runs: list[tuple[int, int]] = []
            in_r = False
            s_idx = 0
            for x in range(x_start, x_end):
                if col_s[x] > thr and not in_r:
                    in_r = True
                    s_idx = x
                elif col_s[x] <= thr and in_r:
                    in_r = False
                    if min_cw <= (x - s_idx) <= max_cw:
                        runs.append((s_idx, x))
            if in_r and min_cw <= (x_end - s_idx) <= max_cw:
                runs.append((s_idx, x_end))

            if len(runs) < 4:
                continue

            widths = [b - a for a, b in runs]
            med_w = float(np.median(widths))
            if float(np.std(widths)) / (med_w + 1e-6) > 0.18:
                continue

            centers = [(a + b) / 2.0 for a, b in runs]
            diffs = [centers[i + 1] - centers[i] for i in range(len(centers) - 1)]
            valid_pitches = [d for d in diffs if med_w * 1.03 <= d <= med_w * 1.45]
            if len(valid_pitches) < 3:
                continue
            pitch = float(np.median(valid_pitches))

            best_c0: Optional[float] = None
            best_err = 1e9
            best_hits = -1
            for c in centers:
                for k0 in range(6):
                    c0 = c - k0 * pitch
                    if c0 - med_w / 2.0 < 0 or c0 + 5 * pitch + med_w / 2.0 > w * 0.95:
                        continue
                    grid = [c0 + k * pitch for k in range(6)]
                    hits = 0
                    err = 0.0
                    for rc in centers:
                        d = min(abs(rc - gc) for gc in grid)
                        if d < med_w * 0.18:
                            hits += 1
                            err += d
                    if hits > best_hits or (hits == best_hits and err < best_err):
                        best_hits = hits
                        best_err = err
                        best_c0 = c0
            if best_c0 is None or best_hits < 4:
                continue

            card_xs = [
                (int(best_c0 + k * pitch - med_w * 0.48), int(best_c0 + k * pitch + med_w * 0.48))
                for k in range(6)
            ]
            # Adaptive valley check: gap minimum must be distinctly dimmer than neighboring card average
            valleys = 0
            for k in range(5):
                gx1 = max(0, card_xs[k][1] - 2)
                gx2 = min(w, card_xs[k + 1][0] + 2)
                if gx2 > gx1:
                    gap_min = float(col_s[gx1:gx2].min())
                    c1_mean = float(col_s[max(0, card_xs[k][0]) : min(w, card_xs[k][1])].mean())
                    c2_mean = float(col_s[max(0, card_xs[k + 1][0]) : min(w, card_xs[k + 1][1])].mean())
                    if gap_min < 0.78 * min(c1_mean, c2_mean):
                        valleys += 1
            if valleys < 3:
                continue

            y_scan1, y_scan2 = int(h * 0.60), int(h * 0.86)
            row_prof = np.zeros(y_scan2 - y_scan1, dtype=np.float32)
            for x1, x2 in card_xs:
                patch_v = cv2.cvtColor(bgr[y_scan1:y_scan2, max(0, x1) : min(w, x2)], cv2.COLOR_BGR2HSV)[:, :, 2]
                if patch_v.size > 0:
                    row_prof += patch_v.mean(axis=1)
            row_prof /= 6.0
            grad = np.convolve(row_prof, [1, 1, 1, 1, 0, -1, -1, -1, -1], mode="same")
            y_top = y_scan1 + int(np.argmax(grad[5:-5])) + 5
            y_bot = min(h - 2, int(y_top + med_w * 1.45))

            ids = LiveRecognitionEngine.ONMYOJI_IDS_ORDERED
            rects = [(ids[k], max(0, card_xs[k][0]), y_top, min(w, card_xs[k][1]), y_bot) for k in range(6)]
            return y_top, rects

        return None, None

    @staticmethod
    def _match_onmyoji_podium_vs_cards(
        bgr: np.ndarray,
        y_top: int,
        rects: list[tuple[str, int, int, int, int]],
        side: str = "ally",
        ref_feats: Optional[dict[str, tuple[np.ndarray, np.ndarray]]] = None,
        is_confirmed_frame: bool = False,
    ) -> tuple[Optional[str], float, float]:
        """Match standing Onmyoji podium against the 6 bottom cards (user's equipped skins) + reference icons."""
        if bgr is None or bgr.size == 0 or not rects:
            return None, 0.0, 0.0
        h, w = bgr.shape[:2]
        py1 = max(int(h * 0.08), y_top - int(h * 0.60))
        py2 = max(py1 + 20, y_top - int(h * 0.06))
        if side == "ally":
            pod = bgr[py1:py2, int(w * 0.10) : int(w * 0.41)]
        else:
            pod = bgr[py1:py2, int(w * 0.56) : int(w * 0.88)]
        if pod.size == 0:
            return None, 0.0, 0.0

        # For enemy side, reject dark black silhouette while opponent is still choosing ("对方选择中...")
        if side == "enemy":
            pod_hsv = cv2.cvtColor(pod, cv2.COLOR_BGR2HSV)
            fg_bright_ratio = float(np.mean((pod_hsv[:, :, 2] > 125) & (pod_hsv[:, :, 1] > 30)))
            if fg_bright_ratio < 0.14:
                return None, 0.0, 0.0

        # Check if 1 bottom card carries a vivid red 「战」 badge or distinct golden active-selection border (ally side)
        red_stamp_winner: Optional[str] = None
        border_glow_winner: Optional[str] = None
        if side == "ally":
            red_ratios: list[tuple[float, str]] = []
            gold_borders: list[tuple[float, str]] = []
            for oid, x1, y1, x2, y2 in rects:
                cw, ch = x2 - x1, y2 - y1
                corner = bgr[y1 + int(ch * 0.60) : y2 - int(ch * 0.04), x1 + int(cw * 0.55) : x2 - int(cw * 0.04)]
                if corner.size > 0:
                    cb = corner[:, :, 0].astype(np.int16)
                    cg = corner[:, :, 1].astype(np.int16)
                    cr = corner[:, :, 2].astype(np.int16)
                    rr = float(np.mean((cr > 165) & ((cr - cb) > 70) & ((cr - cg) > 55)))
                    red_ratios.append((rr, oid))
                # Top-border bright gold glow check (when an Onmyoji card is highlighted/selected)
                top_b = bgr[max(0, y1 - 4) : min(h, y1 + 8), x1:x2]
                if top_b.size > 0:
                    thsv = cv2.cvtColor(top_b, cv2.COLOR_BGR2HSV)
                    gb = float(np.mean((thsv[:, :, 2] > 180) & (thsv[:, :, 1] > 90) & (thsv[:, :, 0] >= 12) & (thsv[:, :, 0] <= 42)))
                    gold_borders.append((gb, oid))
            red_ratios.sort(reverse=True)
            if len(red_ratios) >= 2 and red_ratios[0][0] >= 0.12 and red_ratios[0][0] >= red_ratios[1][0] * 2.0:
                red_stamp_winner = red_ratios[0][1]
            gold_borders.sort(reverse=True)
            if len(gold_borders) >= 2 and gold_borders[0][0] >= 0.25 and (gold_borders[0][0] - gold_borders[1][0]) >= 0.12:
                border_glow_winner = gold_borders[0][1]

        pf = LiveRecognitionEngine._onmyoji_fg_feat(pod, is_podium=True)
        scored: list[tuple[float, str]] = []
        for oid, x1, y1, x2, y2 in rects:
            cw, ch = x2 - x1, y2 - y1
            cimg = bgr[y1 + int(ch * 0.06) : y2 - int(ch * 0.04), x1 + int(cw * 0.24) : x2 - int(cw * 0.05)]
            if cimg.size == 0:
                continue
            sc = LiveRecognitionEngine._onmyoji_feat_sim(pf, LiveRecognitionEngine._onmyoji_fg_feat(cimg, is_podium=False))
            # For enemy side, also compare against default reference icon (handles user wearing a skin while opponent wears default)
            if side == "enemy" and ref_feats and oid in ref_feats:
                ref_sc = LiveRecognitionEngine._onmyoji_feat_sim(pf, ref_feats[oid])
                sc = max(sc, ref_sc)
            if red_stamp_winner == oid:
                sc += 0.14
            if border_glow_winner == oid:
                sc += 0.06
            scored.append((sc, oid))
        scored.sort(reverse=True)
        if len(scored) < 2:
            return None, 0.0, 0.0
        best_sc, best_oid = scored[0]
        margin = best_sc - scored[1][0]
        if side == "ally":
            min_sc = 0.42 if is_confirmed_frame else 0.48
            min_margin = 0.015 if is_confirmed_frame else 0.032
        else:
            min_sc = 0.58
            min_margin = 0.055
        if best_sc >= min_sc and margin >= min_margin:
            return best_oid, min(0.98, best_sc), margin
        return None, best_sc, margin

    def _match_settlement_onmyoji(self, bgr: np.ndarray, side: str) -> tuple[Optional[str], float]:
        """Fallback Onmyoji recognition on Victory/Defeat settlement screen using reference avatars."""
        ref_feats = self._get_onmyoji_ref_feats()
        if not ref_feats or bgr is None or bgr.size == 0:
            return None, 0.0
        h, w = bgr.shape[:2]
        if side == "ally":
            patch = bgr[int(h * 0.22) : int(h * 0.51), int(w * 0.07) : int(w * 0.29)]
        else:
            patch = bgr[int(h * 0.20) : int(h * 0.51), int(w * 0.62) : int(w * 0.88)]
        if patch.size == 0:
            return None, 0.0
        pf = self._onmyoji_fg_feat(patch, is_podium=True)
        scored = sorted(
            [(self._onmyoji_feat_sim(pf, rf), oid) for oid, rf in ref_feats.items()],
            reverse=True,
        )
        if len(scored) >= 2 and scored[0][0] >= 0.72 and (scored[0][0] - scored[1][0]) >= 0.08:
            return scored[0][1], min(0.96, scored[0][0])
        return None, scored[0][0] if scored else 0.0

    @staticmethod
    def _detect_onmyoji_from_podium_and_cards(bgr: np.ndarray) -> Optional[str]:
        """Backward-compatible wrapper returning Ally Onmyoji ID on Turn 6."""
        y_top, rects = LiveRecognitionEngine._locate_onmyoji_cards(bgr)
        if y_top is None or not rects:
            return None
        oid, _, _ = LiveRecognitionEngine._match_onmyoji_podium_vs_cards(bgr, y_top, rects, side="ally")
        return oid

    def start(self, source_mode: str = "adb_screencap") -> None:
        with self._lock:
            self.active = True
            self.source_mode = source_mode
            self._last_ocr_ts = 0.0
            self.status_hint = (
                "已开启 MuMu 直连监测（竖排式神名牌文字优先，无视皮肤干扰）：Ban/翻牌自动识别、开局锁定、结算自动记胜负。"
                if source_mode == "adb_screencap"
                else "已开启共享窗口监测（竖排式神名牌文字优先，无视皮肤干扰）：Ban/翻牌自动识别、结算自动记胜负。"
            )
        sync_manager.set_live_recognition_active(True)

    def stop(self) -> None:
        with self._lock:
            self.active = False
            self.status_hint = "实时监测已停止。可手动调整格位或点击「立即推荐」。"
        sync_manager.set_live_recognition_active(False)

    def reset_board(self) -> None:
        with self._lock:
            self._clear_board_locked()
            self.status_hint = "已清空当前对局格位，等待新一局斗技 Ban/翻牌。"

    def _clear_board_locked(self) -> None:
        self.ally_slots = [SlotState() for _ in range(6)]
        self.enemy_slots = [SlotState() for _ in range(6)]
        self.ally_ban = SlotState()
        self.enemy_ban = SlotState()
        self.draft_history = []
        self.phase = "idle"
        self.scene_label = "等待进入斗技 BP"
        self._battle_started_at = None
        self._settlement_candidate = None
        self._settlement_stable_count = 0
        self._current_match_saved = False
        self._battle_lobby_exit_streak = 0
        self._battle_idle_exit_streak = 0
        self._non_bp_streak = 0
        self._capture_error_streak = 0
        self._ally_bright_prev = [False] * 5
        self._enemy_bright_prev = [False] * 5
        self._bp_prev_initialized = False
        self._pending_ally_name = None
        self._pending_enemy_name = None
        self._pending_ally_ban = None
        self._pending_enemy_ban = None
        self._ally_slot_preview = {}
        self._last_enemy_np_sid = None
        self._enemy_bright_at_last_np = 0
        self._np_thumb_cache = {"ally": None, "enemy": None}
        self._np_hit_cache = {"ally": (None, ""), "enemy": (None, "")}
        self._turn6_debug_saved = False

    def _get_slot(self, side: str, kind: str, index: int) -> SlotState:
        if kind == "ban":
            return self.ally_ban if side == "ally" else self.enemy_ban
        slots = self.ally_slots if side == "ally" else self.enemy_slots
        return slots[max(0, min(5, index))]

    def manual_set_slot(
        self,
        side: str,
        kind: str,
        index: int,
        shikigami_id: Optional[str],
        calibrate_from_frame: bool = True,
    ) -> dict[str, Any]:
        calibrated = False
        with self._lock:
            slot = self._get_slot(side, kind, index)
            slot.shikigami_id = shikigami_id
            slot.confidence = 1.0 if shikigami_id else 0.0
            slot.low_confidence = False
            slot.manual_override = shikigami_id is not None

            if shikigami_id:
                self._record_draft_event(side, kind, shikigami_id, 1.0, "manual")
                if self.phase == "idle":
                    self.phase = "ban" if kind == "ban" else "draft"

            if calibrate_from_frame and shikigami_id and self.last_frame_bgr is not None and kind == "pick":
                try:
                    with SessionLocal() as db:
                        roi_preset = get_setting(db, "roi_preset")
                    roi = self._lookup_roi(roi_preset, side, kind, index)
                    if roi:
                        patch = self._crop_roi(self.last_frame_bgr, roi)
                        if patch is not None and patch.size > 0:
                            self.matcher.save_template(shikigami_id, patch, prefix="manual")
                            calibrated = True
                except Exception:
                    pass

        return {"ok": True, "calibrated_template": calibrated, "template_count": self.matcher.template_count}

    def _record_draft_event(self, side: str, kind: str, shikigami_id: str, confidence: float, source: str) -> None:
        for ev in self.draft_history:
            if ev["side"] == side and ev["action"] == kind and ev["shikigami_id"] == shikigami_id:
                return
        self.draft_history.append(
            {
                "step": len(self.draft_history),
                "side": side,
                "action": kind,
                "shikigami_id": shikigami_id,
                "confidence": round(confidence, 3),
                "source": source,
            }
        )

    @staticmethod
    def _lookup_roi(roi_preset: dict[str, Any], side: str, kind: str, index: int) -> Optional[list[float]]:
        if not isinstance(roi_preset, dict):
            return None
        if kind == "ban":
            return roi_preset.get("ally_ban" if side == "ally" else "enemy_ban")
        arr = roi_preset.get("ally_slots" if side == "ally" else "enemy_slots") or []
        if 0 <= index < len(arr):
            return arr[index]
        return None

    @staticmethod
    def _crop_roi(bgr: np.ndarray, roi: list[float]) -> Optional[np.ndarray]:
        h, w = bgr.shape[:2]
        x = max(0, min(w - 1, int(roi[0] * w)))
        y = max(0, min(h - 1, int(roi[1] * h)))
        rw = max(4, int(roi[2] * w))
        rh = max(4, int(roi[3] * h))
        x2 = min(w, x + rw)
        y2 = min(h, y + rh)
        if x2 <= x or y2 <= y:
            return None
        return bgr[y:y2, x:x2]

    @staticmethod
    def _is_slot_bright_occupied(bgr: np.ndarray, roi: Optional[list[float]]) -> bool:
        if not roi:
            return False
        patch = LiveRecognitionEngine._crop_roi(bgr, roi)
        if patch is None or patch.size == 0:
            return False
        c = cv2.resize(patch, (48, 48), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(c[8:38, 10:40], cv2.COLOR_BGR2GRAY)
        if float(np.std(gray)) < EMPTY_SLOT_STD_THRESHOLD:
            return False
        mean_v = float(cv2.cvtColor(c, cv2.COLOR_BGR2HSV)[:, :, 2].mean())
        return mean_v >= DIMMED_SLOT_BRIGHTNESS_THRESHOLD

    def _detect_scene_from_frame(self, bgr: np.ndarray) -> tuple[str, str]:
        """Classify current Onmyoji screen into: idle | bp_ban | bp_pick | in_battle | settlement_win | settlement_lose."""
        from backend.services.avatar_sync import extract_ocr_boxes_from_png

        now_t = time.time()
        h, w = bgr.shape[:2]

        if now_t - self._last_ocr_ts >= self.OCR_INTERVAL_SEC:
            tmp_path = str(RAW_DUMPS_DIR / "_live_scene_ocr.png")
            if w > 960:
                sh = max(180, int(round(h * (960.0 / w))))
                small = cv2.resize(bgr, (960, sh), interpolation=cv2.INTER_AREA)
            else:
                small = bgr
            cv_imwrite_unicode(tmp_path, small)
            boxes = extract_ocr_boxes_from_png(tmp_path, small.shape[1], small.shape[0], fast=False)
            self._last_ocr_text = " ".join(b["text"] for b in boxes)
            self._last_ocr_ts = now_t

        txt = self._last_ocr_text
        if not txt.strip():
            # Even when OCR text is briefly empty during Turn-6 transitions, detect the 6-card Onmyoji tray directly!
            _, onm_cards_empty = self._locate_onmyoji_cards(bgr)
            if onm_cards_empty is not None:
                return "bp_pick", txt
            return self._detected_scene, txt

        # Never trigger live game recognition while browsing NetEase Dashen
        if "斗技排行榜" in txt or "本周斗技积分榜" in txt or "阴阳师式神图鉴" in txt or "个人数据" in txt or "战斗详情" in txt:
            return "idle", txt

        # 1. Settlement animation check (Victory / Defeat)
        has_continue_prompt = ("点击屏幕继续" in txt) or ("点击任意处继续" in txt) or ("点击继续" in txt)
        has_settle_ctx = has_continue_prompt or any(k in txt for k in SETTLEMENT_CONTEXT_KEYWORDS)
        has_win_kw = any(k in txt for k in WIN_SETTLEMENT_KEYWORDS)
        has_lose_kw = any(k in txt for k in LOSE_SETTLEMENT_KEYWORDS)

        banner = bgr[int(h * 0.04) : int(h * 0.38), int(w * 0.20) : int(w * 0.82)]
        red_ratio = 0.0
        gold_ratio = 0.0
        if banner.size > 0:
            bb, bg, br = banner[:, :, 0].astype(int), banner[:, :, 1].astype(int), banner[:, :, 2].astype(int)
            red_ratio = float(np.mean((br > 150) & ((br - bb) > 55) & ((br - bg) > 45)))
            gold_ratio = float(np.mean((br > 170) & (bg > 130) & ((br - bb) > 65)))

        if (has_win_kw and (has_settle_ctx or red_ratio > 0.035)) and not has_lose_kw:
            return "settlement_win", txt
        if (has_lose_kw and (has_settle_ctx or red_ratio < 0.025)) and not has_win_kw:
            return "settlement_lose", txt
        # Onmyoji's stylized brushstroke 「胜利」/「失败」 calligraphy often doesn't OCR cleanly,
        # while bottom 「点击屏幕继续」 always OCRs cleanly and Victory has a vivid red taiko drum + gold title
        # (red~0.068, gold~0.088) vs Defeat's cracked dark-blue/gray drum (red<0.02, gold<0.03).
        if has_continue_prompt:
            if red_ratio >= 0.028 and (red_ratio + gold_ratio) >= 0.075:
                return "settlement_win", txt
            return "settlement_lose", txt

        # 2. Ban phase check
        if any(k in txt for k in BAN_PHASE_KEYWORDS):
            return "bp_ban", txt

        # 3. Pick / Draft phase check (OCR keywords OR Turn-6 Onmyoji 6-card tray OR top-bar 6-star purple strips)
        pick_hits = sum(1 for k in PICK_PHASE_KEYWORDS if k in txt)
        if pick_hits >= 1 and not any(k in txt for k in ("战斗开始", "鬼火", "退出战斗")):
            return "bp_pick", txt
        if not any(k in txt for k in ("战斗开始", "鬼火", "退出战斗", "点击屏幕继续")):
            _, onm_cards_chk = self._locate_onmyoji_cards(bgr)
            if onm_cards_chk is not None:
                return "bp_pick", txt
        top_strip = bgr[int(h * 0.085) : int(h * 0.120), int(w * 0.07) : int(w * 0.93)]
        if top_strip.size > 0:
            tb, tg, tr = top_strip[:, :, 0].astype(np.int16), top_strip[:, :, 1].astype(np.int16), top_strip[:, :, 2].astype(np.int16)
            top_purple = int(np.sum((tr > 120) & (tb > 120) & ((tr - tg) > 40) & ((tb - tg) > 40)))
            if top_purple > 800 and ("确定" in txt or "已确" in txt or "全部" in txt or "拖动" in txt or "对方" in txt):
                return "bp_pick", txt

        # 4. Battle-start / In-battle check
        battle_hits = sum(1 for k in BATTLE_START_KEYWORDS if k in txt)
        if battle_hits >= 2 or "战斗开始" in txt or "退出战斗" in txt:
            return "in_battle", txt

        # 5. Explicit lobby / courtyard / launcher check (used to detect battle exit without settlement)
        if any(k in txt for k in LOBBY_EXIT_KEYWORDS):
            return "lobby", txt

        return "idle", txt

    def process_frame_bytes(
        self, image_bytes: bytes, roi_preset: dict[str, Any], include_preview: bool = False
    ) -> dict[str, Any]:
        """Decode frame, classify phase, read vertical nameplates + Ban circles + fallback visual match."""
        t0 = time.perf_counter()
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        rgb = np.array(img)
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

        preview_jpeg = encode_preview_jpeg(bgr) if include_preview else None
        scene, _ = self._detect_scene_from_frame(bgr)
        auto_save_result: Optional[str] = None
        clear_after_save: bool = False

        # Read skin-independent vertical nameplates OUTSIDE lock during BP phases (cached + parallelized!)
        ally_np_hit: Optional[tuple[str, str]] = None
        enemy_np_hit: Optional[tuple[str, str]] = None
        if scene in ("bp_ban", "bp_pick"):
            catalog = self._get_catalog_sorted()
            fut_a = self._ocr_pool.submit(self._read_nameplate_cached, bgr, catalog, "ally")
            fut_e = self._ocr_pool.submit(self._read_nameplate_cached, bgr, catalog, "enemy")
            ally_np_hit, _ = fut_a.result()
            enemy_np_hit, _ = fut_e.result()

        skin_crops_to_learn: list[tuple[str, np.ndarray]] = []

        with self._lock:
            self.last_frame_bgr = bgr
            if preview_jpeg:
                self.last_preview_jpeg = preview_jpeg
            self.frames_processed += 1
            self.last_frame_at = local_now().isoformat()
            self._detected_scene = scene
            self._capture_error_streak = 0

            now_t = time.time()
            in_cooldown = (now_t - self._settlement_saved_at) < self.SETTLEMENT_COOLDOWN_SEC
            ally_cnt = sum(1 for s in self.ally_slots[:5] if s.shikigami_id)
            enemy_cnt = sum(1 for s in self.enemy_slots[:5] if s.shikigami_id)

            if scene in ("settlement_win", "settlement_lose"):
                self._battle_lobby_exit_streak = 0
                self._battle_idle_exit_streak = 0
                # Ensure 5th ally preview nameplate is committed before saving settlement
                if 4 in self._ally_slot_preview and not self.ally_slots[4].manual_override and not self.ally_slots[4].locked_by_nameplate:
                    sid_5, _ = self._ally_slot_preview[4]
                    self.ally_slots[4].shikigami_id = sid_5
                    self.ally_slots[4].confidence = 0.99
                    self.ally_slots[4].low_confidence = False
                    self.ally_slots[4].locked_by_nameplate = True
                    self._record_draft_event("ally", "pick", sid_5, 0.99, "nameplate_ocr")
                    ally_cnt = sum(1 for s in self.ally_slots[:5] if s.shikigami_id)
                # Settlement fallback for Ally/Enemy Onmyoji if Turn 6 went by too quickly or wasn't captured
                if self.ally_slots[5].shikigami_id is None and not self.ally_slots[5].manual_override:
                    s_oid, s_conf = self._match_settlement_onmyoji(bgr, "ally")
                    if s_oid:
                        self.ally_slots[5].shikigami_id = s_oid
                        self.ally_slots[5].confidence = round(s_conf, 3)
                        self.ally_slots[5].low_confidence = False
                if self.enemy_slots[5].shikigami_id is None and not self.enemy_slots[5].manual_override:
                    es_oid, es_conf = self._match_settlement_onmyoji(bgr, "enemy")
                    if es_oid:
                        self.enemy_slots[5].shikigami_id = es_oid
                        self.enemy_slots[5].confidence = round(es_conf, 3)
                        self.enemy_slots[5].low_confidence = False
                cand = "ally_win" if scene == "settlement_win" else "enemy_win"
                if not in_cooldown and not self._current_match_saved and ally_cnt >= 1 and enemy_cnt >= 1:
                    if self._settlement_candidate == cand:
                        self._settlement_stable_count += 1
                    else:
                        self._settlement_candidate = cand
                        self._settlement_stable_count = 1
                    self.phase = "settlement"
                    self.scene_label = f"检测到结算画面（{'胜利' if cand == 'ally_win' else '失败'}），确认入库中..."
                    # Unambiguous 「点击屏幕继续」 settlement banner confirms immediately on frame 1 so fast taps aren't missed
                    needed_frames = 1 if ("点击屏幕继续" in self._last_ocr_text or "点击任意处继续" in self._last_ocr_text) else 2
                    if self._settlement_stable_count >= needed_frames:
                        auto_save_result = cand
                        self._current_match_saved = True
                        self._settlement_saved_at = now_t
                        self._settlement_stable_count = 0
                        self._settlement_candidate = None
                else:
                    self.phase = "settlement"
                    self.scene_label = "结算画面（本局已自动记录，等待回到大厅/下一局）"

            elif scene == "in_battle":
                self._settlement_stable_count = 0
                self._battle_lobby_exit_streak = 0
                self._battle_idle_exit_streak = 0
                # Commit 5th ally preview nameplate if battle started right after confirming 5手
                if 4 in self._ally_slot_preview and not self.ally_slots[4].manual_override and not self.ally_slots[4].locked_by_nameplate:
                    sid_5, _ = self._ally_slot_preview[4]
                    self.ally_slots[4].shikigami_id = sid_5
                    self.ally_slots[4].confidence = 0.99
                    self.ally_slots[4].low_confidence = False
                    self.ally_slots[4].locked_by_nameplate = True
                    self._record_draft_event("ally", "pick", sid_5, 0.99, "nameplate_ocr")
                    ally_cnt = sum(1 for s in self.ally_slots[:5] if s.shikigami_id)
                if self._battle_started_at is None and (ally_cnt >= 1 or enemy_cnt >= 1):
                    self._battle_started_at = local_now()
                self.phase = "battle"
                self.scene_label = "对局进行中（阵容与 Ban 位已锁定，等待结算自动记胜负）"

            elif scene in ("bp_ban", "bp_pick"):
                self._settlement_stable_count = 0
                self._battle_lobby_exit_streak = 0
                self._battle_idle_exit_streak = 0
                self._non_bp_streak = 0

                # Previous battle ended and user entered a new BP without capturing Victory/Defeat
                if self.phase == "battle" and not self._current_match_saved and ally_cnt >= 1 and enemy_cnt >= 1:
                    auto_save_result = "unknown"
                    clear_after_save = True
                    self._current_match_saved = True
                    self._settlement_saved_at = now_t
                    self.scene_label = "检测到新一局 BP，正在将上一局（胜负未知）记入对局历史..."
                else:
                    if self.phase in ("settlement", "battle") and not in_cooldown and (
                        self._current_match_saved or self._settlement_saved_at > 0
                    ):
                        self._clear_board_locked()
                        self._settlement_saved_at = 0.0

                    self.phase = "ban" if scene == "bp_ban" else "draft"

                    if scene == "bp_ban":
                        # During 禁选式神, Ban circles are empty tomoe placeholders; read BOTH Ally & Enemy Ban directly from vertical nameplates!
                        if ally_np_hit and ally_np_hit[0] not in self._onmyoji_ids and not self.ally_ban.manual_override:
                            self._pending_ally_ban = ally_np_hit
                            sid_b, _ = ally_np_hit
                            self.ally_ban.shikigami_id = sid_b
                            self.ally_ban.confidence = 0.99
                            self.ally_ban.low_confidence = False
                            self.ally_ban.locked_by_nameplate = True
                            self._record_draft_event("ally", "ban", sid_b, 0.99, "nameplate_ocr")
                        if enemy_np_hit and enemy_np_hit[0] not in self._onmyoji_ids and not self.enemy_ban.manual_override:
                            self._pending_enemy_ban = enemy_np_hit
                            sid_eb, _ = enemy_np_hit
                            self.enemy_ban.shikigami_id = sid_eb
                            self.enemy_ban.confidence = 0.99
                            self.enemy_ban.low_confidence = False
                            self.enemy_ban.locked_by_nameplate = True
                            self._record_draft_event("enemy", "ban", sid_eb, 0.99, "nameplate_ocr")
                    else:
                        # 1) Ban confirmation in bp_pick: nameplate-first from bp_ban, Ban circle as auxiliary fallback
                        if not self.ally_ban.manual_override and not self.ally_ban.locked_by_nameplate:
                            bsid, bconf, bocc = self.matcher.match_ban_circle(bgr, "ally", roi_preset.get("ally_ban"))
                            if bocc and bsid:
                                self._apply_debounced_slot(self.ally_ban, bsid, bconf, "ally", "ban")
                            elif self._pending_ally_ban and not self.ally_ban.shikigami_id:
                                sid_b, _ = self._pending_ally_ban
                                self.ally_ban.shikigami_id = sid_b
                                self.ally_ban.confidence = 0.99
                                self.ally_ban.low_confidence = False
                                self.ally_ban.locked_by_nameplate = True
                                self._record_draft_event("ally", "ban", sid_b, 0.99, "nameplate_ocr")

                        if not self.enemy_ban.manual_override and not self.enemy_ban.locked_by_nameplate:
                            bsid, bconf, bocc = self.matcher.match_ban_circle(bgr, "enemy", roi_preset.get("enemy_ban"))
                            if bocc and bsid:
                                self._apply_debounced_slot(self.enemy_ban, bsid, bconf, "enemy", "ban")
                            elif self._pending_enemy_ban and not self.enemy_ban.shikigami_id:
                                sid_eb, _ = self._pending_enemy_ban
                                self.enemy_ban.shikigami_id = sid_eb
                                self.enemy_ban.confidence = 0.99
                                self.enemy_ban.low_confidence = False
                                self.enemy_ban.locked_by_nameplate = True
                                self._record_draft_event("enemy", "ban", sid_eb, 0.99, "nameplate_ocr")

                        # 2) Onmyoji selection check (Turn 6: 晴明 / 神乐 / 源博雅 / 八百比丘尼 / 源赖光 / 藤原道长 -> slot 5)
                        ally_is_onmyoji = bool(ally_np_hit and ally_np_hit[0] in self._onmyoji_ids)
                        enemy_is_onmyoji = bool(enemy_np_hit and enemy_np_hit[0] in self._onmyoji_ids)
                        if ally_is_onmyoji and ally_np_hit and not self.ally_slots[5].manual_override:
                            self.ally_slots[5].shikigami_id = ally_np_hit[0]
                            self.ally_slots[5].confidence = 0.99
                            self.ally_slots[5].low_confidence = False
                            self.ally_slots[5].locked_by_nameplate = True
                        if enemy_is_onmyoji and enemy_np_hit and not self.enemy_slots[5].manual_override:
                            self.enemy_slots[5].shikigami_id = enemy_np_hit[0]
                            self.enemy_slots[5].confidence = 0.99
                            self.enemy_slots[5].low_confidence = False
                            self.enemy_slots[5].locked_by_nameplate = True

                        # Dynamic 6-card Turn-6 Onmyoji tray detection (works throughout selection AND 「双方确认」,
                        # immune to skins on ally side because bottom 6 cards show user's own equipped skins!).
                        ally_rois = roi_preset.get("ally_slots") or []
                        enemy_rois = roi_preset.get("enemy_slots") or []
                        ally_bright_now_pre = [
                            self._is_slot_bright_occupied(bgr, ally_rois[i]) if i < len(ally_rois) else False
                            for i in range(5)
                        ]
                        ally_bright_cnt_pre = sum(1 for b in ally_bright_now_pre if b)
                        onm_y_top, onm_rects = self._locate_onmyoji_cards(bgr)

                        txt_now = self._last_ocr_text
                        has_turn6_cue = any(
                            k in txt_now
                            for k in ("双方确认", "奴方确认", "方确认", "已确", "确定", "选择阴阳师", "阴阳师", "对方选择中")
                        )
                        has_shiki_tray_cue = any(
                            k in txt_now for k in ("全部", "拖动选择上阵式神", "自动上阵")
                        )
                        if (
                            onm_rects is None
                            and (ally_bright_cnt_pre >= 4 or ally_cnt >= 4)
                            and self._count_bottom_purple_6star(bgr) <= 1500
                            and has_turn6_cue
                            and not has_shiki_tray_cue
                        ):
                            onm_y_top, onm_rects = self._fallback_onmyoji_cards_16x9(bgr)

                        is_onmyoji_turn = onm_y_top is not None and onm_rects is not None
                        if is_onmyoji_turn and onm_y_top is not None and onm_rects is not None:
                            if not self._turn6_debug_saved:
                                try:
                                    cv_imwrite_unicode(RAW_DUMPS_DIR / "_live_turn6_debug.png", bgr)
                                    self._turn6_debug_saved = True
                                except Exception:
                                    pass
                            # Commit 5th ally Shikigami preview if Turn 6 started right after confirming 5手
                            if (
                                4 in self._ally_slot_preview
                                and not self.ally_slots[4].manual_override
                                and not self.ally_slots[4].locked_by_nameplate
                            ):
                                sid_5, _ = self._ally_slot_preview[4]
                                self.ally_slots[4].shikigami_id = sid_5
                                self.ally_slots[4].confidence = 0.99
                                self.ally_slots[4].low_confidence = False
                                self.ally_slots[4].locked_by_nameplate = True
                                self._record_draft_event("ally", "pick", sid_5, 0.99, "nameplate_ocr")

                            is_confirmed_frame = any(
                                k in txt_now for k in ("双方确认", "奴方确认", "方确认", "已确")
                            )
                            ref_feats = self._get_onmyoji_ref_feats()
                            if not self.ally_slots[5].manual_override and not self.ally_slots[5].locked_by_nameplate:
                                pod_oid, pod_conf, _ = self._match_onmyoji_podium_vs_cards(
                                    bgr,
                                    onm_y_top,
                                    onm_rects,
                                    side="ally",
                                    ref_feats=ref_feats,
                                    is_confirmed_frame=is_confirmed_frame,
                                )
                                if pod_oid:
                                    a_slot = self.ally_slots[5]
                                    if pod_oid == a_slot.candidate_id:
                                        a_slot.stable_count += 1
                                    else:
                                        a_slot.candidate_id = pod_oid
                                        a_slot.stable_count = 1
                                    # Confirm immediately on 「双方确认」/「已确」 or first clean frame while picking
                                    # (and allow switching live if the user clicks a different Onmyoji before confirming!)
                                    if is_confirmed_frame or a_slot.stable_count >= 2 or a_slot.shikigami_id is None:
                                        a_slot.shikigami_id = pod_oid
                                        a_slot.confidence = round(pod_conf, 3)
                                        a_slot.low_confidence = False
                                        if is_confirmed_frame:
                                            a_slot.locked_by_nameplate = True

                            if (
                                not self.enemy_slots[5].manual_override
                                and not self.enemy_slots[5].locked_by_nameplate
                                and "对方选择中" not in txt_now
                            ):
                                epod_oid, epod_conf, _ = self._match_onmyoji_podium_vs_cards(
                                    bgr,
                                    onm_y_top,
                                    onm_rects,
                                    side="enemy",
                                    ref_feats=ref_feats,
                                    is_confirmed_frame=is_confirmed_frame,
                                )
                                if epod_oid:
                                    e_slot = self.enemy_slots[5]
                                    if epod_oid == e_slot.candidate_id:
                                        e_slot.stable_count += 1
                                    else:
                                        e_slot.candidate_id = epod_oid
                                        e_slot.stable_count = 1
                                    if is_confirmed_frame or e_slot.stable_count >= 2:
                                        e_slot.shikigami_id = epod_oid
                                        e_slot.confidence = round(epod_conf, 3)
                                        e_slot.low_confidence = False
                                        if is_confirmed_frame:
                                            e_slot.locked_by_nameplate = True

                        # 3) Nameplate-FIRST Shikigami Pick tracking (ZERO off-by-1!; skip during Turn-6 Onmyoji screen)
                        if not is_onmyoji_turn:
                            # --- ALLY SIDE ---
                            ally_bright_now = ally_bright_now_pre
                            # Step A (BEFORE reading current frame's nameplate!): lock any slot i that turned bright using ITS recorded preview nameplate!
                            for i in range(5):
                                if (
                                    ally_bright_now[i]
                                    and not self.ally_slots[i].manual_override
                                    and not self.ally_slots[i].locked_by_nameplate
                                    and i in self._ally_slot_preview
                                ):
                                    sid_np, nm_np = self._ally_slot_preview[i]
                                    slot = self.ally_slots[i]
                                    slot.shikigami_id = sid_np
                                    slot.confidence = 0.99
                                    slot.low_confidence = False
                                    slot.locked_by_nameplate = True
                                    self._record_draft_event("ally", "pick", sid_np, 0.99, "nameplate_ocr")
                                    if len(nm_np) >= 2 and i < len(ally_rois):
                                        patch = self._crop_roi(bgr, ally_rois[i])
                                        if patch is not None and patch.size > 0:
                                            skin_crops_to_learn.append((sid_np, patch.copy()))

                            # Step B: record current left vertical nameplate for the FIRST non-bright ally slot (always the active pick slot!)
                            active_ally_idx = next((i for i in range(5) if not ally_bright_now[i]), None)
                            if ally_np_hit and not ally_is_onmyoji:
                                self._pending_ally_name = ally_np_hit
                                if active_ally_idx is not None:
                                    self._ally_slot_preview[active_ally_idx] = ally_np_hit
                            self._ally_bright_prev = ally_bright_now

                            # --- ENEMY SIDE ---
                            enemy_bright_now = [
                                self._is_slot_bright_occupied(bgr, enemy_rois[i]) if i < len(enemy_rois) else False
                                for i in range(5)
                            ]
                            enemy_bright_cnt = sum(1 for b in enemy_bright_now if b)
                            if enemy_np_hit and not enemy_is_onmyoji:
                                self._pending_enemy_name = enemy_np_hit
                                sid_en, nm_en = enemy_np_hit
                                is_new_reveal = (
                                    sid_en != self._last_enemy_np_sid
                                    or enemy_bright_cnt > self._enemy_bright_at_last_np
                                )
                                if is_new_reveal:
                                    # Onmyoji reveals the opponent's Shikigami + vertical nameplate right BEFORE its top-bar slot turns bright,
                                    # so the revealed nameplate always belongs to the first non-bright enemy slot (0..4); if all 5 are already
                                    # bright and 5手 isn't locked by nameplate yet, fall back to slot 4.
                                    target_ei: Optional[int] = next((i for i in range(5) if not enemy_bright_now[i]), None)
                                    if target_ei is None and not self.enemy_slots[4].locked_by_nameplate:
                                        target_ei = 4
                                    if (
                                        target_ei is not None
                                        and not self.enemy_slots[target_ei].locked_by_nameplate
                                        and not self.enemy_slots[target_ei].manual_override
                                    ):
                                        eslot = self.enemy_slots[target_ei]
                                        eslot.shikigami_id = sid_en
                                        eslot.confidence = 0.99
                                        eslot.low_confidence = False
                                        eslot.locked_by_nameplate = True
                                        self._record_draft_event("enemy", "pick", sid_en, 0.99, "nameplate_ocr")
                                        self._last_enemy_np_sid = sid_en
                                        self._enemy_bright_at_last_np = enemy_bright_cnt
                            self._enemy_bright_prev = enemy_bright_now
                            self._bp_prev_initialized = True

                            # 4) Auxiliary avatar fallback ONLY for bright slots that still have no nameplate match (e.g., joined mid-BP)
                            for i in range(5):
                                if (
                                    i < len(ally_rois)
                                    and ally_bright_now[i]
                                    and not self.ally_slots[i].locked_by_nameplate
                                    and not self.ally_slots[i].shikigami_id
                                ):
                                    self._update_slot_from_frame(self.ally_slots[i], bgr, ally_rois[i], "ally", "pick")
                                if (
                                    i < len(enemy_rois)
                                    and enemy_bright_now[i]
                                    and not self.enemy_slots[i].locked_by_nameplate
                                    and not self.enemy_slots[i].shikigami_id
                                ):
                                    self._update_slot_from_frame(self.enemy_slots[i], bgr, enemy_rois[i], "enemy", "pick")

                    preview_hint = f" · 识字名牌：{self._pending_ally_name[1]}" if self._pending_ally_name else ""
                    enemy_hint = f" / 敌方亮牌：{enemy_np_hit[1]}" if enemy_np_hit else ""
                    ban_names = " / ".join(x[1] for x in (self._pending_ally_ban, self._pending_enemy_ban) if x)
                    self.scene_label = (
                        f"Ban 选阶段 · 名牌识字中{f'（{ban_names}）' if ban_names else ''}"
                        if scene == "bp_ban"
                        else f"翻牌阶段 · 名牌识字为主{preview_hint}{enemy_hint}"
                    )

            else:
                self._settlement_stable_count = 0
                if self.phase == "settlement" and not in_cooldown:
                    self._non_bp_streak += 1
                    if self._non_bp_streak >= 3:
                        self._clear_board_locked()
                elif self.phase == "battle":
                    if not self._current_match_saved and ally_cnt >= 1 and enemy_cnt >= 1:
                        if scene == "lobby":
                            self._battle_lobby_exit_streak += 1
                            self._battle_idle_exit_streak = 0
                            if self._battle_lobby_exit_streak >= 2:
                                auto_save_result = "unknown"
                                clear_after_save = True
                                self._current_match_saved = True
                                self._settlement_saved_at = now_t
                                self.scene_label = "检测到离开对局且未捕获结算胜负，已自动记为「未知」入库"
                        else:
                            self._battle_lobby_exit_streak = 0
                            self._battle_idle_exit_streak += 1
                            if self._battle_idle_exit_streak >= 20:
                                auto_save_result = "unknown"
                                clear_after_save = True
                                self._current_match_saved = True
                                self._settlement_saved_at = now_t
                                self.scene_label = "对局已结束但未捕获胜负画面，已自动记为「未知」入库"
                    elif self._current_match_saved and not in_cooldown:
                        self._non_bp_streak += 1
                        if self._non_bp_streak >= 2:
                            self._clear_board_locked()
                elif self.phase in ("ban", "draft") and ally_cnt >= 3 and enemy_cnt >= 3:
                    self._non_bp_streak += 1
                    # Keep draft alive slightly longer right after 5手 so Turn-6 Onmyoji selection is never skipped
                    need_battle_streak = 6 if (ally_cnt >= 4 and self.ally_slots[5].shikigami_id is None) else 3
                    if self._non_bp_streak >= need_battle_streak:
                        if 4 in self._ally_slot_preview and not self.ally_slots[4].manual_override and not self.ally_slots[4].locked_by_nameplate:
                            sid_5, _ = self._ally_slot_preview[4]
                            self.ally_slots[4].shikigami_id = sid_5
                            self.ally_slots[4].confidence = 0.99
                            self.ally_slots[4].low_confidence = False
                            self.ally_slots[4].locked_by_nameplate = True
                            self._record_draft_event("ally", "pick", sid_5, 0.99, "nameplate_ocr")
                        self.phase = "battle"
                        self._battle_started_at = self._battle_started_at or local_now()
                        self.scene_label = "检测到开局进入战斗（阵容已锁定，等待结算自动记胜负）"
                else:
                    self.phase = "idle"
                    self.scene_label = "非 BP 画面（等待进入斗技 Ban/翻牌）"

            self.last_frame_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self.status_hint = (
                f"[{self.scene_label}] {bgr.shape[1]}×{bgr.shape[0]} · 耗时 {self.last_frame_ms}ms · {self.matcher.template_count} 式神 / {self.matcher.skin_template_count} 皮肤模板"
            )

        # Persist any newly observed skin crops learned via vertical nameplate OCR (outside lock)
        for sid_learn, crop_bgr in skin_crops_to_learn:
            try:
                self.matcher.save_template(sid_learn, crop_bgr, prefix="nameplate")
            except Exception:
                pass

        # Auto-save completed duel outside lock (Victory / Defeat / Unknown fallback when settlement missed!)
        if auto_save_result in ("ally_win", "enemy_win", "unknown"):
            try:
                with SessionLocal() as db:
                    season = str(get_setting(db, "current_season", "2026-S4"))
                    save_notes = (
                        "自动识别 BP 与结算胜负"
                        if auto_save_result in ("ally_win", "enemy_win")
                        else "自动识别 BP（未捕获结算胜负画面）"
                    )
                    saved_res = self.save_current_match(
                        db=db,
                        result=auto_save_result,
                        rank="名士",
                        server="个人MuMu实时",
                        season=season,
                        notes=save_notes,
                    )
                    if saved_res.get("saved"):
                        recompute_stats_daily(db)
                        res_label = (
                            "胜利"
                            if auto_save_result == "ally_win"
                            else ("失败" if auto_save_result == "enemy_win" else "未知")
                        )
                        hint_msg = f"已自动记录本局（胜负：{res_label}）并写入「对局历史」（ID: {saved_res['match_id']}）！"
                        with self._lock:
                            self.last_auto_saved_match = {
                                "match_id": saved_res["match_id"],
                                "result": auto_save_result,
                                "saved_at": local_now().isoformat(),
                            }
                            if clear_after_save:
                                self._clear_board_locked()
                            self.status_hint = hint_msg
            except Exception:
                pass

        snap = self.get_state_snapshot()
        if include_preview and preview_jpeg:
            snap["preview_jpeg"] = preview_jpeg
        return snap

    def handle_capture_disconnect(self, reason: str = "") -> dict[str, Any]:
        """Handle MuMu ADB disconnect / emulator exit mid-match.

        After DISCONNECT_ERROR_THRESHOLD consecutive capture failures:
        - If an unsaved duel is in progress (both sides have >=1 pick), persist it with result='unknown'.
        - Always clear the live board so the assistant waits cleanly for the next match.
        """
        should_save_unknown = False
        should_clear = False
        with self._lock:
            self._capture_error_streak += 1
            if self._capture_error_streak < self.DISCONNECT_ERROR_THRESHOLD:
                return {"disconnected": False, "saved_unknown": False, "state": None}

            # Commit 5th ally preview if present before saving
            if (
                4 in self._ally_slot_preview
                and not self.ally_slots[4].manual_override
                and not self.ally_slots[4].locked_by_nameplate
            ):
                sid_5, _ = self._ally_slot_preview[4]
                self.ally_slots[4].shikigami_id = sid_5
                self.ally_slots[4].confidence = 0.99
                self.ally_slots[4].low_confidence = False
                self.ally_slots[4].locked_by_nameplate = True
                self._record_draft_event("ally", "pick", sid_5, 0.99, "nameplate_ocr")

            ally_cnt = sum(1 for s in self.ally_slots[:5] if s.shikigami_id)
            enemy_cnt = sum(1 for s in self.enemy_slots[:5] if s.shikigami_id)
            has_any_board = (
                ally_cnt > 0
                or enemy_cnt > 0
                or self.ally_ban.shikigami_id is not None
                or self.enemy_ban.shikigami_id is not None
                or self.ally_slots[5].shikigami_id is not None
                or self.enemy_slots[5].shikigami_id is not None
                or self.phase != "idle"
            )
            if not self._current_match_saved and ally_cnt >= 1 and enemy_cnt >= 1:
                should_save_unknown = True
                self._current_match_saved = True
            should_clear = has_any_board

        saved_unknown = False
        saved_match_id: Optional[str] = None
        if should_save_unknown:
            try:
                with SessionLocal() as db:
                    season = str(get_setting(db, "current_season", "2026-S4"))
                    saved_res = self.save_current_match(
                        db=db,
                        result="unknown",
                        rank="名士",
                        server="个人MuMu实时",
                        season=season,
                        notes="MuMu 模拟器中途断开或退出，胜负记为未知",
                    )
                    if saved_res.get("saved"):
                        recompute_stats_daily(db)
                        saved_unknown = True
                        saved_match_id = saved_res["match_id"]
            except Exception:
                pass

        with self._lock:
            if should_clear or saved_unknown:
                self._clear_board_locked()
                # Preserve disconnect streak so repeated polls stay in disconnected state until next real frame
                self._capture_error_streak = self.DISCONNECT_ERROR_THRESHOLD
            if saved_unknown and saved_match_id:
                self.last_auto_saved_match = {
                    "match_id": saved_match_id,
                    "result": "unknown",
                    "saved_at": local_now().isoformat(),
                }
                self.status_hint = f"MuMu 已断开，进行中的对局已自动记为「未知」并清空（ID: {saved_match_id}），等待下一场对局。"
            else:
                self.status_hint = "MuMu 已断开或退出，已清空盘面，等待重连下一场对局。"
            self.scene_label = "MuMu 已断开，等待下一局"

        return {
            "disconnected": True,
            "saved_unknown": saved_unknown,
            "match_id": saved_match_id,
            "state": self.get_state_snapshot(),
        }

    def process_base64_frame(self, data_url_or_b64: str, roi_preset: dict[str, Any]) -> dict[str, Any]:
        if "," in data_url_or_b64:
            data_url_or_b64 = data_url_or_b64.split(",", 1)[1]
        raw = base64.b64decode(data_url_or_b64)
        return self.process_frame_bytes(raw, roi_preset, include_preview=False)

    def _apply_debounced_slot(
        self, slot: SlotState, sid: str, conf: float, side: str, kind: str
    ) -> None:
        if sid == slot.candidate_id:
            slot.stable_count += 1
        else:
            slot.candidate_id = sid
            slot.stable_count = 1
        # High-confidence Ban circle matches (>= 0.68) lock immediately on frame 1 so Ban avatars appear right away
        min_stable = 1 if (kind == "ban" and conf >= 0.68) else 2
        if slot.stable_count >= min_stable:
            slot.shikigami_id = sid
            slot.confidence = conf
            slot.low_confidence = conf < LOW_CONFIDENCE_THRESHOLD
            self._record_draft_event(side, kind, sid, conf, "live_screen")

    def _update_slot_from_frame(
        self,
        slot: SlotState,
        bgr: np.ndarray,
        roi: Optional[list[float]],
        side: str,
        kind: str,
    ) -> None:
        if slot.manual_override or slot.locked_by_nameplate or not roi:
            return
        patch = self._crop_roi(bgr, roi)
        sid, conf, occupied = self.matcher.match_patch(patch, require_bright=(kind == "pick"))
        if not occupied:
            return
        if sid is None:
            if slot.shikigami_id is None:
                slot.confidence = conf
                slot.low_confidence = True
            return
        # Guard avatar-fallback against duplicating an already-locked Shikigami on the same side unless super confident
        if kind == "pick" and conf < 0.85:
            side_slots = self.ally_slots[:5] if side == "ally" else self.enemy_slots[:5]
            if any(s is not slot and s.shikigami_id == sid for s in side_slots):
                return
        self._apply_debounced_slot(slot, sid, conf, side, kind)

    def save_current_match(
        self,
        db: Session,
        result: str,
        rank: str = "名士",
        server: str = "个人MuMu实时",
        season: str = "2026-S4",
        notes: str = "",
    ) -> dict[str, Any]:
        """Persist current live board as a completed match into SQLite (visible in 「对局历史」)."""
        with self._lock:
            ally_picks = [s.shikigami_id for s in self.ally_slots[:5] if s.shikigami_id]
            enemy_picks = [s.shikigami_id for s in self.enemy_slots[:5] if s.shikigami_id]
            ally_onmyoji = self.ally_slots[5].shikigami_id or "seimei"
            enemy_onmyoji = self.enemy_slots[5].shikigami_id or "seimei"
            ally_ban = self.ally_ban.shikigami_id
            enemy_ban = self.enemy_ban.shikigami_id
            history_copy = list(self.draft_history)
            started_at = self._battle_started_at or local_now()
            duration = max(30, int((local_now() - started_at).total_seconds())) if self._battle_started_at else 120

        if not ally_picks or not enemy_picks:
            return {"saved": False, "error": "我方和对方至少各需要 1 名已选式神才能保存对局。"}

        ban_parts = []
        if ally_ban:
            ban_parts.append(f"我Ban:{ally_ban}")
        if enemy_ban:
            ban_parts.append(f"敌Ban:{enemy_ban}")
        ban_env = " / ".join(ban_parts) if ban_parts else "无Ban"

        match_id = f"live-{local_now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        m = Match(
            id=match_id,
            source="live_screen",
            started_at=started_at,
            duration=duration,
            season=season,
            server=server,
            mode="斗技",
            rank=rank,
            result=result,
            ban_env=ban_env,
            notes=notes,
            raw_json=json.dumps({"draft_history": history_copy}, ensure_ascii=False),
        )
        db.add(m)
        db.add(
            MatchPlayer(
                match_id=match_id,
                side="ally",
                player_id_hash="self",
                player_label="我方",
                onmyoji_id=ally_onmyoji,
                lineup_json=json.dumps(ally_picks, ensure_ascii=False),
            )
        )
        db.add(
            MatchPlayer(
                match_id=match_id,
                side="enemy",
                player_id_hash="opponent",
                player_label="对方",
                onmyoji_id=enemy_onmyoji,
                lineup_json=json.dumps(enemy_picks, ensure_ascii=False),
            )
        )

        recorded_bans: set[tuple[str, str]] = set()
        step = 0
        if history_copy:
            for ev in history_copy:
                if ev["action"] == "ban":
                    recorded_bans.add((ev["side"], ev["shikigami_id"]))
                db.add(
                    DraftAction(
                        match_id=match_id,
                        step=step,
                        side=ev["side"],
                        action=ev["action"],
                        shikigami_id=ev["shikigami_id"],
                        confidence=float(ev.get("confidence", 1.0)),
                        source=ev.get("source", "live_screen"),
                    )
                )
                step += 1
        else:
            for i in range(max(len(ally_picks), len(enemy_picks))):
                if i < len(ally_picks):
                    db.add(DraftAction(match_id=match_id, step=step, side="ally", action="pick", shikigami_id=ally_picks[i], confidence=1.0, source="live_screen"))
                    step += 1
                if i < len(enemy_picks):
                    db.add(DraftAction(match_id=match_id, step=step, side="enemy", action="pick", shikigami_id=enemy_picks[i], confidence=1.0, source="live_screen"))
                    step += 1
        if ally_ban and ("ally", ally_ban) not in recorded_bans:
            db.add(DraftAction(match_id=match_id, step=step, side="ally", action="ban", shikigami_id=ally_ban, confidence=1.0, source="live_screen"))
            step += 1
        if enemy_ban and ("enemy", enemy_ban) not in recorded_bans:
            db.add(DraftAction(match_id=match_id, step=step, side="enemy", action="ban", shikigami_id=enemy_ban, confidence=1.0, source="live_screen"))

        db.commit()
        with self._lock:
            self.completed_matches += 1
        return {"saved": True, "match_id": match_id}

    def get_state_snapshot(self) -> dict[str, Any]:
        if not self._name_map_cache:
            self._get_catalog_sorted()
        name_map = self._name_map_cache
        with SessionLocal() as db:
            interval_ms = int(get_setting(db, "recognition_interval_ms", 500))
            gpu_accel = bool(get_setting(db, "gpu_acceleration", True))

        with self._lock:
            return {
                "active": self.active,
                "source_mode": self.source_mode,
                "phase": self.phase,
                "scene_label": self.scene_label,
                "frames_processed": self.frames_processed,
                "completed_matches": self.completed_matches,
                "interval_ms": interval_ms,
                "gpu_acceleration": gpu_accel,
                "last_frame_ms": self.last_frame_ms,
                "last_frame_at": self.last_frame_at,
                "template_count": self.matcher.template_count,
                "skin_template_count": self.matcher.skin_template_count,
                "status_hint": self.status_hint,
                "pending_ally_name": self._pending_ally_name[1] if self._pending_ally_name else None,
                "pending_enemy_name": self._pending_enemy_name[1] if self._pending_enemy_name else None,
                "last_auto_saved_match": self.last_auto_saved_match,
                "ally_slots": [s.to_dict(name_map) for s in self.ally_slots],
                "enemy_slots": [s.to_dict(name_map) for s in self.enemy_slots],
                "ally_ban": self.ally_ban.to_dict(name_map),
                "enemy_ban": self.enemy_ban.to_dict(name_map),
                "draft_history": list(self.draft_history),
            }


recognition_engine = LiveRecognitionEngine()
