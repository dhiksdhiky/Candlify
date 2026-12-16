"""
worker/scanner_bali.py — Pre-Breakout Base Scanner Engine
=========================================================
Mendeteksi pola konsolidasi ketat (Pre-Breakout Base) dengan volume kering
dan konfirmasi akumulasi broker summary (Smart Money / HMB).

Aturan Kuantitatif (Ter-sinkronisasi):
1. Tradability Hard Gate:
   - ADT20 (Rata-rata nilai transaksi 20 hari resmi BEI) >= Rp 1.000.000.000
   - Bebas papan Pemantauan Khusus (FCA) & notasi toksik (X, E, M, Y)
   - Harga >= Rp 50 & bertahan di atas / dekat MA20 (>= -4.0%)
2. Prior Ignition Spike: Lonjakan volume >= 2.0x VMA20 & kenaikan >= 5% dalam 4-28 hari bursa sebelumnya.
3. Tight Base: Rentang konsolidasi 5-7 hari bursa (range_7 <= 8.0% atau HL <= 13.0%) + BBW <= 14.0%.
4. Volume Gate: Volume kering (vol_dry <= 0.40x atau 3D <= 0.45x), atau Pocket Pivot trigger (vol_dry_3d <= 0.65x).
5. Broksum Smart Money (Strict Base Window + Freshness Guard):
   - Hanya menghitung broker summary di dalam jendela konsolidasi (w7 = 5-7 hari bursa).
   - Minimal >= 3 hari bursa broksum aktif di dalam base & maksimal tertinggal 2 hari bursa.
   - HMB Net-Inventory & Smoothed AAR via `lib.metrics`.
"""

import os
import sys

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

import logging
from datetime import datetime, date, timedelta
from typing import Optional, List, Dict, Any, Set

import pandas as pd
import numpy as np
from sqlalchemy import text

_WORKER_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_WORKER_DIR)
if _WORKER_DIR not in sys.path:
    sys.path.insert(0, _WORKER_DIR)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from db_config import engine, get_dialect
from lib.metrics import calc_net_inventory_hmb, calc_hhi_aar

logger = logging.getLogger("BaliScanner")
if not logger.handlers:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )

DEFAULT_MIN_ADT20 = 1_000_000_000.0
TOXIC_NOTATIONS = {"X", "E", "M", "Y"}


def _to_date(val: Any) -> Optional[date]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, pd.Timestamp):
        return val.date()
    if isinstance(val, str):
        return datetime.strptime(val[:10], "%Y-%m-%d").date()
    return None


def _lerp_score(val: float, low_x: float, high_x: float, low_pts: float, high_pts: float) -> float:
    """Linear interpolation clamped between [min(low_pts, high_pts), max(low_pts, high_pts)]."""
    if high_x == low_x:
        return high_pts
    t = (val - low_x) / (high_x - low_x)
    t = max(0.0, min(1.0, t))
    return low_pts + t * (high_pts - low_pts)


def _has_toxic_notation(board: str, notasi: str) -> bool:
    if board and "pemantauan" in board.lower():
        return True
    if not notasi:
        return False
    tokens = {tok.strip().upper() for tok in str(notasi).replace(";", ",").split(",") if tok.strip()}
    return bool(tokens & TOXIC_NOTATIONS)


def calculate_score(
    range_7: float,
    vol_dry: float,
    bbw: float,
    price: float,
    hmb: Optional[float],
    has_acc: bool,
    dominance: float = 0.0,
    clv: float = 0.0,
    aar: float = 1.0,
    up_down_vol_ratio: float = 1.0,
    is_pocket_pivot: bool = False,
) -> int:
    """
    Menghitung skor kualitas sinyal pre-breakout (0-100 poin) secara kontinu (tanpa step cliffs):
    1. Volatility Contraction (range_7 + bbw gabung)        : max 25 pts
    2. Volume Dry-Up + Close-to-Close Up/Down Vol Ratio     : max 20 pts
    3. Smart Money (HMB Asimetris, Dominance, AAR)          : max 40 pts (0 pts jika has_acc=False)
    4. Price Absorption (CLV 3D)                            : max 15 pts
    """
    # 1. Volatility Contraction (Max 25 pts: 15 from range_7, 10 from bbw)
    range_pts = _lerp_score(range_7, 3.0, 10.0, 15.0, 2.0)
    bbw_pts = _lerp_score(bbw, 6.0, 14.0, 10.0, 2.0)

    # 2. Volume Dry-Up & Up/Down Vol Ratio (Max 20 pts: 12 from vol_dry, 8 from U/D ratio)
    dry_pts = _lerp_score(vol_dry, 0.15, 0.50, 12.0, 2.0)
    ud_pts = _lerp_score(up_down_vol_ratio, 0.80, 1.50, 1.0, 8.0)

    # 3. Smart Money (Max 40 pts; strictly 0 if no net accumulation)
    if has_acc:
        if hmb and hmb > 0 and price > 0:
            rel_diff = (price - hmb) / hmb * 100.0
            if -3.0 <= rel_diff <= 5.0:
                hmb_pts = 16.0
            elif (-6.0 <= rel_diff < -3.0) or (5.0 < rel_diff <= 8.0):
                hmb_pts = 10.0
            else:
                hmb_pts = 4.0
        else:
            hmb_pts = 4.0
        dom_pts = _lerp_score(dominance, 0.0, 35.0, 2.0, 14.0)
        aar_pts = _lerp_score(aar, 0.8, 2.0, 1.0, 10.0)
        smart_pts = hmb_pts + dom_pts + aar_pts
    else:
        smart_pts = 0.0

    # 4. Price Absorption CLV (Max 15 pts)
    clv_pts = _lerp_score(clv, -0.50, 0.65, 1.0, 15.0)

    total = range_pts + bbw_pts + dry_pts + ud_pts + smart_pts + clv_pts
    return min(100, max(0, int(round(total))))


def _load_emiten_meta() -> Dict[str, Dict[str, str]]:
    meta: Dict[str, Dict[str, str]] = {}
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT kode, papan_pencatatan, notasi_khusus FROM daftar_saham")).fetchall()
            for r in rows:
                if r[0]:
                    meta[str(r[0]).strip().upper()] = {
                        "board": str(r[1] or "Pengembangan").strip(),
                        "notasi": str(r[2] or "").strip(),
                    }
    except Exception as e:
        logger.warning(f"⚠️ Gagal mengambil metadata daftar_saham: {e}")
    return meta


def scan_pre_breakout(
    target_date: date,
    df_prices_all: Optional[pd.DataFrame] = None,
    emiten_meta: Optional[Dict[str, Dict[str, str]]] = None,
    min_adt20: float = DEFAULT_MIN_ADT20,
) -> List[Dict[str, Any]]:
    """
    Menjalankan pemindaian pre-breakout untuk tanggal trading tertentu.
    """
    logger.info(f"🔍 Memulai pemindaian Pre-Breakout Base untuk tanggal: {target_date}...")

    lookback_start = target_date - timedelta(days=90)
    if df_prices_all is None:
        query_prices = text("""
            SELECT ticker, tanggal, open, high, low, close, volume, COALESCE(value, 0) AS value
            FROM harga_saham
            WHERE tanggal >= :start_date AND tanggal <= :end_date
            ORDER BY ticker, tanggal ASC
        """)
        with engine.connect() as conn:
            df_prices = pd.read_sql(
                query_prices,
                conn,
                params={
                    "start_date": lookback_start.strftime("%Y-%m-%d"),
                    "end_date": target_date.strftime("%Y-%m-%d"),
                },
            )
    else:
        df_prices = df_prices_all[
            (df_prices_all["norm_date"] >= lookback_start) & (df_prices_all["norm_date"] <= target_date)
        ]

    if df_prices.empty:
        logger.warning(f"⚠️ Tidak ada data harga saham untuk tanggal {target_date}.")
        return []

    if "tanggal" in df_prices.columns and not pd.api.types.is_datetime64_any_dtype(df_prices["tanggal"]):
        df_prices = df_prices.copy()
        df_prices["tanggal"] = pd.to_datetime(df_prices["tanggal"])

    if emiten_meta is None:
        emiten_meta = _load_emiten_meta()

    target_dt = pd.to_datetime(target_date)
    candidates = []

    for ticker, sub in df_prices.groupby("ticker"):
        t_clean = str(ticker).strip().upper()
        meta = emiten_meta.get(t_clean, {"board": "Pengembangan", "notasi": ""})
        if _has_toxic_notation(meta["board"], meta["notasi"]):
            continue

        sub = sub.sort_values("tanggal").reset_index(drop=True)
        idx_match = sub[sub["tanggal"] == target_dt].index
        if len(idx_match) == 0:
            continue
        curr_i = idx_match[0]
        if curr_i < 15:
            continue

        vma20 = sub["volume"].rolling(20, min_periods=5).mean()
        ma20 = sub["close"].rolling(20, min_periods=5).mean()
        std20 = sub["close"].rolling(20, min_periods=5).std()
        bbw = (4 * std20) / ma20 * 100.0
        pct = sub["close"].pct_change()

        raw_val = sub["value"] if "value" in sub.columns else pd.Series(0.0, index=sub.index)
        eff_val = np.where(raw_val.fillna(0) > 0, raw_val, sub["close"] * sub["volume"])
        adt20_series = pd.Series(eff_val, index=sub.index).rolling(20, min_periods=5).mean()

        is_spike = (sub["volume"] / vma20.shift(1).replace(0, np.nan) >= 2.0) & (pct >= 0.05)

        # 1. Prior spike check in 4..28 trading days prior
        spike_window = is_spike.iloc[max(0, curr_i - 28) : max(0, curr_i - 3)]
        if not spike_window.any():
            continue

        # 2. Consolidation window (last 7 trading days)
        w7_start = max(0, curr_i - 6)
        w7 = sub.iloc[w7_start : curr_i + 1]
        if len(w7) < 5:
            continue

        min_c7 = float(w7["close"].min())
        max_c7 = float(w7["close"].max())
        if min_c7 <= 0:
            continue
        close_range_7 = (max_c7 - min_c7) / min_c7 * 100.0

        min_l7 = float(w7["low"].min())
        max_h7 = float(w7["high"].max())
        hl_range_7 = (max_h7 - min_l7) / min_l7 * 100.0 if min_l7 > 0 else 999.0

        curr_vol = float(sub.loc[curr_i, "volume"])
        curr_vma = float(vma20.iloc[curr_i])
        curr_close = float(sub.loc[curr_i, "close"])
        prev_close = float(sub.loc[curr_i - 1, "close"]) if curr_i > 0 else curr_close
        curr_ma20 = float(ma20.iloc[curr_i])
        curr_bbw = float(bbw.iloc[curr_i])
        adt20 = float(adt20_series.iloc[curr_i] or 0.0)

        # Hard tradability gate: liquidity & min price
        if curr_vma <= 0 or curr_close < 50 or adt20 < min_adt20 or pd.isna(curr_bbw) or curr_ma20 <= 0:
            continue

        vol_dry = curr_vol / curr_vma
        vol_dry_3d = float(sub["volume"].iloc[max(0, curr_i - 2) : curr_i + 1].mean()) / curr_vma
        price_to_ma20 = (curr_close - curr_ma20) / curr_ma20 * 100.0

        curr_high = float(sub.loc[curr_i, "high"])
        curr_low = float(sub.loc[curr_i, "low"])
        hl_diff = curr_high - curr_low
        clv = round(((curr_close - curr_low) - (curr_high - curr_close)) / hl_diff, 2) if hl_diff > 0 else 0.0

        # Close-to-Close Up/Down Volume Ratio inside w7
        pct_w7 = pct.iloc[w7_start : curr_i + 1]
        up_days = w7[pct_w7 > 0]
        down_days = w7[pct_w7 < 0]
        up_vol_mean = float(up_days["volume"].mean()) if len(up_days) > 0 else 0.0
        down_vol_mean = float(down_days["volume"].mean()) if len(down_days) > 0 else 0.0
        if down_vol_mean > 0:
            up_down_vol_ratio = round(up_vol_mean / down_vol_mean, 2)
        else:
            up_down_vol_ratio = 1.5 if up_vol_mean > 0 else 1.0

        w3 = sub.iloc[max(0, curr_i - 2) : curr_i + 1]
        hl_diffs = (w3["high"] - w3["low"]).replace(0, np.nan)
        clv_series = ((w3["close"] - w3["low"]) - (w3["high"] - w3["close"])) / hl_diffs
        clv_3d = round(float(clv_series.fillna(0.0).mean()), 2)

        # Pocket Pivot Trigger Detection (strictly requires real down days & >= 0.8x VMA20)
        lb10_start = max(0, curr_i - 10)
        lookback_10 = sub.iloc[lb10_start:curr_i]
        pct_10 = pct.iloc[lb10_start:curr_i]
        down_candles = lookback_10[pct_10 < 0]
        ma5 = float(sub["close"].rolling(5, min_periods=1).mean().iloc[curr_i])
        support_base = round(min_l7, 2)
        if len(down_candles) > 0:
            max_down_vol_10d = float(down_candles["volume"].max())
            is_pocket_pivot = bool(
                (curr_vol > max_down_vol_10d)
                and (curr_vol >= 0.8 * curr_vma)
                and (curr_close > prev_close)
                and (curr_close > ma5)
                and (curr_close <= support_base * 1.05)
            )
        else:
            is_pocket_pivot = False

        tight_ok = (close_range_7 <= 8.0) or (hl_range_7 <= 13.0)
        vol_ok = (vol_dry <= 0.40 or vol_dry_3d <= 0.45) or (is_pocket_pivot and vol_dry_3d <= 0.65)
        if tight_ok and vol_ok and curr_bbw <= 14.0 and price_to_ma20 >= -4.0:
            base_dates = sorted([_to_date(d) for d in w7["tanggal"] if _to_date(d) is not None])
            candidates.append({
                "date": target_date,
                "ticker": t_clean,
                "price": float(curr_close),
                "range_7": round(float(close_range_7), 2),
                "volume_dry_ratio": round(float(min(vol_dry, vol_dry_3d)), 2),
                "bbw": round(float(curr_bbw), 2),
                "price_to_ma20": round(float(price_to_ma20), 2),
                "clv": clv,
                "clv_3d": clv_3d,
                "up_down_vol_ratio": up_down_vol_ratio,
                "is_pocket_pivot": is_pocket_pivot,
                "support_base": support_base,
                "adt20": round(adt20, 0),
                "reg_low": support_base,
                "reg_high": round(max_h7, 2),
                "base_dates": base_dates,
                "base_start_date": base_dates[0] if base_dates else (target_date - timedelta(days=10)),
                "hmb": None,
                "top_accumulator": None,
                "dominance": 0.0,
                "aar": 1.0,
                "board": meta["board"],
                "score": 0,
            })

    logger.info(f"🎯 Ditemukan {len(candidates)} kandidat teknikal likuid pre-breakout pada {target_date}.")
    if not candidates:
        return []

    candidate_tickers = [c["ticker"] for c in candidates]
    cand_map = {c["ticker"]: c for c in candidates}
    min_base_start = min(c["base_start_date"] for c in candidates)

    brok_stats: Dict[str, Dict[str, Any]] = {}
    try:
        placeholders = ", ".join([f":t_{i}" for i in range(len(candidate_tickers))])
        params = {f"t_{i}": candidate_tickers[i] for i in range(len(candidate_tickers))}
        params["start_date"] = min_base_start.strftime("%Y-%m-%d")
        params["end_date"] = target_date.strftime("%Y-%m-%d")

        query_brok = text(f"""
            SELECT ticker, date, broker_code, buy_vol, buy_val, sell_vol, sell_val, net_vol, net_val
            FROM broker_summary
            WHERE ticker IN ({placeholders})
              AND date >= :start_date AND date <= :end_date
        """)

        with engine.connect() as conn:
            df_brok = pd.read_sql(query_brok, conn, params=params)

        if not df_brok.empty:
            df_brok["norm_date"] = df_brok["date"].apply(_to_date)

            for t, g_all in df_brok.groupby("ticker"):
                cand_info = cand_map.get(t, {})
                base_dates_t = cand_info.get("base_dates", [])
                base_start_t = base_dates_t[0] if base_dates_t else min_base_start

                g = g_all[(g_all["norm_date"] >= base_start_t) & (g_all["norm_date"] <= target_date)]
                brok_dates_in_base = sorted([d for d in g["norm_date"].unique() if d is not None])

                min_req_days = min(3, len(base_dates_t)) if base_dates_t else 3
                max_lag_cutoff = base_dates_t[-min(3, len(base_dates_t))] if base_dates_t else (target_date - timedelta(days=4))
                is_brok_fresh_and_valid = (
                    len(brok_dates_in_base) >= min_req_days
                    and brok_dates_in_base[-1] >= max_lag_cutoff
                )

                if not is_brok_fresh_and_valid:
                    brok_stats[t] = {"top_acc": None, "hmb": None, "has_acc": False, "dominance": 0.0, "aar": 1.0}
                    continue

                agg = g.groupby("broker_code").agg({
                    "buy_vol": "sum",
                    "buy_val": "sum",
                    "net_vol": "sum",
                    "net_val": "sum",
                }).reset_index()

                net_buyers = agg[agg["net_val"] > 0].sort_values("net_val", ascending=False)
                if not net_buyers.empty:
                    top_row = net_buyers.iloc[0]
                    top_code = top_row["broker_code"]
                    top_net_val = float(top_row["net_val"])
                    total_pos_net_val = float(net_buyers["net_val"].sum())
                    dominance_pct = round(top_net_val / total_pos_net_val * 100.0, 1) if total_pos_net_val > 0 else 0.0

                    hmb_val, _ = calc_net_inventory_hmb(
                        agg,
                        reg_low=cand_info.get("reg_low"),
                        reg_high=cand_info.get("reg_high"),
                    )
                    _, _, aar_val = calc_hhi_aar(
                        agg[agg["net_val"] > 0]["net_val"].tolist(),
                        agg[agg["net_val"] < 0]["net_val"].tolist(),
                    )
                    brok_stats[t] = {
                        "top_acc": top_code,
                        "hmb": hmb_val,
                        "has_acc": True,
                        "dominance": dominance_pct,
                        "aar": aar_val,
                    }
                else:
                    brok_stats[t] = {"top_acc": None, "hmb": None, "has_acc": False, "dominance": 0.0, "aar": 1.0}
    except Exception as e:
        logger.warning(f"⚠️ Gagal mengecek broker summary: {e}")
        brok_stats = {}

    enriched_signals = []
    for c in candidates:
        t = c["ticker"]
        b_info = brok_stats.get(t, {"top_acc": None, "hmb": None, "has_acc": False, "dominance": 0.0, "aar": 1.0})
        c["top_accumulator"] = b_info["top_acc"]
        c["hmb"] = b_info["hmb"]
        c["dominance"] = b_info.get("dominance", 0.0)
        c["aar"] = b_info.get("aar", 1.0)
        c["score"] = calculate_score(
            range_7=c["range_7"],
            vol_dry=c["volume_dry_ratio"],
            bbw=c["bbw"],
            price=c["price"],
            hmb=c["hmb"],
            has_acc=b_info["has_acc"],
            dominance=c["dominance"],
            clv=c.get("clv_3d", c.get("clv", 0.0)),
            aar=c["aar"],
            up_down_vol_ratio=c.get("up_down_vol_ratio", 1.0),
            is_pocket_pivot=c.get("is_pocket_pivot", False),
        )
        enriched_signals.append(c)

    enriched_signals.sort(key=lambda x: x["score"], reverse=True)
    return enriched_signals


def save_signals_to_db(signals: List[Dict[str, Any]], target_date: date) -> int:
    """
    Upsert sinyal pre-breakout ke `candlify_signals` tanpa menimpa kolom evaluasi (`eval_*`).
    Sinyal basi pada target_date hanya dihapus jika belum berstatus `eval_is_closed`.
    """
    dialect = get_dialect()
    inserted = 0

    with engine.begin() as conn:
        new_tickers = [str(s["ticker"]) for s in signals]
        closed_false_expr = "COALESCE(eval_is_closed, 0) = 0" if dialect == "sqlite" else "COALESCE(eval_is_closed, FALSE) = FALSE"

        if not new_tickers:
            conn.execute(
                text(f"DELETE FROM candlify_signals WHERE date = :target_date AND {closed_false_expr}"),
                {"target_date": target_date},
            )
            logger.info(f"🧹 Sinyal terbuka untuk {target_date} dibersihkan (0 kandidat lolos).")
            return 0

        placeholders = ", ".join([f":nt_{i}" for i in range(len(new_tickers))])
        del_params: Dict[str, Any] = {f"nt_{i}": new_tickers[i] for i in range(len(new_tickers))}
        del_params["target_date"] = target_date
        conn.execute(
            text(f"""
                DELETE FROM candlify_signals
                WHERE date = :target_date
                  AND {closed_false_expr}
                  AND ticker NOT IN ({placeholders})
            """),
            del_params,
        )

        stmt = text("""
            INSERT INTO candlify_signals (
                date, ticker, price, range_7, volume_dry_ratio, bbw, price_to_ma20,
                hmb, top_accumulator, dominance, aar, clv_3d, up_down_vol_ratio,
                is_pocket_pivot, support_base, adt20, score
            ) VALUES (
                :date, :ticker, :price, :range_7, :volume_dry_ratio, :bbw, :price_to_ma20,
                :hmb, :top_accumulator, :dominance, :aar, :clv_3d, :up_down_vol_ratio,
                :is_pocket_pivot, :support_base, :adt20, :score
            )
            ON CONFLICT (date, ticker) DO UPDATE SET
                price = EXCLUDED.price,
                range_7 = EXCLUDED.range_7,
                volume_dry_ratio = EXCLUDED.volume_dry_ratio,
                bbw = EXCLUDED.bbw,
                price_to_ma20 = EXCLUDED.price_to_ma20,
                hmb = EXCLUDED.hmb,
                top_accumulator = EXCLUDED.top_accumulator,
                dominance = EXCLUDED.dominance,
                aar = EXCLUDED.aar,
                clv_3d = EXCLUDED.clv_3d,
                up_down_vol_ratio = EXCLUDED.up_down_vol_ratio,
                is_pocket_pivot = EXCLUDED.is_pocket_pivot,
                support_base = EXCLUDED.support_base,
                adt20 = EXCLUDED.adt20,
                score = EXCLUDED.score
        """)

        payload = []
        for s in signals:
            payload.append({
                "date": s["date"],
                "ticker": str(s["ticker"]),
                "price": float(s["price"]),
                "range_7": float(s["range_7"]),
                "volume_dry_ratio": float(s["volume_dry_ratio"]),
                "bbw": float(s["bbw"]),
                "price_to_ma20": float(s["price_to_ma20"]),
                "hmb": float(s["hmb"]) if s["hmb"] is not None else None,
                "top_accumulator": str(s["top_accumulator"]) if s["top_accumulator"] is not None else None,
                "dominance": float(s.get("dominance") or 0.0),
                "aar": float(s.get("aar") or 1.0),
                "clv_3d": float(s.get("clv_3d") or s.get("clv") or 0.0),
                "up_down_vol_ratio": float(s.get("up_down_vol_ratio") or 1.0),
                "is_pocket_pivot": (1 if s.get("is_pocket_pivot") else 0) if dialect == "sqlite" else bool(s.get("is_pocket_pivot", False)),
                "support_base": float(s["support_base"]) if s.get("support_base") is not None else None,
                "adt20": float(s.get("adt20") or 0.0),
                "score": int(s["score"]),
            })
        conn.execute(stmt, payload)
        inserted = len(payload)

    logger.info(f"💾 Berhasil menyimpan {inserted} sinyal ke candlify_signals untuk {target_date}.")
    return inserted


def _detect_dirty_signal_dates(
    conn,
    latest_date: date,
    touched_dates: Optional[List[Any]] = None,
    lookback_trading_days: int = 10,
) -> List[date]:
    rows = conn.execute(text("""
        SELECT DISTINCT tanggal FROM harga_saham
        WHERE tanggal <= :d
        ORDER BY tanggal DESC LIMIT :lim
    """), {"d": latest_date.strftime("%Y-%m-%d"), "lim": lookback_trading_days}).fetchall()

    recent_dates: List[date] = sorted([_to_date(r[0]) for r in rows if _to_date(r[0]) is not None])
    if not recent_dates:
        return [latest_date]

    min_recent = recent_dates[0]
    touched_set: Set[date] = {_to_date(d) for d in (touched_dates or []) if _to_date(d) is not None}

    sig_rows = conn.execute(text("""
        SELECT date,
               COUNT(*) AS total_sig,
               SUM(CASE WHEN hmb IS NOT NULL THEN 1 ELSE 0 END) AS with_hmb
        FROM candlify_signals
        WHERE date >= :min_d AND date <= :max_d
        GROUP BY date
    """), {"min_d": min_recent.strftime("%Y-%m-%d"), "max_d": latest_date.strftime("%Y-%m-%d")}).fetchall()

    sig_status: Dict[date, Dict[str, int]] = {}
    for sr in sig_rows:
        d_k = _to_date(sr[0])
        if d_k:
            sig_status[d_k] = {"total": int(sr[1] or 0), "with_hmb": int(sr[2] or 0)}

    brok_rows = conn.execute(text("""
        SELECT date, COUNT(DISTINCT ticker) AS ticker_cnt
        FROM broker_summary
        WHERE date >= :min_d AND date <= :max_d
        GROUP BY date
    """), {"min_d": min_recent.strftime("%Y-%m-%d"), "max_d": latest_date.strftime("%Y-%m-%d")}).fetchall()

    brok_counts: Dict[date, int] = {}
    for br in brok_rows:
        d_k = _to_date(br[0])
        if d_k:
            brok_counts[d_k] = int(br[1] or 0)

    dirty_dates: Set[date] = {latest_date}

    for idx, d in enumerate(recent_dates):
        base_window_d = set(recent_dates[max(0, idx - 6) : idx + 1])

        historical_touched = {td for td in touched_set if td < latest_date}
        if historical_touched and (base_window_d & historical_touched):
            dirty_dates.add(d)
            continue

        st = sig_status.get(d)
        recent_2_base = recent_dates[max(0, idx - 1) : idx + 1]
        has_brok_now = any(brok_counts.get(bd, 0) >= 50 for bd in recent_2_base)
        if has_brok_now and st is not None and st["total"] > 0 and st["with_hmb"] == 0:
            dirty_dates.add(d)

    sorted_dirty = sorted(dirty_dates)
    if len(sorted_dirty) > 1:
        logger.info(
            "🔄 [Auto Re-Scan] Terdeteksi %d tanggal dalam 10 hari bursa terakhir yang perlu pembaruan sinyal: %s",
            len(sorted_dirty),
            ", ".join(d.strftime("%Y-%m-%d") for d in sorted_dirty),
        )
    return sorted_dirty


def run_scanner(
    target_date: Optional[date] = None,
    backfill_days: int = 1,
    touched_dates: Optional[List[Any]] = None,
) -> int:
    """
    Entry point untuk pipeline atau CLI.
    Preload harga_saham & daftar_saham satu kali untuk seluruh dirty dates,
    lalu jalankan freeze evaluasi di akhir run worker.
    """
    try:
        from db_config import migrate_schema
        migrate_schema()
    except Exception:
        pass

    total_saved = 0

    with engine.connect() as conn:
        if target_date is None:
            max_d = conn.execute(text("SELECT MAX(tanggal) FROM harga_saham")).scalar()
            if not max_d:
                logger.error("❌ Database harga_saham kosong, scanner dibatalkan.")
                return 0
            target_date = _to_date(max_d)

        if backfill_days > 1:
            trading_dates_res = conn.execute(text("""
                SELECT DISTINCT tanggal FROM harga_saham
                WHERE tanggal <= :d
                ORDER BY tanggal DESC LIMIT :lim
            """), {"d": target_date.strftime("%Y-%m-%d"), "lim": backfill_days}).fetchall()
            dates_to_scan = [_to_date(row[0]) for row in reversed(trading_dates_res) if _to_date(row[0]) is not None]
        else:
            dates_to_scan = _detect_dirty_signal_dates(conn, target_date, touched_dates=touched_dates)

    valid_dates = [d for d in dates_to_scan if d is not None]
    if not valid_dates:
        return 0

    # Preload harga_saham & daftar_saham 1x untuk seluruh window scan
    min_preload = min(valid_dates) - timedelta(days=90)
    max_preload = max(valid_dates)
    with engine.connect() as conn:
        df_prices_all = pd.read_sql(
            text("""
                SELECT ticker, tanggal, open, high, low, close, volume, COALESCE(value, 0) AS value
                FROM harga_saham
                WHERE tanggal >= :start_date AND tanggal <= :end_date
                ORDER BY ticker, tanggal ASC
            """),
            conn,
            params={
                "start_date": min_preload.strftime("%Y-%m-%d"),
                "end_date": max_preload.strftime("%Y-%m-%d"),
            },
        )
    if not df_prices_all.empty:
        df_prices_all["tanggal"] = pd.to_datetime(df_prices_all["tanggal"])
        df_prices_all["norm_date"] = df_prices_all["tanggal"].dt.date

    emiten_meta = _load_emiten_meta()

    for d_obj in valid_dates:
        signals = scan_pre_breakout(d_obj, df_prices_all=df_prices_all, emiten_meta=emiten_meta)
        saved = save_signals_to_db(signals, d_obj)
        total_saved += saved

    # Persist freeze evaluasi sinyal selesai dari worker (bukan dari HTTP GET publik)
    try:
        from lib.pre_breakout_report import evaluate_all_signals_from_db
        evaluate_all_signals_from_db(persist_freeze=True)
    except Exception as eval_err:
        logger.warning(f"⚠️ Evaluasi freeze sinyal pasca-scan dilewati: {eval_err}")

    logger.info(f"✅ Pre-Breakout Scanner selesai. Total sinyal disimpan/diperbarui: {total_saved}.")
    return total_saved


if __name__ == "__main__":
    args = sys.argv[1:]
    target_d = None
    backfill = 1

    if "--date" in args:
        idx = args.index("--date")
        if idx + 1 < len(args):
            target_d = datetime.strptime(args[idx + 1], "%Y-%m-%d").date()

    if "--backfill" in args:
        idx = args.index("--backfill")
        if idx + 1 < len(args):
            backfill = int(args[idx + 1])

    run_scanner(target_date=target_d, backfill_days=backfill)
