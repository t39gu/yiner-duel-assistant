"""Standalone desktop launcher for packaged Windows / macOS builds of 银耳斗技小助手.

Starts the local FastAPI backend on 127.0.0.1:8765, waits until /api/health responds,
and automatically opens the web UI in the user's default browser.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from backend.config import settings
from backend.main import app


def _open_browser_when_ready(url: str) -> None:
    health_url = f"{url}/api/health"
    for _ in range(60):
        try:
            with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                if resp.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.35)


def main() -> None:
    # Default to clean client mode when launched as a frozen Windows executable
    if getattr(sys, "frozen", False) and "YYS_CLIENT_MODE" not in os.environ:
        os.environ["YYS_CLIENT_MODE"] = "1"
        settings.client_mode = True

    url = f"http://{settings.host}:{settings.port}"
    print("==============================================")
    print("  银耳斗技小助手 已启动")
    print(f"  本地地址: {url}")
    print("  请保持此窗口开启，关闭窗口即退出助手。")
    print("==============================================")

    threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()
