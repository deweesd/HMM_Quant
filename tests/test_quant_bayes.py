"""Tests for quant/bayes — correctness on synthetic data with known answers."""
import numpy as np
import pytest

from quant.bayes.calibration import coverage, ks_uniform
from quant.bayes.conjugate import BayesLinearRegression
from quant.bayes.decision import decide
from quant.bayes.dlm import DynamicRegression
from quant.bayes.pooled import PooledBayesRegression

RNG = np.random.default_rng(0)


def _data(n, beta, noise=0.02, rng=RNG):
    X = rng.normal(size=(n, len(beta)))
    return X, X @ np.asarray(beta) + rng.normal(0, noise, n)


# ── conjugate regression ──────────────────────────────────────────────────────

def test_recovers_true_coefficients():
    beta = [0.01, -0.005, 0.0]
    X, y = _data(5000, beta)
    post = BayesLinearRegression().fit(X, y)
    assert np.allclose(post.m, beta, atol=1e-3)
    assert np.sqrt(post.sigma2) == pytest.approx(0.02, rel=0.05)


def test_coefficient_uncertainty_shrinks_with_more_data():
    # Total predictive spread also contains the noise estimate, which a small
    # sample can understate by chance; coefficient uncertainty must shrink.
    beta = [0.01, 0.0]
    small = BayesLinearRegression().fit(*_data(50, beta))
    big = BayesLinearRegression().fit(*_data(5000, beta))
    assert np.trace(big.V) * big.sigma2 < np.trace(small.V) * small.sigma2


def test_predictive_intervals_are_calibrated():
    beta = [0.01, -0.01, 0.005]
    rng = np.random.default_rng(1)
    X, y = _data(400, beta, rng=rng)
    Xt, yt = _data(4000, beta, rng=rng)
    post = BayesLinearRegression().fit(X, y)
    mean, scale, dof = post.predict(Xt)
    assert coverage(yt, mean, scale, dof, 0.9) == pytest.approx(0.9, abs=0.03)
    assert ks_uniform(yt, mean, scale, np.full_like(mean, dof)) > 0.01


def test_prior_shrinks_toward_zero_with_little_data():
    X, y = _data(5, [0.05])
    weak = BayesLinearRegression(prior_scale=100.0).fit(X, y).m[0]
    strong = BayesLinearRegression(prior_scale=0.01).fit(X, y).m[0]
    assert abs(strong) < abs(weak)


def test_evidence_prefers_the_true_model():
    rng = np.random.default_rng(2)
    X, y = _data(500, [0.01, 0.0], rng=rng)
    ev_true = BayesLinearRegression().fit(X[:, :1], y).log_evidence
    junk = np.column_stack([X[:, :1], rng.normal(size=(500, 8))])
    ev_junk = BayesLinearRegression().fit(junk, y).log_evidence
    assert ev_true > ev_junk                       # Occam: extra noise features are penalised


def test_ignores_missing_rows():
    X, y = _data(200, [0.01])
    y[:20] = np.nan
    assert BayesLinearRegression().fit(X, y).n == 180


# ── pooling ───────────────────────────────────────────────────────────────────

def test_pooling_is_strong_when_assets_share_coefficients():
    rng = np.random.default_rng(3)
    data = {f"A{i}": _data(300, [0.01, -0.005], rng=rng) for i in range(6)}
    m = PooledBayesRegression().fit(data)
    assert m.kappa >= 100


def test_pooling_is_weak_when_assets_differ():
    rng = np.random.default_rng(4)
    data = {f"A{i}": _data(2000, [0.03 * (-1) ** i, 0.02 * i], noise=0.01, rng=rng) for i in range(6)}
    m = PooledBayesRegression().fit(data)
    assert m.kappa <= 10
    assert m.assets["A0"].m[0] == pytest.approx(0.03, abs=0.005)


def test_short_history_asset_is_pulled_toward_the_pool():
    rng = np.random.default_rng(5)
    data = {f"A{i}": _data(1000, [0.01], rng=rng) for i in range(5)}
    Xs, _ = _data(15, [0.01], rng=rng)
    data["NEW"] = (Xs, Xs @ np.array([0.08]) + rng.normal(0, 0.02, 15))   # noisy, extreme
    m = PooledBayesRegression().fit(data)
    own = BayesLinearRegression(prior_scale=100.0).fit(*data["NEW"]).m[0]
    assert abs(m.assets["NEW"].m[0] - m.pool.m[0]) < abs(own - m.pool.m[0])


def test_unknown_asset_uses_pooled_fit():
    rng = np.random.default_rng(6)
    m = PooledBayesRegression().fit({"A": _data(200, [0.01], rng=rng), "B": _data(200, [0.01], rng=rng)})
    x = np.array([[1.0]])
    assert m.predict("ZZZ", x)[0][0] == pytest.approx(m.pool.predict(x)[0][0])


# ── dynamic regression ────────────────────────────────────────────────────────

def test_dlm_tracks_a_drifting_coefficient_better_than_static():
    rng = np.random.default_rng(7)
    T = 3000
    beta_t = np.concatenate([np.full(1500, 0.02), np.full(1500, -0.02)])     # sign flips mid-way
    X = rng.normal(size=(T, 1))
    y = X[:, 0] * beta_t + rng.normal(0, 0.01, T)
    drift = DynamicRegression(1, discount=0.98).run(X, y)
    static = DynamicRegression(1, discount=1.0).run(X, y)
    late = slice(2000, None)
    err_d = np.nanmean((drift.mean[late] - y[late]) ** 2)
    err_s = np.nanmean((static.mean[late] - y[late]) ** 2)
    assert err_d < err_s
    assert drift.coef[-1, 0] == pytest.approx(-0.02, abs=0.005)


def test_dlm_forecasts_are_causal():
    rng = np.random.default_rng(8)
    X = rng.normal(size=(500, 2))
    y = X @ np.array([0.01, 0.0]) + rng.normal(0, 0.01, 500)
    a = DynamicRegression(2, discount=0.99).run(X, y)
    X2, y2 = X.copy(), y.copy()
    X2[301:] *= 5                                        # features are known at forecast time...
    y2[300:] = -y2[300:] * 10                            # ...outcomes are not
    b = DynamicRegression(2, discount=0.99).run(X2, y2)
    assert np.allclose(a.mean[:301], b.mean[:301])      # row 300's forecast predates its outcome


def test_dlm_forecast_is_calibrated_once_warmed_up():
    rng = np.random.default_rng(9)
    X = rng.normal(size=(4000, 2))
    y = X @ np.array([0.01, -0.01]) + rng.normal(0, 0.02, 4000)
    f = DynamicRegression(2, discount=1.0).run(X, y)
    s = slice(500, None)
    assert coverage(y[s], f.mean[s], f.scale[s], f.dof[s], 0.9) == pytest.approx(0.9, abs=0.03)


def test_dlm_skips_missing_observations():
    rng = np.random.default_rng(10)
    X = rng.normal(size=(100, 1))
    y = X[:, 0] * 0.01
    y[40:60] = np.nan
    f = DynamicRegression(1).run(X, y)
    assert np.isfinite(f.mean).all() and np.isfinite(f.coef).all()


def test_dlm_rejects_bad_discount():
    with pytest.raises(ValueError):
        DynamicRegression(1, discount=1.5)


# ── decision rule ─────────────────────────────────────────────────────────────

def test_decide_holds_when_uncertain_and_acts_when_confident():
    mean = np.array([0.01, 0.01, -0.01, 0.0005])
    scale = np.array([0.002, 0.10, 0.002, 0.002])
    sig, size, p_up, p_down = decide(mean, scale, np.full(4, 30.0), cost=0.001, threshold=0.6)
    assert list(sig) == [1, 0, -1, 0]            # confident long, uncertain → hold, confident short, below cost → hold
    assert size[0] > 0 and size[1] == 0 and size[2] > 0 and size[3] == 0


def test_decide_size_is_capped_and_grows_with_edge():
    sig, size, *_ = decide(np.array([0.005, 0.02]), np.array([0.01, 0.01]), np.array([50.0, 50.0]),
                           cost=0.0, threshold=0.55, kelly_fraction=0.25, max_abs=1.0)
    assert size[1] >= size[0] and size.max() <= 1.0


def test_costs_widen_the_hold_zone():
    m, s, d = np.array([0.003]), np.array([0.01]), np.array([50.0])
    assert decide(m, s, d, cost=0.0, threshold=0.6)[0][0] == 1
    assert decide(m, s, d, cost=0.002, threshold=0.6)[0][0] == 0
