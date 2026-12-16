"""
scripts/compare_v1_v2.py — Kalibrasi & Evaluasi V1 vs V2 (Konservatif Open T+1 + R-Multiple)
"""

import os
import sys

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

import pandas as pd
from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lib.db import get_db_engine
from lib.pre_breakout_report import ROUND_TRIP_FEE, _resolve_structural_sl, _compute_net_ret_and_r


def compare_v1_v2():
    engine = get_db_engine()
    if not engine:
        print("Database tidak terhubung.")
        return

    with engine.connect() as conn:
        df_sig = pd.read_sql(text("""
            SELECT s.*, d.nama_perusahaan, d.papan_pencatatan, d.notasi_khusus
            FROM candlify_signals s
            LEFT JOIN daftar_saham d ON s.ticker = d.kode
            ORDER BY s.date ASC, s.score DESC
        """), conn)
        if df_sig.empty:
            print("Belum ada sinyal di candlify_signals.")
            return

        tickers = tuple(df_sig["ticker"].unique())
        placeholders = ", ".join([f":t_{i}" for i in range(len(tickers))])
        params = {f"t_{i}": tickers[i] for i in range(len(tickers))}
        df_p = pd.read_sql(
            text(f"""
                SELECT ticker, tanggal, open, high, low, close, volume
                FROM harga_saham
                WHERE ticker IN ({placeholders})
                ORDER BY ticker, tanggal ASC
            """),
            conn,
            params=params,
        )

    price_map = {t: g.sort_values("tanggal").to_dict("records") for t, g in df_p.groupby("ticker")}

    records = []
    for _, r in df_sig.iterrows():
        t = r["ticker"]
        d_str = str(r["date"])[:10]
        p0 = float(r["price"])
        history = price_map.get(t, [])
        post_bars = [b for b in history if str(b["tanggal"])[:10] > d_str][:10]
        if not post_bars:
            continue

        first_op = float(post_bars[0]["open"] or 0.0)
        entry = first_op if first_op > 0 else p0

        sup_col = float(r["support_base"]) if "support_base" in r and pd.notna(r["support_base"]) else None
        if sup_col is None:
            pre_bars = [b for b in history if str(b["tanggal"])[:10] <= d_str][-7:]
            if pre_bars:
                sup_col = min(float(b["low"]) for b in pre_bars if float(b["low"] or 0) > 0)

        sl_p = _resolve_structural_sl(entry, sup_col)
        risk = max(1.0, entry - sl_p)
        tp_hit = entry + 2.0 * risk
        tp_super = entry + 3.5 * risk

        is_hit = False
        is_stop = False
        exit_p = float(post_bars[-1]["close"])

        for b in post_bars:
            op = float(b["open"] or 0.0) or entry
            hi = float(b["high"] or 0.0)
            lo = float(b["low"] or 0.0)
            if op <= sl_p:
                is_stop = True
                exit_p = op
                break
            if op >= tp_super or op >= tp_hit:
                is_hit = True
                exit_p = op
                break
            if lo <= sl_p:
                is_stop = True
                exit_p = sl_p
                break
            if hi >= tp_super:
                is_hit = True
                exit_p = tp_super
                break
            if hi >= tp_hit:
                is_hit = True
                exit_p = tp_hit
                break

        ret_pct, r_mult = _compute_net_ret_and_r(entry, exit_p, risk)
        records.append({
            "ticker": t,
            "date": d_str,
            "score": int(r["score"] or 0),
            "dom": float(r["dominance"] or 0.0),
            "aar": float(r["aar"] or 1.0),
            "dry": float(r["volume_dry_ratio"] or 0.0),
            "adt20": float(r["adt20"] or 0.0) if "adt20" in r and pd.notna(r["adt20"]) else 0.0,
            "papan": r["papan_pencatatan"] or "Pengembangan",
            "notasi": r["notasi_khusus"] or "",
            "is_hit": is_hit,
            "is_stop": is_stop,
            "ret_pct": ret_pct,
            "r_mult": r_mult,
        })

    df = pd.DataFrame(records)
    if df.empty:
        print("Tidak ada sinyal dengan bar evaluasi T+1.")
        return

    def _summarize(label: str, sub_df: pd.DataFrame):
        n = len(sub_df)
        if n == 0:
            print(f"{label}: 0 sinyal")
            return
        wr = (sub_df["is_hit"].sum() / n) * 100.0
        sr = (sub_df["is_stop"].sum() / n) * 100.0
        exp_r = sub_df["r_mult"].mean()
        avg_ret = sub_df["ret_pct"].mean()
        print(f"{label}: N={n} | WR={wr:.1f}% | Stop={sr:.1f}% | Expectancy={exp_r:+.2f}R | AvgNetRet={avg_ret:+.2f}%")

    print("=" * 72)
    print(f"EVALUASI KONSERVATIF (Open T+1, Fee {ROUND_TRIP_FEE*100:.2f}%, Structural SL, +2R/+3.5R)")
    print("=" * 72)
    _summarize("ALL", df)
    _summarize("Score >= 65", df[df["score"] >= 65])
    _summarize("Score >= 75", df[df["score"] >= 75])
    _summarize("Dom >= 25% | AAR >= 1.3", df[(df["dom"] >= 25.0) | (df["aar"] >= 1.3)])


if __name__ == "__main__":
    compare_v1_v2()
