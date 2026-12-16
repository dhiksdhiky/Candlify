"""
lib/pre_breakout_report.py — Hybrid Dynamic Pre-Breakout Performance Report
===========================================================================
Menghitung evaluasi performa sinyal Pre-Breakout dari `candlify_signals` dan `harga_saham`
(window T+1 s/d T+10) secara konservatif & realistis:
- Entry price realistis: Open T+1 (fallback Close T0 jika open kosong) + fee round-trip 0.40%.
- Stop Loss Struktural: `support_base` (min low base w7) - 1 IDX tick, di-clamp pada risiko [2.5%, 7.5%].
- Target R-Multiple: +2.0R (HIT) dan +3.5R (HIT SUPER).
- Tie-Breaker Konservatif: cek gap Open lebih dulu, lalu pada candle yang sama Low <= SL dicek
  SEBELUM High >= TP.
- Read-only pada HTTP GET (`persist_freeze=False`): migrasi & freeze hanya dieksekusi oleh worker.
"""

import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text
from lib.db import get_engine
from lib.metrics import get_idx_tick_size

logger = logging.getLogger("candlify.pre_breakout_report")

_REPORT_CACHE: Dict[str, Any] = {"timestamp": 0.0, "markdown_section": None, "notes_hash": None}
_REPORT_LOCK = threading.Lock()
_REPORT_TTL = 600.0

ROUND_TRIP_FEE = 0.004  # 0.15% beli + 0.25% jual

PLACEHOLDER_TAG = "<!-- LIVE_PRE_BREAKOUT_SCORECARD -->"
NOTES_PATTERN = re.compile(
    r"<!--\s*FORENSIC_NOTES_START\s*(.*?)\s*FORENSIC_NOTES_END\s*-->",
    re.DOTALL,
)

MONTH_NAMES_ID = {
    "01": "Jan", "02": "Feb", "03": "Mar", "04": "Apr",
    "05": "Mei", "06": "Jun", "07": "Jul", "08": "Agu",
    "09": "Sep", "10": "Okt", "11": "Nov", "12": "Des",
}


def clear_report_cache() -> None:
    with _REPORT_LOCK:
        _REPORT_CACHE["timestamp"] = 0.0
        _REPORT_CACHE["markdown_section"] = None
        _REPORT_CACHE["notes_hash"] = None


def parse_forensic_notes(markdown_text: str) -> Dict[str, str]:
    notes_map: Dict[str, str] = {}
    match = NOTES_PATTERN.search(markdown_text or "")
    if not match:
        return notes_map

    block = match.group(1)
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            key_part, note_part = line.split(":", 1)
            key_clean = key_part.strip().upper()
            note_clean = note_part.strip()
            if "|" in key_clean and note_clean:
                notes_map[key_clean] = note_clean
    return notes_map


def _fmt_rp(val: float) -> str:
    try:
        return f"Rp {int(round(val)):,}".replace(",", ".")
    except Exception:
        return f"Rp {val}"


def _fmt_month_id(ym: str) -> str:
    parts = ym.split("-")
    if len(parts) != 2:
        return ym
    return f"{MONTH_NAMES_ID.get(parts[1], parts[1])} {parts[0]}"


def _resolve_structural_sl(entry: float, support_base: Optional[float]) -> float:
    """Compute structural SL = support_base - 1 tick, clamped to [entry * 0.925, entry * 0.975]."""
    if entry <= 0:
        return 0.0
    if support_base and support_base > 0:
        raw_sl = float(support_base) - get_idx_tick_size(float(support_base))
    else:
        raw_sl = entry * 0.96
    min_sl = entry * 0.925
    max_sl = entry * 0.975
    return round(max(min_sl, min(max_sl, raw_sl)), 2)


def _compute_net_ret_and_r(entry: float, exit_p: float, risk_per_share: float) -> Tuple[float, float]:
    """Return (net_return_pct after 0.40% fee, r_multiple)."""
    if entry <= 0:
        return 0.0, 0.0
    net_ret_pct = round((((exit_p - entry) / entry) - ROUND_TRIP_FEE) * 100.0, 1)
    net_pnl_per_share = (exit_p - entry) - (entry * ROUND_TRIP_FEE)
    r_mult = round(net_pnl_per_share / risk_per_share, 2) if risk_per_share > 0 else 0.0
    return net_ret_pct, r_mult


def evaluate_all_signals_from_db(persist_freeze: bool = False) -> Dict[str, Any]:
    """
    Evaluasi sinyal historis di `candlify_signals`:
    - Sinyal yang sudah selesai (`eval_is_closed = True`) dibaca langsung tanpa query `harga_saham`.
    - Sinyal yang belum selesai dievaluasi konservatif dari Open T+1, SL struktural, & R-multiple.
    - Hanya melakukan UPDATE freeze jika `persist_freeze=True` (dipanggil worker, bukan HTTP GET).
    """
    engine = get_engine()
    if not engine:
        return {"success": False, "error": "Database tidak terhubung", "records": []}

    is_sqlite = engine.dialect.name == "sqlite"

    try:
        with engine.connect() as conn:
            # Cek kolom opsional secara read-only agar kompatibel dengan schema lama di unit test
            sig_cols: set = set()
            if is_sqlite:
                cur_cols = conn.execute(text("PRAGMA table_info(candlify_signals)")).fetchall()
                sig_cols = {str(r[1]) for r in cur_cols}
            else:
                cur_cols = conn.execute(
                    text("SELECT column_name FROM information_schema.columns WHERE table_name = 'candlify_signals'")
                ).fetchall()
                sig_cols = {str(r[0]) for r in cur_cols}

            has_eval_cols = {"eval_status", "eval_is_closed", "eval_p_last"}.issubset(sig_cols)
            has_support_col = "support_base" in sig_cols

            support_sel = "support_base" if has_support_col else "NULL AS support_base"
            if has_eval_cols:
                eval_sel = (
                    "eval_status, eval_max_gain, eval_max_dd, eval_p_max, "
                    "eval_p_min, eval_p_last, eval_event_day, eval_days_elapsed, eval_is_closed"
                )
            else:
                eval_sel = (
                    "NULL AS eval_status, NULL AS eval_max_gain, NULL AS eval_max_dd, NULL AS eval_p_max, "
                    "NULL AS eval_p_min, NULL AS eval_p_last, 0 AS eval_event_day, 0 AS eval_days_elapsed, 0 AS eval_is_closed"
                )

            sig_rows = conn.execute(
                text(f"""
                    SELECT
                        id, date, ticker, price, score, range_7, volume_dry_ratio,
                        top_accumulator, dominance, aar, is_pocket_pivot,
                        {support_sel},
                        {eval_sel}
                    FROM candlify_signals
                    ORDER BY date DESC, score DESC
                """)
            ).fetchall()

            if not sig_rows:
                return {
                    "success": True,
                    "latest_market_date": None,
                    "total": 0,
                    "frozen_count": 0,
                    "live_evaluated_count": 0,
                    "records": [],
                }

            latest_market_date = conn.execute(text("SELECT MAX(tanggal) FROM harga_saham")).scalar()
            latest_market_str = str(latest_market_date)[:10] if latest_market_date else None

            frozen_records: List[Dict[str, Any]] = []
            open_rows = []

            for r in sig_rows:
                p0 = float(r[3] or 0.0)
                if p0 <= 0:
                    continue

                is_closed = bool(r[20]) and bool(r[12])
                if is_closed:
                    p_last = float(r[17] if r[17] is not None else p0)
                    sup_val = float(r[11]) if r[11] is not None else None
                    sl_p = _resolve_structural_sl(p0, sup_val)
                    risk = max(1.0, p0 - sl_p)
                    ret_pct = float(r[13] if r[13] is not None else 0.0)
                    st_str = str(r[12])
                    if "STOP" in st_str:
                        r_mult = round(((p0 * (float(r[14] or -4.0) / 100.0)) / risk), 2)
                        ret_pct = float(r[14] if r[14] is not None else ret_pct)
                    elif "SUPER" in st_str:
                        r_mult = 3.5
                    elif "HIT" in st_str:
                        r_mult = 2.0
                    else:
                        _, r_mult = _compute_net_ret_and_r(p0, p_last, risk)

                    cur_pnl = round(((p_last - p0) / p0) * 100.0, 1)
                    frozen_records.append({
                        "date": str(r[1])[:10],
                        "ticker": str(r[2]),
                        "p0": p0,
                        "entry": p0,
                        "sl": sl_p,
                        "score": int(r[4] or 0),
                        "top_acc": str(r[7] or "-"),
                        "dom": float(r[8] or 0.0),
                        "aar": float(r[9] or 1.0),
                        "days_elapsed": int(r[19] or 0),
                        "p_max": float(r[15] if r[15] is not None else p0),
                        "p_min": float(r[16] if r[16] is not None else p0),
                        "p_last": p_last,
                        "max_gain": float(r[13] or 0.0),
                        "max_dd": float(r[14] or 0.0),
                        "ret_pct": ret_pct,
                        "r_multiple": r_mult,
                        "cur_pnl": cur_pnl,
                        "status": st_str,
                        "event_day": int(r[18] or 0),
                    })
                else:
                    open_rows.append(r)

            price_map: Dict[str, List[Tuple[str, float, float, float, float]]] = {}
            if open_rows:
                open_tickers = sorted({str(r[2]) for r in open_rows if r[2]})
                # Tarik 14 hari kalender sebelum min_open_date agar bisa hitung fallback support_base bila NULL
                min_open_date = min(str(r[1])[:10] for r in open_rows)
                placeholders = ", ".join([f":t_{i}" for i in range(len(open_tickers))])
                params: Dict[str, Any] = {f"t_{i}": open_tickers[i] for i in range(len(open_tickers))}
                params["min_d"] = min_open_date

                # Ambil dari tanggal lebih awal untuk support_base fallback
                from datetime import datetime, timedelta
                min_dt_lookback = (datetime.strptime(min_open_date, "%Y-%m-%d").date() - timedelta(days=16)).strftime("%Y-%m-%d")
                params["min_d"] = min_dt_lookback

                price_rows = conn.execute(
                    text(f"""
                        SELECT ticker, tanggal, open, high, low, close
                        FROM harga_saham
                        WHERE ticker IN ({placeholders})
                          AND tanggal >= :min_d
                        ORDER BY ticker ASC, tanggal ASC
                    """),
                    params,
                ).fetchall()

                for pr in price_rows:
                    tkr = str(pr[0])
                    price_map.setdefault(tkr, []).append(
                        (
                            str(pr[1])[:10],
                            float(pr[2] or 0.0),
                            float(pr[3] or 0.0),
                            float(pr[4] or 0.0),
                            float(pr[5] or 0.0),
                        )
                    )

        live_records: List[Dict[str, Any]] = []
        to_freeze_updates: List[Dict[str, Any]] = []

        for r in open_rows:
            row_id = int(r[0])
            sig_date = str(r[1])[:10]
            ticker = str(r[2])
            p0 = float(r[3] or 0.0)
            score = int(r[4] or 0)
            top_acc = str(r[7] or "-")
            dom = float(r[8] or 0.0)
            aar = float(r[9] or 1.0)
            support_col = float(r[11]) if r[11] is not None else None

            all_t_bars = price_map.get(ticker, [])
            bars = [b for b in all_t_bars if b[0] > sig_date][:10]
            days_elapsed = len(bars)

            if days_elapsed == 0:
                sl_est = _resolve_structural_sl(p0, support_col)
                live_records.append({
                    "date": sig_date,
                    "ticker": ticker,
                    "p0": p0,
                    "entry": p0,
                    "sl": sl_est,
                    "score": score,
                    "top_acc": top_acc,
                    "dom": dom,
                    "aar": aar,
                    "days_elapsed": 0,
                    "p_max": p0,
                    "p_min": p0,
                    "p_last": p0,
                    "max_gain": 0.0,
                    "max_dd": 0.0,
                    "ret_pct": 0.0,
                    "r_multiple": 0.0,
                    "cur_pnl": 0.0,
                    "status": "⏳ RUNNING",
                    "event_day": 0,
                })
                continue

            # Entry realistis: Open T+1 (bar pertama setelah tanggal sinyal)
            first_open = bars[0][1]
            entry = first_open if first_open > 0 else p0

            # Structural SL dari support_base (fallback min low 7 bar sebelum/pada sig_date)
            if support_col is None:
                pre_bars = [b for b in all_t_bars if b[0] <= sig_date][-7:]
                if pre_bars:
                    support_col = min(b[3] for b in pre_bars if b[3] > 0) if any(b[3] > 0 for b in pre_bars) else None
            sl_price = _resolve_structural_sl(entry, support_col)
            risk_per_share = max(1.0, entry - sl_price)
            tp_hit = entry + 2.0 * risk_per_share
            tp_super = entry + 3.5 * risk_per_share

            p_max = max(b[2] for b in bars)
            p_min = min(b[3] for b in bars)
            p_last = bars[-1][4]
            max_gain = round(((p_max - entry) / entry) * 100.0, 1)
            max_dd = round(((p_min - entry) / entry) * 100.0, 1)
            cur_pnl = round((((p_last - entry) / entry) - ROUND_TRIP_FEE) * 100.0, 1)

            hit_super = False
            hit_target = False
            stopped_out = False
            event_day = 0
            exit_price = p_last

            for idx, (_, b_open, b_high, b_low, _) in enumerate(bars, 1):
                op = b_open if b_open > 0 else entry
                # 1. Gap Open check dulu
                if op <= sl_price:
                    stopped_out = True
                    event_day = idx
                    exit_price = op
                    break
                if op >= tp_super:
                    hit_super = True
                    hit_target = True
                    event_day = idx
                    exit_price = op
                    break
                if op >= tp_hit:
                    hit_target = True
                    event_day = idx
                    exit_price = op
                    break

                # 2. Konservatif tie-breaker: Low <= SL dicek SEBELUM High >= TP
                if b_low <= sl_price:
                    stopped_out = True
                    event_day = idx
                    exit_price = sl_price
                    break
                if b_high >= tp_super:
                    hit_super = True
                    hit_target = True
                    event_day = idx
                    exit_price = tp_super
                    break
                if b_high >= tp_hit:
                    hit_target = True
                    event_day = idx
                    exit_price = tp_hit
                    break

            is_terminal = False
            if hit_super:
                status = "🎯 HIT (SUPER)"
                is_terminal = True
            elif hit_target:
                status = "🎯 HIT"
                is_terminal = True
            elif stopped_out:
                status = "🛑 STOP OUT"
                is_terminal = True
            elif days_elapsed < 10:
                status = "⏳ RUNNING"
            else:
                status = "⚪ EXPIRED"
                is_terminal = True

            ret_pct, r_mult = _compute_net_ret_and_r(entry, exit_price, risk_per_share)

            rec = {
                "date": sig_date,
                "ticker": ticker,
                "p0": p0,
                "entry": entry,
                "sl": sl_price,
                "score": score,
                "top_acc": top_acc,
                "dom": dom,
                "aar": aar,
                "days_elapsed": days_elapsed,
                "p_max": p_max,
                "p_min": p_min,
                "p_last": p_last,
                "max_gain": max_gain,
                "max_dd": max_dd,
                "ret_pct": ret_pct,
                "r_multiple": r_mult,
                "cur_pnl": cur_pnl,
                "status": status,
                "event_day": event_day,
            }
            live_records.append(rec)

            if is_terminal and persist_freeze and has_eval_cols:
                to_freeze_updates.append({
                    "id": row_id,
                    "eval_status": status,
                    "eval_max_gain": ret_pct if "HIT" in status else max_gain,
                    "eval_max_dd": ret_pct if "STOP" in status else max_dd,
                    "eval_p_max": p_max,
                    "eval_p_min": p_min,
                    "eval_p_last": p_last,
                    "eval_event_day": event_day,
                    "eval_days_elapsed": days_elapsed,
                    "eval_is_closed": 1 if is_sqlite else True,
                })

        if to_freeze_updates and persist_freeze and has_eval_cols:
            try:
                with engine.begin() as wconn:
                    wconn.execute(
                        text("""
                            UPDATE candlify_signals
                            SET
                                eval_status = :eval_status,
                                eval_max_gain = :eval_max_gain,
                                eval_max_dd = :eval_max_dd,
                                eval_p_max = :eval_p_max,
                                eval_p_min = :eval_p_min,
                                eval_p_last = :eval_p_last,
                                eval_event_day = :eval_event_day,
                                eval_days_elapsed = :eval_days_elapsed,
                                eval_is_closed = :eval_is_closed
                            WHERE id = :id
                        """),
                        to_freeze_updates,
                    )
            except Exception as freeze_err:
                logger.warning(f"Gagal menyimpan freeze evaluasi sinyal: {freeze_err}")

        all_records = sorted(frozen_records + live_records, key=lambda x: (x["date"], x["score"]), reverse=True)

        return {
            "success": True,
            "latest_market_date": latest_market_str,
            "total": len(all_records),
            "frozen_count": len(frozen_records),
            "live_evaluated_count": len(live_records),
            "newly_frozen_count": len(to_freeze_updates),
            "records": all_records,
        }
    except Exception as e:
        logger.error(f"Error evaluating pre-breakout signals: {e}", exc_info=True)
        return {"success": False, "error": str(e), "records": []}


def build_live_scorecard_markdown(forensic_notes: Optional[Dict[str, str]] = None) -> str:
    """
    Bangun blok Markdown live scorecard (Open T+1, Structural SL, R-multiple Expectancy)
    dari Neon DB & gabungkan dengan catatan forensik manual.
    """
    notes_map = forensic_notes or {}
    eval_res = evaluate_all_signals_from_db(persist_freeze=False)

    if not eval_res.get("success"):
        err = eval_res.get("error", "Koneksi database tidak tersedia")
        return f"> ⚠️ *Data scorecard live belum dapat dimuat dari Neon DB ({err}).*"

    records = eval_res.get("records", [])
    latest_dt = eval_res.get("latest_market_date") or "-"

    if not records:
        return "> ℹ️ *Belum ada sinyal historis tersimpan pada tabel `candlify_signals`.*"

    running = [r for r in records if "RUNNING" in r["status"]]
    hits = [r for r in records if "HIT" in r["status"]]
    stops = [r for r in records if "STOP" in r["status"]]
    expired = [r for r in records if "EXPIRED" in r["status"]]
    closed = hits + stops + expired

    win_rate = round((len(hits) / len(closed)) * 100.0, 1) if closed else 0.0
    avg_r = round(sum(r.get("r_multiple", 0.0) for r in closed) / len(closed), 2) if closed else 0.0
    avg_hit_ret = round(sum(r.get("ret_pct", r["max_gain"]) for r in hits) / len(hits), 1) if hits else 0.0
    avg_stop_ret = round(sum(r.get("ret_pct", r["max_dd"]) for r in stops) / len(stops), 1) if stops else 0.0

    v2_records = [r for r in records if r["date"] >= "2026-10-16"]
    v2_hits = [r for r in v2_records if "HIT" in r["status"]]
    v2_closed = [r for r in v2_records if "RUNNING" not in r["status"]]
    v2_wr = f"{round((len(v2_hits) / len(v2_closed)) * 100.0, 1)}%" if v2_closed else "Menunggu penutupan window T+10"
    v2_exp = f"{round(sum(r.get('r_multiple', 0.0) for r in v2_closed) / len(v2_closed), 2):+.2f}R" if v2_closed else "—"

    lines: List[str] = []
    lines.append(
        f"> 🔄 **Live Scorecard Neon DB (Open T+1 • Fee 0.40% • Structural SL)** • "
        f"Data Harga Terakhir: **`{latest_dt}`** • Total Sinyal Terekam: **`{len(records)}`**"
    )
    lines.append("")
    lines.append("| Ringkasan Metrik Keseluruhan (V1 + V2) | Nilai |")
    lines.append("| :--- | :---: |")
    lines.append(f"| 🎯 **Total HIT (+2.0R s/d +3.5R)** | **{len(hits)} sinyal** *(Avg Net Return: `+{avg_hit_ret}%`)* |")
    lines.append(f"| ⏳ **Sedang Berjalan (`RUNNING` $< T+10$)** | **{len(running)} sinyal** |")
    lines.append(f"| 🛑 **Total STOP OUT (Structural SL)** | **{len(stops)} sinyal** *(Avg Net Loss: `{avg_stop_ret}%`)* |")
    lines.append(f"| ⚪ **EXPIRED (Datar 10 Hari)** | **{len(expired)} sinyal** |")
    lines.append(f"| 📈 **Win Rate & Expectancy (Selesai)** | **{win_rate}%** *({len(hits)}/{len(closed)})* • **`{avg_r:+.2f}R` / trade** |")
    lines.append(f"| 🚀 **Tracking Khusus Era V2 ($\\ge$ 16 Okt 2026)** | **{len(v2_records)} sinyal** *(WR: {v2_wr} • Exp: {v2_exp})* |")
    lines.append("")

    monthly_groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in records:
        ym = str(r["date"])[:7]
        monthly_groups.setdefault(ym, []).append(r)

    if monthly_groups:
        lines.append("### 📅 Rekap Kinerja per Bulan")
        lines.append("")
        lines.append("| Bulan | Total | 🎯 HIT | 🛑 Stop Out | ⏳ Running | Win Rate | Expectancy (R) |")
        lines.append("| :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
        for ym in sorted(monthly_groups.keys(), reverse=True):
            grp = monthly_groups[ym]
            m_hits = [x for x in grp if "HIT" in x["status"]]
            m_stops = [x for x in grp if "STOP" in x["status"]]
            m_run = [x for x in grp if "RUNNING" in x["status"]]
            m_closed = [x for x in grp if "RUNNING" not in x["status"]]
            m_wr = f"**{round((len(m_hits) / len(m_closed)) * 100.0, 1)}%**" if m_closed else "—"
            m_exp = f"**{round(sum(x.get('r_multiple', 0.0) for x in m_closed) / len(m_closed), 2):+.2f}R**" if m_closed else "—"
            lines.append(
                f"| **{_fmt_month_id(ym)}** | {len(grp)} | {len(m_hits)} | {len(m_stops)} | {len(m_run)} | {m_wr} | {m_exp} |"
            )
        lines.append("")

    lines.append("### ⏳ A. Sinyal Aktif Berjalan (`RUNNING`)")
    lines.append("")
    if not running:
        lines.append("*Tidak ada sinyal yang sedang berstatus RUNNING saat ini.*")
    else:
        lines.append("| Tanggal | Ticker | Skor | Entry (`Open T+1`) | SL | Hari | Close | Net P&L | Status | Evaluasi |")
        lines.append("| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |")
        for r in running:
            key = f"{r['date']}|{r['ticker']}".upper()
            note = notes_map.get(key, "—")
            pnl_str = f"{r['cur_pnl']:+.1f}%"
            lines.append(
                f"| {r['date']} | **{r['ticker']}** | {r['score']} | {_fmt_rp(r.get('entry', r['p0']))} | "
                f"{_fmt_rp(r.get('sl', 0))} | T+{r['days_elapsed']} | {_fmt_rp(r['p_last'])} | **{pnl_str}** | {r['status']} | {note} |"
            )
    lines.append("")

    lines.append("### 🎯 B. Histori Sinyal Berhasil (`HIT`)")
    lines.append("")
    if not hits:
        lines.append("*Belum ada sinyal selesai yang mencapai target HIT.*")
    else:
        hits_sorted = sorted(hits, key=lambda x: (x["date"], x.get("r_multiple", 0)), reverse=True)
        lines.append("| Tanggal | Ticker | Skor | Entry (`Open T+1`) | Net Return | R-Mult | Status | Evaluasi |")
        lines.append("| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |")
        for r in hits_sorted[:30]:
            key = f"{r['date']}|{r['ticker']}".upper()
            default_note = f"Target T+{r['event_day']} (High {_fmt_rp(r['p_max'])})" if r["event_day"] > 0 else "—"
            note = notes_map.get(key, default_note)
            ret_v = r.get("ret_pct", r["max_gain"])
            r_v = r.get("r_multiple", 2.0)
            lines.append(
                f"| {r['date']} | **{r['ticker']}** | {r['score']} | {_fmt_rp(r.get('entry', r['p0']))} | "
                f"**+{ret_v:.1f}%** | **+{r_v:.2f}R** | {r['status']} | {note} |"
            )
    lines.append("")

    failed_or_exp = sorted(stops + expired, key=lambda x: (x["date"], x.get("r_multiple", 0)), reverse=True)
    lines.append("### 🛑 C. Histori Sinyal Gagal / Datar Terbaru (Bahan Audit Rumus)")
    lines.append("")
    if not failed_or_exp:
        lines.append("*Belum ada sinyal STOP OUT atau EXPIRED.*")
    else:
        lines.append("| Tanggal | Ticker | Skor | Entry (`Open T+1`) | Net Return | R-Mult | Status | Evaluasi |")
        lines.append("| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |")
        for r in failed_or_exp[:20]:
            key = f"{r['date']}|{r['ticker']}".upper()
            default_note = f"Cut loss T+{r['event_day']}" if "STOP" in r["status"] and r["event_day"] > 0 else "—"
            note = notes_map.get(key, default_note)
            ret_v = r.get("ret_pct", r["max_dd"])
            r_v = r.get("r_multiple", -1.0)
            lines.append(
                f"| {r['date']} | **{r['ticker']}** | {r['score']} | {_fmt_rp(r.get('entry', r['p0']))} | "
                f"{ret_v:+.1f}% | {r_v:+.2f}R | {r['status']} | {note} |"
            )
        if len(failed_or_exp) > 20:
            lines.append("")
            lines.append(f"*Menampilkan 20 sinyal terbaru dari total {len(failed_or_exp)} sinyal gagal/datar historis.*")

    return "\n".join(lines)


def render_hybrid_pre_breakout_doc(raw_markdown: str) -> str:
    if PLACEHOLDER_TAG not in raw_markdown:
        return raw_markdown

    forensic_notes = parse_forensic_notes(raw_markdown)
    now = time.time()

    with _REPORT_LOCK:
        cached_md = _REPORT_CACHE.get("markdown_section")
        cached_notes_hash = _REPORT_CACHE.get("notes_hash")
        cur_notes_hash = hash(tuple(sorted(forensic_notes.items())))
        if cached_md is not None and cached_notes_hash == cur_notes_hash and (now - _REPORT_CACHE["timestamp"] < _REPORT_TTL):
            live_section = cached_md
        else:
            live_section = None

    if live_section is None:
        live_section = build_live_scorecard_markdown(forensic_notes)
        with _REPORT_LOCK:
            _REPORT_CACHE["timestamp"] = now
            _REPORT_CACHE["markdown_section"] = live_section
            _REPORT_CACHE["notes_hash"] = hash(tuple(sorted(forensic_notes.items())))

    return raw_markdown.replace(PLACEHOLDER_TAG, live_section)
