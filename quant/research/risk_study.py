"""
quant/research/risk_study.py
────────────────────────────
Development-period study of risk-control setups (2019 → 2024 ONLY).

    python -m quant.research.risk_study [--out results.json]

The 2025–26 holdout was spent by the pre-registered study (docs/OOS_RESULTS.md)
and is removed from the data before anything runs, so nothing here can be
tuned against it. Every variant adds to the Deflated Sharpe trial count.
"""

import argparse
import json
import sys
import time

import numpy as np
import pandas as pd

from quant.backtest.engine import BacktestConfig
from quant.research import metrics
from quant.research.baselines import EqualWeightLong, TimeSeriesMomentum
from quant.research.run_baselines import load_universe
from quant.research.walkforward import walk_forward
from quant.risk.overlays import (ExpectedShortfallLimit, PortfolioVolTarget, PositionLimits,
                                 RiskManagedStrategy, RiskPipeline, SmoothWeights, daily_returns)

DEV_START, DEV_END = "2019-01-01", pd.Timestamp("2025-01-01", tz="UTC")
PRIOR_TRIALS = 7                                    # from the pre-registered study

CRISES = {
    "COVID crash (Mar 2020)":   ("2020-03-01", "2020-04-01"),
    "May 2021 crash":           ("2021-05-10", "2021-06-01"),
    "LUNA collapse (May 2022)": ("2022-05-05", "2022-05-20"),
    "FTX collapse (Nov 2022)":  ("2022-11-05", "2022-11-20"),
}

BASE_CFG = dict(rebalance_band=0.02, max_gross=2.0)
BRAKES = dict(dd_brake_start=0.10, dd_brake_full=0.30, dd_brake_floor=0.25,
              cb_loss=0.08, cb_window=24, cb_cooldown=72)


def variants():
    vt = PortfolioVolTarget(target=0.20, halflife_days=30)
    limits = PositionLimits(max_weight=0.35, max_gross=1.5, max_net=1.0)
    es = ExpectedShortfallLimit(limit=0.05, level=0.975)
    smooth = SmoothWeights(halflife=2)
    wk = lambda: TimeSeriesMomentum(lookback_days=30, weekly=True)
    return {
        "V0 TSMOM daily (pre-registered)": (TimeSeriesMomentum(lookback_days=30), BASE_CFG),
        "V1 + weekly + smoothing":         (RiskManagedStrategy(wk(), RiskPipeline([smooth])), BASE_CFG),
        "V2 + portfolio vol target":       (RiskManagedStrategy(wk(), RiskPipeline([smooth, vt])), BASE_CFG),
        "V3 + limits + ES cap":            (RiskManagedStrategy(wk(), RiskPipeline([smooth, vt, limits, es])), BASE_CFG),
        "V4 + DD brake + circuit breaker": (RiskManagedStrategy(wk(), RiskPipeline([smooth, vt, limits, es])),
                                            {**BASE_CFG, **BRAKES}),
        "EW long + full risk stack":       (RiskManagedStrategy(EqualWeightLong(), RiskPipeline([vt, limits, es])),
                                            {**BASE_CFG, **BRAKES}),
        "EW long (benchmark, no risk)":    (EqualWeightLong(), BASE_CFG),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    panel, funding = load_universe(DEV_START)
    panel = {k: v[v.index < DEV_END] for k, v in panel.items()}
    funding = funding[funding.index < DEV_END]
    assert panel["close"].index.max() < DEV_END, "holdout data leaked into the dev study"

    vs = variants()
    n_trials = PRIOR_TRIALS + len(vs)
    rows, crisis_rows, boot_rows, out = [], {}, {}, {}
    for name, (strat, cfg) in vs.items():
        t0 = time.perf_counter()
        wf = walk_forward(strat, panel, funding, train="365D", test="90D", embargo="24h",
                          config=BacktestConfig(**cfg), n_trials=n_trials)
        bt, s = wf.backtest, wf.summary
        oos0 = wf.folds[0].test_start
        eq = bt.equity[bt.equity.index >= oos0]
        led = bt.ledger[bt.ledger.index >= oos0]
        rows.append({"variant": name, "CAGR%": s["cagr_pct"], "Vol%": s["ann_vol_pct"], "Sharpe": s["sharpe"],
                     "Sortino": s["sortino"], "MaxDD%": s["max_drawdown_pct"], "Calmar": s["calmar"],
                     "DSR": s["deflated_sharpe"], "Gross": s.get("avg_gross"), "Turn/yr": s.get("turnover_ann"),
                     "Costs$": led["fees"].sum() + led["slippage"].sum(), "Fund$": led["funding"].sum(),
                     "CB trips": bt.circuit_breaker_trips,
                     "Liquidated": bt.liquidated_at is not None})
        crisis_rows[name] = {c: round(100 * (eq[(eq.index >= a) & (eq.index < b)].iloc[-1] /
                                             eq[(eq.index >= a) & (eq.index < b)].iloc[0] - 1), 1)
                             for c, (a, b) in CRISES.items()}
        daily = eq[eq.index.hour == 23].pct_change().dropna()
        bs = metrics.block_bootstrap(daily, n_paths=2000, block=20, horizon=365)
        boot_rows[name] = {
            "Sharpe p5/p50/p95": f"{bs.sharpe.quantile(.05):.2f} / {bs.sharpe.median():.2f} / {bs.sharpe.quantile(.95):.2f}",
            "1y MaxDD p5/p50": f"{bs.max_drawdown_pct.quantile(.05):.0f}% / {bs.max_drawdown_pct.median():.0f}%",
            "P(1y loss)": f"{100 * (bs.cagr_pct < 0).mean():.0f}%",
            "P(1y DD worse than -40%)": f"{100 * (bs.max_drawdown_pct < -40).mean():.0f}%",
        }
        out[name] = {"summary": {k: (str(v) if not isinstance(v, (int, float)) else v) for k, v in s.items()},
                     "crises": crisis_rows[name], "bootstrap": boot_rows[name]}
        print(f"  {name:34s} {time.perf_counter() - t0:5.1f}s", flush=True)

    fmt = {"display.width": 260, "display.max_columns": 30, "display.float_format": "{:,.2f}".format}
    with pd.option_context(*[x for kv in fmt.items() for x in kv]):
        print(f"\nDevelopment OOS {wf.folds[0].test_start:%Y-%m-%d} → {DEV_END:%Y-%m-%d} (holdout excluded). "
              f"DSR trial count = {n_trials}.")
        print(pd.DataFrame(rows).set_index("variant"))
        print("\nCrisis windows — return over the window (%):")
        print(pd.DataFrame(crisis_rows).T)
        print("\nBlock bootstrap (20-day blocks, 2,000 one-year paths):")
        print(pd.DataFrame(boot_rows).T)
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(out, fh, indent=2, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
