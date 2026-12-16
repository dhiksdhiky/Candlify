"""
lib/db.py — Unified Thread-Safe Database Layer
==============================================
Single source of truth for SQLAlchemy Engine connection pool across Candlify V2.
Features:
- Thread-safe lazy initialization with double-checked locking
- TEST_MODE support (SQLite WAL + check_same_thread=False)
- Serverless-friendly connection pool sizing on Vercel
- Pre-ping liveness probe (pool_pre_ping=True)
- Connect timeout guard to prevent worker hanging
"""

import os
import logging
import threading
from typing import Optional
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("CandlifyDB")

_db_engine: Optional[Engine] = None
_db_lock = threading.Lock()


def reset_db_engine() -> None:
    """Dispose and reset the cached singleton engine (useful in tests)."""
    global _db_engine
    with _db_lock:
        if _db_engine is not None:
            try:
                _db_engine.dispose()
            except Exception:
                pass
            _db_engine = None


def _attach_sqlite_wal(eng: Engine) -> None:
    @event.listens_for(eng, "connect")
    def _set_sqlite_pragma(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()


def get_db_engine() -> Optional[Engine]:
    """
    Mengembalikan instance singleton SQLAlchemy Engine yang thread-safe.
    Mendukung PostgreSQL (Neon DB) dan fallback SQLite jika TEST_MODE=true atau URL sqlite.
    """
    global _db_engine
    if _db_engine is not None:
        return _db_engine

    with _db_lock:
        if _db_engine is not None:
            return _db_engine

        test_mode = os.getenv("TEST_MODE", "false").lower() == "true"
        if test_mode:
            sqlite_path = os.getenv("SQLITE_PATH", "local_test.db")
            db_url = f"sqlite:///{sqlite_path}"
        else:
            db_url = os.getenv("DATABASE_URL")
            if not db_url:
                logger.warning("⚠️ DATABASE_URL belum diatur di file .env")
                return None

        # Standarisasi scheme dialect SQLAlchemy 2.0 (auto-pilih psycopg2 jika psycopg v3 tidak terpasang)
        if db_url.startswith("postgres://"):
            db_url = db_url.replace("postgres://", "postgresql://", 1)
        if db_url.startswith("postgresql://"):
            try:
                import psycopg  # noqa: F401
            except ImportError:
                db_url = db_url.replace("postgresql://", "postgresql+psycopg2://", 1)

        try:
            is_sqlite = db_url.startswith("sqlite")
            if is_sqlite:
                eng = create_engine(
                    db_url,
                    echo=False,
                    connect_args={"check_same_thread": False},
                )
                _attach_sqlite_wal(eng)
                _db_engine = eng
            else:
                is_vercel = bool(os.getenv("VERCEL"))
                _db_engine = create_engine(
                    db_url,
                    pool_pre_ping=True,
                    pool_recycle=300,
                    pool_size=1 if is_vercel else 5,
                    max_overflow=1 if is_vercel else 5,
                    connect_args={"connect_timeout": 8},
                )
            logger.info("✅ Database Engine berhasil diinisialisasi.")
            return _db_engine
        except Exception as e:
            logger.error(f"❌ Gagal membangun engine database: {e}")
            return None


# Alias untuk kompatibilitas mundur
get_engine = get_db_engine
