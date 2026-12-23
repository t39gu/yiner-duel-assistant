"""Seed comprehensive Onmyoji PvP Shikigami catalog (with common abbreviations/aliases) and default settings."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from sqlalchemy.orm import Session

from backend.db.models import AppSetting, Shikigami, VideoReport


@lru_cache(maxsize=1)
def get_official_release_order_map() -> dict[str, int]:
    """Return mapping {shikigami_name: release_order} where higher number = newer release."""
    order_file = Path(__file__).resolve().parent / "shikigami_release_order.json"
    if not order_file.exists():
        return {}
    try:
        data = json.loads(order_file.read_text(encoding="utf-8"))
    except Exception:
        return {}
    mapping: dict[str, int] = {}
    newest_first: list[str] = data.get("newest_first") or []
    total = len(newest_first)
    for idx, nm in enumerate(newest_first):
        clean = str(nm).strip()
        if clean and clean not in mapping:
            # 1000+ range so Shikigami release order stays positive and leaves room for new releases
            mapping[clean] = (total - idx) + 100
    onmyoji_list: list[str] = data.get("onmyoji_newest_first") or []
    o_total = len(onmyoji_list)
    for idx, nm in enumerate(onmyoji_list):
        clean = str(nm).strip()
        if clean and clean not in mapping:
            mapping[clean] = o_total - idx
    aliases: dict[str, str] = data.get("name_aliases") or {}
    for alias, target in aliases.items():
        if target in mapping and alias not in mapping:
            mapping[alias] = mapping[target]
    return mapping


def apply_shikigami_release_orders(db: Session) -> int:
    """Backfill official release_order for Shikigami rows currently at 0."""
    order_map = get_official_release_order_map()
    if not order_map:
        return 0
    updated = 0
    for row in db.query(Shikigami).all():
        target = order_map.get(row.name)
        if target and row.release_order == 0:
            row.release_order = target
            updated += 1
    return updated

# Core high-frequency Onmyoji Duel (斗技) Shikigami + Onmyoji roster with real player abbreviations (简称)
SHIKIGAMI_CATALOG: list[dict] = [
    # Onmyoji (阴阳师)
    {"id": "seimei", "name": "晴明", "rarity": "ONMYOJI", "role": "阴阳师", "color_hex": "#3b82f6", "aliases": ["晴明", "阿爸", "生盾", "星灭"]},
    {"id": "kagura", "name": "神乐", "rarity": "ONMYOJI", "role": "阴阳师", "color_hex": "#ec4899", "aliases": ["神乐", "疾风", "伞"]},
    {"id": "hiromasa", "name": "源博雅", "rarity": "ONMYOJI", "role": "阴阳师", "color_hex": "#ef4444", "aliases": ["博雅", "豹子", "源博雅"]},
    {"id": "yaobikuni", "name": "八百比丘尼", "rarity": "ONMYOJI", "role": "阴阳师", "color_hex": "#a855f7", "aliases": ["八百", "比丘尼", "复活", "封印"]},
    {"id": "yorimitsu", "name": "源赖光", "rarity": "ONMYOJI", "role": "阴阳师", "color_hex": "#f59e0b", "aliases": ["赖光", "源赖光", "鬼兵部", "剑"]},
    {"id": "michinaga", "name": "藤原道长", "rarity": "ONMYOJI", "role": "阴阳师", "color_hex": "#10b981", "aliases": ["道长", "藤原道长", "藤原", "琵琶"]},

    # Top PvP SP / SSR / SR / R Shikigami
    {"id": "sp_zen_ungaikyo", "name": "禅心云外镜", "rarity": "SP", "role": "驱散/拉条", "color_hex": "#38bdf8", "aliases": ["禅镜", "白镜", "SP镜", "禅心"]},
    {"id": "sp_susabi", "name": "神启荒", "rarity": "SP", "role": "输出/反击", "color_hex": "#6366f1", "aliases": ["神荒", "SP荒", "星辰"]},
    {"id": "susanoo", "name": "须佐之男", "rarity": "SSR", "role": "单体爆发", "color_hex": "#eab308", "aliases": ["须佐", "天威", "雷神", "sz"]},
    {"id": "amaterasu", "name": "天照", "rarity": "SSR", "role": "群体爆发", "color_hex": "#f97316", "aliases": ["天照", "照姐", "tz"]},
    {"id": "sp_enma", "name": "大夜摩天阎魔", "rarity": "SP", "role": "一速控制", "color_hex": "#9333ea", "aliases": ["SP阎魔", "大阎魔", "spym"]},
    {"id": "enma", "name": "阎魔", "rarity": "SSR", "role": "一速控制", "color_hex": "#7e22ce", "aliases": ["阎魔", "老阎魔", "ym"]},
    {"id": "sp_menreiki", "name": "空相面灵气", "rarity": "SP", "role": "一速拉条", "color_hex": "#c084fc", "aliases": ["空面", "SP面", "黑面", "km"]},
    {"id": "shiranui", "name": "不知火", "rarity": "SSR", "role": "协战/结界", "color_hex": "#e11d48", "aliases": ["不知火", "离", "阿离", "bzh"]},
    {"id": "sp_shuten", "name": "鬼王酒吞童子", "rarity": "SP", "role": "推条/免控", "color_hex": "#dc2626", "aliases": ["鬼吞", "吞", "SP酒吞", "gt"]},
    {"id": "senhime", "name": "千姬", "rarity": "SSR", "role": "打火/增伤", "color_hex": "#0ea5e9", "aliases": ["千姬", "千", "锤子", "qj"]},
    {"id": "sp_senhime", "name": "鲸汐千姬", "rarity": "SP", "role": "控制/冰冻", "color_hex": "#0284c7", "aliases": ["SP千姬", "大千", "汐千", "鲸汐千姬", "spqj"]},
    {"id": "taishakuten", "name": "帝释天", "rarity": "SSR", "role": "控制/拉条", "color_hex": "#60a5fa", "aliases": ["帝释天", "帝", "阿帝", "dst"]},
    {"id": "asura", "name": "阿修罗", "rarity": "SSR", "role": "先手输出", "color_hex": "#b91c1c", "aliases": ["阿修罗", "修", "axl"]},
    {"id": "shokurei", "name": "食灵", "rarity": "SSR", "role": "协战/增伤", "color_hex": "#f59e0b", "aliases": ["食灵", "食", "饭桶", "sl"]},
    {"id": "sp_higanbana", "name": "夜溟彼岸花", "rarity": "SP", "role": "反手输出", "color_hex": "#be123c", "aliases": ["SP花", "溟花", "冥花", "sph"]},
    {"id": "sp_otakemaru", "name": "麓铭大岳丸", "rarity": "SP", "role": "收割/变身", "color_hex": "#4f46e5", "aliases": ["麓丸", "SP大岳丸", "麓", "lw"]},
    {"id": "sp_kaguya", "name": "因幡辉夜姬", "rarity": "SP", "role": "供火/爆伤", "color_hex": "#818cf8", "aliases": ["因幡", "因", "SP辉夜", "yb"]},
    {"id": "sp_oitsuki", "name": "流光追月神", "rarity": "SP", "role": "供火/拉条", "color_hex": "#38bdf8", "aliases": ["SP追月", "流光", "追月", "spzy"]},
    {"id": "sp_momiji", "name": "心狩鬼女红叶", "rarity": "SP", "role": "普攻/减疗", "color_hex": "#f43f5e", "aliases": ["SP红叶", "红叶", "叶", "sphy"]},
    {"id": "sp_yuki_onna", "name": "蝉冰雪女", "rarity": "SP", "role": "控制/复活", "color_hex": "#7dd3fc", "aliases": ["SP雪女", "蝉冰", "雪女", "spxn"]},
    {"id": "sp_arakawa", "name": "骁浪荒川之主", "rarity": "SP", "role": "冲浪/遗念", "color_hex": "#0369a1", "aliases": ["浪川", "川", "SP荒川", "lc"]},
    {"id": "sp_yamausagi", "name": "梦寻山兔", "rarity": "SP", "role": "推拉/炸弹", "color_hex": "#fb7185", "aliases": ["SP山兔", "梦兔", "大兔"]},
    {"id": "sp_orochi", "name": "神堕八岐大蛇", "rarity": "SP", "role": "群体输出", "color_hex": "#6d28d9", "aliases": ["SP蛇", "神蛇", "sp蛇", "sps"]},
    {"id": "kotodama", "name": "言灵", "rarity": "SSR", "role": "鬼火干扰", "color_hex": "#a78bfa", "aliases": ["言灵", "言", "义火", "yl"]},
    {"id": "shiki", "name": "季", "rarity": "SSR", "role": "持续输出", "color_hex": "#34d399", "aliases": ["季", "四季", "季灵"]},
    {"id": "tsukuyomi", "name": "月读", "rarity": "SSR", "role": "干扰/假人", "color_hex": "#6366f1", "aliases": ["月读", "行星", "yd"]},
    {"id": "kujaku_myoo", "name": "孔雀明王", "rarity": "SSR", "role": "控制/破防", "color_hex": "#14b8a6", "aliases": ["孔雀", "孔雀明王", "kq"]},
    {"id": "izanami", "name": "伊邪那美", "rarity": "SSR", "role": "控制/湮灭", "color_hex": "#8b5cf6", "aliases": ["那美", "伊邪那美", "美", "nm"]},
    {"id": "taki", "name": "泷", "rarity": "SSR", "role": "护盾/减伤", "color_hex": "#eab308", "aliases": ["泷", "戒备", "long"]},
    {"id": "sp_enmusubi", "name": "纺愿缘结神", "rarity": "SP", "role": "增伤/拉条", "color_hex": "#fb7185", "aliases": ["SP缘", "大缘", "缘结神", "spy"]},
    {"id": "sp_kusa", "name": "渺念萤草", "rarity": "SP", "role": "治疗/种子", "color_hex": "#4ade80", "aliases": ["SP草", "大草", "莹草", "渺念萤草"]},
    {"id": "sp_shishio", "name": "寻森小鹿男", "rarity": "SP", "role": "推条/眩晕", "color_hex": "#22c55e", "aliases": ["SP鹿", "森鹿", "小鹿", "spl"]},
    {"id": "sp_miketsu", "name": "稻荷神御馔津", "rarity": "SP", "role": "驱散/拉条", "color_hex": "#f59e0b", "aliases": ["驴妈", "SP驴", "稻荷神", "sp御"]},
    {"id": "miketsu", "name": "御馔津", "rarity": "SSR", "role": "反击/封印", "color_hex": "#fbbf24", "aliases": ["驴", "骑驴", "御馔津", "yzj"]},
    {"id": "hakuzosu", "name": "白藏主", "rarity": "SSR", "role": "坐地守护", "color_hex": "#e2e8f0", "aliases": ["小白", "白藏主", "白", "xb"]},
    {"id": "sp_hakuzosu", "name": "梦山白藏主", "rarity": "SP", "role": "守护/反制", "color_hex": "#cbd5e1", "aliases": ["SP白", "大白", "spb"]},
    {"id": "fukengaku", "name": "不见岳", "rarity": "SSR", "role": "防御/增伤", "color_hex": "#10b981", "aliases": ["不见岳", "岳", "山", "bjy"]},
    {"id": "shiranui_ryu", "name": "龙珏", "rarity": "SSR", "role": "高频爆发", "color_hex": "#06b6d4", "aliases": ["龙珏", "龙", "lj"]},
    {"id": "sp_fenghuang", "name": "封阳君", "rarity": "SSR", "role": "控制/反击", "color_hex": "#3b82f6", "aliases": ["封阳君", "封阳", "fyj"]},
    {"id": "sp_satori", "name": "祸津神", "rarity": "SSR", "role": "反伤/诅咒", "color_hex": "#ef4444", "aliases": ["祸津神", "祸", "hjs"]},
    {"id": "sp_kagura_b", "name": "鬼金羊", "rarity": "SSR", "role": "先手控制", "color_hex": "#8b5cf6", "aliases": ["鬼金羊", "羊", "gjy"]},
    {"id": "sp_momo", "name": "天剑韧心鬼切", "rarity": "SP", "role": "格挡/单体", "color_hex": "#0ea5e9", "aliases": ["奶切", "SP切", "nq"]},
    {"id": "sp_kuro", "name": "修罗鬼童丸", "rarity": "SP", "role": "失心控制", "color_hex": "#dc2626", "aliases": ["SP鬼童丸", "修罗", "spgtw"]},
    {"id": "magatsuhi", "name": "寻香行", "rarity": "SSR", "role": "间接伤害", "color_hex": "#a855f7", "aliases": ["寻香行", "寻", "xxx"]},
    {"id": "suzuhikohime", "name": "铃彦姬", "rarity": "SSR", "role": "复活/群伤", "color_hex": "#f97316", "aliases": ["铃彦姬", "铃", "lyj"]},
    {"id": "inugami_sp", "name": "遥念烟烟罗", "rarity": "SP", "role": "反手输出", "color_hex": "#ec4899", "aliases": ["SP烟烟罗", "大烟", "烟"]},
    {"id": "sp_hoshiguma", "name": "星熊童子", "rarity": "SR", "role": "混乱控制", "color_hex": "#f43f5e", "aliases": ["星熊", "熊", "xx"]},
    {"id": "hiyoribo", "name": "日和坊", "rarity": "SR", "role": "治疗/复活", "color_hex": "#facc15", "aliases": ["日和坊", "日和", "rhf"]},
    {"id": "nyunai", "name": "入内雀", "rarity": "SR", "role": "附身保命", "color_hex": "#a3e635", "aliases": ["入内雀", "雀", "rnq"]},
    {"id": "hako", "name": "匣中少女", "rarity": "SR", "role": "护盾/回梦", "color_hex": "#f472b6", "aliases": ["匣子", "匣女", "xz"]},
    {"id": "kamaitachi", "name": "镰鼬", "rarity": "SR", "role": "拉条/多动", "color_hex": "#fb923c", "aliases": ["镰鼬", "老鼠", "ly"]},
    {"id": "kanihime", "name": "孟婆", "rarity": "SR", "role": "一速沉默", "color_hex": "#2dd4bf", "aliases": ["孟婆", "婆", "mp"]},
    {"id": "sakura", "name": "一反木绵", "rarity": "SR", "role": "偷抵抗/暴击", "color_hex": "#e879f9", "aliases": ["木绵", "一反"]},
    {"id": "komatsumaru", "name": "小松丸", "rarity": "SR", "role": "变形控制", "color_hex": "#fbbf24", "aliases": ["小松丸", "松鼠", "xsw"]},
    {"id": "karasu", "name": "鸦天狗", "rarity": "R", "role": "协战/邀战", "color_hex": "#64748b", "aliases": ["鸦天狗", "乌鸦", "ytg"]},
    {"id": "shozu", "name": "椒图", "rarity": "R", "role": "分摊伤害", "color_hex": "#38bdf8", "aliases": ["椒图", "链子", "jt"]},
    {"id": "hitotsume", "name": "独眼小僧", "rarity": "R", "role": "反伤盾", "color_hex": "#94a3b8", "aliases": ["小僧", "独眼", "xz"]},
    {"id": "yasha_sp", "name": "初音未来", "rarity": "SSR", "role": "打火/增伤/拉条", "color_hex": "#14b8a6", "aliases": ["初音", "miku", "初音未来"]},
    {"id": "sp_kagura_c", "name": "平将门", "rarity": "SSR", "role": "强攻/免死", "color_hex": "#ef4444", "aliases": ["平将门", "将门", "pjm"]},
]

DEFAULT_SETTINGS: dict[str, object] = {
    "adb_port": 16384,
    "adb_capture_mode": False,
    "sync_risk_acknowledged": False,
    "sync_paused": False,
    "sync_server_name": "全服",
    "sync_top_n": 10,
    "sync_daily_limit": 300,
    "sync_delay_min": 3.0,
    "sync_delay_max": 5.0,
    "sync_schedule_time": "23:30",
    "recognition_interval_ms": 500,
    "gpu_acceleration": True,
    "practice_mode": False,
    "ollama_base_url": "http://127.0.0.1:11434",
    "ollama_primary_model": "qwen3.6:35b-a3b",
    "ollama_fast_model": "qwen3:8b",
    "ollama_embed_model": "bge-m3",
    "ollama_auto_explain": False,
    "current_season": "2026-S4",
    "update_github_repo": "t39gu/yiner-duel-assistant",
    "update_manifest_url": "",
    "update_mirror_prefix": "https://ghfast.top/",
    "roi_preset": {
        "ally_ban": [0.0490, 0.5380, 0.0460, 0.0840],
        "enemy_ban": [0.9050, 0.5380, 0.0460, 0.0840],
        "ally_slots": [
            [0.3004, 0.0174, 0.0531, 0.0944],
            [0.2445, 0.0174, 0.0531, 0.0944],
            [0.1887, 0.0174, 0.0531, 0.0944],
            [0.1324, 0.0174, 0.0531, 0.0944],
            [0.0766, 0.0174, 0.0531, 0.0944],
            [0.3860, 0.0140, 0.0600, 0.1050],
        ],
        "enemy_slots": [
            [0.6484, 0.0174, 0.0531, 0.0944],
            [0.7043, 0.0174, 0.0531, 0.0944],
            [0.7602, 0.0174, 0.0531, 0.0944],
            [0.8160, 0.0174, 0.0531, 0.0944],
            [0.8719, 0.0174, 0.0531, 0.0944],
            [0.5580, 0.0140, 0.0550, 0.1000],
        ],
    },
}

DEFAULT_VIDEOS: list[dict] = [
    {
        "id": "vid-demo-01",
        "title": "名士以上 Ban 禅镜内战思路：鬼吞+须佐+言灵反打节奏教学",
        "url": "https://www.bilibili.com/search?keyword=%E9%98%B4%E9%98%B3%E5%B8%88%E6%96%97%E6%8A%80%E7%A6%85%E9%95%9C",
        "platform": "B站",
        "author": "斗技复盘整理",
        "season": "2026-S4",
        "rank_tier": "名士以上",
        "tags": ["Ban禅", "中速反打", "翻牌教学"],
        "shikigami_ids": ["sp_shuten", "susanoo", "kotodama", "sp_zen_ungaikyo"],
        "notes": "重点看 3-5 手变阵：对面亮空面时四手补阎魔或白藏主。",
    },
    {
        "id": "vid-demo-02",
        "title": "先手挖土与冲浪变阵：祸津神 + 天照 + 因幡辉夜姬 实战拆解",
        "url": "https://www.bilibili.com/search?keyword=%E9%98%B4%E9%98%B3%E5%B8%88%E6%96%97%E6%8A%80%E7%A5%B8%E6%B4%A5%E7%A5%9E",
        "platform": "B站",
        "author": "先手攻略组",
        "season": "2026-S4",
        "rank_tier": "大名士",
        "tags": ["先手", "挖土", "祸津神"],
        "shikigami_ids": ["sp_satori", "amaterasu", "sp_kaguya", "sp_menreiki"],
        "notes": "注意四五手防 SP 阎魔压速，御魂速度档位要求较高。",
    },
]


def seed_initial_data(db: Session) -> None:
    """Idempotently populate Shikigami catalog, default settings, and starter video entries."""
    existing_ids = {row[0] for row in db.query(Shikigami.id).all()}
    order_map = get_official_release_order_map()
    for item in SHIKIGAMI_CATALOG:
        if item["id"] not in existing_ids:
            db.add(
                Shikigami(
                    id=item["id"],
                    name=item["name"],
                    rarity=item["rarity"],
                    role=item["role"],
                    color_hex=item["color_hex"],
                    aliases_json=json.dumps(item["aliases"], ensure_ascii=False),
                    icon_path="",
                    in_pool=1,
                    release_order=order_map.get(item["name"], 0),
                )
            )
    db.flush()
    apply_shikigami_release_orders(db)

    existing_keys = {row[0] for row in db.query(AppSetting.key).all()}
    for k, v in DEFAULT_SETTINGS.items():
        if k not in existing_keys:
            db.add(AppSetting(key=k, value_json=json.dumps(v, ensure_ascii=False)))

    if db.query(VideoReport).count() == 0:
        for v in DEFAULT_VIDEOS:
            db.add(
                VideoReport(
                    id=v["id"],
                    title=v["title"],
                    url=v["url"],
                    platform=v["platform"],
                    author=v["author"],
                    season=v["season"],
                    rank_tier=v["rank_tier"],
                    tags_json=json.dumps(v["tags"], ensure_ascii=False),
                    shikigami_ids_json=json.dumps(v["shikigami_ids"], ensure_ascii=False),
                    notes=v["notes"],
                )
            )

    db.commit()
