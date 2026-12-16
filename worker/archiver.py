import os
import pandas as pd
import requests
import tempfile
import zipfile
import logging
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import text

from db_config import engine, today_jkt, get_dialect

logger = logging.getLogger("Archiver")

TELEGRAM_BOT_TOKEN = os.environ.get("TELE_BOT_DHIKSDHIKY")
TELEGRAM_CHAT_ID = os.environ.get("TELE_CHAT_ID_DHIKA")


def _export_and_send_table(df: pd.DataFrame, table_name: str, month_str: str, is_force: bool) -> bool:
    """
    Ekspor dan kirim data satu tabel ke Telegram.
    Returns: True jika sukses (atau jika 0 baris), False jika gagal kirim.
    """
    if df.empty:
        logger.info(f"ℹ️ [{month_str}] Tabel {table_name} kosong (0 baris). Dianggap ok_sent.")
        return True

    # 1. Export awal ke Excel
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp_path = tmp.name

    with pd.ExcelWriter(tmp_path, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name=f'Archived_{table_name}')

    file_size = os.path.getsize(tmp_path)
    send_path = tmp_path
    filename = f"Archive_{table_name}_{month_str}.xlsx"
    mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    # F8: Fail-safe kompresi CSV.ZIP jika ukuran > 40MB
    if file_size > 40 * 1024 * 1024:
        logger.info(f"📦 [{month_str}] {filename} ({file_size/1e6:.1f} MB) > 40MB. Konversi ke CSV.ZIP...")
        os.unlink(tmp_path)

        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as zip_tmp:
            send_path = zip_tmp.name

        filename = f"Archive_{table_name}_{month_str}.csv.zip"
        mime_type = "application/zip"

        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as csv_tmp:
            csv_path = csv_tmp.name
        df.to_csv(csv_path, index=False)

        with zipfile.ZipFile(send_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(csv_path, arcname=f"Archive_{table_name}_{month_str}.csv")
        os.unlink(csv_path)
        file_size = os.path.getsize(send_path)

    caption_mode = "Force-Close (Bypass 40d)" if is_force else "Smart Month End"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "caption": (
            f"🗄️ *Glory Auto-Archiver*\n"
            f"Bulan: `{month_str}`\n"
            f"Tabel: `{table_name}`\n"
            f"Total: `{len(df)}` baris\n"
            f"Ukuran: `{file_size/1e6:.1f} MB`\n"
            f"Mode: {caption_mode}"
        ),
        "parse_mode": "Markdown"
    }

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendDocument"
    try:
        with open(send_path, "rb") as f:
            files = {"document": (filename, f, mime_type)}
            response = requests.post(url, data=payload, files=files, timeout=300)

        os.unlink(send_path)
        if response.status_code == 200:
            logger.info(f"✅ [{month_str}] Berhasil arsipkan {filename} ke Telegram.")
            return True
        else:
            logger.error(f"❌ [{month_str}] Gagal kirim Telegram: HTTP {response.status_code} - {response.text}")
            return False
    except Exception as e:
        logger.error(f"❌ [{month_str}] Exception kirim Telegram: {e}")
        if os.path.exists(send_path):
            os.unlink(send_path)
        return False


def _mark_completed(month_str: str, status_str: str, dialect: str):
    """Menulis status completed ke tabel archive_status."""
    try:
        with engine.connect() as conn:
            with conn.begin():
                if dialect == "sqlite":
                    conn.execute(text("""
                        INSERT INTO archive_status (month, status, completed_at)
                        VALUES (:m, :st, CURRENT_TIMESTAMP)
                        ON CONFLICT(month) DO UPDATE SET status = :st, completed_at = CURRENT_TIMESTAMP
                    """), {"m": month_str, "st": status_str})
                else:
                    conn.execute(text("""
                        INSERT INTO archive_status (month, status, completed_at)
                        VALUES (:m, :st, NOW())
                        ON CONFLICT(month) DO UPDATE SET status = :st, completed_at = NOW()
                    """), {"m": month_str, "st": status_str})
    except Exception as e:
        logger.error(f"❌ Gagal update archive_status {month_str}: {e}")


def get_retention_cutoff_start(retention_months: int = 7) -> date:
    """
    Menghitung batas awal bulan yang masih dipertahankan di database.
    Contoh: Today = September 2026, RETENTION_MONTHS = 7:
    Bulan yang dipertahankan: Sep, Ags, Jul, Jun, Mei, Apr, Mar.
    Cutoff = 2026-03-01.
    Hanya bulan < 2026-03-01 (Februari 2026 ke bawah) yang boleh diarsipkan & dihapus.
    """
    today = today_jkt()
    y = today.year
    m = today.month
    months_to_subtract = max(1, retention_months - 1)
    for _ in range(months_to_subtract):
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    return date(y, m, 1)


def archive_and_delete_old_data():
    """
    Arsipkan data bulan lampau di luar rolling retention window (OLDEST -> NEWEST).
    Hanya menghapus dan menandai COMPLETED jika KEDUA tabel (harga & broksum) sukses.
    """
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        logger.info("📦 Archiver: Telegram credentials tidak ada, skip.")
        return False

    retention_months = int(os.environ.get("RETENTION_MONTHS", "7"))
    retention_cutoff = get_retention_cutoff_start(retention_months)
    logger.info(f"📦 Memulai Smart Archiver (Rolling {retention_months} Bulan, Batas Aman: >= {retention_cutoff})...")
    today = today_jkt()
    dialect = get_dialect()

    # 1. Cari bulan kandidat < retention_cutoff yang ada datanya di DB
    if dialect == "sqlite":
        sql_months = """
            SELECT DISTINCT strftime('%Y-%m', tanggal) as m FROM harga_saham WHERE tanggal < :c
            UNION
            SELECT DISTINCT strftime('%Y-%m', date) as m FROM broker_summary WHERE date < :c
        """
    else:
        sql_months = """
            SELECT DISTINCT TO_CHAR(tanggal, 'YYYY-MM') as m FROM harga_saham WHERE tanggal < :c
            UNION
            SELECT DISTINCT TO_CHAR(date, 'YYYY-MM') as m FROM broker_summary WHERE date < :c
        """

    with engine.connect() as conn:
        months_in_db = set(conn.execute(text(sql_months), {"c": retention_cutoff}).scalars().all())
        completed_months = set(conn.execute(
            text("SELECT month FROM archive_status WHERE status IN ('completed', 'completed_force')")
        ).scalars().all())

    # F6: Urutkan OLDEST -> NEWEST
    candidate_months = sorted([m for m in months_in_db if m and m not in completed_months])

    if not candidate_months:
        logger.info("ℹ️ Tidak ada bulan lampau yang perlu diarsipkan.")
        try:
            cutoff_60d = datetime.now(timezone.utc) - timedelta(days=60)
            with engine.begin() as clean_conn:
                clean_conn.execute(text("DELETE FROM bot_error_logs WHERE timestamp < :c"), {"c": cutoff_60d})
                clean_conn.execute(text("DELETE FROM harvester_gaps WHERE last_attempt < :c"), {"c": cutoff_60d})
        except Exception as clean_err:
            logger.warning(f"⚠️ Cleanup log/gap lama gagal: {clean_err}")
        return True

    logger.info(f"📋 Bulan kandidat arsip (OLDEST -> NEWEST): {candidate_months}")

    for m in candidate_months:
        try:
            y, mo = map(int, m.split('-'))
            month_start = date(y, mo, 1)
            next_month_start = date(y + 1, 1, 1) if mo == 12 else date(y, mo + 1, 1)
            end_of_month = next_month_start - timedelta(days=1)
        except Exception as e:
            logger.error(f"❌ Format bulan invalid {m}: {e}")
            continue

        # 2. Gate kelengkapan broker-centric per tanggal bursa + ambil data
        gap_threshold = today - timedelta(days=30)
        gate_sql = text("""
            SELECT
                h_agg.dt,
                h_agg.active_vol,
                COALESCE(b_agg.broksum_cnt, 0) AS broksum_cnt
            FROM (
                SELECT h.tanggal AS dt, SUM(CASE WHEN h.volume > 0 THEN 1 ELSE 0 END) AS active_vol
                FROM harga_saham h
                WHERE h.tanggal >= :month_start AND h.tanggal < :next_month_start
                GROUP BY h.tanggal
            ) h_agg
            LEFT JOIN (
                SELECT b.date AS dt, COUNT(DISTINCT b.ticker) AS broksum_cnt
                FROM broker_summary b
                WHERE b.date >= :month_start AND b.date < :next_month_start
                GROUP BY b.date
            ) b_agg ON h_agg.dt = b_agg.dt
            WHERE h_agg.active_vol > 0
              AND NOT EXISTS (
                  SELECT 1 FROM harvester_gaps g
                  WHERE g.ticker = '__DAY_SWEEP__'
                    AND g.date = h_agg.dt
                    AND g.attempts >= 3
                    AND g.last_attempt > :gap_threshold
              )
        """)

        with engine.connect() as conn:
            gate_rows = conn.execute(gate_sql, {
                "month_start": month_start,
                "next_month_start": next_month_start,
                "gap_threshold": gap_threshold
            }).fetchall()
            has_pending = any(
                (int(r[2] or 0) / int(r[1])) < 0.99
                for r in gate_rows
                if int(r[1] or 0) > 0
            )

            # Ambil data kedua tabel (harga_saham menyertakan seluruh kolom baru BEI)
            df_h = pd.read_sql_query(
                text("SELECT * FROM harga_saham WHERE tanggal >= :s AND tanggal < :e"),
                conn, params={"s": month_start, "e": next_month_start}
            )
            # Drop kolom 'id' auto-increment agar arsip data bersih
            if "id" in df_h.columns:
                df_h.drop(columns=["id"], inplace=True)

            # F5: Drop kolom 'id' pada broker_summary
            df_b = pd.read_sql_query(
                text("""
                    SELECT ticker, date, broker_code, buy_vol, buy_val, buy_avg,
                           sell_vol, sell_val, sell_avg, net_vol, net_val
                    FROM broker_summary
                    WHERE date >= :s AND date < :e
                """),
                conn, params={"s": month_start, "e": next_month_start}
            )

        # G2: Force-close bypass jika sudah lewat 40 hari dari akhir bulan
        is_force = today > (end_of_month + timedelta(days=40))

        if has_pending and not is_force:
            logger.info(f"⏳ Bulan {m} masih memiliki target pending di Harvester. Skip arsip bulan ini.")
            continue

        # N3 & F4: Penanganan 0 baris per-tabel
        if df_h.empty and df_b.empty:
            logger.info(f"ℹ️ Bulan {m} kosong (0 baris di kedua tabel). Ditandai COMPLETED.")
            _mark_completed(m, "completed", dialect)
            continue

        # 3. Kirim ke Telegram tanpa menahan koneksi database
        ok_h = _export_and_send_table(df_h, "harga_saham", m, is_force)
        ok_b = _export_and_send_table(df_b, "broker_summary", m, is_force)

        # 4. G4: Hanya jika KEDUA tabel sukses, buka koneksi singkat untuk DELETE
        if ok_h and ok_b:
            with engine.connect() as del_conn:
                with del_conn.begin():
                    del_conn.execute(
                        text("DELETE FROM harga_saham WHERE tanggal >= :s AND tanggal < :e"),
                        {"s": month_start, "e": next_month_start}
                    )
                    del_conn.execute(
                        text("DELETE FROM broker_summary WHERE date >= :s AND date < :e"),
                        {"s": month_start, "e": next_month_start}
                    )
            status_str = "completed_force" if is_force else "completed"
            _mark_completed(m, status_str, dialect)
            logger.info(f"🎉 Bulan {m} RESMI DITUTUP ({status_str}) & data dibersihkan!")
        else:
            logger.error(
                f"⚠️ Gagal arsipkan bulan {m} (harga_ok={ok_h}, broksum_ok={ok_b}). "
                f"Data TIDAK dihapus agar bisa di-retry pada run berikutnya."
            )

    # 5. Cleanup bot_error_logs & harvester_gaps yang berusia > 60 hari
    try:
        cutoff_60d = datetime.now(timezone.utc) - timedelta(days=60)
        with engine.begin() as clean_conn:
            clean_conn.execute(text("DELETE FROM bot_error_logs WHERE timestamp < :c"), {"c": cutoff_60d})
            clean_conn.execute(text("DELETE FROM harvester_gaps WHERE last_attempt < :c"), {"c": cutoff_60d})
    except Exception as clean_err:
        logger.warning(f"⚠️ Cleanup log/gap lama gagal: {clean_err}")

    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logger.info("Starting Standalone Archiver Process...")
    archive_and_delete_old_data()
    logger.info("Archiver Process Finished.")
