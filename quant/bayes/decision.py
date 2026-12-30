"""
quant/bayes/decision.py
───────────────────────
Buy / sell / hold from a Student-t predictive distribution.

    p_up   = P(return > cost)        p_down = P(return < −cost)
    BUY  if p_up   ≥ threshold
    SELL if p_down ≥ threshold
    HOLD otherwise

Size for an active signal is fractional Kelly on the cost-adjusted edge,
(|mean| − cost) / variance × kelly_fraction, capped at max_abs. When the
forecast is uncertain both probabilities sit near 0.5 and the answer is HOLD —
the no-trade zone comes from the model's own uncertainty, which is exactly
what prevents the constant flipping that sank the HMM strategy.
"""

import numpy as np
from scipy import stats


def decide(mean, scale, dof, cost: float = 0.0, threshold: float = 0.6,
           kelly_fraction: float = 0.25, max_abs: float = 1.0):
    """Returns (signal ∈ {−1, 0, +1}, size ≥ 0, p_up, p_down) as arrays."""
    mean, scale, dof = (np.asarray(v, float) for v in (mean, scale, dof))
    scale = np.where(scale > 0, scale, np.nan)
    p_up = 1.0 - stats.t.cdf((cost - mean) / scale, dof)
    p_down = stats.t.cdf((-cost - mean) / scale, dof)
    signal = np.where(p_up >= threshold, 1, np.where(p_down >= threshold, -1, 0))
    with np.errstate(divide="ignore", invalid="ignore"):     # dof ≤ 2 → infinite variance → size 0
        var = scale ** 2 * np.where(dof > 2, dof / (dof - 2), np.inf)
    edge = np.maximum(np.abs(mean) - cost, 0.0)
    size = np.where(signal != 0, np.clip(kelly_fraction * edge / var, 0.0, max_abs), 0.0)
    signal = np.where(np.isfinite(p_up), signal, 0)
    size = np.where(np.isfinite(size), size, 0.0)
    return signal, size, p_up, p_down
