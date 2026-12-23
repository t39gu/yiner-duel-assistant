"""Application preferences & Admin authentication endpoints."""
from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any, Optional
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import settings as app_settings
from backend.db.database import get_db
from backend.services.settings_service import get_all_settings, get_setting, update_settings_bulk

router = APIRouter(tags=["settings"])

DEFAULT_ADMIN_USER = "admin"
DEFAULT_ADMIN_PASS = os.environ.get("YYS_ADMIN_PASSWORD", "admin123")


def _admin_password(db: Session) -> str:
    return str(get_setting(db, "admin_password", DEFAULT_ADMIN_PASS) or DEFAULT_ADMIN_PASS)


def _issue_admin_token(password: str) -> str:
    return hashlib.sha256(f"yys-admin-token::{password}".encode("utf-8")).hexdigest()


def require_admin(
    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
    db: Session = Depends(get_db),
) -> bool:
    """FastAPI dependency enforcing admin-only access (blocked in client_mode or without valid token)."""
    if app_settings.client_mode:
        raise HTTPException(status_code=403, detail="当前为普通客户端模式，仅管理员可执行此操作")
    expected_tok = _issue_admin_token(_admin_password(db))
    if not x_admin_token or not hmac.compare_digest(x_admin_token, expected_tok):
        raise HTTPException(status_code=403, detail="仅管理员有权限执行此操作，请先登录管理员账号")
    return True


class SettingsUpdateReq(BaseModel):
    updates: dict[str, Any]


class AdminLoginReq(BaseModel):
    username: str = "admin"
    password: str


class AdminVerifyReq(BaseModel):
    token: str


@router.get("/api/settings")
def api_get_settings(db: Session = Depends(get_db)):
    data = get_all_settings(db)
    data.pop("admin_password", None)
    return data


@router.put("/api/settings")
def api_update_settings(req: SettingsUpdateReq, db: Session = Depends(get_db)):
    return update_settings_bulk(db, req.updates)


@router.post("/api/admin/login")
def api_admin_login(req: AdminLoginReq, db: Session = Depends(get_db)):
    expected = _admin_password(db)
    user_ok = hmac.compare_digest(req.username.strip().lower(), DEFAULT_ADMIN_USER)
    pass_ok = hmac.compare_digest(req.password, expected)
    if not (user_ok and pass_ok):
        raise HTTPException(status_code=401, detail="管理员账号或密码错误")
    return {"ok": True, "is_admin": True, "token": _issue_admin_token(expected)}


@router.post("/api/admin/verify")
def api_admin_verify(req: AdminVerifyReq, db: Session = Depends(get_db)):
    expected_tok = _issue_admin_token(_admin_password(db))
    ok = hmac.compare_digest(req.token or "", expected_tok)
    return {"ok": ok, "is_admin": ok}
