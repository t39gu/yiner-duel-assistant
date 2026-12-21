"""Persistent app settings helper backed by app_setting table."""
from __future__ import annotations

import json
from typing import Any
from sqlalchemy.orm import Session

from backend.db.models import AppSetting
from backend.db.seed import DEFAULT_SETTINGS


def get_setting(db: Session, key: str, default: Any = None) -> Any:
    row = db.get(AppSetting, key)
    if row is None:
        return DEFAULT_SETTINGS.get(key, default)
    try:
        return json.loads(row.value_json)
    except Exception:
        return DEFAULT_SETTINGS.get(key, default)


def set_setting(db: Session, key: str, value: Any) -> Any:
    payload = json.dumps(value, ensure_ascii=False)
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value_json=payload))
    else:
        row.value_json = payload
    db.commit()
    return value


INTERNAL_SETTING_KEYS = {
    "dashen_player_watermarks",
    "applied_bundle_version",
    "applied_bundle_at",
}


def get_all_settings(db: Session) -> dict[str, Any]:
    result = dict(DEFAULT_SETTINGS)
    for row in db.query(AppSetting).all():
        if row.key in INTERNAL_SETTING_KEYS:
            continue
        try:
            result[row.key] = json.loads(row.value_json)
        except Exception:
            pass
    return result


def update_settings_bulk(db: Session, updates: dict[str, Any]) -> dict[str, Any]:
    for key, value in updates.items():
        if key in INTERNAL_SETTING_KEYS:
            continue
        payload = json.dumps(value, ensure_ascii=False)
        row = db.get(AppSetting, key)
        if row is None:
            db.add(AppSetting(key=key, value_json=payload))
        else:
            row.value_json = payload
    db.commit()
    return get_all_settings(db)
