"""
quant/research/core_study.py
────────────────────────────
Development study of the market-neutral core sleeve (2019 → 2024 ONLY).

    python -m quant.research.core_study [--out results.json]

Variants: baseline momentum ranking vs. two Bayesian forecasters, all through
the same market-neutral risk stack. Reports performance, forecast skill
(information coefficient), Bayesian calibration, neutrality (beta to the
market) and correlation with the existing trend and long sleeves.
"""

import argparse
import json
import sys
import time

import numpy as np
import pandas as pd
from scipy import stats

from quant.backtest.engine import BacktestConfig
from quant.bayes.calibration import coverage
from quant.research import metrics
from quant.research.risk_study import variants as risk_variants
from quant.research.run_baselines import load_universe
from quant.research.walkforward import walk_forward
from quant.risk.overlays import (ExpectedShortfallLimit, PortfolioVolTarget, PositionLimits,
                                 RiskManagedStrategy, RiskPipeline)
from quant.sleeves.core_neutral import BayesDLMXS, BayesPooledXS, XSMomentum, weekly_dataset

DEV_START, DEV_END = "2019-01-01", pd.Timestamp("2025-01-01", tz="UTC")
PRIOR_TRIALS = 16

# Market-neutral risk settings, fixed a priori: half the directional sleeves'
# vol target, with brakes scaled to match.
MN_PIPELINE = lambda: RiskPipeline([PortfolioVolTarget(target=0.10, halflife_days=30),
                                    PositionLimits(max_weight=0.25, max_gross=2.0, max_net=0.2),
                                    ExpectedShortfallLimit(limit=0.025, level=0.975)])
MN_CFG = dict(rebalance_band=0.01, max_gross=2.0, dd_brake_start=0.05, dd_brake_full=0.15,
              dd_brake_floor=0.25, cb_loss=0.04, cb_window=24, cb_cooldown=72)


def _ic(strat, folds, ds) -> pd.Series:
    """Weekly Spearman IC of forecasts vs realised excess returns, test windows only."""
    out = []
    for fc, f in zip(strat.forecast_log, folds):
        w = fc[(fc.index >= f.test_start) & (fc.index < f.test_end)]
        tgt = ds["target"].reindex(w.index)
        for t in w.index:
            a, b = w.loc[t], tgt.loc[t]
            ok = a.notna() & b.notna()
            if ok.sum() >= 4 and a[ok].nunique() > 1:
                out.append((t, stats.spearmanr(a[ok], b[ok]).statistic))
    return pd.Series(dict(out)).sort_index()


def _calibration(strat, folds) -> dict:
    if not hasattr(strat, "calib_log"):
        return {}
    rows = []
    for c, f in zip(strat.calib_log, folds):
        if len(c):
            rows.append(c[(c["t"] >= f.test_start) & (c["t"] < f.test_end)])
    c = pd.concat(rows).dropna() if rows else pd.DataFrame()
    if c.empty:
        return {}
    return {"coverage_50": coverage(c.y, c["mean"], c["scale"], c["dof"], 0.5),
            "coverage_90": coverage(c.y, c["mean"], c["scale"], c["dof"], 0.9), "n": len(c)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    panel, funding = load_universe(DEV_START)
    panel = {k: v[v.index < DEV_END] for k, v in panel.items()}
    funding = funding[funding.index < DEV_END]
    assert panel["close"].index.max() < DEV_END, "holdout data leaked into the dev study"
    ds_full = weekly_dataset(panel, funding)

    # Reference sleeves for correlation (re-run on the same dev data).
    rv = risk_variants()
    refs = {}
    for label, key in (("trend", "V4 + DD brake + circuit breaker"), ("long", "EW long + full risk stack"),
                       ("market", "EW long (benchmark, no risk)")):
        strat, cfg = rv[key]
        wf = walk_forward(strat, panel, funding, train="365D", test="90D", embargo="24h",
                          config=BacktestConfig(**cfg))
        refs[label] = wf.oos_equity[wf.oos_equity.index.hour == 23].pct_change()

    core = {"Baseline: XS momentum": XSMomentum(), "Bayes pooled": BayesPooledXS(),
            "Bayes dynamic (DLM)": BayesDLMXS()}
    n_trials = PRIOR_TRIALS + len(core)
    rows, out = [], {}
    for name, inner in core.items():
        t0 = time.perf_counter()
        strat = RiskManagedStrategy(inner, MN_PIPELINE())
        wf = walk_forward(strat, panel, funding, train="365D", test="90D", embargo="24h",
                          config=BacktestConfig(**MN_CFG), n_trials=n_trials)
        s, bt = wf.summary, wf.backtest
        oos0 = wf.folds[0].test_start
        led = bt.ledger[bt.ledger.index >= oos0]
        daily = wf.oos_equity[wf.oos_equity.index.hour == 23].pct_change()
        mkt = refs["market"].reindex(daily.index)
        ok = daily.notna() & mkt.notna()
        beta = np.cov(daily[ok], mkt[ok])[0, 1] / np.var(mkt[ok])
        ic = _ic(inner, wf.folds, ds_full)
        cal = _calibration(inner, wf.folds)
        w = bt.weights[bt.weights.index >= oos0]
        dec = w[(w.index.hour == 23) & (w.index.day_of_week == 6)]
        rows.append({
            "variant": name, "CAGR%": s["cagr_pct"], "Vol%": s["ann_vol_pct"], "Sharpe": s["sharpe"],
            "MaxDD%": s["max_drawdown_pct"], "DSR": s["deflated_sharpe"],
            "IC mean": ic.mean(), "IC t": ic.mean() / ic.std() * np.sqrt(len(ic)) if len(ic) > 1 else np.nan,
            "Beta mkt": beta,
            "Corr trend": daily.corr(refs["trend"].reindex(daily.index)),
            "Corr long": daily.corr(refs["long"].reindex(daily.index)),
            "Gross": s.get("avg_gross"), "% weeks active": 100 * (dec.abs().sum(axis=1) > 1e-6).mean(),
            "Turn/yr": s.get("turnover_ann"), "Costs$": led["fees"].sum() + led["slippage"].sum(),
            "Fund$": led["funding"].sum(),
            "Cov50": cal.get("coverage_50", np.nan), "Cov90": cal.get("coverage_90", np.nan),
        })
        bs = metrics.block_bootstrap(daily.dropna(), n_paths=2000, block=20, horizon=365)
        out[name] = {"row": rows[-1], "bootstrap": {
            "sharpe_p5_p50_p95": [float(bs.sharpe.quantile(q)) for q in (.05, .5, .95)],
            "p_losing_year": float((bs.cagr_pct < 0).mean())},
            "yearly_pct": {str(k.year): round(100 * v, 1) for k, v in
                           wf.oos_equity.resample("YE").last().pct_change().dropna().items()}}
        print(f"  {name:24s} {time.perf_counter() - t0:6.1f}s", flush=True)

    with pd.option_context("display.width", 280, "display.max_columns", 30,
                           "display.float_format", "{:,.2f}".format):
        print(f"\nDev OOS → {DEV_END:%Y-%m-%d} (holdout excluded). DSR trials = {n_trials}.")
        print(pd.DataFrame(rows).set_index("variant").T)
        print("\nBootstrap (2,000 one-year paths):")
        for k, v in out.items():
            p5, p50, p95 = v["bootstrap"]["sharpe_p5_p50_p95"]
            print(f"  {k:24s} Sharpe p5/p50/p95 {p5:.2f}/{p50:.2f}/{p95:.2f}  P(losing year) {100*v['bootstrap']['p_losing_year']:.0f}%")
        print("\nYearly returns (%):")
        print(pd.DataFrame({k: v["yearly_pct"] for k, v in out.items()}))
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(out, fh, indent=2, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
