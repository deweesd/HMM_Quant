# Risk-Control Study: development period only (2026-12-29)

Reproduce: `python -m quant.research.risk_study`. Data is cut at 2025-01-01 inside the
runner (with an assertion), because the 2025–26 holdout was spent by the pre-registered study.
Out-of-sample span: 2020-01-02 → 2024-12-31 (rolling walk-forward, 365D train / 90D test).
Deflated Sharpe trial count is now **14** (7 prior + 7 here).

## Why risk control comes first

- **Correlation:** average pairwise correlation of daily returns across the 10 coins was
  0.49–0.71 per year. Ten coins behave like two or three independent bets.
- **Consequence:** the pre-registered trend strategy sized each coin assuming independence. It
  targeted 20% annual volatility and actually ran at 42% (46% in the holdout).

## Risk stack (`quant/risk/`, plus engine options)

| Layer | Where | What it does |
|---|---|---|
| Signal smoothing + weekly decisions | overlay / strategy | Cuts turnover from noisy daily re-sizing |
| Portfolio vol target (20%) | overlay | Sizes by √(wᵀΣw) with an EWMA covariance (30-day half-life), so correlation is priced in |
| Position limits | overlay | 35% per asset, 1.5× gross, 1.0× net |
| Expected-shortfall cap | overlay | Historical 1-day 97.5% ES of current weights ≤ 5% of equity |
| Drawdown brake | engine | Full size above −10% drawdown, linear down to 25% size at −30% |
| Circuit breaker | engine | A loss of more than 8% in 24h → flat for 72h |

All overlays are causal, checked by perturbation tests. The engine controls use only equity up to the previous close.

## Results

> **Corrected 2026-12-29** after data cleaning was added (see [RESULTS_2017_2018.md](RESULTS_2017_2018.md)):
> 5 bars removed or clipped in 2019–2026, mostly XRP at the July 2023 fallback join. Figures below
> are from the cleaned data; conclusions are unchanged.

| Variant | CAGR | Vol | Sharpe | Max DD | Turnover/yr | Fees + slippage | DSR |
|---|---|---|---|---|---|---|---|
| V0 trend, daily (pre-registered) | 44.0% | 42.0% | 1.08 | −47.5% | 94× | $142.7k | 0.75 |
| V1 + weekly + smoothing | 31.5% | 39.9% | 0.89 | −52.0% | 55× | $35.9k | 0.60 |
| V2 + portfolio vol target | 16.8% | 21.0% | 0.84 | −38.1% | 46× | $27.5k | 0.56 |
| V3 + limits + ES cap | 16.6% | 20.9% | 0.84 | −38.1% | 46× | $26.8k | 0.55 |
| **V4 + DD brake + circuit breaker** | 15.0% | 16.6% | 0.92 | **−29.6%** | 30× | $17.0k | 0.63 |
| **EW long + full risk stack** | 20.8% | 17.8% | **1.15** | **−24.1%** | 10× | $1.0k | 0.80 |
| EW long (benchmark, no risk) | 74.6% | 79.4% | 1.10 | −79.4% | 33× | $20.3k | 0.76 |

**Crisis windows** (return over the window):

| | COVID Mar-20 | May-21 crash | LUNA May-22 | FTX Nov-22 |
|---|---|---|---|---|
| V0 trend daily | +13.5% | −13.9% | +34.7% | −12.0% |
| V4 full trend stack | +6.7% | −10.4% | +11.1% | −3.8% |
| EW + full risk stack | −11.5% | −8.1% | −5.5% | −3.3% |
| EW benchmark | −32.6% | −34.5% | −31.4% | −27.2% |

**Block bootstrap** (2,000 one-year paths built from 20-day blocks of actual returns):

| | Sharpe p5 / p50 / p95 | 1y max DD p5 / p50 | P(losing year) | P(1y DD < −40%) |
|---|---|---|---|---|
| V0 trend daily | −0.60 / 1.11 / 2.74 | −45% / −26% | 19% | 10% |
| V4 full trend stack | −0.76 / 1.00 / 2.60 | −24% / −12% | 19% | **0%** |
| EW + full risk stack | −0.70 / 1.13 / 3.03 | −25% / −13% | 19% | **0%** |
| EW benchmark | −0.52 / 1.13 / 2.94 | −74% / −49% | 25% | **70%** |

## Findings

1. **Risk control reshapes outcomes without adding edge.** Sharpe stays in a 0.84–1.15 band across
   every variant, but the worst outcomes shrink dramatically. Max drawdown falls from −47% to −30%
   (trend) and from −79% to −24% (equal weight). The chance of a 40%+ drawdown within a year falls
   from 70% to 0% for equal weight.
2. **Turnover control pays for itself in costs, not Sharpe.** Weekly decisions with smoothing cut
   fees and slippage by 75% ($143k → $36k) but lost some signal (Sharpe 1.08 → 0.89).
3. **The portfolio vol target does most of the work.** At these settings the ES cap and position
   limits barely bind (V2 ≈ V3), and the circuit breaker tripped 0–1 times. They stay in as
   backstops for gap moves, not as active controls.
4. **Risk-managed equal-weight long matched or beat risk-managed trend on 2020–24.** Much of the
   apparent value is risk-managed crypto beta, not the trend signal. Caveat: 2020–24 was mostly a
   bull market. In the 2025–26 holdout unmanaged equal weight lost 37%/yr while trend long/short
   made money, so long bias is exactly what this period cannot judge.
5. **Nothing is statistically safe yet.** Every variant has a ~1-in-5 chance of a losing year,
   a 5th-percentile one-year Sharpe below zero, and a DSR under 0.95.

## Backtesting-library evaluation (tested against the pinned stack, Python 3.12)

| Library | Conflicts with pins | Decision |
|---|---|---|
| skfolio 1.18 | none | **Adopt (Phase 2):** HRP, risk parity, CVaR budgeting, purged CV |
| QuantStats 0.0.86 | none | **Adopt:** standard tearsheets |
| NautilusTrader 1.231 | none | **Adopt later:** paper/live execution (same code in backtest and live) and an independent cross-check of our engine |
| vectorbt | downgrades numpy 2.6 → 2.5.5 (numba) | Research-only in a separate environment, if ever |
| Riskfolio-Lib | downgrades numpy; heavy dependencies | Skip; skfolio covers it |
| freqtrade 2026.11 | none | Skip as core: single-pair bot, not portfolio-level |
| backtrader, bt | none | Skip: backtrader is unmaintained; bt overlaps with ours |

Our engine stays the accounting core. No library above models portfolio-level long/short
perps with funding, liquidation and walk-forward in one place, and ours is covered by reconciliation and causality tests.

## Next

- ~~A one-shot test on untouched 2017–2018 data~~: done, both candidates passed. See
  [RESULTS_2017_2018.md](RESULTS_2017_2018.md).
- Phase 2 allocation with skfolio (HRP / risk budgeting vs. the current equal-risk weighting).
- Hold long exposure as spot where possible; perp funding cost the risk-managed long book ~$34k.
