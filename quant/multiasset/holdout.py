"""
quant/multiasset/holdout.py
───────────────────────────
ONE-SHOT holdout of M3 (trend long/flat on risk parity), frozen at commit
92479ee, judged by the criteria in docs/THESIS_MULTIASSET.md (addendum,
commit ba4661c). Do not re-run to "improve" anything: the span is spent.

    python -m quant.multiasset.holdout
"""

import sys

import numpy as np
import pandas as pd

from quant.multiasset.data import BARS_PER_YEAR, load_daily_panel
from quant.multiasset.strategies import StaticWeights, TrendOnRiskParity
from quant.multiasset.study import config, overlays
from quant.research.metrics import drawdown
from quant.research.walkforward import walk_forward
from quant.risk.overlays import RiskManagedStrategy

HOLDOUT_START = pd.Timestamp("2025-01-01", tz="UTC")


def _stats(eq: pd.Series, led: pd.DataFrame) -> dict:
    r = eq.pct_change().dropna()
    yrs = len(r) / BARS_PER_YEAR
    return {"Return %": 100 * (eq.iloc[-1] / eq.iloc[0] - 1), "CAGR %": 100 * ((eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1),
            "Vol %": 100 * r.std() * np.sqrt(BARS_PER_YEAR), "Sharpe": r.mean() / r.std() * np.sqrt(BARS_PER_YEAR),
            "MaxDD %": 100 * drawdown(eq).min(),
            "Costs+fin %/yr": 100 * (led["fees"] + led["slippage"] + led["financing"]).sum() / eq.mean() / yrs}


def main() -> int:
    panel, cash = load_daily_panel()
    last = panel["close"].index[-1]
    runs = {"M3 trend long/flat on RP": (RiskManagedStrategy(TrendOnRiskParity(long_only=True), overlays()), config()),
            "SPY buy&hold": (StaticWeights({"SPY": 1.0}), config(brakes=False)),
            "60/40 SPY/IEF": (StaticWeights({"SPY": 0.6, "IEF": 0.4}), config(brakes=False))}
    rows, curves, m3 = {}, {}, None
    for name, (strat, cfg) in runs.items():
        wf = walk_forward(strat, panel, None, train="365D", test="90D", embargo="24h", config=cfg, cash_rate=cash)
        eq, led = wf.backtest.equity, wf.backtest.ledger
        h = eq.index >= HOLDOUT_START
        rows[name] = _stats(eq[h], led[h])
        curves[name] = eq[h]
        if name.startswith("M3"):
            m3 = wf
            dev = eq[(eq.index >= wf.folds[0].test_start) & ~h]
            rd = dev.pct_change().dropna()
            rows[name]["(dev Sharpe re-check)"] = rd.mean() / rd.std() * np.sqrt(BARS_PER_YEAR)

    s = rows["M3 trend long/flat on RP"]
    checks = {"Sharpe ≥ 0.4": s["Sharpe"] >= 0.4, "MaxDD ≥ −15%": s["MaxDD %"] >= -15,
              "Vol ≤ 10%": s["Vol %"] <= 10, "No liquidation & costs ≤ 0.8%/yr":
              m3.backtest.liquidated_at is None and s["Costs+fin %/yr"] <= 0.8}

    with pd.option_context("display.width", 200, "display.float_format", "{:,.2f}".format):
        print(f"HOLDOUT {HOLDOUT_START:%Y-%m-%d} → {last:%Y-%m-%d}  ({(curves['SPY buy&hold'].size - 1)} trading days)\n")
        print(pd.DataFrame(rows).T.to_string())
        print("\nCriteria:")
        for k, ok in checks.items():
            print(f"  {'✓' if ok else '✗'} {k}")
        print(f"\nVERDICT: {'PASS → paper trading' if all(checks.values()) else 'FAIL → M3 does not go live'}")
        yr = pd.DataFrame({k: v.resample("YE").last() for k, v in curves.items()})
        yr = pd.concat([pd.DataFrame({k: [v.iloc[0]] for k, v in curves.items()}), yr]).pct_change().dropna() * 100
        yr.index = [str(i.year) + (" (to date)" if i.year == last.year and last.month < 12 else "") for i in
                    pd.DatetimeIndex(yr.index)]
        print("\nCalendar returns (%):"); print(yr.round(1))
        w = m3.backtest.weights[m3.backtest.weights.index >= HOLDOUT_START]
        print("\nM3 average holdout weights (%):"); print((100 * w.mean()).round(1).to_string())
        print(f"\nM3 latest weights ({w.index[-1]:%Y-%m-%d}):"); print((100 * w.iloc[-1]).round(1).to_string())
        m = curves["M3 trend long/flat on RP"]
        print(f"\nM3 worst drawdown trough: {drawdown(m).idxmin():%Y-%m-%d}; circuit-breaker trips (full run): "
              f"{m3.backtest.circuit_breaker_trips}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
