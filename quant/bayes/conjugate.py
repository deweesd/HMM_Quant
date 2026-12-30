"""
quant/bayes/conjugate.py
────────────────────────
Bayesian linear regression with a Normal-Inverse-Gamma prior.

    σ²     ~ InvGamma(a0, b0)
    β | σ² ~ Normal(m0, σ² V0)
    y | β  ~ Normal(Xβ, σ² I)

The posterior is again NIG, and the one-step predictive for a new row x is a
Student-t with 2·a_n degrees of freedom:

    mean  = x·m_n
    scale² = (b_n / a_n) · (1 + x V_n xᵀ)

so forecast uncertainty grows when x is unusual or data is scarce. The log
marginal likelihood (evidence) lets settings be compared without a holdout.
"""

from dataclasses import dataclass
from typing import Optional

import numpy as np
from scipy.special import gammaln


@dataclass
class NIGPosterior:
    m: np.ndarray        # coefficient mean (p,)
    V: np.ndarray        # coefficient covariance / σ² (p, p)
    a: float
    b: float
    log_evidence: float
    n: int

    @property
    def sigma2(self) -> float:
        """Posterior mean of the noise variance."""
        return self.b / (self.a - 1) if self.a > 1 else self.b / self.a

    def predict(self, X: np.ndarray):
        """Student-t predictive: (mean, scale, dof) for each row of X."""
        X = np.atleast_2d(X)
        mean = X @ self.m
        scale2 = (self.b / self.a) * (1.0 + np.einsum("ij,jk,ik->i", X, self.V, X))
        return mean, np.sqrt(scale2), 2.0 * self.a


class BayesLinearRegression:
    def __init__(self, m0: Optional[np.ndarray] = None, V0: Optional[np.ndarray] = None,
                 a0: float = 2.0, b0: float = 1e-4, prior_scale: float = 1.0):
        """
        Defaults suit standardised features and returns of a few percent:
        b0/a0 sets the prior noise variance (1e-4/2 → ~0.7% sd), prior_scale
        the coefficient prior variance in units of σ². m0 defaults to zero,
        i.e. "no edge" unless the data says otherwise.
        """
        self.m0, self.V0, self.a0, self.b0, self.prior_scale = m0, V0, a0, b0, prior_scale

    def fit(self, X: np.ndarray, y: np.ndarray) -> NIGPosterior:
        X, y = np.asarray(X, float), np.asarray(y, float)
        ok = np.isfinite(y) & np.isfinite(X).all(axis=1)
        X, y = X[ok], y[ok]
        n, p = X.shape
        m0 = np.zeros(p) if self.m0 is None else np.asarray(self.m0, float)
        V0 = np.eye(p) * self.prior_scale if self.V0 is None else np.asarray(self.V0, float)

        V0_inv = np.linalg.inv(V0)
        Vn_inv = V0_inv + X.T @ X
        Vn = np.linalg.inv(Vn_inv)
        mn = Vn @ (V0_inv @ m0 + X.T @ y)
        an = self.a0 + n / 2.0
        quad = y @ y + m0 @ V0_inv @ m0 - mn @ Vn_inv @ mn
        bn = self.b0 + 0.5 * max(quad, 0.0)

        _, logdet_Vn = np.linalg.slogdet(Vn)
        _, logdet_V0 = np.linalg.slogdet(V0)
        log_ev = (-0.5 * n * np.log(2 * np.pi) + 0.5 * (logdet_Vn - logdet_V0)
                  + self.a0 * np.log(self.b0) - an * np.log(bn)
                  + gammaln(an) - gammaln(self.a0))
        return NIGPosterior(mn, Vn, an, bn, float(log_ev), n)
