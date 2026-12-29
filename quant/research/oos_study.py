"""
quant/research/oos_study.py
───────────────────────────
The pre-registered out-of-sample study defined in docs/THESIS.md.

    python -m quant.research.oos_study [--out results.json]

One rolling walk-forward per strategy from 2019 to today (365D train, 24h
embargo, 90D test). Out-of-sample equity is then split into:
  development  — first test window → 2024-12-31
  holdout      — 2025-01-01 → end   (sealed; never used for design)
TSMOM lookback variants are reported on the development period ONLY.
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
from quant.research.hmm_regime import HMMRegime
from quant.research.run_baselines import load_universe
from quant.research.walkforward import walk_forward

DEV_START = "2019-01-01"
HOLDOUT_START = pd.Timestamp("2025-01-01", tz="UTC")
N_TRIALS = 7          # 4 strategies + 3 extra TSMOM lookbacks (THESIS.md §3)
CFG = BacktestConfig(rebalance_band=0.02, max_gross=2.0)


def _segment(equity: pd.Series, weights: pd.DataFrame, ledger: pd.DataFrame, start, end=None) -> dict:
    m = (equity.index >= start) & ((equity.index < end) if end is not None else True)
    eq, w, led = equity[m], weights[m], ledger[m]
    s = metrics.summary(eq, w, n_trials=N_TRIALS)
    s.update({"fees": led["fees"].sum(), "slippage": led["slippage"].sum(), "funding": led["funding"].sum(),
              "start": eq.index[0].strftime("%Y-%m-%d"), "end": eq.index[-1].strftime("%Y-%m-%d")})
    return s


def _yearly(equity: pd.Series) -> dict:
    y = equity.resample("YE").last()
    first = equity.iloc[0]
    rets = y.pct_change()
    rets.iloc[0] = y.iloc[0] / first - 1
    return {str(k.year): round(100 * v, 1) for k, v in rets.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    panel, funding = load_universe(DEV_START)
    print(f"Data {panel['close'].index[0]:%Y-%m-%d} → {panel['close'].index[-1]:%Y-%m-%d}, "
          f"{len(panel['close']):,} bars, assets {list(panel['close'].columns)}", flush=True)

    strategies = {
        "equal_weight_long": EqualWeightLong(),
        "tsmom_long_short":  TimeSeriesMomentum(lookback_days=30),
        "tsmom_long_only":   TimeSeriesMomentum(lookback_days=30, long_only=True),
        "hmm_regime":        HMMRegime(),
    }
    robustness = {f"tsmom_ls_{d}d": TimeSeriesMomentum(lookback_days=d) for d in (14, 60, 90)}

    results = {"holdout_start": str(HOLDOUT_START.date()), "strategies": {}, "robustness_dev_only": {}}
    for name, strat in {**strategies, **robustness}.items():
        t0 = time.perf_counter()
        wf = walk_forward(strat, panel, funding, train="365D", test="90D", embargo="24h", config=CFG)
        bt = wf.backtest
        oos_start = wf.folds[0].test_start
        dev = _segment(bt.equity, bt.weights, bt.ledger, oos_start, HOLDOUT_START)
        if name in robustness:
            results["robustness_dev_only"][name] = {"dev": dev}
        else:
            hold = _segment(bt.equity, bt.weights, bt.ledger, HOLDOUT_START)
            results["strategies"][name] = {
                "dev": dev, "holdout": hold,
                "yearly_pct": _yearly(bt.equity[bt.equity.index >= oos_start]),
                "assumed_funding_share": bt.assumed_funding_share,
                "liquidated_at": str(bt.liquidated_at) if bt.liquidated_at is not None else None,
            }
        print(f"  {name:22s} done in {time.perf_counter() - t0:6.1f}s", flush=True)

    rows = []
    for name, r in results["strategies"].items():
        for seg in ("dev", "holdout"):
            s = r[seg]
            rows.append({"strategy": name, "segment": seg, "period": f"{s['start']}→{s['end']}",
                         "CAGR%": s["cagr_pct"], "Vol%": s["ann_vol_pct"], "Sharpe": s["sharpe"],
                         "Sortino": s["sortino"], "MaxDD%": s["max_drawdown_pct"], "Calmar": s["calmar"],
                         "DSR": s["deflated_sharpe"], "Gross": s.get("avg_gross"), "Net": s.get("avg_net"),
                         "Turn/yr": s.get("turnover_ann"), "Fees$": s["fees"], "Slip$": s["slippage"],
                         "Fund$": s["funding"]})
    for name, r in results["robustness_dev_only"].items():
        s = r["dev"]
        rows.append({"strategy": name, "segment": "dev", "period": f"{s['start']}→{s['end']}",
                     "CAGR%": s["cagr_pct"], "Vol%": s["ann_vol_pct"], "Sharpe": s["sharpe"],
                     "Sortino": s["sortino"], "MaxDD%": s["max_drawdown_pct"], "Calmar": s["calmar"],
                     "DSR": s["deflated_sharpe"], "Gross": s.get("avg_gross"), "Net": s.get("avg_net"),
                     "Turn/yr": s.get("turnover_ann"), "Fees$": s["fees"], "Slip$": s["slippage"],
                     "Fund$": s["funding"]})
    table = pd.DataFrame(rows).set_index(["strategy", "segment"])
    with pd.option_context("display.width", 260, "display.max_columns", 30,
                           "display.float_format", "{:,.2f}".format):
        print(table)
        print("\nYearly OOS returns (%):")
        print(pd.DataFrame({k: v["yearly_pct"] for k, v in results["strategies"].items()}))

    if args.out:
        with open(args.out, "w") as fh:
            json.dump(results, fh, indent=2, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
