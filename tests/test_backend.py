"""End-to-end backend tests covering DB schema, importer, ADB parser, recognition, model arena, and API."""
from __future__ import annotations

import base64
import io
import os
import tempfile
from pathlib import Path

# Isolate pytest onto a temporary SQLite DB and temp models dir so tests NEVER pollute real data/!
_TEST_TMP_DIR = Path(tempfile.mkdtemp(prefix="yiner_duel_test_"))
os.environ["YYS_DB_PATH"] = str(_TEST_TMP_DIR / "test_yiner_duel.db")

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.db.database import SessionLocal, init_db
from backend.db.seed import seed_initial_data
from backend.main import app
from backend.services import bundle_updater as _bundle_updater_mod
from backend.services import model_arena as _model_arena_mod

_TEST_MODELS_DIR = _TEST_TMP_DIR / "models"
_TEST_MODELS_DIR.mkdir(parents=True, exist_ok=True)
_TEST_RELEASES_DIR = _TEST_TMP_DIR / "releases"
_TEST_RELEASES_DIR.mkdir(parents=True, exist_ok=True)
_model_arena_mod.MODELS_DIR = _TEST_MODELS_DIR
_bundle_updater_mod.MODELS_DIR = _TEST_MODELS_DIR
_bundle_updater_mod.RELEASES_DIR = _TEST_RELEASES_DIR
from backend.services.adb_client import MuMuADBClient
from backend.services.avatar_sync import crop_avatars_from_catalog_image
from backend.services.dashen_sync import (
    build_shikigami_lookup,
    hash_player_id,
    parse_battle_records_from_text,
    parse_dashen_timestamp,
)


@pytest.fixture(scope="module")
def client():
    init_db()
    with SessionLocal() as db:
        seed_initial_data(db)
    with TestClient(app) as c:
        yield c


def test_health_and_catalog(client: TestClient):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    sh = client.get("/api/shikigami")
    assert sh.status_code == 200
    data = sh.json()
    assert len(data) >= 50
    names = {x["name"] for x in data}
    assert "禅心云外镜" in names
    assert "须佐之男" in names
    assert "晴明" in names

    # Alias search (简称)
    search = client.get("/api/shikigami", params={"q": "鬼吞"})
    assert search.status_code == 200
    assert any(x["id"] == "sp_shuten" for x in search.json())


def test_adb_xml_parser_and_text_extractor():
    sample_xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
    <hierarchy rotation="0">
      <node text="斗技排行" resource-id="com.netease.gl:id/tv_name" class="android.widget.TextView" clickable="true" bounds="[115,1494][231,1533]" />
      <node text="个人战绩" resource-id="com.netease.gl:id/tv_name" class="android.widget.TextView" clickable="true" bounds="[935,1314][1051,1353]" />
    </hierarchy>"""
    nodes = MuMuADBClient.parse_ui_xml(sample_xml)
    assert len(nodes) == 2
    assert nodes[0].text == "斗技排行"
    assert nodes[0].center == (173, 1513)

    # Privacy hashing check
    h1 = hash_player_id("测试玩家123")
    h2 = hash_player_id("测试玩家123")
    assert h1 == h2 and len(h1) == 24 and "测试玩家" not in h1

    with SessionLocal() as db:
        lookup = build_shikigami_lookup(db)
        parsed, reached_cutoff = parse_battle_records_from_text(
            "2天前 名士 3200分 胜利 鬼吞 禅镜 须佐 言灵 SP阎魔 vs 空面 因幡 天照 祸津神 龙珏",
            lookup,
            days_window=7,
        )
        assert len(parsed) == 1
        assert reached_cutoff is False
        assert parsed[0]["result"] == "ally_win"
        assert len(parsed[0]["ally_lineup"]) >= 4

        # Older than 7 days should be filtered out and trigger cutoff
        parsed_old, reached_old = parse_battle_records_from_text(
            "12天前 名士 3200分 胜利 鬼吞 禅镜 须佐 言灵 SP阎魔 vs 空面 因幡 天照 祸津神 龙珏",
            lookup,
            days_window=7,
        )
        assert len(parsed_old) == 0
        assert reached_old is True

        # Timestamp parser sanity check
        assert parse_dashen_timestamp("3小时前") is not None
        assert parse_dashen_timestamp("昨天 21:30") is not None

        # Avatar cropping sanity check from synthetic catalog page (using dummy ID so real icons are never touched)
        import numpy as np
        arr = np.random.randint(0, 255, (600, 600, 3), dtype=np.uint8)
        buf = io.BytesIO()
        Image.fromarray(arr).save(buf, format="PNG")
        saved = crop_avatars_from_catalog_image(
            buf.getvalue(),
            [{"text": "测试虚拟式神", "x1": 100, "y1": 240, "x2": 220, "y2": 270}],
            {"测试虚拟式神": "_pytest_dummy_sh"},
            overwrite=True,
        )
        assert "_pytest_dummy_sh" in saved
        from backend.config import ICONS_DIR
        (ICONS_DIR / "_pytest_dummy_sh.png").unlink(missing_ok=True)


def test_manual_import_demo_and_model_arena(client: TestClient):
    # Manual text import
    r_txt = client.post(
        "/api/import/text",
        json={"text": "鬼吞 禅镜 须佐 言灵 SP阎魔 vs 空面 因幡 天照 祸津神 龙珏 胜 Ban白藏主"},
    )
    assert r_txt.status_code == 200
    assert r_txt.json()["added"] >= 0

    # Generate demo dataset for model arena verification
    r_demo = client.post("/api/import/demo", json={"count": 120})
    assert r_demo.status_code == 200

    # Run Model Arena (模型赛马)
    r_train = client.post("/api/models/train", json={"force_all_candidates": True})
    assert r_train.status_code == 200
    train_data = r_train.json()
    assert train_data["ok"] is True
    assert train_data["n_val"] >= 100
    assert len(train_data["candidates"]) >= 2
    version_id = train_data["version_id"]

    # Check model registry & rollback
    r_models = client.get("/api/models")
    assert r_models.status_code == 200
    assert r_models.json()["champion"] is not None

    r_rb = client.post(f"/api/models/{version_id}/rollback")
    assert r_rb.status_code == 200
    assert r_rb.json()["champion_id"] == version_id

    # Recommendation engine check
    r_rec = client.post(
        "/api/recommend",
        json={
            "ally_picks": ["sp_shuten", "sp_zen_ungaikyo"],
            "enemy_picks": ["sp_menreiki", "sp_kaguya"],
            "ally_ban": "hakuzosu",
            "top_k": 5,
        },
    )
    assert r_rec.status_code == 200
    rec = r_rec.json()
    assert 0.0 <= rec["winrate"]["point"] <= 1.0
    assert rec["winrate"]["low"] <= rec["winrate"]["point"] <= rec["winrate"]["high"]
    assert len(rec["ally_next_picks"]) == 5
    assert len(rec["enemy_next_picks"]) == 5
    assert rec["meta"]["model_version_id"] == version_id

    # Draft map & battle search check
    r_map = client.get("/api/draft-map")
    assert r_map.status_code == 200
    assert len(r_map.json()["roots"]) >= 1

    r_search = client.get("/api/matches", params={"ally": "sp_shuten"})
    assert r_search.status_code == 200
    assert r_search.json()["total"] >= 1


def test_recognition_frame_manual_override_and_sync_exclusion(client: TestClient):
    # Start live recognition -> must block automatic sync
    r_start = client.post("/api/recognition/start", json={"source_mode": "browser_share"})
    assert r_start.status_code == 200
    assert r_start.json()["active"] is True

    # Sync start must be blocked with 409 while live recognition is active
    r_sync = client.post("/api/sync/start", json={"mode": "leaderboard"})
    assert r_sync.status_code == 409

    # Send a synthetic frame
    img = Image.new("RGB", (640, 360), color=(30, 40, 60))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    r_frame = client.post("/api/recognition/frame", json={"image_base64": b64})
    assert r_frame.status_code == 200
    assert r_frame.json()["frames_processed"] >= 1

    # Manual slot override
    r_slot = client.post(
        "/api/recognition/slot",
        json={"side": "ally", "kind": "pick", "index": 0, "shikigami_id": "sp_shuten", "calibrate_from_frame": False},
    )
    assert r_slot.status_code == 200
    assert r_slot.json()["state"]["ally_slots"][0]["shikigami_id"] == "sp_shuten"

    # Stop recognition & reset
    client.post("/api/recognition/stop")
    client.post("/api/recognition/reset")


def test_live_recognition_unknown_result_autosave(client: TestClient, monkeypatch):
    """When a duel exits battle back to lobby without capturing Victory/Defeat, auto-save result='unknown'."""
    from backend.services.recognition import recognition_engine as live_engine

    live_engine.reset_board()
    client.post(
        "/api/recognition/slot",
        json={"side": "ally", "kind": "pick", "index": 0, "shikigami_id": "sp_shuten", "calibrate_from_frame": False},
    )
    client.post(
        "/api/recognition/slot",
        json={"side": "enemy", "kind": "pick", "index": 0, "shikigami_id": "sp_menreiki", "calibrate_from_frame": False},
    )
    live_engine.phase = "battle"
    live_engine._current_match_saved = False

    monkeypatch.setattr(live_engine, "_detect_scene_from_frame", lambda _bgr: ("lobby", "开始匹配"))
    img = Image.new("RGB", (640, 360), color=(20, 20, 30))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = buf.getvalue()

    # 2 consecutive lobby frames trigger unknown-result auto-save and clear board
    live_engine.process_frame_bytes(raw, {})
    snap = live_engine.process_frame_bytes(raw, {})

    saved = snap.get("last_auto_saved_match")
    assert saved is not None
    assert saved["result"] == "unknown"
    # Verify persisted in Match History with result='unknown'
    r_hist = client.get("/api/matches", params={"source": "live_screen", "result": "unknown"})
    assert r_hist.status_code == 200
    ids = [m["id"] for m in r_hist.json()["items"]]
    assert saved["match_id"] in ids
    # Board should be cleared for next match
    assert snap["ally_slots"][0]["shikigami_id"] is None


def test_dashen_duration_and_complete_5v5_filters():
    """Dashen crawler must reject <10s matches and incomplete (<5v5) lineups."""
    from backend.services.dashen_sync import DashenSyncManager, parse_dashen_duration_sec

    assert parse_dashen_duration_sec("2026-12-20 13:19 00:08 战斗详情") == 8
    assert parse_dashen_duration_sec("战斗时长 7秒") == 7
    assert parse_dashen_duration_sec("2026-12-20 13:19 01:25") == 85
    assert parse_dashen_duration_sec("1分12秒") == 72

    mgr = DashenSyncManager()
    with SessionLocal() as db:
        # 4v5 incomplete lineup must be rejected
        added_inc = mgr._persist_parsed_records(
            db,
            [
                {
                    "id": "dashen-test-incomplete",
                    "source": "dashen_adb",
                    "duration": 90,
                    "result": "ally_win",
                    "ally_lineup": ["sp_shuten", "sp_zen_ungaikyo", "susanoo", "kotodama"],
                    "enemy_lineup": ["sp_menreiki", "sp_kaguya", "amaterasu", "sp_satori", "enma"],
                }
            ],
        )
        assert added_inc == 0

        # <10s duration must be rejected even with 5v5
        added_short = mgr._persist_parsed_records(
            db,
            [
                {
                    "id": "dashen-test-short",
                    "source": "dashen_adb",
                    "duration": 6,
                    "result": "ally_win",
                    "ally_lineup": ["sp_shuten", "sp_zen_ungaikyo", "susanoo", "kotodama", "hakuzosu"],
                    "enemy_lineup": ["sp_menreiki", "sp_kaguya", "amaterasu", "sp_satori", "enma"],
                }
            ],
        )
        assert added_short == 0


def test_pinyin_initials_search_and_admin_auth(client: TestClient):
    # Pinyin initials search (e.g. cxywj -> 禅心云外镜, fyj -> 封阳君)
    r_py = client.get("/api/shikigami", params={"q": "cxywj"})
    assert r_py.status_code == 200
    assert any(x["name"] == "禅心云外镜" for x in r_py.json())

    # Admin auth
    r_bad = client.post("/api/admin/login", json={"username": "admin", "password": "wrong"})
    assert r_bad.status_code == 401
    r_ok = client.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
    assert r_ok.status_code == 200
    tok = r_ok.json()["token"]
    r_ver = client.post("/api/admin/verify", json={"token": tok})
    assert r_ver.status_code == 200 and r_ver.json()["is_admin"] is True


def test_dashen_exact_star_parsing():
    """Verify profile stars (label-anchored + typo tolerant), leaderboard row stars, and glued row scores."""
    from backend.services.dashen_sync import (
        parse_dashen_profile_stars,
        parse_leaderboard_row_stars,
        parse_row_score_stars,
    )

    # Scrolled profile with OCR typo '名土星级'
    profile_boxes = [
        {"x1": 988, "y1": 210, "x2": 1090, "y2": 260, "text": "★153"},
        {"x1": 971, "y1": 300, "x2": 1110, "y2": 340, "text": "名土星级"},
    ]
    assert parse_dashen_profile_stars(profile_boxes, 2560, 1440) == 153

    # Leaderboard row right-hand star badge (including OCR icon artifacts)
    lb_boxes = [
        {"x1": 1823, "y1": 594, "x2": 1950, "y2": 640, "text": "★167"},
        {"x1": 1826, "y1": 945, "x2": 1950, "y2": 990, "text": "25155"},
    ]
    assert parse_leaderboard_row_stars(lb_boxes, 610, 2560) == 167
    assert parse_leaderboard_row_stars(lb_boxes, 965, 2560) == 155

    # Opponent score with glued '8' trophy icon ('87670' -> 7670 -> 156星; '$7577' -> 7577 -> 153星)
    assert parse_row_score_stars("87670") == 156
    assert parse_row_score_stars("$7577") == 153
    assert parse_row_score_stars("8 8071") == 169

    # Sub-3000 scores MUST stay exact points ('{score}分') and NEVER be sliced into stars ('265星')!
    from backend.services.dashen_sync import (
        format_duel_rank_from_score,
        parse_dashen_profile_rank,
        parse_leaderboard_row_rank_val,
        parse_row_score,
    )

    assert format_duel_rank_from_score(2656) == "2656分"
    assert format_duel_rank_from_score(2999) == "2999分"
    assert format_duel_rank_from_score(3000) == "1星"
    assert format_duel_rank_from_score(7577) == "153星"

    sub3k_prof = [
        {"x1": 739, "y1": 527, "x2": 820, "y2": 565, "text": "2656"},
        {"x1": 720, "y1": 597, "x2": 840, "y2": 635, "text": "斗技积分"},
    ]
    assert parse_dashen_profile_rank(sub3k_prof, 1920, 1080) == (None, 2656)
    assert parse_dashen_profile_stars(sub3k_prof, 1920, 1080) is None

    sub3k_lb = [
        {"x1": 1372, "y1": 769, "x2": 1480, "y2": 805, "text": "★2656"},
        {"x1": 1392, "y1": 1046, "x2": 1480, "y2": 1075, "text": "¥2655"},
    ]
    assert parse_leaderboard_row_rank_val(sub3k_lb, 780, 1920, 1080) == (None, 2656)
    assert parse_leaderboard_row_rank_val(sub3k_lb, 1055, 1920, 1080) == (None, 2655)

    assert parse_row_score("8 2788") == 2788
    assert parse_row_score("88 2321") == 2321
    assert parse_row_score("、2235") == 2235
    assert parse_row_score_stars("8 2788") is None


def test_onmyoji_no_false_single_ocr_lock(client: TestClient, monkeypatch):
    """Full-frame OCR containing a single Onmyoji name from bottom tray must NOT blindly lock ally_slots[5]."""
    from backend.services.recognition import recognition_engine as live_engine

    live_engine.reset_board()
    monkeypatch.setattr(live_engine, "_detect_scene_from_frame", lambda _bgr: ("bp_pick", "确定 晴明"))
    live_engine._last_ocr_text = "确定 晴明"

    img = Image.new("RGB", (640, 360), color=(30, 35, 50))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    snap = live_engine.process_frame_bytes(buf.getvalue(), {})
    assert snap["ally_slots"][5]["shikigami_id"] is None
    live_engine.reset_board()


def test_mumu_disconnect_mid_battle_saves_unknown_and_clears(client: TestClient, monkeypatch):
    """When MuMu disconnects/exits mid-battle, mark result='unknown', save to history, and clear board."""
    from backend.services.adb_client import ADBError, MuMuADBClient
    from backend.services.recognition import recognition_engine as live_engine

    live_engine.reset_board()
    client.post(
        "/api/recognition/slot",
        json={"side": "ally", "kind": "pick", "index": 0, "shikigami_id": "sp_shuten", "calibrate_from_frame": False},
    )
    client.post(
        "/api/recognition/slot",
        json={"side": "enemy", "kind": "pick", "index": 0, "shikigami_id": "sp_menreiki", "calibrate_from_frame": False},
    )
    live_engine.phase = "battle"
    live_engine._current_match_saved = False

    monkeypatch.setattr(MuMuADBClient, "is_connected", lambda self: False)
    monkeypatch.setattr(MuMuADBClient, "connect", lambda self, port=None: (False, "connection refused"))

    # 1st transient error -> 503, board still intact
    r1 = client.post("/api/recognition/adb-snap", json={"port": 16385})
    assert r1.status_code == 503
    assert live_engine.ally_slots[0].shikigami_id == "sp_shuten"

    # 2nd consecutive disconnect -> saves match as result='unknown', clears board, returns mumu_disconnected=True
    r2 = client.post("/api/recognition/adb-snap", json={"port": 16385})
    assert r2.status_code == 200
    body = r2.json()
    assert body["mumu_disconnected"] is True
    assert body["phase"] == "idle"
    assert body["ally_slots"][0]["shikigami_id"] is None
    assert body["enemy_slots"][0]["shikigami_id"] is None
    saved = body.get("last_auto_saved_match")
    assert saved is not None and saved["result"] == "unknown"

    r_hist = client.get("/api/matches", params={"source": "live_screen", "result": "unknown"})
    assert r_hist.status_code == 200
    assert saved["match_id"] in [m["id"] for m in r_hist.json()["items"]]
    live_engine.reset_board()


def test_dashen_incremental_dedup_and_watermarks():
    """Verify mirror-battle dedup, pre-tap row dedup, and weekly game-count watermarks prevent repeat scraping."""
    from datetime import datetime, timezone
    from backend.services.dashen_sync import (
        DashenSyncManager,
        _load_player_watermarks,
        _lookup_player_watermark,
        _save_player_watermark,
        is_dashen_row_already_saved,
        parse_dashen_profile_games,
        parse_leaderboard_row_games,
    )

    # 1. Leaderboard & profile weekly games OCR parsers
    lb_boxes = [
        {"x1": 1365, "y1": 520, "x2": 1520, "y2": 560, "text": "场次：187"},
        {"x1": 1365, "y1": 870, "x2": 1520, "y2": 910, "text": "圽次：354"},
    ]
    assert parse_leaderboard_row_games(lb_boxes, 470, 2560) == 187
    assert parse_leaderboard_row_games(lb_boxes, 825, 2560) == 354

    prof_boxes = [
        {"x1": 1417, "y1": 676, "x2": 1500, "y2": 720, "text": "242"},
        {"x1": 1405, "y1": 773, "x2": 1515, "y2": 810, "text": "周场次"},
    ]
    assert parse_dashen_profile_games(prof_boxes, 2560, 1440) == 242

    mgr = DashenSyncManager()
    dt = datetime(2026, 12, 20, 13, 50, 0, tzinfo=timezone.utc)
    ally5 = ["sp_shuten", "sp_zen_ungaikyo", "susanoo", "kotodama", "hakuzosu"]
    enemy5 = ["sp_menreiki", "sp_kaguya", "amaterasu", "sp_satori", "enma"]

    with SessionLocal() as db:
        # Persist A vs B
        added1 = mgr._persist_parsed_records(
            db,
            [
                {
                    "id": "dashen-test-ab-001",
                    "source": "dashen_adb",
                    "started_at": dt.isoformat(),
                    "duration": 95,
                    "rank": "165星",
                    "result": "ally_win",
                    "ally_player": "cvbjgdst",
                    "enemy_player": "Deano",
                    "ally_lineup": ally5,
                    "enemy_lineup": enemy5,
                }
            ],
        )
        assert added1 == 1

        # Mirror B vs A (swapped lineups + different ID) MUST be rejected as duplicate!
        added_mirror = mgr._persist_parsed_records(
            db,
            [
                {
                    "id": "dashen-test-ba-002",
                    "source": "dashen_adb",
                    "started_at": dt.isoformat(),
                    "duration": 95,
                    "rank": "165星",
                    "result": "enemy_win",
                    "ally_player": "Deano",
                    "enemy_player": "cvbjgdst",
                    "ally_lineup": enemy5,
                    "enemy_lineup": ally5,
                }
            ],
        )
        assert added_mirror == 0

        # Pre-tap row check catches BOTH direct repeat AND mirror player AND 1-char OCR typo ('cvbigdst')
        assert is_dashen_row_already_saved(db, "cvbjgdst", "Deano", dt) is True
        assert is_dashen_row_already_saved(db, "Deano", "cvbjgdst", dt) is True
        assert is_dashen_row_already_saved(db, "cvbigdst", "Deano", dt) is True
        assert is_dashen_row_already_saved(db, "NewPlayer", "Other", dt) is False

        # Watermark save + fuzzy lookup (1-char OCR typo tolerant)
        _save_player_watermark(db, "cvbjgdst", week_games=285, days_window=7, latest_match_at=dt)
        wms = _load_player_watermarks(db)
        wm = _lookup_player_watermark(wms, "cvbigdst")
        assert wm is not None and wm["week_games"] == 285 and wm["days_window"] == 7


def test_symmetric_fm_lightgbm_ensemble_antisymmetry(client: TestClient):
    """Verify the 20k-100k Symmetric FM + LightGBM + Ensemble pipeline runs cleanly & satisfies P(A,E)+P(E,A)=1."""
    import numpy as np
    from backend.services.model_arena import HAS_LIGHTGBM, _load_champion, run_model_arena

    assert HAS_LIGHTGBM is True

    with SessionLocal() as db:
        res = run_model_arena(db, season="2026-S4", force_all_candidates=False)
        assert res["ok"] is True
        cand_types = {c["model_type"] for c in res["candidates"]}
        assert {"symmetric_fm", "lightgbm", "fm_lgbm_ensemble"}.issubset(cand_types)

        champ, bundle = _load_champion(db)
        assert champ is not None and bundle is not None

        # Empty board must be strictly 50.0%
        p_empty = float(bundle.predict_win_probs([([], [])])[0])
        assert abs(p_empty - 0.5) < 1e-4

        # Swapping ally <-> enemy must satisfy P(A, E) + P(E, A) == 1.0
        a = ["sp_shuten", "sp_zen_ungaikyo", "susanoo"]
        e = ["sp_menreiki", "sp_kaguya", "amaterasu"]
        probs = bundle.predict_win_probs([(a, e), (e, a)])
        assert abs(float(probs[0] + probs[1]) - 1.0) < 1e-4

        # Rolling back to an older version must delete the newer cancelled training record & its file
        import time as _time
        from backend.db.models import ModelVersion as _MV
        from backend.services.model_arena import rollback_model_version

        v1_id = champ.id
        _time.sleep(0.05)
        res2 = run_model_arena(db, season="2026-S4", force_all_candidates=False)
        assert res2["ok"] is True
        v2_id = res2["version_id"]
        v2_row = db.get(_MV, v2_id)
        assert v2_row is not None
        v2_path = Path(v2_row.artifact_path)
        assert v2_path.exists()

        rb = rollback_model_version(db, v1_id)
        assert rb["ok"] is True
        assert v2_id in rb["deleted_ids"]
        assert db.get(_MV, v2_id) is None
        assert not v2_path.exists()


def test_recommendation_cache_and_turn6_onmyoji_fallback(client: TestClient):
    """Verify fast cached /api/recommend consistency and Turn-6 16:9 Onmyoji fallback locator."""
    import numpy as np
    from backend.services.model_arena import invalidate_recommendation_caches, warmup_recommendation_caches
    from backend.services.recognition import LiveRecognitionEngine

    invalidate_recommendation_caches()
    with SessionLocal() as db:
        warmup_recommendation_caches(db)

    payload = {
        "ally_picks": ["sp_shuten", "sp_zen_ungaikyo"],
        "enemy_picks": ["sp_menreiki", "sp_kaguya"],
        "ally_ban": "enma",
        "enemy_ban": None,
        "respect_pool": False,
        "top_k": 5,
    }
    r1 = client.post("/api/recommend", json=payload)
    r2 = client.post("/api/recommend", json=payload)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json() == r2.json()
    assert len(r1.json()["ally_next_picks"]) == 5

    # Native 16:9 Turn-6 fallback produces all 6 Onmyoji cards in order
    dummy = np.zeros((1080, 1920, 3), dtype=np.uint8)
    y_top, rects = LiveRecognitionEngine._fallback_onmyoji_cards_16x9(dummy)
    assert y_top == int(1080 * 0.74)
    assert [r[0] for r in rects] == ["seimei", "kagura", "hiromasa", "yaobikuni", "yorimitsu", "michinaga"]


def test_recommend_excludes_picked_and_banned_and_dashen_onmyoji_storage(client: TestClient):
    """Verify picked & banned Shikigami never appear in recommendations, and Dashen Onmyoji persists & serializes."""
    from backend.services.dashen_sync import DashenSyncManager

    # 1. Recommendation exclusion test (ally picks + both bans must NEVER appear in ally_next_picks; both bans never in enemy_next_picks)
    payload = {
        "ally_picks": ["sp_shuten", "sp_zen_ungaikyo", "susanoo"],
        "enemy_picks": ["sp_menreiki", "sp_kaguya"],
        "ally_ban": "enma",
        "enemy_ban": "hakuzosu",
        "respect_pool": False,
        "top_k": 5,
    }
    r = client.post("/api/recommend", json=payload)
    assert r.status_code == 200
    body = r.json()
    ally_rec_ids = {x["shikigami_id"] for x in body["ally_next_picks"]}
    enemy_rec_ids = {x["shikigami_id"] for x in body["enemy_next_picks"]}
    assert ally_rec_ids.isdisjoint({"sp_shuten", "sp_zen_ungaikyo", "susanoo", "enma", "hakuzosu"})
    assert enemy_rec_ids.isdisjoint({"sp_menreiki", "sp_kaguya", "enma", "hakuzosu"})

    # 2. Dashen match with scraped ally_onmyoji & enemy_onmyoji persists & exposes *_onmyoji_ref in /api/matches
    mgr = DashenSyncManager()
    with SessionLocal() as db:
        added = mgr._persist_parsed_records(
            db,
            [
                {
                    "id": "dashen-test-onmyoji-001",
                    "source": "dashen_adb",
                    "duration": 115,
                    "rank": "155星",
                    "result": "ally_win",
                    "ally_player": "OnmTesterA",
                    "enemy_player": "OnmTesterB",
                    "ally_onmyoji": "kagura",
                    "enemy_onmyoji": "michinaga",
                    "ally_lineup": ["sp_shuten", "sp_zen_ungaikyo", "susanoo", "kotodama", "hakuzosu"],
                    "enemy_lineup": ["sp_menreiki", "sp_kaguya", "amaterasu", "sp_satori", "enma"],
                }
            ],
        )
        assert added == 1

    rm = client.get("/api/matches", params={"source": "dashen_adb", "limit": 50})
    assert rm.status_code == 200
    found = next((m for m in rm.json()["items"] if m["id"] == "dashen-test-onmyoji-001"), None)
    assert found is not None
    assert found["ally_onmyoji_ref"]["id"] == "kagura"
    assert found["enemy_onmyoji_ref"]["id"] == "michinaga"


def test_hot_lineups_save_and_list(client: TestClient):
    """Verify Top-10 winrate hot lineups persist and serialize cleanly via /api/hot-lineups."""
    from backend.services.hot_lineups import save_hot_lineups

    with SessionLocal() as db:
        saved = save_hot_lineups(
            db,
            [
                {
                    "rank": 1,
                    "onmyoji_id": "seimei",
                    "lineup": ["sp_shuten", "sp_zen_ungaikyo", "susanoo", "kotodama", "hakuzosu"],
                    "winrate": 0.8303,
                    "pickrate": 0.0020,
                },
                {
                    "rank": 2,
                    "onmyoji_id": "kagura",
                    "lineup": ["sp_menreiki", "sp_kaguya", "amaterasu", "sp_satori", "enma"],
                    "winrate": 0.8016,
                    "pickrate": 0.0343,
                },
            ],
        )
        assert saved == 2

    r = client.get("/api/hot-lineups")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert body["items"][0]["rank"] == 1
    assert body["items"][0]["onmyoji_ref"]["id"] == "seimei"
    assert abs(body["items"][0]["winrate"] - 0.8303) < 1e-4
    assert len(body["items"][0]["lineup"]) == 5

    # Updating hot lineups must require admin authentication
    r_unauth = client.post("/api/hot-lineups/sync", json={"top_k": 10})
    assert r_unauth.status_code == 403


def test_portable_model_and_release_bundle_safe_merge(client: TestClient):
    """Verify pickle-free model export/reload matches original predictions & safe-merge preserves personal matches."""
    from backend.db.models import Match, MatchPlayer
    from backend.services.bundle_updater import apply_bundle_zip_bytes, export_release_bundle
    from backend.services.model_arena import _load_champion, export_bundle_portable, import_bundle_portable

    with SessionLocal() as db:
        champ, orig_bundle = _load_champion(db)
        assert champ is not None and orig_bundle is not None

        # 1. Pickle-free portable round-trip preserves predictions to <1e-5
        portable_files = export_bundle_portable(orig_bundle)
        assert "model_meta.json" in portable_files
        reloaded_bundle = import_bundle_portable(portable_files)
        probe_boards = [
            ([], []),
            (["sp_shuten", "sp_zen_ungaikyo"], ["sp_menreiki", "sp_kaguya"]),
            (["sp_menreiki", "sp_kaguya"], ["sp_shuten", "sp_zen_ungaikyo"]),
        ]
        p_orig = orig_bundle.predict_win_probs(probe_boards)
        p_reload = reloaded_bundle.predict_win_probs(probe_boards)
        for a_p, b_p in zip(p_orig, p_reload):
            assert abs(float(a_p) - float(b_p)) < 1e-4

        # 2. Export release bundle & verify manifest
        exp = export_release_bundle(db, github_repo="demo/yiner-duel-assistant", include_icons=False, release_notes="test")
        assert exp["ok"] is True
        bundle_bytes = Path(exp["bundle_path"]).read_bytes()
        assert Path(exp["manifest_path"]).exists()

        # 3. Insert a personal live_screen match, delete a dashen_adb match, then safe-merge the bundle
        personal_id = "live-personal-keep-001"
        db.add(Match(id=personal_id, source="live_screen", result="ally_win", rank="名士", duration=90))
        db.add(MatchPlayer(match_id=personal_id, side="ally", onmyoji_id="kagura", lineup_json='["sp_shuten"]'))
        db.add(MatchPlayer(match_id=personal_id, side="enemy", onmyoji_id="seimei", lineup_json='["sp_menreiki"]'))
        db.commit()

        # Remove one dashen match to confirm safe-merge restores it
        db.query(Match).filter(Match.id == "dashen-test-onmyoji-001").delete(synchronize_session=False)
        db.commit()

        applied = apply_bundle_zip_bytes(db, bundle_bytes, expected_sha256=exp["sha256"])
        assert applied["ok"] is True
        assert applied["added_matches"] >= 1
        assert applied["installed_model_id"] == champ.id
        # Personal live_screen match MUST remain untouched!
        assert db.get(Match, personal_id) is not None
        assert db.get(Match, "dashen-test-onmyoji-001") is not None


def test_soul_prediction_and_battle_date_filter(client: TestClient):
    """Verify scraped Souls aggregate into /api/recommend board/rec likely_souls AND /api/matches date filter works."""
    from datetime import datetime
    from backend.db.models import Match, MatchPlayer
    from backend.services.soul_matcher import invalidate_soul_profile_cache

    with SessionLocal() as db:
        local_tz = datetime.now().astimezone().tzinfo
        m1_id = "dashen-soul-date-001"
        m2_id = "dashen-soul-date-002"
        db.add(
            Match(
                id=m1_id,
                source="dashen_adb",
                started_at=datetime(2026, 12, 10, 14, 0, tzinfo=local_tz),
                rank="120星",
                result="ally_win",
                duration=95,
                raw_json='{"ally_souls":["招财猫","火灵","伤魂鸟","木魅","共潜"],"enemy_souls":["散件","海月火玉","钟灵","地藏像","薙魂"]}',
            )
        )
        db.add(MatchPlayer(match_id=m1_id, side="ally", player_label="银耳大佬", onmyoji_id="seimei", lineup_json='["sp_shuten","sp_zen_ungaikyo","sp_satori","hakuzosu","kotodama"]'))
        db.add(MatchPlayer(match_id=m1_id, side="enemy", player_label="蓝辕尘", onmyoji_id="kagura", lineup_json='["sp_menreiki","susanoo","enma","taki","senhime"]'))

        db.add(
            Match(
                id=m2_id,
                source="dashen_adb",
                started_at=datetime(2026, 12, 20, 18, 30, tzinfo=local_tz),
                rank="125星",
                result="enemy_win",
                duration=110,
                raw_json='{"ally_souls":["招财猫","共潜","伤魂鸟","木魅","火灵"]}',
            )
        )
        db.add(MatchPlayer(match_id=m2_id, side="ally", player_label="BAKA猫", onmyoji_id="seimei", lineup_json='["sp_shuten","sp_zen_ungaikyo","sp_satori","hakuzosu","kotodama"]'))
        db.add(MatchPlayer(match_id=m2_id, side="enemy", player_label="银耳大佬", onmyoji_id="kagura", lineup_json='["sp_menreiki","amaterasu","enma","taki","senhime"]'))
        db.commit()
    invalidate_soul_profile_cache()

    # 1. Date range filter narrows accurately to 2026-12-10 only, and exposes scraped `soul` on lineup items
    r_d1 = client.get("/api/matches", params={"source": "dashen_adb", "start_date": "2026-12-10", "end_date": "2026-12-10"})
    assert r_d1.status_code == 200
    ids_d1 = [x["id"] for x in r_d1.json()["items"]]
    assert m1_id in ids_d1 and m2_id not in ids_d1
    m1_obj = next(x for x in r_d1.json()["items"] if x["id"] == m1_id)
    assert m1_obj["ally_lineup"][0]["soul"] == "招财猫"
    assert m1_obj["enemy_lineup"][0]["soul"] == "散件"
    assert m1_obj["ally_label"] == "银耳大佬"
    assert m1_obj["enemy_label"] == "蓝辕尘"

    # 1b. Player ID filter finds all matches where player is on EITHER side & computes player's true winrate (2/2 = 100%)
    r_p = client.get("/api/matches", params={"source": "dashen_adb", "player_id": "银耳大佬"})
    assert r_p.status_code == 200
    p_body = r_p.json()
    assert p_body["total"] == 2
    assert p_body["winrate"] == 1.0

    # 1c. Date preset filter (7d vs before_7d)
    r_7d = client.get("/api/matches", params={"source": "dashen_adb", "date_preset": "7d"})
    r_old = client.get("/api/matches", params={"source": "dashen_adb", "date_preset": "before_7d"})
    assert r_7d.status_code == 200 and r_old.status_code == 200
    ids_7d = {x["id"] for x in r_7d.json()["items"]}
    ids_old = {x["id"] for x in r_old.json()["items"]}
    assert m2_id in ids_7d and m1_id not in ids_7d
    assert m1_id in ids_old and m2_id not in ids_old

    # 2. /api/recommend returns likely Souls for ally & enemy board picks AND recommended picks
    r_rec = client.post(
        "/api/recommend",
        json={"ally_picks": ["sp_shuten"], "enemy_picks": ["sp_menreiki"], "ally_bans": [], "enemy_bans": []},
    )
    assert r_rec.status_code == 200
    body = r_rec.json()
    assert body["ally_board_souls"]["sp_shuten"][0]["name"] == "招财猫"
    assert body["ally_board_souls"]["sp_shuten"][0]["source"] == "scraped"
    assert body["enemy_board_souls"]["sp_menreiki"][0]["name"] == "散件"
    assert len(body["ally_next_picks"]) > 0
    assert "likely_souls" in body["ally_next_picks"][0]


def test_batch_delete_and_shikigami_order_and_popularity(client: TestClient):
    """Verify batch match deletion, Shikigami newest-first release order, and popularity counts."""
    from datetime import datetime
    from backend.db.models import DraftAction, Match, MatchPlayer

    with SessionLocal() as db:
        local_tz = datetime.now().astimezone().tzinfo
        for idx, mid in enumerate(["live-batch-001", "live-batch-002", "live-batch-003"]):
            db.add(
                Match(
                    id=mid,
                    source="live_screen",
                    started_at=datetime(2026, 12, 22, 10 + idx, 0, tzinfo=local_tz),
                    rank="名士",
                    result="ally_win",
                    duration=90,
                )
            )
            db.add(
                MatchPlayer(
                    match_id=mid,
                    side="ally",
                    onmyoji_id="seimei",
                    lineup_json='["sp_shuten"]',
                )
            )
            db.add(
                DraftAction(
                    match_id=mid,
                    step=2,
                    side="ally",
                    action="pick",
                    shikigami_id="sp_shuten",
                )
            )
        db.commit()

    # 1. GET /api/shikigami exposes newest-first release_order and popularity_count
    r_sh = client.get("/api/shikigami")
    assert r_sh.status_code == 200
    items = r_sh.json()
    non_onmyoji = [x for x in items if x["rarity"] != "ONMYOJI"]
    assert len(non_onmyoji) > 5
    # Verify non-Onmyoji items are strictly ordered by release_order DESC
    orders = [x["release_order"] for x in non_onmyoji]
    assert orders == sorted(orders, reverse=True)
    # 平将门 (2025) must appear before 阎魔 (launch 2016)
    idx_pjm = next(i for i, x in enumerate(non_onmyoji) if x["name"] == "平将门")
    idx_enma = next(i for i, x in enumerate(non_onmyoji) if x["name"] == "阎魔")
    assert idx_pjm < idx_enma
    shuten = next(x for x in items if x["id"] == "sp_shuten")
    assert shuten["popularity_count"] >= 3

    # 2. Batch delete two of the three matches; third remains untouched
    r_del = client.post("/api/matches/batch-delete", json={"match_ids": ["live-batch-001", "live-batch-002"]})
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] == 2
    assert set(r_del.json()["deleted_ids"]) == {"live-batch-001", "live-batch-002"}

    r_hist = client.get("/api/matches", params={"source": "live_screen"})
    assert r_hist.status_code == 200
    rem_ids = {m["id"] for m in r_hist.json()["items"]}
    assert "live-batch-001" not in rem_ids
    assert "live-batch-002" not in rem_ids
    assert "live-batch-003" in rem_ids


def test_draft_notes_crud(client: TestClient):
    """Verify Draft Notebooks, Notes CRUD, category soft-delete, and 7-day Trash restore & auto-purge."""
    from datetime import timedelta
    from backend.db.models import DraftNote, local_now

    # 1. Create a new notebook & rename it
    r_nb = client.post("/api/draft-notebooks", json={"name": "Ban禅导图"})
    assert r_nb.status_code == 200
    nb_id = r_nb.json()["id"]
    r_ren = client.put(f"/api/draft-notebooks/{nb_id}", json={"name": "Ban禅冲分本"})
    assert r_ren.status_code == 200 and r_ren.json()["name"] == "Ban禅冲分本"

    # 2. Create two notes in two categories inside this notebook
    r_c1 = client.post(
        "/api/draft-notes",
        json={
            "notebook_id": nb_id,
            "category": "禅吞",
            "ally_lineup": ["sp_shuten", "sp_zen_ungaikyo"],
            "enemy_lineup": ["sp_menreiki", "susanoo"],
            "ally_onmyoji_id": "seimei",
            "enemy_onmyoji_id": "kagura",
            "ally_souls": ["招财猫", "共潜"],
            "source_type": "battle_search",
            "notes": "三手亮禅镜解控",
        },
    )
    assert r_c1.status_code == 200
    n1 = r_c1.json()
    assert n1["notebook_id"] == nb_id
    assert n1["ally_lineup"][0]["soul"] == "招财猫"

    r_c2 = client.post(
        "/api/draft-notes",
        json={
            "notebook_id": nb_id,
            "category": "挖土",
            "ally_lineup": ["sp_shuten"],
            "enemy_lineup": ["amaterasu"],
            "source_type": "manual",
        },
    )
    assert r_c2.status_code == 200
    n2_id = r_c2.json()["id"]

    # 3. Single lineup soft-delete -> appears in Trash -> restore
    r_del1 = client.delete(f"/api/draft-notes/{n1['id']}")
    assert r_del1.status_code == 200 and r_del1.json()["trashed"] is True
    r_trash = client.get("/api/draft-notes/trash")
    assert r_trash.status_code == 200
    assert any(x["id"] == n1["id"] and x["days_left"] == 7 for x in r_trash.json()["deleted_notes"])
    r_res1 = client.post(f"/api/draft-notes/trash/restore-note/{n1['id']}")
    assert r_res1.status_code == 200

    # 4. Category soft-delete -> moves category notes to Trash
    r_dcat = client.post("/api/draft-notes/delete-category", json={"notebook_id": nb_id, "category": "挖土"})
    assert r_dcat.status_code == 200 and r_dcat.json()["deleted"] == 1
    r_list = client.get("/api/draft-notes", params={"notebook_id": nb_id})
    assert r_list.status_code == 200
    assert [x["id"] for x in r_list.json()["items"]] == [n1["id"]]

    # 5. Notebook soft-delete -> moves notebook + remaining notes to Trash -> restore notebook
    r_dnb = client.delete(f"/api/draft-notebooks/{nb_id}")
    assert r_dnb.status_code == 200 and r_dnb.json()["deleted_notes"] == 1
    r_trash2 = client.get("/api/draft-notes/trash")
    assert any(x["id"] == nb_id for x in r_trash2.json()["deleted_notebooks"])
    r_rnb = client.post(f"/api/draft-notes/trash/restore-notebook/{nb_id}")
    assert r_rnb.status_code == 200 and r_rnb.json()["restored_notes"] >= 1

    # 6. Auto-purge expired (>7 days) trash item
    with SessionLocal() as db:
        row = db.get(DraftNote, n2_id)
        assert row is not None
        row.deleted_at = local_now() - timedelta(days=8)
        db.commit()
    r_trash3 = client.get("/api/draft-notes/trash")
    assert r_trash3.status_code == 200
    assert all(x["id"] != n2_id for x in r_trash3.json()["deleted_notes"])
    with SessionLocal() as db:
        assert db.get(DraftNote, n2_id) is None


def test_mirror_match_enemy_soul_merge(client: TestClient):
    """Verify scraping Player A then mirror Player B backfills Enemy Souls without duplicate rows."""
    import json
    from datetime import datetime, timezone
    from backend.db.models import Match
    from backend.services.dashen_sync import (
        DashenSyncManager,
        is_dashen_row_already_saved,
    )

    mgr = DashenSyncManager()
    dt = datetime(2026, 12, 22, 13, 30, 0, tzinfo=timezone.utc)
    p_a = ["sp_shuten", "sp_zen_ungaikyo", "susanoo", "kotodama", "hakuzosu"]
    p_b = ["sp_menreiki", "sp_kaguya", "amaterasu", "sp_satori", "enma"]

    with SessionLocal() as db:
        # 1. Scrape from Player A's profile (captures Player A's ally_souls only)
        added1 = mgr._persist_parsed_records(
            db,
            [
                {
                    "id": "dashen-mirror-soul-a",
                    "source": "dashen_adb",
                    "started_at": dt.isoformat(),
                    "duration": 100,
                    "rank": "80星",
                    "result": "ally_win",
                    "ally_player": "玩家甲测试",
                    "enemy_player": "玩家乙测试",
                    "ally_lineup": p_a,
                    "enemy_lineup": p_b,
                    "ally_souls": ["招财猫", "共潜", "海月火玉", "魅妖", "地藏像"],
                    "enemy_souls": [],
                }
            ],
        )
        assert added1 == 1

        # 2. When later visiting Player B's profile, pre-tap dedup with require_player_souls=True allows backfill!
        assert is_dashen_row_already_saved(db, "玩家乙测试", "玩家甲测试", dt, require_player_souls=True) is False
        # Whereas Player A already has Souls so re-visiting Player A skips immediately
        assert is_dashen_row_already_saved(db, "玩家甲测试", "玩家乙测试", dt, require_player_souls=True) is True

        # 3. Scrape mirrored match from Player B's profile -> merges into enemy_souls with 0 duplicate inserts
        added2 = mgr._persist_parsed_records(
            db,
            [
                {
                    "id": "dashen-mirror-soul-b",
                    "source": "dashen_adb",
                    "started_at": dt.isoformat(),
                    "duration": 100,
                    "rank": "80星",
                    "result": "enemy_win",
                    "ally_player": "玩家乙测试",
                    "enemy_player": "玩家甲测试",
                    "ally_lineup": list(reversed(p_b)),  # different card order to verify ID alignment
                    "enemy_lineup": p_a,
                    "ally_souls": ["散件", "伤魂鸟", "针女", "火灵", "木魅"],
                    "enemy_souls": [],
                }
            ],
        )
        assert added2 == 0
        m = db.get(Match, "dashen-mirror-soul-a")
        assert m is not None
        rj = json.loads(m.raw_json)
        assert rj["ally_souls"] == ["招财猫", "共潜", "海月火玉", "魅妖", "地藏像"]
        # Aligned back to p_b order: [enma->散件, sp_satori->伤魂鸟, amaterasu->针女, sp_kaguya->火灵, sp_menreiki->木魅] reversed!
        assert rj["enemy_souls"] == ["木魅", "火灵", "针女", "伤魂鸟", "散件"]
        # Now Player B also has Souls -> future visits skip immediately
        assert is_dashen_row_already_saved(db, "玩家乙测试", "玩家甲测试", dt, require_player_souls=True) is True
