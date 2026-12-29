"""
quant/data/quality.py
─────────────────────
Data-quality checks, run after every update and before any research.
"""

import numpy as np
import pandas as pd

EXTREME_HOURLY_MOVE = 0.25      # |close-to-close| above this is flagged for review


def ohlcv_report(df: pd.DataFrame, bar_hours: float = 1.0) -> dict:
    if df.empty:
        return {"rows": 0}
    idx = df.index
    span_bars = int((idx[-1] - idx[0]) / pd.Timedelta(hours=bar_hours)) + 1
    gaps_h = (idx[1:] - idx[:-1]).total_seconds().to_numpy() / 3600.0
    ret = df["close"].pct_change()
    bad_ohlc = ((df["high"] < df[["open", "close"]].max(axis=1)) |
                (df["low"] > df[["open", "close"]].min(axis=1)) |
                (df["high"] < df["low"]))
    return {
        "rows":            len(df),
        "start":           idx[0].strftime("%Y-%m-%d %H:%M"),
        "end":             idx[-1].strftime("%Y-%m-%d %H:%M"),
        "coverage_pct":    round(100 * len(df) / span_bars, 2),
        "missing_bars":    span_bars - len(df),
        "longest_gap_h":   float(gaps_h.max()) if len(gaps_h) else 0.0,
        "duplicates":      int(idx.duplicated().sum()),
        "zero_volume_pct": round(100 * float((df["volume"] <= 0).mean()), 2),
        "nonpositive_px":  int((df[["open", "high", "low", "close"]] <= 0).any(axis=1).sum()),
        "bad_ohlc":        int(bad_ohlc.sum()),
        "extreme_moves":   int((ret.abs() > EXTREME_HOURLY_MOVE).sum()),
    }


def funding_report(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"rows": 0}
    r = df["funding_rate"]
    return {
        "rows":           len(df),
        "start":          df.index[0].strftime("%Y-%m-%d %H:%M"),
        "end":            df.index[-1].strftime("%Y-%m-%d %H:%M"),
        "mean_bps_per_h": round(float(r.mean()) * 1e4, 4),
        "annualised_pct": round(float(r.mean()) * 24 * 365 * 100, 2),
        "pct_positive":   round(100 * float((r > 0).mean()), 1),
        "max_abs_bps":    round(float(np.abs(r).max()) * 1e4, 2),
    }


# ── Cleaning ──────────────────────────────────────────────────────────────────
# Two venue-level faults seen in real data (Coinbase/GDAX, 2017):
#   1. corrupt "spike" candles: the close jumps far from the previous close and
#      the next bar opens right back near it (e.g. ETH 2017-03-01 00:00 closes
#      at 50.18 between 15.75 bars, with ~2000x normal volume);
#   1b. bad opens after an outage: the first bar back opens at a nonsense
#      price (BTC 2017-04-15 23:00 opened at 0.06, closed at 1178.85);
#   2. single-venue flash-crash wicks (ETH 2017-06-21 19:00, low 0.10 between
#      ~300 open/close) that other venues never printed.
# Rules are generic and applied to every bar; thresholds are wide enough that
# genuine crypto moves pass untouched.

SPIKE_MOVE = 0.25        # close moves > 25% from the previous close...
SPIKE_REVERT = 0.05      # ...and the next open is back within 5% of the previous close
MAX_WICK = 0.50          # wicks beyond ±50% of the candle body are clipped
# Corrupt aggregate candles with smaller fake moves: huge volume, then the next
# bar reopens at the previous close (BTC 2017-03-01 00:00: 1000x volume, −9%).
VOL_ANOMALY = 100.0      # volume > 100x the trailing 30-day median...
VOL_MOVE = 0.03          # ...close moved > 3%...
VOL_REVERT = 0.01        # ...and the next open is back within 1% of the previous close


def clean_ohlcv(df: pd.DataFrame) -> tuple:
    """
    Return (cleaned_df, report). Spike candles are dropped (become missing bars);
    absurd wicks are clipped to MAX_WICK beyond the body.
    """
    if df.empty:
        return df, {"spike_bars": 0, "clipped_wicks": 0}
    d = df.copy()
    prev_c = d["close"].shift(1)
    next_o = d["open"].shift(-1)
    move = (d["close"] / prev_c - 1).abs()
    revert = (next_o / prev_c - 1).abs()
    med_vol = d["volume"].rolling(24 * 30, min_periods=24 * 5).median().shift(1)
    bad_open = ((d["open"] / prev_c - 1).abs() > SPIKE_MOVE) & ((d["open"] / d["close"] - 1).abs() > SPIKE_MOVE)
    spike = ((move > SPIKE_MOVE) & (revert < SPIKE_REVERT)) | \
            ((d["volume"] > VOL_ANOMALY * med_vol) & (move > VOL_MOVE) & (revert < VOL_REVERT)) | \
            bad_open
    d = d[~spike.fillna(False)]

    body_lo = d[["open", "close"]].min(axis=1)
    body_hi = d[["open", "close"]].max(axis=1)
    lo_floor = body_lo * (1 - MAX_WICK)
    hi_cap = body_hi * (1 + MAX_WICK)
    clipped = (d["low"] < lo_floor) | (d["high"] > hi_cap)
    d["low"] = d["low"].where(d["low"] >= lo_floor, lo_floor)
    d["high"] = d["high"].where(d["high"] <= hi_cap, hi_cap)
    report = {"spike_bars": int(spike.sum()), "clipped_wicks": int(clipped.sum()),
              "spike_times": [t.strftime("%Y-%m-%d %H:%M") for t in spike[spike.fillna(False)].index],
              "wick_times": [t.strftime("%Y-%m-%d %H:%M") for t in clipped[clipped].index]}
    return d, report
