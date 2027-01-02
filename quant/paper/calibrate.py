"""
quant/paper/calibrate.py
────────────────────────
    python -m quant.paper.calibrate      (QUANT_DATA_DIR must point at the store)

Calibrate M3 paper-trading stop rules and account size. DEV DATA ONLY (< 2025-01-01).
Nothing here changes M3; it only measures what a healthy M3 does, so kill rules
fire rarely when it is healthy and quickly when it is broken.

  A. Block bootstrap of dev daily returns -> false-kill rates per threshold,
     plus detection power against three "broken" scenarios.
  B. Historical stress windows: would the rules have fired in 2008 / 2020 / 2022?
  C. Paper-vs-shadow execution sim (whole shares, Alpaca crypto fee, fill noise)
     at several account sizes -> tracking error and cumulative gap.
  D. Cost sensitivity (crypto 25 bps taker, slippage x2).
"""
import sys
import numpy as np
import pandas as pd

from quant.multiasset.data import BARS_PER_YEAR, CRYPTO, load_daily_panel
from quant.multiasset.strategies import TrendOnRiskParity
from quant.multiasset.study import config, overlays
from quant.research.metrics import drawdown
from quant.research.walkforward import walk_forward
from quant.risk.overlays import RiskManagedStrategy
from quant.backtest.engine import run_backtest
from quant.paper.config import fund_crypto_from_etfs, make_strategy

DEV_END = "2025-01-01"
A = BARS_PER_YEAR


def run(cfg):
    panel, cash = load_daily_panel(end=DEV_END)
    strat = RiskManagedStrategy(TrendOnRiskParity(long_only=True), overlays())
    wf = walk_forward(strat, panel, None, train="365D", test="90D", embargo="24h", config=cfg, cash_rate=cash)
    return panel, wf


def boot(r, n, T, block, seed):
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(T / block))
    st = rng.integers(0, len(r) - block + 1, size=(n, nb))
    idx = (st[:, :, None] + np.arange(block)[None, None, :]).reshape(n, -1)[:, :T]
    return r[idx]


def first_trip_dd(paths, thr):
    eq = np.cumprod(1 + paths, axis=1)
    dd = eq / np.maximum.accumulate(eq, axis=1) - 1
    hit = dd <= thr
    return np.where(hit.any(1), hit.argmax(1), np.inf)


def first_trip_vol(paths, thr, win=63):
    c = np.cumsum(np.pad(paths, ((0, 0), (1, 0))), axis=1)
    c2 = np.cumsum(np.pad(paths ** 2, ((0, 0), (1, 0))), axis=1)
    s, s2 = c[:, win:] - c[:, :-win], c2[:, win:] - c2[:, :-win]
    vol = np.sqrt(np.maximum(s2 / win - (s / win) ** 2, 0) * A)
    hit = vol >= thr
    t = np.where(hit.any(1), hit.argmax(1) + win, np.inf)
    return t


def main():
    panel, wf = run(config())
    bt = wf.backtest
    oos0 = wf.folds[0].test_start
    eq = bt.equity[bt.equity.index >= oos0]
    r = eq.pct_change().dropna()
    rn = r.to_numpy()
    w = bt.weights[bt.weights.index >= oos0]
    led = bt.ledger[bt.ledger.index >= oos0]
    yrs = len(r) / A
    print(f"DEV OOS {r.index[0]:%Y-%m-%d} -> {r.index[-1]:%Y-%m-%d}  n={len(r)}")
    print(f"  CAGR {100*((eq.iloc[-1]/eq.iloc[0])**(1/yrs)-1):.2f}%  vol {100*r.std()*np.sqrt(A):.2f}%  "
          f"Sharpe {r.mean()/r.std()*np.sqrt(A):.2f}  MaxDD {100*drawdown(eq).min():.2f}%")
    gross = w.abs().sum(axis=1)
    print(f"  gross: mean {gross.mean():.2f}  p95 {gross.quantile(.95):.2f}  max {gross.max():.2f}  "
          f"days>1.0 {100*(gross>1).mean():.1f}%   crypto wt mean {100*w[list(CRYPTO)].sum(axis=1).mean():.1f}%")
    rv63 = r.rolling(63).std() * np.sqrt(A)
    print(f"  rolling-63d vol: median {100*rv63.median():.1f}%  p99 {100*rv63.quantile(.99):.1f}%  max {100*rv63.max():.1f}%")
    cost = (led["fees"] + led["slippage"] + led["financing"]).sum() / eq.mean() / yrs
    print(f"  costs+fin {100*cost:.2f}%/yr")

    # ---------- A. bootstrap false-kill & power ----------
    N, T = 20000, 252
    dd_grid = [-0.08, -0.10, -0.12, -0.13, -0.15, -0.20]
    vol_grid = [0.08, 0.10, 0.12, 0.15]
    mu, sd = rn.mean(), rn.std()
    scen = {"healthy": rn,
            "zero-edge (SR 0)": rn - mu,
            "losing (SR -0.5)": rn - mu - 0.5 * sd / np.sqrt(A),
            "2x size bug": 2 * rn,
            "3x size bug": 3 * rn}
    for block in (21, 63):
        print(f"\nA. Bootstrap block={block}, {N} paths: P(rule trips within 3 / 6 / 12 months)")
        for name, base in scen.items():
            p = boot(base, N, T, block, seed=block)
            row = []
            for thr in dd_grid:
                t = first_trip_dd(p, thr)
                row.append(f"DD{int(thr*100)}: " + "/".join(f"{100*(t<h).mean():4.1f}" for h in (63, 126, 252)))
            for thr in vol_grid:
                t = first_trip_vol(p, thr)
                row.append(f"vol{int(thr*100)}: " + "/".join(f"{100*(t<h).mean():4.1f}" for h in (63, 126, 252)))
            print(f"  {name:18s} " + " | ".join(row))
        h = boot(rn, N, T, block, seed=block)
        eqh = np.cumprod(1 + h, 1)
        mdd = (eqh / np.maximum.accumulate(eqh, 1) - 1).min(1)
        print(f"  healthy 12m maxDD percentiles: p50 {100*np.median(mdd):.1f}  p95 {100*np.quantile(mdd,.05):.1f}  "
              f"p99 {100*np.quantile(mdd,.01):.1f}  p99.9 {100*np.quantile(mdd,.001):.1f}")
        sr = h.mean(1) / h.std(1) * np.sqrt(A)
        print(f"  healthy 12m Sharpe: p5 {np.quantile(sr,.05):.2f}  p1 {np.quantile(sr,.01):.2f}  P(SR<0) {100*(sr<0).mean():.1f}%")

    # ---------- B. historical stress ----------
    print("\nB. Stress windows (dev OOS path, brakes on)")
    for a, b, lab in [("2007-10-01", "2009-06-30", "GFC"), ("2013-05-01", "2013-09-30", "Taper"),
                      ("2015-08-01", "2016-02-29", "2015-16"), ("2018-10-01", "2018-12-31", "Q4 2018"),
                      ("2020-02-15", "2020-04-30", "COVID"), ("2022-01-01", "2022-12-31", "2022"),
                      ("2018-01-01", "2018-12-31", "crypto 2018")]:
        x = eq[(eq.index >= pd.Timestamp(a, tz="UTC")) & (eq.index <= pd.Timestamp(b, tz="UTC"))]
        if len(x) < 5:
            continue
        rx = x.pct_change().dropna()
        print(f"  {lab:11s} ret {100*(x.iloc[-1]/x.iloc[0]-1):6.1f}%  maxDD {100*drawdown(x).min():6.1f}%  "
              f"max63dVol {100*rv63.reindex(x.index).max():5.1f}%  worst day {100*rx.min():5.2f}%")
    dd_full = drawdown(eq)
    print(f"  full-path maxDD {100*dd_full.min():.1f}% on {dd_full.idxmin():%Y-%m-%d}; "
          f"days below -8% {int((dd_full<-0.08).sum())}, below -10% {int((dd_full<-0.10).sum())}")

    # ---------- C. paper vs shadow execution sim ----------
    print("\nC. Paper vs shadow (dev OOS, whole-share ETFs, Alpaca crypto 25bps taker, fill noise)")
    o = panel["open"].reindex(index=bt.weights.index, columns=bt.weights.columns)
    c = panel["close"].reindex(index=bt.weights.index, columns=bt.weights.columns).ffill()
    sel = bt.weights.index >= oos0
    # Amendment 1: both paper and the feasible shadow trade the funded weights (crypto cash-funded).
    W = fund_crypto_from_etfs(bt.weights[sel]).to_numpy()
    O, C = o[sel].to_numpy(), c[sel].to_numpy()
    O = np.where(np.isnan(O), C, O)
    cols = list(bt.weights.columns)
    isc = np.array([k in CRYPTO for k in cols])


    tset = set(pd.DatetimeIndex(bt.trades["time"]))
    trade_rows = np.array([t in tset for t in bt.weights.index[sel]])
    half = np.array([{"SPY": .5, "EFA": 1, "EEM": 1.5, "IEF": 1, "TLT": 1, "GLD": 1, "DBC": 4}.get(k, 5) for k in cols]) / 1e4
    noise_sd = np.where(isc, 15, 5) / 1e4
    model_fee = np.where(isc, 10, 1) / 1e4
    alp_fee = np.where(isc, 25, 0.3) / 1e4      # crypto taker tier 1; ETF ~ regulatory fees
    # model slippage as in engine: k * sigma_20 ; approximate with close vol
    sig = pd.DataFrame(C).pct_change().rolling(20).std().bfill().to_numpy()
    model_slip = 0.02 * np.nan_to_num(sig)

    def sim(E0, paper, seed):
        rng = np.random.default_rng(seed)
        E, q = E0, np.zeros(len(cols))
        out = np.empty(len(W))
        for i in range(len(W)):
            E_open = E + np.nansum(q * (O[i] - (C[i-1] if i else O[i])))
            if trade_rows[i]:
                tgt = W[i] * E_open / O[i]
                tgt = np.nan_to_num(tgt)
                if paper:
                    tgt = np.where(isc, np.floor(np.abs(tgt) / 1e-4) * 1e-4 * np.sign(tgt), np.trunc(tgt))
                    if (np.abs(tgt) * O[i]).sum() > E_open:   # no margin for crypto: cap at cash
                        tgt *= E_open / (np.abs(tgt) * O[i]).sum()
                        tgt = np.where(isc, tgt, np.trunc(tgt))
                dq = tgt - q
                if paper:
                    px = O[i] * (1 + np.sign(dq) * (half + rng.normal(0, noise_sd)))
                    cost = np.nansum(np.abs(dq) * O[i] * alp_fee) + np.nansum(dq * (px - O[i]))
                else:
                    cost = np.nansum(np.abs(dq) * O[i] * (model_fee + model_slip[i]))
                E_open -= cost
                q = tgt
            E = E_open + np.nansum(q * (C[i] - O[i]))
            out[i] = E
        return out

    shadow = sim(1.0, False, 0)
    rs = np.diff(shadow) / shadow[:-1]
    for E0 in (10_000, 25_000, 50_000, 100_000, 250_000, 1_000_000):
        tes, gap3, gap12, worst_gap = [], [], [], []
        for s in range(20):
            p = sim(E0, True, s) / E0
            rp = np.diff(p) / p[:-1]
            d = rp - rs
            tes.append(d.std() * np.sqrt(A))
            g = p / shadow - 1
            gap12.append(np.mean([(p[k+252]/p[k]) / (shadow[k+252]/shadow[k]) - 1 for k in range(0, len(p)-253, 21)]))
            roll = [(p[k+252]/p[k]) / (shadow[k+252]/shadow[k]) - 1 for k in range(0, len(p)-253, 21)]
            worst_gap.append(min(roll))
            gap3.append(min((p[k+63]/p[k]) / (shadow[k+63]/shadow[k]) - 1 for k in range(0, len(p)-64, 21)))
        print(f"  ${E0:>9,}: TE ann {100*np.mean(tes):.2f}% (max {100*np.max(tes):.2f})  "
              f"mean 12m gap {100*np.mean(gap12):+.2f}%  worst 12m gap {100*np.min(worst_gap):+.2f}%  "
              f"worst 3m gap {100*np.min(gap3):+.2f}%")
    ts = pd.Series(shadow, index=bt.weights.index[sel])
    eqs = eq.reindex(ts.index)
    print(f"  sanity: shadow-sim vs engine CAGR {100*((ts.iloc[-1]/ts.iloc[0])**(1/yrs)-1):.2f}% vs "
          f"{100*((eqs.iloc[-1]/eqs.iloc[0])**(1/yrs)-1):.2f}%")

    # ---------- E. funding rule vs frozen M3 (amendment 1) ----------
    print("\nE. Funding rule (crypto cash-funded, ETF sleeve scaled) vs frozen M3, dev OOS")
    Wraw = make_strategy().weights(panel)
    _, cash = load_daily_panel(end=DEV_END)
    feas = run_backtest(panel, fund_crypto_from_etfs(Wraw), None, config(), cash_rate=cash)
    fro = run_backtest(panel, Wraw, None, config(), cash_rate=cash)
    fe, fr = feas.equity[feas.equity.index >= oos0], fro.equity[fro.equity.index >= oos0]
    d = (fe.pct_change() - fr.pct_change()).dropna()
    rel = fe / fr
    for lab, a in (("full dev", oos0), ("crypto era", pd.Timestamp("2017-07-01", tz="UTC"))):
        dd_, rr = d[d.index >= a], rel[rel.index >= a]
        rf, rz = fe[fe.index >= a].pct_change().dropna(), fr[fr.index >= a].pct_change().dropna()
        print(f"  {lab:10s} TE {100*dd_.std()*np.sqrt(A):.2f}%/yr  drag {100*dd_.mean()*A:+.2f}%/yr  "
              f"worst 252d {100*(rr/rr.shift(252)-1).min():+.2f}%  Sharpe feasible {rf.mean()/rf.std()*np.sqrt(A):.2f} "
              f"vs frozen {rz.mean()/rz.std()*np.sqrt(A):.2f}")
    print(f"  (full-panel weights equal walk-forward weights out of sample; final equity {fro.equity.iloc[-1]:.2f} vs "
          f"{bt.equity.iloc[-1]:.2f} differs only through one warm-up row before the first fold)")

    # ---------- D. cost sensitivity ----------
    print("\nD. Cost sensitivity (not a strategy variant: same signal, different cost model)")
    for lab, cfg in [("base (crypto 10bps)", config()), ("crypto 25bps", config(crypto_fee_bps=25)),
                     ("crypto 25bps + slip x2", None)]:
        if cfg is None:
            cfg = config(crypto_fee_bps=25)
            cfg.slippage_k *= 2
        _, wf2 = run(cfg)
        e2 = wf2.backtest.equity[wf2.backtest.equity.index >= oos0]
        l2 = wf2.backtest.ledger[wf2.backtest.ledger.index >= oos0]
        r2 = e2.pct_change().dropna()
        c2 = (l2["fees"] + l2["slippage"] + l2["financing"]).sum() / e2.mean() / yrs
        print(f"  {lab:24s} Sharpe {r2.mean()/r2.std()*np.sqrt(A):.2f}  CAGR {100*((e2.iloc[-1]/e2.iloc[0])**(1/yrs)-1):.2f}%  costs {100*c2:.2f}%/yr")
    return 0


if __name__ == "__main__":
    sys.exit(main())
