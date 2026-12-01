from __future__ import annotations

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def normalize_database_url(raw_url: str) -> str:
    url = raw_url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://") and "+psycopg" not in url.split("://", 1)[0]:
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _make_engine(database_url: str):
    normalized = normalize_database_url(database_url)
    is_sqlite = normalized.startswith("sqlite")
    connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {}
    engine = create_engine(
        normalized,
        connect_args=connect_args,
        pool_pre_ping=True,
        future=True,
    )

    if is_sqlite:
        if normalized.startswith("sqlite:///") and not normalized.endswith(":memory:"):
            db_file = Path(normalized.replace("sqlite:///", "", 1))
            db_file.parent.mkdir(parents=True, exist_ok=True)

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA busy_timeout=15000;")
            cursor.close()

    return engine


settings = get_settings()
engine = _make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def migrate_db(target_engine=None) -> None:
    """
    Safely apply non-destructive schema upgrades to an existing SQLite or PostgreSQL DB
    without losing existing admins, pricing, jobs, or transactions.
    """
    eng = target_engine or engine
    inspector = inspect(eng)
    existing_tables = set(inspector.get_table_names())
    dt_type = "TIMESTAMP WITH TIME ZONE" if eng.dialect.name == "postgresql" else "DATETIME"
    b_true = "true" if eng.dialect.name == "postgresql" else "1"
    b_false = "false" if eng.dialect.name == "postgresql" else "0"

    column_migrations = {
        "admins": [
            ("role", "VARCHAR(32) NOT NULL DEFAULT 'superadmin'"),
        ],
        "kiosks": [
            ("device_token_hash", "VARCHAR(128)"),
            ("printer_name", "VARCHAR(255) NOT NULL DEFAULT 'Kiosk Printer'"),
            ("printer_status", "VARCHAR(32) NOT NULL DEFAULT 'offline'"),
            ("printer_message", "TEXT"),
            ("supports_color", f"BOOLEAN NOT NULL DEFAULT {b_true}"),
            ("supports_duplex", f"BOOLEAN NOT NULL DEFAULT {b_false}"),
            ("supported_paper_sizes", "TEXT NOT NULL DEFAULT '[\"A4\",\"A3\",\"Letter\",\"Legal\"]'"),
            ("max_copies", "INTEGER NOT NULL DEFAULT 50"),
        ],
        "print_jobs": [
            ("kiosk_id", "VARCHAR(32) NOT NULL DEFAULT 'KIOSK-01'"),
            ("source_mode", "VARCHAR(16) NOT NULL DEFAULT 'usb'"),
            ("priority", "INTEGER NOT NULL DEFAULT 0"),
            ("queued_at", dt_type),
            ("printing_started_at", dt_type),
            ("estimated_wait_seconds", "INTEGER"),
        ],
        "system_settings": [
            ("qr_token_ttl_seconds", "INTEGER NOT NULL DEFAULT 300"),
            ("wifi_network_name", "VARCHAR(128) NOT NULL DEFAULT ''"),
        ],
    }

    with eng.begin() as conn:
        for table_name, cols in column_migrations.items():
            if table_name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
            for col_name, col_def in cols:
                if col_name not in existing_cols:
                    logger.info("Migrating table '%s': adding column '%s'", table_name, col_name)
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"))


def init_db(target_engine=None) -> None:
    from app import models  # noqa: F401

    eng = target_engine or engine
    Base.metadata.create_all(bind=eng)
    migrate_db(eng)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def transactional_session(db: Session) -> Generator[Session, None, None]:
    """Run an atomic database transaction with rollback on error."""
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
