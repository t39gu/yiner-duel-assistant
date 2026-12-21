"""Real-time screen recognition REST & WebSocket endpoints (P3)."""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.db.database import SessionLocal, get_db
from backend.services.adb_client import ADBError, MuMuADBClient
from backend.services.recognition import recognition_engine
from backend.services.settings_service import get_setting

router = APIRouter(tags=["recognition"])


class StartRecognitionReq(BaseModel):
    source_mode: str = "browser_share"  # browser_share | adb_screencap


class ManualSlotReq(BaseModel):
    side: str  # ally | enemy
    kind: str = "pick"  # pick | ban
    index: int = 0
    shikigami_id: Optional[str] = None
    calibrate_from_frame: bool = True


class FrameReq(BaseModel):
    image_base64: str


class AdbSnapReq(BaseModel):
    port: Optional[int] = None


class SaveMatchReq(BaseModel):
    result: str = "ally_win"  # ally_win | enemy_win | unknown
    rank: str = "名士"
    server: str = "实时录屏"
    notes: str = ""


@router.get("/api/recognition/state")
def get_recognition_state():
    return recognition_engine.get_state_snapshot()


@router.post("/api/recognition/start")
def start_recognition(req: StartRecognitionReq):
    recognition_engine.start(source_mode=req.source_mode)
    return recognition_engine.get_state_snapshot()


@router.post("/api/recognition/stop")
def stop_recognition():
    recognition_engine.stop()
    return recognition_engine.get_state_snapshot()


@router.post("/api/recognition/reset")
def reset_recognition():
    recognition_engine.reset_board()
    return recognition_engine.get_state_snapshot()


@router.post("/api/recognition/slot")
def manual_override_slot(req: ManualSlotReq):
    if req.side not in ("ally", "enemy") or req.kind not in ("pick", "ban"):
        raise HTTPException(status_code=400, detail="side 必须是 ally/enemy，kind 必须是 pick/ban")
    res = recognition_engine.manual_set_slot(
        side=req.side,
        kind=req.kind,
        index=req.index,
        shikigami_id=req.shikigami_id,
        calibrate_from_frame=req.calibrate_from_frame,
    )
    return {**res, "state": recognition_engine.get_state_snapshot()}


@router.post("/api/recognition/frame")
def ingest_single_frame(req: FrameReq, db: Session = Depends(get_db)):
    roi_preset = get_setting(db, "roi_preset")
    try:
        return recognition_engine.process_base64_frame(req.image_base64, roi_preset)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"图像解析失败：{exc}")


@router.get("/api/recognition/mumu-instances")
def list_mumu_instances():
    """List all currently running MuMu emulator instances (window name, ADB port, foreground app)."""
    return {"instances": MuMuADBClient.list_mumu_instances()}


@router.get("/api/recognition/mumu-preview")
def get_mumu_preview(port: Optional[int] = None, db: Session = Depends(get_db)):
    """Read-only MuMu ADB screen preview (uses explicit port if selected, else auto-picks Onmyoji instance)."""
    import cv2
    import numpy as np
    from backend.services.recognition import encode_preview_jpeg

    pref_port = int(get_setting(db, "adb_port", 16384))
    target_port = int(port) if port is not None else MuMuADBClient.resolve_port_for_package(pref_port, "com.netease.onmyoji")
    client = MuMuADBClient(default_port=target_port)
    try:
        if not client.is_connected():
            ok, msg = client.connect(target_port)
            if not ok:
                raise ADBError(msg)
        png_bytes = client.screencap_png()
        arr = np.frombuffer(png_bytes, np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None:
            raise ADBError("MuMu 画面解码失败")
        focus = client.get_current_focus()
        return {
            "ok": True,
            "port": target_port,
            "width": int(bgr.shape[1]),
            "height": int(bgr.shape[0]),
            "foreground_package": focus.get("package", ""),
            "preview_jpeg": encode_preview_jpeg(bgr),
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"连接 MuMu 模拟器失败（端口 {target_port}）：{exc}")


@router.post("/api/recognition/adb-snap")
def ingest_adb_screencap(req: Optional[AdbSnapReq] = None, port: Optional[int] = None, db: Session = Depends(get_db)):
    """Primary macOS-friendly read-only capture via MuMu ADB screencap (returns live preview + BP state)."""
    pref_port = int(get_setting(db, "adb_port", 16384))
    explicit_port = (req.port if req and req.port is not None else None) or port
    target_port = (
        int(explicit_port)
        if explicit_port is not None
        else MuMuADBClient.resolve_port_for_package(pref_port, "com.netease.onmyoji")
    )
    roi_preset = get_setting(db, "roi_preset")
    client = MuMuADBClient(default_port=target_port)
    try:
        if not client.is_connected():
            ok, msg = client.connect(target_port)
            if not ok:
                raise ADBError(msg)
        png_bytes = client.screencap_png()
        return recognition_engine.process_frame_bytes(png_bytes, roi_preset, include_preview=True)
    except Exception as exc:
        disc = recognition_engine.handle_capture_disconnect(str(exc))
        if disc.get("disconnected") and disc.get("state"):
            return {
                **disc["state"],
                "mumu_disconnected": True,
                "disconnect_reason": f"MuMu 连接断开（端口 {target_port}）：{exc}",
            }
        raise HTTPException(status_code=503, detail=f"MuMu 画面截取失败（端口 {target_port}）：{exc}")


@router.post("/api/recognition/save-match")
def save_live_match(req: SaveMatchReq, db: Session = Depends(get_db)):
    season = str(get_setting(db, "current_season", "2026-S4"))
    res = recognition_engine.save_current_match(
        db=db,
        result=req.result,
        rank=req.rank,
        server=req.server,
        season=season,
        notes=req.notes,
    )
    if not res.get("saved"):
        raise HTTPException(status_code=400, detail=res.get("error", "保存失败"))
    return {**res, "state": recognition_engine.get_state_snapshot()}


@router.websocket("/ws/recognize")
async def ws_recognize(websocket: WebSocket):
    """WebSocket stream receiving 0.5s canvas frames from browser getDisplayMedia."""
    await websocket.accept()
    try:
        await websocket.send_json({"type": "state", "data": recognition_engine.get_state_snapshot()})
        while True:
            raw_msg = await websocket.receive_text()
            try:
                msg = json.loads(raw_msg)
            except Exception:
                await websocket.send_json({"type": "error", "message": "无效 JSON 消息"})
                continue

            msg_type = msg.get("type", "frame")
            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
            elif msg_type == "frame":
                img_b64 = msg.get("image") or msg.get("image_base64")
                if not img_b64:
                    continue
                with SessionLocal() as db:
                    roi_preset = get_setting(db, "roi_preset")
                try:
                    state = recognition_engine.process_base64_frame(img_b64, roi_preset)
                    await websocket.send_json({"type": "state", "data": state})
                except Exception as exc:
                    await websocket.send_json({"type": "error", "message": f"帧解析失败: {exc}"})
            elif msg_type == "get_state":
                await websocket.send_json({"type": "state", "data": recognition_engine.get_state_snapshot()})
    except WebSocketDisconnect:
        pass
