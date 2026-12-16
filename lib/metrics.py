"""
lib/metrics.py — Shared Quantitative & IDX Microstructure Metrics
===============================================================
Single source of truth imported by both `lib/*` and `worker/*`:
- Daily VWAP estimation
- Net-Inventory Weighted HMB (Top 5 accumulators + Nego distortion flag)
- Smoothed & capped HHI / Accumulation Asymmetry Ratio (AAR)
- IDX Tick Size (Fraksi Harga BEI) helpers
"""

import math
from typing import Optional, Tuple, Iterable
import pandas as pd


def calc_vwap(value: float, volume: float, close: float) -> float:
    """Compute daily VWAP from official turnover value and volume, falling back to close."""
    v_vol = float(volume or 0.0)
    v_val = float(value or 0.0)
    if v_vol > 0 and v_val > 0:
        return v_val / v_vol
    return float(close or 0.0)


def calc_net_inventory_hmb(
    agg_df: pd.DataFrame,
    reg_low: Optional[float] = None,
    reg_high: Optional[float] = None,
) -> Tuple[Optional[float], bool]:
    """
    Compute Net-Inventory Weighted HMB (Harga Modal Bandar) from Top 5 net accumulators.
    Returns (hmb_price, is_nego_distorted).
    """
    if agg_df is None or agg_df.empty:
        return None, False

    net_pos = agg_df[agg_df["net_vol"] > 0]
    if net_pos.empty:
        return None, False

    top5 = net_pos.nlargest(5, "net_vol")
    valid_acc = top5[top5["buy_vol"] > 0]
    if valid_acc.empty:
        return None, False

    avg_buy_prices = valid_acc["buy_val"] / (valid_acc["buy_vol"] * 100.0)
    weighted_cost = float((valid_acc["net_vol"] * avg_buy_prices).sum())
    total_net_vol = float(valid_acc["net_vol"].sum())
    if total_net_vol <= 0:
        return None, False

    hmb_val = round(weighted_cost / total_net_vol, 1)
    is_distorted = False
    if reg_low is not None and reg_high is not None and reg_low > 0 and reg_high > 0:
        if hmb_val < reg_low * 0.90 or hmb_val > reg_high * 1.10:
            is_distorted = True

    return hmb_val, is_distorted


def calc_hhi_aar(
    pos_vals: Iterable[float],
    neg_vals: Iterable[float],
    smoothing: float = 0.05,
    min_aar: float = 0.1,
    max_aar: float = 10.0,
) -> Tuple[float, float, float]:
    """
    Compute Herfindahl-Hirschman Index (HHI) on net-buy & net-sell sides and
    smoothed/capped Accumulation Asymmetry Ratio (AAR).
    Smoothing eliminates discontinuity when sell-side concentration approaches 0.
    """
    pos_list = [float(v) for v in pos_vals if v and float(v) > 0]
    neg_list = [abs(float(v)) for v in neg_vals if v and float(v) < 0]

    tot_p = sum(pos_list)
    tot_n = sum(neg_list)

    hhi_buy = sum((v / tot_p) ** 2 for v in pos_list) if tot_p > 0 else 0.0
    hhi_sell = sum((v / tot_n) ** 2 for v in neg_list) if tot_n > 0 else 0.0

    if tot_p <= 0 and tot_n <= 0:
        aar = 1.0
    else:
        raw_aar = (hhi_buy + smoothing) / (hhi_sell + smoothing)
        aar = round(max(min_aar, min(max_aar, raw_aar)), 2)

    return round(hhi_buy, 4), round(hhi_sell, 4), aar


def get_idx_tick_size(price: float) -> int:
    """Return official IDX price tick increment (Fraksi Harga BEI)."""
    p = float(price or 0.0)
    if p < 200:
        return 1
    if p < 500:
        return 2
    if p < 2000:
        return 5
    if p < 5000:
        return 10
    return 25


def round_to_idx_tick(price: float, direction: str = "nearest") -> int:
    """Round price to a valid IDX tick size ('nearest', 'down', or 'up')."""
    p = float(price or 0.0)
    if p <= 1:
        return max(1, int(round(p)))
    tick = get_idx_tick_size(p)
    if direction == "down":
        return max(1, int(math.floor(p / tick) * tick))
    if direction == "up":
        return max(1, int(math.ceil(p / tick) * tick))
    return max(1, int(round(p / tick) * tick))


def is_valid_idx_tick(price: float) -> bool:
    """Check whether price aligns cleanly with official IDX tick tiers."""
    p = float(price or 0.0)
    if p <= 0:
        return False
    if abs(p - round(p)) > 1e-6:
        return False
    tick = get_idx_tick_size(p)
    return int(round(p)) % tick == 0
