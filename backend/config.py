"""Application configuration for YYS Duel Assistant."""
from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


IS_FROZEN = bool(getattr(sys, "frozen", False))
if IS_FROZEN:
    # PyInstaller frozen bundle: keep mutable `data/` beside the executable, read-only assets in `_MEIPASS`
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    BUNDLE_ROOT = PROJECT_ROOT

DATA_DIR = PROJECT_ROOT / "data"
RAW_DUMPS_DIR = DATA_DIR / "raw_dumps"
ICONS_DIR = DATA_DIR / "icons"
ICONS_BATTLE_DIR = DATA_DIR / "icons_battle"
ICONS_SKINS_DIR = DATA_DIR / "icons_skins"
ICONS_SOULS_DIR = DATA_DIR / "icons_souls"
MODELS_DIR = DATA_DIR / "models"
RELEASES_DIR = DATA_DIR / "releases"
DB_PATH = DATA_DIR / "yiner_duel.db"

for _d in (DATA_DIR, RAW_DUMPS_DIR, ICONS_DIR, ICONS_BATTLE_DIR, ICONS_SKINS_DIR, ICONS_SOULS_DIR, MODELS_DIR, RELEASES_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def detect_adb_binary() -> str:
    """Auto-detect MuMu bundled adb or system adb across macOS and Windows."""
    env_adb = os.environ.get("YYS_ADB_PATH")
    if env_adb and Path(env_adb).exists():
        return env_adb

    system = platform.system()
    candidates: list[str] = []
    if system == "Darwin":
        candidates.extend([
            "/Applications/MuMuPlayer.app/Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb",
            "/Applications/MuMuPlayer.app/Contents/MacOS/tools/adb",
            str(Path.home() / "Library/Android/sdk/platform-tools/adb"),
        ])
    elif system == "Windows":
        # Check local bundled adb first (if shipped beside the .exe)
        candidates.extend([
            str(PROJECT_ROOT / "tools" / "adb.exe"),
            str(BUNDLE_ROOT / "tools" / "adb.exe"),
        ])
        for drive in ("C:", "D:", "E:", "F:"):
            candidates.extend([
                rf"{drive}\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
                rf"{drive}\Program Files\Netease\MuMu Player 12\shell\adb.exe",
                rf"{drive}\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
                rf"{drive}\MuMuPlayer-12.0\shell\adb.exe",
                rf"{drive}\Program Files\Netease\MuMu\emulator\nemu\vmonitor\bin\adb_server.exe",
            ])

    for candidate in candidates:
        if Path(candidate).exists():
            return candidate

    which_adb = shutil.which("adb")
    if which_adb:
        return which_adb
    return candidates[0] if candidates else "adb"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="YYS_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8765
    db_path: Path = DB_PATH
    client_mode: bool = IS_FROZEN  # True in distributed Windows client builds (hides admin login)

    # MuMu ADB settings
    adb_path: str = detect_adb_binary()
    adb_default_ports: list[int] = [16384, 16416, 16448, 16480, 5555]
    dashen_package: str = "com.netease.gl"
    dashen_activity: str = "com.netease.gl/.ui.activity.welcome.WelcomeActivity"

    # Rate limits & circuit breaker defaults (PLAN v0.4 §1.3)
    sync_min_delay_sec: float = 3.0
    sync_max_delay_sec: float = 5.0
    sync_daily_action_limit: int = 300
    sync_default_top_n: int = 10

    # Ollama settings (PLAN v0.4 §5)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_primary_model: str = "qwen3.6:35b-a3b"
    ollama_fast_model: str = "qwen3:8b"
    ollama_embed_model: str = "bge-m3"
    ollama_enabled: bool = False  # Default off per plan ("默认不自动调用")

    # Recognition defaults
    recognition_interval_ms: int = 500
    current_season: str = "2026-S4"


settings = Settings()
