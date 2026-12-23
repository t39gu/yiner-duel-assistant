"""Statistics aggregation (`stats_daily`), Draft Map tree (`对局导图`), and Battle Search (`战报搜索`)."""
from __future__ import annotations

import json
import math
import re
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from backend.config import ICONS_DIR
from backend.db.models import DraftAction, Match, MatchPlayer, Shikigami, StatsDaily, to_local_iso


_STAR_RE = re.compile(r"(\d+)\s*[星★]")
_SCORE_RE = re.compile(r"(\d+)\s*分")


@dataclass(slots=True)
class _BattleIndexEntry:
    match_id: str
    source: str
    started_at_loc: Optional[datetime]
    server: str
    rank: str
    stars: Optional[int]
    score: Optional[int]
    result: str
    ban_env: str
    ally_ids: tuple[str, ...]
    enemy_ids: tuple[str, ...]
    ally_set: frozenset[str]
    enemy_set: frozenset[str]
    ally_label_low: str
    enemy_label_low: str


_BATTLE_INDEX_LOCK = threading.Lock()
_BATTLE_INDEX_CACHE: dict[str, tuple[tuple[Any, ...], list[_BattleIndexEntry]]] = {}


def _get_battle_search_index(db: Session) -> list[_BattleIndexEntry]:
    """Return process-cached lightweight battle index, automatically invalidated on any Match change."""
    bind = db.get_bind()
    bind_key = str(getattr(bind, "url", id(bind)))
    sig_row = (
        db.query(
            func.count(Match.id),
            func.max(Match.id),
            func.max(Match.imported_at),
            func.max(Match.started_at),
        ).first()
    )
    sig = (
        int(sig_row[0] or 0) if sig_row else 0,
        str(sig_row[1] or "") if sig_row else "",
        str(sig_row[2] or "") if sig_row else "",
        str(sig_row[3] or "") if sig_row else "",
    )

    with _BATTLE_INDEX_LOCK:
        cached = _BATTLE_INDEX_CACHE.get(bind_key)
        if cached is not None and cached[0] == sig:
            return cached[1]

    # Build fresh lightweight index using scalar column queries (no ORM hydration, no raw_json, no draft_actions)
    local_tz = datetime.now().astimezone().tzinfo
    m_rows = (
        db.query(
            Match.id,
            Match.source,
            Match.started_at,
            Match.server,
            Match.rank,
            Match.result,
            Match.ban_env,
        )
        .order_by(Match.started_at.desc())
        .all()
    )
    mp_rows = db.query(
        MatchPlayer.match_id,
        MatchPlayer.side,
        MatchPlayer.player_label,
        MatchPlayer.lineup_json,
    ).all()

    players_by_mid: dict[str, dict[str, tuple[str, tuple[str, ...]]]] = {}
    for mid, side, label, lineup_json in mp_rows:
        try:
            ids_t = tuple(json.loads(lineup_json)) if lineup_json else ()
        except Exception:
            ids_t = ()
        players_by_mid.setdefault(mid, {})[side] = ((label or "").strip(), ids_t)

    entries: list[_BattleIndexEntry] = []
    for mid, source, started_at, server, rank, result, ban_env in m_rows:
        dt_loc: Optional[datetime] = None
        if started_at is not None:
            dt_loc = started_at.replace(tzinfo=local_tz) if started_at.tzinfo is None else started_at.astimezone(local_tz)
        rk = rank or ""
        m_st = _STAR_RE.search(rk)
        m_sc = _SCORE_RE.search(rk)
        pmap = players_by_mid.get(mid) or {}
        a_lbl, a_ids = pmap.get("ally", ("", ()))
        e_lbl, e_ids = pmap.get("enemy", ("", ()))
        entries.append(
            _BattleIndexEntry(
                match_id=mid,
                source=source or "",
                started_at_loc=dt_loc,
                server=server or "",
                rank=rk,
                stars=int(m_st.group(1)) if m_st else None,
                score=int(m_sc.group(1)) if m_sc else None,
                result=result or "unknown",
                ban_env=ban_env or "",
                ally_ids=a_ids,
                enemy_ids=e_ids,
                ally_set=frozenset(a_ids),
                enemy_set=frozenset(e_ids),
                ally_label_low=a_lbl.lower(),
                enemy_label_low=e_lbl.lower(),
            )
        )

    with _BATTLE_INDEX_LOCK:
        _BATTLE_INDEX_CACHE[bind_key] = (sig, entries)
    return entries


def wilson_interval(wins: float, total: float, z: float = 1.96) -> tuple[float, float]:
    if total <= 0:
        return 0.0, 1.0
    p = wins / total
    denom = 1.0 + z * z / total
    center = (p + z * z / (2.0 * total)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * total)) / total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def bayesian_winrate(wins: int, picks: int, prior_strength: float = 10.0, prior_mean: float = 0.5) -> float:
    return (wins + prior_strength * prior_mean) / (picks + prior_strength)


def recompute_stats_daily(db: Session) -> dict[str, Any]:
    """Recompute `stats_daily(day, season, ban_env, shikigami_id, picks, bans, wins)` from matches."""
    matches = (
        db.query(Match)
        .options(joinedload(Match.players), joinedload(Match.draft_actions))
        .all()
    )

    agg: dict[tuple[str, str, str, str], list[int]] = defaultdict(lambda: [0, 0, 0])  # picks, bans, wins
    for m in matches:
        day = m.started_at.strftime("%Y-%m-%d")
        season = m.season
        ban_env = m.ban_env or "无Ban"

        for act in m.draft_actions:
            if act.action == "ban":
                agg[(day, season, ban_env, act.shikigami_id)][1] += 1

        for mp in m.players:
            try:
                lineup = json.loads(mp.lineup_json)
            except Exception:
                lineup = []
            won = (mp.side == "ally" and m.result == "ally_win") or (mp.side == "enemy" and m.result == "enemy_win")
            for sid in lineup:
                agg[(day, season, ban_env, sid)][0] += 1
                if won:
                    agg[(day, season, ban_env, sid)][2] += 1

    db.query(StatsDaily).delete()
    for (day, season, ban_env, sid), (picks, bans, wins) in agg.items():
        db.add(
            StatsDaily(
                day=day,
                season=season,
                ban_env=ban_env,
                shikigami_id=sid,
                picks=picks,
                bans=bans,
                wins=wins,
            )
        )
    db.commit()
    return {"rows": len(agg), "matches_scanned": len(matches)}


def get_shikigami_leaderboard_stats(
    db: Session,
    season: Optional[str] = None,
    ban_env: Optional[str] = None,
    min_picks: int = 1,
) -> list[dict[str, Any]]:
    q = db.query(StatsDaily)
    if season:
        q = q.filter(StatsDaily.season == season)
    if ban_env and ban_env != "全部":
        q = q.filter(StatsDaily.ban_env.contains(ban_env))

    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for row in q.all():
        totals[row.shikigami_id][0] += row.picks
        totals[row.shikigami_id][1] += row.bans
        totals[row.shikigami_id][2] += row.wins

    meta = {s.id: s for s in db.query(Shikigami).all()}
    items: list[dict[str, Any]] = []
    for sid, (picks, bans, wins) in totals.items():
        if picks < min_picks and bans == 0:
            continue
        sh = meta.get(sid)
        if not sh:
            continue
        smoothed = bayesian_winrate(wins, picks)
        ci_low, ci_high = wilson_interval(wins, picks)
        items.append(
            {
                "shikigami_id": sid,
                "name": sh.name,
                "rarity": sh.rarity,
                "role": sh.role,
                "color_hex": sh.color_hex,
                "picks": picks,
                "bans": bans,
                "wins": wins,
                "raw_winrate": round(wins / picks, 4) if picks > 0 else 0.5,
                "smoothed_winrate": round(smoothed, 4),
                "ci_low": round(ci_low, 4),
                "ci_high": round(ci_high, 4),
                "low_sample": picks < 10,
            }
        )

    items.sort(key=lambda x: (x["picks"], x["smoothed_winrate"]), reverse=True)
    return items


def build_draft_map_tree(
    db: Session,
    ban_filter: Optional[str] = None,
    first_pick_id: Optional[str] = None,
    max_depth: int = 4,
    min_count: int = 2,
) -> dict[str, Any]:
    """Aggregate sequential BP openings into a tree structure for `对局导图`."""
    matches = (
        db.query(Match)
        .options(joinedload(Match.players))
        .filter(Match.result.in_(["ally_win", "enemy_win"]))
        .all()
    )
    meta = {s.id: s for s in db.query(Shikigami).all()}

    tree_counts: dict[tuple[str, ...], list[int]] = defaultdict(lambda: [0, 0])  # [count, wins]
    total_sides = 0

    for m in matches:
        if ban_filter and ban_filter != "全部" and ban_filter not in (m.ban_env or ""):
            continue
        for mp in m.players:
            try:
                lineup = json.loads(mp.lineup_json)
            except Exception:
                continue
            if not lineup:
                continue
            if first_pick_id and lineup[0] != first_pick_id:
                continue
            won = (mp.side == "ally" and m.result == "ally_win") or (mp.side == "enemy" and m.result == "enemy_win")
            total_sides += 1
            prefix: list[str] = []
            for sid in lineup[:max_depth]:
                prefix.append(sid)
                key = tuple(prefix)
                tree_counts[key][0] += 1
                if won:
                    tree_counts[key][1] += 1

    def make_node(prefix: tuple[str, ...]) -> dict[str, Any]:
        sid = prefix[-1]
        sh = meta.get(sid)
        cnt, wins = tree_counts[prefix]
        wr = bayesian_winrate(wins, cnt, prior_strength=6.0)
        children = []
        if len(prefix) < max_depth:
            for key, (c_cnt, _) in tree_counts.items():
                if len(key) == len(prefix) + 1 and key[:-1] == prefix and c_cnt >= min_count:
                    children.append(make_node(key))
            children.sort(key=lambda x: x["count"], reverse=True)
            children = children[:6]
        return {
            "shikigami_id": sid,
            "name": sh.name if sh else sid,
            "color_hex": sh.color_hex if sh else "#64748b",
            "step": len(prefix),
            "count": cnt,
            "wins": wins,
            "winrate": round(wins / cnt, 4) if cnt else 0.5,
            "smoothed_winrate": round(wr, 4),
            "children": children,
        }

    roots = []
    for key, (cnt, _) in tree_counts.items():
        if len(key) == 1 and cnt >= min_count:
            roots.append(make_node(key))
    roots.sort(key=lambda x: x["count"], reverse=True)

    return {
        "total_samples": total_sides,
        "ban_filter": ban_filter or "全部",
        "roots": roots[:12],
    }


def search_battles(
    db: Session,
    ally_contains: Optional[list[str]] = None,
    enemy_contains: Optional[list[str]] = None,
    ban_query: Optional[str] = None,
    rank: Optional[str] = None,
    server: Optional[str] = None,
    result: Optional[str] = None,
    source: Optional[str] = None,
    player_id: Optional[str] = None,
    date_preset: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """High-speed indexed multi-condition battle search with lazy page-only hydration."""
    entries = _get_battle_search_index(db)

    src_filter = source if (source and source != "全部") else None
    srv_filter = server if (server and server != "全部") else None
    res_filter = result if (result and result != "全部") else None
    rank_filter = rank if (rank and rank != "全部") else None
    ban_q = (ban_query or "").strip()
    ally_req = frozenset(ally_contains or [])
    enemy_req = frozenset(enemy_contains or [])
    player_q = (player_id or "").strip().lower()

    # Date preset & custom date bounds
    now_loc = datetime.now().astimezone()
    local_tz = now_loc.tzinfo
    dp = (date_preset or "").strip()
    dp_min: Optional[datetime] = None
    dp_max_exclusive: Optional[datetime] = None
    if dp in ("1d", "近1天"):
        dp_min = now_loc - timedelta(days=1)
    elif dp in ("3d", "近3天"):
        dp_min = now_loc - timedelta(days=3)
    elif dp in ("7d", "近7天"):
        dp_min = now_loc - timedelta(days=7)
    elif dp in ("before_7d", "7天前"):
        dp_max_exclusive = now_loc - timedelta(days=7)

    start_bound: Optional[datetime] = None
    end_bound: Optional[datetime] = None
    if start_date:
        try:
            start_bound = datetime.strptime(start_date.strip()[:10], "%Y-%m-%d").replace(tzinfo=local_tz)
        except ValueError:
            start_bound = None
    if end_date:
        try:
            end_bound = datetime.strptime(end_date.strip()[:10], "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, microsecond=999999, tzinfo=local_tz
            )
        except ValueError:
            end_bound = None

    matched_ids: list[str] = []
    wins = 0
    losses = 0

    for e in entries:
        if src_filter and e.source != src_filter:
            continue
        if srv_filter and e.server != srv_filter:
            continue
        if res_filter and e.result != res_filter:
            continue
        if ban_q and ban_q not in e.ban_env:
            continue
        if dp_min is not None:
            dt = e.started_at_loc or now_loc
            if dt < dp_min:
                continue
        if dp_max_exclusive is not None:
            dt = e.started_at_loc or now_loc
            if dt >= dp_max_exclusive:
                continue
        if start_bound is not None or end_bound is not None:
            dt = e.started_at_loc
            if dt is None:
                continue
            if start_bound is not None and dt < start_bound:
                continue
            if end_bound is not None and dt > end_bound:
                continue

        if rank_filter:
            if rank_filter == "名士":
                if not ((e.score is not None and e.score < 3000) or (e.stars is None and e.rank.strip() in ("名士", "九段", "八段"))):
                    continue
            elif rank_filter == "大名士":
                if not (e.stars is not None and 0 <= e.stars <= 30):
                    continue
            elif rank_filter == "50星":
                if not (e.stars is not None and 50 <= e.stars < 100):
                    continue
            elif rank_filter in ("100星", "100星+"):
                if not ((e.stars is not None and e.stars >= 100) or e.rank.strip() == "大名士"):
                    continue
            elif rank_filter == "50星+":
                if not ((e.stars or -1) >= 50):
                    continue
            elif rank_filter == "名士+":
                if not ((e.stars or -1) >= 1 or e.rank.strip() in ("名士", "大名士")):
                    continue
            elif e.rank != rank_filter:
                continue

        if ally_req and not ally_req.issubset(e.ally_set):
            continue
        if enemy_req and not enemy_req.issubset(e.enemy_set):
            continue

        ally_hit = False
        enemy_hit = False
        if player_q:
            ally_hit = player_q in e.ally_label_low
            enemy_hit = player_q in e.enemy_label_low
            if not (ally_hit or enemy_hit):
                continue

        if player_q and enemy_hit and not ally_hit:
            if e.result == "enemy_win":
                wins += 1
            elif e.result == "ally_win":
                losses += 1
        else:
            if e.result == "ally_win":
                wins += 1
            elif e.result == "enemy_win":
                losses += 1

        matched_ids.append(e.match_id)

    total = len(matched_ids)
    page_ids = matched_ids[offset : offset + limit]
    if not page_ids:
        return {
            "total": total,
            "ally_wins": wins,
            "enemy_wins": losses,
            "winrate": round(wins / (wins + losses), 4) if (wins + losses) > 0 else 0.5,
            "items": [],
        }

    # Lazy-hydrate ONLY the 20-100 rows on the current page!
    page_matches = db.query(Match).filter(Match.id.in_(page_ids)).all()
    match_by_id = {m.id: m for m in page_matches}

    page_players = db.query(MatchPlayer).filter(MatchPlayer.match_id.in_(page_ids)).all()
    players_map: dict[str, dict[str, MatchPlayer]] = {}
    for mp in page_players:
        players_map.setdefault(mp.match_id, {})[mp.side] = mp

    page_bans = (
        db.query(DraftAction.match_id, DraftAction.side, DraftAction.shikigami_id)
        .filter(DraftAction.match_id.in_(page_ids), DraftAction.action == "ban")
        .all()
    )
    bans_map: dict[str, tuple[list[str], list[str]]] = {}
    for mid, side, sid in page_bans:
        ab, eb = bans_map.setdefault(mid, ([], []))
        if side == "ally" and sid not in ab:
            ab.append(sid)
        elif side == "enemy" and sid not in eb:
            eb.append(sid)

    action_counts = dict(
        db.query(DraftAction.match_id, func.count(DraftAction.id))
        .filter(DraftAction.match_id.in_(page_ids))
        .group_by(DraftAction.match_id)
        .all()
    )

    meta = {s.id: s for s in db.query(Shikigami).all()}
    icon_exists_cache: dict[str, bool] = {}

    def enrich_one(sid: str) -> dict[str, Any]:
        if sid not in icon_exists_cache:
            icon_exists_cache[sid] = (ICONS_DIR / f"{sid}.png").exists()
        sh = meta.get(sid)
        return {
            "id": sid,
            "name": sh.name if sh else sid,
            "rarity": sh.rarity if sh else "",
            "color_hex": sh.color_hex if sh else "#64748b",
            "has_icon_template": icon_exists_cache[sid],
        }

    def enrich(ids: list[str]) -> list[dict[str, Any]]:
        return [enrich_one(sid) for sid in ids]

    def _resolve_player_label(mp: Optional[MatchPlayer], raw_obj: dict[str, Any], side_key: str, default_lbl: str) -> str:
        lbl = (mp.player_label or "").strip() if mp else ""
        if lbl and lbl not in ("榜单玩家", "对手", "我方", "对方"):
            return lbl
        raw_lbl = str(raw_obj.get(side_key) or "").strip()
        if raw_lbl:
            return raw_lbl
        return lbl or default_lbl

    items: list[dict[str, Any]] = []
    for mid in page_ids:
        m = match_by_id.get(mid)
        if m is None:
            continue
        pm = players_map.get(mid) or {}
        ally_mp = pm.get("ally")
        enemy_mp = pm.get("enemy")
        ally_ids = json.loads(ally_mp.lineup_json) if ally_mp and ally_mp.lineup_json else []
        enemy_ids = json.loads(enemy_mp.lineup_json) if enemy_mp and enemy_mp.lineup_json else []

        raw_obj: dict[str, Any] = {}
        if m.raw_json:
            try:
                raw_obj = json.loads(m.raw_json)
            except Exception:
                raw_obj = {}

        ally_lbl = _resolve_player_label(ally_mp, raw_obj, "ally_player", "我方")
        enemy_lbl = _resolve_player_label(enemy_mp, raw_obj, "enemy_player", "对方")
        ally_ban_ids, enemy_ban_ids = bans_map.get(mid, ([], []))

        if not ally_ban_ids and not enemy_ban_ids and m.ban_env:
            for part in m.ban_env.split("/"):
                part = part.strip()
                if part.startswith("我Ban:"):
                    sid = part.split(":", 1)[1].strip()
                    if sid in meta and sid not in ally_ban_ids:
                        ally_ban_ids.append(sid)
                elif part.startswith("敌Ban:"):
                    sid = part.split(":", 1)[1].strip()
                    if sid in meta and sid not in enemy_ban_ids:
                        enemy_ban_ids.append(sid)

        def _onmyoji_ref(mp: Optional[MatchPlayer], raw_key: str) -> Optional[dict[str, Any]]:
            oid = (mp.onmyoji_id or "").strip() if mp else ""
            if not oid or oid not in meta:
                return None
            if m.source == "dashen_adb" and raw_key not in raw_obj:
                return None
            return enrich_one(oid)

        ally_onm_ref = _onmyoji_ref(ally_mp, "ally_onmyoji")
        enemy_onm_ref = _onmyoji_ref(enemy_mp, "enemy_onmyoji")
        ally_souls_raw = raw_obj.get("ally_souls") if isinstance(raw_obj.get("ally_souls"), list) else []
        enemy_souls_raw = raw_obj.get("enemy_souls") if isinstance(raw_obj.get("enemy_souls"), list) else []

        def enrich_with_souls(ids: list[str], souls: list[Any]) -> list[dict[str, Any]]:
            out = []
            for idx_s, sid in enumerate(ids):
                item = enrich_one(sid)
                if idx_s < len(souls) and str(souls[idx_s] or "").strip():
                    item["soul"] = str(souls[idx_s]).strip()
                out.append(item)
            return out

        items.append(
            {
                "id": m.id,
                "source": m.source,
                "started_at": to_local_iso(m.started_at),
                "season": m.season,
                "server": m.server,
                "mode": m.mode,
                "rank": m.rank,
                "result": m.result,
                "duration": m.duration,
                "ban_env": m.ban_env,
                "notes": m.notes,
                "ally_label": ally_lbl,
                "enemy_label": enemy_lbl,
                "ally_onmyoji": ally_onm_ref["name"] if ally_onm_ref else "",
                "enemy_onmyoji": enemy_onm_ref["name"] if enemy_onm_ref else "",
                "ally_onmyoji_ref": ally_onm_ref,
                "enemy_onmyoji_ref": enemy_onm_ref,
                "ally_lineup": enrich_with_souls(ally_ids, ally_souls_raw),
                "enemy_lineup": enrich_with_souls(enemy_ids, enemy_souls_raw),
                "ally_bans": enrich(ally_ban_ids),
                "enemy_bans": enrich(enemy_ban_ids),
                "has_sequence": int(action_counts.get(mid, 0)) >= 6,
            }
        )

    return {
        "total": total,
        "ally_wins": wins,
        "enemy_wins": losses,
        "winrate": round(wins / (wins + losses), 4) if (wins + losses) > 0 else 0.5,
        "items": items,
    }
