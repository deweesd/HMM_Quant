"""
quant/bayes/dlm.py
──────────────────
Dynamic linear regression with discounting (West & Harrison, ch. 4 & 6).

    y_t = x_t · β_t + v_t,     v_t ~ N(0, σ²)
    β_t = β_{t−1} + w_t        (random walk; size set by the discount δ)

Each step: forecast y_t from information through t−1, THEN update on y_t. The
forecast recorded for row t therefore never uses row t or later — causal by
construction. δ = 1 is a static regression updated online; δ = 0.98 lets
coefficients drift with an effective memory of ~1/(1−δ) = 50 steps. The noise
variance is learned too (Student-t forecasts with growing degrees of freedom).
"""

from dataclasses import dataclass
from typing import Optional

import numpy as np


@dataclass
class DLMForecast:
    mean: np.ndarray      # one-step-ahead forecast for each row
    scale: np.ndarray     # Student-t scale
    dof: np.ndarray       # degrees of freedom
    coef: np.ndarray      # posterior mean of β after each row (n, p)


class DynamicRegression:
    def __init__(self, n_features: int, discount: float = 0.99, var_discount: float = 1.0,
                 m0: Optional[np.ndarray] = None, C0_scale: float = 1.0,
                 n0: float = 2.0, S0: float = 1e-4):
        if not (0 < discount <= 1 and 0 < var_discount <= 1):
            raise ValueError("discounts must be in (0, 1]")
        self.p, self.delta, self.beta_v = n_features, discount, var_discount
        self.m = np.zeros(n_features) if m0 is None else np.asarray(m0, float).copy()
        self.C = np.eye(n_features) * C0_scale * S0
        self.n, self.S = n0, S0

    def run(self, X: np.ndarray, y: np.ndarray) -> DLMForecast:
        X, y = np.asarray(X, float), np.asarray(y, float)
        T = len(y)
        mean, scale, dof = np.full(T, np.nan), np.full(T, np.nan), np.full(T, np.nan)
        coef = np.full((T, self.p), np.nan)
        for t in range(T):
            R = self.C / self.delta
            x = X[t]
            if np.isfinite(x).all():
                f = x @ self.m
                Q = x @ R @ x + self.S
                mean[t], scale[t], dof[t] = f, np.sqrt(Q), self.n
            if np.isfinite(x).all() and np.isfinite(y[t]):
                e = y[t] - f
                A = R @ x / Q
                n_new = self.beta_v * self.n + 1.0
                S_new = self.S + (self.S / n_new) * (e * e / Q - 1.0)
                S_new = max(S_new, 1e-12)
                self.m = self.m + A * e
                self.C = (S_new / self.S) * (R - np.outer(A, A) * Q)
                self.C = 0.5 * (self.C + self.C.T)        # keep symmetric
                self.n, self.S = n_new, S_new
            else:
                self.C = R                                # time passes, uncertainty grows
            coef[t] = self.m
        return DLMForecast(mean, scale, dof, coef)
