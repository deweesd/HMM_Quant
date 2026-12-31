"""
quant/risk/overlays.py
──────────────────────
Composable, causal pre-trade risk overlays.

Each overlay maps (weights, panel) → weights. Weights arrive at the hourly
index with values changing only at decision bars; overlays evaluate at those
decision bars (where the row changed, or every `eval_hour` bar) and carry the
result forward, so they never see beyond the decision time.

Daily returns are built from the close of the 23:00 bar (the UTC day close).
A risk estimate at decision day D uses returns through D only.

Daily-bar panels (multi-asset): pass hour=None — every row is then a decision
row and returns are plain bar-to-bar — and periods_per_year=252.

Overlays
────────
  SmoothWeights          EMA of target weights — cuts turnover from noisy signals
  PortfolioVolTarget     scale gross so √(wᵀΣw) hits a target, Σ = EWMA covariance
  PositionLimits         per-asset, gross and net caps
  ExpectedShortfallLimit scale down when historical 1-day ES of the current
                         weights exceeds a limit
  RiskPipeline           apply overlays in order
"""

from dataclasses import dataclass
from typing import List, Optional

import numpy as np
import pandas as pd

DAYS_PER_YEAR = 365.0


def daily_returns(panel: dict, hour: Optional[int] = 23) -> pd.DataFrame:
    """Close-to-close daily returns at the UTC day close (causal: known at that bar's close).
    hour=None: the panel is already daily; every row counts."""
    c = panel["close"].ffill()
    d = c if hour is None else c[c.index.hour == hour]
    return d.pct_change(fill_method=None)


def _decision_rows(weights: pd.DataFrame, hour: Optional[int] = 23) -> pd.Index:
    return weights.index if hour is None else weights.index[weights.index.hour == hour]


def _apply_at_decisions(weights: pd.DataFrame, fn, hour: Optional[int] = 23) -> pd.DataFrame:
    """Run fn(t, w_row) at each decision bar; carry results forward hourly."""
    rows = _decision_rows(weights, hour)
    out = pd.DataFrame(np.nan, index=weights.index, columns=weights.columns)
    for t in rows:
        out.loc[t] = fn(t, weights.loc[t])
    first = rows[0] if len(rows) else None
    out = out.ffill()
    if first is not None:
        out.loc[out.index < first] = 0.0
    return out.fillna(0.0)


@dataclass
class SmoothWeights:
    """Exponential smoothing of decision-time weights (halflife in decisions)."""
    halflife: float = 3.0
    hour: Optional[int] = 23

    def __call__(self, weights: pd.DataFrame, panel: dict) -> pd.DataFrame:
        rows = _decision_rows(weights, self.hour)
        w = weights.loc[rows].ewm(halflife=self.halflife, adjust=False).mean()
        out = w.reindex(weights.index).ffill().fillna(0.0)
        return out


@dataclass
class PortfolioVolTarget:
    """
    Scale every decision's weights so ex-ante portfolio vol equals `target`
    (annualised), using an EWMA covariance of daily returns. Unlike per-asset
    vol sizing, this accounts for correlation — crypto's ~0.5–0.7 average
    pairwise correlation otherwise doubles realised risk.
    """
    target: float = 0.20
    halflife_days: float = 30.0
    max_scale: float = 3.0
    min_history: int = 30
    hour: Optional[int] = 23
    periods_per_year: float = DAYS_PER_YEAR

    def __call__(self, weights: pd.DataFrame, panel: dict) -> pd.DataFrame:
        r = daily_returns(panel, self.hour).reindex(columns=weights.columns)
        lam = 0.5 ** (1.0 / self.halflife_days)
        m = len(weights.columns)
        S = np.zeros((m, m))
        count = np.zeros((m, m))
        covs = {}
        for t, row in r.iterrows():
            x = row.to_numpy()
            ok = ~np.isnan(x)
            x0 = np.where(ok, x, 0.0)
            both = np.outer(ok, ok)
            S = np.where(both, lam * S + (1 - lam) * np.outer(x0, x0), S)
            count = count + both
            covs[t] = (S.copy(), count.copy())

        def fn(t, w):
            if t not in covs:
                return w * 0.0
            Sig, cnt = covs[t]
            wv = w.to_numpy()
            live = (np.abs(wv) > 0)
            if not live.any():
                return w
            if (np.diag(cnt)[live] < self.min_history).any():
                wv = np.where(np.diag(cnt) >= self.min_history, wv, 0.0)
                live = np.abs(wv) > 0
                if not live.any():
                    return w * 0.0
            vol = float(np.sqrt(max(wv @ Sig @ wv, 0.0) * self.periods_per_year))
            if vol <= 0:
                return pd.Series(wv, index=w.index)
            return pd.Series(wv * min(self.target / vol, self.max_scale), index=w.index)

        return _apply_at_decisions(weights, fn, self.hour)


@dataclass
class PositionLimits:
    max_weight: float = 0.35
    max_gross: float = 1.5
    max_net: float = 1.0

    def __call__(self, weights: pd.DataFrame, panel: dict) -> pd.DataFrame:
        w = weights.clip(-self.max_weight, self.max_weight)
        gross = w.abs().sum(axis=1)
        w = w.mul(np.minimum(1.0, self.max_gross / gross.replace(0, np.nan)).fillna(1.0), axis=0)
        net = w.sum(axis=1)
        scale = np.minimum(1.0, self.max_net / net.abs().replace(0, np.nan)).fillna(1.0)
        return w.mul(scale, axis=0)


@dataclass
class ExpectedShortfallLimit:
    """
    Historical-simulation ES: apply today's weights to the last `window_days`
    of daily return vectors; if the mean of the worst (1 − level) tail loses
    more than `limit` of equity, scale weights down to the limit.
    """
    limit: float = 0.06
    level: float = 0.975
    window_days: int = 365
    min_days: int = 60
    hour: Optional[int] = 23

    def __call__(self, weights: pd.DataFrame, panel: dict) -> pd.DataFrame:
        r = daily_returns(panel, self.hour).reindex(columns=weights.columns)
        R = r.to_numpy()
        pos = {t: i for i, t in enumerate(r.index)}

        def fn(t, w):
            i = pos.get(t)
            if i is None:
                return w * 0.0
            hist = np.nan_to_num(R[max(0, i - self.window_days + 1): i + 1])
            if len(hist) < self.min_days:
                return w
            pnl = hist @ w.to_numpy()
            k = max(1, int(np.ceil(len(pnl) * (1 - self.level))))
            es = -np.sort(pnl)[:k].mean()
            return w * (self.limit / es) if es > self.limit else w

        return _apply_at_decisions(weights, fn, self.hour)


@dataclass
class RiskPipeline:
    overlays: List = None

    def __call__(self, weights: pd.DataFrame, panel: dict) -> pd.DataFrame:
        for o in self.overlays or []:
            weights = o(weights, panel)
        return weights


class RiskManagedStrategy:
    """Wrap a strategy so its weights pass through a RiskPipeline."""

    def __init__(self, strategy, pipeline: RiskPipeline, name: Optional[str] = None):
        self.strategy, self.pipeline = strategy, pipeline
        self.name = name or f"{strategy.name}+risk"

    def fit(self, panel, funding=None):
        self.strategy.fit(panel, funding)

    def weights(self, panel, funding=None):
        return self.pipeline(self.strategy.weights(panel, funding), panel)
