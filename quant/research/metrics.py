"""
quant/research/metrics.py
─────────────────────────
Performance statistics on an equity curve, plus the Deflated Sharpe Ratio.

All annualisation uses the actual bar spacing of the equity index (hourly bars
→ 8766 per year), not a hardcoded constant.
"""

import math
from typing import Optional

import numpy as np
import pandas as pd
from scipy import stats

HOURS_PER_YEAR = 8766.0
EULER_GAMMA = 0.5772156649


def periods_per_year(index: pd.DatetimeIndex) -> float:
    if len(index) < 2:
        return HOURS_PER_YEAR
    span_h = (index[-1] - index[0]).total_seconds() / 3600.0
    return (len(index) - 1) / span_h * HOURS_PER_YEAR if span_h > 0 else HOURS_PER_YEAR


def drawdown(equity: pd.Series) -> pd.Series:
    return equity / equity.cummax() - 1.0


def summary(equity: pd.Series, weights: Optional[pd.DataFrame] = None,
            n_trials: int = 1) -> dict:
    """Headline statistics. `n_trials` = strategy variants tried, for the DSR."""
    r = equity.pct_change().dropna()
    ppy = periods_per_year(equity.index)
    years = len(r) / ppy if ppy else float("nan")
    total = equity.iloc[-1] / equity.iloc[0] - 1.0
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1 if years > 0 and equity.iloc[-1] > 0 else -1.0
    vol = r.std() * math.sqrt(ppy)
    sharpe = r.mean() / r.std() * math.sqrt(ppy) if r.std() > 0 else 0.0
    downside = r[r < 0].std() * math.sqrt(ppy)
    sortino = r.mean() * ppy / downside if downside and downside > 0 else 0.0
    mdd = drawdown(equity).min()
    out = {
        "total_return_pct": 100 * total,
        "cagr_pct":         100 * cagr,
        "ann_vol_pct":      100 * vol,
        "sharpe":           sharpe,
        "sortino":          sortino,
        "max_drawdown_pct": 100 * mdd,
        "calmar":           cagr / abs(mdd) if mdd < 0 else float("nan"),
        "hit_rate_pct":     100 * float((r > 0).mean()),
        "years":            years,
        "deflated_sharpe":  deflated_sharpe_ratio(r, n_trials=n_trials),
    }
    if weights is not None and len(weights):
        out["avg_gross"] = float(weights.abs().sum(axis=1).mean())
        out["avg_net"] = float(weights.sum(axis=1).mean())
        out["turnover_ann"] = float(weights.diff().abs().sum(axis=1).mean() * ppy)
    return out


def block_bootstrap(daily_returns: pd.Series, n_paths: int = 2000, block: int = 20,
                    horizon: Optional[int] = None, seed: int = 0) -> pd.DataFrame:
    """
    Resample daily returns in contiguous blocks (keeps volatility clustering
    and short-run autocorrelation) to get a distribution of outcomes rather
    than the single path history happened to take.

    Returns one row per path: cagr_pct, sharpe, max_drawdown_pct.
    """
    r = pd.Series(daily_returns).dropna().to_numpy()
    T = horizon or len(r)
    rng = np.random.default_rng(seed)
    n_blocks = int(np.ceil(T / block))
    starts = rng.integers(0, len(r) - block + 1, size=(n_paths, n_blocks))
    paths = np.stack([np.concatenate([r[s:s + block] for s in row])[:T] for row in starts])
    eq = np.cumprod(1 + paths, axis=1)
    years = T / 365.0
    cagr = np.where(eq[:, -1] > 0, eq[:, -1] ** (1 / years) - 1, -1.0)
    sd = paths.std(axis=1)
    sharpe = np.where(sd > 0, paths.mean(axis=1) / sd * np.sqrt(365), 0.0)
    mdd = (eq / np.maximum.accumulate(eq, axis=1) - 1).min(axis=1)
    return pd.DataFrame({"cagr_pct": 100 * cagr, "sharpe": sharpe, "max_drawdown_pct": 100 * mdd})


def deflated_sharpe_ratio(returns: pd.Series, n_trials: int = 1,
                          trial_sharpe_var: Optional[float] = None) -> float:
    """
    Probability that the true (per-period) Sharpe exceeds the best Sharpe one
    would expect from `n_trials` unskilled strategies (Bailey & López de Prado,
    2014). Corrects for skew, fat tails and multiple testing. Above ~0.95 is
    evidence of skill; with n_trials = 1 it reduces to the Probabilistic
    Sharpe Ratio against zero.

    `trial_sharpe_var` is the variance of per-period Sharpes across the trials;
    if unknown, the null's sampling variance 1/T is used.
    """
    r = pd.Series(returns).dropna()
    T = len(r)
    if T < 10 or r.std() == 0:
        return float("nan")
    sr = r.mean() / r.std()
    skew = stats.skew(r)
    kurt = stats.kurtosis(r, fisher=False)
    if n_trials > 1:
        v = trial_sharpe_var if trial_sharpe_var is not None else 1.0 / T
        z = stats.norm.ppf
        sr0 = math.sqrt(v) * ((1 - EULER_GAMMA) * z(1 - 1 / n_trials)
                              + EULER_GAMMA * z(1 - 1 / (n_trials * math.e)))
    else:
        sr0 = 0.0
    denom = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr ** 2, 1e-12))
    return float(stats.norm.cdf((sr - sr0) * math.sqrt(T - 1) / denom))
