"""
quant/multiasset/study.py
─────────────────────────
Development study of the multi-asset hybrid, exactly as pre-registered in
docs/THESIS_MULTIASSET.md. 2005 → 2024 only; the holdout is never loaded.

    python -m quant.multiasset.study [--out results.json]
"""

import argparse
import json
import sys

import numpy as np
import pandas as pd

from quant.backtest.engine import BacktestConfig
from quant.multiasset.data import BARS_PER_YEAR, CRYPTO, ETFS, load_daily_panel
from quant.multiasset.strategies import RiskParityBook, StaticWeights, TrendOnRiskParity
from quant.research import metrics
from quant.research.walkforward import walk_forward
from quant.risk.overlays import ExpectedShortfallLimit, PositionLimits, RiskManagedStrategy, RiskPipeline

DEV_END = "2025-01-01"
PRIOR_TRIALS = 19
CRISES = {"GFC (Oct 07–Mar 09)": ("2007-10-09", "2009-03-09"),
          "COVID (Feb–Mar 20)": ("2020-02-19", "2020-03-23"),
          "2022 stocks+bonds": ("2022-01-03", "2022-12-30"),
          "Crypto winter 2018": ("2018-01-01", "2018-12-31")}


def config(crypto_fee_bps: float = 10.0, brakes: bool = True) -> BacktestConfig:
    fees = {"default": 1.0, **{c: crypto_fee_bps for c in CRYPTO}}
    short = {"default": 0.005 / BARS_PER_YEAR, **{c: 0.10 / BARS_PER_YEAR for c in CRYPTO}}
    kw = dict(fee_bps=fees, slippage_k=0.02, vol_lookback=20, maintenance_margin=0.25,
              assumed_funding_per_hour=0.0, short_fee_per_bar=short,
              borrow_spread_per_bar=0.015 / BARS_PER_YEAR, rebalance_band=0.02, max_gross=2.0)
    if brakes:
        kw.update(dd_brake_start=0.08, dd_brake_full=0.20, dd_brake_floor=0.25,
                  cb_loss=0.06, cb_window=5, cb_cooldown=10)
    return BacktestConfig(**kw)


def overlays():
    return RiskPipeline([PositionLimits(max_weight=0.6, max_gross=2.0, max_net=2.0),
                         ExpectedShortfallLimit(limit=0.02, level=0.975, window_days=252, min_days=60, hour=None)])


def candidates(assets=None):
    return {"M1 risk parity": RiskParityBook(assets=assets),
            "M2 trend L/S on RP": TrendOnRiskParity(long_only=False, assets=assets),
            "M3 trend long/flat on RP": TrendOnRiskParity(long_only=True, assets=assets)}


def _period(eq: pd.Series, a, b) -> float:
    x = eq[(eq.index >= pd.Timestamp(a, tz="UTC")) & (eq.index <= pd.Timestamp(b, tz="UTC") + pd.Timedelta(days=1))]
    return 100 * (x.iloc[-1] / x.iloc[0] - 1) if len(x) > 1 else np.nan


def _row(name, wf, spy_ret):
    s, eq, led = wf.summary, wf.oos_equity, wf.backtest.ledger[wf.backtest.ledger.index >= wf.oos_equity.index[0]]
    r = eq.pct_change()
    crypto_era = eq[eq.index >= pd.Timestamp("2017-07-01", tz="UTC")]
    rc = crypto_era.pct_change().dropna()
    w = wf.backtest.weights[wf.backtest.weights.index >= eq.index[0]]
    row = {"variant": name, "CAGR%": s["cagr_pct"], "Vol%": s["ann_vol_pct"], "Sharpe": s["sharpe"],
           "MaxDD%": s["max_drawdown_pct"], "DSR": s["deflated_sharpe"],
           "Sharpe 17-24": rc.mean() / rc.std() * np.sqrt(BARS_PER_YEAR),
           "Corr SPY": r.corr(spy_ret.reindex(r.index)),
           "Avg gross": s.get("avg_gross"), "Avg crypto wt%": 100 * w[[c for c in CRYPTO if c in w]].abs().sum(axis=1).mean(),
           "Turn/yr": s.get("turnover_ann"),
           "Costs %/yr": 100 * (led["fees"].sum() + led["slippage"].sum()) / eq.mean() / (len(eq) / BARS_PER_YEAR),
           "Financing %/yr": 100 * led["financing"].sum() / eq.mean() / (len(eq) / BARS_PER_YEAR),
           "CB trips": wf.backtest.circuit_breaker_trips}
    for k, (a, b) in CRISES.items():
        row[k + " %"] = _period(eq, a, b)
    return row


def run(strats, panel, cash, cfg, n_trials, spy_ret, wrap=True):
    rows, curves = [], {}
    for name, st in strats.items():
        strat = RiskManagedStrategy(st, overlays()) if wrap else st
        wf = walk_forward(strat, panel, None, train="365D", test="90D", embargo="24h",
                          config=cfg, n_trials=n_trials, cash_rate=cash)
        rows.append(_row(name, wf, spy_ret))
        curves[name] = wf.oos_equity
        print(f"  done: {name}", flush=True)
    return rows, curves


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    panel, cash = load_daily_panel(end=DEV_END)
    assert panel["close"].index.max() < pd.Timestamp(DEV_END, tz="UTC"), "holdout leaked into dev study"
    spy_ret = panel["close"]["SPY"].pct_change()
    n_trials = PRIOR_TRIALS + 3

    bench = {"Bench SPY buy&hold": StaticWeights({"SPY": 1.0}, "spy"),
             "Bench 60/40 SPY/IEF": StaticWeights({"SPY": 0.6, "IEF": 0.4}, "6040")}
    b_rows, b_curves = run(bench, panel, cash, config(brakes=False), n_trials, spy_ret, wrap=False)
    m_rows, m_curves = run(candidates(), panel, cash, config(), n_trials, spy_ret)
    d_rows, _ = run({k + " [ETF only]": v for k, v in candidates(list(ETFS)).items()},
                    panel, cash, config(), n_trials, spy_ret)
    f_rows, _ = run({k + " [crypto fee 25bp]": v for k, v in candidates().items()},
                    panel, cash, config(crypto_fee_bps=25.0), n_trials, spy_ret)

    table = pd.DataFrame(b_rows + m_rows).set_index("variant")
    sixty = table.loc["Bench 60/40 SPY/IEF"]
    verdict = {}
    for r in m_rows:
        n = r["variant"]
        checks = {"Sharpe ≥ 0.6": r["Sharpe"] >= 0.6, "MaxDD ≤ 25%": r["MaxDD%"] >= -25,
                  "Sharpe ≥ 60/40": r["Sharpe"] >= sixty["Sharpe"],
                  "2022 > 60/40": r["2022 stocks+bonds %"] > sixty["2022 stocks+bonds %"]}
        verdict[n] = {"checks": checks, "pass": all(checks.values()), "dsr": r["DSR"]}

    yearly = pd.DataFrame({k: v.resample("YE").last().pct_change().mul(100)
                           for k, v in {**b_curves, **m_curves}.items()})
    yearly.index = yearly.index.year
    boot = {}
    for k, v in m_curves.items():
        bs = metrics.block_bootstrap(v.pct_change().dropna(), n_paths=2000, block=20, horizon=252)
        boot[k] = {"sharpe_p5_p50_p95": [float(bs.sharpe.quantile(q)) for q in (.05, .5, .95)],
                   "p_losing_year": float((bs.cagr_pct < 0).mean()),
                   "p_dd_worse_15": float((bs.max_drawdown_pct < -15).mean())}

    with pd.option_context("display.width", 250, "display.max_columns", 40, "display.max_rows", 80,
                           "display.float_format", "{:,.2f}".format):
        print(f"\nDev OOS {table.index.size} runs, → {DEV_END} (holdout excluded). DSR trials = {n_trials}.\n")
        print(table.T)
        print("\nDiagnostics (not candidates):")
        print(pd.DataFrame(d_rows + f_rows).set_index("variant")[["CAGR%", "Sharpe", "MaxDD%", "Sharpe 17-24", "2022 stocks+bonds %"]])
        print("\nPre-registered criteria:")
        for k, v in verdict.items():
            print(f"  {k:28s} {'PASS' if v['pass'] else 'FAIL'}  DSR {v['dsr']:.2f}  " +
                  "  ".join(f"{c}:{'✓' if ok else '✗'}" for c, ok in v["checks"].items()))
        print("\nBootstrap (2,000 one-year paths):")
        for k, v in boot.items():
            p5, p50, p95 = v["sharpe_p5_p50_p95"]
            print(f"  {k:28s} Sharpe {p5:.2f}/{p50:.2f}/{p95:.2f}  P(losing yr) {100*v['p_losing_year']:.0f}%  "
                  f"P(DD>15%) {100*v['p_dd_worse_15']:.0f}%")
        print("\nYearly returns (%):")
        print(yearly.round(1))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump({"table": table.reset_index().to_dict("records"),
                       "diagnostics": d_rows + f_rows, "verdict": verdict, "bootstrap": boot,
                       "yearly": yearly.round(2).to_dict()}, fh, indent=2, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
