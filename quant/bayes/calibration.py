"""
quant/bayes/calibration.py
──────────────────────────
Checks that stated uncertainty is honest. A model claiming 90% intervals
should contain the outcome ~90% of the time; PIT values should be ~uniform.
Over-confident models (intervals too narrow) are how Bayesian sizing turns
dangerous, so calibration is checked before any forecast drives positions.
"""

import numpy as np
from scipy import stats


def pit(y, mean, scale, dof) -> np.ndarray:
    """Probability integral transform: predictive CDF at the realised value."""
    y, mean, scale, dof = (np.asarray(v, float) for v in (y, mean, scale, dof))
    ok = np.isfinite(y) & np.isfinite(mean) & (scale > 0)
    return stats.t.cdf((y[ok] - mean[ok]) / scale[ok], dof[ok] if np.ndim(dof) else dof)


def coverage(y, mean, scale, dof, level: float = 0.9) -> float:
    """Share of outcomes inside the central `level` predictive interval."""
    u = pit(y, mean, scale, dof)
    lo, hi = (1 - level) / 2, 1 - (1 - level) / 2
    return float(((u >= lo) & (u <= hi)).mean()) if len(u) else float("nan")


def ks_uniform(y, mean, scale, dof) -> float:
    """Kolmogorov–Smirnov p-value of PIT values against Uniform(0,1)."""
    u = pit(y, mean, scale, dof)
    return float(stats.kstest(u, "uniform").pvalue) if len(u) > 5 else float("nan")
