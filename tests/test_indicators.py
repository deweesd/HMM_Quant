"""Tests for pipeline/indicators.py — with emphasis on gap-aware behaviour."""
import numpy as np
import pandas as pd
import pytest

from pipeline.features import engineer_features
from pipeline.indicators import add_indicators, compute_adx


def _ohlcv(index, close):
    close = np.asarray(close, dtype=float)
    return pd.DataFrame(
        {
            "Open":   close,
            "High":   close * 1.01,
            "Low":    close * 0.99,
            "Close":  close,
            "Volume": np.full(len(close), 1000.0),
        },
        index=index,
    )


def _prepared(index, close):
    """OHLCV → engineered features → indicators (the real pipeline order)."""
    return add_indicators(engineer_features(_ohlcv(index, close)))


# ── Momentum: time-based, not bar-based ───────────────────────────────────────

def test_momentum_on_hourly_grid_uses_24_bars():
    idx   = pd.date_range("2025-01-01", periods=60, freq="h", tz="UTC")
    close = np.linspace(100, 160, 60)
    out   = _prepared(idx, close)

    row      = out.index[40]
    prior    = out["Close"].loc[row - pd.Timedelta(hours=24)]
    expected = (out["Close"].loc[row] / prior - 1) * 100
    assert out["Momentum"].loc[row] == pytest.approx(expected)


def test_momentum_is_24_hours_on_a_sparse_grid():
    """
    On a 2-hourly grid the old `shift(24)` reached back 48 hours. The gap-aware
    version must still reach back exactly 24 hours (12 bars).
    """
    idx   = pd.date_range("2025-01-01", periods=60, freq="2h", tz="UTC")
    close = np.linspace(100, 160, 60)
    out   = _prepared(idx, close)

    row      = out.index[40]
    prior    = out["Close"].loc[row - pd.Timedelta(hours=24)]
    expected = (out["Close"].loc[row] / prior - 1) * 100
    assert out["Momentum"].loc[row] == pytest.approx(expected)

    # And it must differ from the buggy 24-bar (48-hour) reading.
    bar_based = (out["Close"] / out["Close"].shift(24) - 1) * 100
    assert out["Momentum"].loc[row] != pytest.approx(bar_based.loc[row])


def test_momentum_nan_before_a_full_window_exists():
    idx   = pd.date_range("2025-01-01", periods=60, freq="h", tz="UTC")
    out   = _prepared(idx, np.linspace(100, 160, 60))
    assert np.isnan(out["Momentum"].iloc[0])


# ── Volatility: time-based window ─────────────────────────────────────────────

def test_volatility_matches_legacy_formula_on_complete_hourly_grid():
    """On a full hourly grid the new formula must equal std(24 bars)*sqrt(24)*100."""
    rng   = np.random.default_rng(0)
    idx   = pd.date_range("2025-01-01", periods=200, freq="h", tz="UTC")
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, 200)))
    out   = _prepared(idx, close)

    legacy = out["Returns"].rolling(24).std() * np.sqrt(24) * 100
    # Compare where both are defined (legacy needs 24 prior bars).
    both = out.index[30:]
    assert np.allclose(
        out["Volatility"].loc[both].to_numpy(),
        legacy.loc[both].to_numpy(),
        rtol=1e-9, equal_nan=True,
    )


def test_volatility_window_is_wall_clock_on_sparse_grid():
    """A 24-hour window on a 2-hourly grid must cover 12 bars, not 24."""
    rng   = np.random.default_rng(1)
    idx   = pd.date_range("2025-01-01", periods=120, freq="2h", tz="UTC")
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, 120)))
    out   = _prepared(idx, close)

    row = out.index[60]
    # pandas time-based rolling is left-open: the window is (t - 24h, t].
    prior    = out["Returns"].loc[row - pd.Timedelta(hours=24): row]
    window   = prior.iloc[1:]
    expected = window.std() * np.sqrt(len(window)) * 100
    assert out["Volatility"].loc[row] == pytest.approx(expected)
    assert len(window) == 12  # 24 hours / 2-hour bars


def test_volatility_is_non_negative():
    rng   = np.random.default_rng(2)
    idx   = pd.date_range("2025-01-01", periods=100, freq="h", tz="UTC")
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.003, 100)))
    out   = _prepared(idx, close)
    assert (out["Volatility"].dropna() >= 0).all()


# ── Regression guards on the untouched indicators ─────────────────────────────

def test_all_expected_indicator_columns_present():
    idx = pd.date_range("2025-01-01", periods=300, freq="h", tz="UTC")
    out = _prepared(idx, np.linspace(100, 200, 300))
    for col in ["EMA20", "EMA200", "RSI", "MACD", "MACD_Signal", "MACD_Hist",
                "ADX", "Vol_SMA20", "Momentum", "Volatility"]:
        assert col in out.columns


def test_rsi_bounded_0_100():
    rng   = np.random.default_rng(3)
    idx   = pd.date_range("2025-01-01", periods=300, freq="h", tz="UTC")
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, 300)))
    out   = _prepared(idx, close)
    rsi   = out["RSI"].dropna()
    assert rsi.between(0, 100).all()


def test_compute_adx_non_negative():
    idx  = pd.date_range("2025-01-01", periods=200, freq="h", tz="UTC")
    df   = _ohlcv(idx, 100 + np.arange(200) * 0.5)
    adx  = compute_adx(df, period=14).dropna()
    assert (adx >= 0).all()
