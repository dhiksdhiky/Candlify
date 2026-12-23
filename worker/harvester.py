"""
harvester.py — Broker Summary Harvester Orchestrator (Stockbit Broker-Centric Engine)
=====================================================================================
Mengatur pengambilan Broker Summary secara Broker-Centric per tanggal bursa dari API
Stockbit (/order-trade/broker/top & /findata-view/marketdetectors/activity/{BROKER}/detail).

Keunggulan & Perlindungan Akun:
  - ~10x Lebih Efisien & Aman: ~89 request/hari (per broker aktif) dibanding ~944/hari.
  - MAX_DATES_PER_RUN = 4: membatasi maksimal ~360 request per run untuk melindungi akun.
  - Shadow-Empty Circuit Breaker: jika >= 8 broker aktif teratas berturut-turut mengembalikan
    data kosong sebelum ada satupun sukses, batch langsung dihentikan (anti-racun harvester_gaps).
  - AuthExpiredError (401/403 & refresh gagal) → langsung hentikan batch (Zero Brute-Force).
  - Soft Block (HTTP 429) → Circuit Breaker cooldown 10 menit (abort jika >= 3x rate-limit).
"""

import os
import sys
import time
import random
import logging
import requests
from datetime import datetime, timedelta, timezone
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from db_config import (
    SessionLocal,
    log_to_db,
    refresh_daily_sync_stats,
    TEST_MODE,
    today_jkt,
    get_dialect,
    get_backfill_floor,
)
from scraper import (
    BroksumScraper,
    SoftBlockError,
    AuthExpiredError,
    EmptyBrokerDataError,
)
from archiver import archive_and_delete_old_data
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("Harvester")


def send_telegram_alert(message: str) -> bool:
    """Kirim notifikasi darurat ke Telegram (best-effort, tidak pernah mematahkan harvester)."""
    token = os.environ.get("TELE_BOT_DHIKSDHIKY", "").strip()
    chat_id = os.environ.get("TELE_CHAT_ID_DHIKA", "").strip()
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={"chat_id": chat_id, "text": message, "parse_mode": "Markdown"},
            timeout=15,
        )
        if resp.status_code == 200:
            return True
        logger.warning(f"⚠️ Gagal kirim alert Telegram: HTTP {resp.status_code}")
    except Exception as e:
        logger.warning(f"⚠️ Gagal kirim alert Telegram: {e}")
    return False

# ── Konfigurasi Pacing Aman & Batas Keamanan Akun ───────────
MAX_DATES_PER_RUN = 4 if not TEST_MODE else 1
MIN_COVERAGE_RATIO = 0.99
SHADOW_EMPTY_THRESHOLD = 8
DELAY_MIN = 2.0 if not TEST_MODE else 0.3
DELAY_MAX = 4.0 if not TEST_MODE else 0.8
COOLDOWN_SOFT_BLOCK = 600 if not TEST_MODE else 30  # 10 menit prod, 30s test
COOLDOWN_RETRY = 30 if not TEST_MODE else 2
COOLDOWN_BATCH = 15 if not TEST_MODE else 2
REST_INTERVAL = 60 * 60 * 3 if not TEST_MODE else 30  # 3 jam prod, 30s test


class BatchHarvester:
    def __init__(self):
        self.scraper = BroksumScraper()
        self.touched_dates = set()
        self.last_batch_aborted = False
        self.session_dates_attempted = set()
        self.dates_processed_this_run = 0
        self._auth_alert_sent = False

    def _notify_auth_expired(self, detail: str, norm_date, pending_count: int = 1):
        """Kirim alert Telegram tepat 1x per run saat sesi Stockbit ditolak/kedaluwarsa."""
        if self._auth_alert_sent:
            return
        self._auth_alert_sent = True
        safe_detail = str(detail)[:180].replace("`", "'")
        msg = (
            "🚨 *Candlify — Token Stockbit Expired!*\n\n"
            "Harvester dihentikan aman (Auth Circuit Breaker aktif, tanpa brute-force).\n"
            f"📅 Tanggal tertunda: `{norm_date}` ({pending_count} hari antrean)\n"
            f"ℹ️ Detail: `{safe_detail}`\n\n"
            "Solusi: jalankan di laptop lokal:\n"
            "`python worker/stockbit_reauth.py`"
        )
        send_telegram_alert(msg)

    def _normalize_date(self, target_date):
        if isinstance(target_date, str):
            return datetime.strptime(target_date[:10], "%Y-%m-%d").date()
        elif isinstance(target_date, datetime):
            return target_date.date()
        return target_date

    def get_valid_tickers(self) -> set[str] | None:
        """Muat set kode saham valid dari daftar_saham (menyaring waran/structured warrant)."""
        try:
            with SessionLocal() as db:
                rows = db.execute(text("SELECT kode FROM daftar_saham")).fetchall()
                tickers = {str(r[0]).strip().upper() for r in rows if r[0]}
                return tickers if tickers else None
        except Exception as e:
            logger.warning(f"⚠️ Gagal membaca daftar_saham untuk filter ticker: {e}")
            return None

    def clear_date_gaps(self, target_date):
        """Hapus catatan harvester_gaps untuk tanggal yang sudah memenuhi target coverage."""
        try:
            with SessionLocal() as db:
                res = db.execute(
                    text("DELETE FROM harvester_gaps WHERE date = :date"),
                    {"date": target_date},
                )
                deleted = res.rowcount or 0
                db.commit()
                if deleted > 0:
                    logger.info(f"🧹 Membersihkan {deleted} baris gap lama pada {target_date}.")
        except Exception as e:
            logger.debug(f"⚠️ Gagal bersihkan gap tanggal {target_date}: {e}")

    def heal_mass_gap_dates(self, lookback_days: int = 14) -> int:
        """
        Reset baris sentinel __DAY_SWEEP__ jika coverage masih < MIN_COVERAGE_RATIO dan
        percobaan terakhir sudah > 12 jam yang lalu (guard anti-loop).
        """
        backfill_floor = get_backfill_floor()
        min_check = max(backfill_floor, today_jkt() - timedelta(days=lookback_days))
        cutoff_12h_utc = datetime.now(timezone.utc) - timedelta(hours=12)
        healed_rows = 0
        try:
            with SessionLocal() as db:
                rows = db.execute(
                    text("""
                        SELECT
                            h.tanggal,
                            SUM(CASE WHEN h.volume > 0 THEN 1 ELSE 0 END) AS active_vol,
                            (SELECT COUNT(DISTINCT b.ticker) FROM broker_summary b WHERE b.date = h.tanggal) AS broksum_cnt,
                            (SELECT MAX(g.last_attempt) FROM harvester_gaps g WHERE g.date = h.tanggal AND g.ticker = '__DAY_SWEEP__') AS last_try
                        FROM harga_saham h
                        JOIN daftar_saham ds ON h.ticker = ds.kode
                        WHERE h.tanggal >= :min_check
                        GROUP BY h.tanggal
                        ORDER BY h.tanggal ASC
                    """),
                    {"min_check": min_check},
                ).fetchall()

                for r in rows:
                    tgl = r[0]
                    active_vol = int(r[1] or 0)
                    broksum_cnt = int(r[2] or 0)
                    last_try = r[3]

                    if active_vol <= 0 or last_try is None:
                        continue
                    coverage = broksum_cnt / active_vol
                    if coverage >= MIN_COVERAGE_RATIO:
                        continue

                    try:
                        lt_dt = last_try
                        if isinstance(lt_dt, str):
                            lt_dt = datetime.fromisoformat(lt_dt.replace("Z", "+00:00")[:25])
                        if lt_dt.tzinfo is None:
                            lt_dt = lt_dt.replace(tzinfo=timezone.utc)
                        else:
                            lt_dt = lt_dt.astimezone(timezone.utc)
                        if lt_dt > cutoff_12h_utc:
                            continue
                    except Exception:
                        pass

                    res = db.execute(
                        text("DELETE FROM harvester_gaps WHERE date = :d AND ticker = '__DAY_SWEEP__'"),
                        {"d": tgl},
                    )
                    deleted = res.rowcount or 0
                    healed_rows += deleted
                    if deleted > 0:
                        logger.info(
                            f"🩹 [Self-Heal] Reset sentinel sweep pada {tgl} "
                            f"(coverage {broksum_cnt}/{active_vol} = {coverage*100:.1f}%)."
                        )

                if healed_rows > 0:
                    db.commit()
        except Exception as e:
            logger.warning(f"⚠️ [Self-Heal] Gagal memeriksa anomali harvester_gaps: {e}")
        return healed_rows

    def get_pending_dates(self) -> list[tuple]:
        """
        Cari tanggal bursa di harga_saham (>= backfill_floor) yang coverage broksum-nya
        masih < MIN_COVERAGE_RATIO, diurutkan dari tanggal terbaru (DESC).
        """
        gap_threshold = today_jkt() - timedelta(days=30)
        backfill_floor = get_backfill_floor()
        query = text("""
            SELECT
                h_agg.dt AS tanggal,
                h_agg.active_vol,
                COALESCE(b_agg.broksum_cnt, 0) AS broksum_cnt
            FROM (
                SELECT h.tanggal AS dt, SUM(CASE WHEN h.volume > 0 THEN 1 ELSE 0 END) AS active_vol
                FROM harga_saham h
                JOIN daftar_saham ds ON h.ticker = ds.kode
                WHERE h.tanggal >= :backfill_floor
                  AND NOT EXISTS (
                      SELECT 1 FROM harvester_gaps g
                      WHERE g.ticker = '__DAY_SWEEP__'
                        AND g.date = h.tanggal
                        AND g.attempts >= 3
                        AND g.last_attempt > :gap_threshold
                  )
                GROUP BY h.tanggal
            ) h_agg
            LEFT JOIN (
                SELECT b.date AS dt, COUNT(DISTINCT b.ticker) AS broksum_cnt
                FROM broker_summary b
                WHERE b.date >= :backfill_floor
                GROUP BY b.date
            ) b_agg ON h_agg.dt = b_agg.dt
            ORDER BY h_agg.dt DESC
        """)
        try:
            with SessionLocal() as db:
                rows = db.execute(
                    query,
                    {"backfill_floor": backfill_floor, "gap_threshold": gap_threshold},
                ).fetchall()
                pending = []
                for r in rows:
                    norm_d = self._normalize_date(r[0])
                    active_vol = int(r[1] or 0)
                    broksum_cnt = int(r[2] or 0)
                    if active_vol <= 0 or norm_d in self.session_dates_attempted:
                        continue
                    if (broksum_cnt / active_vol) < MIN_COVERAGE_RATIO:
                        pending.append((norm_d, active_vol, broksum_cnt))
                return pending
        except SQLAlchemyError as e:
            logger.error(f"❌ DB Error saat fetch pending dates: {e}")
            log_to_db("harvester", "CRITICAL", "Gagal fetch pending dates", exc_info=e)
            return []

    def _get_date_coverage(self, target_date) -> tuple[int, int]:
        """Hitung ulang (broksum_cnt, active_vol) dari DB untuk 1 tanggal."""
        try:
            with SessionLocal() as db:
                row = db.execute(
                    text("""
                        SELECT
                            SUM(CASE WHEN h.volume > 0 THEN 1 ELSE 0 END) AS active_vol,
                            (SELECT COUNT(DISTINCT b.ticker) FROM broker_summary b WHERE b.date = h.tanggal) AS broksum_cnt
                        FROM harga_saham h
                        JOIN daftar_saham ds ON h.ticker = ds.kode
                        WHERE h.tanggal = :d
                        GROUP BY h.tanggal
                    """),
                    {"d": target_date},
                ).fetchone()
                if row:
                    return int(row[1] or 0), int(row[0] or 0)
        except Exception as e:
            logger.debug(f"⚠️ Gagal hitung coverage {target_date}: {e}")
        return 0, 0

    def record_gap(self, ticker: str, target_date, reason: str):
        """Catat gap ke tabel harvester_gaps."""
        try:
            dialect = get_dialect()
            if dialect == "sqlite":
                sql = text("""
                    INSERT INTO harvester_gaps (ticker, date, reason, attempts, last_attempt)
                    VALUES (:ticker, :date, :reason, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT (ticker, date) DO UPDATE SET
                        attempts = harvester_gaps.attempts + 1,
                        last_attempt = CURRENT_TIMESTAMP,
                        reason = :reason
                """)
            else:
                sql = text("""
                    INSERT INTO harvester_gaps (ticker, date, reason, attempts, last_attempt)
                    VALUES (:ticker, :date, :reason, 1, NOW())
                    ON CONFLICT (ticker, date) DO UPDATE SET
                        attempts = harvester_gaps.attempts + 1,
                        last_attempt = NOW(),
                        reason = :reason
                """)
            with SessionLocal() as db:
                db.execute(sql, {"ticker": ticker, "date": target_date, "reason": reason})
                db.commit()
        except Exception as e:
            logger.warning(f"⚠️ Gagal catat gap ({ticker}, {target_date}): {e}")

    def process_broker(
        self,
        broker_code: str,
        target_date,
        valid_tickers: set[str] | None = None,
    ) -> tuple[str, int]:
        """
        Ambil & simpan seluruh transaksi 1 broker untuk 1 tanggal.
        Returns: (status, saved_rows) dengan status:
            'success', 'empty', 'soft_block', 'auth_expired', atau 'error'
        """
        try:
            norm_date = self._normalize_date(target_date)
            saved = self.scraper.fetch_and_save_by_broker(
                broker_code, norm_date, valid_tickers=valid_tickers
            )
            self.touched_dates.add(norm_date)
            return ("success", saved)
        except EmptyBrokerDataError:
            return ("empty", 0)
        except AuthExpiredError as ae:
            logger.error(f"🛑 AUTH CIRCUIT BREAKER: {ae}")
            log_to_db("harvester", "CRITICAL", f"Auth Stockbit expired: {ae}", ticker=broker_code)
            return ("auth_expired", 0)
        except SoftBlockError as sbe:
            logger.error(f"🛑 CIRCUIT BREAKER (Rate-Limit): {sbe}")
            return ("soft_block", 0)
        except Exception as e:
            logger.warning(f"⚠️ Gagal broker {broker_code} [{target_date}]: {str(e)[:250]}")
            return ("error", 0)

    def run_batch(self) -> bool:
        """
        Eksekusi 1 tanggal bursa pending dalam mode Broker-Centric.
        Returns: True jika masih ada tanggal pending berikutnya & belum mencapai batas aman,
                 False jika sudah up-to-date, mencapai MAX_DATES_PER_RUN, atau terkena circuit breaker.
        """
        self.last_batch_aborted = False

        if self.dates_processed_this_run >= MAX_DATES_PER_RUN:
            logger.info(
                f"🛡️ Batas aman MAX_DATES_PER_RUN ({MAX_DATES_PER_RUN} tanggal) tercapai untuk melindungi "
                "akun Stockbit; tanggal sisa dilanjutkan pada jadwal berikutnya."
            )
            return False

        logger.info("═══════════════════════════════════════════")
        logger.info("  🕷️ HARVESTER BATCH DIMULAI (BROKER-CENTRIC)")
        logger.info("═══════════════════════════════════════════")

        pending_dates = self.get_pending_dates()
        if not pending_dates:
            logger.info("✅ Tidak ada tanggal bursa yang perlu disinkronkan. Database sudah up-to-date.")
            return False

        target_date, active_vol, before_cnt = pending_dates[0]
        norm_date = self._normalize_date(target_date)
        self.session_dates_attempted.add(norm_date)

        logger.info(
            f"📅 Target tanggal: {norm_date} (coverage saat ini {before_cnt}/{active_vol} emiten = "
            f"{(before_cnt / active_vol * 100):.1f}%). Sisa antrean: {len(pending_dates)} hari."
        )

        valid_tickers = self.get_valid_tickers()

        try:
            brokers = self.scraper.fetch_active_brokers(norm_date)
        except AuthExpiredError as ae:
            logger.error(f"🛑 AUTH CIRCUIT BREAKER saat ambil daftar broker: {ae}")
            log_to_db("harvester", "CRITICAL", f"Auth Stockbit expired: {ae}")
            self._notify_auth_expired(str(ae), norm_date, len(pending_dates))
            self.last_batch_aborted = True
            return False
        except SoftBlockError as sbe:
            logger.error(f"🛑 RATE-LIMIT saat ambil daftar broker: {sbe}")
            self.last_batch_aborted = True
            return False
        except Exception as e:
            logger.error(f"❌ Gagal mengambil daftar broker aktif {norm_date}: {e}")
            self.last_batch_aborted = True
            return False

        if TEST_MODE:
            brokers = brokers[:3]

        total_brokers = len(brokers)
        logger.info(f"🏦 {total_brokers} broker aktif akan disapu untuk {norm_date}...")

        success_brokers = 0
        total_rows_saved = 0
        deferred_brokers = []
        consecutive_failures = 0
        consecutive_empty = 0
        soft_block_count = 0
        has_any_success = False
        aborted = False

        # ── Fase Utama ──────────────────────────────────────
        for i, broker_code in enumerate(brokers):
            status, saved = self.process_broker(broker_code, norm_date, valid_tickers=valid_tickers)

            if status == "success":
                success_brokers += 1
                total_rows_saved += saved
                consecutive_failures = 0
                consecutive_empty = 0
                has_any_success = True
            elif status == "empty":
                consecutive_failures = 0
                consecutive_empty += 1
                if not has_any_success and consecutive_empty >= SHADOW_EMPTY_THRESHOLD:
                    logger.error(
                        f"🛑 SHADOW-EMPTY CIRCUIT BREAKER: >={SHADOW_EMPTY_THRESHOLD} broker aktif teratas "
                        f"berturut-turut kosong pada {norm_date}. Menghentikan harvester agar akun aman dan "
                        "tabel gap tidak tercemar."
                    )
                    log_to_db(
                        "harvester",
                        "CRITICAL",
                        f"Shadow-empty terdeteksi pada {norm_date} ({consecutive_empty} broker kosong beruntun)",
                    )
                    send_telegram_alert(
                        "🚨 *Candlify — Shadow-Empty Stockbit Terdeteksi!*\n\n"
                        f"📅 Tanggal: `{norm_date}` ({consecutive_empty} broker teratas kosong beruntun)\n"
                        "Harvester dihentikan aman agar akun terlindungi dan tabel gap tidak tercemar."
                    )
                    aborted = True
                    break
            elif status == "auth_expired":
                logger.error(
                    "🛑 Menghentikan batch seketika karena sesi token Stockbit kedaluwarsa/ditolak "
                    "(mencegah akun terkunci)."
                )
                self._notify_auth_expired(
                    f"HTTP 401/403 saat menyapu broker {broker_code}",
                    norm_date,
                    len(pending_dates),
                )
                aborted = True
                break
            elif status == "soft_block":
                soft_block_count += 1
                consecutive_failures += 1
                if soft_block_count >= 3:
                    logger.error(
                        "🛑 RATE-LIMIT CIRCUIT BREAKER: >=3 kali HTTP 429 pada batch ini. "
                        "Menghentikan batch demi keamanan akun."
                    )
                    aborted = True
                    break
                logger.warning(f"💤 Cooldown {COOLDOWN_SOFT_BLOCK}s (Rate-Limit 429)...")
                log_to_db("harvester", "WARNING", "Circuit Breaker 429 aktif", ticker=broker_code)
                time.sleep(COOLDOWN_SOFT_BLOCK)
                deferred_brokers.append(broker_code)
            else:
                consecutive_failures += 1
                if consecutive_failures == 5:
                    probe_wait = 60 if not TEST_MODE else 2
                    logger.warning(
                        f"🚨 Gangguan jaringan terdeteksi (5 gagal berurutan). "
                        f"Cooldown {probe_wait}s sebelum probe ulang..."
                    )
                    time.sleep(probe_wait)
                elif consecutive_failures >= 8:
                    logger.error(
                        "🛑 Server masih gangguan setelah probe ulang (>=8 gagal beruntun). "
                        "Menghentikan batch lebih awal agar aman."
                    )
                    aborted = True
                    break
                deferred_brokers.append(broker_code)

            if (i + 1) % 15 == 0 or (i + 1) == total_brokers:
                logger.info(
                    f"📊 Progress [{norm_date}]: {i+1}/{total_brokers} broker "
                    f"({(i+1)/total_brokers*100:.1f}%) | ✅ {success_brokers} aktif | 💾 {total_rows_saved} baris"
                )

            if i < total_brokers - 1:
                if not TEST_MODE and (i + 1) % 30 == 0:
                    pause_s = random.uniform(6.0, 12.0)
                    logger.info(f"☕ Jeda natural anti-spam ({pause_s:.1f}s)...")
                    time.sleep(pause_s)
                else:
                    time.sleep(random.uniform(DELAY_MIN, DELAY_MAX))

        # ── Fase Retry ──────────────────────────────────────
        if deferred_brokers and not aborted:
            logger.info(
                f"🔄 Cooldown {COOLDOWN_RETRY}s sebelum retry ({len(deferred_brokers)} broker)..."
            )
            time.sleep(COOLDOWN_RETRY)

            for i, broker_code in enumerate(deferred_brokers):
                logger.info(f"🔁 [RETRY] Broker {broker_code} [{norm_date}]...")
                status, saved = self.process_broker(
                    broker_code, norm_date, valid_tickers=valid_tickers
                )
                if status == "success":
                    success_brokers += 1
                    total_rows_saved += saved
                    consecutive_failures = 0
                    has_any_success = True
                elif status == "auth_expired":
                    self._notify_auth_expired(
                        f"HTTP 401/403 saat retry broker {broker_code}",
                        norm_date,
                        len(pending_dates),
                    )
                    aborted = True
                    break
                elif status == "soft_block":
                    soft_block_count += 1
                    if soft_block_count >= 3:
                        aborted = True
                        break
                    time.sleep(COOLDOWN_SOFT_BLOCK)
                elif status == "error":
                    consecutive_failures += 1
                    if consecutive_failures >= 8:
                        aborted = True
                        break

                if i < len(deferred_brokers) - 1:
                    time.sleep(random.uniform(DELAY_MIN, DELAY_MAX))

        if aborted:
            self.last_batch_aborted = True
            return False

        after_cnt, cur_active = self._get_date_coverage(norm_date)
        denom = cur_active or active_vol
        coverage_pct = (after_cnt / denom * 100) if denom > 0 else 0.0

        logger.info("═══════════════════════════════════════════")
        logger.info(
            f"  ✅ [Broker-Centric] {norm_date} selesai: {success_brokers}/{total_brokers} broker, "
            f"{total_rows_saved} baris, coverage {after_cnt}/{denom} ({coverage_pct:.1f}%)"
        )
        logger.info("═══════════════════════════════════════════")

        if (denom > 0 and (after_cnt / denom) >= MIN_COVERAGE_RATIO) or (TEST_MODE and has_any_success):
            self.clear_date_gaps(norm_date)
        elif has_any_success:
            self.record_gap("__DAY_SWEEP__", norm_date, reason="partial_sweep")

        refresh_daily_sync_stats([norm_date])
        self.dates_processed_this_run += 1
        remaining_dates = self.get_pending_dates()
        return bool(remaining_dates) and (self.dates_processed_this_run < MAX_DATES_PER_RUN)


def run_harvester(daemon_mode: bool = True) -> dict:
    """
    Entry point harvester.
    - daemon_mode=True: loop terus sampai manual stop
    - daemon_mode=False: loop sampai semua data pending sinkron (atau batas aman tercapai)
    Returns dict berisi status ('completed' / 'aborted_outage' / 'error') dan list touched_dates.
    """
    harvester = BatchHarvester()
    mode_str = "Daemon" if daemon_mode else "Auto-Sync"
    logger.info(f"🚀 Harvester Started (Mode: {mode_str})")
    if not TEST_MODE:
        harvester.heal_mass_gap_dates()

    last_archive_time = time.time()
    while True:
        try:
            has_more = harvester.run_batch()

            if not has_more:
                if harvester.last_batch_aborted:
                    if not daemon_mode:
                        logger.warning(
                            "⚠️ Harvester Auto-Sync dihentikan sementara karena circuit breaker aktif "
                            "(target sisa tetap aman di antrean)."
                        )
                        return {
                            "status": "aborted_outage",
                            "touched_dates": sorted(harvester.touched_dates),
                        }
                    logger.warning(f"💤 Circuit breaker aktif. Istirahat {REST_INTERVAL}s sebelum cek ulang...")
                    time.sleep(REST_INTERVAL)
                    continue

                if daemon_mode:
                    try:
                        archive_and_delete_old_data()
                        last_archive_time = time.time()
                    except Exception as e:
                        logger.error(f"❌ Archiver gagal saat drain selesai: {e}")

                if not daemon_mode:
                    logger.info("🏁 Harvester Auto-Sync selesai.")
                    return {
                        "status": "completed",
                        "touched_dates": sorted(harvester.touched_dates),
                    }

                logger.info(f"💤 Semua sinkron. Istirahat {REST_INTERVAL}s...")
                time.sleep(REST_INTERVAL)
                harvester.session_dates_attempted.clear()
                harvester.dates_processed_this_run = 0
            else:
                if time.time() - last_archive_time > 4 * 3600:
                    try:
                        archive_and_delete_old_data()
                        last_archive_time = time.time()
                    except Exception as e:
                        logger.error(f"❌ Fallback archiver gagal: {e}")

                logger.info(f"⏳ Cooldown {COOLDOWN_BATCH}s sebelum tanggal berikutnya...")
                time.sleep(COOLDOWN_BATCH)

        except KeyboardInterrupt:
            logger.info("🛑 Harvester dihentikan manual.")
            return {
                "status": "interrupted",
                "touched_dates": sorted(harvester.touched_dates),
            }
        except Exception as e:
            logger.error(f"❌ Fatal error: {e}")
            log_to_db("harvester", "CRITICAL", f"Crash: {e}")
            if not daemon_mode:
                return {
                    "status": "error",
                    "touched_dates": sorted(harvester.touched_dates),
                }
            time.sleep(300)


if __name__ == "__main__":
    once = "--once" in sys.argv
    run_harvester(daemon_mode=not once)
