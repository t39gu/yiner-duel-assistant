"""Local Ollama explanation layer (PLAN-v0.4 §5).

- Connects only to local 127.0.0.1:11434
- Primary: qwen3.6:35b-a3b, Fast: qwen3:8b, Embed: bge-m3
- Strictly explains/reviews quantitative numbers produced by SQL/local model; never fabricates winrates
- Fails gracefully if Ollama is offline so core recommendations are never impacted
"""
from __future__ import annotations

from typing import Any, Optional
try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]
from sqlalchemy.orm import Session

from backend.services.settings_service import get_all_settings


async def check_ollama_status(db: Session) -> dict[str, Any]:
    cfg = get_all_settings(db)
    base_url = str(cfg.get("ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
    primary = str(cfg.get("ollama_primary_model", "qwen3.6:35b-a3b"))
    fast = str(cfg.get("ollama_fast_model", "qwen3:8b"))
    embed = str(cfg.get("ollama_embed_model", "bge-m3"))

    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{base_url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            installed = [m.get("name", "") for m in data.get("models", [])]
            return {
                "online": True,
                "base_url": base_url,
                "installed_models": installed,
                "primary_ready": any(primary in m for m in installed),
                "fast_ready": any(fast in m for m in installed),
                "embed_ready": any(embed in m for m in installed),
                "primary_model": primary,
                "fast_model": fast,
                "embed_model": embed,
            }
    except Exception as exc:
        return {
            "online": False,
            "base_url": base_url,
            "installed_models": [],
            "primary_ready": False,
            "fast_ready": False,
            "embed_ready": False,
            "primary_model": primary,
            "fast_model": fast,
            "embed_model": embed,
            "error": str(exc),
        }


async def explain_recommendation(
    db: Session,
    recommendation: dict[str, Any],
    ally_names: list[str],
    enemy_names: list[str],
    ally_ban_name: str = "",
    enemy_ban_name: str = "",
    use_fast_model: bool = True,
    custom_question: Optional[str] = None,
) -> dict[str, Any]:
    """Ask local Ollama to explain the recommendation citing ONLY the provided model/SQL stats."""
    cfg = get_all_settings(db)
    base_url = str(cfg.get("ollama_base_url", "http://127.0.0.1:11434")).rstrip("/")
    model_name = str(
        cfg.get("ollama_fast_model", "qwen3:8b")
        if use_fast_model
        else cfg.get("ollama_primary_model", "qwen3.6:35b-a3b")
    )

    wr = recommendation.get("winrate", {})
    meta = recommendation.get("meta", {})
    ally_top = recommendation.get("ally_next_picks", [])[:3]
    enemy_top = recommendation.get("enemy_next_picks", [])[:3]

    top_ally_lines = "\n".join(
        f"- {x['name']}（{x['role']}）：模型预估胜率 {x['predicted_winrate']*100:.1f}%（{x['winrate_delta']*100:+.1f}%），样本 n={x['sample_count']}，同队配合={x['synergy_count']}，{x['reason']}"
        for x in ally_top
    )
    top_enemy_lines = "\n".join(
        f"- {x['name']}（{x['role']}）：预测概率 {x.get('probability', 0)*100:.1f}%，样本 n={x['sample_count']}，{x['reason']}"
        for x in enemy_top
    )

    prompt = f"""你是《阴阳师》斗技翻牌复盘助手。请**严格依据下方本地统计与预测模型给出的数据**，用简洁清晰的中文输出 3–5 条要点解释（不要编造任何未给出的胜率数字，每条引用数据出处或样本量）：

【当前对局】
- 我方已选：{', '.join(ally_names) if ally_names else '暂无'}（我方 Ban：{ally_ban_name or '无'}）
- 对方已选：{', '.join(enemy_names) if enemy_names else '暂无'}（对方 Ban：{enemy_ban_name or '无'}）
- 模型预估胜率：{wr.get('point', 0.5)*100:.1f}%（95%区间 {wr.get('low', 0)*100:.1f}% ~ {wr.get('high', 1)*100:.1f}%）
- 数据出处：模型版本 `{meta.get('model_version_id')}`（{meta.get('model_type')}），独立胜负样本 N_val={meta.get('sample_count_val', 0)}，序列样本 N_seq={meta.get('sample_count_seq', 0)}

【我方推荐下一手 Top-3】
{top_ally_lines or '暂无'}

【对方可能下一手 Top-3】
{top_enemy_lines or '暂无'}

{f'【用户追加提问】{custom_question}' if custom_question else '请说明：1) 为什么优先选 Top-1/Top-2；2) 需要防备对手哪种续手；3) 若样本量偏低请提醒谨慎参考。'}
"""

    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                f"{base_url}/api/generate",
                json={
                    "model": model_name,
                    "prompt": prompt,
                    "stream": False,
                    "think": False,
                    "options": {"temperature": 0.3, "num_predict": 420},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            text = (data.get("response") or "").strip()
            return {
                "ok": True,
                "model": model_name,
                "explanation": text,
                "citations": {
                    "model_version_id": meta.get("model_version_id"),
                    "model_type": meta.get("model_type"),
                    "n_val": meta.get("sample_count_val", 0),
                    "n_seq": meta.get("sample_count_seq", 0),
                    "data_updated_at": meta.get("data_updated_at"),
                },
            }
    except Exception as exc:
        # PLAN v0.4 §7 P5: LLM 挂了不影响推荐
        return {
            "ok": False,
            "model": model_name,
            "explanation": "",
            "error": f"本地 Ollama 暂不可用或超时（不影响模型推荐结果）：{exc}",
            "citations": {
                "model_version_id": meta.get("model_version_id"),
                "n_val": meta.get("sample_count_val", 0),
            },
        }
