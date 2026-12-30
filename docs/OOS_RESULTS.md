# Out-of-Sample Results: pre-registered study (2026-12-29)

Design, parameters and pass/fail criteria were fixed in [THESIS.md](THESIS.md), committed in
`5a98ecd` before this run. Reproduce with `python -m quant.research.oos_study`.

Universe: 10 assets, 2019-01 → 2026-12-29 (70,075 hourly bars). Rolling walk-forward: 365-day
train, 24h embargo, 90-day test. Costs: 5 bps fee, 0.1σ slippage, real Hyperliquid funding
(assumed 0.01%/8h before May 2023), 2× gross cap, 2% rebalance band. $100k start.

> **Corrected 2026-12-29:** re-run after data cleaning was added (5 bars in 2019–2026; see
> [RESULTS_2017_2018.md](RESULTS_2017_2018.md)). This is a bug-fix re-run of the same frozen study, not
> a new test. Figures below are corrected; **the verdict is unchanged** (holdout Sharpe 0.49 both times).

> **Data note, 2026-12-30:** these results used Binance.US for BNB in 2025–26, which by then was
> nearly untraded (median ~1 BNB/hour). BNB now comes from OKX from 2023 on. The study is not re-run:
> BNB is 1 of 10 assets, the holdout verdict was decided on the recorded run, and re-running would look at
> the spent holdout again. New studies use the OKX series.

## Headline

| Strategy | Dev Sharpe (2020–24) | **Holdout Sharpe (2025–26)** | Holdout CAGR | Holdout MaxDD | Holdout turnover/yr |
|---|---|---|---|---|---|
| Equal-weight long (benchmark) | 1.10 | **−0.55** | −37.5% | −71.9% | 23× |
| **TSMOM long/short (primary)** | 1.08 | **0.49** | **+12.7%** | **−36.1%** | 129× |
| TSMOM long-only | 1.50 | −0.03 | −5.6% | −44.3% | 51× |
| HMM regime (current site, ported) | −2.32 | −3.27 | −69.2% | −91.1% | 719× |

## Verdict against the pre-registered criteria (TSMOM long/short)

| # | Criterion | Result | |
|---|---|---|---|
| 1 | Holdout Sharpe ≥ 0.5 | 0.49 | **FAIL** (by 0.01) |
| 2 | Holdout Sharpe > benchmark | 0.49 vs −0.55 | PASS |
| 3 | Holdout max DD smaller than benchmark | −36.1% vs −71.9% | PASS |
| 4 | Dev Sharpe > 0 for ≥ 3 of 4 lookbacks | 14d 1.15, 30d 1.08, 60d 0.33, 90d −0.05 | PASS (3/4) |

**The primary strategy fails the pre-registered test.** By the rules set in advance, that
stands: no re-tuning against the holdout. Deflated Sharpe on the holdout is 0.24, far from
the 0.95 that would indicate skill.

## What the evidence says

1. **The defensive half of the thesis held up.** In a holdout where the market fell 37% a year,
   long/short trend following made +12.7% a year with half the drawdown, and was positive in
   2026 (+28.9%) while the benchmark lost 47.4%. Shorting in downtrends worked.
2. **The edge is thin and fragile.** Dev Sharpe drops from ~1.1 at 14–30 day lookbacks to ~0
   at 60–90 days, so results depend on the horizon more than a robust effect should. Long-only
   trend's strong dev result (Sharpe 1.50, DSR 0.97) collapsed out of sample (−0.03): its
   development years were mostly a bull market.
3. **Costs are the biggest controllable drag.** TSMOM long/short traded 129× its capital a
   year in the holdout, paying ~$86k in fees and slippage on a $100k start. Daily
   vol-rescaling plus a 2% band churns positions. Reducing turnover is the first engineering lever.
4. **The live HMM strategy is confirmed to have no edge.** It lost 99% in development and 69% a
   year in the holdout, turning over ~700–800× a year from hourly regime flips. It should not
   generate trade signals. (Its hourly flipping is what Phase 1's regime v2 must fix.)
5. **Funding matters for longs.** The perp benchmark paid heavy funding (13–14%/yr on BTC/ETH).
   Long exposure held as spot would avoid it, so long-only results here are understated relative to spot.

## Consequences for the plan

- **The holdout is now spent.** Any change made after seeing these numbers (lower turnover,
  regime overlays) must be developed on 2019–2024 only, and its true out-of-sample test is
  **forward paper trading** from here on. Re-running on 2025–26 would no longer be out of sample.
- Next research priorities, all on development data:
  1. turnover control (wider band, weekly decisions, signal smoothing, cost-aware rebalancing);
  2. regime v2 as a *risk overlay* on trend (scale gross exposure), not as a signal;
  3. diversifying signals: cross-sectional momentum, funding-rate carry.
- The trial count for the Deflated Sharpe carries forward (7 so far) and grows with every variant tried.
