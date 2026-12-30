"""Tests for quant/sleeves/core_neutral — neutrality, causality, leakage, signal recovery."""
import numpy as np
import pandas as pd
import pytest

from quant.sleeves.core_neutral import (BayesDLMXS, BayesPooledXS, XSMomentum, neutralise,
                                        weekly_dataset)


def _panel(n_days=500, n_assets=8, seed=0, momentum_effect=0.0):
    """
    Daily-driven synthetic panel at hourly resolution. With momentum_effect > 0,
    a coin's next-week excess return depends on its trailing 4-week excess return.
    """
    rng = np.random.default_rng(seed)
    assets = [f"C{i}" for i in range(n_assets)]
    mkt = rng.normal(0, 0.03, n_days)
    idio = rng.normal(0, 0.03, (n_days, n_assets))
    r = np.zeros((n_days, n_assets))
    for d in range(n_days):
        drift = 0.0
        if momentum_effect and d >= 35:
            past = r[d - 35:d - 7].sum(axis=0)
            past = past - past.mean()
            drift = momentum_effect * past / 7.0
        r[d] = mkt[d] + idio[d] + drift
    daily_close = 100 * np.exp(np.cumsum(r, axis=0))
    days = pd.date_range("2021-01-03", periods=n_days, freq="D", tz="UTC")
    hourly = pd.date_range(days[0], days[-1] + pd.Timedelta(hours=23), freq="h", tz="UTC")
    C = pd.DataFrame(np.repeat(daily_close, 24, axis=0), index=hourly, columns=assets)
    O = C.shift(1).fillna(C.iloc[0])
    return {"open": O, "high": np.maximum(O, C) * 1.001, "low": np.minimum(O, C) * 0.999,
            "close": C, "volume": C * 0 + 1000.0}


def test_neutralise_removes_dollar_and_beta_exposure():
    rng = np.random.default_rng(1)
    w, beta = rng.normal(size=8), rng.uniform(0.5, 1.5, 8)
    live = np.ones(8, bool)
    live[0] = False
    out = neutralise(w, beta, live)
    assert out[0] == 0.0
    assert abs(out.sum()) < 1e-12 and abs(out @ beta) < 1e-12


@pytest.mark.parametrize("strategy", [XSMomentum(), BayesDLMXS()])
def test_weights_are_market_neutral_and_weekly(strategy):
    p = _panel()
    w = strategy.weights(p)
    ds = weekly_dataset(p, None)
    rows = w.loc[ds["index"]]
    active = rows.abs().sum(axis=1) > 0
    assert active.sum() > 20
    assert rows[active].sum(axis=1).abs().max() < 1e-9                  # dollar neutral
    assert np.allclose(rows[active].abs().sum(axis=1), 1.0)              # unit gross
    changes = w.diff().abs().sum(axis=1)
    changed = w.index[changes > 1e-12]
    assert set(zip(changed.day_of_week, changed.hour)) <= {(6, 23)}       # Sunday decision bar only


@pytest.mark.parametrize("make", [XSMomentum, BayesDLMXS])
def test_weights_are_causal(make):
    p = _panel(n_days=300)
    base = make().weights(p)
    cut = 24 * 220
    p2 = {k: v.copy() for k, v in p.items()}
    for k in ("open", "high", "low", "close"):
        p2[k].iloc[cut:] = p2[k].iloc[cut:] * np.linspace(1, 3, len(p2[k]) - cut)[:, None] ** np.arange(1, 9)
    alt = make().weights(p2)
    pd.testing.assert_frame_equal(base.iloc[:cut], alt.iloc[:cut])


def test_pooled_fit_never_sees_outcomes_past_the_cutoff():
    p = _panel(n_days=300)
    cut = p["close"].index[24 * 200]
    train = {k: v[v.index < cut] for k, v in p.items()}
    ds = weekly_dataset(train, None)
    last_target = ds["target"].dropna(how="all").index.max()
    assert last_target + pd.Timedelta(days=7) <= cut                    # realised before the cut
    s = BayesPooledXS()
    s.fit(train)
    p2 = {k: v.copy() for k, v in p.items()}
    for k in ("open", "high", "low", "close"):
        p2[k].iloc[24 * 200:] *= 5
    s2 = BayesPooledXS()
    s2.fit({k: v[v.index < cut] for k, v in p2.items()})
    assert np.allclose(s.model.pool.m, s2.model.pool.m)


def test_bayes_models_recover_a_planted_momentum_signal():
    p = _panel(n_days=900, momentum_effect=0.15, seed=3)
    ds = weekly_dataset(p, None)
    dlm = BayesDLMXS(threshold=0.5, cost=0.0)
    dlm.weights(p)
    fc = dlm.forecast_log[-1]
    tgt = ds["target"]
    ic = fc.corrwith(tgt, axis=1, method="spearman").dropna()
    assert ic.iloc[40:].mean() > 0.05                                  # forecasts rank winners above losers

    split = p["close"].index[24 * 600]
    pooled = BayesPooledXS()
    pooled.fit({k: v[v.index < split] for k, v in p.items()})
    assert pooled.model.pool.m[0] > 0                                  # positive momentum coefficient


def test_no_signal_means_mostly_hold():
    p = _panel(n_days=600, momentum_effect=0.0, seed=4)
    s = BayesDLMXS(threshold=0.6, cost=0.003)
    w = s.weights(p)
    ds = weekly_dataset(p, None)
    active = (w.loc[ds["index"]].abs().sum(axis=1) > 0).mean()
    assert active < 0.5                                                # pure noise → the hold zone dominates
