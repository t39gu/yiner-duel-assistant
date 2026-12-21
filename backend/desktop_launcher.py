"""Standalone desktop launcher for packaged Windows / macOS builds of 银耳斗技小助手.

Starts the local FastAPI backend on 127.0.0.1:8765, waits until /api/health responds,
and automatically opens the web UI in the user's default browser.
"""
from __future__ import annotations

import multiprocessing
import os
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path


def _write_crash_log(tb_text: str) -> Path:
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    log_dir = base / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "crash.log"
    try:
        log_path.write_text(tb_text, encoding="utf-8")
    except Exception:
        pass
    return log_path


def _open_browser_when_ready(url: str) -> None:
    health_url = f"{url}/api/health"
    for _ in range(90):
        try:
            with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                if resp.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.35)


def main() -> None:
    multiprocessing.freeze_support()
    try:
        # Default to clean client mode when launched as a frozen Windows executable
        if getattr(sys, "frozen", False) and "YYS_CLIENT_MODE" not in os.environ:
            os.environ["YYS_CLIENT_MODE"] = "1"

        import uvicorn
        from backend.config import settings
        from backend.main import app

        if getattr(sys, "frozen", False) and os.environ.get("YYS_CLIENT_MODE") == "1":
            settings.client_mode = True

        url = f"http://{settings.host}:{settings.port}"
        print("==============================================", flush=True)
        print("  银耳斗技小助手 已启动", flush=True)
        print(f"  本地地址: {url}", flush=True)
        print("  请保持此窗口开启，关闭窗口即退出助手。", flush=True)
        print("==============================================", flush=True)

        if os.environ.get("YYS_NO_BROWSER") != "1":
            threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()
        uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")
    except KeyboardInterrupt:
        pass
    except BaseException:
        tb_text = traceback.format_exc()
        log_path = _write_crash_log(tb_text)
        print("\n[启动失败] 银耳斗技小助手遇到异常：", flush=True)
        print(tb_text, flush=True)
        print(f"错误日志已保存至：{log_path}", flush=True)
        if os.environ.get("YYS_NO_PAUSE") != "1" and sys.stdin and sys.stdin.isatty():
            try:
                input("\n按回车键关闭窗口...")
            except Exception:
                pass
        sys.exit(1)


if __name__ == "__main__":
    main()
