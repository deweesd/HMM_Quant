"""
quant/multiasset/strategies.py
──────────────────────────────
Daily-bar strategies for the hybrid book. All decisions are made at the close
of the first trading day of each week and held; weights at row t use closes
through t only (the engine fills them at t+1's open).

  StaticWeights      fixed weights (SPY buy-and-hold, 60/40 benchmarks)
  RiskParityBook     inverse-volatility weights scaled so the whole book's
                     ex-ante vol (EWMA covariance) hits `target_vol`
  TrendOnRiskParity  the same book with each position multiplied by a trend
                     score in [−1, 1] (avg sign of 1/3/12-month returns);
                     long_only clips it to [0, 1] — the "trend filter".
                     Vol scaling is computed on the full book, so a weak-trend
                     environment means holding cash, not levering survivors.
"""

from typing import Dict, Optional, Sequence

import numpy as np
import pandas as pd

BARS_PER_YEAR = 252.0


def weekly_decision_rows(index: pd.DatetimeIndex) -> np.ndarray:
    """First trading row of each ISO week — knowable causally (the previous row is in another week)."""
    iso = index.isocalendar()
    key = (iso["year"].to_numpy() * 100 + iso["week"].to_numpy())
    first = np.ones(len(index), bool)
    first[1:] = key[1:] != key[:-1]
    return first


def _hold(values: pd.DataFrame) -> pd.DataFrame:
    keep = weekly_decision_rows(values.index)
    return values.where(pd.Series(keep, index=values.index), np.nan).ffill().fillna(0.0)


class StaticWeights:
    def __init__(self, weights: Dict[str, float], name: str = "static"):
        self.w, self.name = weights, name

    def fit(self, panel, funding=None):
        pass

    def weights(self, panel, funding=None):
        c = panel["close"]
        w = pd.DataFrame(0.0, index=c.index, columns=c.columns)
        for k, v in self.w.items():
            w[k] = np.where(c[k].ffill().notna(), v, 0.0)
        return _hold(w)


class RiskParityBook:
    name = "risk_parity"

    def __init__(self, target_vol: float = 0.10, halflife: float = 60.0, min_obs: int = 126,
                 max_leverage: float = 2.0, assets: Optional[Sequence[str]] = None):
        self.target_vol, self.halflife, self.min_obs = target_vol, halflife, min_obs
        self.max_leverage, self.assets = max_leverage, assets

    def fit(self, panel, funding=None):
        pass

    def _signal(self, close: pd.DataFrame) -> pd.DataFrame:
        return pd.DataFrame(1.0, index=close.index, columns=close.columns)

    def weights(self, panel, funding=None):
        c = panel["close"].ffill()
        cols = list(self.assets) if self.assets else list(c.columns)
        c = c[cols]
        r = c.pct_change(fill_method=None)
        lam = 0.5 ** (1.0 / self.halflife)
        sig = self._signal(c)
        dec = weekly_decision_rows(c.index)
        R, n_obs = r.to_numpy(), np.zeros(len(cols))
        S = np.zeros((len(cols), len(cols)))
        out = np.full((len(c), len(cols)), np.nan)
        for i in range(len(c)):
            x = R[i]
            ok = ~np.isnan(x)
            x0 = np.where(ok, x, 0.0)
            both = np.outer(ok, ok)
            S = np.where(both, lam * S + (1 - lam) * np.outer(x0, x0), S)
            n_obs += ok
            if not dec[i]:
                continue
            live = (n_obs >= self.min_obs) & ~np.isnan(c.iloc[i].to_numpy())
            if not live.any():
                out[i] = 0.0
                continue
            vol = np.sqrt(np.clip(np.diag(S), 1e-12, None))
            book = np.where(live, 1.0 / vol, 0.0)
            book /= book.sum()
            port_vol = np.sqrt(max(book @ S @ book, 1e-12) * BARS_PER_YEAR)
            book *= min(self.target_vol / port_vol, self.max_leverage)
            out[i] = book * np.nan_to_num(sig.iloc[i].to_numpy())
        w = pd.DataFrame(out, index=c.index, columns=cols).ffill().fillna(0.0)
        return w.reindex(columns=panel["close"].columns, fill_value=0.0)


class TrendOnRiskParity(RiskParityBook):
    name = "trend_rp"

    def __init__(self, lookbacks=(21, 63, 252), long_only: bool = False, **kw):
        super().__init__(**kw)
        self.lookbacks, self.long_only = tuple(lookbacks), long_only
        self.name = "trend_rp_long_flat" if long_only else "trend_rp_long_short"

    def _signal(self, close):
        s = sum(np.sign(close / close.shift(k) - 1.0) for k in self.lookbacks) / len(self.lookbacks)
        return s.clip(lower=0.0) if self.long_only else s
