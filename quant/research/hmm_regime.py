"""
quant/research/hmm_regime.py
────────────────────────────
Point-in-time port of the live site's HMM regime strategy, for honest testing.

Kept from the live model: one Gaussian HMM per asset, 6 states, full
covariance, fit on hourly (return, range, volume change); Bull = the state with
the highest mean return; long on Bull, exit on Bear, otherwise hold.

Changed so it can't see the future:
  • fit only on the walk-forward training window (features standardised with
    training statistics only);
  • state probabilities from the FORWARD filter, P(state_t | data ≤ t). The
    live site uses hmmlearn's predict_proba, which is smoothed: it conditions
    on the whole series, including bars after t.

Simplified: the live site's 10-indicator confirmation filter and 72h cooldown
are not ported. The 2026-12-28 review found the confirmation filter changes
results only marginally; the core premise under test is the regime signal.
"""

from typing import Optional

import numpy as np
import pandas as pd
from hmmlearn.hmm import GaussianHMM
from scipy.special import logsumexp


def _features(close: pd.Series, high: pd.Series, low: pd.Series, volume: pd.Series) -> pd.DataFrame:
    f = pd.DataFrame({
        "ret":   np.log(close / close.shift(1)),
        "range": np.log(high / low),
        "volchg": np.log((volume + 1.0) / (volume.shift(1) + 1.0)),
    })
    return f.replace([np.inf, -np.inf], np.nan)


def forward_filter(model: GaussianHMM, X: np.ndarray) -> np.ndarray:
    """P(state_t | x_1..x_t) for every t (rows sum to 1)."""
    log_b = model._compute_log_likelihood(X)
    log_A = np.log(np.maximum(model.transmat_, 1e-300))
    out = np.empty_like(log_b)
    la = np.log(np.maximum(model.startprob_, 1e-300)) + log_b[0]
    la -= logsumexp(la)
    out[0] = la
    for t in range(1, len(X)):
        la = logsumexp(la[:, None] + log_A, axis=0) + log_b[t]
        la -= logsumexp(la)
        out[t] = la
    return np.exp(out)


class HMMRegime:
    name = "hmm_regime"

    def __init__(self, n_states: int = 6, n_iter: int = 100, seed: int = 42, warmup_days: int = 30):
        self.n_states, self.n_iter, self.seed = n_states, n_iter, seed
        self.warmup = pd.Timedelta(days=warmup_days)
        self.models: dict = {}

    def fit(self, panel: dict, funding: Optional[pd.DataFrame] = None) -> None:
        self.models = {}
        for a in panel["close"].columns:
            f = _features(panel["close"][a], panel["high"][a], panel["low"][a], panel["volume"][a]).dropna()
            if len(f) < 24 * 60:                       # need ~2 months to fit 6 states
                continue
            mu, sd = f.mean(), f.std().replace(0, 1.0)
            X = ((f - mu) / sd).to_numpy()
            m = GaussianHMM(n_components=self.n_states, covariance_type="full",
                            n_iter=self.n_iter, tol=1e-2, random_state=self.seed)
            try:
                m.fit(X)
            except Exception:
                continue
            ret_means = m.means_[:, 0] * sd["ret"] + mu["ret"]
            self.models[a] = dict(model=m, mu=mu, sd=sd,
                                  bull=int(np.argmax(ret_means)), bear=int(np.argmin(ret_means)),
                                  fit_end=f.index[-1])

    def weights(self, panel: dict, funding: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        idx, cols = panel["close"].index, panel["close"].columns
        state = pd.DataFrame(0.0, index=idx, columns=cols)        # 1 = long, 0 = flat
        for a, info in self.models.items():
            # Filter from shortly before the training window ends: enough warm-up
            # for the filter to forget its start, without re-running years of history.
            start = info["fit_end"] - self.warmup
            sl = slice(start, None)
            f = _features(panel["close"][a][sl], panel["high"][a][sl], panel["low"][a][sl],
                          panel["volume"][a][sl]).dropna()
            if f.empty:
                continue
            X = ((f - info["mu"]) / info["sd"]).to_numpy()
            top = forward_filter(info["model"], X).argmax(axis=1)
            sig = pd.Series(np.nan, index=f.index)
            sig[top == info["bull"]] = 1.0
            sig[top == info["bear"]] = 0.0
            state.loc[f.index, a] = sig.ffill().fillna(0.0).to_numpy()
        live = panel["close"].notna().sum(axis=1).replace(0, np.nan)
        return state.div(live, axis=0).fillna(0.0)
