"""
db_config.py — Shared Database Layer (SQLite / PostgreSQL)
===========================================================
Modul sentral yang menentukan engine berdasarkan TEST_MODE.
Semua modul lain HARUS import engine/session dari sini.
"""

import os
import logging
import traceback
import time
import random
from datetime import datetime, date, timedelta
from typing import Optional, Iterable
import pytz
from sqlalchemy import create_engine, text, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import OperationalError
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("DBConfig")

# ── Mode Detection ──────────────────────────────────────────
TEST_MODE = os.getenv("TEST_MODE", "false").lower() == "true"

# ── Timezone Helper ─────────────────────────────────────────
JKT_TZ = pytz.timezone("Asia/Jakarta")


def today_jkt() -> date:
    return datetime.now(JKT_TZ).date()


def now_jkt() -> datetime:
    return datetime.now(JKT_TZ)


# ── Shared SQL Fragments (N2) ───────────────────────────────
GAP_EXCLUDE_SQL = """
    NOT EXISTS (
        SELECT 1 FROM harvester_gaps g
        WHERE g.ticker = h.ticker AND g.date = h.tanggal
        AND g.attempts >= 3
        AND g.last_attempt > :gap_threshold
    )
"""


def get_last_completed_month() -> Optional[str]:
    """Mengambil bulan terakhir (YYYY-MM) yang sudah berstatus completed."""
    try:
        with engine.connect() as conn:
            res = conn.execute(text(
                "SELECT MAX(month) FROM archive_status WHERE status IN ('completed', 'completed_force')"
            )).scalar()
            return res
    except Exception as e:
        logger.warning(f"⚠️ Gagal membaca archive_status: {e}")
        return None


def has_completed_archive() -> bool:
    return get_last_completed_month() is not None


def get_backfill_floor() -> date:
    """
    Batas bawah penarikan data (start_dt):
    - Minimal 1 hari setelah akhir bulan yang sudah completed
    - Dikunci minimal today - (30 * RETENTION_MONTHS) hari (safety net)
    """
    today = today_jkt()
    retention_months = int(os.environ.get("RETENTION_MONTHS", "7"))
    min_allowed = today - timedelta(days=30 * retention_months)
    last_m = get_last_completed_month()
    if last_m:
        try:
            y, mo = map(int, last_m.split('-'))
            next_month_start = date(y + 1, 1, 1) if mo == 12 else date(y, mo + 1, 1)
            return max(next_month_start, min_allowed)
        except Exception:
            return min_allowed
    return min_allowed


# ── Engine Creation (Lazy probe; no import-time sleep loop) ─
if TEST_MODE:
    SQLITE_PATH = os.getenv("SQLITE_PATH", "local_test.db")
    DATABASE_URL = f"sqlite:///{SQLITE_PATH}"
    engine = create_engine(
        DATABASE_URL,
        echo=False,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    logger.info(f"🧪 TEST MODE aktif — SQLite: {SQLITE_PATH}")
else:
    DATABASE_URL = os.getenv("DATABASE_URL")
    if not DATABASE_URL:
        raise ValueError("❌ DATABASE_URL tidak ditemukan di .env! Set TEST_MODE=true untuk SQLite.")

    # Fix for SQLAlchemy 2.0 + Psycopg2
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
    elif DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)

    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=2,
        pool_recycle=300,
        connect_args={
            "connect_timeout": 15,
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 5,
        },
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def verify_db_connection(max_retries: int = 6) -> None:
    """Explicit liveness probe with exponential backoff for cold Neon DB wake-up."""
    if TEST_MODE:
        return
    initial_delay = 2
    for attempt in range(max_retries):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            logger.info("✅ Database terhubung dan aktif.")
            return
        except OperationalError as e:
            if attempt == max_retries - 1:
                logger.error(f"❌ CRITICAL: Database gagal merespons setelah {max_retries} percobaan.")
                raise e
            wait_time = (initial_delay * (2 ** attempt)) + random.uniform(0, 1)
            logger.warning(f"⚠️ DB sedang tertidur/booting. Mencoba lagi {attempt+1}/{max_retries} dalam {wait_time:.2f}s...")
            time.sleep(wait_time)


def get_dialect() -> str:
    """Returns 'sqlite' or 'postgresql'."""
    return engine.dialect.name


def get_date_cutoff_sql(column: str, days: int = 30) -> str:
    """Generate dialect-compatible date interval SQL for cleanup queries."""
    if get_dialect() == "sqlite":
        return f"{column} < date('now', '-{days} days')"
    return f"{column} < CURRENT_DATE - INTERVAL '{days} days'"


def log_to_db(
    bot_name: str,
    error_level: str,
    error_message: str,
    ticker: str = None,
    exc_info: Exception = None,
):
    """Log error ke database. Fallback ke console jika DB gagal."""
    tb_str = None
    if exc_info:
        tb_str = "".join(traceback.format_exception(
            type(exc_info), exc_info, exc_info.__traceback__
        ))
    try:
        with engine.connect() as conn:
            with conn.begin():
                conn.execute(text("""
                    INSERT INTO bot_error_logs
                        (bot_name, error_level, ticker, error_message, traceback)
                    VALUES
                        (:bot_name, :error_level, :ticker, :error_message, :traceback)
                """), {
                    "bot_name": bot_name,
                    "error_level": error_level,
                    "ticker": ticker,
                    "error_message": str(error_message)[:255],
                    "traceback": tb_str,
                })
    except Exception as e:
        logger.error(f"⚠️ Gagal log ke DB (fallback console): {e}")
        logger.error(f"  Original: [{error_level}] {bot_name} | {error_message}")


def _create_performance_indexes(conn, dialect: str) -> None:
    """Ensure all critical indexes exist on both SQLite and PostgreSQL."""
    stmts = [
        "CREATE INDEX IF NOT EXISTS idx_broker_summary_ticker_date ON broker_summary (ticker, date)",
        "CREATE INDEX IF NOT EXISTS idx_broker_summary_date_broker ON broker_summary (date, broker_code, ticker)",
        "CREATE INDEX IF NOT EXISTS idx_harga_saham_ticker_date ON harga_saham (ticker, tanggal)",
        "CREATE INDEX IF NOT EXISTS idx_harga_saham_tanggal ON harga_saham (tanggal, ticker)",
        "CREATE INDEX IF NOT EXISTS idx_watchlists_symbol ON candlify_watchlists (symbol)",
        "CREATE INDEX IF NOT EXISTS idx_trading_plans_status ON candlify_trading_plans (status)",
        "CREATE INDEX IF NOT EXISTS idx_candlify_signals_date ON candlify_signals (date DESC)",
        "CREATE INDEX IF NOT EXISTS idx_candlify_signals_ticker ON candlify_signals (ticker)",
    ]
    for s in stmts:
        try:
            conn.execute(text(s))
        except Exception as idx_err:
            logger.debug(f"Index create skipped ({dialect}): {idx_err}")


def setup_tables():
    """Buat semua tabel dengan DDL yang kompatibel dialect aktif."""
    if not TEST_MODE:
        verify_db_connection()

    dialect = get_dialect()
    logger.info(f"📦 Setup tabel database ({dialect})...")

    with engine.connect() as conn:
        with conn.begin():
            if dialect == "sqlite":
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS daftar_saham (
                        kode TEXT PRIMARY KEY,
                        no INTEGER,
                        nama_perusahaan TEXT NOT NULL,
                        tanggal_pencatatan DATE,
                        saham INTEGER,
                        tradeable_shares INTEGER,
                        papan_pencatatan TEXT,
                        notasi_khusus TEXT,
                        tanggal_update DATE
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS harga_saham (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ticker TEXT NOT NULL,
                        tanggal DATE NOT NULL,
                        open REAL, high REAL, low REAL, close REAL,
                        volume INTEGER,
                        value REAL DEFAULT 0,
                        frequency INTEGER DEFAULT 0,
                        foreign_buy INTEGER DEFAULT 0,
                        foreign_sell INTEGER DEFAULT 0,
                        foreign_net INTEGER DEFAULT 0,
                        offer REAL,
                        offer_volume INTEGER,
                        bid REAL,
                        bid_volume INTEGER,
                        non_regular_volume INTEGER DEFAULT 0,
                        non_regular_value REAL DEFAULT 0,
                        UNIQUE (ticker, tanggal)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS broker_summary (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ticker TEXT NOT NULL,
                        date DATE NOT NULL,
                        broker_code TEXT NOT NULL,
                        buy_vol INTEGER DEFAULT 0,
                        buy_val REAL DEFAULT 0,
                        buy_avg REAL DEFAULT 0,
                        sell_vol INTEGER DEFAULT 0,
                        sell_val REAL DEFAULT 0,
                        sell_avg REAL DEFAULT 0,
                        net_vol INTEGER DEFAULT 0,
                        net_val REAL DEFAULT 0,
                        UNIQUE (ticker, date, broker_code)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS bot_error_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        bot_name TEXT NOT NULL,
                        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                        error_level TEXT NOT NULL,
                        ticker TEXT,
                        error_message TEXT NOT NULL,
                        traceback TEXT
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS archive_status (
                        month VARCHAR(7) PRIMARY KEY,
                        status VARCHAR(20) NOT NULL,
                        completed_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS harvester_gaps (
                        ticker TEXT NOT NULL,
                        date DATE NOT NULL,
                        reason TEXT,
                        attempts INTEGER DEFAULT 1,
                        last_attempt DATETIME DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (ticker, date)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS candlify_user_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS candlify_watchlists (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        symbol TEXT NOT NULL,
                        category TEXT NOT NULL DEFAULT 'Breakout',
                        target_entry REAL,
                        notes TEXT,
                        is_active INTEGER DEFAULT 1,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (symbol, category)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS candlify_trading_plans (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        symbol TEXT NOT NULL,
                        category TEXT DEFAULT 'Breakout',
                        order_type TEXT DEFAULT 'LIMIT',
                        entry_price REAL NOT NULL,
                        sl_price REAL NOT NULL,
                        tp1_price REAL NOT NULL,
                        tp2_price REAL,
                        lot_size INTEGER NOT NULL,
                        risk_amount REAL,
                        risk_reward_ratio REAL,
                        status TEXT DEFAULT 'ANTRI',
                        exit_price REAL,
                        realized_pnl REAL,
                        realized_pnl_pct REAL,
                        entry_date DATETIME,
                        exit_date DATETIME,
                        notes TEXT,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS candlify_signals (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        date DATE NOT NULL,
                        ticker TEXT NOT NULL,
                        price REAL NOT NULL,
                        range_7 REAL NOT NULL,
                        volume_dry_ratio REAL NOT NULL,
                        bbw REAL NOT NULL,
                        price_to_ma20 REAL NOT NULL,
                        hmb REAL,
                        top_accumulator TEXT,
                        dominance REAL DEFAULT 0,
                        aar REAL DEFAULT 1.0,
                        clv_3d REAL DEFAULT 0,
                        up_down_vol_ratio REAL DEFAULT 1.0,
                        is_pocket_pivot INTEGER DEFAULT 0,
                        support_base REAL,
                        adt20 REAL DEFAULT 0,
                        score INTEGER DEFAULT 0,
                        eval_status TEXT,
                        eval_max_gain REAL,
                        eval_max_dd REAL,
                        eval_p_max REAL,
                        eval_p_min REAL,
                        eval_p_last REAL,
                        eval_event_day INTEGER DEFAULT 0,
                        eval_days_elapsed INTEGER DEFAULT 0,
                        eval_is_closed INTEGER DEFAULT 0,
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (date, ticker)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS auth_sessions (
                        provider TEXT PRIMARY KEY,
                        access_token TEXT,
                        refresh_token TEXT,
                        user_agent TEXT,
                        access_exp INTEGER DEFAULT 0,
                        refresh_exp INTEGER DEFAULT 0,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS daily_sync_stats (
                        date DATE PRIMARY KEY,
                        harga_total INTEGER DEFAULT 0,
                        active_vol_total INTEGER DEFAULT 0,
                        idx_official_total INTEGER DEFAULT 0,
                        broksum_total INTEGER DEFAULT 0,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    )
                """))
            else:
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS daftar_saham (
                        kode VARCHAR(10) PRIMARY KEY,
                        no INTEGER,
                        nama_perusahaan VARCHAR(255) NOT NULL,
                        tanggal_pencatatan DATE,
                        saham BIGINT,
                        tradeable_shares BIGINT,
                        papan_pencatatan VARCHAR(50),
                        notasi_khusus VARCHAR(50),
                        tanggal_update DATE
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS harga_saham (
                        id SERIAL PRIMARY KEY,
                        ticker VARCHAR(10) NOT NULL,
                        tanggal DATE NOT NULL,
                        open NUMERIC(20,4), high NUMERIC(20,4),
                        low NUMERIC(20,4), close NUMERIC(20,4),
                        volume BIGINT,
                        value NUMERIC(24,2) DEFAULT 0,
                        frequency BIGINT DEFAULT 0,
                        foreign_buy BIGINT DEFAULT 0,
                        foreign_sell BIGINT DEFAULT 0,
                        foreign_net BIGINT DEFAULT 0,
                        offer NUMERIC(20,4),
                        offer_volume BIGINT,
                        bid NUMERIC(20,4),
                        bid_volume BIGINT,
                        non_regular_volume BIGINT DEFAULT 0,
                        non_regular_value NUMERIC(24,2) DEFAULT 0,
                        UNIQUE (ticker, tanggal)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS broker_summary (
                        id SERIAL PRIMARY KEY,
                        ticker VARCHAR(10) NOT NULL,
                        date DATE NOT NULL,
                        broker_code VARCHAR(5) NOT NULL,
                        buy_vol BIGINT DEFAULT 0,
                        buy_val FLOAT DEFAULT 0,
                        buy_avg FLOAT DEFAULT 0,
                        sell_vol BIGINT DEFAULT 0,
                        sell_val FLOAT DEFAULT 0,
                        sell_avg FLOAT DEFAULT 0,
                        net_vol BIGINT DEFAULT 0,
                        net_val FLOAT DEFAULT 0,
                        UNIQUE (ticker, date, broker_code)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS bot_error_logs (
                        id SERIAL PRIMARY KEY,
                        bot_name VARCHAR(50) NOT NULL,
                        timestamp TIMESTAMPTZ DEFAULT NOW(),
                        error_level VARCHAR(20) NOT NULL,
                        ticker VARCHAR(10),
                        error_message VARCHAR(255) NOT NULL,
                        traceback TEXT
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS archive_status (
                        month VARCHAR(7) PRIMARY KEY,
                        status VARCHAR(20) NOT NULL,
                        completed_at TIMESTAMPTZ DEFAULT NOW()
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS harvester_gaps (
                        ticker VARCHAR(10) NOT NULL,
                        date DATE NOT NULL,
                        reason VARCHAR(50),
                        attempts INT DEFAULT 1,
                        last_attempt TIMESTAMPTZ DEFAULT NOW(),
                        PRIMARY KEY (ticker, date)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS candlify_user_settings (
                        key VARCHAR(50) PRIMARY KEY,
                        value JSONB NOT NULL,
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS candlify_watchlists (
                        id SERIAL PRIMARY KEY,
                        symbol VARCHAR(10) NOT NULL,
                        category VARCHAR(50) NOT NULL DEFAULT 'Breakout',
                        target_entry FLOAT,
                        notes TEXT,
                        is_active BOOLEAN DEFAULT TRUE,
                        created_at TIMESTAMPTZ DEFAULT NOW(),
                        updated_at TIMESTAMPTZ DEFAULT NOW(),
                        UNIQUE (symbol, category)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS candlify_trading_plans (
                        id SERIAL PRIMARY KEY,
                        symbol VARCHAR(10) NOT NULL,
                        category VARCHAR(50) DEFAULT 'Breakout',
                        order_type VARCHAR(20) DEFAULT 'LIMIT',
                        entry_price FLOAT NOT NULL,
                        sl_price FLOAT NOT NULL,
                        tp1_price FLOAT NOT NULL,
                        tp2_price FLOAT,
                        lot_size INT NOT NULL,
                        risk_amount FLOAT,
                        risk_reward_ratio FLOAT,
                        status VARCHAR(20) DEFAULT 'ANTRI',
                        exit_price FLOAT,
                        realized_pnl FLOAT,
                        realized_pnl_pct FLOAT,
                        entry_date TIMESTAMPTZ,
                        exit_date TIMESTAMPTZ,
                        notes TEXT,
                        created_at TIMESTAMPTZ DEFAULT NOW(),
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS candlify_signals (
                        id SERIAL PRIMARY KEY,
                        date DATE NOT NULL,
                        ticker VARCHAR(10) NOT NULL,
                        price FLOAT NOT NULL,
                        range_7 FLOAT NOT NULL,
                        volume_dry_ratio FLOAT NOT NULL,
                        bbw FLOAT NOT NULL,
                        price_to_ma20 FLOAT NOT NULL,
                        hmb FLOAT,
                        top_accumulator VARCHAR(5),
                        dominance FLOAT DEFAULT 0,
                        aar FLOAT DEFAULT 1.0,
                        clv_3d FLOAT DEFAULT 0,
                        up_down_vol_ratio FLOAT DEFAULT 1.0,
                        is_pocket_pivot BOOLEAN DEFAULT FALSE,
                        support_base FLOAT,
                        adt20 FLOAT DEFAULT 0,
                        score INT DEFAULT 0,
                        eval_status VARCHAR(24),
                        eval_max_gain FLOAT,
                        eval_max_dd FLOAT,
                        eval_p_max FLOAT,
                        eval_p_min FLOAT,
                        eval_p_last FLOAT,
                        eval_event_day INTEGER DEFAULT 0,
                        eval_days_elapsed INTEGER DEFAULT 0,
                        eval_is_closed BOOLEAN DEFAULT FALSE,
                        created_at TIMESTAMPTZ DEFAULT NOW(),
                        UNIQUE (date, ticker)
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS auth_sessions (
                        provider VARCHAR(50) PRIMARY KEY,
                        access_token TEXT,
                        refresh_token TEXT,
                        user_agent TEXT,
                        access_exp BIGINT DEFAULT 0,
                        refresh_exp BIGINT DEFAULT 0,
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    )
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS daily_sync_stats (
                        date DATE PRIMARY KEY,
                        harga_total INT DEFAULT 0,
                        active_vol_total INT DEFAULT 0,
                        idx_official_total INT DEFAULT 0,
                        broksum_total INT DEFAULT 0,
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    )
                """))

            _create_performance_indexes(conn, dialect)

    logger.info("✅ Semua tabel siap.")
    migrate_schema()


def migrate_schema():
    """Migrasi skema database secara aman (tambah kolom baru & index jika belum ada)."""
    dialect = get_dialect()
    logger.info(f"🔄 Menjalankan migrasi skema database ({dialect})...")

    with engine.connect() as conn:
        with conn.begin():
            if dialect == "sqlite":
                cur_ds = conn.execute(text("PRAGMA table_info(daftar_saham)")).fetchall()
                existing_ds_cols = {row[1] for row in cur_ds}
                if "tradeable_shares" not in existing_ds_cols:
                    conn.execute(text("ALTER TABLE daftar_saham ADD COLUMN tradeable_shares INTEGER"))
                if "notasi_khusus" not in existing_ds_cols:
                    conn.execute(text("ALTER TABLE daftar_saham ADD COLUMN notasi_khusus TEXT"))

                cur_h = conn.execute(text("PRAGMA table_info(harga_saham)")).fetchall()
                existing_h_cols = {row[1] for row in cur_h}
                new_h_cols = [
                    ("value", "REAL DEFAULT 0"),
                    ("frequency", "INTEGER DEFAULT 0"),
                    ("foreign_buy", "INTEGER DEFAULT 0"),
                    ("foreign_sell", "INTEGER DEFAULT 0"),
                    ("foreign_net", "INTEGER DEFAULT 0"),
                    ("offer", "REAL"),
                    ("offer_volume", "INTEGER"),
                    ("bid", "REAL"),
                    ("bid_volume", "INTEGER"),
                    ("non_regular_volume", "INTEGER DEFAULT 0"),
                    ("non_regular_value", "REAL DEFAULT 0"),
                ]
                for col_name, col_type in new_h_cols:
                    if col_name not in existing_h_cols:
                        conn.execute(text(f"ALTER TABLE harga_saham ADD COLUMN {col_name} {col_type}"))

                cur_sig = conn.execute(text("PRAGMA table_info(candlify_signals)")).fetchall()
                if cur_sig:
                    existing_sig_cols = {row[1] for row in cur_sig}
                    new_sig_cols = [
                        ("dominance", "REAL DEFAULT 0"),
                        ("aar", "REAL DEFAULT 1.0"),
                        ("clv_3d", "REAL DEFAULT 0"),
                        ("up_down_vol_ratio", "REAL DEFAULT 1.0"),
                        ("is_pocket_pivot", "INTEGER DEFAULT 0"),
                        ("support_base", "REAL"),
                        ("adt20", "REAL DEFAULT 0"),
                        ("eval_status", "TEXT"),
                        ("eval_max_gain", "REAL"),
                        ("eval_max_dd", "REAL"),
                        ("eval_p_max", "REAL"),
                        ("eval_p_min", "REAL"),
                        ("eval_p_last", "REAL"),
                        ("eval_event_day", "INTEGER DEFAULT 0"),
                        ("eval_days_elapsed", "INTEGER DEFAULT 0"),
                        ("eval_is_closed", "INTEGER DEFAULT 0"),
                    ]
                    for col_name, col_type in new_sig_cols:
                        if col_name not in existing_sig_cols:
                            conn.execute(text(f"ALTER TABLE candlify_signals ADD COLUMN {col_name} {col_type}"))

                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS auth_sessions (
                        provider TEXT PRIMARY KEY,
                        access_token TEXT,
                        refresh_token TEXT,
                        user_agent TEXT,
                        access_exp INTEGER DEFAULT 0,
                        refresh_exp INTEGER DEFAULT 0,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    );
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS daily_sync_stats (
                        date DATE PRIMARY KEY,
                        harga_total INTEGER DEFAULT 0,
                        active_vol_total INTEGER DEFAULT 0,
                        idx_official_total INTEGER DEFAULT 0,
                        broksum_total INTEGER DEFAULT 0,
                        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                    );
                """))
            else:
                conn.execute(text("ALTER TABLE daftar_saham ADD COLUMN IF NOT EXISTS tradeable_shares BIGINT;"))
                conn.execute(text("ALTER TABLE daftar_saham ADD COLUMN IF NOT EXISTS notasi_khusus VARCHAR(50);"))

                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS value NUMERIC(24,2) DEFAULT 0;"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS frequency BIGINT DEFAULT 0;"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS foreign_buy BIGINT DEFAULT 0;"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS foreign_sell BIGINT DEFAULT 0;"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS foreign_net BIGINT DEFAULT 0;"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS offer NUMERIC(20,4);"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS offer_volume BIGINT;"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS bid NUMERIC(20,4);"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS bid_volume BIGINT;"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS non_regular_volume BIGINT DEFAULT 0;"))
                conn.execute(text("ALTER TABLE harga_saham ADD COLUMN IF NOT EXISTS non_regular_value NUMERIC(24,2) DEFAULT 0;"))

                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS dominance FLOAT DEFAULT 0;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS aar FLOAT DEFAULT 1.0;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS clv_3d FLOAT DEFAULT 0;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS up_down_vol_ratio FLOAT DEFAULT 1.0;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS is_pocket_pivot BOOLEAN DEFAULT FALSE;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS support_base FLOAT;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS adt20 FLOAT DEFAULT 0;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_status VARCHAR(24);"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_max_gain FLOAT;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_max_dd FLOAT;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_p_max FLOAT;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_p_min FLOAT;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_p_last FLOAT;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_event_day INTEGER DEFAULT 0;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_days_elapsed INTEGER DEFAULT 0;"))
                conn.execute(text("ALTER TABLE candlify_signals ADD COLUMN IF NOT EXISTS eval_is_closed BOOLEAN DEFAULT FALSE;"))

                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS auth_sessions (
                        provider VARCHAR(50) PRIMARY KEY,
                        access_token TEXT,
                        refresh_token TEXT,
                        user_agent TEXT,
                        access_exp BIGINT DEFAULT 0,
                        refresh_exp BIGINT DEFAULT 0,
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    );
                """))
                conn.execute(text("""
                    CREATE TABLE IF NOT EXISTS daily_sync_stats (
                        date DATE PRIMARY KEY,
                        harga_total INT DEFAULT 0,
                        active_vol_total INT DEFAULT 0,
                        idx_official_total INT DEFAULT 0,
                        broksum_total INT DEFAULT 0,
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    );
                """))

            _create_performance_indexes(conn, dialect)

    logger.info("✅ Migrasi skema selesai.")


def refresh_daily_sync_stats(target_dates: Optional[Iterable] = None) -> int:
    """
    Upsert ringkasan harian ke `daily_sync_stats` dari `harga_saham` & `broker_summary`
    agar kalender UI dan pending check harvester tidak perlu full-scan jutaan baris.
    """
    dialect = get_dialect()
    norm_dates = []
    if target_dates:
        for d in target_dates:
            if isinstance(d, datetime):
                norm_dates.append(d.date().strftime("%Y-%m-%d"))
            elif isinstance(d, date):
                norm_dates.append(d.strftime("%Y-%m-%d"))
            elif d:
                norm_dates.append(str(d)[:10])
        norm_dates = sorted(set(norm_dates))

    try:
        with engine.begin() as conn:
            if norm_dates:
                placeholders = ", ".join([f":d_{i}" for i in range(len(norm_dates))])
                params = {f"d_{i}": norm_dates[i] for i in range(len(norm_dates))}
                date_filter_h = f"WHERE h.tanggal IN ({placeholders})"
                date_filter_b = f"WHERE b.date IN ({placeholders})"
            else:
                rows_d = conn.execute(text("""
                    SELECT tanggal FROM (
                        SELECT DISTINCT tanggal FROM harga_saham ORDER BY tanggal DESC LIMIT 14
                    ) recent_d
                    UNION
                    SELECT DISTINCT h.tanggal
                    FROM harga_saham h
                    WHERE NOT EXISTS (
                        SELECT 1 FROM daily_sync_stats s WHERE s.date = h.tanggal
                    )
                """)).fetchall()
                recent = sorted({str(r[0])[:10] for r in rows_d if r[0]})
                if not recent:
                    return 0
                placeholders = ", ".join([f":d_{i}" for i in range(len(recent))])
                params = {f"d_{i}": recent[i] for i in range(len(recent))}
                date_filter_h = f"WHERE h.tanggal IN ({placeholders})"
                date_filter_b = f"WHERE b.date IN ({placeholders})"

            rows = conn.execute(text(f"""
                SELECT
                    h_agg.dt,
                    h_agg.harga_total,
                    h_agg.active_vol_total,
                    h_agg.idx_official_total,
                    COALESCE(b_agg.broksum_total, 0) AS broksum_total
                FROM (
                    SELECT
                        h.tanggal AS dt,
                        COUNT(DISTINCT h.ticker) AS harga_total,
                        SUM(CASE WHEN h.volume > 0 THEN 1 ELSE 0 END) AS active_vol_total,
                        SUM(CASE WHEN COALESCE(h.frequency, 0) > 0 THEN 1 ELSE 0 END) AS idx_official_total
                    FROM harga_saham h
                    {date_filter_h}
                    GROUP BY h.tanggal
                ) h_agg
                LEFT JOIN (
                    SELECT b.date AS dt, COUNT(DISTINCT b.ticker) AS broksum_total
                    FROM broker_summary b
                    {date_filter_b}
                    GROUP BY b.date
                ) b_agg ON h_agg.dt = b_agg.dt
            """), params).fetchall()

            if not rows:
                return 0

            ts_expr = "CURRENT_TIMESTAMP" if dialect == "sqlite" else "NOW()"
            upsert_sql = text(f"""
                INSERT INTO daily_sync_stats (date, harga_total, active_vol_total, idx_official_total, broksum_total, updated_at)
                VALUES (:dt, :harga_total, :active_vol_total, :idx_official_total, :broksum_total, {ts_expr})
                ON CONFLICT (date) DO UPDATE SET
                    harga_total = EXCLUDED.harga_total,
                    active_vol_total = EXCLUDED.active_vol_total,
                    idx_official_total = EXCLUDED.idx_official_total,
                    broksum_total = EXCLUDED.broksum_total,
                    updated_at = {ts_expr}
            """)
            payload = [
                {
                    "dt": str(r[0])[:10] if dialect == "sqlite" else r[0],
                    "harga_total": int(r[1] or 0),
                    "active_vol_total": int(r[2] or 0),
                    "idx_official_total": int(r[3] or 0),
                    "broksum_total": int(r[4] or 0),
                }
                for r in rows
            ]
            conn.execute(upsert_sql, payload)
            return len(payload)
    except Exception as e:
        logger.warning(f"⚠️ Gagal refresh daily_sync_stats: {e}")
        return 0


def get_auth_session(provider: str = "stockbit") -> Optional[dict]:
    """Ambil sesi token autentikasi (Stockbit) dari tabel auth_sessions."""
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text("""
                    SELECT access_token, refresh_token, user_agent, access_exp, refresh_exp
                    FROM auth_sessions
                    WHERE provider = :provider
                """),
                {"provider": provider},
            ).fetchone()
            if row:
                return {
                    "access_token": row[0] or "",
                    "refresh_token": row[1] or "",
                    "user_agent": row[2] or "",
                    "access_exp": int(row[3] or 0),
                    "refresh_exp": int(row[4] or 0),
                }
    except Exception as e:
        logger.warning(f"⚠️ Gagal membaca auth_sessions ({provider}): {e}")
    return None


def save_auth_session(
    provider: str,
    access_token: str,
    refresh_token: str,
    user_agent: str = "",
    access_exp: int = 0,
    refresh_exp: int = 0,
) -> bool:
    """Simpan atau perbarui sesi token autentikasi secara atomik di database."""
    dialect = get_dialect()
    try:
        with engine.connect() as conn:
            with conn.begin():
                if dialect == "sqlite":
                    sql = text("""
                        INSERT INTO auth_sessions
                            (provider, access_token, refresh_token, user_agent, access_exp, refresh_exp, updated_at)
                        VALUES
                            (:provider, :access_token, :refresh_token, :user_agent, :access_exp, :refresh_exp, CURRENT_TIMESTAMP)
                        ON CONFLICT (provider) DO UPDATE SET
                            access_token = excluded.access_token,
                            refresh_token = excluded.refresh_token,
                            user_agent = excluded.user_agent,
                            access_exp = excluded.access_exp,
                            refresh_exp = excluded.refresh_exp,
                            updated_at = CURRENT_TIMESTAMP
                    """)
                else:
                    sql = text("""
                        INSERT INTO auth_sessions
                            (provider, access_token, refresh_token, user_agent, access_exp, refresh_exp, updated_at)
                        VALUES
                            (:provider, :access_token, :refresh_token, :user_agent, :access_exp, :refresh_exp, NOW())
                        ON CONFLICT (provider) DO UPDATE SET
                            access_token = EXCLUDED.access_token,
                            refresh_token = EXCLUDED.refresh_token,
                            user_agent = EXCLUDED.user_agent,
                            access_exp = EXCLUDED.access_exp,
                            refresh_exp = EXCLUDED.refresh_exp,
                            updated_at = NOW()
                    """)
                conn.execute(sql, {
                    "provider": provider,
                    "access_token": (access_token or "").strip(),
                    "refresh_token": (refresh_token or "").strip(),
                    "user_agent": (user_agent or "").strip(),
                    "access_exp": int(access_exp or 0),
                    "refresh_exp": int(refresh_exp or 0),
                })
        return True
    except Exception as e:
        logger.warning(f"⚠️ Gagal menyimpan auth_sessions ({provider}): {e}")
        return False
