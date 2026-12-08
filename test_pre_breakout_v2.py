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
    # 20 (base) + 20 (vol) + 15 (bbw) + 25 (hmb + dom + aar) + 15 (clv + up_down) + 5 (pocket pivot) = 100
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
    # 20 + 20 + 15 + (12 + 8 + 3) + (8 + 5) = 91
    assert score_default == 91

    # Skenario 3: Base lebih lebar (6%), Dominansi rendah (10%), CLV negatif (-0.60)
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
    assert score_mid >= 40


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



