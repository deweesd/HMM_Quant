"""Shared brake / band helpers used by both the backtest engine and the live paper trader."""
import numpy as np

from quant.backtest.engine import BacktestConfig, band_hold, risk_scale


def _cfg(**kw):
    base = dict(dd_brake_start=0.08, dd_brake_full=0.20, dd_brake_floor=0.25, cb_loss=0.06, cb_window=5, cb_cooldown=10)
    base.update(kw)
    return BacktestConfig(**base)


def test_no_drawdown_full_size():
    s, fu, t = risk_scale(_cfg(), 10, 100.0, 100.0, 100.0, -1)
    assert (s, fu, t) == (1.0, -1, False)


def test_brake_linear_between_start_and_full():
    # dd = 14% → halfway between 8% and 20% → 1 − 0.5·0.75
    s, _, _ = risk_scale(_cfg(), 10, 86.0, 100.0, 90.0, -1)
    assert np.isclose(s, 0.625)


def test_brake_floor_beyond_full():
    s, _, _ = risk_scale(_cfg(cb_loss=None), 10, 70.0, 100.0, None, -1)
    assert np.isclose(s, 0.25)


def test_circuit_breaker_trips_and_cools_down():
    cfg = _cfg(dd_brake_start=None)
    s, fu, t = risk_scale(cfg, 10, 93.0, 100.0, 100.0, -1)      # −7% over window
    assert (s, fu, t) == (0.0, 20, True)
    s, fu, t = risk_scale(cfg, 15, 100.0, 100.0, 100.0, fu)     # still cooling down
    assert (s, fu, t) == (0.0, 20, False)
    s, fu, t = risk_scale(cfg, 21, 100.0, 100.0, 100.0, fu)     # released
    assert (s, t) == (1.0, False)


def test_circuit_breaker_needs_a_reference():
    s, _, t = risk_scale(_cfg(dd_brake_start=None), 3, 50.0, 100.0, None, -1)
    assert (s, t) == (1.0, False)


def test_band_holds_small_moves_but_not_exits():
    target = np.array([0.30, 0.0, 0.10, 0.25])
    current = np.array([0.29, 0.01, 0.15, 0.0])
    assert band_hold(target, current, 0.02).tolist() == [True, False, False, False]
