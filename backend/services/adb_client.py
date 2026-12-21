"""MuMu ADB client with port auto-discovery, auto-reconnect, UIAutomator XML parsing, and screencap.

Strictly read-only on game apps; tap/swipe helpers are ONLY invoked for NetEase Dashen (com.netease.gl).
"""
from __future__ import annotations

import os
import platform
import re
import socket
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from backend.config import RAW_DUMPS_DIR, detect_adb_binary, settings

_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


@dataclass
class UINode:
    text: str
    content_desc: str
    resource_id: str
    class_name: str
    bounds: tuple[int, int, int, int]
    clickable: bool

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def label(self) -> str:
        return self.text or self.content_desc


class ADBError(RuntimeError):
    pass


class MuMuADBClient:
    """Wrapper over MuMu bundled ADB / platform-tools ADB."""

    def __init__(self, adb_path: Optional[str] = None, default_port: int = 16384):
        self.adb_path = adb_path or detect_adb_binary()
        self.port = default_port

    @property
    def serial(self) -> str:
        return f"127.0.0.1:{self.port}"

    def is_adb_available(self) -> bool:
        try:
            res = subprocess.run(
                [self.adb_path, "version"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=_SUBPROCESS_FLAGS,
            )
            return res.returncode == 0
        except Exception:
            return False

    @staticmethod
    def _query_mumutool_instances() -> list[dict[str, Any]]:
        """Read exact MuMu instance names & ADB ports via macOS `mumutool` or Windows `MuMuManager.exe` (read-only)."""
        import json as _json

        system = platform.system()
        if system == "Windows":
            mgr_paths: list[str] = []
            for drive in ("C:", "D:", "E:", "F:"):
                mgr_paths.extend([
                    rf"{drive}\Program Files\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe",
                    rf"{drive}\Program Files\Netease\MuMu Player 12\shell\MuMuManager.exe",
                    rf"{drive}\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\MuMuManager.exe",
                    rf"{drive}\MuMuPlayer-12.0\shell\MuMuManager.exe",
                ])
            mgr = next((p for p in mgr_paths if Path(p).exists()), None)
            if not mgr:
                return []
            try:
                res = subprocess.run(
                    [mgr, "info", "-v", "all"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    creationflags=_SUBPROCESS_FLAGS,
                )
                if res.returncode != 0 or not res.stdout.strip():
                    return []
                payload = _json.loads(res.stdout)
                items = (
                    list(payload.values())
                    if isinstance(payload, dict) and all(isinstance(v, dict) for v in payload.values())
                    else ([payload] if isinstance(payload, dict) else (payload if isinstance(payload, list) else []))
                )
                out: list[dict[str, Any]] = []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    is_running = bool(item.get("is_process_started")) or bool(item.get("is_android_started")) or str(item.get("player_state", "")).lower() == "start_finished"
                    port = item.get("adb_port")
                    if port and is_running:
                        idx_val = int(item.get("index", 0))
                        out.append(
                            {
                                "index": idx_val,
                                "name": str(item.get("name") or f"MuMu #{idx_val}"),
                                "port": int(port),
                                "state": "running",
                            }
                        )
                out.sort(key=lambda x: x["index"])
                return out
            except Exception:
                return []

        tool_paths = [
            "/Applications/MuMuPlayer.app/Contents/MacOS/mumutool",
            "/Applications/MuMuEmulator.app/Contents/MacOS/mumutool",
        ]
        tool = next((p for p in tool_paths if Path(p).exists()), None)
        if not tool:
            return []
        try:
            res = subprocess.run([tool, "info", "all"], capture_output=True, text=True, timeout=4.0)
            if res.returncode != 0 or not res.stdout:
                return []
            payload = _json.loads(res.stdout)
            results = (payload.get("return") or {}).get("results") or []
            out = []
            for item in results:
                port = item.get("adb_port")
                state = str(item.get("state", ""))
                if port and state == "running":
                    out.append(
                        {
                            "index": int(item.get("index", 0)),
                            "name": str(item.get("name") or f"MuMu #{item.get('index', 0)}"),
                            "port": int(port),
                            "state": state,
                        }
                    )
            out.sort(key=lambda x: x["index"])
            return out
        except Exception:
            return []

    @classmethod
    def list_mumu_instances(cls) -> list[dict[str, Any]]:
        """List all running MuMu emulator instances with window name, ADB port, and foreground app label."""
        instances = cls._query_mumutool_instances()
        if not instances:
            probe = cls()
            open_ports = probe.scan_mumu_ports()
            for idx, p in enumerate(open_ports):
                if p == 5555 and any(op >= 16384 for op in open_ports):
                    continue
                instances.append(
                    {
                        "index": (p - 16384) // 32 if p >= 16384 else idx,
                        "name": f"MuMu #{(p - 16384) // 32}" if p >= 16384 else f"模拟器 ({p})",
                        "port": p,
                        "state": "running",
                    }
                )

        enriched: list[dict[str, Any]] = []
        for inst in instances:
            port = int(inst["port"])
            pkg = ""
            app_label = ""
            try:
                c = cls(default_port=port)
                ok, _ = c.connect(port)
                if ok:
                    pkg = c.get_current_focus().get("package", "")
                    if pkg.startswith("com.netease.onmyoji"):
                        app_label = "阴阳师"
                    elif pkg.startswith("com.netease.gl"):
                        app_label = "网易大神"
            except Exception:
                pass
            enriched.append(
                {
                    "index": inst["index"],
                    "name": inst["name"],
                    "port": port,
                    "foreground_package": pkg,
                    "app_label": app_label,
                }
            )
        return enriched

    def scan_mumu_ports(self, extra_ports: Optional[list[int]] = None) -> list[int]:
        """Scan MuMu instances via mumutool + standard MuMu 12 ports (16384, +32 step) and 5555."""
        ports: list[int] = [int(i["port"]) for i in self._query_mumutool_instances()]
        for p in settings.adb_default_ports:
            if p not in ports:
                ports.append(p)
        # Also probe MuMu multi-instance range up to instance 7
        for idx in range(8):
            p = 16384 + idx * 32
            if p not in ports:
                ports.append(p)
        if extra_ports:
            for p in extra_ports:
                if p not in ports:
                    ports.append(p)

        open_ports: list[int] = []
        for p in ports:
            try:
                with socket.create_connection(("127.0.0.1", p), timeout=0.15):
                    open_ports.append(p)
            except OSError:
                pass
        return open_ports

    def _run(self, args: list[str], timeout: float = 15.0, text: bool = True) -> subprocess.CompletedProcess:
        cmd = [self.adb_path, *args]
        return subprocess.run(cmd, capture_output=True, text=text, timeout=timeout, creationflags=_SUBPROCESS_FLAGS)

    def connect(self, port: Optional[int] = None) -> tuple[bool, str]:
        if port is not None:
            self.port = int(port)
        try:
            res = self._run(["connect", self.serial], timeout=8.0)
            out = (res.stdout or "") + (res.stderr or "")
            if "connected to" in out.lower() or "already connected" in out.lower():
                return True, out.strip()
            return False, out.strip() or f"无法连接 {self.serial}"
        except Exception as exc:
            return False, str(exc)

    def reconnect(self) -> tuple[bool, str]:
        try:
            self._run(["disconnect", self.serial], timeout=5.0)
        except Exception:
            pass
        time.sleep(0.3)
        return self.connect(self.port)

    def list_devices(self) -> list[dict[str, str]]:
        try:
            res = self._run(["devices"], timeout=8.0)
            devices: list[dict[str, str]] = []
            for line in (res.stdout or "").splitlines()[1:]:
                line = line.strip()
                if not line:
                    continue
                parts = line.split()
                if len(parts) >= 2:
                    devices.append({"serial": parts[0], "state": parts[1]})
            return devices
        except Exception:
            return []

    def is_connected(self) -> bool:
        for d in self.list_devices():
            if d["serial"] == self.serial and d["state"] == "device":
                return True
        return False

    def shell(self, cmd_args: list[str], timeout: float = 15.0, retry_offline: bool = True) -> str:
        res = self._run(["-s", self.serial, "shell", *cmd_args], timeout=timeout)
        stderr = (res.stderr or "").strip()
        if retry_offline and ("offline" in stderr.lower() or "not found" in stderr.lower()):
            ok, _ = self.reconnect()
            if ok:
                res = self._run(["-s", self.serial, "shell", *cmd_args], timeout=timeout)
                stderr = (res.stderr or "").strip()
        if res.returncode != 0 and ("offline" in stderr.lower() or "not found" in stderr.lower()):
            raise ADBError(f"ADB 执行失败 ({self.serial}): {stderr}")
        return res.stdout or ""

    def get_current_focus(self) -> dict[str, str]:
        """Return currently focused Android package & activity."""
        out = self.shell(["dumpsys", "window"], timeout=10.0)
        pkg, activity = "", ""
        for line in out.splitlines():
            if "mCurrentFocus=" in line or "mFocusedApp=" in line:
                m = re.search(r"([a-zA-Z0-9_.]+)/([a-zA-Z0-9_.$]+)", line)
                if m:
                    pkg, activity = m.group(1), m.group(2)
                    if "mCurrentFocus=" in line:
                        break
        return {"package": pkg, "activity": activity}

    @classmethod
    def resolve_port_for_package(cls, preferred_port: int, package_prefix: str) -> int:
        """Auto-select the open MuMu ADB port currently running the requested app (multi-instance friendly)."""
        probe = cls(default_port=preferred_port)
        open_ports = probe.scan_mumu_ports()
        if not open_ports:
            return preferred_port
        candidates = [preferred_port] + [p for p in open_ports if p != preferred_port]
        candidates = [p for p in candidates if p in open_ports]
        for p in candidates:
            try:
                c = cls(default_port=p)
                ok, _ = c.connect(p)
                if not ok:
                    continue
                focus = c.get_current_focus()
                if focus.get("package", "").startswith(package_prefix):
                    return p
            except Exception:
                continue
        return candidates[0] if candidates else preferred_port

    def is_package_installed(self, package: str) -> bool:
        out = self.shell(["pm", "list", "packages", package], timeout=10.0)
        return f"package:{package}" in out

    def launch_dashen(self) -> str:
        """Bring NetEase Dashen (com.netease.gl) to foreground."""
        return self.shell(["am", "start", "-n", settings.dashen_activity], timeout=10.0)

    def ensure_dashen_foreground(self) -> bool:
        """Safety guard: confirm NetEase Dashen is foreground before any Dashen UI tap/swipe."""
        focus = self.get_current_focus()
        return focus.get("package") == settings.dashen_package

    def tap_dashen(self, x: int, y: int) -> None:
        """Tap ONLY when NetEase Dashen is the active foreground app (never tap Onmyoji game!)."""
        if not self.ensure_dashen_foreground():
            raise ADBError("安全拦截：当前前台并非网易大神，拒绝执行任何点击操作。")
        self.shell(["input", "tap", str(int(x)), str(int(y))], timeout=10.0)

    def swipe_dashen(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 450) -> None:
        """Swipe ONLY when NetEase Dashen is the active foreground app."""
        if not self.ensure_dashen_foreground():
            raise ADBError("安全拦截：当前前台并非网易大神，拒绝执行滑动操作。")
        self.shell(
            ["input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(duration_ms))],
            timeout=10.0,
        )

    def key_back_dashen(self) -> None:
        if not self.ensure_dashen_foreground():
            raise ADBError("安全拦截：当前前台并非网易大神，拒绝返回操作。")
        self.shell(["input", "keyevent", "4"], timeout=10.0)

    def dump_ui_xml(self, save_name: Optional[str] = None) -> tuple[str, list[UINode]]:
        """Run uiautomator dump (with 1 retry on empty WebView dump) and parse visible UI nodes."""
        remote_path = "/sdcard/yiner_duel_uidump.xml"
        xml_text = ""
        for attempt in range(2):
            self.shell(["rm", "-f", remote_path], timeout=8.0)
            self.shell(["uiautomator", "dump", remote_path], timeout=20.0)
            xml_text = self.shell(["cat", remote_path], timeout=15.0)
            if xml_text and "<hierarchy" in xml_text:
                break
            if attempt == 0:
                time.sleep(0.8)
        if save_name:
            out_path = RAW_DUMPS_DIR / f"{save_name}.xml"
            out_path.write_text(xml_text, encoding="utf-8", errors="ignore")
        nodes = self.parse_ui_xml(xml_text)
        return xml_text, nodes

    @staticmethod
    def parse_ui_xml(xml_text: str) -> list[UINode]:
        nodes: list[UINode] = []
        if not xml_text or "<hierarchy" not in xml_text:
            return nodes
        try:
            start = xml_text.index("<hierarchy")
            root = ET.fromstring(xml_text[start:])
        except Exception:
            return nodes

        for el in root.iter("node"):
            text = (el.attrib.get("text") or "").strip()
            desc = (el.attrib.get("content-desc") or "").strip()
            rid = (el.attrib.get("resource-id") or "").strip()
            cls = (el.attrib.get("class") or "").strip()
            clickable = (el.attrib.get("clickable") or "false").lower() == "true"
            bounds_str = el.attrib.get("bounds") or "[0,0][0,0]"
            m = BOUNDS_RE.match(bounds_str)
            bounds = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))) if m else (0, 0, 0, 0)
            if text or desc or rid:
                nodes.append(
                    UINode(
                        text=text,
                        content_desc=desc,
                        resource_id=rid,
                        class_name=cls,
                        bounds=bounds,
                        clickable=clickable,
                    )
                )
        return nodes

    def screencap_png(self, save_name: Optional[str] = None) -> bytes:
        """Capture PNG screenshot bytes from MuMu via adb exec-out screencap -p."""
        res = self._run(["-s", self.serial, "exec-out", "screencap", "-p"], timeout=15.0, text=False)
        if res.returncode != 0 or not res.stdout:
            ok, _ = self.reconnect()
            if ok:
                res = self._run(["-s", self.serial, "exec-out", "screencap", "-p"], timeout=15.0, text=False)
        if res.returncode != 0 or not res.stdout:
            raise ADBError(f"ADB 截屏失败 ({self.serial})")
        data = bytes(res.stdout)
        if save_name:
            (RAW_DUMPS_DIR / f"{save_name}.png").write_bytes(data)
        return data

    def detect_dashen_login_status(self) -> dict[str, object]:
        """Inspect current MuMu connection & NetEase Dashen login status (read-only, only reports logged_in/not_logged_in/unknown)."""
        adb_ok = self.is_adb_available()
        open_ports = self.scan_mumu_ports([self.port])
        connected = self.is_connected()
        if not connected and self.port in open_ports:
            connected, _ = self.connect(self.port)

        if not connected:
            return {
                "adb_available": adb_ok,
                "adb_path": self.adb_path,
                "port": self.port,
                "open_ports": open_ports,
                "connected": False,
                "dashen_installed": False,
                "foreground_package": "",
                "foreground_activity": "",
                "dashen_login_status": "unknown",
                "message": "未连接到 MuMu ADB，请先启动 MuMu 并在设置中开启 ADB 本地连接。",
            }

        installed = self.is_package_installed(settings.dashen_package)
        focus = self.get_current_focus()
        login_status = "unknown"
        msg = "已连接 MuMu ADB。"

        if not installed:
            msg = "MuMu 中未检测到网易大神（com.netease.gl）。"
        elif focus.get("package") == settings.dashen_package:
            try:
                _, nodes = self.dump_ui_xml()
                joined = " ".join(n.label for n in nodes)
                login_prompts = ["一键登录", "手机号登录", "验证码登录", "立即登录", "登录网易大神", "请先登录"]
                logged_in_markers = ["斗技排行", "个人战绩", "斗技阵容", "大神专属工具", "斗技排行榜", "战绩", "玩必备"]
                if any(k in joined for k in login_prompts):
                    login_status = "not_logged_in"
                    msg = "检测到网易大神登录页面，请在 MuMu 内手动登录。"
                elif any(k in joined for k in logged_in_markers):
                    login_status = "logged_in"
                    msg = "已连接 MuMu，网易大神已登录且处于阴阳师相关界面。"
                else:
                    login_status = "logged_in"
                    msg = f"已连接 MuMu，网易大神当前页面：{focus.get('activity', '')}"
            except Exception as exc:
                msg = f"已连接 MuMu，但读取页面控件失败：{exc}"
        else:
            msg = f"已连接 MuMu（当前前台：{focus.get('package') or '桌面'}），可点击同步切到网易大神。"

        return {
            "adb_available": adb_ok,
            "adb_path": self.adb_path,
            "port": self.port,
            "open_ports": open_ports,
            "connected": True,
            "dashen_installed": installed,
            "foreground_package": focus.get("package", ""),
            "foreground_activity": focus.get("activity", ""),
            "dashen_login_status": login_status,
            "message": msg,
        }


def clear_raw_dumps() -> int:
    """Delete local raw XML/PNG troubleshooting dumps (PLAN v0.4 §3: 可一键清)."""
    count = 0
    if RAW_DUMPS_DIR.exists():
        for p in RAW_DUMPS_DIR.iterdir():
            if p.is_file():
                p.unlink(missing_ok=True)
                count += 1
    return count
