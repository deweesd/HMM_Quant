"""Pre-registered stop rules (docs/PAPER_TRADING_RULES.md) as pure functions."""
import numpy as np
import pandas as pd

from quant.paper import rules as R
from quant.paper.config import RULES


def _series(returns, start=100_000.0):
    return pd.Series(start * np.cumprod(np.r_[1.0, 1 + np.asarray(returns)]))


def codes(b):
    return {c for _, c, _ in b}


def test_thresholds_match_preregistration():
    assert (RULES.dd_warn, RULES.dd_kill, RULES.vol_kill, RULES.te_warn, RULES.te_halt,
            RULES.gap3m_warn, RULES.gap_kill, RULES.cost_kill) == (-0.10, -0.13, 0.12, 0.010, 0.015, -0.01, -0.02, 0.008)
    assert (RULES.vol_window, RULES.te_window, RULES.cost_min_sessions) == (63, 63, 63)


def test_quiet_book_has_no_breaches():
    m = _series(np.random.default_rng(0).normal(2e-4, 0.004, 120))
    assert R.evaluate(m, m.copy(), 100_000.0, 50.0) == []


def test_drawdown_warn_and_kill():
    m = _series([0.0] * 5 + [-0.105])
    assert codes(R.evaluate(m, m, 100_000.0, 0)) == {"dd_warn"}
    m = _series([0.0] * 5 + [-0.135])
    assert codes(R.evaluate(m, m, 100_000.0, 0)) == {"dd_kill"}


def test_drawdown_uses_start_equity_as_first_peak():
    m = pd.Series([88_000.0, 88_000.0])
    assert "dd_warn" in codes(R.evaluate(m, m, 100_000.0, 0))


def test_vol_kill_needs_63_returns():
    rng = np.random.default_rng(1)
    hi = rng.normal(0, 0.012, 62)                 # ~19% annualised
    m = _series(hi)
    assert "vol_kill" not in codes(R.evaluate(m, m, 100_000.0, 0))
    m = _series(np.r_[hi, 0.01, -0.01])
    assert "vol_kill" in codes(R.evaluate(m, m, m.iloc[0], 0))


def test_tracking_error_warn_and_halt():
    base = np.full(100, 2e-4)
    shadow = _series(base)
    alt = np.tile([1.0, -1.0], 50)
    for daily, code in ((0.0008, "te_warn"), (0.0011, "te_halt")):       # ≈1.27% and ≈1.75% annualised
        m = _series(base + daily * alt)
        te = R.tracking_error(m, shadow, 63)
        assert (te >= 0.015) == (code == "te_halt") and te >= 0.010
        assert code in codes(R.evaluate(m, shadow, 100_000.0, 0))


def test_gap_kill_and_3m_warn():
    shadow = _series([0.0] * 80)
    m = _series([0.0] * 79 + [-0.021])
    got = codes(R.evaluate(m, shadow, 100_000.0, 0))
    assert "gap_kill" in got and "gap3m_warn" in got


def test_cost_kill_only_after_63_sessions():
    m = _series([0.0] * 40)
    assert "cost_kill" not in codes(R.evaluate(m, m, 100_000.0, 5_000.0))
    m = _series([0.0] * 126)
    # 0.9%/yr of 100k over 126 sessions = 450
    assert "cost_kill" in codes(R.evaluate(m, m, 100_000.0, 460.0))
    assert "cost_kill" not in codes(R.evaluate(m, m, 100_000.0, 350.0))
