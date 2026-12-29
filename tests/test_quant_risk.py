"""Tests for quant/risk overlays and the engine's path-dependent controls."""
import numpy as np
import pandas as pd
import pytest

from quant.backtest.engine import BacktestConfig, run_backtest
from quant.risk.overlays import (ExpectedShortfallLimit, PortfolioVolTarget, PositionLimits,
                                 RiskPipeline, SmoothWeights, daily_returns)

FREE = dict(fee_bps=0.0, slippage_k=0.0, assumed_funding_per_hour=0.0)


def _panel(n_days=400, assets=("A", "B", "C"), corr=0.0, daily_vol=0.04, seed=0):
    rng = np.random.default_rng(seed)
    n = 24 * n_days
    hv = daily_vol / np.sqrt(24)
    common = rng.normal(0, hv, n)
    cols = {a: 100 * np.exp(np.cumsum(np.sqrt(corr) * common + np.sqrt(1 - corr) * rng.normal(0, hv, n)))
            for a in assets}
    idx = pd.date_range("2022-01-01", periods=n, freq="h", tz="UTC")
    C = pd.DataFrame(cols, index=idx)
    O = C.shift(1).fillna(C.iloc[0])
    return {"open": O, "high": np.maximum(O, C) * 1.001, "low": np.minimum(O, C) * 0.999, "close": C}


def _const_weights(panel, value):
    return pd.DataFrame(value, index=panel["close"].index, columns=panel["close"].columns)


def _realised_vol(panel, weights):
    r = daily_returns(panel)
    w = weights.loc[r.index].shift(1)                 # weight decided yesterday earns today
    pr = (w * r).sum(axis=1).iloc[60:]
    return pr.std() * np.sqrt(365)


@pytest.mark.parametrize("corr", [0.0, 0.7])
def test_vol_target_hits_target_regardless_of_correlation(corr):
    p = _panel(corr=corr)
    w = PortfolioVolTarget(target=0.20, halflife_days=60)(_const_weights(p, 0.3), p)
    assert _realised_vol(p, w) == pytest.approx(0.20, rel=0.2)


def test_vol_target_sizes_down_more_when_correlated():
    lo, hi = _panel(corr=0.0, seed=1), _panel(corr=0.8, seed=1)
    vt = PortfolioVolTarget(target=0.20)
    g_lo = vt(_const_weights(lo, 0.3), lo).abs().sum(axis=1).iloc[-1]
    g_hi = vt(_const_weights(hi, 0.3), hi).abs().sum(axis=1).iloc[-1]
    assert g_hi < g_lo


@pytest.mark.parametrize("overlay", [PortfolioVolTarget(), ExpectedShortfallLimit(limit=0.03),
                                     SmoothWeights(), PositionLimits()])
def test_overlays_are_causal(overlay):
    p = _panel(n_days=200)
    rng = np.random.default_rng(2)
    raw = pd.DataFrame(rng.uniform(-0.5, 0.5, p["close"].shape), index=p["close"].index,
                       columns=p["close"].columns)
    raw.loc[raw.index.hour != 23] = np.nan
    raw = raw.ffill().fillna(0.0)
    base = overlay(raw, p)
    cut = 24 * 150
    p2 = {k: v.copy() for k, v in p.items()}
    for k in p2:
        p2[k].iloc[cut:] *= np.linspace(1, 3, len(p2[k]) - cut)[:, None]
    raw2 = raw.copy()
    raw2.iloc[cut:] = -raw2.iloc[cut:]
    alt = overlay(raw2, p2)
    pd.testing.assert_frame_equal(base.iloc[:cut], alt.iloc[:cut])


def test_position_limits():
    p = _panel(n_days=10)
    w = _const_weights(p, 0.0)
    w["A"], w["B"], w["C"] = 0.9, 0.6, 0.6
    out = PositionLimits(max_weight=0.5, max_gross=1.2, max_net=1.0)(w, p)
    assert out.abs().max().max() <= 0.5 + 1e-12
    assert out.abs().sum(axis=1).max() <= 1.2 + 1e-12
    assert out.sum(axis=1).abs().max() <= 1.0 + 1e-12


def test_expected_shortfall_limit_caps_tail_loss():
    p = _panel(daily_vol=0.06)
    w = ExpectedShortfallLimit(limit=0.03, level=0.975)(_const_weights(p, 0.5), p)
    assert w.abs().sum(axis=1).iloc[-1] < 1.5          # scaled down from 3 × 0.5


def test_smoothing_cuts_turnover():
    p = _panel(n_days=120)
    rng = np.random.default_rng(3)
    raw = pd.DataFrame(np.sign(rng.normal(size=p["close"].shape)) * 0.3, index=p["close"].index,
                       columns=p["close"].columns)
    raw.loc[raw.index.hour != 23] = np.nan
    raw = raw.ffill().fillna(0.0)
    sm = SmoothWeights(halflife=3)(raw, p)
    assert sm.diff().abs().sum().sum() < raw.diff().abs().sum().sum() / 2


def test_pipeline_applies_in_order():
    p = _panel(n_days=120)
    pipe = RiskPipeline([PortfolioVolTarget(target=0.5), PositionLimits(max_gross=0.5)])
    out = pipe(_const_weights(p, 0.3), p)
    assert out.abs().sum(axis=1).max() <= 0.5 + 1e-12


# ── engine: drawdown brake & circuit breaker ──────────────────────────────────

def _crash_panel():
    closes = list(np.linspace(100, 100, 50)) + list(np.linspace(100, 70, 30)) + [70.0] * 100
    idx = pd.date_range("2024-01-01", periods=len(closes), freq="h", tz="UTC")
    C = pd.DataFrame({"A": closes}, index=idx)
    O = C.shift(1).fillna(C.iloc[0])
    return {"open": O, "high": np.maximum(O, C), "low": np.minimum(O, C), "close": C}


def test_drawdown_brake_cuts_losses():
    p = _crash_panel()
    w = _const_weights(p, 1.0)
    plain = run_backtest(p, w, config=BacktestConfig(**FREE))
    braked = run_backtest(p, w, config=BacktestConfig(dd_brake_start=0.05, dd_brake_full=0.15,
                                                     dd_brake_floor=0.0, **FREE))
    assert braked.equity.min() > plain.equity.min()
    # The brake de-risks as losses mount, so the drawdown never reaches the
    # fully-off level; it should still have cut size deeply.
    assert braked.ledger["risk_scale"].min() < 0.2
    assert np.allclose(braked.equity.diff().iloc[1:], braked.ledger["net"].iloc[1:])


def test_circuit_breaker_trips_and_cools_down():
    p = _crash_panel()
    w = _const_weights(p, 1.0)
    res = run_backtest(p, w, config=BacktestConfig(cb_loss=0.10, cb_window=24, cb_cooldown=48, **FREE))
    assert res.circuit_breaker_trips >= 1
    flat = res.ledger["risk_scale"] == 0.0
    assert flat.sum() >= 48
    assert (res.positions[flat.to_numpy()] == 0).all().all()
