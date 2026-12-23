"""SQLAlchemy ORM models matching PLAN-v0.4.md §3 data schema."""
from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db.database import Base


def local_now() -> datetime:
    """Return current time in the computer's local timezone."""
    return datetime.now().astimezone()


def to_local_iso(dt: datetime | None) -> str | None:
    """Serialize datetime to ISO-8601 string in the computer's local timezone."""
    if dt is None:
        return None
    local_tz = datetime.now().astimezone().tzinfo
    if dt.tzinfo is None:
        return dt.replace(tzinfo=local_tz).isoformat()
    return dt.astimezone(local_tz).isoformat()


# Alias kept for compatibility; now strictly computer-local time
utcnow = local_now


class Shikigami(Base):
    """shikigami(id, name, aliases_json, icon_path, role)"""

    __tablename__ = "shikigami"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    rarity: Mapped[str] = mapped_column(String(16), default="SSR", nullable=False)  # SP/SSR/SR/R/ONMYOJI
    aliases_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    icon_path: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    role: Mapped[str] = mapped_column(String(64), default="输出", nullable=False)
    color_hex: Mapped[str] = mapped_column(String(16), default="#6366f1", nullable=False)
    in_pool: Mapped[int] = mapped_column(Integer, default=1, nullable=False)  # user's own shikigami pool
    release_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # higher = newer release


class Match(Base):
    """match(id, source, imported_at, started_at, season, server, mode, rank, result, duration, raw_json)"""

    __tablename__ = "match"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # dashen_adb | live_screen | manual_import | seed_demo
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    season: Mapped[str] = mapped_column(String(32), default="2026-S4", nullable=False, index=True)
    server: Mapped[str] = mapped_column(String(64), default="全服", nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(32), default="斗技", nullable=False)
    rank: Mapped[str] = mapped_column(String(32), default="名士", nullable=False, index=True)
    result: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # ally_win | enemy_win | unknown
    duration: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ban_env: Mapped[str] = mapped_column(String(128), default="无Ban", nullable=False, index=True)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    raw_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)

    draft_actions: Mapped[list["DraftAction"]] = relationship(
        back_populates="match", cascade="all, delete-orphan", order_by="DraftAction.step"
    )
    players: Mapped[list["MatchPlayer"]] = relationship(
        back_populates="match", cascade="all, delete-orphan"
    )


class DraftAction(Base):
    """draft_action(match_id, step, side, action[pick|ban], shikigami_id, confidence, source)"""

    __tablename__ = "draft_action"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[str] = mapped_column(String(64), ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    step: Mapped[int] = mapped_column(Integer, nullable=False)  # 0..11 (0-1 ban, 2-11 picks)
    side: Mapped[str] = mapped_column(String(16), nullable=False)  # ally | enemy
    action: Mapped[str] = mapped_column(String(16), nullable=False)  # pick | ban
    shikigami_id: Mapped[str] = mapped_column(String(64), ForeignKey("shikigami.id"), nullable=False, index=True)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)

    match: Mapped["Match"] = relationship(back_populates="draft_actions")

    __table_args__ = (
        Index("ix_draft_match_step", "match_id", "step"),
    )


class MatchPlayer(Base):
    """match_player(match_id, side, player_id_hash, onmyoji_id, lineup_json)"""

    __tablename__ = "match_player"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[str] = mapped_column(String(64), ForeignKey("match.id", ondelete="CASCADE"), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(16), nullable=False)  # ally | enemy
    player_id_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False, index=True)
    player_label: Mapped[str] = mapped_column(String(64), default="", nullable=False)  # display alias or masked
    onmyoji_id: Mapped[str] = mapped_column(String(64), default="seimei", nullable=False)
    lineup_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)  # ordered list of shikigami_id

    match: Mapped["Match"] = relationship(back_populates="players")

    __table_args__ = (
        UniqueConstraint("match_id", "side", name="uq_match_player_side"),
    )


class StatsDaily(Base):
    """stats_daily(day, season, ban_env, shikigami_id, picks, bans, wins)"""

    __tablename__ = "stats_daily"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # YYYY-MM-DD
    season: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    ban_env: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    shikigami_id: Mapped[str] = mapped_column(String(64), ForeignKey("shikigami.id"), nullable=False, index=True)
    picks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bans: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    wins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (
        UniqueConstraint("day", "season", "ban_env", "shikigami_id", name="uq_stats_daily_key"),
    )


class SyncRun(Base):
    """sync_run(id, started_at, finished_at, status, actions, new_matches, error_summary, cursor_json)"""

    __tablename__ = "sync_run"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="running", nullable=False)  # running|ok|partial|blocked|paused|error
    mode: Mapped[str] = mapped_column(String(32), default="leaderboard", nullable=False)  # leaderboard|personal|manual
    actions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    new_matches: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    cursor_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)


class ModelVersion(Base):
    """model_version(id, trained_at, window, metrics_json, status[champion|challenger|retired])"""

    __tablename__ = "model_version"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trained_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    window: Mapped[str] = mapped_column(String(64), default="2026-S4", nullable=False)
    model_type: Mapped[str] = mapped_column(String(64), nullable=False)
    n_val: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    n_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    metrics_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    artifact_path: Mapped[str] = mapped_column(String(256), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="challenger", nullable=False, index=True)  # champion|challenger|retired


class VideoReport(Base):
    """Video battle report bookmark & metadata for 视频战报 page."""

    __tablename__ = "video_report"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    platform: Mapped[str] = mapped_column(String(32), default="B站", nullable=False)
    author: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    season: Mapped[str] = mapped_column(String(32), default="2026-S4", nullable=False)
    rank_tier: Mapped[str] = mapped_column(String(32), default="名士以上", nullable=False)
    tags_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    shikigami_ids_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class AppSetting(Base):
    """Key-value persistent settings (risk ack, ADB port, Ollama config, ROI presets, etc.)."""

    __tablename__ = "app_setting"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class HotLineup(Base):
    """Top-10 winrate hot duel lineups scraped from NetEase Dashen 「热门斗技阵容」."""

    __tablename__ = "hot_lineup"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    rank: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    sort_mode: Mapped[str] = mapped_column(String(24), default="winrate", nullable=False, index=True)
    onmyoji_id: Mapped[str] = mapped_column(String(64), default="seimei", nullable=False)
    lineup_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    winrate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    pickrate: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class DraftNotebook(Base):
    """Personal draft notebook (`导图笔记本`), each holding multiple matchup categories & lineup notes."""

    __tablename__ = "draft_notebook"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)


class DraftNote(Base):
    """Personal duel draft mind-map notes (`导图笔记`): saved from history, battle search, or manual picks."""

    __tablename__ = "draft_note"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    notebook_id: Mapped[str] = mapped_column(String(64), default="nb-default", nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    category: Mapped[str] = mapped_column(String(64), default="默认分组", nullable=False, index=True)
    tags_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    ally_lineup_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    enemy_lineup_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    ally_onmyoji_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    enemy_onmyoji_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    ally_ban_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    enemy_ban_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    ally_souls_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    enemy_souls_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    result: Mapped[str] = mapped_column(String(16), default="unknown", nullable=False)
    source_type: Mapped[str] = mapped_column(String(24), default="manual", nullable=False)
    source_match_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
