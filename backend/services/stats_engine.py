"""Statistics aggregation (`stats_daily`), Draft Map tree (`对局导图`), and Battle Search (`战报搜索`)."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from typing import Any, Optional

from sqlalchemy.orm import Session, joinedload

from backend.config import ICONS_DIR
from backend.db.models import DraftAction, Match, MatchPlayer, Shikigami, StatsDaily, to_local_iso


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
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Multi-condition battle search for `战报搜索` and `对局历史`."""
    q = (
        db.query(Match)
        .options(joinedload(Match.players), joinedload(Match.draft_actions))
        .order_by(Match.started_at.desc())
    )
    if ban_query:
        q = q.filter(Match.ban_env.contains(ban_query))
    rank_filter = rank if (rank and rank != "全部") else None
    if server and server != "全部":
        q = q.filter(Match.server == server)
    if result and result != "全部":
        q = q.filter(Match.result == result)
    if source and source != "全部":
        q = q.filter(Match.source == source)

    all_matches = q.all()
    if rank_filter:
        import re as _re

        def _stars_of(rk: str) -> Optional[int]:
            m_st = _re.search(r"(\d+)\s*[星★]", rk or "")
            if m_st:
                return int(m_st.group(1))
            if rk == "大名士":
                return 100
            return None

        if rank_filter == "100星+":
            all_matches = [m for m in all_matches if (_stars_of(m.rank) or 0) >= 100]
        elif rank_filter == "50星+":
            all_matches = [m for m in all_matches if (_stars_of(m.rank) or 0) >= 50]
        elif rank_filter == "名士+":
            all_matches = [m for m in all_matches if (_stars_of(m.rank) or 0) >= 1 or m.rank in ("名士", "大名士")]
        else:
            all_matches = [m for m in all_matches if m.rank == rank_filter]
    meta = {s.id: s for s in db.query(Shikigami).all()}

    ally_req = set(ally_contains or [])
    enemy_req = set(enemy_contains or [])

    filtered: list[dict[str, Any]] = []
    for m in all_matches:
        ally_mp = next((p for p in m.players if p.side == "ally"), None)
        enemy_mp = next((p for p in m.players if p.side == "enemy"), None)
        ally_ids = json.loads(ally_mp.lineup_json) if ally_mp else []
        enemy_ids = json.loads(enemy_mp.lineup_json) if enemy_mp else []

        if ally_req and not ally_req.issubset(set(ally_ids)):
            continue
        if enemy_req and not enemy_req.issubset(set(enemy_ids)):
            continue

        def enrich_one(sid: str) -> dict[str, Any]:
            return {
                "id": sid,
                "name": meta[sid].name if sid in meta else sid,
                "rarity": meta[sid].rarity if sid in meta else "",
                "color_hex": meta[sid].color_hex if sid in meta else "#64748b",
                "has_icon_template": (ICONS_DIR / f"{sid}.png").exists(),
            }

        def enrich(ids: list[str]) -> list[dict[str, Any]]:
            return [enrich_one(sid) for sid in ids]

        ally_ban_ids: list[str] = []
        enemy_ban_ids: list[str] = []
        for act in m.draft_actions:
            if act.action == "ban":
                if act.side == "ally" and act.shikigami_id not in ally_ban_ids:
                    ally_ban_ids.append(act.shikigami_id)
                elif act.side == "enemy" and act.shikigami_id not in enemy_ban_ids:
                    enemy_ban_ids.append(act.shikigami_id)

        # Fallback: parse ban_env string ("我Ban:sp_menreiki / 敌Ban:hakuzosu") if draft_actions absent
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

        # Only expose authentic Onmyoji avatar ref (avoid showing fake '晴明' on legacy pre-Onmyoji Dashen imports)
        raw_obj: dict[str, Any] = {}
        if m.raw_json:
            try:
                raw_obj = json.loads(m.raw_json)
            except Exception:
                raw_obj = {}

        def _onmyoji_ref(mp: Optional[MatchPlayer], raw_key: str) -> Optional[dict[str, Any]]:
            oid = (mp.onmyoji_id or "").strip() if mp else ""
            if not oid or oid not in meta:
                return None
            if m.source == "dashen_adb" and raw_key not in raw_obj:
                # Legacy Dashen record before Onmyoji scraping was added
                return None
            return enrich_one(oid)

        ally_onm_ref = _onmyoji_ref(ally_mp, "ally_onmyoji")
        enemy_onm_ref = _onmyoji_ref(enemy_mp, "enemy_onmyoji")

        filtered.append(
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
                "ally_label": ally_mp.player_label if ally_mp else "我方",
                "enemy_label": enemy_mp.player_label if enemy_mp else "对方",
                "ally_onmyoji": ally_onm_ref["name"] if ally_onm_ref else "",
                "enemy_onmyoji": enemy_onm_ref["name"] if enemy_onm_ref else "",
                "ally_onmyoji_ref": ally_onm_ref,
                "enemy_onmyoji_ref": enemy_onm_ref,
                "ally_lineup": enrich(ally_ids),
                "enemy_lineup": enrich(enemy_ids),
                "ally_bans": enrich(ally_ban_ids),
                "enemy_bans": enrich(enemy_ban_ids),
                "has_sequence": len(m.draft_actions) >= 6,
            }
        )

    total = len(filtered)
    wins = sum(1 for x in filtered if x["result"] == "ally_win")
    losses = sum(1 for x in filtered if x["result"] == "enemy_win")
    return {
        "total": total,
        "ally_wins": wins,
        "enemy_wins": losses,
        "winrate": round(wins / (wins + losses), 4) if (wins + losses) > 0 else 0.5,
        "items": filtered[offset : offset + limit],
    }
