"""
quant/sleeves/core_neutral.py
─────────────────────────────
Market-neutral core sleeve: forecast each coin's next-week return RELATIVE to
the cross-section, go long the expected winners and short the expected
losers, then neutralise so the book carries no net dollar or market (beta)
exposure.

Timing
──────
Decisions are made weekly at the Sunday daily close (the bar opening 23:00
UTC). Features use daily closes up to and including that day. The target for
decision week t is realised at t + 7 days, so a training row is only usable
once that date has passed — rows whose outcome falls after the training
cut-off are dropped (the panel handed to fit() simply has no prices there).

Features (each z-scored across live coins every week, winsorised at ±3)
───────────────────────────────────────────────────────────────────────
  mom_4w    28-day return            (cross-sectional momentum)
  ret_1w    7-day return             (short-term reversal / momentum)
  vol_4w    28-day daily-return std  (low-volatility effect)
  fund_4w   28-day mean funding rate (carry; 0 where no funding history)

Strategies
──────────
  XSMomentum     baseline: weights ∝ z(mom_4w), no model
  BayesPooledXS  pooled Bayesian regression, refit on each training window
  BayesDLMXS     pooled dynamic regression updated weekly (causal online)

The Bayesian versions trade through quant.bayes.decision.decide: a coin is
only held when P(excess return beats the cost hurdle) clears the threshold.
"""

from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from quant.bayes.decision import decide
from quant.bayes.dlm import DynamicRegression
from quant.bayes.pooled import PooledBayesRegression

FEATURES = ["mom_4w", "ret_1w", "vol_4w", "fund_4w"]
DECISION_HOUR, DECISION_DOW = 23, 6           # Sunday, bar opening 23:00 UTC
MIN_HISTORY_DAYS = 60
MIN_LIVE = 4
BETA_DAYS = 90

# Priors, set a priori for weekly excess returns of a few percent:
# noise sd ≈ 7% (var 0.005); coefficient sd ≈ 0.7% per z-unit.
NOISE_VAR = 0.005
COEF_SCALE = 0.01                              # coefficient var in units of noise var

# Decision rule: round-trip fee + slippage on a typical weekly rebalance.
COST_HURDLE = 0.0015
THRESHOLD = 0.55


def _xs_z(df: pd.DataFrame, live: pd.DataFrame) -> pd.DataFrame:
    x = df.where(live)
    z = x.sub(x.mean(axis=1), axis=0).div(x.std(axis=1).replace(0, np.nan), axis=0)
    return z.clip(-3, 3)


def weekly_dataset(panel: dict, funding: Optional[pd.DataFrame]) -> dict:
    """
    Weekly decision rows: z-scored features, live mask, realised next-week
    excess return (target), trailing betas. Index = decision bar timestamps.
    """
    C = panel["close"].ffill()
    daily = C[C.index.hour == DECISION_HOUR]
    obs = panel["close"][panel["close"].index.hour == DECISION_HOUR].notna()
    age = obs.cumsum()
    live_d = obs & (age >= MIN_HISTORY_DAYS)

    ret_d = daily.pct_change(fill_method=None)
    feats = {
        "mom_4w": daily / daily.shift(28) - 1,
        "ret_1w": daily / daily.shift(7) - 1,
        "vol_4w": ret_d.rolling(28, min_periods=20).std(),
    }
    if funding is not None and len(funding):
        f = funding.reindex(index=C.index, columns=C.columns)
        f28 = f.rolling(24 * 28, min_periods=24 * 7).mean()
        feats["fund_4w"] = f28[f28.index.hour == DECISION_HOUR]
    else:
        feats["fund_4w"] = pd.DataFrame(np.nan, index=daily.index, columns=daily.columns)

    mkt = ret_d.where(live_d).mean(axis=1)
    cov = ret_d.rolling(BETA_DAYS, min_periods=30).cov(mkt)
    beta = cov.div(mkt.rolling(BETA_DAYS, min_periods=30).var(), axis=0)

    fwd = daily.shift(-7) / daily - 1
    week = daily.index[daily.index.day_of_week == DECISION_DOW]
    live = live_d.loc[week]
    Z = {}
    for k in FEATURES:
        z = _xs_z(feats[k].loc[week], live)
        if k == "fund_4w":
            z = z.fillna(0.0).where(live)              # no funding history → neutral
        Z[k] = z
    fwd_w = fwd.loc[week].where(live)
    target = fwd_w.sub(fwd_w.mean(axis=1), axis=0)
    enough = live.sum(axis=1) >= MIN_LIVE
    return {"Z": Z, "live": live & enough.values[:, None], "target": target,
            "beta": beta.loc[week].where(live), "index": week}


def neutralise(w: np.ndarray, beta: np.ndarray, live: np.ndarray) -> np.ndarray:
    """Project weights onto {Σw = 0, Σβw = 0} over live assets; zero elsewhere."""
    out = np.zeros_like(w)
    idx = np.where(live & np.isfinite(w))[0]
    if len(idx) < 3:
        return out
    v = w[idx]
    b = np.where(np.isfinite(beta[idx]), beta[idx], 1.0)
    B = np.column_stack([np.ones(len(idx)), b])
    v = v - B @ np.linalg.lstsq(B, v, rcond=None)[0]
    out[idx] = v
    return out


def _to_hourly(weekly_w: pd.DataFrame, hourly_index: pd.DatetimeIndex) -> pd.DataFrame:
    return weekly_w.reindex(hourly_index).ffill().fillna(0.0)


def _finalise(raw: pd.DataFrame, ds: dict) -> pd.DataFrame:
    """Neutralise each week's raw weights and scale to unit gross."""
    out = pd.DataFrame(0.0, index=raw.index, columns=raw.columns)
    for t in raw.index:
        w = neutralise(raw.loc[t].to_numpy(float), ds["beta"].loc[t].to_numpy(float),
                       ds["live"].loc[t].to_numpy(bool))
        g = np.abs(w).sum()
        out.loc[t] = w / g if g > 0 else 0.0
    return out


def _X(ds: dict, t, assets) -> np.ndarray:
    return np.column_stack([ds["Z"][k].loc[t, assets].to_numpy(float) for k in FEATURES])


class XSMomentum:
    """Baseline: weights ∝ cross-sectional momentum z-score. No model, no hold zone."""
    name = "xs_momentum"

    def __init__(self):
        self.forecast_log: List[pd.DataFrame] = []

    def fit(self, panel, funding=None):
        pass

    def weights(self, panel, funding=None):
        ds = weekly_dataset(panel, funding)
        raw = ds["Z"]["mom_4w"].where(ds["live"]).fillna(0.0)
        self.forecast_log.append(ds["Z"]["mom_4w"].where(ds["live"]))
        return _to_hourly(_finalise(raw, ds), panel["close"].index)


class BayesPooledXS:
    """Pooled Bayesian regression of next-week excess return on z-features."""
    name = "bayes_pooled_xs"

    def __init__(self, threshold: float = THRESHOLD, cost: float = COST_HURDLE):
        self.threshold, self.cost = threshold, cost
        self.model: Optional[PooledBayesRegression] = None
        self.forecast_log: List[pd.DataFrame] = []
        self.calib_log: List[pd.DataFrame] = []

    def fit(self, panel, funding=None):
        ds = weekly_dataset(panel, funding)
        data = {}
        for a in panel["close"].columns:
            X = np.column_stack([ds["Z"][k][a].to_numpy(float) for k in FEATURES])
            y = ds["target"][a].to_numpy(float)
            ok = np.isfinite(y) & np.isfinite(X).all(axis=1) & ds["live"][a].to_numpy(bool)
            if ok.sum() >= 10:
                data[a] = (X[ok], y[ok])
        self.model = PooledBayesRegression(a0=2.0, b0=NOISE_VAR, prior_scale=COEF_SCALE).fit(data) if data else None

    def weights(self, panel, funding=None):
        ds = weekly_dataset(panel, funding)
        cols = panel["close"].columns
        raw = pd.DataFrame(0.0, index=ds["index"], columns=cols)
        fc = pd.DataFrame(np.nan, index=ds["index"], columns=cols)
        cal = []
        if self.model is not None:
            for t in ds["index"]:
                live = ds["live"].loc[t]
                for a in cols[live.to_numpy(bool)]:
                    x = _X(ds, t, [a])
                    if not np.isfinite(x).all():
                        continue
                    m, s, d = self.model.predict(a, x)
                    sig, size, *_ = decide(m, s, np.atleast_1d(d), cost=self.cost, threshold=self.threshold)
                    raw.loc[t, a] = sig[0] * size[0]
                    fc.loc[t, a] = m[0]
                    cal.append((t, a, m[0], s[0], float(d), ds["target"].loc[t, a]))
        self.forecast_log.append(fc)
        self.calib_log.append(pd.DataFrame(cal, columns=["t", "asset", "mean", "scale", "dof", "y"]))
        return _to_hourly(_finalise(raw, ds), panel["close"].index)


class BayesDLMXS:
    """
    One dynamic regression shared by all coins, updated weekly: at each
    decision, first absorb last week's realised outcomes, then forecast.
    Causal by construction, so fit() is a no-op.
    """
    name = "bayes_dlm_xs"

    def __init__(self, discount: float = 0.99, threshold: float = THRESHOLD, cost: float = COST_HURDLE):
        self.discount, self.threshold, self.cost = discount, threshold, cost
        self.forecast_log: List[pd.DataFrame] = []
        self.calib_log: List[pd.DataFrame] = []

    def fit(self, panel, funding=None):
        pass

    def weights(self, panel, funding=None):
        ds = weekly_dataset(panel, funding)
        cols = panel["close"].columns
        # Prior coefficient variance = COEF_SCALE × NOISE_VAR, matching BayesPooledXS.
        dlm = DynamicRegression(len(FEATURES), discount=self.discount, C0_scale=COEF_SCALE,
                                n0=2.0, S0=NOISE_VAR)
        raw = pd.DataFrame(0.0, index=ds["index"], columns=cols)
        fc = pd.DataFrame(np.nan, index=ds["index"], columns=cols)
        cal, prev = [], None
        for t in ds["index"]:
            if prev is not None:                       # last week's outcome is now known
                for a in cols[ds["live"].loc[prev].to_numpy(bool)]:
                    dlm.update(_X(ds, prev, [a])[0], ds["target"].loc[prev, a])
            dlm.evolve()
            for a in cols[ds["live"].loc[t].to_numpy(bool)]:
                x = _X(ds, t, [a])[0]
                if not np.isfinite(x).all():
                    continue
                m, s, d = dlm.forecast(x)
                sig, size, *_ = decide(np.array([m]), np.array([s]), np.array([d]),
                                       cost=self.cost, threshold=self.threshold)
                raw.loc[t, a] = sig[0] * size[0]
                fc.loc[t, a] = m
                cal.append((t, a, m, s, d, ds["target"].loc[t, a]))
            prev = t
        self.forecast_log.append(fc)
        self.calib_log.append(pd.DataFrame(cal, columns=["t", "asset", "mean", "scale", "dof", "y"]))
        return _to_hourly(_finalise(raw, ds), panel["close"].index)
