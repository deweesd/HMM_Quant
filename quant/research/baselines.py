"""
quant/research/baselines.py
───────────────────────────
Reference strategies. They exist to calibrate the engine and to set the bar a
regime-driven strategy has to clear.

All weights are causal: the value at t uses closes up to and including bar t
(known at t + 1h), and the engine fills it at bar t + 1's open. Decisions are
made once a day (the bar opening 23:00 UTC, i.e. at the midnight close) and
held, to keep turnover realistic.
"""

from typing import Optional

import numpy as np
import pandas as pd

HOURS_PER_YEAR = 8766.0


def _daily_decisions(signal: pd.DataFrame, hour: int = 23, weekly: bool = False) -> pd.DataFrame:
    """Keep the value only at the decision bar (daily, or Sundays if weekly), then carry it forward."""
    keep = signal.index.hour == hour
    if weekly:
        keep = keep & (signal.index.day_of_week == 6)
    return signal.where(pd.Series(keep, index=signal.index), np.nan).ffill()


class EqualWeightLong:
    """1/N long across assets that have a price. The 'own the market' benchmark."""
    name = "equal_weight_long"

    def fit(self, panel, funding=None):
        pass

    def weights(self, panel: dict, funding: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        live = panel["close"].notna().astype(float)
        w = live.div(live.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
        return _daily_decisions(w).fillna(0.0)


class TimeSeriesMomentum:
    """
    Long/short trend following (Moskowitz, Ooi & Pedersen 2012), the standard
    managed-futures baseline: sign of each asset's trailing return, sized so
    each position targets the same volatility, scaled to a portfolio vol target.
    """
    name = "ts_momentum"

    def __init__(self, lookback_days: int = 30, vol_days: int = 30,
                 target_vol: float = 0.20, max_weight: float = 0.5, long_only: bool = False,
                 weekly: bool = False):
        self.lookback_days, self.vol_days = lookback_days, vol_days
        self.target_vol, self.max_weight, self.long_only = target_vol, max_weight, long_only
        self.weekly = weekly

    def fit(self, panel, funding=None):
        pass

    def weights(self, panel: dict, funding: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        c = panel["close"].ffill()
        lb, vl = 24 * self.lookback_days, 24 * self.vol_days
        mom = c / c.shift(lb) - 1.0
        vol = c.pct_change(fill_method=None).rolling(vl, min_periods=vl // 2).std() * np.sqrt(HOURS_PER_YEAR)
        sign = np.sign(mom)
        if self.long_only:
            sign = sign.clip(lower=0)
        n_live = mom.notna().sum(axis=1).replace(0, np.nan)
        # Equal risk per asset; assumes zero correlation, so it under-sizes vs
        # the target when assets co-move (crypto does) — conservative.
        raw = sign * (self.target_vol / vol).div(np.sqrt(n_live), axis=0)
        w = raw.clip(-self.max_weight, self.max_weight)
        return _daily_decisions(w, weekly=self.weekly).fillna(0.0)
