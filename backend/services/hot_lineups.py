"""NetEase Dashen Hot Duel Lineups (「热门斗技阵容」 Top-10 Winrate) Scraper & Query Service.

Strictly operates on NetEase Dashen (`com.netease.gl`) via MuMu ADB, never touching Onmyoji game.
"""
from __future__ import annotations

import io
import json
import re
import threading
import time
from typing import Any, Optional

import cv2
import numpy as np
from PIL import Image
from sqlalchemy.orm import Session

from backend.config import ICONS_DIR, RAW_DUMPS_DIR
from backend.db.database import SessionLocal
from backend.db.models import HotLineup, Shikigami, local_now, to_local_iso
from backend.services.adb_client import ADBError, MuMuADBClient
from backend.services.dashen_sync import BattleCardMatcher, sync_manager
from backend.services.settings_service import get_setting

ONMYOJI_NAME_TO_ID: dict[str, str] = {
    "晴明": "seimei",
    "神乐": "kagura",
    "源博雅": "hiromasa",
    "八百比丘尼": "yaobikuni",
    "源赖光": "yorimitsu",
    "藤原道长": "michinaga",
}


def parse_hot_lineup_cards_from_frame(
    bgr: np.ndarray,
    boxes: list[dict[str, Any]],
    matcher: BattleCardMatcher,
) -> list[dict[str, Any]]:
    """Extract all complete unclipped 5-Shikigami lineup cards from a 「热门斗技阵容」 screenshot."""
    if bgr is None or bgr.size == 0:
        return []
    sh, sw = bgr.shape[:2]
    rows = matcher.find_card_rows_by_stars(bgr)
    if not rows:
        return []

    parsed: list[dict[str, Any]] = []
    for cy1, cy2, cards in rows:
        # Require full unclipped card row inside the scrollable list area
        if len(cards) < 5 or cy1 < int(sh * 0.22) or cy2 > int(sh * 0.96):
            continue
        card_h = max(64, cy2 - cy1)
        hdr_y1 = max(int(sh * 0.16), int(cy1 - card_h * 2.15))
        hdr_y2 = max(hdr_y1 + 20, int(cy1 - card_h * 0.08))

        # Match 5 Shikigami square cards
        lineup_ids: list[str] = []
        confs: list[float] = []
        for cx1, y1, cx2, y2 in cards[:5]:
            sid, conf = matcher.match_card(bgr[y1:y2, cx1:cx2])
            if sid:
                lineup_ids.append(sid)
                confs.append(conf)
        if len(lineup_ids) != 5:
            continue

        # Parse winrate, pickrate, Onmyoji name, and rank badge from OCR boxes in header band above this card row
        hdr_boxes = [b for b in boxes if hdr_y1 <= ((b["y1"] + b["y2"]) // 2) <= hdr_y2]
        hdr_text = " ".join(b["text"] for b in hdr_boxes)

        winrate: Optional[float] = None
        pickrate: Optional[float] = None
        m_wr = re.search(r"胜率\s*[:：]?\s*(\d{1,3}(?:\.\d+)?)\s*%", hdr_text)
        if m_wr:
            v = float(m_wr.group(1))
            if 0.0 <= v <= 100.0:
                winrate = round(v / 100.0, 4)
        m_pr = re.search(r"出场率\s*[:：]?\s*(\d{1,3}(?:\.\d+)?)\s*%", hdr_text)
        if m_pr:
            v = float(m_pr.group(1))
            if 0.0 <= v <= 100.0:
                pickrate = round(v / 100.0, 4)

        if winrate is None:
            # Skip partially scrolled cards whose winrate header is cut off above the top bar
            continue

        # Onmyoji: prefer exact OCR name right beside the circular avatar, fallback to circular template match
        onmyoji_id: Optional[str] = None
        for nm, oid in ONMYOJI_NAME_TO_ID.items():
            if nm in hdr_text:
                onmyoji_id = oid
                break
        if onmyoji_id is None:
            onm_hit, _ = matcher.detect_onmyoji_above_card_row(bgr, cy1, cy2, cards)
            onmyoji_id = onm_hit or "seimei"

        # Rank number from diamond badge on the left (x < cards[0][0])
        rank_num: Optional[int] = None
        for b in hdr_boxes:
            if b["x2"] <= cards[0][0] + int(card_h * 0.15):
                m_rk = re.fullmatch(r"(\d{1,2})", b["text"].strip())
                if m_rk:
                    rv = int(m_rk.group(1))
                    if 1 <= rv <= 50:
                        rank_num = rv
                        break

        parsed.append(
            {
                "rank": rank_num,
                "onmyoji_id": onmyoji_id,
                "lineup": lineup_ids,
                "confs": confs,
                "winrate": winrate,
                "pickrate": pickrate if pickrate is not None else 0.0,
            }
        )

    return parsed


def list_hot_lineups(db: Session, sort_mode: str = "winrate", limit: int = 10) -> dict[str, Any]:
    """Return persisted Top-K hot duel lineups enriched with Shikigami & Onmyoji avatar metadata."""
    rows = (
        db.query(HotLineup)
        .filter(HotLineup.sort_mode == sort_mode)
        .order_by(HotLineup.rank.asc())
        .limit(limit)
        .all()
    )
    meta = {s.id: s for s in db.query(Shikigami).all()}

    def _enrich(sid: str) -> dict[str, Any]:
        sh = meta.get(sid)
        return {
            "id": sid,
            "name": sh.name if sh else sid,
            "rarity": sh.rarity if sh else "",
            "color_hex": sh.color_hex if sh else "#64748b",
            "has_icon_template": (ICONS_DIR / f"{sid}.png").exists(),
        }

    items: list[dict[str, Any]] = []
    updated_at: Optional[str] = None
    for r in rows:
        if updated_at is None and r.updated_at is not None:
            updated_at = to_local_iso(r.updated_at)
        try:
            ids = [str(x) for x in json.loads(r.lineup_json or "[]") if x]
        except Exception:
            ids = []
        onm_ref = _enrich(r.onmyoji_id) if (r.onmyoji_id and r.onmyoji_id in meta) else None
        items.append(
            {
                "id": r.id,
                "rank": r.rank,
                "sort_mode": r.sort_mode,
                "winrate": round(float(r.winrate), 4),
                "pickrate": round(float(r.pickrate), 4),
                "onmyoji_id": r.onmyoji_id,
                "onmyoji_ref": onm_ref,
                "lineup": [_enrich(sid) for sid in ids],
            }
        )

    return {
        "sort_mode": sort_mode,
        "total": len(items),
        "updated_at": updated_at,
        "items": items,
    }


def save_hot_lineups(db: Session, items: list[dict[str, Any]], sort_mode: str = "winrate") -> int:
    """Atomically replace stored hot lineups for `sort_mode` with top-10 scraped items."""
    valid_ids = {r[0] for r in db.query(Shikigami.id).all()}
    clean: list[dict[str, Any]] = []
    for it in items:
        l_ids = [sid for sid in (it.get("lineup") or []) if sid in valid_ids]
        if len(l_ids) != 5:
            continue
        clean.append(
            {
                "rank": it.get("rank"),
                "onmyoji_id": it.get("onmyoji_id") if it.get("onmyoji_id") in valid_ids else "seimei",
                "lineup": l_ids,
                "winrate": float(it.get("winrate", 0.0)),
                "pickrate": float(it.get("pickrate", 0.0)),
            }
        )
    if not clean:
        return 0

    # Sort strictly by winrate descending (breaking ties by OCR rank) and assign clean #1..#10 ranks
    clean.sort(key=lambda x: (-x["winrate"], x["rank"] if x["rank"] is not None else 999))
    clean = clean[:10]

    db.query(HotLineup).filter(HotLineup.sort_mode == sort_mode).delete(synchronize_session=False)
    now = local_now()
    for idx, it in enumerate(clean, start=1):
        db.add(
            HotLineup(
                id=f"hl-{sort_mode}-{idx}",
                rank=idx,
                sort_mode=sort_mode,
                onmyoji_id=it["onmyoji_id"],
                lineup_json=json.dumps(it["lineup"], ensure_ascii=False),
                winrate=it["winrate"],
                pickrate=it["pickrate"],
                updated_at=now,
            )
        )
    db.commit()
    return len(clean)


class HotLineupSyncManager:
    """Background crawler for NetEase Dashen 「热门斗技阵容」 Top-10 winrate lineups."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._progress = "空闲"
        self._last_count = 0
        self._last_error = ""

    def get_status(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "progress_message": self._progress,
            "last_count": self._last_count,
            "last_error": self._last_error,
        }

    def start_sync(self, port: Optional[int] = None, top_k: int = 10) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return {"started": False, "reason": "热门阵容抓取任务正在运行中，请稍候。"}
            if sync_manager._running:
                return {"started": False, "reason": "战报同步任务正在运行，请等待其完成后再抓取热门阵容。"}
            self._running = True
            self._last_error = ""
            self._progress = "正在连接网易大神并进入「热门斗技阵容」..."

        t = threading.Thread(
            target=self._run_worker,
            args=(port, max(1, min(20, int(top_k)))),
            daemon=True,
            name="dashen-hot-lineups",
        )
        t.start()
        return {"started": True}

    def run_sync_blocking(self, port: Optional[int] = None, top_k: int = 10) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return {"ok": False, "error": "热门阵容抓取任务正在运行中"}
            self._running = True
            self._last_error = ""
            self._progress = "正在连接网易大神并进入「热门斗技阵容」..."
        self._run_worker(port, max(1, min(20, int(top_k))))
        return {
            "ok": not bool(self._last_error),
            "count": self._last_count,
            "error": self._last_error,
            "progress_message": self._progress,
        }

    def _run_worker(self, port_override: Optional[int], top_k: int) -> None:
        from backend.services.avatar_sync import extract_ocr_boxes_from_png

        try:
            with SessionLocal() as db:
                pref_port = int(get_setting(db, "adb_port", 16384))
            target_port = (
                int(port_override)
                if port_override is not None
                else MuMuADBClient.resolve_port_for_package(pref_port, "com.netease.gl")
            )
            client = MuMuADBClient(default_port=target_port)
            ok, msg = client.connect(target_port)
            if not ok:
                raise ADBError(f"连接 MuMu 网易大神失败（端口 {target_port}）：{msg}")

            focus = client.get_current_focus()
            if focus.get("package") != "com.netease.gl":
                client.launch_dashen()
                time.sleep(2.5)

            matcher = BattleCardMatcher()

            # Navigate to 「热门斗技阵容」 if not already there
            def _snap_ocr(tag: str) -> tuple[np.ndarray, list[dict[str, Any]], int, int, str]:
                png = client.screencap_png(save_name=tag)
                fpath = str(RAW_DUMPS_DIR / f"{tag}.png")
                im = Image.open(io.BytesIO(png)).convert("RGB")
                sw, sh = im.size
                bgr = cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)
                boxes = extract_ocr_boxes_from_png(fpath, sw, sh, fast=False)
                txt = " ".join(b["text"] for b in boxes)
                return bgr, boxes, sw, sh, txt

            bgr, boxes, sw, sh, txt = _snap_ocr("hot_lineup_init")
            if "热门斗技阵容" not in txt:
                # Try tapping 「斗技阵容」 on current screen; if not visible, press Back up to 3 times to Dashen home
                for _attempt in range(4):
                    target_box = next((b for b in boxes if "斗技阵容" in b["text"]), None)
                    if target_box is not None:
                        tx = (target_box["x1"] + target_box["x2"]) // 2
                        ty = max(int(sh * 0.12), target_box["y1"] - int(sh * 0.02))
                        client.tap_dashen(tx, ty)
                        time.sleep(3.0)
                        bgr, boxes, sw, sh, txt = _snap_ocr("hot_lineup_open")
                        if "热门斗技阵容" in txt or "胜率" in txt:
                            break
                    client.key_back_dashen()
                    time.sleep(1.5)
                    bgr, boxes, sw, sh, txt = _snap_ocr("hot_lineup_back")
                    if "热门斗技阵容" in txt:
                        break

            # Ensure 「胜率」 tab is active and reset scroll position cleanly to Rank #1
            pr_tab = next((b for b in boxes if b["text"].strip() == "出场率" and b["y1"] < int(sh * 0.25)), None)
            wr_tab = next((b for b in boxes if b["text"].strip() == "胜率" and b["y1"] < int(sh * 0.25)), None)
            rank1_visible = any(
                b["text"].strip() == "1" and b["x1"] < int(sw * 0.35) and b["y1"] < int(sh * 0.55) for b in boxes
            )
            if not rank1_visible and pr_tab is not None and wr_tab is not None:
                # Toggling 出场率 -> 胜率 cleanly resets Dashen's WebView back to Rank #1!
                client.tap_dashen((pr_tab["x1"] + pr_tab["x2"]) // 2, (pr_tab["y1"] + pr_tab["y2"]) // 2)
                time.sleep(1.0)
                client.tap_dashen((wr_tab["x1"] + wr_tab["x2"]) // 2, (wr_tab["y1"] + wr_tab["y2"]) // 2)
                time.sleep(1.4)
                bgr, boxes, sw, sh, txt = _snap_ocr("hot_lineup_wr")
            elif wr_tab is not None:
                client.tap_dashen((wr_tab["x1"] + wr_tab["x2"]) // 2, (wr_tab["y1"] + wr_tab["y2"]) // 2)
                time.sleep(1.0)
                bgr, boxes, sw, sh, txt = _snap_ocr("hot_lineup_wr")

            # Fallback upward scroll if Rank #1 is still not at top
            for _up in range(8):
                if any(b["text"].strip() == "1" and b["x1"] < int(sw * 0.35) and b["y1"] < int(sh * 0.55) for b in boxes):
                    break
                client.swipe_dashen(sw // 2, int(sh * 0.24), sw // 2, int(sh * 0.88), duration_ms=420)
                time.sleep(0.45)
                bgr, boxes, sw, sh, txt = _snap_ocr("hot_lineup_top")

            collected: list[dict[str, Any]] = []
            seen_keys: set[tuple[Any, ...]] = set()
            stale_pages = 0

            for page in range(28):
                cards = parse_hot_lineup_cards_from_frame(bgr, boxes, matcher)
                added_here = 0
                for c in cards:
                    key = (c["onmyoji_id"], tuple(c["lineup"]), round(c["winrate"], 4), round(c["pickrate"], 4))
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    collected.append(c)
                    added_here += 1

                self._progress = f"正在抓取「热门斗技阵容」胜率榜：{len(collected)}/{top_k} 套..."
                if len(collected) >= top_k:
                    break
                if added_here == 0:
                    stale_pages += 1
                    if stale_pages >= 4:
                        break
                else:
                    stale_pages = 0

                # Gentle zero-fling half-card scroll step (~0.30*sh over 900ms) so zero cards are skipped!
                client.swipe_dashen(sw // 2, int(sh * 0.74), sw // 2, int(sh * 0.44), duration_ms=900)
                time.sleep(0.85)
                bgr, boxes, sw, sh, txt = _snap_ocr(f"hot_lineup_p{page + 1}")

            with SessionLocal() as db:
                saved_n = save_hot_lineups(db, collected, sort_mode="winrate")
            self._last_count = saved_n
            self._progress = f"已完成：成功抓取并保存热门斗技阵容胜率前 {saved_n} 套。"
        except Exception as exc:
            self._last_error = str(exc)
            self._progress = f"抓取失败：{exc}"
        finally:
            with self._lock:
                self._running = False


hot_lineup_sync_manager = HotLineupSyncManager()
