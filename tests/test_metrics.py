"""Tests for app/metrics.py — risk statistics."""
import numpy as np
import pandas as pd
import pytest

from app.metrics import T_STAT_95, compute_risk_metrics, compute_sr_ranking
from pipeline.timegrid import annualisation_factor


def _df(returns, volatility=3.0, freq="h", signal="LONG", gated=False):
    idx = pd.date_range("2025-01-01", periods=len(returns), freq=freq, tz="UTC")
    return pd.DataFrame(
        {
            "Returns":    returns,
            "Volatility": np.full(len(returns), volatility, dtype=float),
            "Signal":     [signal] * len(returns),
            "Vol_Gated":  [gated] * len(returns),
        },
        index=idx,
    )


# ── the t-statistic fix ───────────────────────────────────────────────────────

def test_t_stat_matches_textbook_formula():
    rng = np.random.default_rng(0)
    r   = rng.normal(0.0002, 0.004, 5000)
    rm  = compute_risk_metrics(_df(r))

    expected = r.mean() / r.std(ddof=1) * np.sqrt(len(r))
    assert rm["t_stat"] == pytest.approx(expected, rel=1e-9)


def test_t_stat_is_not_the_annualised_sharpe_times_sqrt_n():
    """
    Regression guard for the original bug: t was computed as annualised Sharpe
    x sqrt(N), inflating it by sqrt(bars per year) (~94x on hourly data).
    """
    rng = np.random.default_rng(1)
    r   = rng.normal(0.0002, 0.004, 5000)
    df  = _df(r)
    rm  = compute_risk_metrics(df)

    buggy = rm["sharpe"] * np.sqrt(rm["n"])
    assert abs(buggy) > abs(rm["t_stat"]) * 50
    assert rm["t_stat"] == pytest.approx(buggy / annualisation_factor(df.index), rel=1e-9)


def test_t_stat_stays_in_a_plausible_range_for_real_scale_data():
    """Two years of hourly bars with a weak edge must not read as t > 100."""
    rng = np.random.default_rng(2)
    r   = rng.normal(0.00005, 0.004, 8500)
    rm  = compute_risk_metrics(_df(r))
    assert abs(rm["t_stat"]) < 10


def test_significance_flag_follows_the_t_stat():
    rng = np.random.default_rng(3)
    # Pure noise, zero mean → should not be significant.
    noise = compute_risk_metrics(_df(rng.normal(0.0, 0.004, 4000)))
    assert noise["sig"] is False
    assert abs(noise["t_stat"]) < T_STAT_95

    # Strong, consistent positive drift → significant.
    strong = compute_risk_metrics(_df(rng.normal(0.002, 0.004, 4000)))
    assert strong["sig"] is True


def test_significance_is_two_sided():
    """A strongly negative mean is also evidence that returns differ from zero."""
    rng = np.random.default_rng(4)
    rm  = compute_risk_metrics(_df(rng.normal(-0.002, 0.004, 4000)))
    assert rm["t_stat"] < 0
    assert rm["sig"] is True


# ── Sharpe annualisation ──────────────────────────────────────────────────────

def test_sharpe_uses_inferred_bar_spacing():
    rng = np.random.default_rng(5)
    r   = rng.normal(0.0002, 0.004, 2000)

    hourly     = compute_risk_metrics(_df(r, freq="h"))
    two_hourly = compute_risk_metrics(_df(r, freq="2h"))

    assert two_hourly["sharpe"] == pytest.approx(hourly["sharpe"] / np.sqrt(2), rel=1e-6)


def test_t_stat_is_invariant_to_bar_spacing():
    """t depends only on the sample, not on how the bars are labelled in time."""
    rng = np.random.default_rng(6)
    r   = rng.normal(0.0002, 0.004, 2000)
    assert compute_risk_metrics(_df(r, freq="h"))["t_stat"] == pytest.approx(
        compute_risk_metrics(_df(r, freq="2h"))["t_stat"], rel=1e-9
    )


# ── degenerate inputs ─────────────────────────────────────────────────────────

def test_zero_variance_returns_are_handled():
    rm = compute_risk_metrics(_df(np.zeros(100)))
    assert rm["sharpe"] == 0.0
    assert rm["t_stat"] == 0.0
    assert rm["sig"] is False
    assert rm["rating"] == "Insufficient Data"


def test_single_row_is_handled():
    rm = compute_risk_metrics(_df(np.array([0.001])))
    assert rm["t_stat"] == 0.0
    assert rm["sig"] is False


def test_nan_volatility_does_not_crash_rating():
    df = _df(np.random.default_rng(7).normal(0.0002, 0.004, 500))
    df["Volatility"] = np.nan
    rm = compute_risk_metrics(df)
    assert np.isnan(rm["sigma"])
    assert rm["rating"] in {"Low Risk", "Moderate", "Weak Signal", "High Vol Risk"}


# ── ranking ───────────────────────────────────────────────────────────────────

def test_sr_ranking_sorted_by_sharpe_descending():
    rng = np.random.default_rng(8)
    all_data = {
        "BTC-USD": {"df": _df(rng.normal(0.0000, 0.004, 500))},
        "ETH-USD": {"df": _df(rng.normal(0.0020, 0.004, 500))},
        "SOL-USD": {"df": _df(rng.normal(0.0010, 0.004, 500))},
    }
    ranking = compute_sr_ranking(all_data)
    sharpes = [r["sharpe"] for r in ranking]
    assert sharpes == sorted(sharpes, reverse=True)
    assert ranking[0]["ticker"] == "ETH-USD"


def test_sr_ranking_tolerates_missing_vol_gated_column():
    df = _df(np.random.default_rng(9).normal(0.0002, 0.004, 300)).drop(columns=["Vol_Gated"])
    ranking = compute_sr_ranking({"BTC-USD": {"df": df}})
    assert ranking[0]["gated"] is False


def test_sr_ranking_carries_label_and_signal():
    df = _df(np.random.default_rng(10).normal(0.0002, 0.004, 300), signal="NEUTRAL")
    ranking = compute_sr_ranking({"BTC-USD": {"df": df}})
    assert ranking[0]["label"] == "BTC"
    assert ranking[0]["signal"] == "NEUTRAL"
