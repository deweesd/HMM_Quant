"""
pipeline/timegrid.py
────────────────────
Helpers for working with an *irregular* bar index.

yfinance returns roughly 12 hourly bars per day for crypto, not 24 — the series
has frequent 2-8 hour gaps. Any calculation that assumes "1 bar == 1 hour"
(annualisation factors, N-bar lookbacks, N-bar cooldowns) is therefore wrong by
roughly 2x. These helpers derive the real spacing from the index instead.

Public API
──────────
  median_bar_hours(index)      → float   median spacing between bars, in hours
  bars_per_year(index)         → float   inferred bars per calendar year
  annualisation_factor(index)  → float   sqrt(bars_per_year) — for Sharpe
  lookback_values(series, hours) → np.ndarray  value as of (t - hours) per row
  HOURS_PER_YEAR               — 8766.0 (365.25 x 24; crypto trades 24/7)
"""

import numpy as np
import pandas as pd

HOURS_PER_YEAR = 365.25 * 24.0   # 8766.0

# Fallback used when the index is too short or degenerate to infer spacing.
_DEFAULT_BAR_HOURS = 1.0


def median_bar_hours(index: pd.DatetimeIndex) -> float:
    """
    Median spacing between consecutive bars, in hours.

    Returns _DEFAULT_BAR_HOURS (1.0) when the index has fewer than 2 entries or
    every gap is degenerate (zero / non-finite).
    """
    if index is None or len(index) < 2:
        return _DEFAULT_BAR_HOURS

    # Timedelta arithmetic, not raw int64: pandas 3 defaults to microsecond
    # resolution, so dividing the int64 view by 3.6e12 (ns per hour) was 1000x off.
    deltas = (index[1:] - index[:-1]).total_seconds().to_numpy() / 3600.0
    deltas = deltas[np.isfinite(deltas) & (deltas > 0)]
    if deltas.size == 0:
        return _DEFAULT_BAR_HOURS

    return float(np.median(deltas))


def bars_per_year(index: pd.DatetimeIndex) -> float:
    """
    Observed number of bars per calendar year.

    Derived from bar *density* over the covered span — total bars divided by
    elapsed time — not from the median gap.

    The distinction matters on real yfinance data: most consecutive gaps really
    are 1 hour, so the median reads 1.0 and would imply ~8766 bars/year, which
    is what the old hardcoded sqrt(8760) already assumed. But enough multi-hour
    holes are scattered through the series that only ~8,500 bars arrive per 727
    days — about 4,250/year. Density captures that; the median does not.

    On a perfect hourly grid this still returns ~8766.
    """
    if index is None or len(index) < 2:
        return HOURS_PER_YEAR

    span_hours = (index[-1] - index[0]).total_seconds() / 3600.0
    if not np.isfinite(span_hours) or span_hours <= 0:
        return HOURS_PER_YEAR

    intervals = len(index) - 1
    return float(intervals / span_hours * HOURS_PER_YEAR)


def annualisation_factor(index: pd.DatetimeIndex) -> float:
    """sqrt(bars_per_year) — multiply a per-bar Sharpe by this to annualise it."""
    return float(np.sqrt(bars_per_year(index)))


def lookback_values(series: pd.Series, hours: float) -> np.ndarray:
    """
    For each row t, the most recent value at or before (t - `hours`).

    This is the gap-aware replacement for `series.shift(n_bars)`. Rows with no
    observation that far back yield NaN.

    Requires a sorted, unique DatetimeIndex.
    """
    if len(series) == 0:
        return np.empty(0, dtype=float)

    target = series.index - pd.Timedelta(hours=hours)
    return series.reindex(target, method="ffill").to_numpy()
