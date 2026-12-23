"""NetEase Dashen ADB Sync Engine (PLAN-v0.4 §1.2 - §1.4).

Calibrated against the real 3-level NetEase Dashen duel hierarchy:
  Level 1: 「斗技排行榜」 (本周斗技积分榜: ranked player list)
  Level 2: 「个人数据」 (排名 / 名士星级 / 区服 / 最近战绩 list with opponent & timestamps)
  Level 3: 「战斗详情」 (exact timestamp, duration, win/loss drums, 我方阵容 5 cards & 对方阵容 5 cards)

Uses our 257-Shikigami avatar template library (`data/icons/*.png`) with circular-masked
multi-scale matching to identify every lineup card on 「战斗详情」.
Strictly enforces:
- Serial execution (1 action at a time), mutual exclusion with live recognition
- Rate limiting (3–5s per navigation step, daily budget cap) & circuit breaker
- SHA-256 hashing of player identifiers, deduplication before tapping detail
- Automatic post-sync `stats_daily` recomputation & Model Arena retraining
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
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.config import ICONS_BATTLE_DIR, ICONS_DIR, RAW_DUMPS_DIR
from backend.db.database import SessionLocal
from backend.db.models import DraftAction, Match, MatchPlayer, Shikigami, SyncRun, local_now, to_local_iso
from backend.services.adb_client import ADBError, MuMuADBClient, UINode
from backend.services.image_io import cv_imwrite_unicode
from backend.services.settings_service import get_all_settings, get_setting, set_setting


CIRCUIT_BREAKER_PATTERNS: list[tuple[str, str]] = [
    ("验证码", "触发验证码/安全校验，已熔断停止"),
    ("安全验证", "触发安全验证，已熔断停止"),
    ("拖动滑块", "触发滑块验证，已熔断停止"),
    ("操作频繁", "页面提示操作频繁/限流，已熔断停止"),
    ("请求过于频繁", "页面提示请求过于频繁，已熔断停止"),
    ("访问过于频繁", "页面提示访问过于频繁，已熔断停止"),
    ("请先登录", "网易大神登录态失效，请先在 MuMu 手动重新登录"),
    ("登录已过期", "网易大神登录已过期，请先在 MuMu 手动重新登录"),
    ("一键登录", "检测到登录页，请先在 MuMu 手动登录网易大神"),
    ("加载失败", "页面加载失败，已熔断停止"),
    ("网络异常", "网络异常，已熔断停止"),
]


def hash_player_id(raw_name_or_id: str) -> str:
    clean = (raw_name_or_id or "").strip()
    if not clean:
        return ""
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()[:24]


def build_shikigami_lookup(db: Session) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for row in db.query(Shikigami).all():
        lookup[row.name.lower()] = row.id
        lookup[row.id.lower()] = row.id
        try:
            aliases = json.loads(row.aliases_json)
            for a in aliases:
                if isinstance(a, str) and a.strip():
                    lookup[a.strip().lower()] = row.id
        except Exception:
            pass
    return lookup


def parse_dashen_timestamp(text: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """Parse Chinese relative or absolute timestamps in the computer's local timezone."""
    ref = now or local_now()
    tz = ref.tzinfo or local_now().tzinfo
    if "刚刚" in text:
        return ref
    m = re.search(r"(\d+)\s*分钟前", text)
    if m:
        return ref - timedelta(minutes=int(m.group(1)))
    m = re.search(r"(\d+)\s*小时前", text)
    if m:
        return ref - timedelta(hours=int(m.group(1)))
    if "昨天" in text:
        return ref - timedelta(days=1)
    if "前天" in text:
        return ref - timedelta(days=2)
    m = re.search(r"(\d+)\s*天前", text)
    if m:
        return ref - timedelta(days=int(m.group(1)))
    m = re.search(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?", text)
    if m:
        try:
            hr = int(m.group(4)) if m.group(4) else 0
            mn = int(m.group(5)) if m.group(5) else 0
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), hr, mn, tzinfo=tz)
        except ValueError:
            return None
    m = re.search(r"(?<!\d)(\d{1,2})[-/月](\d{1,2})日?(?:\s+(\d{1,2}):(\d{2}))?(?!\d)", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        hr = int(m.group(3)) if m.group(3) else 0
        mn = int(m.group(4)) if m.group(4) else 0
        if 1 <= month <= 12 and 1 <= day <= 31:
            try:
                dt = datetime(ref.year, month, day, hr, mn, tzinfo=tz)
                if dt > ref + timedelta(days=2):
                    dt = dt.replace(year=ref.year - 1)
                return dt
            except ValueError:
                return None
    return None


def extract_ocr_text_from_png(png_path: str) -> str:
    try:
        res = subprocess.run(
            ["tesseract", png_path, "stdout", "-l", "chi_sim+eng", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=12,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass

    try:
        swift_code = f"""
import Foundation
import Vision
import AppKit
let url = URL(fileURLWithPath: "{png_path}")
if let img = NSImage(contentsOf: url),
   let tiff = img.tiffRepresentation,
   let bmp = NSBitmapImageRep(data: tiff),
   let cg = bmp.cgImage {{
    let req = VNRecognizeTextRequest()
    req.recognitionLanguages = ["zh-Hans", "en-US"]
    req.recognitionLevel = .accurate
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    try? handler.perform([req])
    let lines = (req.results ?? []).compactMap {{ $0.topCandidates(1).first?.string }}
    print(lines.joined(separator: "\\n"))
}}
"""
        res = subprocess.run(["swift", "-e", swift_code], capture_output=True, text=True, timeout=20)
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass

    return ""


def parse_battle_records_from_text(
    raw_text: str,
    shikigami_lookup: dict[str, str],
    server: str = "全服",
    season: str = "2026-S4",
    days_window: int = 7,
    now: Optional[datetime] = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Parse structured duel matches from text lines (kept for OCR fallback & unit tests)."""
    if not raw_text.strip():
        return [], False

    ref_now = now or datetime.now(timezone.utc)
    cutoff = ref_now - timedelta(days=max(1, days_window))
    reached_cutoff = False

    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    sorted_keys = sorted(
        [(k, v) for k, v in shikigami_lookup.items() if len(k) >= 2],
        key=lambda x: len(x[0]),
        reverse=True,
    )

    records: list[dict[str, Any]] = []
    current_block: list[str] = []

    for ln in lines:
        current_block.append(ln)
        if len(current_block) >= 6 or ("vs" in ln.lower()) or ("胜利" in ln or "失败" in ln):
            joined = " ".join(current_block)
            parsed_dt = parse_dashen_timestamp(joined, now=ref_now)
            if parsed_dt is not None and parsed_dt < cutoff:
                reached_cutoff = True
                current_block = []
                continue

            found_ids: list[str] = []
            low = joined.lower()
            for key, sid in sorted_keys:
                if key in low and sid not in found_ids:
                    found_ids.append(sid)
            if len(found_ids) >= 4:
                result = (
                    "ally_win"
                    if ("胜利" in joined or "胜 " in joined)
                    else ("enemy_win" if "失败" in joined else "unknown")
                )
                rank_m = re.search(r"(大名士|名士|\d+段|\d+星|\d{4}分)", joined)
                rank = rank_m.group(1) if rank_m else "名士"
                mid_point = min(5, max(1, len(found_ids) // 2))
                ally_ids = found_ids[:mid_point]
                enemy_ids = found_ids[mid_point : mid_point + 5]
                started_at = parsed_dt or ref_now
                day_key = started_at.strftime("%Y-%m-%d")
                sig = hashlib.sha256(
                    f"{day_key}|{server}|{rank}|{result}|{','.join(ally_ids)}|{','.join(enemy_ids)}".encode()
                ).hexdigest()[:16]
                records.append(
                    {
                        "id": f"dashen-{sig}",
                        "source": "dashen_adb",
                        "started_at": started_at.isoformat(),
                        "server": server,
                        "season": season,
                        "rank": rank,
                        "result": result,
                        "ally_lineup": ally_ids,
                        "enemy_lineup": enemy_ids,
                        "raw_text": joined,
                    }
                )
                current_block = []

    return records, reached_cutoff


ONMYOJI_IDS: tuple[str, ...] = ("seimei", "kagura", "hiromasa", "yaobikuni", "yorimitsu", "michinaga")
ONMYOJI_ID_SET: set[str] = set(ONMYOJI_IDS)


class BattleCardMatcher:
    """Matches 「战斗详情」 square 40-level Shikigami lineup cards AND circular 60-level Onmyoji avatars.

    Anchors card rows directly on the purple 6-star magatama strips (eliminating vertical bleed
    into headers or 60-level player avatars) and matches via vectorized 96x96 masked NCC over
    both `data/icons/` (Dashen circle portraits + head-zoom crops) and `data/icons_battle/`
    (official NetEase square battle portraits + head-zoom crops), plus a dedicated 6-Onmyoji
    circular avatar matcher for the level-60 Onmyoji icon between the section header and 5 cards.
    """

    PATCH_SIZE = 96
    MIN_CONFIDENCE = 0.48
    MIN_ONMYOJI_CONFIDENCE = 0.44

    def __init__(self) -> None:
        s = self.PATCH_SIZE
        yy, xx = np.mgrid[0:s, 0:s].astype(np.float32) / float(s)
        # Valid interior mask: inside circle r<=0.44, above purple star bar y<=0.72,
        # outside top-left diamond '40' badge (x+y>=0.42), below top border y>=0.06.
        self.mask_bool = (
            (((xx - 0.5) ** 2 + (yy - 0.5) ** 2) <= 0.44 ** 2)
            & (yy <= 0.72)
            & ((xx + yy) >= 0.42)
            & (yy >= 0.06)
        )
        # Onmyoji circular avatar mask: excludes outer gold rim (r<=0.42) & top-left '60'/'15' diamond (x+y>=0.46)
        self.onm_mask_bool = (
            (((xx - 0.5) ** 2 + (yy - 0.5) ** 2) <= 0.42 ** 2)
            & ((xx + yy) >= 0.46)
        )
        self._t_matrix: Optional[np.ndarray] = None
        self._t_meta: list[tuple[str, str]] = []
        self._onm_matrix: Optional[np.ndarray] = None
        self._onm_meta: list[tuple[str, str]] = []
        # 5x5 shift grid covers up to +-10px framing offset (e.g. SP Enma / SR Maestro face shift)
        self._shifts = [(dx, dy) for dy in (-10, -5, 0, 5, 10) for dx in (-10, -5, 0, 5, 10)]
        self._onm_shifts = [(dx, dy) for dy in (-8, -4, 0, 4, 8) for dx in (-8, -4, 0, 4, 8)]
        self.reload()

    def _encode_template(self, img: np.ndarray) -> np.ndarray:
        s = self.PATCH_SIZE
        im = cv2.resize(img, (s, s), interpolation=cv2.INTER_AREA)
        v = im[self.mask_bool].astype(np.float32).ravel()
        v -= v.mean()
        return v / (float(np.linalg.norm(v)) + 1e-6)

    def _encode_onmyoji_template(self, img: np.ndarray) -> np.ndarray:
        s = self.PATCH_SIZE
        im = cv2.resize(img, (s, s), interpolation=cv2.INTER_AREA)
        v = im[self.onm_mask_bool].astype(np.float32).ravel()
        v -= v.mean()
        return v / (float(np.linalg.norm(v)) + 1e-6)

    def reload(self) -> int:
        vecs: list[np.ndarray] = []
        meta: list[tuple[str, str]] = []
        onm_vecs: list[np.ndarray] = []
        onm_meta: list[tuple[str, str]] = []
        unique_sids: set[str] = set()

        def _add(sid: str, tag: str, img: np.ndarray) -> None:
            if img is None or img.size == 0:
                return
            vecs.append(self._encode_template(img))
            meta.append((sid, tag))
            unique_sids.add(sid)

        def _add_onm(oid: str, tag: str, img: np.ndarray) -> None:
            if img is None or img.size == 0:
                return
            onm_vecs.append(self._encode_onmyoji_template(img))
            onm_meta.append((oid, tag))

        if ICONS_DIR.exists():
            for p in ICONS_DIR.glob("*.png"):
                sid = p.stem
                if sid.startswith("_"):
                    continue
                im = cv2.imread(str(p))
                if im is None:
                    continue
                h, w = im.shape[:2]
                if sid in ONMYOJI_ID_SET:
                    # Also add zoomed head crop from Turn-6 Onmyoji icons as fallback template
                    _add_onm(sid, "icon_head", im[int(h * 0.08) : int(h * 0.68), int(w * 0.20) : int(w * 0.80)])
                    continue
                _add(sid, "icon", im)
                _add(sid, "icon_zoom", im[0 : int(h * 0.86), int(w * 0.07) : int(w * 0.93)])
                _add(sid, "icon_zoom2", im[int(h * 0.04) : int(h * 0.90), int(w * 0.07) : int(w * 0.93)])

        if ICONS_BATTLE_DIR.exists():
            for p in ICONS_BATTLE_DIR.glob("*.png"):
                sid = p.stem
                if sid.startswith("_"):
                    continue
                im = cv2.imread(str(p))
                if im is None:
                    continue
                h, w = im.shape[:2]
                if sid in ONMYOJI_ID_SET:
                    _add_onm(sid, "battle_circle", im)
                    _add_onm(sid, "battle_zoom", im[int(h * 0.04) : int(h * 0.96), int(w * 0.04) : int(w * 0.96)])
                    continue
                _add(sid, "battle_full", im)
                _add(sid, "battle_head", im[0 : int(h * 0.80), int(w * 0.10) : int(w * 0.90)])
                _add(sid, "battle_head2", im[0 : int(h * 0.72), int(w * 0.14) : int(w * 0.86)])

        self._t_meta = meta
        self._t_matrix = np.stack(vecs, axis=0) if vecs else None
        self._onm_meta = onm_meta
        self._onm_matrix = np.stack(onm_vecs, axis=0) if onm_vecs else None
        return len(unique_sids)

    def match_onmyoji_circle(self, patch_bgr: np.ndarray) -> tuple[Optional[str], float]:
        """Match a cropped Dashen level-60 circular Onmyoji avatar against the 6 Onmyoji templates."""
        if patch_bgr is None or patch_bgr.size == 0 or self._onm_matrix is None:
            return None, 0.0
        s = self.PATCH_SIZE
        c = cv2.resize(patch_bgr, (s, s), interpolation=cv2.INTER_AREA)
        if float(c[20:76, 20:76].std()) < 10.0:
            return None, 0.0

        q_vecs: list[np.ndarray] = []
        for dx, dy in self._onm_shifts:
            if dx == 0 and dy == 0:
                sh = c
            else:
                mat = np.float32([[1, 0, dx], [0, 1, dy]])
                sh = cv2.warpAffine(c, mat, (s, s), borderMode=cv2.BORDER_REPLICATE)
            v = sh[self.onm_mask_bool].astype(np.float32).ravel()
            v -= v.mean()
            q_vecs.append(v / (float(np.linalg.norm(v)) + 1e-6))

        q_mat = np.stack(q_vecs, axis=0)
        scores = (self._onm_matrix @ q_mat.T).max(axis=1)
        per_oid: dict[str, float] = {}
        for idx, (oid, _) in enumerate(self._onm_meta):
            sc = float(scores[idx])
            if oid not in per_oid or sc > per_oid[oid]:
                per_oid[oid] = sc
        ranked = sorted(per_oid.items(), key=lambda x: x[1], reverse=True)
        if not ranked:
            return None, 0.0
        best_oid, best_sc = ranked[0]
        if best_sc < self.MIN_ONMYOJI_CONFIDENCE:
            return None, round(max(0.0, best_sc), 3)
        return best_oid, round(max(0.0, min(1.0, best_sc)), 3)

    @staticmethod
    def _find_circle_in_roi(roi: np.ndarray, expected_size: int) -> Optional[tuple[int, int, int, int]]:
        """Find the leftmost circular gold-rimmed Onmyoji avatar inside a white-panel ROI."""
        if roi is None or roi.size == 0 or expected_size < 40:
            return None
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        fg = ((hsv[:, :, 2] < 215) | (hsv[:, :, 1] > 35)).astype(np.uint8)
        closed = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
        num_lbl, _, stats, _ = cv2.connectedComponentsWithStats(closed)
        best_box: Optional[tuple[int, int, int, int]] = None
        best_x = 1e9
        lo_sz = int(expected_size * 0.58)
        hi_sz = int(expected_size * 1.32)
        for i in range(1, num_lbl):
            x, y, cw, ch, _area = stats[i]
            if lo_sz <= cw <= hi_sz and lo_sz <= ch <= hi_sz and 0.78 <= (cw / max(1, ch)) <= 1.28:
                if x < best_x:
                    best_x = x
                    best_box = (int(x), int(y), int(x + cw), int(y + ch))
        return best_box

    def detect_onmyoji_above_card_row(
        self, bgr: np.ndarray, cy1: int, cy2: int, cards: list[tuple[int, int, int, int]]
    ) -> tuple[Optional[str], float]:
        """Locate & match the circular level-60 Onmyoji avatar sitting between section title and 5 Shikigami cards."""
        if bgr is None or bgr.size == 0 or not cards:
            return None, 0.0
        h, w = bgr.shape[:2]
        # Estimate true card size using both vertical height and inter-card pitch (robust even on cropped screenshots!)
        card_h = cy2 - cy1
        if len(cards) >= 2:
            pitches = [cards[i + 1][0] - cards[i][0] for i in range(len(cards) - 1)]
            med_pitch = float(np.median(pitches))
            eff_h = max(card_h, int(round(med_pitch * 0.74)))
        else:
            eff_h = card_h

        # Actual card top is cy2 - eff_h; Onmyoji circle sits ~0.20*eff_h .. 1.65*eff_h above card top
        card_top = max(0, cy2 - eff_h)
        by1 = max(0, int(card_top - eff_h * 1.65))
        by2 = max(by1 + 20, int(card_top - eff_h * 0.12))
        if by2 - by1 < int(eff_h * 0.65):
            return None, 0.0

        bx1 = max(0, int(cards[0][0] - eff_h * 0.15))
        bx2 = min(w, int(cards[0][0] + eff_h * 2.35))
        roi = bgr[by1:by2, bx1:bx2]
        box = self._find_circle_in_roi(roi, eff_h)
        if box is None:
            return None, 0.0
        x1, y1, x2, y2 = box
        return self.match_onmyoji_circle(bgr[by1 + y1 : by1 + y2, bx1 + x1 : bx1 + x2])

    def detect_onmyoji_below_header(
        self, bgr: np.ndarray, header_y2: int, header_x1: int
    ) -> tuple[Optional[str], float]:
        """Locate & match the circular level-60 Onmyoji avatar directly below 「我方阵容」/「对方阵容」."""
        if bgr is None or bgr.size == 0:
            return None, 0.0
        h, w = bgr.shape[:2]
        exp_sz = max(64, int(round(h * 195 / 1440)))
        by1 = max(0, header_y2 + int(h * 0.015))
        by2 = min(h, by1 + int(exp_sz * 1.95))
        if by2 - by1 < int(exp_sz * 0.65):
            return None, 0.0
        bx1 = max(0, header_x1 - int(w * 0.03))
        bx2 = min(w, header_x1 + int(exp_sz * 2.40))
        roi = bgr[by1:by2, bx1:bx2]
        box = self._find_circle_in_roi(roi, exp_sz)
        if box is None:
            return None, 0.0
        x1, y1, x2, y2 = box
        return self.match_onmyoji_circle(bgr[by1 + y1 : by1 + y2, bx1 + x1 : bx1 + x2])

    def match_card(self, card_bgr: np.ndarray) -> tuple[Optional[str], float]:
        if card_bgr is None or card_bgr.size == 0 or self._t_matrix is None:
            return None, 0.0
        s = self.PATCH_SIZE
        c = cv2.resize(card_bgr, (s, s), interpolation=cv2.INTER_AREA)
        # Reject blank/empty 6th placeholder card (uniform white/gray interior)
        if float(c[20:65, 25:75].std()) < 12.0:
            return None, 0.0

        q_vecs: list[np.ndarray] = []
        for dx, dy in self._shifts:
            if dx == 0 and dy == 0:
                sh = c
            else:
                mat = np.float32([[1, 0, dx], [0, 1, dy]])
                sh = cv2.warpAffine(c, mat, (s, s), borderMode=cv2.BORDER_REPLICATE)
            v = sh[self.mask_bool].astype(np.float32).ravel()
            v -= v.mean()
            q_vecs.append(v / (float(np.linalg.norm(v)) + 1e-6))

        q_mat = np.stack(q_vecs, axis=0)  # (6, D)
        scores = (self._t_matrix @ q_mat.T).max(axis=1)  # (N_t,)
        best_idx = int(np.argmax(scores))
        best_score = float(scores[best_idx])
        best_sid = self._t_meta[best_idx][0]
        if best_score < self.MIN_CONFIDENCE:
            return None, round(max(0.0, best_score), 3)
        return best_sid, round(max(0.0, min(1.0, best_score)), 3)

    @staticmethod
    def find_card_rows_by_stars(bgr: np.ndarray) -> list[tuple[int, int, list[tuple[int, int, int, int]]]]:
        """Locate lineup card rows anchored strictly on the purple 6-star magatama strip."""
        h, w = bgr.shape[:2]
        b = bgr[:, :, 0].astype(np.int16)
        g = bgr[:, :, 1].astype(np.int16)
        r = bgr[:, :, 2].astype(np.int16)
        # Vivid magenta 6-star magatama mask (excludes duller purple SR outer frames)
        purple = (r > 165) & (b > 170) & ((r - g) > 65) & ((b - g) > 70)
        row_counts = purple.sum(axis=1)

        # Require multi-card star width (~260px on 2560w) so a single SR card's bottom purple border
        # never pulls the row anchor downward.
        min_row_px = max(60, int(round(w * 260 / 2560)))
        min_band_h = max(8, int(round(h * 12 / 1440)))
        in_band = False
        bands: list[tuple[int, int]] = []
        start = 0
        for y in range(h):
            if row_counts[y] > min_row_px and not in_band:
                in_band = True
                start = y
            elif row_counts[y] <= min_row_px and in_band:
                in_band = False
                if y - start >= min_band_h:
                    bands.append((start, y))
        if in_band and h - start >= min_band_h:
            bands.append((start, h))

        card_h = max(64, int(round(h * 220 / 1440)))
        pad_bot = max(2, int(round(h * 8 / 1440)))
        close_w = max(10, int(round(w * 28 / 2560)))
        min_star_w = max(36, int(round(w * 60 / 2560)))

        rows: list[tuple[int, int, list[tuple[int, int, int, int]]]] = []
        for y1, y2 in bands:
            cy2 = min(h, y2 + pad_bot)
            cy1 = max(0, cy2 - card_h)
            col_counts = purple[y1:y2, :].sum(axis=0)
            mask_x = (col_counts > 2).astype(np.uint8)
            kernel = np.ones((1, close_w), np.uint8)
            closed = cv2.morphologyEx(mask_x.reshape(1, -1), cv2.MORPH_CLOSE, kernel).ravel()
            cards: list[tuple[int, int, int, int]] = []
            in_x = False
            xs = 0
            for x in range(w):
                if closed[x] > 0 and not in_x:
                    in_x = True
                    xs = x
                elif closed[x] == 0 and in_x:
                    in_x = False
                    if x - xs >= min_star_w:
                        xc = (xs + x) // 2
                        cx1 = max(0, xc - card_h // 2)
                        cx2 = min(w, cx1 + card_h)
                        cards.append((cx1, cy1, cx2, cy2))
            if in_x and w - xs >= min_star_w:
                xc = (xs + w) // 2
                cx1 = max(0, xc - card_h // 2)
                cx2 = min(w, cx1 + card_h)
                cards.append((cx1, cy1, cx2, cy2))
            if len(cards) >= 3:
                rows.append((cy1, cy2, cards))
        return rows

    def detect_ally_and_enemy_rows(
        self, bgr: np.ndarray
    ) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
        """Extract matched (shikigami_id, confidence) lists for Ally (top row) and Enemy (bottom row)."""
        rows = self.find_card_rows_by_stars(bgr)
        if len(rows) < 2:
            return [], []

        def _match_row(boxes: list[tuple[int, int, int, int]]) -> list[tuple[str, float]]:
            matched: list[tuple[str, float]] = []
            for cx1, cy1, cx2, cy2 in boxes:
                sid, conf = self.match_card(bgr[cy1:cy2, cx1:cx2])
                if sid:
                    matched.append((sid, conf))
                if len(matched) >= 5:
                    break
            return matched

        ally_cards = _match_row(rows[0][2])
        enemy_cards = _match_row(rows[1][2])
        return ally_cards, enemy_cards

    def detect_cards_in_band(self, bgr: np.ndarray, y_top: int, y_bot: int) -> list[tuple[str, float]]:
        """Detect Shikigami lineup cards inside [y_top:y_bot] using star-strip anchoring."""
        h = bgr.shape[0]
        y1 = max(0, min(h - 10, y_top))
        y2 = max(y1 + 20, min(h, y_bot))
        rows = self.find_card_rows_by_stars(bgr[y1:y2])
        if not rows:
            return []
        matched: list[tuple[str, float]] = []
        for cx1, cy1, cx2, cy2 in rows[0][2]:
            sid, conf = self.match_card(bgr[y1 + cy1 : y1 + cy2, cx1:cx2])
            if sid:
                matched.append((sid, conf))
            if len(matched) >= 5:
                break
        return matched


MIN_DASHEN_DURATION_SEC = 10


def parse_dashen_profile_rank(boxes: list[dict[str, Any]], sw: int, sh: int) -> tuple[Optional[int], Optional[int]]:
    """Extract player's exact (stars, score) from 「个人数据」 header.

    Distinguishes 「斗技积分」 (<3000 pts -> (None, score)) from 「名士星级」 (>=3000 pts -> (stars, 3000+30*stars)).
    NEVER slices a 4-digit <3000 score like '2656' into '265星'!
    """
    def _find_value_above(label_box: dict[str, Any]) -> Optional[str]:
        lcx = (label_box["x1"] + label_box["x2"]) / 2.0
        ly = label_box["y1"]
        cands: list[tuple[float, str]] = []
        for b in boxes:
            if b is label_box:
                continue
            bcx = (b["x1"] + b["x2"]) / 2.0
            dy = ly - b["y1"]
            if 10 <= dy <= int(sh * 0.16) and abs(bcx - lcx) <= int(sw * 0.10):
                if re.search(r"\d", b["text"]):
                    cands.append((abs(bcx - lcx) + dy * 0.2, b["text"].strip()))
        if not cands:
            return None
        cands.sort(key=lambda x: x[0])
        return cands[0][1]

    def _classify_rank_text(text: str, expect_score: bool) -> tuple[Optional[int], Optional[int]]:
        clean = (text or "").strip()
        if not clean or "%" in clean:
            return None, None
        m = re.search(r"(\d+)", clean)
        if not m:
            return None, None
        digits = m.group(1)
        val = int(digits)
        if expect_score:
            # 「斗技积分」: 4-5 digit score (e.g. 2656 or 3450); strip glued icon '8' if 5 digits
            if len(digits) == 5 and digits[0] == "8" and 1000 <= int(digits[1:]) <= 9999:
                val = int(digits[1:])
            if 1000 <= val < 3000:
                return None, val
            if 3000 <= val <= 25000:
                return score_to_duel_stars(val), val
            return None, None
        # 「名士星级」: 1-3 digit star count (1..399); handle glued OCR icon like '25155' -> 155
        if len(digits) in (1, 2, 3) and 1 <= val <= 399:
            return val, 3000 + val * 30
        if len(digits) == 4:
            if 1000 <= val < 3000:
                return None, val
            if 3000 <= val <= 25000:
                return score_to_duel_stars(val), val
        if len(digits) == 5:
            tail3 = int(digits[-3:])
            if 50 <= tail3 <= 399:
                return tail3, 3000 + tail3 * 30
        return None, None

    # 1) Explicit 「斗技积分」 label -> score mode (<3000 stays exact score, >=3000 converts to stars)
    score_label = next((b for b in boxes if "斗技积分" in b["text"] or "积分" in b["text"]), None)
    if score_label is not None:
        raw_val = _find_value_above(score_label)
        if raw_val:
            st, sc = _classify_rank_text(raw_val, expect_score=True)
            if st is not None or sc is not None:
                return st, sc

    # 2) Explicit 「名士星级」 / 「名土星级」 label -> stars mode
    star_label = next((b for b in boxes if any(k in b["text"] for k in ("名士星级", "名土星级", "星级"))), None)
    if star_label is not None:
        raw_val = _find_value_above(star_label)
        if raw_val:
            st, sc = _classify_rank_text(raw_val, expect_score=False)
            if st is not None or sc is not None:
                return st, sc

    # 3) Standard header coordinate band fallback
    for b in boxes:
        if int(sh * 0.43) <= b["y1"] <= int(sh * 0.55) and int(sw * 0.34) <= b["x1"] <= int(sw * 0.50):
            st, sc = _classify_rank_text(b["text"], expect_score=False)
            if st is not None or sc is not None:
                return st, sc
    return None, None


def parse_dashen_profile_stars(boxes: list[dict[str, Any]], sw: int, sh: int) -> Optional[int]:
    """Backward-compatible helper returning player's exact star count (None if player is <3000 score)."""
    stars, _ = parse_dashen_profile_rank(boxes, sw, sh)
    return stars


def parse_leaderboard_row_rank_val(
    boxes: list[dict[str, Any]], row_cy: int, sw: int, sh: int = 1440
) -> tuple[Optional[int], Optional[int]]:
    """Extract (stars, score) from right-side badge of a leaderboard row.

    Examples:
      '★167'  -> (167, 8010)
      '25155' -> (155, 7650)
      '★2656' -> (None, 2656)   # <3000 points: display as 2656分, NEVER 265星!
      '¥2655' -> (None, 2655)
    """
    max_dy = max(65, int(sh * 0.08))
    cands: list[tuple[float, Optional[int], Optional[int]]] = []
    for b in boxes:
        if not (int(sw * 0.65) <= b["x1"] <= int(sw * 0.88)):
            continue
        bcy = (b["y1"] + b["y2"]) // 2
        dy = abs(bcy - row_cy)
        if dy > max_dy:
            continue
        txt = b["text"].strip()
        if "%" in txt or "场次" in txt or "胜率" in txt:
            continue
        m = re.search(r"(\d+)", txt)
        if not m:
            continue
        digits = m.group(1)
        val = int(digits)
        if len(digits) == 4:
            if 1000 <= val < 3000:
                cands.append((dy, None, val))
            elif 3000 <= val <= 25000:
                cands.append((dy, score_to_duel_stars(val), val))
        elif len(digits) == 5:
            # Handle OCR icon glued to digits: '25155' (★155) vs '82656' (2656)
            tail4 = int(digits[-4:])
            tail3 = int(digits[-3:])
            if digits[0] == "8" and 1000 <= tail4 < 3000:
                cands.append((dy, None, tail4))
            elif 50 <= tail3 <= 399:
                cands.append((dy, tail3, 3000 + tail3 * 30))
        elif len(digits) in (1, 2, 3) and 1 <= val <= 399:
            cands.append((dy, val, 3000 + val * 30))
    if not cands:
        return None, None
    cands.sort(key=lambda x: x[0])
    return cands[0][1], cands[0][2]


def parse_leaderboard_row_stars(boxes: list[dict[str, Any]], row_cy: int, sw: int, sh: int = 1440) -> Optional[int]:
    """Backward-compatible wrapper returning star count (None if <3000 score)."""
    stars, _ = parse_leaderboard_row_rank_val(boxes, row_cy, sw, sh)
    return stars


def parse_leaderboard_row_rank(boxes: list[dict[str, Any]], row_cy: int, sw: int, sh: int = 1440) -> Optional[int]:
    """Extract integer leaderboard rank (4..500) from the left rank column of a leaderboard row."""
    max_dy = max(65, int(sh * 0.08))
    cands: list[tuple[float, int]] = []
    for b in boxes:
        if not (int(sw * 0.16) <= b["x1"] <= int(sw * 0.29)):
            continue
        bcy = (b["y1"] + b["y2"]) // 2
        dy = abs(bcy - row_cy)
        if dy > max_dy:
            continue
        m = re.fullmatch(r"(\d{1,3})", b["text"].strip())
        if m:
            val = int(m.group(1))
            if 1 <= val <= 500:
                cands.append((dy, val))
    if not cands:
        return None
    cands.sort(key=lambda x: x[0])
    return cands[0][1]


def score_to_duel_stars(score: int) -> Optional[int]:
    """Convert Onmyoji Duel score (>=3000, 30 pts/star above 名士) to star count. Scores <3000 have no stars."""
    if 3000 <= score <= 25000:
        return max(1, int(round((score - 3000) / 30.0)))
    return None


def format_duel_rank_from_score(score: int) -> Optional[str]:
    """Format duel score: <3000 -> '{score}分' (exact points); >=3000 -> '{stars}星'."""
    if 1000 <= score < 3000:
        return f"{int(score)}分"
    if 3000 <= score <= 25000:
        st = score_to_duel_stars(int(score))
        return f"{st}星" if st is not None else None
    return None


def parse_row_score(text: str) -> Optional[int]:
    """Parse 4-5 digit duel score from a 「最近战绩」 row (supports both <3000 e.g. '88 2321'/'、2235' and >=3000 e.g. '87670')."""
    clean = (text or "").strip()
    if not clean or ":" in clean or "%" in clean:
        return None
    # Strip glued leading '8' (misread trophy icon in '87670', '86615', '82403') when last 4 digits are a valid score
    m5 = re.search(r"(?<!\d)8(\d{4})(?!\d)", clean)
    if m5:
        v4 = int(m5.group(1))
        if 1000 <= v4 <= 9999:
            return v4
    m = re.search(r"(?<!\d)(\d{4,5})(?!\d)", clean)
    if m:
        val = int(m.group(1))
        if 1000 <= val <= 25000:
            return val
    return None


def parse_row_score_stars(text: str) -> Optional[int]:
    """Backward-compatible wrapper returning stars only for >=3000 scores (None for <3000)."""
    sc = parse_row_score(text)
    return score_to_duel_stars(sc) if sc is not None else None


def parse_current_leaderboard_server(boxes: list[dict[str, Any]], sw: int, sh: int) -> tuple[str, Optional[tuple[int, int]]]:
    """Read current server pill text (e.g. '全服', '春之樱') & tap center at top-right of 「斗技排行榜」."""
    cands = []
    for b in boxes:
        if b["x1"] >= int(sw * 0.76) and int(sh * 0.11) <= b["y1"] <= int(sh * 0.24):
            txt = b["text"].strip()
            if txt and len(txt) <= 12 and "排行榜" not in txt and "积分榜" not in txt:
                cands.append((b["y1"], txt, ((b["x1"] + b["x2"]) // 2, (b["y1"] + b["y2"]) // 2)))
    if cands:
        cands.sort(key=lambda x: x[0])
        return cands[0][1], cands[0][2]
    return "全服", (int(sw * 0.90), int(sh * 0.175))


def parse_server_picker_items(boxes: list[dict[str, Any]], sw: int, sh: int) -> list[tuple[str, int, int]]:
    """Parse visible server items (name, tap_x, tap_y) from 「选择服务器」 3-column grid."""
    items: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    for b in boxes:
        if not (int(sw * 0.16) <= b["x1"] <= int(sw * 0.85)):
            continue
        if not (int(sh * 0.22) <= b["y1"] <= int(sh * 0.94)):
            continue
        txt = b["text"].strip()
        if (
            not txt
            or len(txt) < 2
            or len(txt) > 14
            or txt in ("选择服务器", "已选", "全服", "斗技排行榜")
            or txt.isdigit()
            or "%" in txt
            or "胜率" in txt
            or "场次" in txt
        ):
            continue
        if txt in seen:
            continue
        seen.add(txt)
        cx = (b["x1"] + b["x2"]) // 2
        # Tap slightly above label text (right on the server emblem / card center)
        cy = max(int(sh * 0.18), ((b["y1"] + b["y2"]) // 2) - int(sh * 0.04))
        items.append((txt, cx, cy))
    items.sort(key=lambda x: (x[2] // max(1, int(sh * 0.15)), x[1]))
    return items


def parse_leaderboard_row_games(boxes: list[dict[str, Any]], row_cy: int, sw: int, sh: int = 1440) -> Optional[int]:
    """Extract weekly match count (e.g. '场次：242' / '圽次：354') from a leaderboard row."""
    dy_offset = int(sh * 0.042)
    max_dy = max(65, int(sh * 0.08))
    for b in boxes:
        if not (int(sw * 0.42) <= b["x1"] <= int(sw * 0.72)):
            continue
        bcy = (b["y1"] + b["y2"]) // 2
        if abs(bcy - (row_cy + dy_offset)) > max_dy:
            continue
        txt = b["text"].strip()
        m = re.search(r"(?:场次|圽次|次)\s*[:：]?\s*(\d{1,4})", txt)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 9999:
                return val
    return None


def parse_dashen_profile_games(boxes: list[dict[str, Any]], sw: int, sh: int) -> Optional[int]:
    """Extract player's exact 周场次 count from 「个人数据」 header (anchored on '周场次' label)."""
    label_box = next((b for b in boxes if "周场次" in b["text"]), None)
    if label_box is not None:
        lcx = (label_box["x1"] + label_box["x2"]) / 2.0
        ly = label_box["y1"]
        cands = []
        for b in boxes:
            if b is label_box:
                continue
            bcx = (b["x1"] + b["x2"]) / 2.0
            dy = ly - b["y1"]
            if 10 <= dy <= int(sh * 0.16) and abs(bcx - lcx) <= int(sw * 0.10):
                m = re.search(r"^(\d{1,4})$", b["text"].strip())
                if m:
                    cands.append((abs(bcx - lcx) + dy * 0.2, int(m.group(1))))
        if cands:
            cands.sort(key=lambda x: x[0])
            return cands[0][1]

    # Fallback coordinate band for 周场次 (middle metric column between 名士星级 and 周胜率)
    for b in boxes:
        if int(sh * 0.43) <= b["y1"] <= int(sh * 0.55) and int(sw * 0.50) <= b["x1"] <= int(sw * 0.65):
            m = re.search(r"^(\d{1,4})$", b["text"].strip())
            if m:
                return int(m.group(1))
    return None


WATERMARKS_SETTING_KEY = "dashen_player_watermarks"


def _load_player_watermarks(db: Session) -> dict[str, dict[str, Any]]:
    raw = get_setting(db, WATERMARKS_SETTING_KEY, {})
    return raw if isinstance(raw, dict) else {}


def _lookup_player_watermark(watermarks: dict[str, dict[str, Any]], player_name: str) -> Optional[dict[str, Any]]:
    if not player_name or not watermarks:
        return None
    ph = hash_player_id(player_name)
    if ph in watermarks:
        return watermarks[ph]
    # Tolerate 1-char OCR typo on >=4-char player names (e.g. 'cvbjgdst' vs 'cvbigdst')
    clean = player_name.strip()
    if len(clean) >= 4:
        for wm in watermarks.values():
            wn = str(wm.get("player_name", "")).strip()
            if len(wn) == len(clean):
                diffs = sum(1 for a, b in zip(clean, wn) if a != b)
                if diffs <= 1:
                    return wm
    return None


def _save_player_watermark(
    db: Session,
    player_name: str,
    week_games: Optional[int],
    days_window: int,
    latest_match_at: Optional[datetime],
) -> None:
    if not player_name:
        return
    watermarks = _load_player_watermarks(db)
    ph = hash_player_id(player_name)
    prev = watermarks.get(ph) or {}
    prev_days = int(prev.get("days_window", 0) or 0)
    prev_games = prev.get("week_games")
    prev_latest = prev.get("latest_match_at")

    latest_iso = prev_latest
    if latest_match_at is not None:
        cand_iso = to_local_iso(latest_match_at)
        if not latest_iso or (cand_iso and cand_iso > latest_iso):
            latest_iso = cand_iso

    watermarks[ph] = {
        "player_name": player_name.strip(),
        "week_games": week_games if week_games is not None else prev_games,
        "days_window": max(prev_days, int(days_window)),
        "latest_match_at": latest_iso,
        "updated_at": local_now().isoformat(),
    }
    set_setting(db, WATERMARKS_SETTING_KEY, watermarks)


def is_dashen_row_already_saved(
    db: Session,
    player_name: str,
    opp_name: str,
    dt: datetime,
    require_player_souls: bool = False,
) -> bool:
    """Mirror-aware pre-tap dedup: checks if this battle already exists in DB (from either player's perspective).

    A player cannot finish two different duels within +-2 minutes, so matching player_hash on EITHER
    ally or enemy side within +-2 minutes catches both direct re-scrapes and Top-100 mirror matchups
    even if OCR misspelled 1 character of the opponent's name.

    When `require_player_souls=True`, returns False if the existing match was saved from the opponent's
    perspective and still has no Souls on `player_name`'s side, allowing the crawler to open the mirror
    battle once and backfill `enemy_souls` cleanly.
    """
    p_hash = hash_player_id(player_name)
    if not p_hash:
        return False
    t_lo = dt - timedelta(minutes=2)
    t_hi = dt + timedelta(minutes=2)
    hit = (
        db.query(Match.id, MatchPlayer.side)
        .join(MatchPlayer, MatchPlayer.match_id == Match.id)
        .filter(
            Match.source == "dashen_adb",
            Match.started_at >= t_lo,
            Match.started_at <= t_hi,
            MatchPlayer.player_id_hash == p_hash,
        )
        .first()
    )
    if hit is not None:
        if require_player_souls:
            mid, side = hit[0], hit[1]
            m = db.get(Match, mid)
            if m and m.raw_json:
                try:
                    rj = json.loads(m.raw_json)
                except Exception:
                    rj = {}
                key = "ally_souls" if side == "ally" else "enemy_souls"
                existing_side_souls = rj.get(key) or []
                other_key = "enemy_souls" if side == "ally" else "ally_souls"
                other_side_souls = rj.get(other_key) or []
                # Only enter already-saved match to backfill Enemy Souls when it's a fresh Soul-enabled mirror match
                if side == "enemy" and not any(existing_side_souls) and any(other_side_souls):
                    return False
        return True
    # Also check if both sides match via opponent hash in case player_name had a 1-char OCR variant
    o_hash = hash_player_id(opp_name)
    if o_hash and opp_name != "对手":
        opp_hit = (
            db.query(Match.id, MatchPlayer.side)
            .join(MatchPlayer, MatchPlayer.match_id == Match.id)
            .filter(
                Match.source == "dashen_adb",
                Match.started_at >= dt - timedelta(minutes=1),
                Match.started_at <= dt + timedelta(minutes=1),
                MatchPlayer.player_id_hash == o_hash,
            )
            .all()
        )
        if opp_hit:
            for mid, opp_side in opp_hit:
                m = db.get(Match, mid)
                if not m or not m.raw_json:
                    continue
                try:
                    rj = json.loads(m.raw_json)
                except Exception:
                    continue
                for nm in (str(rj.get("ally_player", "")), str(rj.get("enemy_player", ""))):
                    if nm and len(nm) == len(player_name) and sum(1 for a, b in zip(nm, player_name) if a != b) <= 1:
                        if require_player_souls and opp_side == "ally":
                            if any(rj.get("ally_souls") or []) and not any(rj.get("enemy_souls") or []):
                                return False
                        return True
    return False


def _align_souls_to_lineup(source_ids: list[str], source_souls: list[str], target_ids: list[str]) -> list[str]:
    """Align scraped 5 Souls from `source_ids` order onto `target_ids` order (handles duplicate Shikigami)."""
    if not source_souls or not any(source_souls):
        return []
    buckets: dict[str, list[str]] = {}
    for idx, sid in enumerate(source_ids):
        sl = str(source_souls[idx]).strip() if idx < len(source_souls) else ""
        buckets.setdefault(sid, []).append(sl)
    out: list[str] = []
    for sid in target_ids:
        arr = buckets.get(sid)
        out.append(arr.pop(0) if arr else "")
    return out if any(out) else []


def merge_mirror_match_souls(
    db: Session,
    started_at: datetime,
    ally_ids: list[str],
    enemy_ids: list[str],
    ally_souls: list[str],
    enemy_souls: Optional[list[str]] = None,
) -> tuple[bool, bool]:
    """Check if battle already exists (same or mirrored sides) and merge newly scraped Souls into missing side(s).

    Returns `(is_duplicate, souls_merged)`.
    """
    target_pair = tuple(sorted([tuple(sorted(ally_ids)), tuple(sorted(enemy_ids))]))
    candidates = (
        db.query(Match)
        .filter(
            Match.source == "dashen_adb",
            Match.started_at >= started_at - timedelta(minutes=2),
            Match.started_at <= started_at + timedelta(minutes=2),
        )
        .all()
    )
    for m in candidates:
        ally_mp = next((p for p in m.players if p.side == "ally"), None)
        enemy_mp = next((p for p in m.players if p.side == "enemy"), None)
        if not ally_mp or not enemy_mp:
            continue
        try:
            ea_list = json.loads(ally_mp.lineup_json)
            ee_list = json.loads(enemy_mp.lineup_json)
        except Exception:
            continue
        if tuple(sorted([tuple(sorted(ea_list)), tuple(sorted(ee_list))])) != target_pair:
            continue

        # Found existing match! Merge any newly captured Souls into empty side(s)
        merged = False
        if any(ally_souls or []) or any(enemy_souls or []):
            try:
                rj = json.loads(m.raw_json or "{}")
            except Exception:
                rj = {}
            same_orientation = tuple(sorted(ea_list)) == tuple(sorted(ally_ids))
            if same_orientation:
                if any(ally_souls or []) and not any(rj.get("ally_souls") or []):
                    aligned = _align_souls_to_lineup(ally_ids, ally_souls, ea_list)
                    if aligned:
                        rj["ally_souls"] = aligned
                        merged = True
                if any(enemy_souls or []) and not any(rj.get("enemy_souls") or []):
                    aligned = _align_souls_to_lineup(enemy_ids, enemy_souls or [], ee_list)
                    if aligned:
                        rj["enemy_souls"] = aligned
                        merged = True
            else:
                # Mirrored match: current scraper's `ally` IS the existing match's `enemy`!
                if any(ally_souls or []) and not any(rj.get("enemy_souls") or []):
                    aligned = _align_souls_to_lineup(ally_ids, ally_souls, ee_list)
                    if aligned:
                        rj["enemy_souls"] = aligned
                        merged = True
                if any(enemy_souls or []) and not any(rj.get("ally_souls") or []):
                    aligned = _align_souls_to_lineup(enemy_ids, enemy_souls or [], ea_list)
                    if aligned:
                        rj["ally_souls"] = aligned
                        merged = True
            if merged:
                m.raw_json = json.dumps(rj, ensure_ascii=False)
                db.commit()
                try:
                    from backend.services.soul_matcher import invalidate_soul_profile_cache

                    invalidate_soul_profile_cache()
                except Exception:
                    pass
        return True, merged
    return False, False


def is_dashen_lineup_duplicate(
    db: Session, started_at: datetime, ally_ids: list[str], enemy_ids: list[str]
) -> bool:
    """Symmetric mirror-proof dedup at persist time: checks same minute (+-2m) + unordered {ally, enemy} lineups."""
    is_dup, _ = merge_mirror_match_souls(db, started_at, ally_ids, enemy_ids, [])
    return is_dup


def parse_dashen_duration_sec(text: str) -> Optional[int]:
    """Parse match duration in seconds from Dashen OCR text (supports mm:ss, X分Y秒, X秒)."""
    if not text:
        return None
    cleaned = re.sub(r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?", " ", text)
    cleaned = re.sub(r"\b\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}\b", " ", cleaned)
    m_cn = re.search(r"(\d{1,2})\s*分\s*(\d{1,2})\s*秒", cleaned)
    if m_cn:
        return int(m_cn.group(1)) * 60 + int(m_cn.group(2))
    m_colon = re.search(r"(?:时长|耗时|战斗时长)?\s*(\d{1,2})\s*[:：]\s*(\d{2})\b", cleaned)
    if m_colon:
        mins, secs = int(m_colon.group(1)), int(m_colon.group(2))
        if mins <= 59 and secs <= 59:
            return mins * 60 + secs
    m_sec = re.search(r"(?:时长|耗时|战斗时长)?\s*(\d{1,3})\s*秒", cleaned)
    if m_sec:
        return int(m_sec.group(1))
    return None


def parse_battle_detail_screens(
    top_png_path: str,
    bottom_png_bytes: bytes,
    matcher: BattleCardMatcher,
    ally_player_name: str,
    enemy_player_name: str,
    server: str,
    rank: str,
    season: str,
    fallback_dt: Optional[datetime] = None,
    fallback_result: Optional[str] = None,
    top_ocr_text: Optional[str] = None,
    top_ocr_boxes: Optional[list[dict[str, Any]]] = None,
    mid_png_bytes: Optional[bytes] = None,
    ally_souls: Optional[list[str]] = None,
    enemy_souls: Optional[list[str]] = None,
) -> Optional[dict[str, Any]]:
    """Combine top/mid/bottom screens (timestamp/duration/win-loss + ally/enemy 5 cards + Onmyoji) into a match dict."""
    from backend.services.avatar_sync import extract_ocr_boxes_from_png

    top_bgr = cv2.imread(top_png_path)
    if top_bgr is None:
        return None
    th, tw = top_bgr.shape[:2]

    # Always inspect top OCR text so we enforce real duration >= 10s (skip instant surrenders / dodges)
    if top_ocr_text is not None:
        top_text = top_ocr_text
        top_boxes: list[dict[str, Any]] = list(top_ocr_boxes or [])
    else:
        top_boxes = [b for b in extract_ocr_boxes_from_png(top_png_path, tw, th, fast=False) if b["y1"] > int(th * 0.08)]
        top_text = " ".join(b["text"] for b in top_boxes)

    parsed_dur = parse_dashen_duration_sec(top_text)
    if parsed_dur is not None and parsed_dur < MIN_DASHEN_DURATION_SEC:
        return None
    duration = parsed_dur if parsed_dur is not None else 120

    if fallback_dt is not None and fallback_result in ("ally_win", "enemy_win"):
        started_at = fallback_dt
        result = fallback_result
    else:
        started_at = parse_dashen_timestamp(top_text) or fallback_dt or local_now()

        # Win/loss determination:
        # 1) Prefer explicit row result from 「个人数据」 (胜利/失败 badge) because Dashen's WebView
        #    sometimes preserves scroll position on subsequent 「战斗详情」 opens, scrolling past the VS drums.
        # 2) Otherwise inspect the top VS crimson-vs-gray drums ONLY when the top banner is actually visible.
        result = fallback_result if fallback_result in ("ally_win", "enemy_win") else "unknown"
        has_vs_banner = ("我方" in top_text and "对方" in top_text and "我方阵容" not in top_text[:12]) or (
            re.search(r"20\d{2}-\d{2}-\d{2}\s+\d{2}:\d{2}", top_text) is not None
        )
        if result == "unknown" and has_vs_banner:
            left_drum = top_bgr[int(th * 0.24) : int(th * 0.58), int(tw * 0.20) : int(tw * 0.45)]
            right_drum = top_bgr[int(th * 0.24) : int(th * 0.58), int(tw * 0.55) : int(tw * 0.80)]

            def _red_px(patch: np.ndarray) -> int:
                b, g, r = patch[:, :, 0].astype(int), patch[:, :, 1].astype(int), patch[:, :, 2].astype(int)
                return int(np.sum((r > 150) & ((r - b) > 55) & ((r - g) > 40)))

            l_red = _red_px(left_drum)
            r_red = _red_px(right_drum)
            if l_red > r_red + 800:
                result = "ally_win"
            elif r_red > l_red + 800:
                result = "enemy_win"
            else:
                for b in top_boxes:
                    cx = (b["x1"] + b["x2"]) / 2.0
                    if "胜利" in b["text"]:
                        result = "ally_win" if cx < tw * 0.5 else "enemy_win"
                        break
                    if "失败" in b["text"]:
                        result = "enemy_win" if cx < tw * 0.5 else "ally_win"
                        break

    # Extract both 5-card lineups AND circular level-60 Onmyoji avatars (between 我方阵容/对方阵容 and 5 cards)
    im_bot = Image.open(io.BytesIO(bottom_png_bytes)).convert("RGB")
    bgr_bot = cv2.cvtColor(np.array(im_bot), cv2.COLOR_RGB2BGR)
    bot_rows = matcher.find_card_rows_by_stars(bgr_bot)
    if len(bot_rows) < 2:
        return None

    def _match_row_boxes(bgr_img: np.ndarray, boxes: list[tuple[int, int, int, int]]) -> list[tuple[str, float]]:
        matched: list[tuple[str, float]] = []
        for cx1, cy1, cx2, cy2 in boxes:
            sid, conf = matcher.match_card(bgr_img[cy1:cy2, cx1:cx2])
            if sid:
                matched.append((sid, conf))
            if len(matched) >= 5:
                break
        return matched

    ally_cards = _match_row_boxes(bgr_bot, bot_rows[0][2])
    enemy_cards = _match_row_boxes(bgr_bot, bot_rows[1][2])

    # Strictly require complete 5v5 Shikigami lineups (skip incomplete / cropped / empty-slot matches)
    if len(ally_cards) != 5 or len(enemy_cards) != 5:
        return None

    # Extract Ally & Enemy Onmyoji from the circular avatar sitting above each 5-card row
    # 1) Enemy Onmyoji is almost always directly visible on bgr_bot above row 1
    enemy_onmyoji, enemy_onm_conf = matcher.detect_onmyoji_above_card_row(
        bgr_bot, bot_rows[1][0], bot_rows[1][1], bot_rows[1][2]
    )
    # 2) Ally Onmyoji: check bgr_bot above row 0 first; if scrolled above viewport, check mid_png then top_bgr!
    ally_onmyoji, ally_onm_conf = matcher.detect_onmyoji_above_card_row(
        bgr_bot, bot_rows[0][0], bot_rows[0][1], bot_rows[0][2]
    )
    if ally_onmyoji is None and mid_png_bytes:
        try:
            im_mid = Image.open(io.BytesIO(mid_png_bytes)).convert("RGB")
            bgr_mid = cv2.cvtColor(np.array(im_mid), cv2.COLOR_RGB2BGR)
            mid_rows = matcher.find_card_rows_by_stars(bgr_mid)
            if mid_rows:
                ally_onmyoji, ally_onm_conf = matcher.detect_onmyoji_above_card_row(
                    bgr_mid, mid_rows[0][0], mid_rows[0][1], mid_rows[0][2]
                )
            if enemy_onmyoji is None and len(mid_rows) >= 2:
                enemy_onmyoji, enemy_onm_conf = matcher.detect_onmyoji_above_card_row(
                    bgr_mid, mid_rows[1][0], mid_rows[1][1], mid_rows[1][2]
                )
        except Exception:
            pass
    if ally_onmyoji is None:
        top_rows = matcher.find_card_rows_by_stars(top_bgr)
        if top_rows:
            ally_onmyoji, ally_onm_conf = matcher.detect_onmyoji_above_card_row(
                top_bgr, top_rows[0][0], top_rows[0][1], top_rows[0][2]
            )
        if ally_onmyoji is None and top_boxes:
            ally_hdr = next((b for b in top_boxes if "我方阵容" in b["text"] or "我方" == b["text"].strip()), None)
            if ally_hdr is not None:
                ally_onmyoji, ally_onm_conf = matcher.detect_onmyoji_below_header(
                    top_bgr, ally_hdr["y2"], ally_hdr["x1"]
                )

    # Save any low-confidence (< 0.60) battle screenshot for diagnostic audit
    all_confs = [c for _, c in ally_cards] + [c for _, c in enemy_cards]
    if all_confs and min(all_confs) < 0.60:
        lc_dir = RAW_DUMPS_DIR / "low_conf"
        lc_dir.mkdir(parents=True, exist_ok=True)
        ts_tag = started_at.strftime("%Y%m%d_%H%M")
        cv2.imwrite(str(lc_dir / f"lc_{ts_tag}_{int(min(all_confs)*1000)}.png"), bgr_bot)

    ally_ids = [sid for sid, _ in ally_cards]
    enemy_ids = [sid for sid, _ in enemy_cards]
    ally_confs = [c for _, c in ally_cards]
    enemy_confs = [c for _, c in enemy_cards]

    # Refine both players' IDs from the large bold header text beside each Onmyoji avatar on 「战斗详情」
    def _ocr_header_player_id(
        src_bgr: np.ndarray, row_y1: int, row_y2: int, row_boxes: list[tuple[int, int, int, int]]
    ) -> Optional[str]:
        if not row_boxes:
            return None
        ih, iw = src_bgr.shape[:2]
        ch = max(40, row_y2 - row_y1)
        x1 = min(iw - 10, int(row_boxes[0][0] + ch * 1.15))
        x2 = min(iw, int(row_boxes[-1][2]))
        y1 = max(0, int(row_y1 - ch * 1.65))
        y2 = max(y1 + 20, int(row_y1 - ch * 0.95))
        if (x2 - x1) < 80 or (y2 - y1) < 24:
            return None
        crop = src_bgr[y1:y2, x1:x2]
        tmp_p = str(RAW_DUMPS_DIR / "_bd_player_id_ocr.png")
        cv_imwrite_unicode(tmp_p, crop)
        bxs = extract_ocr_boxes_from_png(tmp_p, crop.shape[1], crop.shape[0], fast=True)
        for bx in sorted(bxs, key=lambda item: item["y1"]):
            cand = re.sub(r"\s+", "", str(bx.get("text") or "")).strip()
            if not cand or cand.isdigit() or cand in ("我方阵容", "对方阵容", "战斗详情", "我方", "对方"):
                continue
            if 1 <= len(cand) <= 24:
                return cand
        return None

    clean_ally_player = (ally_player_name or "").strip()
    clean_enemy_player = (enemy_player_name or "").strip()
    try:
        det_enemy = _ocr_header_player_id(bgr_bot, bot_rows[1][0], bot_rows[1][1], bot_rows[1][2])
        if det_enemy:
            clean_enemy_player = det_enemy
        det_ally = _ocr_header_player_id(bgr_bot, bot_rows[0][0], bot_rows[0][1], bot_rows[0][2])
        if not det_ally and mid_png_bytes:
            im_m2 = Image.open(io.BytesIO(mid_png_bytes)).convert("RGB")
            bgr_m2 = cv2.cvtColor(np.array(im_m2), cv2.COLOR_RGB2BGR)
            m2_rows = matcher.find_card_rows_by_stars(bgr_m2)
            if m2_rows:
                det_ally = _ocr_header_player_id(bgr_m2, m2_rows[0][0], m2_rows[0][1], m2_rows[0][2])
        if det_ally:
            clean_ally_player = det_ally
    except Exception:
        pass

    # Symmetric canonical signature: timestamp + unordered pair of sorted lineups (prevents A-vs-B / B-vs-A mirror dups!)
    ts_key = started_at.strftime("%Y%m%d-%H%M")
    side_pair = sorted([",".join(sorted(ally_ids)), ",".join(sorted(enemy_ids))])
    sig = hashlib.sha256(f"{ts_key}|{side_pair[0]}|{side_pair[1]}".encode()).hexdigest()[:16]

    rec_out: dict[str, Any] = {
        "id": f"dashen-{sig}",
        "source": "dashen_adb",
        "started_at": started_at.isoformat(),
        "duration": duration,
        "season": season,
        "server": server or "全服",
        "rank": rank or "大名士",
        "result": result,
        "ally_player": clean_ally_player,
        "enemy_player": clean_enemy_player,
        "ally_lineup": ally_ids,
        "enemy_lineup": enemy_ids,
        "ally_confs": ally_confs,
        "enemy_confs": enemy_confs,
        "ban_env": "无Ban",
    }
    if ally_onmyoji:
        rec_out["ally_onmyoji"] = ally_onmyoji
        rec_out["ally_onmyoji_conf"] = ally_onm_conf
    if enemy_onmyoji:
        rec_out["enemy_onmyoji"] = enemy_onmyoji
        rec_out["enemy_onmyoji_conf"] = enemy_onm_conf
    if ally_souls and len(ally_souls) == 5 and any(ally_souls):
        rec_out["ally_souls"] = [str(s or "") for s in ally_souls]
    if enemy_souls and len(enemy_souls) == 5 and any(enemy_souls):
        rec_out["enemy_souls"] = [str(s or "") for s in enemy_souls]
    return rec_out


def _capture_row_souls_via_taps(
    client: MuMuADBClient,
    matcher: BattleCardMatcher,
    initial_bgr: np.ndarray,
    row_index: int = 0,
    probe_first_only_if_closed: bool = False,
) -> list[str]:
    """Tap each of the 5 Shikigami cards in the visible Dashen row to read its 4-piece Soul (御魂).

    Tapping cards inside 「战斗详情」 is a purely local WebView DOM toggle (zero network requests).
    Closes the Soul tray afterward so subsequent layout captures remain clean.
    """
    from backend.services.soul_matcher import soul_matcher

    rows = matcher.find_card_rows_by_stars(initial_bgr)
    if not rows or row_index >= len(rows):
        return []
    ry1, ry2, boxes = rows[row_index]
    if len(boxes) < 5:
        return []

    sh, sw = initial_bgr.shape[:2]
    card_h = max(40, ry2 - ry1)
    work_bgr = initial_bgr

    # Ensure enough vertical room below the row for the 6-slot Soul tray (~1.65 * card_h)
    if ry2 + int(card_h * 1.55) > sh:
        shift_px = (ry2 + int(card_h * 1.65)) - sh
        start_y = min(int(sh * 0.85), max(int(sh * 0.45), ry2))
        end_y = max(int(sh * 0.16), start_y - max(120, min(int(sh * 0.50), shift_px + 40)))
        client.swipe_dashen(sw // 2, start_y, sw // 2, end_y, duration_ms=420)
        time.sleep(0.45)
        raw_s = client.screencap_png()
        work_bgr = cv2.cvtColor(np.array(Image.open(io.BytesIO(raw_s)).convert("RGB")), cv2.COLOR_RGB2BGR)
        rows = matcher.find_card_rows_by_stars(work_bgr)
        if not rows:
            return []
        target_idx = min(row_index, len(rows) - 1)
        ry1, ry2, boxes = rows[target_idx]
        if len(boxes) < 5:
            return []

    souls_out: list[str] = ["", "", "", "", ""]
    tray_currently_open = False
    last_tapped_box: Optional[tuple[int, int, int, int]] = None
    pick_last_row = row_index >= len(rows) - 1 and row_index > 0

    for idx in range(5):
        cx1, cy1, cx2, cy2 = boxes[idx]
        client.tap_dashen((cx1 + cx2) // 2, (cy1 + cy2) // 2)
        time.sleep(0.32)
        raw_c = client.screencap_png()
        bgr_c = cv2.cvtColor(np.array(Image.open(io.BytesIO(raw_c)).convert("RGB")), cv2.COLOR_RGB2BGR)

        # Re-locate row in case WebView shifted slightly on first tap
        r_now = matcher.find_card_rows_by_stars(bgr_c)
        if r_now:
            t_idx = (len(r_now) - 1) if pick_last_row else min(row_index, len(r_now) - 1)
            ry1_n, ry2_n, boxes_n = r_now[t_idx]
            if len(boxes_n) >= 5:
                ry1, ry2, boxes = ry1_n, ry2_n, boxes_n
                card_h = max(40, ry2 - ry1)

        # For the bottom Enemy row, the Soul tray expands BELOW the viewport on first tap because
        # the page was already at the bottom before tapping -> scroll up once AFTER tapping card 0.
        if idx == 0 and ry2 + int(card_h * 1.45) > sh:
            client.swipe_dashen(sw // 2, int(sh * 0.72), sw // 2, int(sh * 0.30), duration_ms=420)
            time.sleep(0.45)
            raw_c = client.screencap_png()
            bgr_c = cv2.cvtColor(np.array(Image.open(io.BytesIO(raw_c)).convert("RGB")), cv2.COLOR_RGB2BGR)
            r_now = matcher.find_card_rows_by_stars(bgr_c)
            if r_now:
                t_idx = (len(r_now) - 1) if pick_last_row else min(row_index, len(r_now) - 1)
                ry1_n, ry2_n, boxes_n = r_now[t_idx]
                if len(boxes_n) >= 5:
                    ry1, ry2, boxes = ry1_n, ry2_n, boxes_n
                    card_h = max(40, ry2 - ry1)

        info = soul_matcher.detect_tray_souls(bgr_c, ry1, ry2, boxes)
        if idx == 0 and not info["tray_open"]:
            # If card 0 was somehow already open, tapping closed it -> tap once more unless probing opponent
            if probe_first_only_if_closed:
                return []
            client.tap_dashen((cx1 + cx2) // 2, (cy1 + cy2) // 2)
            time.sleep(0.32)
            raw_c = client.screencap_png()
            bgr_c = cv2.cvtColor(np.array(Image.open(io.BytesIO(raw_c)).convert("RGB")), cv2.COLOR_RGB2BGR)
            info = soul_matcher.detect_tray_souls(bgr_c, ry1, ry2, boxes)
            if not info["tray_open"]:
                return []

        if info["tray_open"]:
            tray_currently_open = True
            last_tapped_box = boxes[idx]
            souls_out[idx] = str(info.get("primary") or "")

    # Close the opened Soul tray cleanly so subsequent scroll captures show clean 5v5 rows
    if tray_currently_open and last_tapped_box is not None:
        lx1, ly1, lx2, ly2 = last_tapped_box
        client.tap_dashen((lx1 + lx2) // 2, (ly1 + ly2) // 2)
        time.sleep(0.28)

    return souls_out if any(souls_out) else []


class DashenSyncManager:
    """Singleton serial sync coordinator with 3-level Dashen battle detail crawling & auto-train."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._stop_requested = False
        self._live_recognition_active = False
        self._current_run_id: Optional[str] = None
        self._last_circuit_breaker: Optional[str] = None
        self._progress_message: str = "空闲"
        self._preview_records: list[dict[str, Any]] = []
        self._last_auto_train: Optional[dict[str, Any]] = None

    def set_live_recognition_active(self, active: bool) -> None:
        self._live_recognition_active = active
        if active and self._running:
            self._stop_requested = True
            self._progress_message = "实时识别已启动，自动同步已安全暂停。"

    def is_live_recognition_active(self) -> bool:
        return self._live_recognition_active

    def request_pause(self) -> None:
        self._stop_requested = True
        self._progress_message = "收到暂停指令，当前步骤结束后停止。"

    def clear_circuit_breaker(self) -> None:
        self._last_circuit_breaker = None

    def get_today_action_count(self, db: Session) -> int:
        today_start = local_now().replace(hour=0, minute=0, second=0, microsecond=0)
        total = (
            db.query(func.coalesce(func.sum(SyncRun.actions), 0))
            .filter(SyncRun.started_at >= today_start, ~SyncRun.mode.startswith("avatars"))
            .scalar()
        )
        return int(total or 0)

    def get_status(self, db: Session) -> dict[str, Any]:
        cfg = get_all_settings(db)
        last_run = (
            db.query(SyncRun)
            .filter(~SyncRun.mode.startswith("avatars"))
            .order_by(SyncRun.started_at.desc())
            .first()
        )
        today_actions = self.get_today_action_count(db)
        real_matches_7d = (
            db.query(Match)
            .filter(
                Match.source == "dashen_adb",
                Match.started_at >= local_now() - timedelta(days=7),
            )
            .count()
        )
        real_matches_total = db.query(Match).filter(Match.source == "dashen_adb").count()
        return {
            "running": self._running,
            "current_run_id": self._current_run_id,
            "progress_message": self._progress_message,
            "live_recognition_active": self._live_recognition_active,
            "circuit_breaker": self._last_circuit_breaker,
            "risk_acknowledged": bool(cfg.get("sync_risk_acknowledged", False)),
            "paused": bool(cfg.get("sync_paused", False)),
            "today_actions": today_actions,
            "daily_limit": int(cfg.get("sync_daily_limit", 300)),
            "delay_min": float(cfg.get("sync_delay_min", 3.0)),
            "delay_max": float(cfg.get("sync_delay_max", 5.0)),
            "top_n": int(cfg.get("sync_top_n", 50)),
            "server_name": str(cfg.get("sync_server_name", "全服")),
            "schedule_time": str(cfg.get("sync_schedule_time", "23:30")),
            "preview_count": len(self._preview_records),
            "real_dashen_matches_7d": real_matches_7d,
            "real_dashen_matches_total": real_matches_total,
            "last_auto_train": self._last_auto_train,
            "last_run": (
                {
                    "id": last_run.id,
                    "started_at": to_local_iso(last_run.started_at),
                    "finished_at": to_local_iso(last_run.finished_at),
                    "status": last_run.status,
                    "mode": last_run.mode,
                    "actions": last_run.actions,
                    "new_matches": last_run.new_matches,
                    "error_summary": last_run.error_summary,
                }
                if last_run
                else None
            ),
        }

    def start_sync(
        self,
        mode: str = "leaderboard",
        port: Optional[int] = None,
        max_pages: Optional[int] = None,
        top_n: Optional[int] = None,
        days_window: int = 7,
        auto_train: bool = True,
        matches_per_player: int = 30,
    ) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return {"started": False, "reason": "已有同步任务正在运行（串行保护：同一时间仅允许 1 个同步任务）。"}
            if self._live_recognition_active:
                return {"started": False, "reason": "实时识别正在运行，为避免与游戏画面抢占模拟器，已禁止自动同步。"}

            with SessionLocal() as db:
                cfg = get_all_settings(db)
                if not cfg.get("sync_risk_acknowledged", False):
                    return {"started": False, "reason": "首次开启自动抓取前，请先阅读并确认风控提示。"}
                if cfg.get("sync_paused", False):
                    return {"started": False, "reason": "自动抓取处于暂停状态，请先取消暂停。"}
                if self._last_circuit_breaker:
                    return {
                        "started": False,
                        "reason": f"上次同步触发熔断（{self._last_circuit_breaker}），需先手动确认解除熔断后再启动。",
                    }
                today_actions = self.get_today_action_count(db)
                daily_limit = int(cfg.get("sync_daily_limit", 300))
                if today_actions >= daily_limit:
                    return {
                        "started": False,
                        "reason": f"今日页面操作已达上限（{today_actions}/{daily_limit}），明日再继续或在偏好中调整预算。",
                    }
                resolved_top_n = int(top_n if top_n is not None else cfg.get("sync_top_n", 50))
                resolved_max_pages = int(max_pages) if max_pages is not None else max(10, resolved_top_n)

            run_id = f"sync-{local_now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
            self._running = True
            self._stop_requested = False
            self._current_run_id = run_id
            self._progress_message = (
                f"正在初始化 MuMu ADB 连接（{'全服前 ' + str(resolved_top_n) if mode == 'leaderboard' else '个人战绩'} · 近 {days_window} 天）..."
            )

            t = threading.Thread(
                target=self._run_worker,
                args=(run_id, mode, port, resolved_max_pages, resolved_top_n, days_window, auto_train, matches_per_player),
                daemon=True,
                name=f"dashen-sync-{run_id}",
            )
            t.start()
            return {
                "started": True,
                "run_id": run_id,
                "top_n": resolved_top_n,
                "max_pages": resolved_max_pages,
                "days_window": days_window,
                "auto_train": auto_train,
            }

    def _check_circuit_breaker(self, text: str) -> Optional[str]:
        for keyword, reason in CIRCUIT_BREAKER_PATTERNS:
            if keyword in text:
                return reason
        return None

    def _wait_step_delay(self, delay_min: float, delay_max: float) -> None:
        wait_s = random.uniform(max(1.0, delay_min), max(delay_min, delay_max))
        end_t = time.time() + wait_s
        while time.time() < end_t:
            if self._stop_requested or self._live_recognition_active:
                return
            time.sleep(0.2)

    def _find_node(self, nodes: list[UINode], keywords: list[str]) -> Optional[UINode]:
        for kw in keywords:
            for n in nodes:
                if kw in n.text or kw in n.content_desc:
                    return n
        return None

    def _scrape_player_recent_matches(
        self,
        db: Session,
        client: MuMuADBClient,
        matcher: BattleCardMatcher,
        run_id: str,
        player_name: str,
        days_window: int,
        season: str,
        delay_min: float,
        delay_max: float,
        max_matches: int,
        budget_remaining: int,
        visited_actual_players: Optional[set[str]] = None,
        leaderboard_stars: Optional[int] = None,
        leaderboard_score: Optional[int] = None,
        leaderboard_games: Optional[int] = None,
    ) -> tuple[int, int, Optional[str]]:
        """Inside 「个人数据」, open recent battle details within days_window and persist real matches.

        Returns (actions_used, new_matches_added, circuit_breaker_error).
        """
        from backend.services.avatar_sync import extract_ocr_boxes_from_png

        actions_used = 0
        added_count = 0
        cutoff = local_now() - timedelta(days=max(1, days_window))

        p_png = client.screencap_png(save_name=f"{run_id}_player")
        p_file = str(RAW_DUMPS_DIR / f"{run_id}_player.png")
        sw, sh = Image.open(io.BytesIO(p_png)).size
        boxes = extract_ocr_boxes_from_png(p_file, sw, sh)
        joined = " ".join(b["text"] for b in boxes)

        cb = self._check_circuit_breaker(joined)
        if cb:
            return actions_used, added_count, cb

        # Read the ACTUAL player name from 「个人数据」 header (immune to leaderboard scroll shifts)
        header_candidates = sorted(
            [
                b
                for b in boxes
                if int(sh * 0.13) <= b["y1"] <= int(sh * 0.27)
                and int(sw * 0.28) <= b["x1"] <= int(sw * 0.68)
            ],
            key=lambda b: b["y1"],
        )
        for b in header_candidates:
            txt = b["text"].strip()
            if (
                len(txt) >= 2
                and not txt.isdigit()
                and txt not in ("个人数据", "排名", "周场次", "周胜率", "名士星级", "最近战绩")
                and "名士" not in txt
                and not txt.startswith("网易-")
            ):
                player_name = txt
                break

        if visited_actual_players is not None:
            if player_name in visited_actual_players:
                return actions_used, added_count, None
            visited_actual_players.add(player_name)

        # Layer 2 incremental skip: check player's 「周场次」 against saved watermark BEFORE scrolling 「最近战绩」
        profile_games = parse_dashen_profile_games(boxes, sw, sh) or leaderboard_games
        watermarks = _load_player_watermarks(db)
        wm = _lookup_player_watermark(watermarks, player_name)
        wm_days = int(wm.get("days_window", 0) or 0) if wm else 0
        wm_latest_dt: Optional[datetime] = None
        if wm and wm.get("latest_match_at"):
            try:
                wm_latest_dt = datetime.fromisoformat(str(wm["latest_match_at"]))
            except Exception:
                wm_latest_dt = None
        if (
            wm is not None
            and profile_games is not None
            and wm.get("week_games") is not None
            and int(profile_games) == int(wm["week_games"])
            and wm_days >= days_window
        ):
            self._progress_message = f"玩家「{player_name}」周场次未变化（{profile_games} 场），跳过重复抓取"
            return actions_used, added_count, None

        # Extract exact stars (>=3000 pts) OR exact score (<3000 pts -> '{score}分') from profile header / leaderboard
        prof_stars, prof_score = parse_dashen_profile_rank(boxes, sw, sh)
        profile_stars = prof_stars if prof_stars is not None else leaderboard_stars
        profile_score = prof_score if prof_score is not None else leaderboard_score
        if profile_stars is not None:
            rank_tier = f"{profile_stars}星"
        elif profile_score is not None:
            rank_tier = format_duel_rank_from_score(profile_score) or f"{profile_score}分"
        elif "九段" in joined:
            rank_tier = "九段"
        elif "八段" in joined:
            rank_tier = "八段"
        elif "名士" in joined:
            rank_tier = "名士"
        else:
            rank_tier = "高段位"
        server = "全服"
        for b in boxes:
            txt = b["text"].strip()
            if int(sh * 0.22) < b["y1"] < int(sh * 0.42) and int(sw * 0.30) < b["x1"] < int(sw * 0.62) and 2 <= len(txt) <= 8:
                if "名士" not in txt and txt not in ("个人数据", "排名", "周场次", "周胜率") and not txt.isdigit():
                    if txt != player_name:
                        server = txt
                        break

        # Scroll down slightly so the 「最近战绩」 list fills the screen (3–4 battle rows visible)
        client.swipe_dashen(sw // 2, int(sh * 0.80), sw // 2, int(sh * 0.22), duration_ms=700)
        actions_used += 1
        time.sleep(1.2)

        visited_sigs: set[str] = set()
        newest_seen_dt: Optional[datetime] = None
        consecutive_existing = 0
        reached_known_watermark = False
        prev_page_row_keys: list[str] = []
        for list_page in range(15):
            if self._stop_requested or self._live_recognition_active:
                break
            if added_count >= max_matches or actions_used >= budget_remaining - 4:
                break

            l_png = client.screencap_png(save_name=f"{run_id}_plist")
            l_file = str(RAW_DUMPS_DIR / f"{run_id}_plist.png")
            l_boxes = extract_ocr_boxes_from_png(l_file, sw, sh)
            l_bgr = cv2.imread(l_file)
            l_txt = " ".join(b["text"] for b in l_boxes)
            if "无法获取数据" in l_txt or "暂无战绩" in l_txt:
                break

            # Find visible battle rows by matching timestamp text like '12-20 13:26'
            match_rows: list[tuple[int, str, datetime]] = []
            for b in l_boxes:
                if b["y1"] < int(sh * 0.16) or b["y2"] > int(sh * 0.94):
                    continue
                if re.search(r"\d{1,2}-\d{1,2}\s+\d{1,2}:\d{2}", b["text"]):
                    dt = parse_dashen_timestamp(b["text"])
                    if dt is not None:
                        cy = (b["y1"] + b["y2"]) // 2
                        match_rows.append((cy, b["text"], dt))
            match_rows.sort(key=lambda x: x[0])

            # Stop immediately if scrolling hit the bottom of 「最近战绩」 (identical timestamps across 2 pages)
            cur_page_row_keys = [ts_str for _, ts_str, _ in match_rows]
            if cur_page_row_keys and cur_page_row_keys == prev_page_row_keys:
                break
            prev_page_row_keys = cur_page_row_keys

            reached_old = False
            for row_y, ts_str, dt in match_rows:
                if self._stop_requested or self._live_recognition_active:
                    break
                if added_count >= max_matches or actions_used >= budget_remaining - 4:
                    break
                if dt < cutoff:
                    reached_old = True
                    break
                if newest_seen_dt is None or dt > newest_seen_dt:
                    newest_seen_dt = dt

                # Find opponent name, per-match score (<3000 -> '{score}分', >=3000 -> '{stars}星') & win/loss on same row
                opp_name = "对手"
                row_result: Optional[str] = None
                row_score: Optional[int] = None
                for ob in l_boxes:
                    oby = (ob["y1"] + ob["y2"]) // 2
                    t = ob["text"].strip()
                    if abs(oby - (row_y - 60)) < 105:
                        if int(sw * 0.25) < ob["x1"] < int(sw * 0.62):
                            parsed_sc = parse_row_score(t)
                            if parsed_sc is not None and row_score is None:
                                row_score = parsed_sc
                            elif opp_name == "对手" and t and not t.isdigit() and t not in ("胜利", "失败", "最近战绩", "速度局"):
                                opp_name = t
                        if ob["x1"] >= int(sw * 0.60):
                            if "胜利" in t:
                                row_result = "ally_win"
                            elif "失败" in t:
                                row_result = "enemy_win"
                if profile_score is not None and row_score is not None:
                    avg_sc = int(round((profile_score + row_score) / 2.0))
                    match_rank = format_duel_rank_from_score(avg_sc) or rank_tier
                elif row_score is not None:
                    match_rank = format_duel_rank_from_score(row_score) or rank_tier
                else:
                    match_rank = rank_tier
                # Deterministic crimson-vs-gray pixel fallback for 「※胜利」(red) vs 「※失败」(gray) badge
                if row_result is None and l_bgr is not None:
                    by1 = max(0, row_y - int(sh * 0.095))
                    by2 = max(by1 + 8, row_y - int(sh * 0.015))
                    bx1 = int(sw * 0.68)
                    bx2 = int(sw * 0.80)
                    badge = l_bgr[by1:by2, bx1:bx2]
                    if badge.size > 0:
                        bb, bg, br = badge[:, :, 0].astype(int), badge[:, :, 1].astype(int), badge[:, :, 2].astype(int)
                        red_cnt = int(np.sum((br > 170) & ((br - bb) > 55) & ((br - bg) > 45)))
                        row_result = "ally_win" if red_cnt > 180 else "enemy_win"

                row_sig = f"{ts_str}|{opp_name}"
                if row_sig in visited_sigs:
                    continue
                visited_sigs.add(row_sig)

                # Layer 3 mirror-aware pre-tap dedup + chronological early-stop (newest -> oldest)
                # (Allows entering mirror matches whose Enemy Souls haven't been backfilled yet!)
                if is_dashen_row_already_saved(db, player_name, opp_name, dt, require_player_souls=True):
                    consecutive_existing += 1
                    # Once we hit 2 consecutive already-saved battles (or reach this player's saved watermark),
                    # every row below is even older and already captured -> stop scrolling immediately!
                    if consecutive_existing >= 2 or (
                        wm_days >= days_window and wm_latest_dt is not None and dt <= wm_latest_dt
                    ):
                        reached_known_watermark = True
                        break
                    continue
                consecutive_existing = 0

                # Tap into 「战斗详情」
                self._progress_message = f"正在读取 {player_name} vs {opp_name} ({ts_str}) 战斗详情..."
                client.tap_dashen(sw // 2, max(int(sh * 0.18), row_y - 35))
                actions_used += 1
                self._wait_step_delay(max(2.5, delay_min - 0.5), max(3.5, delay_max - 1.0))

                # Screen 1: Top of 「战斗详情」 (verify we actually left 「个人数据」 & ensure top duration banner visible)
                bd_top_name = f"{run_id}_bd_top"
                bd_top_bytes = client.screencap_png(save_name=bd_top_name)
                bd_top_path = str(RAW_DUMPS_DIR / f"{bd_top_name}.png")
                top_check_boxes = [b for b in extract_ocr_boxes_from_png(bd_top_path, sw, sh, fast=False) if b["y1"] > int(sh * 0.08)]
                top_check_text = " ".join(b["text"] for b in top_check_boxes)
                if "个人数据" in top_check_text or "最近战绩" in top_check_text:
                    # Tap did not open battle detail (still on 「个人数据」) — skip without pressing Back
                    continue

                # If WebView preserved scroll past the top VS/duration banner (showing only 我方阵容/对方阵容),
                # scroll up so BOTH true duration AND 我方阴阳师 circular avatar are captured!
                if parse_dashen_duration_sec(top_check_text) is None and (
                    "我方阵容" in top_check_text or "对方阵容" in top_check_text
                ):
                    client.swipe_dashen(sw // 2, int(sh * 0.20), sw // 2, int(sh * 0.88), duration_ms=550)
                    actions_used += 1
                    time.sleep(0.75)
                    bd_top_bytes = client.screencap_png(save_name=bd_top_name)
                    top_check_boxes = [b for b in extract_ocr_boxes_from_png(bd_top_path, sw, sh, fast=False) if b["y1"] > int(sh * 0.08)]
                    top_check_text = " ".join(b["text"] for b in top_check_boxes)

                # Early skip before scrolling to bottom if battle duration < 10s (instant surrender / dodge)
                early_dur = parse_dashen_duration_sec(top_check_text)
                if early_dur is not None and early_dur < MIN_DASHEN_DURATION_SEC:
                    for _bk in range(2):
                        client.key_back_dashen()
                        actions_used += 1
                        time.sleep(1.2)
                        chk_png = client.screencap_png(save_name=f"{run_id}_bkchk")
                        chk_file = str(RAW_DUMPS_DIR / f"{run_id}_bkchk.png")
                        chk_txt = " ".join(b["text"] for b in extract_ocr_boxes_from_png(chk_file, sw, sh, fast=False))
                        if "战斗详情" not in chk_txt:
                            break
                    continue

                # Scroll to mid so 我方阵容 5-card row & Ally Onmyoji circular avatar are centered
                client.swipe_dashen(sw // 2, int(sh * 0.78), sw // 2, int(sh * 0.36), duration_ms=650)
                actions_used += 1
                time.sleep(0.85)
                bd_mid_bytes = client.screencap_png(save_name=f"{run_id}_bd_mid")

                # Tap Ally's 5 Shikigami cards (pure local WebView toggle) to capture each Shikigami's Soul (御魂)
                ally_souls: list[str] = []
                try:
                    bgr_mid_for_souls = cv2.cvtColor(
                        np.array(Image.open(io.BytesIO(bd_mid_bytes)).convert("RGB")),
                        cv2.COLOR_RGB2BGR,
                    )
                    ally_souls = _capture_row_souls_via_taps(client, matcher, bgr_mid_for_souls, row_index=0)
                except Exception:
                    ally_souls = []

                client.swipe_dashen(sw // 2, int(sh * 0.86), sw // 2, int(sh * 0.14), duration_ms=650)
                actions_used += 1
                time.sleep(0.85)
                bd_bot_bytes = client.screencap_png(save_name=f"{run_id}_bd_bot")

                # NetEase Dashen does not open Soul trays on 「对方阵容」 directly (diff == 0.0 on tap);
                # Enemy Souls are populated automatically via mirror-match merging when the opponent's profile is crawled.
                enemy_souls: list[str] = []

                rec = parse_battle_detail_screens(
                    top_png_path=bd_top_path,
                    bottom_png_bytes=bd_bot_bytes,
                    matcher=matcher,
                    ally_player_name=player_name,
                    enemy_player_name=opp_name,
                    server=server,
                    rank=match_rank,
                    season=season,
                    fallback_dt=dt,
                    fallback_result=row_result,
                    top_ocr_text=top_check_text,
                    top_ocr_boxes=top_check_boxes,
                    mid_png_bytes=bd_mid_bytes,
                    ally_souls=ally_souls,
                    enemy_souls=enemy_souls,
                )
                if rec:
                    inserted = self._persist_parsed_records(db, [rec])
                    added_count += inserted
                    self._preview_records.append(rec)

                # Back from 「战斗详情」 to 「个人数据」 (verify we left 「战斗详情」)
                for _bk in range(2):
                    client.key_back_dashen()
                    actions_used += 1
                    time.sleep(1.3)
                    chk_png = client.screencap_png(save_name=f"{run_id}_bkchk")
                    chk_file = str(RAW_DUMPS_DIR / f"{run_id}_bkchk.png")
                    chk_txt = " ".join(b["text"] for b in extract_ocr_boxes_from_png(chk_file, sw, sh))
                    if "战斗详情" not in chk_txt:
                        break

            if reached_old or reached_known_watermark or added_count >= max_matches:
                break
            # Scroll down 「最近战绩」 list for older matches
            client.swipe_dashen(sw // 2, int(sh * 0.78), sw // 2, int(sh * 0.28), duration_ms=950)
            actions_used += 1
            time.sleep(1.0)

        # Persist player watermark when scan finished cleanly (not interrupted mid-way)
        if not self._stop_requested and not self._live_recognition_active:
            _save_player_watermark(
                db=db,
                player_name=player_name,
                week_games=profile_games,
                days_window=days_window,
                latest_match_at=newest_seen_dt,
            )

        return actions_used, added_count, None

    def _run_worker(
        self,
        run_id: str,
        mode: str,
        port_override: Optional[int],
        max_pages: int,
        top_n: int,
        days_window: int,
        auto_train: bool,
        matches_per_player: int,
    ) -> None:
        from backend.services.avatar_sync import extract_ocr_boxes_from_png

        actions = 0
        new_matches = 0
        players_visited = 0
        status = "ok"
        error_summary = ""
        cursor: dict[str, Any] = {
            "mode": mode,
            "top_n": top_n,
            "days_window": days_window,
            "auto_train": auto_train,
            "players_visited": 0,
        }

        with SessionLocal() as db:
            cfg = get_all_settings(db)
            port = int(port_override or cfg.get("adb_port", 16384))
            delay_min = float(cfg.get("sync_delay_min", 3.0))
            delay_max = float(cfg.get("sync_delay_max", 5.0))
            daily_limit = int(cfg.get("sync_daily_limit", 300))
            season = str(cfg.get("current_season", "2026-S4"))
            today_used = self.get_today_action_count(db)

            sync_row = SyncRun(
                id=run_id,
                mode=mode,
                status="running",
                actions=0,
                new_matches=0,
                error_summary="",
                cursor_json=json.dumps(cursor, ensure_ascii=False),
            )
            db.add(sync_row)
            db.commit()

            try:
                resolved_port = MuMuADBClient.resolve_port_for_package(port, "com.netease.gl")
                client = MuMuADBClient(default_port=resolved_port)
                ok, msg = client.connect(resolved_port)
                if not ok:
                    raise ADBError(f"无法连接 MuMu ADB ({resolved_port})：{msg}")

                matcher = BattleCardMatcher()
                focus = client.get_current_focus()
                if focus.get("package") != "com.netease.gl":
                    self._progress_message = "正在切换至网易大神前台..."
                    client.launch_dashen()
                    actions += 1
                    self._wait_step_delay(delay_min, delay_max)

                if self._stop_requested:
                    status = "paused"
                    error_summary = "用户或实时识别触发暂停"
                    return

                # Detect current screen via screenshot OCR + XML
                cur_png = client.screencap_png(save_name=f"{run_id}_step0")
                cur_file = str(RAW_DUMPS_DIR / f"{run_id}_step0.png")
                sw, sh = Image.open(io.BytesIO(cur_png)).size
                cur_boxes = extract_ocr_boxes_from_png(cur_file, sw, sh)
                cur_text = " ".join(b["text"] for b in cur_boxes)

                cb = self._check_circuit_breaker(cur_text)
                if cb:
                    status = "blocked"
                    error_summary = cb
                    self._last_circuit_breaker = cb
                    return

                # If currently inside 「战斗详情」 or 「个人数据」, navigate cleanly
                if "战斗详情" in cur_text:
                    client.key_back_dashen()
                    actions += 1
                    time.sleep(1.3)
                    cur_png = client.screencap_png(save_name=f"{run_id}_step0")
                    cur_boxes = extract_ocr_boxes_from_png(cur_file, sw, sh)
                    cur_text = " ".join(b["text"] for b in cur_boxes)

                if mode == "personal" and ("个人数据" in cur_text or "最近战绩" in cur_text):
                    act_u, add_u, cb_err = self._scrape_player_recent_matches(
                        db, client, matcher, run_id, "个人账号", days_window, season,
                        delay_min, delay_max, max_matches=12, budget_remaining=max(10, daily_limit - today_used - actions),
                    )
                    actions += act_u
                    new_matches += add_u
                    players_visited = 1
                    if cb_err:
                        status = "blocked"
                        error_summary = cb_err
                        self._last_circuit_breaker = cb_err
                else:
                    if "个人数据" in cur_text and mode == "leaderboard":
                        client.key_back_dashen()
                        actions += 1
                        time.sleep(1.5)
                        cur_png = client.screencap_png(save_name=f"{run_id}_step0")
                        cur_boxes = extract_ocr_boxes_from_png(cur_file, sw, sh)
                        cur_text = " ".join(b["text"] for b in cur_boxes)

                    target_labels = ["斗技排行", "斗技排行榜"] if mode == "leaderboard" else ["个人战绩", "战绩"]
                    already_in_lb = any(k in cur_text for k in ("本周斗技积分榜", "本周斗技排行", "斗技排行榜"))

                    if not already_in_lb:
                        _, nodes = client.dump_ui_xml(save_name=f"{run_id}_home")
                        btn = self._find_node(nodes, target_labels)
                        if btn is None:
                            yys_btn = self._find_node(nodes, ["阴阳师", "玩必备"])
                            if yys_btn is not None:
                                client.tap_dashen(*yys_btn.center)
                                actions += 1
                                self._wait_step_delay(delay_min, delay_max)
                                _, nodes = client.dump_ui_xml(save_name=f"{run_id}_circle")
                                btn = self._find_node(nodes, target_labels)

                        if btn is None:
                            status = "blocked"
                            error_summary = f"未在当前网易大神页面找到「{'/'.join(target_labels)}」入口，请先进入网易大神 → 阴阳师 → 玩必备或斗技排行榜。"
                            self._last_circuit_breaker = error_summary
                            return

                        self._progress_message = f"点击进入「{btn.label}」，等待加载..."
                        client.tap_dashen(*btn.center)
                        actions += 1
                        self._wait_step_delay(max(delay_min, 5.0), max(delay_max, 7.0))

                    # Level 1 loop: multi-server polling across 「全服」 + regional servers when top_n > 100
                    visited_players: set[str] = set()
                    visited_actual_players: set[str] = set()
                    visited_servers: set[str] = set()
                    servers_order: list[str] = []
                    visited_ranks: set[int] = set()
                    max_rank_reached = 0
                    lb_scroll_depth = 0
                    stale_scroll_streak = 0
                    prev_lb_sig: tuple[str, ...] = ()
                    skipped_unchanged = 0
                    current_server_label = "全服"
                    self._preview_records = []

                    def _is_visited_name(cand: str) -> bool:
                        if cand in visited_players or cand in visited_actual_players:
                            return True
                        if len(cand) >= 4:
                            for vp in visited_players | visited_actual_players:
                                if len(vp) >= 4 and (cand[1:] == vp[1:] or cand[:-1] == vp[:-1]):
                                    return True
                        return False

                    def _switch_to_next_server(lb_boxes_now: list[dict[str, Any]], sw_now: int, sh_now: int) -> Optional[str]:
                        """Open 「选择服务器」 from top-right pill and pick the next unvisited regional server."""
                        nonlocal actions
                        _, pill_xy = parse_current_leaderboard_server(lb_boxes_now, sw_now, sh_now)
                        tx, ty = pill_xy or (int(sw_now * 0.90), int(sh_now * 0.175))
                        self._progress_message = f"当前榜「{current_server_label}」已抓完，正在切换下一个大区服（已查 {players_visited}/{top_n} 人）..."
                        client.tap_dashen(tx, ty)
                        actions += 1
                        time.sleep(1.5)

                        prev_picker_sig: tuple[str, ...] = ()
                        stale_picker = 0
                        for _sp in range(18):
                            if self._stop_requested or self._live_recognition_active:
                                return None
                            sp_png = client.screencap_png(save_name=f"{run_id}_srvpick")
                            sp_file = str(RAW_DUMPS_DIR / f"{run_id}_srvpick.png")
                            sp_boxes = extract_ocr_boxes_from_png(sp_file, sw_now, sh_now)
                            sp_txt = " ".join(b["text"] for b in sp_boxes)
                            if "选择服务器" not in sp_txt:
                                # Retry tapping server pill once if popup didn't open
                                client.tap_dashen(tx, ty)
                                actions += 1
                                time.sleep(1.5)
                                sp_png = client.screencap_png(save_name=f"{run_id}_srvpick")
                                sp_boxes = extract_ocr_boxes_from_png(sp_file, sw_now, sh_now)
                                sp_txt = " ".join(b["text"] for b in sp_boxes)
                                if "选择服务器" not in sp_txt:
                                    return None

                            srv_items = parse_server_picker_items(sp_boxes, sw_now, sh_now)
                            for srv_name, sx, sy in srv_items:
                                if srv_name not in visited_servers:
                                    self._progress_message = f"正在切换至大区「{srv_name}」继续轮询抓取（已查 {players_visited}/{top_n} 人）..."
                                    client.tap_dashen(sx, sy)
                                    actions += 1
                                    time.sleep(2.4)
                                    return srv_name

                            cur_sig = tuple(x[0] for x in srv_items)
                            if cur_sig and cur_sig == prev_picker_sig:
                                stale_picker += 1
                                if stale_picker >= 2:
                                    # Close picker cleanly
                                    client.key_back_dashen()
                                    actions += 1
                                    time.sleep(1.0)
                                    return None
                            else:
                                stale_picker = 0
                                prev_picker_sig = cur_sig

                            client.swipe_dashen(sw_now // 2, int(sh_now * 0.80), sw_now // 2, int(sh_now * 0.25), duration_ms=700)
                            actions += 1
                            time.sleep(0.9)
                        return None

                    max_lb_iters = max(250, top_n * 8)
                    for lb_page in range(max_lb_iters):
                        if self._stop_requested or self._live_recognition_active:
                            status = "paused"
                            error_summary = "同步已暂停"
                            break
                        if players_visited >= top_n:
                            break
                        budget_left = daily_limit - (today_used + actions)
                        if budget_left < 8:
                            status = "partial"
                            error_summary = f"已接近今日操作上限 ({today_used + actions}/{daily_limit})，本次安全收尾"
                            break

                        lb_png = client.screencap_png(save_name=f"{run_id}_lb")
                        lb_file = str(RAW_DUMPS_DIR / f"{run_id}_lb.png")
                        sw, sh = Image.open(io.BytesIO(lb_png)).size
                        lb_boxes = extract_ocr_boxes_from_png(lb_file, sw, sh)
                        lb_text = " ".join(b["text"] for b in lb_boxes)

                        cb = self._check_circuit_breaker(lb_text)
                        if cb:
                            status = "blocked"
                            error_summary = cb
                            self._last_circuit_breaker = cb
                            break

                        # Self-heal if still inside 「个人数据」 or 「战斗详情」 or 「选择服务器」 instead of 「斗技排行榜」
                        is_lb_screen = any(k in lb_text for k in ("本周斗技积分榜", "本周斗技排行", "斗技排行榜"))
                        if ("个人数据" in lb_text or "战斗详情" in lb_text or "选择服务器" in lb_text) and not is_lb_screen:
                            client.key_back_dashen()
                            actions += 1
                            time.sleep(1.6)
                            continue

                        # Track active server pill (e.g. '全服', '春之樱', '夏之蝉')
                        detected_srv, _ = parse_current_leaderboard_server(lb_boxes, sw, sh)
                        if detected_srv:
                            current_server_label = detected_srv
                            if detected_srv not in visited_servers:
                                visited_servers.add(detected_srv)
                                servers_order.append(detected_srv)
                                cursor["servers_visited"] = list(servers_order)

                        # Locate visible player rows via '胜率：' line (resolution-independent: rank + name + stars/score + 场次)
                        row_up = int(sh * 0.045)
                        name_tol = max(55, int(sh * 0.068))
                        player_rows: list[tuple[int, Optional[int], str, Optional[int], Optional[int], Optional[int]]] = []
                        for b in lb_boxes:
                            if "胜率" in b["text"] and int(sh * 0.22) < b["y1"] < int(sh * 0.93):
                                row_cy = b["y1"] - row_up
                                rank_num = parse_leaderboard_row_rank(lb_boxes, row_cy, sw, sh)
                                pname = f"{current_server_label}_排名_{rank_num}" if rank_num is not None else f"{current_server_label}_玩家_{players_visited + 1}"
                                for nb in lb_boxes:
                                    if abs(((nb["y1"] + nb["y2"]) // 2) - row_cy) < name_tol and int(sw * 0.34) < nb["x1"] < int(sw * 0.65):
                                        t = nb["text"].strip()
                                        if t and "胜率" not in t and "场次" not in t and not t.isdigit():
                                            pname = t
                                            break
                                lb_row_stars, lb_row_score = parse_leaderboard_row_rank_val(lb_boxes, row_cy, sw, sh)
                                lb_row_games = parse_leaderboard_row_games(lb_boxes, row_cy, sw, sh)
                                player_rows.append((max(int(sh * 0.24), row_cy), rank_num, pname, lb_row_stars, lb_row_score, lb_row_games))
                        player_rows.sort(key=lambda x: x[0])

                        hit_lb_bottom = ("没有更多数据" in lb_text) or ("已加载全部" in lb_text)
                        visible_ranks = [rk for _, rk, _, _, _, _ in player_rows if rk is not None]
                        if top_n <= 100 and visible_ranks and min(visible_ranks) > top_n:
                            break

                        # End-of-leaderboard detection for current server
                        cur_lb_sig = tuple(f"{rk}:{pn}" for _, rk, pn, _, _, _ in player_rows)
                        if cur_lb_sig and cur_lb_sig == prev_lb_sig:
                            stale_scroll_streak += 1
                        else:
                            stale_scroll_streak = 0
                            prev_lb_sig = cur_lb_sig

                        # Visit ONE unvisited player per fresh lb screenshot so scroll shifts after Back never tap stale coords!
                        lb_watermarks = _load_player_watermarks(db)
                        tapped_any = False
                        for py, rank_num, pname, lb_row_stars, lb_row_score, lb_row_games in player_rows:
                            if self._stop_requested or self._live_recognition_active:
                                break
                            if players_visited >= top_n:
                                break
                            if top_n <= 100 and rank_num is not None and rank_num > top_n:
                                continue
                            budget_left = daily_limit - (today_used + actions)
                            if budget_left < 8:
                                break
                            if (rank_num is not None and rank_num in visited_ranks) or _is_visited_name(pname):
                                continue

                            if rank_num is not None:
                                visited_ranks.add(rank_num)
                                max_rank_reached = max(max_rank_reached, rank_num)

                            # Layer 1 zero-tap skip: if player's weekly game count on leaderboard is unchanged
                            # and we already synced them for >= days_window, skip tapping into their profile!
                            wm_lb = _lookup_player_watermark(lb_watermarks, pname)
                            if (
                                wm_lb is not None
                                and lb_row_games is not None
                                and wm_lb.get("week_games") is not None
                                and int(lb_row_games) == int(wm_lb["week_games"])
                                and int(wm_lb.get("days_window", 0) or 0) >= days_window
                            ):
                                visited_players.add(pname)
                                players_visited += 1
                                skipped_unchanged += 1
                                cursor["players_visited"] = players_visited
                                cursor["skipped_unchanged"] = skipped_unchanged
                                cursor["max_rank_reached"] = max_rank_reached
                                self._progress_message = (
                                    f"[{current_server_label} · 已查 {players_visited}/{top_n} 人 · 近 {days_window} 天] 跳过无新对局玩家 #{rank_num or '-'}「{pname}」（周场次 {lb_row_games} 未变，已跳过 {skipped_unchanged} 人 / 新增 {new_matches} 场）"
                                )
                                continue

                            tapped_any = True
                            visited_players.add(pname)
                            players_visited += 1
                            cursor["players_visited"] = players_visited
                            cursor["max_rank_reached"] = max_rank_reached

                            self._progress_message = (
                                f"[{current_server_label} · 已查 {players_visited}/{top_n} 人 · 近 {days_window} 天] 进入 #{rank_num or '-'}「{pname}」查看战绩（已入库 {new_matches} 场）..."
                            )
                            client.tap_dashen(sw // 2, py)
                            actions += 1
                            self._wait_step_delay(delay_min, delay_max)

                            act_u, add_u, cb_err = self._scrape_player_recent_matches(
                                db, client, matcher, run_id, pname, days_window, season,
                                delay_min, delay_max,
                                max_matches=matches_per_player,
                                budget_remaining=max(6, daily_limit - (today_used + actions)),
                                visited_actual_players=visited_actual_players,
                                leaderboard_stars=lb_row_stars,
                                leaderboard_score=lb_row_score,
                                leaderboard_games=lb_row_games,
                            )
                            actions += act_u
                            new_matches += add_u

                            # Back from 「个人数据」 to 「斗技排行榜」 (strictly verify we left 「个人数据」!)
                            ret_boxes: list[dict[str, Any]] = []
                            for _bk_lb in range(3):
                                client.key_back_dashen()
                                actions += 1
                                time.sleep(1.6)
                                ret_png = client.screencap_png(save_name=f"{run_id}_retlb")
                                ret_file = str(RAW_DUMPS_DIR / f"{run_id}_retlb.png")
                                ret_boxes = extract_ocr_boxes_from_png(ret_file, sw, sh)
                                ret_txt = " ".join(b["text"] for b in ret_boxes)
                                if any(k in ret_txt for k in ("本周斗技积分榜", "本周斗技排行", "斗技排行榜")) and "个人数据" not in ret_txt:
                                    break

                            if cb_err:
                                status = "blocked"
                                error_summary = cb_err
                                self._last_circuit_breaker = cb_err
                                break

                            # Fast-forward scroll recovery: Dashen's WebView resets leaderboard back to Rank #1 on Back!
                            if lb_scroll_depth > 0 and not self._stop_requested and not self._live_recognition_active:
                                ret_ranks = []
                                for rb in ret_boxes:
                                    if int(sw * 0.16) <= rb["x1"] <= int(sw * 0.29) and int(sh * 0.22) < rb["y1"] < int(sh * 0.93):
                                        rm = re.fullmatch(r"(\d{1,3})", rb["text"].strip())
                                        if rm:
                                            ret_ranks.append(int(rm.group(1)))
                                reset_to_top = (not ret_ranks) or (max_rank_reached >= 5 and max(ret_ranks) < max_rank_reached - 2)
                                if reset_to_top:
                                    ff_steps = max(1, lb_scroll_depth - 1)
                                    self._progress_message = (
                                        f"[{current_server_label} · 已查 {players_visited}/{top_n} 人] 正在快速恢复榜单至第 #{max_rank_reached} 名附近（新增 {new_matches} 场）..."
                                    )
                                    for _ff in range(ff_steps):
                                        if self._stop_requested or self._live_recognition_active:
                                            break
                                        client.swipe_dashen(sw // 2, int(sh * 0.78), sw // 2, int(sh * 0.28), duration_ms=650)
                                        time.sleep(0.38)
                                    actions += 1
                                    time.sleep(0.6)
                            break  # Re-capture fresh lb_png before tapping next player!

                        if status == "blocked" or players_visited >= top_n:
                            break
                        if self._stop_requested or self._live_recognition_active:
                            status = "paused"
                            error_summary = "同步已暂停"
                            break
                        if daily_limit - (today_used + actions) < 8:
                            status = "partial"
                            error_summary = f"已达今日操作预算上限 ({today_used + actions}/{daily_limit})"
                            break

                        # Only scroll or switch server when all currently visible players have been visited
                        if not tapped_any:
                            if hit_lb_bottom or stale_scroll_streak >= 3:
                                # Finished this server's Top 100! If target top_n > 100 (multi-server polling), switch to next regional server!
                                if top_n > 100 and players_visited < top_n:
                                    next_srv = _switch_to_next_server(lb_boxes, sw, sh)
                                    if next_srv is None:
                                        break
                                    current_server_label = next_srv
                                    visited_servers.add(next_srv)
                                    if next_srv not in servers_order:
                                        servers_order.append(next_srv)
                                    cursor["servers_visited"] = list(servers_order)
                                    # Reset per-server rank/scroll tracking while keeping global player dedup!
                                    visited_ranks.clear()
                                    max_rank_reached = 0
                                    lb_scroll_depth = 0
                                    stale_scroll_streak = 0
                                    prev_lb_sig = ()
                                    continue
                                break
                            client.swipe_dashen(sw // 2, int(sh * 0.78), sw // 2, int(sh * 0.28), duration_ms=950)
                            lb_scroll_depth += 1
                            actions += 1
                            time.sleep(1.1)

                # Automatic post-sync stats recomputation + Model Arena training
                if auto_train and status in ("ok", "partial") and new_matches > 0:
                    from backend.services.model_arena import run_model_arena

                    self._progress_message = f"已入库 {new_matches} 场真实斗技战报，正在自动重算统计并跑模型赛马..."
                    train_res = run_model_arena(db, season=season)
                    self._last_auto_train = {
                        "ok": train_res.get("ok", False),
                        "version_id": train_res.get("version_id"),
                        "promoted": train_res.get("promoted", False),
                        "reason": train_res.get("gate_reason") or train_res.get("reason", ""),
                    }
                    cursor["auto_train_result"] = self._last_auto_train

            except Exception as exc:
                status = "error"
                error_summary = str(exc)
            finally:
                sync_row = db.get(SyncRun, run_id)
                if sync_row is not None:
                    sync_row.finished_at = local_now()
                    sync_row.status = status
                    sync_row.actions = actions
                    sync_row.new_matches = new_matches
                    sync_row.error_summary = error_summary
                    sync_row.cursor_json = json.dumps(cursor, ensure_ascii=False)
                    db.commit()
                self._progress_message = (
                    f"完成：{status}（已查看 {players_visited} 位榜单玩家，操作 {actions} 次，新增近 {days_window} 天真实对局 {new_matches} 场）"
                    if not error_summary
                    else f"{status}：{error_summary}"
                )
                self._running = False
                self._current_run_id = None

    def _persist_parsed_records(self, db: Session, records: list[dict[str, Any]]) -> int:
        added = 0
        valid_ids = {r[0] for r in db.query(Shikigami.id).all()}
        for rec in records:
            if db.get(Match, rec["id"]) is not None:
                continue
            try:
                started_at = datetime.fromisoformat(rec["started_at"]) if rec.get("started_at") else local_now()
            except Exception:
                started_at = local_now()

            ally_ids = [sid for sid in rec.get("ally_lineup", []) if sid in valid_ids]
            enemy_ids = [sid for sid in rec.get("enemy_lineup", []) if sid in valid_ids]
            dur_sec = int(rec.get("duration", 120))
            if len(ally_ids) != 5 or len(enemy_ids) != 5 or dur_sec < MIN_DASHEN_DURATION_SEC:
                continue
            # Layer 4 mirror-proof persist dedup + automatic Enemy Soul backfill from mirror matches
            is_dup, _souls_merged = merge_mirror_match_souls(
                db,
                started_at,
                ally_ids,
                enemy_ids,
                rec.get("ally_souls") or [],
                rec.get("enemy_souls") or [],
            )
            if is_dup:
                continue

            m = Match(
                id=rec["id"],
                source=rec.get("source", "dashen_adb"),
                started_at=started_at,
                season=rec.get("season", "2026-S4"),
                server=rec.get("server", "全服"),
                mode="斗技",
                rank=rec.get("rank", "大名士"),
                result=rec.get("result", "unknown"),
                duration=int(rec.get("duration", 120)),
                ban_env=rec.get("ban_env", "无Ban"),
                notes=f"网易大神真实战报（{rec.get('rank', '大名士')} · 耗时 {rec.get('duration', 0)}s）",
                raw_json=json.dumps(rec, ensure_ascii=False),
            )
            db.add(m)
            ally_name_clean = str(rec.get("ally_player") or "").strip() or "榜单玩家"
            enemy_name_clean = str(rec.get("enemy_player") or "").strip() or "对手"
            db.add(
                MatchPlayer(
                    match_id=m.id,
                    side="ally",
                    player_id_hash=hash_player_id(ally_name_clean),
                    player_label=ally_name_clean[:64],
                    onmyoji_id=rec.get("ally_onmyoji") or "",
                    lineup_json=json.dumps(ally_ids, ensure_ascii=False),
                )
            )
            db.add(
                MatchPlayer(
                    match_id=m.id,
                    side="enemy",
                    player_id_hash=hash_player_id(enemy_name_clean),
                    player_label=enemy_name_clean[:64],
                    onmyoji_id=rec.get("enemy_onmyoji") or "",
                    lineup_json=json.dumps(enemy_ids, ensure_ascii=False),
                )
            )
            ally_confs = rec.get("ally_confs", [])
            enemy_confs = rec.get("enemy_confs", [])
            for idx, sid in enumerate(ally_ids):
                conf = float(ally_confs[idx]) if idx < len(ally_confs) else 0.85
                db.add(
                    DraftAction(
                        match_id=m.id,
                        step=idx * 2,
                        side="ally",
                        action="pick",
                        shikigami_id=sid,
                        confidence=conf,
                        source="dashen_adb",
                    )
                )
            for idx, sid in enumerate(enemy_ids):
                conf = float(enemy_confs[idx]) if idx < len(enemy_confs) else 0.85
                db.add(
                    DraftAction(
                        match_id=m.id,
                        step=idx * 2 + 1,
                        side="enemy",
                        action="pick",
                        shikigami_id=sid,
                        confidence=conf,
                        source="dashen_adb",
                    )
                )
            added += 1
        if added > 0:
            db.commit()
            try:
                from backend.services.soul_matcher import invalidate_soul_profile_cache

                invalidate_soul_profile_cache()
            except Exception:
                pass
        return added


sync_manager = DashenSyncManager()
