"""Database engine and session management (SQLite, WAL mode)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    pass


def _make_engine():
    url = settings.resolved_database_url
    connect_args = {"check_same_thread": False, "timeout": 30} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True, future=True)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _record):  # pragma: no cover - driver hook
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, future=True)


def _apply_sqlite_migrations() -> None:
    """Additive migrations for existing databases.

    ``create_all`` never alters an existing table, so columns introduced after
    the first release must be added explicitly. Every statement here is
    idempotent and safe to run on every start.
    """
    if not settings.resolved_database_url.startswith("sqlite"):
        return
    additions: dict[str, dict[str, str]] = {
        "clips": {
            "mood_json": "JSON DEFAULT '{}'",
            "upload_metadata_json": "JSON DEFAULT '{}'",
            "metadata_status": "VARCHAR(20) DEFAULT 'NONE'",
            "metadata_error": "TEXT",
            "metadata_platform": "VARCHAR(20) DEFAULT 'youtube_shorts'",
            "metadata_updated_at": "DATETIME",
            "potential": "VARCHAR(10)",
        },
        "projects": {
            "facecam_json": "JSON DEFAULT '{}'",
        },
        "viral_moment_detections": {
            "error": "TEXT",
            "potential": "VARCHAR(10)",
        },
        "live_clips": {
            "potential": "VARCHAR(10)",
        },
    }
    with engine.begin() as connection:
        for table, columns_to_add in additions.items():
            columns = {
                row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info({table})")
            }
            if not columns:
                # create_all already handled a fresh database.
                continue
            for name, ddl in columns_to_add.items():
                if name not in columns:
                    connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> None:
    from app.db import models  # noqa: F401  (register mappings)

    Base.metadata.create_all(bind=engine)
    _apply_sqlite_migrations()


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
