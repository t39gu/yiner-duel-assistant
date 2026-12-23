"""SQLite database initialization and session management."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from backend.config import settings


class Base(DeclarativeBase):
    pass


def _build_engine(db_url: str | None = None):
    url = db_url or f"sqlite:///{settings.db_path.as_posix()}"
    eng = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(eng, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.close()

    return eng


engine = _build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db(custom_engine=None) -> None:
    """Create all tables if they do not exist and run lightweight additive migrations."""
    from backend.db import models  # noqa: F401

    target_engine = custom_engine or engine
    Base.metadata.create_all(bind=target_engine)
    with target_engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(shikigami)")).fetchall()}
        if "release_order" not in cols:
            conn.execute(text("ALTER TABLE shikigami ADD COLUMN release_order INTEGER NOT NULL DEFAULT 0"))
        note_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(draft_note)")).fetchall()}
        if note_cols:
            if "notebook_id" not in note_cols:
                conn.execute(text("ALTER TABLE draft_note ADD COLUMN notebook_id VARCHAR(64) NOT NULL DEFAULT 'nb-default'"))
            if "deleted_at" not in note_cols:
                conn.execute(text("ALTER TABLE draft_note ADD COLUMN deleted_at DATETIME"))


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
