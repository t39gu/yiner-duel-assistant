"""Cross-Platform Release Bundle Exporter & Safe-Merge Client Updater (Plan A: GitHub Releases).

Admin workflow (macOS):
  - `export_release_bundle(db, github_repo=...)` builds a compact portable `.zip` + `manifest.json` in `data/releases/`
    containing:
      1) Pickle-free cross-platform Champion model (`model/*.json`, `*.npz`, `*.txt`)
      2) All NetEase Dashen matches (`dashen_matches.json.gz`)
      3) Top-10 Hot Duel Lineups (`hot_lineups.json`)
      4) Shikigami catalog & avatar PNGs (`shikigami_catalog.json` + `icons/*.png`)

Client workflow (Windows / macOS):
  - `check_remote_update(db)` fetches `manifest.json` from GitHub Releases (with mainland-China mirror fallback)
  - `apply_remote_update(db)` or `apply_bundle_zip_bytes(db, raw_bytes)` verifies SHA-256 and **safely merges**:
      * Updates Champion model, `dashen_adb` matches, `hot_lineup`, and Shikigami catalog/icons
      * **100% preserves** local `live_screen` personal duel history, `app_setting`, and `data/icons_skins/`
      * Hot-reloads caches immediately with zero app restart!
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import joblib
from sqlalchemy.orm import Session, joinedload

from backend.config import ICONS_DIR, MODELS_DIR, RELEASES_DIR
from backend.db.models import (
    DraftAction,
    HotLineup,
    Match,
    MatchPlayer,
    ModelVersion,
    Shikigami,
    local_now,
    to_local_iso,
)
from backend.services.model_arena import (
    _load_champion,
    export_bundle_portable,
    import_bundle_portable,
    invalidate_recommendation_caches,
    warmup_recommendation_caches,
)
from backend.services.settings_service import get_setting, set_setting
from backend.services.stats_engine import recompute_stats_daily

DEFAULT_MIRROR_PREFIXES = (
    "https://ghfast.top/",
    "https://gh-proxy.com/",
)


def _normalize_repo(repo: str) -> str:
    clean = (repo or "").strip()
    clean = clean.removeprefix("https://github.com/").removeprefix("http://github.com/").strip("/")
    if clean.endswith(".git"):
        clean = clean[:-4]
    return clean


def _build_candidate_urls(url: str, mirror_prefix: str = "") -> list[str]:
    """Return ordered list of URLs to try (custom mirror -> direct -> fallback China mirrors for GitHub URLs)."""
    u = (url or "").strip()
    if not u:
        return []
    urls: list[str] = []
    mp = (mirror_prefix or "").strip()
    is_gh = u.startswith("https://github.com/") or u.startswith("https://objects.githubusercontent.com/")
    if is_gh and mp:
        prefix = mp if mp.endswith("/") else (mp + "/")
        urls.append(prefix + u)
    urls.append(u)
    if is_gh:
        for fallback_p in DEFAULT_MIRROR_PREFIXES:
            cand = fallback_p + u
            if cand not in urls:
                urls.append(cand)
    return urls


def _fetch_bytes_with_fallback(urls: list[str], timeout: float = 25.0) -> tuple[bytes, str]:
    last_err = "未提供有效的下载地址"
    for u in urls:
        try:
            req = urllib.request.Request(
                u,
                headers={"User-Agent": "Yiner-Duel-Assistant-Updater/0.4"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return resp.read(), u
                last_err = f"HTTP {resp.status} ({u})"
        except Exception as exc:
            last_err = f"{exc} ({u})"
    raise RuntimeError(f"下载失败：{last_err}")


def resolve_manifest_url(db: Session, override_url: Optional[str] = None) -> tuple[str, str]:
    """Resolve (manifest_url, mirror_prefix) from explicit override or saved settings."""
    mirror_prefix = str(get_setting(db, "update_mirror_prefix", "https://ghfast.top/") or "").strip()
    if override_url and override_url.strip():
        return override_url.strip(), mirror_prefix
    explicit = str(get_setting(db, "update_manifest_url", "") or "").strip()
    if explicit:
        return explicit, mirror_prefix
    repo = _normalize_repo(str(get_setting(db, "update_github_repo", "") or ""))
    if repo:
        return f"https://github.com/{repo}/releases/latest/download/manifest.json", mirror_prefix
    return "", mirror_prefix


def export_release_bundle(
    db: Session,
    github_repo: Optional[str] = None,
    include_icons: bool = True,
    release_notes: str = "",
    release_tag: Optional[str] = None,
) -> dict[str, Any]:
    """Export a portable cross-platform release `.zip` + `manifest.json` into `data/releases/`."""
    RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    now = local_now()
    version = f"data-{now.strftime('%Y%m%d-%H%M%S')}"
    tag_for_url = (release_tag or "").strip() or version
    repo = _normalize_repo(github_repo or str(get_setting(db, "update_github_repo", "") or ""))
    if github_repo is not None:
        set_setting(db, "update_github_repo", repo)

    champ, bundle = _load_champion(db)

    # 1. Serialize Shikigami catalog
    sh_rows = db.query(Shikigami).all()
    catalog_data = [
        {
            "id": r.id,
            "name": r.name,
            "rarity": r.rarity,
            "aliases_json": r.aliases_json,
            "role": r.role,
            "color_hex": r.color_hex,
            "release_order": int(r.release_order or 0),
        }
        for r in sh_rows
    ]

    # 2. Serialize all NetEase Dashen matches (strictly excluding personal `live_screen` records!)
    dashen_matches = (
        db.query(Match)
        .options(joinedload(Match.players), joinedload(Match.draft_actions))
        .filter(Match.source == "dashen_adb")
        .order_by(Match.started_at.desc())
        .all()
    )
    matches_payload: list[dict[str, Any]] = []
    for m in dashen_matches:
        matches_payload.append(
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
                "raw_json": m.raw_json,
                "players": [
                    {
                        "side": p.side,
                        "player_id_hash": p.player_id_hash,
                        "player_label": p.player_label,
                        "onmyoji_id": p.onmyoji_id,
                        "lineup_json": p.lineup_json,
                    }
                    for p in m.players
                ],
                "draft_actions": [
                    {
                        "step": a.step,
                        "side": a.side,
                        "action": a.action,
                        "shikigami_id": a.shikigami_id,
                        "confidence": a.confidence,
                        "source": a.source,
                    }
                    for a in m.draft_actions
                ],
            }
        )

    # 3. Serialize Top-10 Hot Lineups
    hot_rows = db.query(HotLineup).order_by(HotLineup.sort_mode.asc(), HotLineup.rank.asc()).all()
    hot_payload = [
        {
            "id": h.id,
            "rank": h.rank,
            "sort_mode": h.sort_mode,
            "onmyoji_id": h.onmyoji_id,
            "lineup_json": h.lineup_json,
            "winrate": h.winrate,
            "pickrate": h.pickrate,
            "updated_at": to_local_iso(h.updated_at),
        }
        for h in hot_rows
    ]

    # 4. Pack everything into bundle zip
    bundle_filename = f"bundle-{version}.zip"
    bundle_path = RELEASES_DIR / bundle_filename

    model_info: Optional[dict[str, Any]] = None
    portable_model_files: dict[str, bytes] = {}
    if champ is not None and bundle is not None:
        portable_model_files = export_bundle_portable(bundle)
        model_info = {
            "id": champ.id,
            "window": champ.window,
            "model_type": champ.model_type,
            "n_val": champ.n_val,
            "n_seq": champ.n_seq,
            "trained_at": to_local_iso(champ.trained_at),
            "metrics_json": champ.metrics_json,
        }

    bundle_meta = {
        "schema_version": 1,
        "version": version,
        "released_at": now.isoformat(),
        "release_notes": release_notes or f"更新至 {len(matches_payload)} 场网易大神战报与最新线上模型",
        "match_count": len(matches_payload),
        "hot_lineup_count": len(hot_payload),
        "shikigami_count": len(catalog_data),
        "model": model_info,
    }

    icons_packed = 0
    with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("bundle_meta.json", json.dumps(bundle_meta, ensure_ascii=False, indent=2))
        zf.writestr("shikigami_catalog.json", json.dumps(catalog_data, ensure_ascii=False))
        zf.writestr("hot_lineups.json", json.dumps(hot_payload, ensure_ascii=False))
        zf.writestr(
            "dashen_matches.json.gz",
            gzip.compress(json.dumps(matches_payload, ensure_ascii=False).encode("utf-8"), compresslevel=6),
        )
        for fname, raw in portable_model_files.items():
            zf.writestr(f"model/{fname}", raw)
        if include_icons and ICONS_DIR.exists():
            for p in sorted(ICONS_DIR.glob("*.png")):
                if p.stem.startswith("_"):
                    continue
                zf.write(p, arcname=f"icons/{p.name}")
                icons_packed += 1

    raw_zip = bundle_path.read_bytes()
    sha256_hex = hashlib.sha256(raw_zip).hexdigest()
    size_bytes = len(raw_zip)

    download_url = (
        f"https://github.com/{repo}/releases/download/{tag_for_url}/{bundle_filename}"
        if repo
        else bundle_filename
    )
    manifest = {
        "schema_version": 1,
        "version": version,
        "released_at": now.isoformat(),
        "release_notes": bundle_meta["release_notes"],
        "bundle_filename": bundle_filename,
        "bundle_url": download_url,
        "sha256": sha256_hex,
        "size_bytes": size_bytes,
        "match_count": len(matches_payload),
        "hot_lineup_count": len(hot_payload),
        "shikigami_count": len(catalog_data),
        "icons_count": icons_packed,
        "model_version_id": champ.id if champ else None,
        "model_type": champ.model_type if champ else None,
        "model_n_val": champ.n_val if champ else 0,
    }
    manifest_path = RELEASES_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    gh_command = (
        f'gh release create {version} "{bundle_path}" "{manifest_path}" '
        f'--repo {repo} --title "银耳斗技小助手数据包 {version}" --notes "{bundle_meta["release_notes"]}"'
        if repo
        else f'gh release create {version} "{bundle_path}" "{manifest_path}" --title "银耳斗技小助手数据包 {version}"'
    )

    return {
        "ok": True,
        "version": version,
        "bundle_path": str(bundle_path),
        "manifest_path": str(manifest_path),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "sha256": sha256_hex,
        "match_count": len(matches_payload),
        "hot_lineup_count": len(hot_payload),
        "icons_count": icons_packed,
        "model_version_id": champ.id if champ else None,
        "model_type": champ.model_type if champ else None,
        "gh_command": gh_command,
        "manifest": manifest,
    }


def get_local_update_status(db: Session) -> dict[str, Any]:
    """Return local applied bundle version, current champion summary, and configured update URL."""
    champ, _ = _load_champion(db)
    manifest_url, mirror_prefix = resolve_manifest_url(db)
    applied_ver = get_setting(db, "applied_bundle_version", None)
    applied_at = get_setting(db, "applied_bundle_at", None)
    dashen_cnt = db.query(Match).filter(Match.source == "dashen_adb").count()
    hot_cnt = db.query(HotLineup).count()
    return {
        "applied_version": applied_ver,
        "applied_at": applied_at,
        "github_repo": str(get_setting(db, "update_github_repo", "") or ""),
        "manifest_url": manifest_url,
        "mirror_prefix": mirror_prefix,
        "local_dashen_matches": dashen_cnt,
        "local_hot_lineups": hot_cnt,
        "local_model_version": champ.id if champ else None,
        "local_model_type": champ.model_type if champ else None,
    }


def check_remote_update(db: Session, manifest_url_override: Optional[str] = None) -> dict[str, Any]:
    """Fetch remote `manifest.json` from GitHub Releases (with mirror fallback) and compare against local version."""
    local_info = get_local_update_status(db)
    manifest_url, mirror_prefix = resolve_manifest_url(db, manifest_url_override)
    if not manifest_url:
        return {
            "ok": False,
            "has_update": False,
            "error": "尚未配置更新源（请在下方填写 GitHub 仓库如 owner/repo 或 manifest.json 地址，或直接导入本地 .zip 更新包）。",
            "local": local_info,
        }
    try:
        raw, used_url = _fetch_bytes_with_fallback(_build_candidate_urls(manifest_url, mirror_prefix), timeout=15.0)
        manifest = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        return {
            "ok": False,
            "has_update": False,
            "error": str(exc),
            "local": local_info,
        }

    remote_ver = str(manifest.get("version") or "")
    local_ver = str(local_info.get("applied_version") or "")
    has_update = bool(remote_ver and remote_ver != local_ver)
    return {
        "ok": True,
        "has_update": has_update,
        "used_url": used_url,
        "remote": manifest,
        "local": local_info,
    }


def apply_bundle_zip_bytes(
    db: Session,
    raw_zip: bytes,
    expected_sha256: Optional[str] = None,
) -> dict[str, Any]:
    """Safely merge a portable release bundle `.zip` into local SQLite, models, and icons.

    Strictly preserves local `live_screen` personal duel history, `app_setting`, and `data/icons_skins/`.
    """
    actual_sha = hashlib.sha256(raw_zip).hexdigest()
    if expected_sha256 and actual_sha.lower() != expected_sha256.strip().lower():
        raise ValueError(f"更新包校验失败（SHA-256 不匹配：期望 {expected_sha256[:12]}，实际 {actual_sha[:12]}）")

    added_sh = 0
    updated_icons = 0
    added_matches = 0
    hot_lineups_saved = 0
    installed_model_id: Optional[str] = None
    installed_model_type: Optional[str] = None

    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        names = set(zf.namelist())
        if "bundle_meta.json" not in names:
            raise ValueError("无效的更新包：缺少 bundle_meta.json")
        meta = json.loads(zf.read("bundle_meta.json").decode("utf-8"))
        version = str(meta.get("version") or f"bundle-{local_now().strftime('%Y%m%d-%H%M%S')}")

        # 1. Merge Shikigami catalog (preserve user's in_pool flag!)
        if "shikigami_catalog.json" in names:
            cat_rows = json.loads(zf.read("shikigami_catalog.json").decode("utf-8"))
            existing_by_id = {r.id: r for r in db.query(Shikigami).all()}
            existing_names = {r.name for r in existing_by_id.values()}
            for item in cat_rows:
                sid = str(item["id"])
                nm = str(item["name"])
                if sid in existing_by_id:
                    row = existing_by_id[sid]
                    row.rarity = str(item.get("rarity") or row.rarity)
                    row.role = str(item.get("role") or row.role)
                    row.color_hex = str(item.get("color_hex") or row.color_hex)
                    if item.get("release_order"):
                        row.release_order = int(item["release_order"])
                elif nm not in existing_names:
                    db.add(
                        Shikigami(
                            id=sid,
                            name=nm,
                            rarity=str(item.get("rarity") or "SSR"),
                            aliases_json=str(item.get("aliases_json") or "[]"),
                            role=str(item.get("role") or "斗技式神"),
                            color_hex=str(item.get("color_hex") or "#6366f1"),
                            in_pool=1,
                            release_order=int(item.get("release_order") or 0),
                        )
                    )
                    existing_names.add(nm)
                    added_sh += 1
            db.flush()

        # 2. Extract missing/updated Shikigami icons into data/icons/ (never touches icons_skins/)
        ICONS_DIR.mkdir(parents=True, exist_ok=True)
        for zname in names:
            if zname.startswith("icons/") and zname.endswith(".png"):
                fname = Path(zname).name
                if not fname or fname.startswith("_") or "/" in fname or "\\" in fname:
                    continue
                target_icon = ICONS_DIR / fname
                if not target_icon.exists():
                    target_icon.write_bytes(zf.read(zname))
                    updated_icons += 1

        # 3. Safe-merge NetEase Dashen matches ONLY (NEVER touches `live_screen` personal matches!)
        valid_ids = {r[0] for r in db.query(Shikigami.id).all()}
        if "dashen_matches.json.gz" in names:
            raw_gz = gzip.decompress(zf.read("dashen_matches.json.gz"))
            m_list = json.loads(raw_gz.decode("utf-8"))
            existing_mids = {r[0] for r in db.query(Match.id).all()}
            for m_obj in m_list:
                mid = str(m_obj.get("id") or "")
                if not mid or mid in existing_mids or m_obj.get("source") != "dashen_adb":
                    continue
                try:
                    started_at = datetime.fromisoformat(str(m_obj["started_at"])) if m_obj.get("started_at") else local_now()
                except Exception:
                    started_at = local_now()
                db.add(
                    Match(
                        id=mid,
                        source="dashen_adb",
                        started_at=started_at,
                        season=str(m_obj.get("season") or "2026-S4"),
                        server=str(m_obj.get("server") or "全服"),
                        mode=str(m_obj.get("mode") or "斗技"),
                        rank=str(m_obj.get("rank") or "名士"),
                        result=str(m_obj.get("result") or "unknown"),
                        duration=int(m_obj.get("duration") or 120),
                        ban_env=str(m_obj.get("ban_env") or "无Ban"),
                        notes=str(m_obj.get("notes") or ""),
                        raw_json=str(m_obj.get("raw_json") or "{}"),
                    )
                )
                for p in m_obj.get("players") or []:
                    db.add(
                        MatchPlayer(
                            match_id=mid,
                            side=str(p["side"]),
                            player_id_hash=str(p.get("player_id_hash") or ""),
                            player_label=str(p.get("player_label") or ""),
                            onmyoji_id=str(p.get("onmyoji_id") or ""),
                            lineup_json=str(p.get("lineup_json") or "[]"),
                        )
                    )
                for act in m_obj.get("draft_actions") or []:
                    if str(act.get("shikigami_id")) in valid_ids:
                        db.add(
                            DraftAction(
                                match_id=mid,
                                step=int(act.get("step", 0)),
                                side=str(act.get("side", "ally")),
                                action=str(act.get("action", "pick")),
                                shikigami_id=str(act["shikigami_id"]),
                                confidence=float(act.get("confidence", 0.9)),
                                source=str(act.get("source", "dashen_adb")),
                            )
                        )
                existing_mids.add(mid)
                added_matches += 1

        # 4. Replace Hot Duel Lineups (Top-10)
        if "hot_lineups.json" in names:
            h_list = json.loads(zf.read("hot_lineups.json").decode("utf-8"))
            if h_list:
                db.query(HotLineup).delete(synchronize_session=False)
                for h_obj in h_list:
                    try:
                        u_at = datetime.fromisoformat(str(h_obj["updated_at"])) if h_obj.get("updated_at") else local_now()
                    except Exception:
                        u_at = local_now()
                    db.add(
                        HotLineup(
                            id=str(h_obj["id"]),
                            rank=int(h_obj["rank"]),
                            sort_mode=str(h_obj.get("sort_mode") or "winrate"),
                            onmyoji_id=str(h_obj.get("onmyoji_id") or "seimei"),
                            lineup_json=str(h_obj.get("lineup_json") or "[]"),
                            winrate=float(h_obj.get("winrate", 0.0)),
                            pickrate=float(h_obj.get("pickrate", 0.0)),
                            updated_at=u_at,
                        )
                    )
                    hot_lineups_saved += 1

        # 5. Reconstruct portable Champion model (pickle-free -> local joblib) and promote as Champion
        model_meta = meta.get("model")
        model_files = {
            zname[len("model/") :]: zf.read(zname)
            for zname in names
            if zname.startswith("model/") and len(zname) > len("model/")
        }
        if model_meta and "model_meta.json" in model_files:
            reconstructed = import_bundle_portable(model_files)
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            mv_id = str(model_meta["id"])
            art_path = MODELS_DIR / f"{mv_id}.joblib"
            joblib.dump(reconstructed, art_path)

            for old_c in db.query(ModelVersion).filter(ModelVersion.status == "champion", ModelVersion.id != mv_id).all():
                old_c.status = "retired"

            existing_mv = db.get(ModelVersion, mv_id)
            try:
                tr_at = datetime.fromisoformat(str(model_meta["trained_at"])) if model_meta.get("trained_at") else local_now()
            except Exception:
                tr_at = local_now()
            if existing_mv is None:
                db.add(
                    ModelVersion(
                        id=mv_id,
                        trained_at=tr_at,
                        window=str(model_meta.get("window") or "2026-S4"),
                        model_type=str(model_meta.get("model_type") or reconstructed.model_type),
                        n_val=int(model_meta.get("n_val") or 0),
                        n_seq=int(model_meta.get("n_seq") or 0),
                        metrics_json=str(model_meta.get("metrics_json") or "{}"),
                        artifact_path=str(art_path),
                        status="champion",
                    )
                )
            else:
                existing_mv.artifact_path = str(art_path)
                existing_mv.status = "champion"
            installed_model_id = mv_id
            installed_model_type = str(model_meta.get("model_type") or reconstructed.model_type)

        db.commit()

    # Record applied bundle version & hot-reload stats + recommendation caches immediately!
    set_setting(db, "applied_bundle_version", version)
    set_setting(db, "applied_bundle_at", local_now().isoformat())
    recompute_stats_daily(db)
    invalidate_recommendation_caches()
    try:
        from backend.services.soul_matcher import invalidate_soul_profile_cache

        invalidate_soul_profile_cache()
    except Exception:
        pass
    warmup_recommendation_caches(db)

    try:
        from backend.services.recognition import recognition_engine

        recognition_engine._catalog_loaded_at = 0.0
        recognition_engine._name_map_cache = {}
    except Exception:
        pass

    return {
        "ok": True,
        "version": version,
        "sha256": actual_sha,
        "added_shikigami": added_sh,
        "updated_icons": updated_icons,
        "added_matches": added_matches,
        "hot_lineups_saved": hot_lineups_saved,
        "installed_model_id": installed_model_id,
        "installed_model_type": installed_model_type,
    }


def apply_remote_update(db: Session, manifest_url_override: Optional[str] = None) -> dict[str, Any]:
    """Download latest bundle from GitHub Releases (with mirror fallback) and safe-merge locally."""
    chk = check_remote_update(db, manifest_url_override=manifest_url_override)
    if not chk.get("ok"):
        return {"ok": False, "error": chk.get("error", "检查更新失败")}
    manifest = chk["remote"]
    bundle_url = str(manifest.get("bundle_url") or "").strip()
    if not bundle_url:
        return {"ok": False, "error": "远端 manifest.json 缺少 bundle_url"}
    manifest_url, mirror_prefix = resolve_manifest_url(db, manifest_url_override)
    if not bundle_url.startswith("http://") and not bundle_url.startswith("https://"):
        # Resolve relative filename against the canonical manifest URL so mirror fallback stays intact
        base = (manifest_url or chk["used_url"]).rsplit("/", 1)[0]
        bundle_url = f"{base}/{bundle_url}"
    raw_zip, used_bundle_url = _fetch_bytes_with_fallback(
        _build_candidate_urls(bundle_url, mirror_prefix), timeout=90.0
    )
    res = apply_bundle_zip_bytes(db, raw_zip, expected_sha256=manifest.get("sha256"))
    return {**res, "downloaded_from": used_bundle_url}
