"""
quant/paper/config.py
─────────────────────
Frozen M3 definition and the pre-registered paper-trading rules
(docs/PAPER_TRADING_RULES.md). Changing anything in make_strategy() or
engine_config() is a NEW strategy (new Deflated Sharpe trial), not a tweak.
"""

from dataclasses import dataclass
from datetime import time

from quant.backtest.engine import BacktestConfig
from quant.multiasset.data import CRYPTO, ETFS
from quant.multiasset.study import config as _study_config, overlays as _study_overlays
from quant.multiasset.strategies import TrendOnRiskParity
from quant.risk.overlays import RiskManagedStrategy

STRATEGY_COMMIT = "92479ee"
ASSETS = tuple(ETFS) + tuple(CRYPTO)
NY = "America/New_York"


def make_strategy():
    return RiskManagedStrategy(TrendOnRiskParity(long_only=True), _study_overlays())


def engine_config(initial_equity: float = 100_000.0) -> BacktestConfig:
    cfg = _study_config()
    cfg.initial_equity = float(initial_equity)
    return cfg


def is_crypto(asset: str) -> bool:
    return asset in CRYPTO


@dataclass(frozen=True)
class StopRules:
    dd_warn: float = -0.10
    dd_kill: float = -0.13
    vol_kill: float = 0.12
    vol_window: int = 63
    te_warn: float = 0.010
    te_halt: float = 0.015
    te_window: int = 63
    gap3m_warn: float = -0.01
    gap3m_window: int = 63
    gap_kill: float = -0.02
    cost_kill: float = 0.008
    cost_min_sessions: int = 63
    recon_tol: float = 0.01          # fraction of equity
    parity_ok: float = 1e-6          # |Δw| ≤ this: identical
    parity_halt: float = 0.005       # |Δw| > this: HALT; in between: WARN data_revision
    step_fail_halt: int = 3


RULES = StopRules()


@dataclass(frozen=True)
class Schedule:
    """Time windows, New York clock. Offsets are from the session's open/close."""
    mark_after_close_min: int = 75          # 17:15 ET on a normal day
    opg_earliest: time = time(19, 5)         # Alpaca queues opg orders from 19:00 ET
    opg_latest_before_open_min: int = 10     # ... and rejects them after 09:28 ET
    etf_fallback_after_open_min: int = 15    # 09:45 ET
    crypto_after_open_min: int = 30          # 10:00 ET = the backtest's crypto open
    reconcile_after_open_min: int = 60       # 10:30 ET
    stale_data_next_day: time = time(9, 0)   # no bar for session d by 09:00 ET next day → HALT


SCHEDULE = Schedule()

CRYPTO_FEE_EST = 0.0025       # Alpaca tier-1 taker, used for the cost rule's fee estimate
CRYPTO_QTY_STEP = 1e-6
MIN_ORDER_NOTIONAL = 1.0


# ── Broker funding constraint (amendment 1 to the pre-registration) ─────────
# Alpaca crypto is cash-only (non-marginable), so crypto cannot be held on the
# margin loan the backtest lets the whole book use. Whenever M3 targets crypto,
# the ETF sleeve is scaled so ETFs + crypto ≤ 1 − buffer of equity. Applied to
# the raw strategy weights (before the engine's brakes), identically in the live
# plan and in the "feasible shadow" the stop rules compare against.
FUNDING_BUFFER = 0.005


def fund_crypto_from_etfs(w, assets=ASSETS, buffer: float = FUNDING_BUFFER):
    """w: 1-D array (one row) or DataFrame (rows) of weights over `assets`. Returns the same type."""
    import numpy as np
    import pandas as pd
    if isinstance(w, pd.DataFrame):
        out = w.copy()
        cc = [a for a in out.columns if is_crypto(a)]
        ec = [a for a in out.columns if not is_crypto(a)]
        c = out[cc].clip(lower=0).sum(axis=1)
        e = out[ec].clip(lower=0).sum(axis=1)
        room = (1.0 - buffer - c).clip(lower=0.0)
        s = np.where((c > 0) & (e > room), room / e.where(e > 0, 1.0), 1.0)
        out[ec] = out[ec].mul(s, axis=0)
        return out
    w = np.asarray(w, dtype=float).copy()
    mask = np.array([is_crypto(a) for a in assets])
    c, e = np.clip(w[mask], 0, None).sum(), np.clip(w[~mask], 0, None).sum()
    room = max(0.0, 1.0 - buffer - c)
    if c > 0 and e > room:
        w[~mask] *= room / e
    return w
