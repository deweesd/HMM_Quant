"""
quant/research/stress_2017_2018.py
──────────────────────────────────
The one-shot test pre-registered in docs/THESIS_2017_2018.md. Run once.

    python -m quant.research.stress_2017_2018 [--out results.json]
"""

import argparse
import json
import sys

import pandas as pd

from quant.backtest.engine import BacktestConfig
from quant.research import metrics
from quant.research.risk_study import variants
from quant.research.run_baselines import load_universe
from quant.research.walkforward import walk_forward

START, END = "2017-01-01", pd.Timestamp("2019-01-01", tz="UTC")
ASSETS = ("BTC", "ETH", "LTC")
N_TRIALS = 16
CANDIDATES = {
    "A. Trend + full risk stack":    "V4 + DD brake + circuit breaker",
    "B. EW long + full risk stack":  "EW long + full risk stack",
    "ref: EW long, no risk":         "EW long (benchmark, no risk)",
    "ref: TSMOM daily (V0)":         "V0 TSMOM daily (pre-registered)",
}


def _period(eq: pd.Series, a, b=None) -> dict:
    m = (eq.index >= pd.Timestamp(a, tz="UTC")) & ((eq.index < pd.Timestamp(b, tz="UTC")) if b else True)
    e = eq[m]
    s = metrics.summary(e, n_trials=N_TRIALS)
    return {"return_pct": 100 * (e.iloc[-1] / e.iloc[0] - 1), "max_dd_pct": s["max_drawdown_pct"],
            "sharpe": s["sharpe"], "vol_pct": s["ann_vol_pct"], "dsr": s["deflated_sharpe"],
            "start": e.index[0].strftime("%Y-%m-%d"), "end": e.index[-1].strftime("%Y-%m-%d")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    panel, funding = load_universe(START, symbols=ASSETS)
    panel = {k: v[v.index < END] for k, v in panel.items()}
    funding = funding.reindex(columns=list(ASSETS))
    funding = funding[funding.index < END]
    assert panel["close"].index.max() < END and list(panel["close"].columns) == list(ASSETS)
    assert funding.notna().sum().sum() == 0, "expected no observed funding before 2019"

    vs = variants()
    res, curves = {}, {}
    for label, key in CANDIDATES.items():
        strat, cfg = vs[key]
        wf = walk_forward(strat, panel, funding, train="90D", test="90D", embargo="24h",
                          config=BacktestConfig(**cfg), n_trials=N_TRIALS)
        bt = wf.backtest
        eq = bt.equity[bt.equity.index >= wf.folds[0].test_start]
        # Sanity: no hourly equity move above 50% at ≤2× gross unless the data is broken.
        worst = eq.pct_change().abs().max()
        if bt.liquidated_at is None and worst > 0.5:
            raise RuntimeError(f"{label}: implausible hourly equity move {worst:.0%} at "
                               f"{eq.pct_change().abs().idxmax()} — check data quality")
        curves[label] = eq
        res[label] = {"full": _period(eq, wf.folds[0].test_start.strftime("%Y-%m-%d")),
                      "2017": _period(eq, wf.folds[0].test_start.strftime("%Y-%m-%d"), "2018-01-01"),
                      "2018": _period(eq, "2018-01-01"),
                      "liquidated": str(bt.liquidated_at) if bt.liquidated_at is not None else None,
                      "cb_trips": bt.circuit_breaker_trips,
                      "avg_gross": float(bt.weights[bt.weights.index >= wf.folds[0].test_start].abs().sum(axis=1).mean())}

    ew18 = res["ref: EW long, no risk"]["2018"]["return_pct"]
    A, B = res["A. Trend + full risk stack"], res["B. EW long + full risk stack"]
    verdict = {
        "A1 2018 return > -15%":            (A["2018"]["return_pct"] > -15, A["2018"]["return_pct"]),
        "A2 2018 max DD >= -35%":           (A["2018"]["max_dd_pct"] >= -35, A["2018"]["max_dd_pct"]),
        "A3 full-span Sharpe > 0.5":        (A["full"]["sharpe"] > 0.5, A["full"]["sharpe"]),
        "B1 full-span max DD >= -40%":      (B["full"]["max_dd_pct"] >= -40, B["full"]["max_dd_pct"]),
        "B2 2018 loss < half of EW loss":   (B["2018"]["return_pct"] > ew18 / 2, B["2018"]["return_pct"]),
    }
    res["verdict"] = {k: {"pass": bool(p), "value": v} for k, (p, v) in verdict.items()}
    res["unmanaged_ew_2018_return_pct"] = ew18

    rows = []
    for label in CANDIDATES:
        r = res[label]
        for seg in ("2017", "2018", "full"):
            s = r[seg]
            rows.append({"candidate": label, "period": f"{seg} ({s['start']}→{s['end']})",
                         "Return%": s["return_pct"], "MaxDD%": s["max_dd_pct"], "Sharpe": s["sharpe"],
                         "Vol%": s["vol_pct"], "DSR": s["dsr"]})
    with pd.option_context("display.width", 220, "display.max_columns", 20,
                           "display.float_format", "{:,.2f}".format):
        print(pd.DataFrame(rows).set_index(["candidate", "period"]))
        print()
        for label in CANDIDATES:
            print(f"{label:32s} avg gross {res[label]['avg_gross']:.2f}, CB trips {res[label]['cb_trips']}, "
                  f"liquidated {res[label]['liquidated']}")
        print("\nVerdict (pre-registered criteria):")
        for k, v in res["verdict"].items():
            print(f"  {'PASS' if v['pass'] else 'FAIL'}  {k:34s} value = {v['value']:.2f}")
        q = pd.DataFrame({k: v.resample("QE").last() for k, v in curves.items()})
        print("\nQuarterly returns (%):")
        print((q.pct_change() * 100).round(1).iloc[1:])
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(res, fh, indent=2, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
