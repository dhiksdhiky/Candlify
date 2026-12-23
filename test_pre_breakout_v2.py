"""
test_pre_breakout_v2.py — Unit Tests for Pre-Breakout Enhancements & IDX Downloader
===================================================================================
Tests:
- StockRecord schema & validation
- DirectApiExtractor / StockRecord parsing
- calculate_score with Dominance (>= 30%) and Close Location Value (CLV)
- get_pre_breakout_signals schema integrity (board, is_fca, hmb, score)
"""

import pytest
from worker.downloader_idx import StockRecord
from worker.scanner_bali import calculate_score
from lib.screener import get_pre_breakout_signals, filter_by_preset


def test_stock_record_parsing():
    raw_data = {
        "Code": "BBCA",
        "Name": "Bank Central Asia Tbk.",
        "ListingDate": "2000-05-31T00:00:00",
        "Shares": 123275050000,
        "ListingBoard": "Utama",
        "Sector": "Financials",
        "No": 120
    }
    rec = StockRecord.from_raw(raw_data)
    assert rec.code == "BBCA"
    assert rec.name == "Bank Central Asia Tbk."
    assert rec.listing_date == "2000-05-31"
    assert rec.shares == 123275050000
    assert rec.listing_board == "Utama"
    assert rec.no == 120


def test_stock_record_invalid_code():
    with pytest.raises(ValueError):
        StockRecord.from_raw({"Code": "B@D!", "Name": "Test"})


def test_calculate_score_dominance_and_clv():
    # Skenario 1: Perfect Pre-Breakout Setup dengan Institutional Upgrades
    # Base rapat (2%), Volume kering (0.12x), BBW (5%), HMB dekat (1%), Dominansi kuat (45%), CLV tinggi (0.80),
    # AAR kuat (2.0), Up/Down Volume Ratio (1.5), Pocket Pivot (True)
    score_super = calculate_score(
        range_7=2.0,
        vol_dry=0.12,
        bbw=5.0,
        price=1000.0,
        hmb=1010.0,
        has_acc=True,
        dominance=45.0,
        clv=0.80,
        aar=2.0,
        up_down_vol_ratio=1.5,
        is_pocket_pivot=True
    )
    # Bobot V2 Kontinu: Volatility 25 + Vol&U/D 20 + SmartMoney 40 + CLV&Pivot 15 = 100
    assert score_super == 100

    # Skenario 2: Setup tanpa bonus Pocket Pivot dan parameter default (AAR=1.0, Up/Down=1.0)
    score_default = calculate_score(
        range_7=2.0,
        vol_dry=0.12,
        bbw=5.0,
        price=1000.0,
        hmb=1010.0,
        has_acc=True,
        dominance=45.0,
        clv=0.80
    )
    assert score_default == 88

    # Skenario 3: Tanpa akumulasi (has_acc=False -> Smart Money wajib 0)
    score_no_acc = calculate_score(
        range_7=2.0,
        vol_dry=0.12,
        bbw=5.0,
        price=1000.0,
        hmb=1010.0,
        has_acc=False,
        dominance=45.0,
        clv=0.80,
        aar=2.0,
        up_down_vol_ratio=1.5,
        is_pocket_pivot=True
    )
    assert score_no_acc <= 60  # Volatility(25) + Vol&UD(20) + CLV&Pivot(15), SmartMoney=0
    assert score_no_acc == 60

    # Skenario 4: Base lebih lebar (6%), Dominansi rendah (10%), CLV negatif (-0.60)
    score_mid = calculate_score(
        range_7=6.0,
        vol_dry=0.30,
        bbw=11.0,
        price=1000.0,
        hmb=1050.0,
        has_acc=True,
        dominance=10.0,
        clv=-0.60
    )
    assert score_mid < score_super
    assert score_mid >= 30


def test_net_inventory_weighted_hmb_vs_gross_buy():
    """
    Memverifikasi bahwa Net-Inventory HMB kebal terhadap distorsi broker churning/scalper.
    Kasus:
    - Broker A (Institusi): Beli 30.000 lot di Rp 1.000, Jual 0 lot -> net_vol = 30.000 lot
    - Broker B (Scalper): Beli 300.000 lot di Rp 1.350, Jual 280.000 lot -> net_vol = 20.000 lot
    """
    import pandas as pd
    data = [
        {"broker_code": "A", "net_vol": 30000, "buy_vol": 30000, "buy_val": 30000 * 1000 * 100.0},
        {"broker_code": "B", "net_vol": 20000, "buy_vol": 300000, "buy_val": 300000 * 1350 * 100.0},
    ]
    df = pd.DataFrame(data)
    
    # Hitung via rumus Net-Inventory Weighted
    valid_acc = df[df["buy_vol"] > 0]
    avg_buy_prices = valid_acc["buy_val"] / (valid_acc["buy_vol"] * 100.0)
    weighted_cost = (valid_acc["net_vol"] * avg_buy_prices).sum()
    total_net_vol = valid_acc["net_vol"].sum()
    hmb_net = round(float(weighted_cost / total_net_vol))

    # Gross-buy weighted lama (menghasilkan angka terdistorsi ke 1.318)
    gross_hmb = round(df["buy_val"].sum() / (df["buy_vol"].sum() * 100.0))

    assert hmb_net == 1140
    assert gross_hmb == 1318
    # HMB Net jauh lebih mendekati modal riil institusi (1000) dibanding gross (1318)
    assert abs(hmb_net - 1000) < abs(gross_hmb - 1000)


def test_dual_constraint_position_sizing():
    """
    Memverifikasi perlindungan Dual-Constraint Sizing:
    min(Risk-based Lot, 20% Equity Cap) untuk mencegah 'all-in' pada Stop Loss ketat.
    """
    total_capital = 100000000.0 # Rp 100 jt
    max_risk_rp = 1000000.0      # Rp 1 jt (1%)
    max_exposure_pct = 0.20      # 20%

    entry_price = 1000.0
    sl_price = 985.0 # SL sangat ketat: -1.5% (risk per share = 15)

    risk_per_share = entry_price - sl_price
    # 1. Risk-based allocation murni: 1.000.000 / (15 * 100) = 666 lot = Rp 66,6 Juta (66.6% Modal!)
    calc_lots = int(max_risk_rp / (risk_per_share * 100))
    assert calc_lots == 666

    # 2. Exposure Cap 20%: 20.000.000 / (1000 * 100) = 200 lot = Rp 20 Juta
    max_exposure_rp = total_capital * max_exposure_pct
    cap_lots = int(max_exposure_rp / (entry_price * 100))
    assert cap_lots == 200

    # Dual-constraint:
    final_lots = max(1, min(calc_lots, cap_lots))
    assert final_lots == 200
    assert (final_lots * 100 * entry_price) <= max_exposure_rp


def test_pre_breakout_signals_schema():
    # Ambil sinyal pre-breakout (jika ada di DB)
    res = get_pre_breakout_signals(min_score=50, limit=5)
    assert res.get("success") is True
    signals = res.get("signals", [])
    if signals:
        first = signals[0]
        assert "ticker" in first
        assert "score" in first
        assert "board" in first
        assert "is_fca" in first
        assert isinstance(first["is_fca"], bool)
        assert first["board"] in ["Utama", "Pengembangan", "Pemantauan Khusus", "Akselerasi", "Ekonomi Baru"]


def test_screener_preset_pre_breakout_integration():
    mock_stocks = [
        {"symbol": "TEST1", "name": "Test 1 Tbk.", "price": 1000, "change_pct": 1.5, "volume": 100000, "market_cap": 1e12}
    ]
    # filter_by_preset pre_breakout
    result = filter_by_preset(mock_stocks, "pre_breakout")
    assert isinstance(result, list)


def test_sync_daftar_saham_csv_fallback():
    import os
    from worker.sync_daftar_saham import load_records_from_csv
    csv_path = os.path.join("worker", "daftar_saham.csv")
    records = load_records_from_csv(csv_path)
    assert len(records) >= 900
    first = records[0]
    assert first.code == "AADI"
    assert first.listing_board in ["Utama", "Pengembangan", "Pemantauan Khusus", "Akselerasi", "Ekonomi Baru"]


def test_stockbit_broksum_scraper_helpers():
    from worker.scraper import BroksumScraper, _decode_jwt_exp
    scraper = BroksumScraper()
    assert scraper._clean_broker_code(" bk ") == "BK"
    assert scraper._clean_broker_code("AK*") == "AK"
    assert scraper._clean_broker_code("") is None
    assert scraper._convert_to_float("2.12629637e+11") == pytest.approx(2.12629637e11)
    assert scraper._convert_to_float("427824") == 427824.0
    assert _decode_jwt_exp("invalid") == 0


def test_stockbit_fetch_broker_activity_parsing_and_warrant_filter(monkeypatch):
    from datetime import date
    from worker.scraper import BroksumScraper

    scraper = BroksumScraper()
    mock_payload = {
        "data": {
            "broker_summary": {
                "brokers_buy": [
                    {
                        "netbs_broker_code": "BK",
                        "netbs_stock_code": "BBCA",
                        "blot": "59414",
                        "bval": "3.57346825e+10",
                        "netbs_buy_avg_price": "6014.522250647996",
                    },
                    {
                        "netbs_broker_code": "BK",
                        "netbs_stock_code": "ANTMZPCK7A",
                        "blot": "1000",
                        "bval": "5000000",
                        "netbs_buy_avg_price": "50",
                    },
                ],
                "brokers_sell": [
                    {
                        "netbs_broker_code": "BK",
                        "netbs_stock_code": "BBCA",
                        "slot": "336562",
                        "sval": "2.0300402e+11",
                        "netbs_sell_avg_price": "6031.6975772665955",
                    },
                    {
                        "netbs_broker_code": "BK",
                        "netbs_stock_code": "ISAP-W",
                        "slot": "500",
                        "sval": "1000000",
                        "netbs_sell_avg_price": "20",
                    },
                ],
            }
        }
    }
    monkeypatch.setattr(scraper, "_auth_get", lambda url, params, label="": mock_payload)

    records = scraper.fetch_broker_activity(
        "BK", date(2026, 12, 3), valid_tickers={"BBCA", "BMRI"}
    )
    assert len(records) == 1
    rec = records[0]
    assert rec["ticker"] == "BBCA"
    assert rec["broker_code"] == "BK"
    assert rec["buy_vol"] == 59414
    assert rec["buy_val"] == pytest.approx(35734682500.0)
    assert rec["buy_avg"] == pytest.approx(6014.522250647996)
    assert rec["sell_vol"] == 336562
    assert rec["sell_val"] == pytest.approx(203004020000.0)
    assert rec["sell_avg"] == pytest.approx(6031.6975772665955)
    assert rec["net_vol"] == -277148
    assert rec["net_val"] == pytest.approx(-167269337500.0)

    # Also verify regex fallback when valid_tickers is None still filters out warrants
    records_regex = scraper.fetch_broker_activity("BK", date(2026, 12, 3), valid_tickers=None)
    assert [r["ticker"] for r in records_regex] == ["BBCA"]


def test_stockbit_fetch_active_brokers_sort_and_fallback(monkeypatch):
    from datetime import date
    from worker.scraper import BroksumScraper

    scraper = BroksumScraper()

    # 1. Primary endpoint /order-trade/broker/top sorted DESC by total_value
    monkeypatch.setattr(
        scraper,
        "_auth_get",
        lambda url, params, label="": {
            "data": {
                "list": [
                    {"code": "AD", "total_value": "1000000"},
                    {"code": "YP", "total_value": "9500000000"},
                    {"code": "BK", "total_value": "4200000000"},
                ]
            }
        },
    )
    assert scraper.fetch_active_brokers(date(2026, 12, 7)) == ["YP", "BK", "AD"]

    # 2. Fallback to /brokers puts TOP_PRIORITY_BROKERS first
    def fake_auth_get(url, params, label=""):
        if "broker/top" in url:
            raise RuntimeError("temporary error")
        return {
            "data": [
                {"code": "AD"},
                {"code": "BK"},
                {"code": "YP"},
            ]
        }

    monkeypatch.setattr(scraper, "_auth_get", fake_auth_get)
    fallback_brokers = scraper.fetch_active_brokers(date(2026, 12, 7))
    assert fallback_brokers[:2] == ["YP", "BK"]
    assert fallback_brokers[2] == "AD"


def test_harvester_shadow_empty_circuit_breaker(monkeypatch):
    from datetime import date
    from worker.harvester import BatchHarvester, EmptyBrokerDataError

    monkeypatch.setattr("worker.harvester.TEST_MODE", False)
    harv = BatchHarvester()
    target_d = date(2026, 12, 7)

    monkeypatch.setattr(harv, "get_pending_dates", lambda: [(target_d, 800, 0)])
    monkeypatch.setattr(harv, "get_valid_tickers", lambda: {"BBCA", "BBRI"})
    monkeypatch.setattr(
        harv.scraper,
        "fetch_active_brokers",
        lambda d: ["YP", "BK", "AK", "CC", "ZP", "PD", "XL", "KZ", "YU", "MG"],
    )

    calls = []

    def always_empty(broker_code, date_obj, valid_tickers=None):
        calls.append(broker_code)
        raise EmptyBrokerDataError("shadow empty")

    gaps_recorded = []
    monkeypatch.setattr(harv.scraper, "fetch_and_save_by_broker", always_empty)
    monkeypatch.setattr(harv, "record_gap", lambda t, d, reason: gaps_recorded.append((t, d, reason)))
    monkeypatch.setattr("worker.harvester.time.sleep", lambda s: None)

    has_more = harv.run_batch()
    assert has_more is False
    assert harv.last_batch_aborted is True
    assert len(calls) == 8
    assert gaps_recorded == []


def test_metrics_idx_ticks_vwap_and_hhi_aar():
    from lib.metrics import (
        calc_vwap,
        calc_net_inventory_hmb,
        calc_hhi_aar,
        get_idx_tick_size,
        round_to_idx_tick,
        is_valid_idx_tick,
    )

    assert get_idx_tick_size(150) == 1
    assert get_idx_tick_size(350) == 2
    assert get_idx_tick_size(1000) == 5
    assert get_idx_tick_size(3500) == 10
    assert get_idx_tick_size(7500) == 25

    assert round_to_idx_tick(1003, "nearest") == 1005
    assert round_to_idx_tick(1003, "down") == 1000
    assert is_valid_idx_tick(1005) is True
    assert is_valid_idx_tick(1003) is False

    assert calc_vwap(10_000_000_000.0, 100_000, 900.0) == 100_000.0
    assert calc_vwap(0.0, 0, 950.0) == 950.0

    import pandas as pd
    hmb_df = pd.DataFrame([
        {"net_vol": 30000, "buy_vol": 30000, "buy_val": 30000 * 1000 * 100.0},
        {"net_vol": 20000, "buy_vol": 300000, "buy_val": 300000 * 1350 * 100.0},
    ])
    hmb, is_distorted = calc_net_inventory_hmb(hmb_df, reg_low=990.0, reg_high=1400.0)
    assert hmb == 1140.0
    assert is_distorted is False

    # Concentrated buyer vs fragmented sellers (neg_vals must be < 0) -> AAR > 1
    hhi_b, hhi_s, aar = calc_hhi_aar([8000, 2000], [-1000] * 10)
    assert hhi_b > hhi_s
    assert aar > 1.5


def test_screener_breakout_20d_liquidity_fca_and_sorts(monkeypatch):
    import lib.screener as sc

    mock_universe = {
        "BBRI": {
            "ticker": "BBRI", "foreign_net": 1000, "foreign_net_lots": 10,
            "foreign_val": 5e9, "foreign_net_20d": 5000, "lot_per_trade": 120.0,
            "avg_lot_per_trade_20d": 50.0, "whale_ratio": 2.4, "is_whale": True,
            "adt_20d": 50e9, "high_20d_prev": 5000.0,
            "notasi_khusus": "", "papan_pencatatan": "Utama", "non_regular_value": 0.0,
        },
        "FCA1": {
            "ticker": "FCA1", "foreign_net": 1000, "foreign_net_lots": 10,
            "foreign_val": 8e9, "foreign_net_20d": 5000, "lot_per_trade": 200.0,
            "avg_lot_per_trade_20d": 50.0, "whale_ratio": 4.0, "is_whale": True,
            "adt_20d": 10e9, "high_20d_prev": 100.0,
            "notasi_khusus": "X", "papan_pencatatan": "Pemantauan Khusus", "non_regular_value": 0.0,
        },
        "ILLQ": {
            "ticker": "ILLQ", "foreign_net": 100, "foreign_net_lots": 1,
            "foreign_val": 1e8, "foreign_net_20d": 100, "lot_per_trade": 50.0,
            "avg_lot_per_trade_20d": 20.0, "whale_ratio": 2.5, "is_whale": True,
            "adt_20d": 1e8, "high_20d_prev": 200.0,
            "notasi_khusus": "", "papan_pencatatan": "Utama", "non_regular_value": 0.0,
        },
    }
    monkeypatch.setattr(sc, "get_idx_market_intelligence_universe", lambda: mock_universe)

    stocks = [
        {"symbol": "BBRI", "price": 5100, "volume": 20_000_000, "volume_surge": 1.6, "change_pct": 2.5, "market_cap": 700e12},
        {"symbol": "FCA1", "price": 110, "volume": 50_000_000, "volume_surge": 2.0, "change_pct": 5.0, "market_cap": 1e12},
        {"symbol": "ILLQ", "price": 220, "volume": 100_000, "volume_surge": 1.8, "change_pct": 3.0, "market_cap": 2e11},
    ]

    b20 = sc.filter_by_preset(stocks, "breakout_20d")
    assert [s["symbol"] for s in b20] == ["BBRI"]
    assert b20[0]["is_breakout_20d"] is True

    fi = sc.filter_by_preset(stocks, "foreign_inflow")
    assert [s["symbol"] for s in fi] == ["BBRI"]

    wf = sc.filter_by_preset(stocks, "whale_footprint")
    assert [s["symbol"] for s in wf] == ["BBRI"]

    sorted_mcap = sc.sort_stocks(stocks, "market_cap_desc")
    assert [s["symbol"] for s in sorted_mcap] == ["BBRI", "FCA1", "ILLQ"]

    monkeypatch.setattr(sc, "get_pre_breakout_signals", lambda **kw: {
        "success": True,
        "signals": [{
            "ticker": "BBRI", "price": 4700.0, "score": 90, "range_7": 4.2,
            "volume_dry_ratio": 0.25, "top_accumulator": "AK", "hmb": 4650.0,
            "price_to_ma20": 1.5, "board": "Utama", "is_fca": False,
        }]
    })
    pb = sc.filter_by_preset(stocks, "pre_breakout")
    assert pb[0]["signal_price"] == 4700.0
    assert pb[0]["signal_deviation_pct"] > 5.0


def test_get_calendar_history_falls_back_on_partial_cache(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, text
    import lib.database_monitor as dm

    db_file = tmp_path / "cal_test.db"
    eng = create_engine(f"sqlite:///{db_file}")
    with eng.begin() as conn:
        conn.execute(text("""
            CREATE TABLE harga_saham (
                ticker TEXT, tanggal DATE, volume INTEGER, frequency INTEGER
            )
        """))
        conn.execute(text("""
            CREATE TABLE broker_summary (
                ticker TEXT, date DATE, broker_code TEXT
            )
        """))
        conn.execute(text("""
            CREATE TABLE daily_sync_stats (
                date DATE PRIMARY KEY,
                harga_total INTEGER,
                active_vol_total INTEGER,
                idx_official_total INTEGER,
                broksum_total INTEGER
            )
        """))
        # 3 trading days in Nov 2026 in harga_saham, 2 in broker_summary
        for d in ("2026-11-02", "2026-11-27", "2026-11-30"):
            conn.execute(text("INSERT INTO harga_saham VALUES ('BBCA', :d, 1000, 10)"), {"d": d})
            conn.execute(text("INSERT INTO broker_summary VALUES ('BBCA', :d, 'BK')"), {"d": d})
        # Partial cache: only 2026-11-27 and 2026-11-30 (missing 2026-11-02)
        conn.execute(text("INSERT INTO daily_sync_stats VALUES ('2026-11-27', 1, 1, 1, 1)"))
        conn.execute(text("INSERT INTO daily_sync_stats VALUES ('2026-11-30', 1, 1, 1, 1)"))

    monkeypatch.setattr(dm, "get_engine", lambda: eng)
    res = dm.get_calendar_history("2026-11")
    eng.dispose()

    assert res["status"] == "success"
    dates = [row["date"] for row in res["history"]]
    assert dates == ["2026-11-02", "2026-11-27", "2026-11-30"]


def test_refresh_daily_sync_stats_backfills_missing_dates(monkeypatch, tmp_path):
    from datetime import date, timedelta
    from sqlalchemy import create_engine, text
    import worker.db_config as dbc

    db_file = tmp_path / "sync_stats_test.db"
    eng = create_engine(f"sqlite:///{db_file}")
    with eng.begin() as conn:
        conn.execute(text("""
            CREATE TABLE harga_saham (
                ticker TEXT, tanggal DATE, volume INTEGER, frequency INTEGER
            )
        """))
        conn.execute(text("""
            CREATE TABLE broker_summary (
                ticker TEXT, date DATE, broker_code TEXT
            )
        """))
        conn.execute(text("""
            CREATE TABLE daily_sync_stats (
                date DATE PRIMARY KEY,
                harga_total INTEGER,
                active_vol_total INTEGER,
                idx_official_total INTEGER,
                broksum_total INTEGER,
                updated_at DATETIME
            )
        """))
        base = date(2026, 11, 1)
        # 20 trading days (older than LIMIT 14)
        for i in range(20):
            d_str = (base + timedelta(days=i)).strftime("%Y-%m-%d")
            conn.execute(text("INSERT INTO harga_saham VALUES ('BBCA', :d, 500, 5)"), {"d": d_str})
            conn.execute(text("INSERT INTO broker_summary VALUES ('BBCA', :d, 'AK')"), {"d": d_str})

    monkeypatch.setattr(dbc, "engine", eng)
    monkeypatch.setattr(dbc, "get_dialect", lambda: "sqlite")
    updated = dbc.refresh_daily_sync_stats(target_dates=None)
    with eng.connect() as conn:
        cnt = conn.execute(text("SELECT COUNT(*) FROM daily_sync_stats")).scalar()
        oldest = conn.execute(text("SELECT MIN(date) FROM daily_sync_stats")).scalar()
    eng.dispose()

    assert updated == 20
    assert cnt == 20
    assert str(oldest)[:10] == "2026-11-01"


def test_harvester_auth_expired_sends_telegram_alert_once(monkeypatch):
    from datetime import date
    import worker.harvester as harv_mod

    harv = harv_mod.BatchHarvester()
    target_d = date(2026, 12, 23)
    sent_alerts = []

    monkeypatch.setattr(harv, "get_pending_dates", lambda: [(target_d, 830, 0)])
    monkeypatch.setattr(harv, "get_valid_tickers", lambda: {"BBCA"})
    monkeypatch.setattr(
        harv.scraper,
        "fetch_active_brokers",
        lambda d: (_ for _ in ()).throw(harv_mod.AuthExpiredError("Refresh token ditolak (HTTP 401)")),
    )
    monkeypatch.setattr(harv_mod, "log_to_db", lambda *a, **kw: None)
    monkeypatch.setattr(harv_mod, "send_telegram_alert", lambda msg: sent_alerts.append(msg) or True)

    has_more = harv.run_batch()
    assert has_more is False
    assert harv.last_batch_aborted is True
    assert len(sent_alerts) == 1
    assert "Token Stockbit Expired" in sent_alerts[0]
    assert "stockbit_reauth.py" in sent_alerts[0]


def test_stockbit_reauth_token_extractor():
    import base64
    import json
    from worker.stockbit_reauth import extract_best_stockbit_tokens

    def _make_jwt(payload: dict) -> str:
        hdr = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
        body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
        return f"{hdr}.{body}.sig"

    now = 1800000000
    old_access = _make_jwt({"iss": "STOCKBIT", "iat": now - 7200, "exp": now + 3600, "data": {"uid": 123, "typ": "access"}})
    new_access = _make_jwt({"iss": "STOCKBIT", "iat": now, "exp": now + 86400, "data": {"uid": 123, "typ": "access"}})
    new_refresh = _make_jwt({"iss": "STOCKBIT", "iat": now, "exp": now + 604800, "data": {"uid": 123, "typ": "refresh"}})
    eipo_short = _make_jwt({"iss": "OTHER", "iat": now, "exp": now + 600, "data": {"uid": 123}})

    found = {
        old_access: "cookie:old",
        new_access: "cookie:credentialStorage",
        new_refresh: "cookie:credentialStorage",
        eipo_short: "localStorage:eipoToken",
    }
    acc, acc_exp, ref, ref_exp = extract_best_stockbit_tokens(found)
    assert acc == new_access
    assert acc_exp == now + 86400
    assert ref == new_refresh
    assert ref_exp == now + 604800






