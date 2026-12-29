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
