"""
pipeline.py — OHLCV Price Data Fetcher
========================================
Mengambil data harga saham harian dari yfinance,
forward-fill berdasarkan kalender bursa konsensus multi-emiten, dan bulk upsert ke database.

Error Handling:
  - DB connection fail → log + exit
  - yfinance timeout → skip ticker, lanjut ke berikutnya
  - Master calendar empty → abort pipeline
  - Bulk insert fail → log critical error
  - TEST_MODE: limit 10 ticker, 60 hari, delay minimal
"""

import os
import sys
import traceback
import logging
import time
import pandas as pd
import warnings
import yfinance as yf

warnings.filterwarnings("ignore")
logging.getLogger("yfinance").setLevel(logging.CRITICAL)
logging.getLogger("peewee").setLevel(logging.CRITICAL)
try:
    _tz_dir = os.path.join(os.path.expanduser("~"), ".cache", "py-yfinance")
    os.makedirs(_tz_dir, exist_ok=True)
    yf.set_tz_cache_location(_tz_dir)
except Exception:
    pass
from datetime import datetime, date, timedelta

import pytz
from sqlalchemy import text

from db_config import engine, log_to_db, TEST_MODE, get_backfill_floor, get_dialect

logger = logging.getLogger("Pipeline")

# ── Konfigurasi ─────────────────────────────────────────────
BATCH_SIZE = 50 if not TEST_MODE else 10
BATCH_SLEEP = 30 if not TEST_MODE else 5
TICKER_SLEEP = 0.5 if not TEST_MODE else 0.2
LOOKBACK_DAYS = 365 * 2 if not TEST_MODE else 60
TICKER_LIMIT = None if not TEST_MODE else 10  # None = semua ticker
JKT_TZ = pytz.timezone('Asia/Jakarta')


def _to_num(v):
    """Konversi nilai numerik pandas/numpy ke float Python (NaN → None) agar aman untuk psycopg2."""
    try:
        return None if v is None or pd.isna(v) else float(v)
    except (TypeError, ValueError):
        return None


def get_tickers() -> list:
    """Ambil daftar ticker dari database. Fallback ke CSV jika kosong (TEST_MODE)."""
    tickers = []
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT kode FROM daftar_saham"))
            for row in result:
                tickers.append(row[0].strip())
    except Exception as e:
        logger.warning(f"⚠️ Gagal baca daftar_saham dari DB: {e}")

    # Fallback: load dari CSV jika tabel kosong
    if not tickers:
        csv_path = os.path.join(os.path.dirname(__file__), "daftar_saham.csv")
        if os.path.exists(csv_path):
            logger.debug("📄 Fallback: Membaca ticker dari daftar_saham.csv...")
            df = pd.read_csv(csv_path, sep=";")
            tickers = df["Kode"].str.strip().tolist()

            # Auto-seed ke database agar harvester bisa JOIN
            try:
                with engine.connect() as conn:
                    with conn.begin():
                        for kode in tickers:
                            nama = df.loc[df["Kode"].str.strip() == kode, "Nama Perusahaan"].values
                            nama_str = nama[0] if len(nama) > 0 else ""
                            conn.execute(text(
                                "INSERT OR IGNORE INTO daftar_saham (kode, nama_perusahaan) "
                                "VALUES (:kode, :nama)"
                            ) if get_dialect() == "sqlite" else text(
                                "INSERT INTO daftar_saham (kode, nama_perusahaan) "
                                "VALUES (:kode, :nama) ON CONFLICT (kode) DO NOTHING"
                            ), {"kode": kode, "nama": nama_str})
                logger.debug(f"✅ {len(tickers)} ticker di-seed ke daftar_saham.")
            except Exception as e:
                logger.error(f"⚠️ Gagal seed daftar_saham: {e}")
        else:
            logger.error("❌ Tidak ada ticker sama sekali! Jalankan sync_seed.py dulu.")
            return []

    if not tickers:
        logger.error("❌ Daftar ticker kosong setelah semua fallback.")
        return []

    # Limit untuk TEST_MODE
    if TICKER_LIMIT:
        tickers = tickers[:TICKER_LIMIT]
        logger.info(f"🧪 TEST MODE: Dibatasi {TICKER_LIMIT} ticker.")

    logger.info(f"📋 Total {len(tickers)} ticker dimuat.")
    return tickers


def get_master_calendar(start_date: date, end_date: date) -> pd.DatetimeIndex:
    """
    Unduh kalender bursa konsensus multi-emiten:
    IHSG (^JKSE) + Top Big Caps likuid (BBCA, BBRI, BMRI, TLKM, ASII).
    Mengatasi isu Yahoo Finance di mana indeks ^JKSE sering telat update beberapa jam
    dibandingkan emiten likuid. Menggunakan aturan voting mayoritas (consensus threshold >= 3 emiten)
    agar terhindar dari tanggal glitch/anomali tunggal yang dapat memicu candle hantu.
    """
    benchmark_tickers = ["^JKSE", "BBCA.JK", "BBRI.JK", "BMRI.JK", "TLKM.JK", "ASII.JK"]
    logger.info("📅 Mengunduh Kalender Bursa Konsensus (^JKSE + Top Big Caps)...")
    logger.info(f"   🔍 Benchmark Evaluasi: {', '.join(benchmark_tickers)}")
    consensus_dates = []
    success_sources = []

    try:
        df_bench = yf.download(benchmark_tickers, start=start_date, end=end_date, progress=False)
        if not df_bench.empty:
            if isinstance(df_bench.columns, pd.MultiIndex):
                if 'Close' in df_bench.columns.levels[0]:
                    closes = df_bench['Close']
                    num_sources = len(closes.columns)
                    # Voting mayoritas: tanggal sah harus ada minimal di 3 benchmark (atau separuh sumber aktif)
                    threshold = min(3, max(2, num_sources // 2))
                    valid_idx = closes.dropna(thresh=threshold).index
                    consensus_dates = list(valid_idx)
                else:
                    consensus_dates = list(df_bench.index)
            else:
                consensus_dates = list(df_bench.index)
            success_sources.append("batch_benchmarks")
    except Exception as e:
        logger.warning(f"⚠️ Gagal batch download benchmarks: {e}")

    # Fallback per ticker jika batch gagal / kosong
    if not consensus_dates:
        from collections import Counter
        all_dates_counted = Counter()
        for t in benchmark_tickers:
            try:
                single_df = yf.download(t, start=start_date, end=end_date, progress=False)
                if not single_df.empty:
                    for d in single_df.index:
                        all_dates_counted[d] += 1
                    success_sources.append(t)
            except Exception as e:
                logger.warning(f"⚠️ Gagal download kalender benchmark {t}: {e}")

        if all_dates_counted:
            threshold = min(3, max(2, len(success_sources) // 2))
            consensus_dates = [d for d, count in all_dates_counted.items() if count >= threshold]

    if not consensus_dates:
        raise ValueError("Data kalender bursa kosong dari semua benchmark yfinance.")

    sorted_dates = pd.DatetimeIndex(sorted(set(consensus_dates)))
    latest_trade_dt = sorted_dates[-1].date()
    logger.info(
        f"📅 Kalender bursa konsensus dimuat: {len(sorted_dates)} hari trading "
        f"(Sumber: {', '.join(success_sources)}). Tanggal terbaru terverifikasi: {latest_trade_dt}"
    )
    return sorted_dates





def run_pipeline():
    """
    Proses utama Pipeline OHLCV:
    1. Ambil daftar ticker
    2. Unduh kalender IHSG
    3. Loop per ticker: download, forward-fill, kumpulkan
    4. Bulk upsert ke database
    5. Cleanup data lama
    """
    logger.info("═══════════════════════════════════════════")
    logger.info("  📈 PIPELINE OHLCV DIMULAI")
    logger.info("═══════════════════════════════════════════")

    tickers = get_tickers()
    if not tickers:
        logger.error("❌ Pipeline dibatalkan: tidak ada ticker.")
        return False

    total_tickers = len(tickers)

    # ── Cek data terakhir per ticker ────────────────────────
    last_update_dates = {}
    try:
        with engine.connect() as conn:
            result = conn.execute(text(
                "SELECT ticker, MAX(tanggal) as max_tanggal FROM harga_saham GROUP BY ticker"
            ))
            for row in result:
                last_update_dates[row[0]] = row[1]
    except Exception as e:
        logger.warning(f"⚠️ Gagal baca last dates (fresh start): {e}")

    # ── Setup waktu & Floor Dinamis ─────────────────────────
    now_jkt = datetime.now(JKT_TZ)
    api_end_date = now_jkt.date() + timedelta(days=1)
    
    # Batas pengaman dinamis: minimal 1 hari setelah bulan terakhir completed
    backfill_floor = get_backfill_floor()
    min_date = backfill_floor

    try:
        master_calendar = get_master_calendar(min_date, api_end_date)
    except Exception:
        log_to_db("pipeline", "CRITICAL", "Gagal muat Master Calendar IHSG")
        return False

    # ── Loop Ekstraksi ──────────────────────────────────────
    all_data = []
    success_count = 0
    skip_count = 0
    error_count = 0

    for i, ticker_code in enumerate(tickers, 1):
        ticker_yf = f"{ticker_code}.JK"
        try:
            last_date = last_update_dates.get(ticker_code)
            
            start_dt = backfill_floor
            if last_date:
                if isinstance(last_date, str):
                    last_date = datetime.strptime(last_date, "%Y-%m-%d").date()
                
                # Ambil dari 5 hari SEBELUM data terakhir, clamped oleh backfill_floor
                start_dt_calc = last_date - timedelta(days=5)
                start_dt = max(start_dt_calc, backfill_floor)

            data_raw = yf.download(
                ticker_yf, start=start_dt, end=api_end_date,
                progress=False, auto_adjust=False
            )

            if data_raw.empty:
                logger.debug(f"({i}/{total_tickers}) ⚠️ {ticker_code}: Data kosong dari yfinance.")
                skip_count += 1
                continue

            # Handle MultiIndex columns dari yfinance
            if isinstance(data_raw.columns, pd.MultiIndex):
                try:
                    data_raw.columns = data_raw.columns.droplevel('Ticker')
                except Exception:
                    data_raw.columns = data_raw.columns.droplevel(1)

            # Forward-fill berdasarkan kalender IHSG
            mask = (master_calendar.date >= start_dt) & (master_calendar.date <= now_jkt.date())
            local_calendar = master_calendar[mask]
            data_reindexed = data_raw.reindex(local_calendar)
            data_reindexed[['Open', 'High', 'Low', 'Close']] = \
                data_reindexed[['Open', 'High', 'Low', 'Close']].ffill(limit=3)
            data_reindexed['Volume'] = data_reindexed['Volume'].fillna(0)
            data_reindexed.dropna(subset=['Close'], inplace=True)

            if data_reindexed.empty:
                skip_count += 1
                continue

            rows_count = len(data_reindexed)
            data_clean = pd.DataFrame({
                'ticker': ticker_code,
                'tanggal': data_reindexed.index.date,
                'open': data_reindexed['Open'].values,
                'high': data_reindexed['High'].values,
                'low': data_reindexed['Low'].values,
                'close': data_reindexed['Close'].values,
                'volume': data_reindexed['Volume'].values
            })
            
            # Post-filter pertahanan berlapis: buang baris tanggal < backfill_floor
            data_clean = data_clean[data_clean['tanggal'] >= backfill_floor]
            if data_clean.empty:
                skip_count += 1
                continue

            all_data.extend(data_clean.to_dict(orient='records'))

            logger.debug(
                f"({i}/{total_tickers}) ✅ {ticker_code} | {rows_count} baris | "
                f"{data_clean['tanggal'].min()} → {data_clean['tanggal'].max()}"
            )
            success_count += 1

        except Exception as e:
            logger.error(f"({i}/{total_tickers}) ❌ {ticker_code}: {str(e)[:120]}")
            error_count += 1

        time.sleep(TICKER_SLEEP)
        if i % BATCH_SIZE == 0 or i == total_tickers:
            logger.info(
                f"📊 Progress OHLCV: {i}/{total_tickers} emiten ({i/total_tickers*100:.1f}%) | "
                f"✅ {success_count} ok | ⚠️ {skip_count} skip | ❌ {error_count} error"
            )
        if i % BATCH_SIZE == 0 and i < total_tickers:
            # Heartbeat ping for serverless DB (Keep-alive)
            try:
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                logger.debug("💓 DB Heartbeat: Ping sent (keep-alive).")
            except Exception as e:
                logger.warning(f"⚠️ Heartbeat ping failed: {e}")

            logger.debug(f"💤 Batch cooldown {BATCH_SLEEP}s...")
            time.sleep(BATCH_SLEEP)

    # ── Bulk UPSERT ─────────────────────────────────────────
    # Guard integritas: baris yang sudah berisi data RESMI BEI (frequency > 0) TIDAK boleh
    # ditimpa OHLCV Yahoo. Tanpa guard ini, Auto-Gap Detector (yang menilai frequency > 0
    # sebagai "sudah resmi") tidak akan pernah menambal ulang baris yang tertimpa Yahoo.
    if all_data:
        total_rows = len(all_data)
        logger.info(f"💾 Bulk UPSERT {total_rows} baris ke database...")
        t_upsert = time.time()
        try:
            upserted_fast = False
            if get_dialect() == "postgresql":
                raw_conn = None
                try:
                    from psycopg2.extras import execute_values
                    raw_conn = engine.raw_connection()
                    cursor = raw_conn.cursor()
                    fast_sql = """
                        INSERT INTO harga_saham (ticker, tanggal, open, high, low, close, volume)
                        VALUES %s
                        ON CONFLICT (ticker, tanggal) DO UPDATE SET
                            open = EXCLUDED.open, high = EXCLUDED.high,
                            low = EXCLUDED.low, close = EXCLUDED.close,
                            volume = EXCLUDED.volume
                        WHERE COALESCE(harga_saham.frequency, 0) = 0
                    """
                    data_tuples = [
                        (
                            r["ticker"], r["tanggal"],
                            _to_num(r["open"]), _to_num(r["high"]), _to_num(r["low"]), _to_num(r["close"]),
                            int(_to_num(r["volume"]) or 0),
                        )
                        for r in all_data
                    ]
                    execute_values(cursor, fast_sql, data_tuples, page_size=1000)
                    raw_conn.commit()
                    upserted_fast = True
                except Exception as pg_err:
                    if raw_conn is not None:
                        try:
                            raw_conn.rollback()
                        except Exception:
                            pass
                    logger.warning(f"⚠️ execute_values gagal ({pg_err}), fallback ke standard execute...")
                finally:
                    if raw_conn is not None:
                        try:
                            raw_conn.close()
                        except Exception:
                            pass

            if not upserted_fast:
                with engine.connect() as conn:
                    with conn.begin():
                        upsert_sql = text("""
                            INSERT INTO harga_saham (ticker, tanggal, open, high, low, close, volume)
                            VALUES (:ticker, :tanggal, :open, :high, :low, :close, :volume)
                            ON CONFLICT (ticker, tanggal) DO UPDATE SET
                                open = EXCLUDED.open, high = EXCLUDED.high,
                                low = EXCLUDED.low, close = EXCLUDED.close,
                                volume = EXCLUDED.volume
                            WHERE COALESCE(harga_saham.frequency, 0) = 0
                        """)
                        conn.execute(upsert_sql, all_data)
            logger.info(
                f"✅ Bulk UPSERT selesai ({total_rows} baris, {time.time() - t_upsert:.1f}s"
                f"{', fast execute_values' if upserted_fast else ''}). Baris resmi BEI dilindungi dari overwrite."
            )
        except Exception as e:
            logger.error(f"❌ CRITICAL: Bulk UPSERT gagal: {e}")
            log_to_db("pipeline", "CRITICAL", f"Bulk UPSERT gagal: {e}")
            return False
    else:
        logger.warning("⚠️ Tidak ada data untuk di-insert.")

    # ── Selesai (Otoritas hapus diserahkan 100% ke Archiver - F6) ────

    logger.info("═══════════════════════════════════════════")
    logger.info(f"  📈 PIPELINE SELESAI | ✅ {success_count} emiten | ⚠️ {skip_count} skip | ❌ {error_count} error")
    if len(master_calendar) > 0:
        logger.info(f"  📅 Data OHLCV Tersinkronisasi s.d. Tanggal Bursa: {master_calendar[-1].date()}")
    logger.info("═══════════════════════════════════════════")
    return True


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(message)s',
        handlers=[logging.StreamHandler(sys.stdout)]
    )
    from db_config import setup_tables
    setup_tables()
    run_pipeline()
