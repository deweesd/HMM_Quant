"""Tests for quant/research — metrics, walk-forward, baseline causality."""
import numpy as np
import pandas as pd
import pytest

from quant.backtest.engine import BacktestConfig
from quant.research import metrics
from quant.research.baselines import EqualWeightLong, TimeSeriesMomentum
from quant.research.walkforward import make_folds, walk_forward


def _panel(n=24 * 400, assets=("A", "B", "C"), seed=0, drift=0.0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=n, freq="h", tz="UTC")
    C = pd.DataFrame({a: 100 * np.exp(np.cumsum(rng.normal(drift, 0.005, n))) for a in assets}, index=idx)
    O = C.shift(1).fillna(C.iloc[0])
    return {"open": O, "high": np.maximum(O, C) * 1.002, "low": np.minimum(O, C) * 0.998, "close": C}


# ── metrics ───────────────────────────────────────────────────────────────────

def test_summary_on_known_curve():
    idx = pd.date_range("2024-01-01", periods=8767, freq="h", tz="UTC")   # one year
    eq = pd.Series(np.linspace(100, 110, len(idx)), index=idx)
    s = metrics.summary(eq)
    assert s["total_return_pct"] == pytest.approx(10.0)
    assert s["cagr_pct"] == pytest.approx(10.0, rel=1e-3)
    assert s["max_drawdown_pct"] == 0.0
    assert s["years"] == pytest.approx(1.0, rel=1e-3)


def test_drawdown():
    eq = pd.Series([100, 120, 90, 130.0])
    assert metrics.drawdown(eq).min() == pytest.approx(-0.25)


def test_deflated_sharpe_penalises_many_trials():
    rng = np.random.default_rng(0)
    r = pd.Series(rng.normal(0.0005, 0.01, 2000))
    one = metrics.deflated_sharpe_ratio(r, n_trials=1)
    many = metrics.deflated_sharpe_ratio(r, n_trials=100)
    assert 0 <= many < one <= 1


def test_deflated_sharpe_of_noise_is_not_significant():
    rng = np.random.default_rng(1)
    r = pd.Series(rng.normal(0, 0.01, 5000))
    assert metrics.deflated_sharpe_ratio(r, n_trials=20) < 0.95


# ── walk-forward ──────────────────────────────────────────────────────────────

def test_folds_do_not_overlap_and_respect_embargo():
    idx = pd.date_range("2022-01-01", periods=24 * 800, freq="h", tz="UTC")
    folds = make_folds(idx, train="365D", test="90D", embargo="24h")
    assert len(folds) >= 4
    for f in folds:
        assert f.test_start - f.train_end == pd.Timedelta("24h")
    for a, b in zip(folds, folds[1:]):
        assert b.test_start >= a.test_end           # test windows never overlap


def test_walk_forward_only_trades_out_of_sample_and_reconciles():
    p = _panel()
    wf = walk_forward(EqualWeightLong(), p, train="180D", test="60D",
                      config=BacktestConfig(rebalance_band=0.02))
    first_test = wf.folds[0].test_start
    assert (wf.backtest.positions[wf.backtest.positions.index < first_test] == 0).all().all()
    assert wf.oos_equity.index[0] >= first_test
    led = wf.backtest.ledger
    assert np.allclose(wf.backtest.equity.diff().iloc[1:], led["net"].iloc[1:])


class _Recorder:
    """Records the train windows it is fit on."""
    name = "recorder"

    def __init__(self):
        self.seen = []

    def fit(self, panel, funding=None):
        self.seen.append(panel["close"].index.max())

    def weights(self, panel, funding=None):
        return pd.DataFrame(0.0, index=panel["close"].index, columns=panel["close"].columns)


def test_fit_never_sees_test_data():
    p = _panel()
    rec = _Recorder()
    wf = walk_forward(rec, p, train="180D", test="60D")
    for last_seen, fold in zip(rec.seen, wf.folds):
        assert last_seen < fold.train_end <= fold.test_start


# ── baselines: causality ──────────────────────────────────────────────────────

@pytest.mark.parametrize("strategy", [EqualWeightLong(), TimeSeriesMomentum()])
def test_baseline_weights_are_causal(strategy):
    p = _panel(n=24 * 120)
    base = strategy.weights(p)
    cut = 24 * 90
    p2 = {k: v.copy() for k, v in p.items()}
    for k in p2:
        p2[k].iloc[cut:] = p2[k].iloc[cut:] * np.linspace(0.5, 2.0, len(p2[k]) - cut)[:, None]
    alt = strategy.weights(p2)
    pd.testing.assert_frame_equal(base.iloc[:cut], alt.iloc[:cut])


def test_momentum_goes_long_uptrend_short_downtrend():
    n = 24 * 90
    idx = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    rng = np.random.default_rng(0)
    up = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.003, n)))
    down = 100 * np.exp(np.cumsum(rng.normal(-0.0005, 0.003, n)))
    C = pd.DataFrame({"UP": up, "DOWN": down}, index=idx)
    w = TimeSeriesMomentum().weights({"close": C})
    assert w["UP"].iloc[-1] > 0 and w["DOWN"].iloc[-1] < 0
    # decisions only change at the daily decision bar
    changes = w.diff().abs().sum(axis=1)
    assert set(w.index[changes > 0].hour) <= {23}


def test_equal_weight_sums_to_one_once_assets_are_live():
    p = _panel(n=24 * 10)
    w = EqualWeightLong().weights(p)
    assert w.iloc[-1].sum() == pytest.approx(1.0)


def test_rebalance_band_cuts_turnover():
    from quant.backtest.engine import run_backtest
    p = _panel(n=24 * 60)
    w = EqualWeightLong().weights(p)
    loose = run_backtest(p, w, config=BacktestConfig(rebalance_band=0.05))
    tight = run_backtest(p, w, config=BacktestConfig(rebalance_band=0.0))
    assert len(loose.trades) < len(tight.trades)


# ── HMM port ──────────────────────────────────────────────────────────────────

def test_forward_filter_is_causal_and_normalised():
    from hmmlearn.hmm import GaussianHMM
    from quant.research.hmm_regime import forward_filter
    rng = np.random.default_rng(0)
    X = np.concatenate([rng.normal(-1, 0.3, (300, 2)), rng.normal(1, 0.3, (300, 2))])
    m = GaussianHMM(2, random_state=0, n_iter=20).fit(X)
    p = forward_filter(m, X)
    assert np.allclose(p.sum(axis=1), 1.0)
    X2 = X.copy()
    X2[400:] = -X2[400:]
    p2 = forward_filter(m, X2)
    assert np.allclose(p[:400], p2[:400])            # future data never changes the past


def test_hmm_regime_weights_are_causal():
    from quant.research.hmm_regime import HMMRegime
    p = _panel(n=24 * 120, assets=("A", "B"))
    rng = np.random.default_rng(5)
    p["volume"] = pd.DataFrame(rng.uniform(100, 200, p["close"].shape), index=p["close"].index,
                               columns=p["close"].columns)
    s = HMMRegime(n_states=3, n_iter=10)
    train = {k: v.iloc[: 24 * 80] for k, v in p.items()}
    s.fit(train)
    base = s.weights(p)
    cut = 24 * 100
    p2 = {k: v.copy() for k, v in p.items()}
    for k in ("close", "high", "low", "open"):
        p2[k].iloc[cut:] *= 1.7
    alt = s.weights(p2)
    pd.testing.assert_frame_equal(base.iloc[:cut], alt.iloc[:cut])
    assert (base.sum(axis=1) <= 1.0 + 1e-9).all() and (base >= 0).all().all()
