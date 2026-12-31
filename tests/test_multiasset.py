import numpy as np
import pandas as pd
import pytest

from quant.backtest.engine import BacktestConfig, run_backtest
from quant.multiasset.data import _close_stamp, crypto_daily
from quant.multiasset.strategies import RiskParityBook, StaticWeights, TrendOnRiskParity, weekly_decision_rows
from quant.risk.overlays import ExpectedShortfallLimit, PortfolioVolTarget

FREE = dict(fee_bps=0.0, slippage_k=0.0, assumed_funding_per_hour=0.0)


def _daily_panel(n=400, seed=0, cols=("A", "B", "C")):
    rng = np.random.default_rng(seed)
    idx = _close_stamp(pd.bdate_range("2020-01-01", periods=n))
    vols = np.linspace(0.005, 0.03, len(cols))
    c = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, vols, (n, len(cols))), axis=0)), index=idx, columns=cols)
    o = c.shift(1).fillna(c.iloc[0]) * (1 + rng.normal(0, 0.001, c.shape))
    return {"open": o, "high": np.maximum(o, c) * 1.002, "low": np.minimum(o, c) * 0.998, "close": c}


def test_close_stamp_handles_dst():
    s = _close_stamp(pd.DatetimeIndex(["2024-01-05", "2024-07-05"]))
    assert list(s.hour) == [21, 20]                  # 16:00 New York in winter / summer


def test_crypto_daily_uses_only_hours_before_the_close():
    closes = _close_stamp(pd.bdate_range("2024-03-04", periods=5))
    hours = pd.date_range("2024-03-01", "2024-03-12", freq="h", tz="UTC")
    px = pd.Series(np.arange(len(hours), dtype=float), index=hours)   # price = hour counter
    hourly = pd.DataFrame({"open": px, "high": px + 0.5, "low": px - 0.5, "close": px + 1, "volume": 1.0})
    d = crypto_daily(hourly, closes)
    for t, row in d.iterrows():
        last_bar = hourly[hourly.index + pd.Timedelta(hours=1) <= t].iloc[-1]
        assert row.close == last_bar.close                    # nothing after the 16:00 ET close
        assert row.open == hourly.loc[t - pd.Timedelta(hours=6), "open"]   # 10:00 ET session open
    # Monday's high/low span the weekend.
    mon = d.index[0]
    assert d.loc[mon, "low"] < hourly.loc["2024-03-02", "low"].max()


def test_weekly_rows_are_first_trading_day_and_causal():
    idx = _close_stamp(pd.bdate_range("2024-01-01", periods=30).drop(pd.Timestamp("2024-01-15")))
    first = weekly_decision_rows(idx)
    assert first[0] and idx[first][1].day_of_week == 0 and idx[first][2].day_of_week == 1  # Jan 15 holiday → Tue
    # Truncating the sample never changes earlier flags.
    assert (weekly_decision_rows(idx[:17]) == first[:17]).all()


def test_risk_parity_weights_inverse_to_vol_and_hits_target():
    p = _daily_panel()
    w = RiskParityBook(target_vol=0.10, min_obs=60, max_leverage=5).weights(p)
    last = w.iloc[-1]
    assert last["A"] > last["B"] > last["C"] > 0
    r = p["close"].pct_change().iloc[-120:]
    realised = np.sqrt(last @ r.cov() @ last * 252)
    assert realised == pytest.approx(0.10, rel=0.35)


def test_trend_long_flat_never_short_and_causal():
    p = _daily_panel(n=500, seed=3)
    s = TrendOnRiskParity(long_only=True, min_obs=60)
    w = s.weights(p)
    assert (w >= 0).all().all()
    cut = {k: v.iloc[:350] for k, v in p.items()}
    assert np.allclose(s.weights(cut).to_numpy(), w.iloc[:350].to_numpy())


def test_static_weights_and_engine_financing_reconcile():
    p = _daily_panel(n=60)
    w = StaticWeights({"A": 1.5, "B": -0.3}).weights(p)
    cash = pd.Series(0.04 / 252, index=p["close"].index)
    cfg = BacktestConfig(**FREE, short_fee_per_bar={"default": 0.01 / 252}, borrow_spread_per_bar=0.01 / 252)
    res = run_backtest(p, w, None, cfg, cash_rate=cash)
    led = res.ledger
    assert (led["financing"].iloc[10:] > 0).all()
    assert np.allclose(res.equity.diff().iloc[1:], led["net"].iloc[1:])
    # roughly 0.5 × (4% + 1%) + 0.3 × 1% per year
    eq = res.equity.mean()
    assert led["financing"].sum() / eq * 252 / len(led) == pytest.approx(0.5 * 0.05 + 0.3 * 0.01, rel=0.25)


def test_per_asset_fees():
    p = _daily_panel(n=30)
    w = StaticWeights({"A": 0.5, "C": 0.5}).weights(p)
    res = run_backtest(p, w, None, BacktestConfig(fee_bps={"default": 1.0, "C": 20.0}, slippage_k=0.0,
                                                   assumed_funding_per_hour=0.0))
    first = res.trades.groupby("asset").first()
    assert first.loc["C", "fee"] / first.loc["A", "fee"] == pytest.approx(20.0, rel=0.05)


def test_overlays_daily_mode():
    p = _daily_panel(n=300)
    w = StaticWeights({"A": 1.0, "C": 1.0}).weights(p)
    vt = PortfolioVolTarget(target=0.05, hour=None, periods_per_year=252, min_history=30)(w, p)
    assert vt.iloc[-1].abs().sum() < 2.0 and vt.iloc[-1].abs().sum() > 0
    es = ExpectedShortfallLimit(limit=0.005, window_days=252, hour=None)(w, p)
    assert es.iloc[-1].abs().sum() < w.iloc[-1].abs().sum()
