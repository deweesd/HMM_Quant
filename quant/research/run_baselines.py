"""
quant/research/run_baselines.py
───────────────────────────────
Walk-forward the baseline strategies on the stored universe and print a table.

    python -m quant.research.run_baselines [--since 2019-01-01] [--train 365D --test 90D]
"""

import argparse
import sys

import numpy as np
import pandas as pd

from quant.backtest.engine import BacktestConfig
from quant.data import quality, store
from quant.data.universe import SYMBOLS
from quant.research.baselines import EqualWeightLong, TimeSeriesMomentum
from quant.research.walkforward import walk_forward


def load_universe(since=None, symbols=SYMBOLS, clean=True):
    """Hourly OHLCV panel + funding. With clean=True, venue faults are removed
    first (quality.clean_ohlcv): corrupt spike candles dropped, absurd wicks clipped."""
    frames = {}
    for s in symbols:
        df = store.read(store.OHLCV, s)
        if df.empty:
            continue
        frames[s] = quality.clean_ohlcv(df)[0] if clean else df
    panel = {f: pd.DataFrame({s: d[f] for s, d in frames.items()}).sort_index()
             for f in ("open", "high", "low", "close", "volume")}
    start = panel["close"].index.min() if since is None else pd.Timestamp(since, tz="UTC")
    full = pd.date_range(start, panel["close"].index.max(), freq="h", tz="UTC", name="timestamp")
    panel = {k: v.reindex(full) for k, v in panel.items()}
    funding = store.load_panel(symbols, field="funding_rate", dataset=store.FUNDING).reindex(full)
    return panel, funding


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2019-01-01")
    ap.add_argument("--train", default="365D")
    ap.add_argument("--test", default="90D")
    args = ap.parse_args(argv)

    panel, funding = load_universe(args.since)
    print(f"Universe {list(panel['close'].columns)} | {panel['close'].index[0]:%Y-%m-%d} → "
          f"{panel['close'].index[-1]:%Y-%m-%d} | {len(panel['close']):,} hourly bars")

    cfg = BacktestConfig(rebalance_band=0.02, max_gross=2.0)
    strategies = [
        EqualWeightLong(),
        TimeSeriesMomentum(long_only=True),
        TimeSeriesMomentum(),
    ]
    names = ["equal_weight_long", "ts_momentum_long_only", "ts_momentum_long_short"]
    rows = {}
    for name, strat in zip(names, strategies):
        wf = walk_forward(strat, panel, funding, train=args.train, test=args.test, config=cfg,
                          n_trials=len(strategies))
        led = wf.backtest.ledger[wf.backtest.ledger.index >= wf.folds[0].test_start]
        s = wf.summary
        rows[name] = {
            "CAGR %": s["cagr_pct"], "Vol %": s["ann_vol_pct"], "Sharpe": s["sharpe"],
            "Sortino": s["sortino"], "MaxDD %": s["max_drawdown_pct"], "Calmar": s["calmar"],
            "DSR": s["deflated_sharpe"], "Gross": s.get("avg_gross"), "Net": s.get("avg_net"),
            "Turnover/yr": s.get("turnover_ann"),
            "Fees $": led["fees"].sum(), "Slip $": led["slippage"].sum(), "Funding $": led["funding"].sum(),
            "Assumed fund %": 100 * s["assumed_funding_share"],
            "Liquidated": s["liquidated_at"],
        }
    out = pd.DataFrame(rows).T
    with pd.option_context("display.width", 250, "display.max_columns", 30, "display.float_format", "{:,.2f}".format):
        print(out)
    print(f"\nOut-of-sample from {wf.folds[0].test_start:%Y-%m-%d}; {wf.summary['folds']} folds; "
          f"$100k start; fees 5bps, slippage 0.1σ, band 2%. DSR counts {len(strategies)} trials.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
