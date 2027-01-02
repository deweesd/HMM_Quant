"""
quant/paper/rules.py
────────────────────
Pre-registered stop rules (docs/PAPER_TRADING_RULES.md) as pure functions of
the paper equity marks, the shadow backtest and the implementation cost.

evaluate() returns every rule currently in breach as (level, code, message);
the trader decides what is new (warn episodes fire once) and acts on halt/kill.
"""

from typing import List, Tuple

import numpy as np
import pandas as pd

from quant.paper.config import RULES, StopRules

BARS = 252.0
Breach = Tuple[str, str, str]


def drawdown(marks: pd.Series, start_equity: float) -> float:
    peak = max(start_equity, float(marks.max()))
    return float(marks.iloc[-1]) / peak - 1.0


def realised_vol(marks: pd.Series, window: int) -> float:
    r = marks.pct_change().dropna()
    return float(r.iloc[-window:].std() * np.sqrt(BARS)) if len(r) >= window else float("nan")


def tracking_error(marks: pd.Series, shadow: pd.Series, window: int) -> float:
    d = (marks.pct_change() - shadow.pct_change()).dropna()
    return float(d.iloc[-window:].std() * np.sqrt(BARS)) if len(d) >= window else float("nan")


def gap(marks: pd.Series, shadow: pd.Series, window: int = 0) -> float:
    """Relative growth of paper vs shadow over the last `window` sessions (0 = since start)."""
    if len(marks) < 2:
        return 0.0
    k = 0 if window <= 0 or window >= len(marks) else len(marks) - 1 - window
    return float((marks.iloc[-1] / marks.iloc[k]) / (shadow.iloc[-1] / shadow.iloc[k]) - 1.0)


def annual_cost(total_cost: float, marks: pd.Series) -> float:
    n = max(len(marks) - 1, 1)
    return float(total_cost / marks.mean() / (n / BARS))


def evaluate(marks: pd.Series, shadow: pd.Series, start_equity: float, total_cost: float,
             rules: StopRules = RULES) -> List[Breach]:
    out: List[Breach] = []
    n_ret = len(marks) - 1
    dd = drawdown(marks, start_equity)
    if dd <= rules.dd_kill:
        out.append(("kill", "dd_kill", f"Drawdown {100*dd:.2f}% ≤ {100*rules.dd_kill:.0f}%"))
    elif dd <= rules.dd_warn:
        out.append(("warn", "dd_warn", f"Drawdown {100*dd:.2f}% ≤ {100*rules.dd_warn:.0f}%"))

    vol = realised_vol(marks, rules.vol_window)
    if vol == vol and vol >= rules.vol_kill:
        out.append(("kill", "vol_kill", f"{rules.vol_window}-session vol {100*vol:.2f}% ≥ {100*rules.vol_kill:.0f}%"))

    if shadow is not None and len(shadow) == len(marks) and shadow.notna().all():
        te = tracking_error(marks, shadow, rules.te_window)
        if te == te and te >= rules.te_halt:
            out.append(("halt", "te_halt", f"Tracking error {100*te:.2f}% ≥ {100*rules.te_halt:.1f}%"))
        elif te == te and te >= rules.te_warn:
            out.append(("warn", "te_warn", f"Tracking error {100*te:.2f}% ≥ {100*rules.te_warn:.1f}%"))
        g = gap(marks, shadow)
        if g <= rules.gap_kill:
            out.append(("kill", "gap_kill", f"Paper vs shadow gap {100*g:+.2f}% ≤ {100*rules.gap_kill:.0f}%"))
        if n_ret >= rules.gap3m_window:
            g3 = gap(marks, shadow, rules.gap3m_window)
            if g3 <= rules.gap3m_warn:
                out.append(("warn", "gap3m_warn", f"{rules.gap3m_window}-session gap {100*g3:+.2f}% ≤ "
                                                  f"{100*rules.gap3m_warn:.0f}%"))

    if n_ret >= rules.cost_min_sessions:
        c = annual_cost(total_cost, marks)
        if c > rules.cost_kill:
            out.append(("kill", "cost_kill", f"Implementation cost {100*c:.2f}%/yr > {100*rules.cost_kill:.1f}%/yr"))
    return out
