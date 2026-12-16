"""
v2/lib/screener.py — High-Performance IDX Stock Screener Engine
=============================================================
Features:
- Single batch fetch of all IDX stocks (~880+ symbols) via TradingView Scanner API
- In-memory thread-safe cache with 60-second TTL (0ms subsequent requests)
- Pre-packaged trading strategy presets (Swing, Breakout, Vol+BB, Oversold, Big Cap)
- Server-side sorting & search filtering
- Zero load on Neon DB (saves 100% database compute)
"""

import time
import logging
import threading
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
import requests

_TV_SESSION = requests.Session()

logger = logging.getLogger("CandlifyScreenerV2")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

SCANNER_URL = "https://scanner.tradingview.com/indonesia/scan"

# Kolom esensial teknikal & fundamental dari TradingView scanner
TV_COLUMNS = [
    "close",                      # 0
    "change",                     # 1
    "volume",                     # 2
    "description",                # 3
    "market_cap_basic",           # 4
    "relative_volume_10d_calc",   # 5 (Volume Surge)
    "RSI",                        # 6
    "SMA20",                      # 7
    "SMA50",                      # 8
    "SMA200",                     # 9
    "Perf.1M",                    # 10
    "Perf.3M",                    # 11
    "BB.lower",                   # 12
    "BB.upper",                   # 13
    "Pivot.M.Classic.R1"          # 14
]

# Cache in-memory: { "timestamp": float, "stocks": list }
_CACHE_DATA: List[Dict[str, Any]] = []
_CACHE_TIMESTAMP: float = 0.0
_CACHE_LOCK = threading.Lock()
_CACHE_TTL = 60.0  # 60 detik


# Cache in-memory untuk pemetaan papan pencatatan & notasi BEI
_BOARD_MAP: Dict[str, str] = {}
_NOTASI_MAP: Dict[str, str] = {}
_BOARD_MAP_TIMESTAMP: float = 0.0
_BOARD_MAP_LOCK = threading.Lock()
_BOARD_MAP_TTL = 3600.0  # 1 jam


def get_stock_board_map() -> Dict[str, str]:
    """
    Ambil mapping kode saham -> papan pencatatan (Utama, Pengembangan, Pemantauan Khusus, Akselerasi).
    Prioritas: Database daftar_saham -> Fallback: worker/daftar_saham.csv.
    """
    _refresh_board_and_notasi_cache()
    return _BOARD_MAP


def get_stock_notasi_map() -> Dict[str, str]:
    """
    Ambil mapping kode saham -> notasi khusus BEI (FCA / X, E, M, XD, dll).
    """
    _refresh_board_and_notasi_cache()
    return _NOTASI_MAP


def _refresh_board_and_notasi_cache() -> None:
    global _BOARD_MAP, _NOTASI_MAP, _BOARD_MAP_TIMESTAMP
    now = time.time()
    if _BOARD_MAP and (now - _BOARD_MAP_TIMESTAMP < _BOARD_MAP_TTL):
        return

    with _BOARD_MAP_LOCK:
        if _BOARD_MAP and (time.time() - _BOARD_MAP_TIMESTAMP < _BOARD_MAP_TTL):
            return

        b_map: Dict[str, str] = {}
        n_map: Dict[str, str] = {}
        # 1. Coba dari database Neon DB
        try:
            from lib.db import get_db_engine
            from sqlalchemy import text
            eng = get_db_engine()
            if eng:
                with eng.connect() as conn:
                    rows = conn.execute(text("SELECT kode, papan_pencatatan, notasi_khusus FROM daftar_saham")).fetchall()
                    for r in rows:
                        if r[0]:
                            code = str(r[0]).strip().upper()
                            b_map[code] = str(r[1] or "Pengembangan").strip()
                            if len(r) > 2 and r[2]:
                                n_map[code] = str(r[2]).strip()
        except Exception as e:
            logger.warning(f"Gagal mengambil board/notasi map dari DB, mencoba CSV: {e}")

        # 2. Fallback dari CSV jika DB kosong/error
        if not b_map:
            import os
            import csv
            csv_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "worker", "daftar_saham.csv")
            if os.path.exists(csv_path):
                try:
                    with open(csv_path, mode="r", encoding="utf-8-sig") as f:
                        reader = csv.reader(f, delimiter=";")
                        for row in reader:
                            if len(row) >= 6 and row[1] and row[1] != "Kode":
                                b_map[row[1].strip().upper()] = row[5].strip()
                except Exception as e:
                    logger.warning(f"Gagal membaca fallback CSV daftar_saham: {e}")

        if b_map:
            _BOARD_MAP = b_map
            _NOTASI_MAP = n_map
            _BOARD_MAP_TIMESTAMP = time.time()
            logger.info(f"Loaded board/notasi map for {len(_BOARD_MAP)} stocks")


def fetch_all_stocks_from_scanner() -> List[Dict[str, Any]]:
    """Tarik seluruh data saham BEI via TradingView scanner dalam satu kali panggilan batch."""
    payload = {
        "symbols": {"query": {"types": []}},
        "columns": TV_COLUMNS,
        "sort": {"sortBy": "change", "sortOrder": "desc"}
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json"
    }

    try:
        resp = _TV_SESSION.post(SCANNER_URL, json=payload, headers=headers, timeout=15)
        if resp.status_code != 200:
            logger.warning(f"Scanner TradingView returned HTTP {resp.status_code}")
            return []

        json_data = resp.json()
        rows = json_data.get("data", [])
        stocks: List[Dict[str, Any]] = []
        board_map = get_stock_board_map()
        notasi_map = get_stock_notasi_map()

        for item in rows:
            symbol_raw = item.get("s", "")
            if not symbol_raw.startswith("IDX:"):
                continue
            clean_symbol = symbol_raw.replace("IDX:", "").strip().upper()
            d = item.get("d", [])
            if len(d) < 4:
                continue

            close_p = d[0] if len(d) > 0 and d[0] is not None else 0
            change_p = d[1] if len(d) > 1 and d[1] is not None else 0
            vol = d[2] if len(d) > 2 and d[2] is not None else 0
            desc = d[3] if len(d) > 3 and d[3] else clean_symbol
            mcap = d[4] if len(d) > 4 and d[4] is not None else 0
            vol_surge = d[5] if len(d) > 5 and d[5] is not None else 1.0
            rsi = d[6] if len(d) > 6 and d[6] is not None else None
            sma20 = d[7] if len(d) > 7 and d[7] is not None else None
            sma50 = d[8] if len(d) > 8 and d[8] is not None else None
            sma200 = d[9] if len(d) > 9 and d[9] is not None else None
            perf_1m = d[10] if len(d) > 10 and d[10] is not None else 0.0
            perf_3m = d[11] if len(d) > 11 and d[11] is not None else 0.0
            bb_lower = d[12] if len(d) > 12 and d[12] is not None else None
            bb_upper = d[13] if len(d) > 13 and d[13] is not None else None
            pivot_r1 = d[14] if len(d) > 14 and d[14] is not None else None

            # Abaikan saham tidak aktif / tanpa harga
            if close_p <= 0:
                continue

            board_val = board_map.get(clean_symbol, "Pengembangan")
            is_fca = ("Pemantauan" in board_val)
            notasi_val = notasi_map.get(clean_symbol, "")

            stocks.append({
                "symbol": clean_symbol,
                "name": str(desc),
                "price": int(round(close_p)) if close_p >= 1 else float(round(close_p, 2)),
                "change_pct": round(float(change_p), 2),
                "volume": int(vol),
                "market_cap": int(mcap),
                "volume_surge": round(float(vol_surge), 2),
                "rsi": round(float(rsi), 1) if rsi is not None else None,
                "sma20": round(float(sma20), 1) if sma20 is not None else None,
                "sma50": round(float(sma50), 1) if sma50 is not None else None,
                "sma200": round(float(sma200), 1) if sma200 is not None else None,
                "perf_1m": round(float(perf_1m), 2),
                "perf_3m": round(float(perf_3m), 2),
                "bb_lower": round(float(bb_lower), 1) if bb_lower is not None else None,
                "bb_upper": round(float(bb_upper), 1) if bb_upper is not None else None,
                "pivot_r1": round(float(pivot_r1), 1) if pivot_r1 is not None else None,
                "board": board_val,
                "is_fca": is_fca,
                "notasi_khusus": notasi_val,
            })

        return stocks
    except Exception as e:
        logger.error(f"Error fetching from TradingView scanner: {e}")
        return []


def get_all_stocks_cached() -> List[Dict[str, Any]]:
    """Ambil data seluruh saham dari cache memori, atau refresh jika cache stale."""
    global _CACHE_DATA, _CACHE_TIMESTAMP
    now = time.time()
    if _CACHE_DATA and (now - _CACHE_TIMESTAMP < _CACHE_TTL):
        return _CACHE_DATA

    with _CACHE_LOCK:
        # Double-check inside lock
        if _CACHE_DATA and (time.time() - _CACHE_TIMESTAMP < _CACHE_TTL):
            return _CACHE_DATA

        fresh_stocks = fetch_all_stocks_from_scanner()
        if fresh_stocks:
            _CACHE_DATA = fresh_stocks
            _CACHE_TIMESTAMP = time.time()
            logger.info(f"Screener cache refreshed: {len(_CACHE_DATA)} IDX stocks")
        return _CACHE_DATA


# Cache in-memory untuk sinyal pre-breakout: { "timestamp": float, "data": dict }
_SIGNALS_CACHE: Dict[str, Any] = {"timestamp": 0.0, "data": {}}
_SIGNALS_LOCK = threading.Lock()
_SIGNALS_TTL = 60.0


def get_pre_breakout_signals(target_date: Optional[str] = None, min_score: int = 60, limit: int = 100) -> Dict[str, Any]:
    """Ambil sinyal pre-breakout dari tabel candlify_signals dengan in-memory cache."""
    global _SIGNALS_CACHE
    now = time.time()
    cache_key = f"{target_date or 'latest'}_{min_score}_{limit}"

    with _SIGNALS_LOCK:
        if (now - _SIGNALS_CACHE.get("timestamp", 0.0) < _SIGNALS_TTL) and cache_key in _SIGNALS_CACHE.get("data", {}):
            return _SIGNALS_CACHE["data"][cache_key]

    from lib.db import get_db_engine
    engine = get_db_engine()
    if not engine:
        return {"success": False, "error": "Database tidak terhubung", "count": 0, "signals": []}

    try:
        from sqlalchemy import text
        with engine.connect() as conn:
            if not target_date:
                max_d = conn.execute(text("SELECT MAX(date) FROM candlify_signals")).scalar()
                if not max_d:
                    return {"success": True, "date": None, "count": 0, "signals": []}
                target_date_str = str(max_d)
            else:
                target_date_str = target_date

            stmt = text("""
                SELECT s.*,
                       COALESCE(d.papan_pencatatan, 'Utama') AS papan_pencatatan,
                       COALESCE(d.notasi_khusus, '') AS notasi_khusus
                FROM candlify_signals s
                LEFT JOIN daftar_saham d ON s.ticker = d.kode
                WHERE s.date = :t_date AND s.score >= :min_score
                ORDER BY s.score DESC, s.range_7 ASC
                LIMIT :limit
            """)
            rows = conn.execute(stmt, {"t_date": target_date_str, "min_score": min_score, "limit": limit}).mappings().all()

            signals = []
            for r in rows:
                board_val = r.get("papan_pencatatan") or "Utama"
                signals.append({
                    "date": str(r["date"]),
                    "ticker": r["ticker"],
                    "price": float(r["price"]),
                    "range_7": float(r["range_7"]),
                    "volume_dry_ratio": float(r["volume_dry_ratio"]),
                    "bbw": float(r["bbw"]),
                    "price_to_ma20": float(r["price_to_ma20"]),
                    "hmb": float(r["hmb"]) if r["hmb"] is not None else None,
                    "top_accumulator": r["top_accumulator"],
                    "dominance": float(r.get("dominance") or 0.0),
                    "aar": float(r.get("aar") or 1.0),
                    "clv_3d": float(r.get("clv_3d") or 0.0),
                    "up_down_vol_ratio": float(r.get("up_down_vol_ratio") or 1.0),
                    "is_pocket_pivot": bool(r.get("is_pocket_pivot", False)),
                    "score": int(r["score"]),
                    "board": board_val,
                    "is_fca": ("Pemantauan" in board_val),
                    "notasi_khusus": str(r.get("notasi_khusus") or "").strip(),
                    "created_at": r["created_at"].isoformat() if hasattr(r.get("created_at"), "isoformat") and r["created_at"] else (str(r["created_at"]) if r.get("created_at") else None)
                })

            result = {
                "success": True,
                "date": target_date_str,
                "count": len(signals),
                "signals": signals
            }

            with _SIGNALS_LOCK:
                if now - _SIGNALS_CACHE.get("timestamp", 0.0) >= _SIGNALS_TTL:
                    _SIGNALS_CACHE = {"timestamp": now, "data": {}}
                _SIGNALS_CACHE["data"][cache_key] = result

            return result
    except Exception as e:
        logger.error(f"Error fetching pre-breakout signals: {e}")
        return {"success": False, "error": str(e), "count": 0, "signals": []}


# Cache in-memory untuk Universe Market Intelligence IDX: { "timestamp": float, "data": dict }
_IDX_UNIVERSE_CACHE: Dict[str, Any] = {"timestamp": 0.0, "data": {}}
_IDX_UNIVERSE_LOCK = threading.Lock()
_IDX_UNIVERSE_TTL = 300.0  # 5 menit (sangat hemat DB query & responsif)


def get_idx_market_intelligence_universe() -> Dict[str, Dict[str, Any]]:
    """
    Ambil metrik Foreign Net, Trade Size (Whale Ratio), dan Notasi Khusus
    untuk seluruh 960+ emiten IDX secara efisien dalam satu query batch.
    """
    global _IDX_UNIVERSE_CACHE
    now = time.time()
    with _IDX_UNIVERSE_LOCK:
        if now - _IDX_UNIVERSE_CACHE.get("timestamp", 0.0) < _IDX_UNIVERSE_TTL:
            return _IDX_UNIVERSE_CACHE.get("data", {})

    from lib.db import get_db_engine
    from sqlalchemy import text
    engine = get_db_engine()
    if not engine:
        return {}

    try:
        with engine.connect() as conn:
            max_d_raw = conn.execute(text("""
                SELECT COALESCE(
                    (SELECT MAX(tanggal) FROM harga_saham WHERE frequency > 0),
                    (SELECT MAX(tanggal) FROM harga_saham)
                )
            """)).scalar()
            if not max_d_raw:
                return {}
            max_d_str = str(max_d_raw)[:10]
            cutoff_str = (datetime.strptime(max_d_str, "%Y-%m-%d").date() - timedelta(days=35)).strftime("%Y-%m-%d")

            sql = text("""
                WITH recent_20d AS (
                    SELECT ticker, tanggal, high, close, volume, value, frequency, foreign_net, non_regular_value,
                           CASE WHEN frequency > 0 THEN (volume / 100.0) / frequency ELSE 0 END AS lpt
                    FROM harga_saham
                    WHERE tanggal >= :cutoff_d AND tanggal <= :max_d
                ),
                stats_20d AS (
                    SELECT ticker,
                           CAST(SUM(CASE WHEN frequency > 0 THEN (volume / 100.0) ELSE 0 END) AS FLOAT)
                           / NULLIF(SUM(CASE WHEN frequency > 0 THEN frequency ELSE 0 END), 0) AS avg_lpt_20d,
                           SUM(foreign_net) AS foreign_net_20d,
                           AVG(CASE WHEN COALESCE(value, 0) > 0 THEN CAST(value AS FLOAT) ELSE CAST(close AS FLOAT) * CAST(volume AS FLOAT) END) AS adt_20d,
                           MAX(CASE WHEN tanggal < :max_d THEN high END) AS high_20d_prev
                    FROM recent_20d
                    GROUP BY ticker
                ),
                today_stats AS (
                    SELECT r.ticker, r.close, r.volume, r.value, r.frequency, r.foreign_net, r.non_regular_value, r.lpt,
                           (r.foreign_net * CASE WHEN r.volume > 0 AND COALESCE(r.value, 0) > 0 THEN (CAST(r.value AS FLOAT) / CAST(r.volume AS FLOAT)) ELSE CAST(r.close AS FLOAT) END) AS foreign_val,
                           s.avg_lpt_20d,
                           s.foreign_net_20d,
                           s.adt_20d,
                           s.high_20d_prev,
                           d.notasi_khusus, d.papan_pencatatan
                    FROM recent_20d r
                    LEFT JOIN stats_20d s ON r.ticker = s.ticker
                    LEFT JOIN daftar_saham d ON r.ticker = d.kode
                    WHERE r.tanggal = :max_d
                )
                SELECT * FROM today_stats;
            """)
            rows = conn.execute(sql, {"cutoff_d": cutoff_str, "max_d": max_d_str}).fetchall()

        result = {}
        for r in rows:
            m = r._mapping
            tick = str(m["ticker"]).strip().upper()
            lpt = float(m["lpt"] or 0.0)
            avg_lpt = float(m["avg_lpt_20d"] or 0.0)
            whale_ratio = round(lpt / avg_lpt, 2) if avg_lpt > 0 else 1.0
            foreign_net = int(m["foreign_net"] or 0)
            foreign_val = float(m["foreign_val"] or 0.0)
            nego_val = float(m["non_regular_value"] or 0.0)

            result[tick] = {
                "ticker": tick,
                "foreign_net": foreign_net,
                "foreign_net_lots": int(round(foreign_net / 100.0)),
                "foreign_val": round(foreign_val, 2),
                "foreign_net_20d": int(m["foreign_net_20d"] or 0),
                "lot_per_trade": round(lpt, 1),
                "avg_lot_per_trade_20d": round(avg_lpt, 1),
                "whale_ratio": whale_ratio,
                "is_whale": whale_ratio >= 1.5 and int(m["frequency"] or 0) >= 30,
                "adt_20d": round(float(m["adt_20d"] or 0.0), 2),
                "high_20d_prev": float(m["high_20d_prev"] or 0.0),
                "notasi_khusus": str(m["notasi_khusus"] or "").strip(),
                "papan_pencatatan": str(m["papan_pencatatan"] or "Utama").strip(),
                "non_regular_value": nego_val
            }

        with _IDX_UNIVERSE_LOCK:
            _IDX_UNIVERSE_CACHE = {"timestamp": now, "data": result}

        return result
    except Exception as e:
        logger.error(f"Error fetching IDX market intelligence universe: {e}")
        return {}


def _is_liquid_non_fca(stock: Dict[str, Any], intel: Optional[Dict[str, Any]] = None) -> bool:
    """Filter likuiditas minimal Rp 1M (harian atau ADT 20D) & bebas papan pemantauan khusus (FCA)."""
    price = float(stock.get("price") or 0.0)
    vol = float(stock.get("volume") or 0.0)
    adt_20d = float((intel or {}).get("adt_20d") or 0.0)
    turnover = max(price * vol, adt_20d)
    if turnover < 1_000_000_000.0:
        return False
    board = str((intel or {}).get("papan_pencatatan") or stock.get("board") or "").lower()
    notasi = str((intel or {}).get("notasi_khusus") or stock.get("notasi_khusus") or "").upper()
    if "pemantauan" in board or "fca" in board or "X" in notasi or stock.get("is_fca"):
        return False
    return True


def filter_by_preset(stocks: List[Dict[str, Any]], preset: str) -> List[Dict[str, Any]]:
    """Filter saham berdasarkan 4 template preset strategi utama (plus alias lama)."""
    if not preset or preset == "all":
        return stocks

    preset = preset.lower().strip()

    if preset == "breakout_20d":
        # Breakout High 20D: Tembus high 20 hari terakhir (prior), Volume Surge >= 1.3x, Hijau, Likuid & non-FCA
        idx_map = get_idx_market_intelligence_universe()
        matched = []
        for s in stocks:
            sym = s.get("symbol")
            intel = idx_map.get(sym)
            if not _is_liquid_non_fca(s, intel):
                continue
            high_20d_prev = float((intel or {}).get("high_20d_prev") or s.get("high_20d_prev") or 0.0)
            if (
                high_20d_prev > 0
                and float(s.get("price") or 0.0) >= high_20d_prev
                and float(s.get("volume_surge") or 0.0) >= 1.3
                and float(s.get("change_pct") or 0.0) > 0
            ):
                s_copy = dict(s)
                s_copy["high_20d_prev"] = high_20d_prev
                if intel:
                    s_copy["adt_20d"] = intel.get("adt_20d", 0.0)
                    s_copy["notasi_khusus"] = intel.get("notasi_khusus") or s.get("notasi_khusus", "")
                    s_copy["whale_ratio"] = intel.get("whale_ratio", 1.0)
                    s_copy["foreign_val"] = intel.get("foreign_val", 0.0)
                s_copy["is_breakout_20d"] = True
                matched.append(s_copy)
        return sorted(matched, key=lambda x: x.get("volume_surge", 0.0), reverse=True)

    elif preset in ("pre_breakout", "bali"):
        # Pre-Breakout Base: Range ketat, Volume Kering, Akumulasi Bandar
        sig_data = get_pre_breakout_signals(min_score=60, limit=200)
        if not sig_data.get("success", False):
            logger.warning(f"⚠️ Gagal memuat sinyal pre-breakout untuk screener: {sig_data.get('error')}")
            return []

        signals = sig_data.get("signals", [])
        if not signals:
            return []

        sig_map = {s["ticker"]: s for s in signals}
        matched = []
        seen = set()

        for s in stocks:
            sym = s.get("symbol")
            if sym in sig_map:
                sig = sig_map[sym]
                s_copy = dict(s)
                sig_price = float(sig.get("price") or 0.0)
                live_price = float(s_copy.get("price") or 0.0)
                s_copy["signal_price"] = sig_price
                s_copy["signal_deviation_pct"] = (
                    round(((live_price - sig_price) / sig_price) * 100.0, 1) if sig_price > 0 else 0.0
                )
                s_copy["score"] = sig["score"]
                s_copy["range_7"] = sig["range_7"]
                s_copy["volume_dry_ratio"] = sig["volume_dry_ratio"]
                s_copy["top_accumulator"] = sig["top_accumulator"]
                s_copy["hmb"] = sig["hmb"]
                s_copy["dominance"] = sig.get("dominance", 0.0)
                s_copy["aar"] = sig.get("aar", 1.0)
                s_copy["clv_3d"] = sig.get("clv_3d", 0.0)
                s_copy["up_down_vol_ratio"] = sig.get("up_down_vol_ratio", 1.0)
                s_copy["is_pocket_pivot"] = sig.get("is_pocket_pivot", False)
                s_copy["price_to_ma20"] = sig["price_to_ma20"]
                s_copy["board"] = sig.get("board", "Utama")
                s_copy["is_fca"] = sig.get("is_fca", False)
                if sig.get("notasi_khusus") and not s_copy.get("notasi_khusus"):
                    s_copy["notasi_khusus"] = sig["notasi_khusus"]
                s_copy["is_pre_breakout"] = True
                matched.append(s_copy)
                seen.add(sym)

        for sym, sig in sig_map.items():
            if sym not in seen:
                sig_price = float(sig.get("price") or 0.0)
                matched.append({
                    "symbol": sym,
                    "name": sym,
                    "price": int(round(sig_price)) if sig_price >= 1 else float(round(sig_price, 2)),
                    "signal_price": sig_price,
                    "signal_deviation_pct": 0.0,
                    "change_pct": 0.0,
                    "volume": 0,
                    "market_cap": 0,
                    "volume_surge": 0.0,
                    "rsi": None,
                    "score": sig["score"],
                    "range_7": sig["range_7"],
                    "volume_dry_ratio": sig["volume_dry_ratio"],
                    "top_accumulator": sig["top_accumulator"],
                    "hmb": sig["hmb"],
                    "dominance": sig.get("dominance", 0.0),
                    "aar": sig.get("aar", 1.0),
                    "clv_3d": sig.get("clv_3d", 0.0),
                    "up_down_vol_ratio": sig.get("up_down_vol_ratio", 1.0),
                    "is_pocket_pivot": sig.get("is_pocket_pivot", False),
                    "price_to_ma20": sig["price_to_ma20"],
                    "board": sig.get("board", "Utama"),
                    "is_fca": sig.get("is_fca", False),
                    "notasi_khusus": sig.get("notasi_khusus", ""),
                    "is_pre_breakout": True
                })

        return matched

    elif preset in ("foreign_inflow", "asing"):
        # Foreign Inflow: Net Buy Asing Positif + likuid (>= Rp 1M) & non-FCA
        idx_map = get_idx_market_intelligence_universe()
        matched = []
        for s in stocks:
            sym = s.get("symbol")
            intel = idx_map.get(sym)
            if intel and intel["foreign_val"] > 0 and _is_liquid_non_fca(s, intel):
                s_copy = dict(s)
                s_copy["foreign_val"] = intel["foreign_val"]
                s_copy["foreign_net_lots"] = intel["foreign_net_lots"]
                s_copy["notasi_khusus"] = intel["notasi_khusus"] or s.get("notasi_khusus", "")
                s_copy["whale_ratio"] = intel["whale_ratio"]
                s_copy["lot_per_trade"] = intel["lot_per_trade"]
                s_copy["is_foreign_inflow"] = True
                matched.append(s_copy)
        return sorted(matched, key=lambda x: x.get("foreign_val", 0.0), reverse=True)

    elif preset in ("whale_footprint", "whale"):
        # Whale Footprint: Lot/Trade >= 1.5x rerata 20D + harga >= 50 + likuid & non-FCA
        idx_map = get_idx_market_intelligence_universe()
        matched = []
        for s in stocks:
            sym = s.get("symbol")
            intel = idx_map.get(sym)
            if intel and intel["is_whale"] and float(s.get("price") or 0) >= 50 and _is_liquid_non_fca(s, intel):
                s_copy = dict(s)
                s_copy["whale_ratio"] = intel["whale_ratio"]
                s_copy["lot_per_trade"] = intel["lot_per_trade"]
                s_copy["avg_lot_per_trade_20d"] = intel["avg_lot_per_trade_20d"]
                s_copy["foreign_val"] = intel["foreign_val"]
                s_copy["foreign_net_lots"] = intel["foreign_net_lots"]
                s_copy["notasi_khusus"] = intel["notasi_khusus"] or s.get("notasi_khusus", "")
                s_copy["is_whale"] = True
                matched.append(s_copy)
        return sorted(matched, key=lambda x: x.get("whale_ratio", 0.0), reverse=True)

    return stocks


_SORT_FIELD_MAP = {
    "change_desc": "change_pct",
    "volume_desc": "volume",
    "score_desc": "score",
    "foreign_desc": "foreign_val",
    "whale_desc": "whale_ratio",
    "market_cap_desc": "market_cap",
}


def sort_stocks(stocks: List[Dict[str, Any]], sort_key: str) -> List[Dict[str, Any]]:
    """Urutkan hasil screening berdasarkan 6 kriteria sorting utama (descending)."""
    norm_key = (sort_key or "change_desc").lower().strip()
    field = _SORT_FIELD_MAP.get(norm_key, "change_pct")
    return sorted(stocks, key=lambda x: x.get(field, 0.0) or 0.0, reverse=True)


def get_screened_stocks(
    preset: Optional[str] = "all",
    search: Optional[str] = None,
    sort: Optional[str] = "change_desc"
) -> Dict[str, Any]:
    """
    Fungsi utama untuk mengambil dan menyaring daftar saham BEI.
    Super cepat karena 99% hit in-memory cache (< 1ms).
    """
    all_stocks = get_all_stocks_cached()
    filtered = filter_by_preset(all_stocks, preset or "all")

    if search:
        q = search.strip().upper()
        filtered = [s for s in filtered if q in s["symbol"] or q in s["name"].upper()]

    eff_sort = sort or "change_desc"
    if preset in ("pre_breakout", "bali") and eff_sort == "change_desc":
        eff_sort = "score_desc"
    elif preset in ("foreign_inflow", "asing") and eff_sort == "change_desc":
        eff_sort = "foreign_desc"
    elif preset in ("whale_footprint", "whale") and eff_sort == "change_desc":
        eff_sort = "whale_desc"

    sorted_stocks = sort_stocks(filtered, eff_sort)

    return {
        "success": True,
        "preset": preset or "all",
        "search": search or "",
        "sort": eff_sort,
        "total_universe": len(all_stocks),
        "count": len(sorted_stocks),
        "stocks": sorted_stocks
    }
