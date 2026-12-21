"""Manual data importer (JSON, structured battle text, CSV) and realistic practice/demo dataset generator."""
from __future__ import annotations

import hashlib
import json
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from backend.db.models import DraftAction, Match, MatchPlayer, Shikigami
from backend.services.dashen_sync import build_shikigami_lookup, hash_player_id


def _resolve_shikigami_list(names: list[str], lookup: dict[str, str]) -> list[str]:
    resolved: list[str] = []
    for raw in names:
        key = raw.strip().lower()
        if not key:
            continue
        sid = lookup.get(key)
        if sid and sid not in resolved:
            resolved.append(sid)
    return resolved


def import_matches_json(db: Session, payload: list[dict[str, Any]], source: str = "manual_import") -> dict[str, Any]:
    """Import matches from JSON list with deduplication and alias resolution."""
    lookup = build_shikigami_lookup(db)
    valid_ids = {row[0] for row in db.query(Shikigami.id).all()}
    added = 0
    skipped = 0
    errors: list[str] = []

    for idx, item in enumerate(payload):
        try:
            ally_raw = item.get("ally_lineup") or item.get("ally") or []
            enemy_raw = item.get("enemy_lineup") or item.get("enemy") or []
            ally_ids = _resolve_shikigami_list([str(x) for x in ally_raw], lookup)
            enemy_ids = _resolve_shikigami_list([str(x) for x in enemy_raw], lookup)
            if not ally_ids or not enemy_ids:
                errors.append(f"第 {idx + 1} 条缺少有效我方或对方阵容")
                continue

            ally_ban_raw = item.get("ally_ban")
            enemy_ban_raw = item.get("enemy_ban")
            ally_ban = lookup.get(str(ally_ban_raw).strip().lower()) if ally_ban_raw else None
            enemy_ban = lookup.get(str(enemy_ban_raw).strip().lower()) if enemy_ban_raw else None

            result_raw = str(item.get("result", "unknown")).lower()
            if result_raw in ("win", "ally_win", "胜", "胜利", "1", "true"):
                result = "ally_win"
            elif result_raw in ("lose", "loss", "enemy_win", "负", "失败", "0", "false"):
                result = "enemy_win"
            else:
                result = "unknown"

            started_at_str = item.get("started_at")
            if started_at_str:
                try:
                    started_at = datetime.fromisoformat(str(started_at_str).replace("Z", "+00:00"))
                except Exception:
                    started_at = datetime.now(timezone.utc)
            else:
                started_at = datetime.now(timezone.utc)

            season = str(item.get("season", "2026-S4"))
            server = str(item.get("server", "手动导入"))
            rank = str(item.get("rank", "名士"))
            ban_parts = []
            if ally_ban:
                ban_parts.append(f"我Ban:{ally_ban}")
            if enemy_ban:
                ban_parts.append(f"敌Ban:{enemy_ban}")
            ban_env = item.get("ban_env") or (" / ".join(ban_parts) if ban_parts else "无Ban")

            match_id = str(item.get("id") or "")
            if not match_id:
                sig = hashlib.sha256(
                    f"{started_at.isoformat()}|{season}|{','.join(ally_ids)}|{','.join(enemy_ids)}|{result}|{ban_env}".encode()
                ).hexdigest()[:16]
                match_id = f"imp-{sig}"

            if db.get(Match, match_id) is not None:
                skipped += 1
                continue

            m = Match(
                id=match_id,
                source=source,
                started_at=started_at,
                season=season,
                server=server,
                mode=str(item.get("mode", "斗技")),
                rank=rank,
                result=result,
                duration=int(item.get("duration", 120)),
                ban_env=ban_env,
                notes=str(item.get("notes", "")),
                raw_json=json.dumps(item, ensure_ascii=False),
            )
            db.add(m)

            ally_onmyoji = lookup.get(str(item.get("ally_onmyoji", "晴明")).lower(), "seimei")
            enemy_onmyoji = lookup.get(str(item.get("enemy_onmyoji", "晴明")).lower(), "seimei")
            if ally_onmyoji not in valid_ids:
                ally_onmyoji = "seimei"
            if enemy_onmyoji not in valid_ids:
                enemy_onmyoji = "seimei"

            db.add(
                MatchPlayer(
                    match_id=match_id,
                    side="ally",
                    player_id_hash=hash_player_id(str(item.get("ally_player", "self"))),
                    player_label=str(item.get("ally_label", "我方")),
                    onmyoji_id=ally_onmyoji,
                    lineup_json=json.dumps(ally_ids, ensure_ascii=False),
                )
            )
            db.add(
                MatchPlayer(
                    match_id=match_id,
                    side="enemy",
                    player_id_hash=hash_player_id(str(item.get("enemy_player", "opponent"))),
                    player_label=str(item.get("enemy_label", "对方")),
                    onmyoji_id=enemy_onmyoji,
                    lineup_json=json.dumps(enemy_ids, ensure_ascii=False),
                )
            )

            # Persist explicit draft sequence if provided, otherwise derive standard alternating order
            actions_payload = item.get("draft_actions")
            if isinstance(actions_payload, list) and actions_payload:
                for step_i, act in enumerate(actions_payload):
                    sid = lookup.get(str(act.get("shikigami", act.get("shikigami_id", ""))).lower())
                    if sid and sid in valid_ids:
                        db.add(
                            DraftAction(
                                match_id=match_id,
                                step=int(act.get("step", step_i)),
                                side=str(act.get("side", "ally")),
                                action=str(act.get("action", "pick")),
                                shikigami_id=sid,
                                confidence=float(act.get("confidence", 1.0)),
                                source=source,
                            )
                        )
            elif item.get("has_draft_order", True):
                step = 0
                if ally_ban and ally_ban in valid_ids:
                    db.add(DraftAction(match_id=match_id, step=step, side="ally", action="ban", shikigami_id=ally_ban, confidence=1.0, source=source))
                    step += 1
                if enemy_ban and enemy_ban in valid_ids:
                    db.add(DraftAction(match_id=match_id, step=step, side="enemy", action="ban", shikigami_id=enemy_ban, confidence=1.0, source=source))
                    step += 1
                max_len = max(len(ally_ids), len(enemy_ids))
                for i in range(max_len):
                    if i < len(ally_ids) and ally_ids[i] in valid_ids:
                        db.add(DraftAction(match_id=match_id, step=step, side="ally", action="pick", shikigami_id=ally_ids[i], confidence=1.0, source=source))
                        step += 1
                    if i < len(enemy_ids) and enemy_ids[i] in valid_ids:
                        db.add(DraftAction(match_id=match_id, step=step, side="enemy", action="pick", shikigami_id=enemy_ids[i], confidence=1.0, source=source))
                        step += 1
            added += 1
        except Exception as exc:
            errors.append(f"第 {idx + 1} 条解析异常: {exc}")

    db.commit()
    return {"added": added, "skipped": skipped, "errors": errors}


def import_matches_text(db: Session, text: str, season: str = "2026-S4", server: str = "手动粘贴") -> dict[str, Any]:
    """Parse pasted lines like:
    `鬼吞 禅镜 须佐 言灵 阎魔 vs 空面 因幡 天照 祸津神 龙珏 胜 Ban禅镜`
    """
    records: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"\s+(?:vs|VS|对阵|对战)\s+", line, maxsplit=1)
        if len(parts) != 2:
            continue
        left_tokens = re.split(r"[,，、/\s]+", parts[0].strip())
        right_str = parts[1].strip()

        result = "unknown"
        if re.search(r"(?:^|\s)(胜利|胜|win)(?:\s|$)", right_str, re.IGNORECASE):
            result = "ally_win"
            right_str = re.sub(r"(?:^|\s)(胜利|胜|win)(?:\s|$)", " ", right_str, flags=re.IGNORECASE)
        elif re.search(r"(?:^|\s)(失败|负|lose|loss)(?:\s|$)", right_str, re.IGNORECASE):
            result = "enemy_win"
            right_str = re.sub(r"(?:^|\s)(失败|负|lose|loss)(?:\s|$)", " ", right_str, flags=re.IGNORECASE)

        ban_m = re.search(r"ban[:：\s]*([^\s,，]+)", right_str, re.IGNORECASE)
        ally_ban = ban_m.group(1) if ban_m else None
        if ban_m:
            right_str = right_str.replace(ban_m.group(0), " ")

        right_tokens = re.split(r"[,，、/\s]+", right_str.strip())
        records.append(
            {
                "ally_lineup": [t for t in left_tokens if t][:5],
                "enemy_lineup": [t for t in right_tokens if t][:5],
                "ally_ban": ally_ban,
                "result": result,
                "season": season,
                "server": server,
            }
        )

    return import_matches_json(db, records, source="manual_import")


def generate_practice_sample_matches(db: Session, count: int = 160, seed: int = 20261220) -> dict[str, Any]:
    """Generate realistic Onmyoji duel meta archetypes for offline practice & model arena verification.

    Clearly tagged with `source='seed_demo'` so users can filter or clear demo records anytime.
    """
    rng = random.Random(seed)
    archetypes = [
        # (name, core_picks, flex_picks, ban_pref, base_strength, beats_archetypes)
        (
            "中速吞禅须",
            ["sp_shuten", "sp_zen_ungaikyo", "susanoo"],
            ["kotodama", "sp_enma", "hakuzosu", "sp_satori", "taki", "sp_miketsu", "sp_senhime"],
            "sp_menreiki",
            0.54,
            {"坐地神荒", "协战离叶"},
        ),
        (
            "先手挖土照",
            ["sp_menreiki", "sp_kaguya", "amaterasu"],
            ["sp_satori", "shiranui_ryu", "asura", "izanami", "sp_enma", "sp_enmusubi"],
            "hakuzosu",
            0.53,
            {"中速吞禅须", "言灵控火"},
        ),
        (
            "坐地神荒",
            ["sp_susabi", "hakuzosu", "sp_satori"],
            ["sp_miketsu", "hiyoribo", "sp_yuki_onna", "sp_senhime", "taki", "nyunai", "sp_arakawa"],
            "susanoo",
            0.52,
            {"先手挖土照", "协战离叶"},
        ),
        (
            "协战离叶",
            ["shiranui", "sp_momiji", "shokurei"],
            ["sp_shuten", "sp_arakawa", "hakuzosu", "karasu", "sp_higanbana", "miketsu"],
            "sp_zen_ungaikyo",
            0.51,
            {"言灵控火"},
        ),
        (
            "言灵控火",
            ["kotodama", "sp_zen_ungaikyo", "sp_senhime"],
            ["sp_enma", "izanami", "sp_susabi", "sp_shishio", "shiki", "sp_kagura_b"],
            "sp_shuten",
            0.52,
            {"坐地神荒", "中速吞禅须"},
        ),
    ]

    servers = ["春之樱", "结伴同游", "桂之馥", "相伴相随", "全服斗技榜"]
    ranks = ["名士", "名士", "大名士", "八段", "九段"]
    onmyojis = ["seimei", "kagura", "yaobikuni", "yorimitsu"]

    now = datetime.now(timezone.utc)
    payload: list[dict[str, Any]] = []

    for i in range(count):
        a = rng.choice(archetypes)
        b = rng.choice(archetypes)
        ally_ban = a[3]
        enemy_ban = b[3]

        def build_team(arch, banned_set):
            team = [s for s in arch[1] if s not in banned_set]
            pool = [s for s in arch[2] if s not in banned_set and s not in team]
            rng.shuffle(pool)
            while len(team) < 5 and pool:
                team.append(pool.pop())
            return team[:5]

        banned = {ally_ban, enemy_ban}
        ally_team = build_team(a, banned)
        enemy_team = build_team(b, banned)
        if len(ally_team) < 5 or len(enemy_team) < 5:
            continue

        # Realistic matchup win probability
        p_win = 0.50 + (a[4] - b[4])
        if b[0] in a[5]:
            p_win += 0.14
        if a[0] in b[5]:
            p_win -= 0.14
        if "sp_enma" in ally_team and "sp_menreiki" in enemy_team:
            p_win += 0.08
        if "hakuzosu" in ally_team and "amaterasu" in enemy_team:
            p_win += 0.09
        if "sp_zen_ungaikyo" in ally_team and "kotodama" in enemy_team:
            p_win += 0.07
        p_win = max(0.15, min(0.85, p_win))
        result = "ally_win" if rng.random() < p_win else "enemy_win"

        # Spread across last 14 days so time-based split has past / yesterday / today buckets
        days_ago = int((count - 1 - i) / max(1, count) * 14)
        started_at = now - timedelta(days=days_ago, minutes=rng.randint(1, 700))

        payload.append(
            {
                "id": f"demo-2026s4-{i:04d}",
                "started_at": started_at.isoformat(),
                "season": "2026-S4",
                "server": rng.choice(servers),
                "rank": rng.choice(ranks),
                "result": result,
                "duration": rng.randint(55, 340),
                "ally_ban": ally_ban,
                "enemy_ban": enemy_ban,
                "ally_onmyoji": rng.choice(onmyojis),
                "enemy_onmyoji": rng.choice(onmyojis),
                "ally_lineup": ally_team,
                "enemy_lineup": enemy_team,
                "ally_label": f"示例·{a[0]}",
                "enemy_label": f"示例·{b[0]}",
                "notes": f"练习示例对局：{a[0]} vs {b[0]}",
            }
        )

    return import_matches_json(db, payload, source="seed_demo")
