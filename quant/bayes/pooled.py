"""
quant/bayes/pooled.py
─────────────────────
Partial pooling across assets (empirical Bayes).

Each asset gets its own coefficients, but their prior is centred on a shared
cross-asset estimate:

    β_pool  ← regression on all assets' data together
    β_asset ~ Normal(β_pool, σ² · I / κ)

κ is the pooling strength. Large κ → every asset uses (nearly) the shared
coefficients; κ → 0 → each asset is fit on its own. κ is chosen from a grid by
maximising the summed marginal likelihood of the per-asset fits, i.e. the data
decides how similar the assets are.

This matters with 10 coins of unequal history: a coin with 18 months of data
cannot overfit its own quirks, because it is pulled toward what the whole
market shows.
"""

from typing import Dict, Optional, Sequence

import numpy as np

from quant.bayes.conjugate import BayesLinearRegression, NIGPosterior

DEFAULT_KAPPAS = (0.01, 0.1, 1.0, 10.0, 100.0, 1000.0)


class PooledBayesRegression:
    def __init__(self, kappas: Sequence[float] = DEFAULT_KAPPAS, a0: float = 2.0, b0: float = 1e-4,
                 prior_scale: float = 1.0, shrink_pool_to_zero: bool = True):
        self.kappas, self.a0, self.b0 = tuple(kappas), a0, b0
        self.prior_scale, self.shrink_pool_to_zero = prior_scale, shrink_pool_to_zero
        self.pool: Optional[NIGPosterior] = None
        self.assets: Dict[str, NIGPosterior] = {}
        self.kappa: Optional[float] = None
        self.evidence_by_kappa: Dict[float, float] = {}

    def fit(self, data: Dict[str, tuple]) -> "PooledBayesRegression":
        """data: {asset: (X, y)} with identical feature columns."""
        Xs = np.vstack([np.asarray(X, float) for X, _ in data.values()])
        ys = np.concatenate([np.asarray(y, float) for _, y in data.values()])
        self.pool = BayesLinearRegression(a0=self.a0, b0=self.b0, prior_scale=self.prior_scale).fit(Xs, ys)
        p = Xs.shape[1]

        best = None
        for k in self.kappas:
            fits = {a: BayesLinearRegression(m0=self.pool.m, V0=np.eye(p) / k, a0=self.a0, b0=self.b0)
                       .fit(X, y) for a, (X, y) in data.items()}
            ev = sum(f.log_evidence for f in fits.values())
            self.evidence_by_kappa[k] = ev
            if best is None or ev > best[0]:
                best = (ev, k, fits)
        _, self.kappa, self.assets = best
        return self

    def predict(self, asset: str, X: np.ndarray):
        """Student-t predictive (mean, scale, dof). Unknown assets use the pooled fit."""
        post = self.assets.get(asset, self.pool)
        return post.predict(X)

    def coefficients(self) -> Dict[str, np.ndarray]:
        out = {a: p.m for a, p in self.assets.items()}
        out["_pool"] = self.pool.m
        return out
