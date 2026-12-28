"""Tests for pipeline/timegrid.py — irregular-bar-index helpers."""
import numpy as np
import pandas as pd
import pytest

from pipeline.timegrid import (
    HOURS_PER_YEAR,
    annualisation_factor,
    bars_per_year,
    lookback_values,
    median_bar_hours,
)


def _regular(n=100, freq="h"):
    return pd.date_range("2025-01-01", periods=n, freq=freq, tz="UTC")


# ── median_bar_hours ──────────────────────────────────────────────────────────

def test_median_bar_hours_regular_hourly_grid():
    assert median_bar_hours(_regular()) == pytest.approx(1.0)


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
def test_median_bar_hours_is_independent_of_datetime_resolution(unit):
    # pandas 3 defaults to "us"; the original int64/3.6e12 code assumed "ns".
    idx = _regular().as_unit(unit)
    assert median_bar_hours(idx) == pytest.approx(1.0)
    assert bars_per_year(idx) == pytest.approx(HOURS_PER_YEAR)


def test_median_bar_hours_regular_two_hourly_grid():
    assert median_bar_hours(_regular(freq="2h")) == pytest.approx(2.0)


def test_median_bar_hours_sparse_index():
    """A grid where every other bar is missing reads as 2-hour spacing."""
    idx = _regular(100)[::2]
    assert median_bar_hours(idx) == pytest.approx(2.0)


def test_median_bar_hours_ignores_outlier_gaps():
    """One huge gap must not move the median."""
    idx = _regular(50).delete(slice(20, 40))
    assert median_bar_hours(idx) == pytest.approx(1.0)


def test_median_bar_hours_short_index_falls_back_to_one():
    assert median_bar_hours(_regular(1)) == 1.0
    assert median_bar_hours(pd.DatetimeIndex([])) == 1.0


def test_median_bar_hours_handles_none():
    assert median_bar_hours(None) == 1.0


def test_median_bar_hours_all_duplicate_timestamps_falls_back():
    idx = pd.DatetimeIndex(["2025-01-01"] * 5, tz="UTC")
    assert median_bar_hours(idx) == 1.0


# ── bars_per_year / annualisation_factor ──────────────────────────────────────

def test_bars_per_year_hourly_grid():
    assert bars_per_year(_regular()) == pytest.approx(HOURS_PER_YEAR)


def test_bars_per_year_halves_when_half_the_bars_are_missing():
    """This is the actual yfinance situation — ~12 bars/day, not 24."""
    sparse = bars_per_year(_regular(100)[::2])
    assert sparse == pytest.approx(HOURS_PER_YEAR / 2)


def test_annualisation_factor_is_sqrt_of_bars_per_year():
    idx = _regular()
    assert annualisation_factor(idx) == pytest.approx(np.sqrt(bars_per_year(idx)))


def test_annualisation_factor_smaller_on_sparse_data():
    """Sparse data must annualise less aggressively, not more."""
    assert annualisation_factor(_regular(100)[::2]) < annualisation_factor(_regular(100))


def test_bars_per_year_uses_density_not_median_gap():
    """
    The real yfinance shape: most gaps are exactly 1 hour, but scattered holes
    mean only ~half the hourly bars arrive. Median spacing reads 1.0 and would
    wrongly imply a full 8766 bars/year — density must catch the shortfall.
    """
    full = _regular(2000)
    # Drop a third of the bars in scattered blocks, leaving most gaps at 1h.
    drop = []
    for start in range(30, 2000, 60):
        drop.extend(range(start, min(start + 20, 2000)))
    holey = full.delete(drop)

    assert median_bar_hours(holey) == pytest.approx(1.0)
    assert bars_per_year(holey) < 0.75 * HOURS_PER_YEAR


def test_bars_per_year_matches_hand_computed_density():
    idx = _regular(1000)[::2]            # 500 bars spanning 998 hours
    span_hours = (idx[-1] - idx[0]).total_seconds() / 3600
    assert bars_per_year(idx) == pytest.approx((len(idx) - 1) / span_hours * HOURS_PER_YEAR)


def test_bars_per_year_falls_back_on_degenerate_index():
    assert bars_per_year(_regular(1)) == pytest.approx(HOURS_PER_YEAR)
    assert bars_per_year(pd.DatetimeIndex([])) == pytest.approx(HOURS_PER_YEAR)
    dupes = pd.DatetimeIndex(["2025-01-01"] * 5, tz="UTC")
    assert bars_per_year(dupes) == pytest.approx(HOURS_PER_YEAR)


# ── lookback_values ───────────────────────────────────────────────────────────

def test_lookback_values_regular_grid_matches_shift():
    s = pd.Series(np.arange(100.0), index=_regular(100))
    got = lookback_values(s, hours=24)
    assert np.allclose(got[24:], s.shift(24).to_numpy()[24:], equal_nan=True)


def test_lookback_values_nan_before_window_available():
    s = pd.Series(np.arange(100.0), index=_regular(100))
    got = lookback_values(s, hours=24)
    assert np.isnan(got[:24]).all()


def test_lookback_values_is_time_based_not_bar_based():
    """
    On a 2-hourly grid, a 24-hour lookback must reach back 12 bars — not 24.
    This is the bug the helper exists to fix.
    """
    s = pd.Series(np.arange(50.0), index=_regular(50, freq="2h"))
    got = lookback_values(s, hours=24)
    assert got[20] == pytest.approx(s.iloc[20 - 12])


def test_lookback_values_uses_most_recent_bar_at_or_before_target():
    """With a gap, the lookback falls back to the last bar before the target."""
    idx = pd.DatetimeIndex(
        ["2025-01-01 00:00", "2025-01-01 01:00", "2025-01-02 01:00"], tz="UTC"
    )
    s = pd.Series([10.0, 20.0, 30.0], index=idx)
    got = lookback_values(s, hours=24)
    # target for row 2 is 2025-01-01 01:00 → exact hit, value 20.0
    assert got[2] == pytest.approx(20.0)


def test_lookback_values_empty_series():
    s = pd.Series([], dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    assert lookback_values(s, hours=24).size == 0
