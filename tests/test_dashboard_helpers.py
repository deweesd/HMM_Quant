"""
Tests for the dashboard's pure figure builders.

These import from app.charts rather than app.dashboard: dashboard.py is a
top-to-bottom Streamlit script, so importing it starts the background
scheduler and downloads live market data as a side effect.
"""
import os

import pandas as pd
import numpy  as np

from app.charts import build_candlestick, build_equity_chart, get_regime_spans

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _make_df(n=50):
    idx   = pd.date_range("2025-01-01", periods=n, freq="h")
    close = np.random.uniform(95, 105, n)
    df    = pd.DataFrame({
        "Open":   close * np.random.uniform(0.995, 1.005, n),
        "High":   close * np.random.uniform(1.005, 1.015, n),
        "Low":    close * np.random.uniform(0.985, 0.995, n),
        "Close":  close,
        "Volume": np.random.randint(1000, 5000, n),
        "EMA20":  close * np.random.uniform(0.99, 1.01, n),
        "EMA200": close * np.random.uniform(0.97, 1.03, n),
        "Regime": np.random.choice(["Bull", "Bear", "Neutral"], n),
    }, index=idx)
    return df


def test_candlestick_transparent_background():
    """build_candlestick must use transparent chart backgrounds."""
    fig = build_candlestick(_make_df(), "BTC-USD")
    assert fig.layout.paper_bgcolor == "rgba(0,0,0,0)", \
        f"Expected transparent paper_bgcolor, got {fig.layout.paper_bgcolor}"
    assert fig.layout.plot_bgcolor  == "rgba(0,0,0,0)", \
        f"Expected transparent plot_bgcolor, got {fig.layout.plot_bgcolor}"


def test_equity_chart_transparent_background():
    """build_equity_chart must use transparent chart backgrounds."""
    idx    = pd.date_range("2025-01-01", periods=50, freq="h")
    equity = pd.Series(np.linspace(20000, 28000, 50), index=idx)
    bh     = pd.Series(np.linspace(20000, 24000, 50), index=idx)
    fig    = build_equity_chart(equity, bh, "BTC-USD")
    assert fig.layout.paper_bgcolor == "rgba(0,0,0,0)"
    assert fig.layout.plot_bgcolor  == "rgba(0,0,0,0)"


def test_regime_spans_consolidate_consecutive_bars():
    idx = pd.date_range("2025-01-01", periods=6, freq="h")
    df  = pd.DataFrame({"Regime": ["Bull", "Bull", "Bear", "Bear", "Bear", "Neutral"]}, index=idx)
    spans = get_regime_spans(df)
    assert [s["regime"] for s in spans] == ["Bull", "Bear", "Neutral"]


def test_regime_spans_empty_df():
    assert get_regime_spans(pd.DataFrame({"Regime": []})) == []


def test_candlestick_draws_one_row1_band_per_regime_span_quickly():
    # Real data flips regime almost every bar; per-shape add_shape was
    # quadratic and took minutes. A batch assignment must stay fast.
    import time
    n  = 4000
    df = _make_df(n)
    df["Regime"] = np.where(np.arange(n) % 2 == 0, "Bull", "Bear")

    t0  = time.perf_counter()
    fig = build_candlestick(df, "BTC-USD")
    assert time.perf_counter() - t0 < 10

    bands = [s for s in fig.layout.shapes if s.yref == "y domain" and s.layer == "below"]
    assert len(bands) == len(get_regime_spans(df)) == n
    assert all(s.xref == "x" for s in bands)


def test_importing_charts_pulls_in_neither_streamlit_nor_the_scheduler():
    """
    Guards the reason these tests moved off app.dashboard: importing the chart
    helpers must not start the background scheduler or touch the network.

    Runs in a subprocess so other tests' imports can't mask the result.
    """
    import subprocess
    import sys

    probe = (
        "import app.charts, sys; "
        "print('streamlit' in sys.modules, 'pipeline.scheduler' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True, text=True, cwd=REPO_ROOT, timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False False", out.stdout
