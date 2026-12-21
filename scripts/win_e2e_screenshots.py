"""Real Windows Edge E2E screenshot & console-error verifier (for GitHub Actions x64 Windows)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright


def main() -> None:
    out_dir = Path(os.environ.get("E2E_OUT_DIR", "e2e_artifacts"))
    out_dir.mkdir(parents=True, exist_ok=True)
    base_url = os.environ.get("E2E_URL", "http://127.0.0.1:8765")

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(base_url, wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out_dir / "01_live_recognition.png"))

        page.get_by_role("button", name="战报搜索").click()
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out_dir / "02_battle_search.png"))

        page.get_by_role("button", name="热门阵容").click()
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out_dir / "03_hot_lineups.png"))

        page.get_by_role("button", name="式神录").click()
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out_dir / "04_shikigami_catalog.png"))

        page.get_by_role("button", name="偏好").click()
        page.wait_for_timeout(1200)
        page.screenshot(path=str(out_dir / "05_settings_update.png"))

        browser.close()
        if errors:
            print(f"Frontend console pageerror: {errors}", file=sys.stderr)
            sys.exit(1)
        print("All 5 Windows Edge screenshots captured cleanly (0 console pageerrors)")


if __name__ == "__main__":
    main()
