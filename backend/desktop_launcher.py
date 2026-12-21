"""Standalone desktop launcher for packaged Windows / macOS builds of 银耳斗技小助手.

Starts the local FastAPI backend on 127.0.0.1:8765, waits until /api/health responds,
and automatically opens the web UI in the user's default browser.
"""
from __future__ import annotations

import os

# Prevent OpenBLAS / OpenMP thread-pool deadlocks on Windows ARM64 (UTM Prism) and low-core VMs
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import ctypes
import multiprocessing
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _configure_console_utf8() -> None:
    """Prevent UnicodeEncodeError (cp1252) on English/non-UTF8 Windows consoles."""
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _safe_print(msg: str) -> None:
    try:
        print(msg, flush=True)
    except Exception:
        try:
            print(msg.encode("ascii", "replace").decode("ascii"), flush=True)
        except Exception:
            pass


def _log_step(msg: str) -> None:
    _safe_print(msg)
    try:
        log_dir = _base_dir() / "data"
        log_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with (log_dir / "startup.log").open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _write_crash_log(tb_text: str) -> Path:
    log_dir = _base_dir() / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "crash.log"
    try:
        log_path.write_text(tb_text, encoding="utf-8")
    except Exception:
        pass
    return log_path


def _open_browser_when_ready(url: str) -> None:
    # Bypass system HTTP proxies (e.g. Clash/VPN) when probing local loopback 127.0.0.1
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    health_url = f"{url}/api/health"
    for _ in range(180):
        try:
            with opener.open(health_url, timeout=1.5) as resp:
                if resp.status == 200:
                    _log_step(f"[4/4] 服务已就绪！正在打开浏览器：{url}")
                    if os.environ.get("YYS_NO_BROWSER") != "1":
                        webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.35)


def main() -> None:
    multiprocessing.freeze_support()
    _configure_console_utf8()

    try:
        log_dir = _base_dir() / "data"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "startup.log").write_text("", encoding="utf-8")
    except Exception:
        pass

    _log_step("==============================================")
    _log_step("  银耳斗技小助手 正在启动，请稍候...")
    _log_step("  (首次启动可能需要几秒钟，请勿关闭此窗口)")
    _log_step("==============================================")

    try:
        # Default to clean client mode when launched as a frozen Windows executable
        if getattr(sys, "frozen", False) and "YYS_CLIENT_MODE" not in os.environ:
            os.environ["YYS_CLIENT_MODE"] = "1"

        _log_step("[1/4] 正在加载本地服务组件...")
        import uvicorn
        from backend.config import settings

        if getattr(sys, "frozen", False) and os.environ.get("YYS_CLIENT_MODE") == "1":
            settings.client_mode = True

        _log_step("[2/4] 正在初始化应用模块...")
        from backend.main import app

        url = f"http://{settings.host}:{settings.port}"
        _log_step(f"[3/4] 正在启动本地服务：{url}")

        threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()
        uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")
    except KeyboardInterrupt:
        pass
    except BaseException:
        tb_text = traceback.format_exc()
        log_path = _write_crash_log(tb_text)
        _log_step("\n[启动失败] 银耳斗技小助手遇到异常：")
        _safe_print(tb_text)
        _log_step(f"错误日志已保存至：{log_path}")
        if os.environ.get("YYS_NO_PAUSE") != "1" and sys.stdin and sys.stdin.isatty():
            try:
                input("\nPress Enter to exit / 按回车键关闭窗口...")
            except Exception:
                pass
        sys.exit(1)


if __name__ == "__main__":
    main()
