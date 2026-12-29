"""Invariant tests for quant/backtest/engine.py."""
import numpy as np
import pandas as pd
import pytest

from quant.backtest.engine import BacktestConfig, run_backtest

FREE = dict(fee_bps=0.0, slippage_k=0.0, assumed_funding_per_hour=0.0)


def _panel(closes: dict, start="2024-01-01", spread=0.01, seed=None):
    """Bars where open = previous close; high/low bracket open and close."""
    idx = pd.date_range(start, periods=len(next(iter(closes.values()))), freq="h", tz="UTC")
    C = pd.DataFrame(closes, index=idx, dtype="float64")
    O = C.shift(1).fillna(C.iloc[0])
    H = np.maximum(O, C) * (1 + spread)
    L = np.minimum(O, C) * (1 - spread)
    return {"open": O, "high": H, "low": L, "close": C}


def _random_panel(n=500, assets=("A", "B", "C"), seed=0):
    rng = np.random.default_rng(seed)
    closes = {a: 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n))) for a in assets}
    p = _panel(closes)
    # make opens differ from previous closes so gap P&L is exercised
    p["open"] = p["open"] * (1 + rng.normal(0, 0.002, (n, len(assets))))
    p["high"] = np.maximum(p["high"], p["open"])
    p["low"] = np.minimum(p["low"], p["open"])
    return p


def _random_weights(panel, seed=1, scale=0.6):
    rng = np.random.default_rng(seed)
    C = panel["close"]
    return pd.DataFrame(rng.uniform(-scale, scale, C.shape), index=C.index, columns=C.columns)


def test_pnl_reconciles_exactly_with_all_costs_on():
    p = _random_panel()
    rng = np.random.default_rng(3)
    funding = pd.DataFrame(rng.normal(1e-5, 2e-5, p["close"].shape), index=p["close"].index,
                           columns=p["close"].columns)
    res = run_backtest(p, _random_weights(p), funding, BacktestConfig(max_gross=10))
    eq = res.equity
    assert np.allclose(eq.diff().iloc[1:], res.ledger["net"].iloc[1:], atol=1e-6)
    assert eq.iloc[-1] - 100_000 == pytest.approx(res.ledger["net"].sum(), abs=1e-6)
    assert res.ledger["fees"].sum() > 0 and res.ledger["slippage"].sum() > 0
    assert np.isclose(res.trades["fee"].sum(), res.ledger["fees"].sum())


def test_execution_is_lagged_one_bar():
    # Price jumps +10% on bar 5. A weight decided AT bar 5 must not capture it.
    closes = [100.0] * 5 + [110.0] * 5
    p = _panel({"A": closes}, spread=0.0)
    w = pd.DataFrame({"A": 0.0}, index=p["close"].index)
    w.iloc[5:] = 1.0
    res = run_backtest(p, w, config=BacktestConfig(**FREE))
    assert res.equity.iloc[-1] == pytest.approx(100_000)
    # Decided one bar earlier (at bar 4), it does capture the jump.
    w.iloc[4] = 1.0
    res = run_backtest(p, w, config=BacktestConfig(**FREE))
    assert res.equity.iloc[-1] == pytest.approx(110_000)


def test_short_profits_when_price_falls():
    p = _panel({"A": np.linspace(100, 80, 50)}, spread=0.0)
    w = pd.DataFrame({"A": -1.0}, index=p["close"].index)
    res = run_backtest(p, w, config=BacktestConfig(**FREE))
    assert res.equity.iloc[-1] > 100_000


@pytest.mark.parametrize("side, rate, sign", [(1.0, 1e-4, -1), (-1.0, 1e-4, +1),
                                              (1.0, -1e-4, +1), (-1.0, -1e-4, -1)])
def test_funding_sign(side, rate, sign):
    p = _panel({"A": [100.0] * 20}, spread=0.0)
    w = pd.DataFrame({"A": side}, index=p["close"].index)
    funding = pd.DataFrame({"A": rate}, index=p["close"].index)
    res = run_backtest(p, w, funding, BacktestConfig(fee_bps=0, slippage_k=0))
    assert np.sign(res.equity.iloc[-1] - 100_000) == sign
    # Decision at bar 0 fills at bar 1; funding is charged on bars 1..19. Hourly
    # rebalancing to target compounds it slightly, hence the 1% tolerance.
    assert abs(res.equity.iloc[-1] - 100_000) == pytest.approx(19 * 100_000 * 1e-4, rel=1e-2)


def test_assumed_funding_share_reported():
    p = _panel({"A": [100.0] * 20}, spread=0.0)
    w = pd.DataFrame({"A": 1.0}, index=p["close"].index)
    funding = pd.DataFrame({"A": np.nan}, index=p["close"].index)
    funding.iloc[10:] = 1e-5
    res = run_backtest(p, w, funding, BacktestConfig(fee_bps=0, slippage_k=0,
                                                     assumed_funding_per_hour=1e-5))
    assert res.assumed_funding_share == pytest.approx(9 / 19, rel=1e-3)


def test_gross_leverage_is_capped():
    p = _random_panel()
    w = pd.DataFrame(3.0, index=p["close"].index, columns=p["close"].columns)
    res = run_backtest(p, w, config=BacktestConfig(max_gross=1.5, **FREE))
    assert res.weights.abs().sum(axis=1).max() <= 1.5 + 1e-9


def test_no_trading_before_an_asset_has_prices():
    p = _random_panel()
    for k in p:
        p[k].iloc[:100, 0] = np.nan          # asset A lists at bar 100
    w = pd.DataFrame(0.3, index=p["close"].index, columns=p["close"].columns)
    res = run_backtest(p, w, config=BacktestConfig(**FREE))
    assert (res.positions.iloc[:100, 0] == 0).all()
    assert (res.positions.iloc[101:, 0] != 0).all()
    assert np.isfinite(res.equity).all()


def test_liquidation_closes_everything_and_stops_trading():
    # 2× long into a −55% crash: equity would go negative, far below 5% margin.
    closes = [100.0] * 10 + [45.0] * 10
    p = _panel({"A": closes}, spread=0.0)
    w = pd.DataFrame({"A": 2.0}, index=p["close"].index)   # 2× long
    res = run_backtest(p, w, config=BacktestConfig(max_gross=2.0, **FREE))
    assert res.liquidated_at == p["close"].index[10]
    assert (res.positions.iloc[10:] == 0).all().all()
    assert res.equity.iloc[-1] < 100_000 * 0.25
    assert np.allclose(res.equity.diff().iloc[1:], res.ledger["net"].iloc[1:])


def test_no_look_ahead_perturbing_the_future_never_changes_the_past():
    p = _random_panel(n=400)
    w = _random_weights(p)
    base = run_backtest(p, w)
    cut = 250
    p2 = {k: v.copy() for k, v in p.items()}
    for k in p2:
        p2[k].iloc[cut:] *= 1.5                     # rewrite the future
    w2 = w.copy()
    w2.iloc[cut:] = -w2.iloc[cut:]
    alt = run_backtest(p2, w2)
    # Everything strictly before the cut is identical.
    pd.testing.assert_series_equal(base.equity.iloc[:cut], alt.equity.iloc[:cut])
    pd.testing.assert_frame_equal(base.positions.iloc[:cut], alt.positions.iloc[:cut])


def test_liquidated_account_is_floored_at_zero():
    closes = [100.0] * 10 + [30.0] * 10          # −70% gap at 2× long: equity would go negative
    p = _panel({"A": closes}, spread=0.0)
    w = pd.DataFrame({"A": 2.0}, index=p["close"].index)
    res = run_backtest(p, w, config=BacktestConfig(max_gross=2.0, **FREE))
    assert res.liquidated_at is not None
    assert res.equity.min() == 0.0
    assert np.allclose(res.equity.diff().iloc[1:], res.ledger["net"].iloc[1:])
