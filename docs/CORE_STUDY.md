# Market-neutral core sleeve — development study (2019 → 2024)

Run: `python -m quant.research.core_study`. Development data only. The script asserts that no
bar on or after 2025-01-01 is loaded. The 2025–26 holdout stays untouched.
Walk-forward: 365-day training window, 24h embargo, 90-day test folds. The out-of-sample span covers 2021–2024.
Deflated Sharpe trial count: 19 (16 earlier + these 3).

## Setup
- **Universe:** the 10 Phase 0 coins.
- **Decisions:** weekly, Sunday 23:00 UTC, filled at the next bar's open.
- **Features:** each is cross-sectionally z-scored and winsorised at ±3.
  - 4-week momentum.
  - 1-week reversal.
  - 4-week volatility.
  - 4-week funding (0 before Hyperliquid history).
- **Target:** next-week return minus the cross-sectional mean.
- **Neutrality:** weights are projected so that Σw = 0 and Σβw = 0, using trailing 90-day betas to the equal-weight market.
- **Risk stack:** fixed before the run, never tuned.
  - Vol target 10%.
  - Max 25% per asset, gross ≤ 2, |net| ≤ 0.2.
  - ES(97.5%) cap of 2.5%.
  - Drawdown brake from 5% to 15%.
  - Circuit breaker at −4% in 24h.

## Results (out-of-sample folds, after all costs)

| | XS momentum (baseline) | Bayes pooled | Bayes dynamic (DLM) |
|---|---|---|---|
| CAGR | +1.1% | +2.4% | −2.5% |
| Vol | 8.1% | 7.0% | 5.0% |
| Sharpe | 0.18 | 0.37 | −0.48 |
| Max DD | −14.7% | −12.5% | −15.0% |
| Deflated Sharpe | 0.07 | 0.15 | 0.00 |
| Mean weekly IC (t-stat) | 0.01 (0.4) | −0.02 (−0.7) | −0.02 (−0.8) |
| Beta to market | 0.01 | 0.00 | 0.00 |
| Corr. to trend sleeve (V4) | 0.24 | 0.08 | 0.10 |
| Corr. to long sleeve | 0.11 | 0.03 | 0.06 |
| Avg gross | 0.28 | 0.19 | 0.08 |
| Weeks with a position | 100% | 52% | 42% |
| Fees + slippage | $9.6k | $8.9k | $4.2k |
| 50% / 90% interval coverage | – | 61% / 89% | 71% / 93% |
| Bootstrap Sharpe p5 / p50 / p95 | −1.64 / 0.17 / 1.85 | −1.38 / 0.32 / 2.15 | −2.27 / −0.54 / 1.24 |
| P(losing year) | 46% | 39% | 68% |

Yearly returns (%):

| | 2021 | 2022 | 2023 | 2024 |
|---|---|---|---|---|
| XS momentum | +4.3 | −3.4 | +3.4 | −2.5 |
| Bayes pooled | −0.2 | +1.8 | +14.1 | −0.6 |
| Bayes dynamic | −6.2 | −3.7 | +3.2 | −2.6 |

## Verdict: the construction works, the signal does not

1. **The neutral construction works.** Beta to the market is 0.00–0.01, and correlation to the
   trend and long sleeves is 0.03–0.24. As a diversifier, the sleeve is built correctly.
2. **There is no forecasting edge.** The information coefficient is indistinguishable from zero for
   every variant. The Bayes pooled Sharpe of 0.37 comes almost entirely from one year (2023, +14%),
   while its IC is slightly negative. It fails the deflated-Sharpe test (0.15, against a bar of 0.95).
3. **The Bayesian layer behaves as designed.** It sees no edge, so it mostly stays flat: positions
   in 42–52% of weeks and low gross. Its intervals are, if anything, too wide (61% realised
   vs 50% nominal), so the model is under-confident, not over-confident. That is the safe failure mode.
4. **Costs are meaningful.** For the baseline they are about 2.4% of capital a year, which is
   larger than its net return.

## What this does and doesn't rule out
- **Breadth.** Ten coins is a small cross-section. At realistic ICs, weekly rank
  signals need roughly 30 or more names before they separate from noise. The result says
  "no edge in these four features across these 10 coins". It does not say market-neutral fails.
- **No feature tuning on this data.** Searching for features that rescue these numbers would be overfitting
  the dev set. Any new signal is a new pre-registered trial (the count goes to 20+).
- **Candidates with a structural reason to pay:**
  - **Funding and basis carry:** short perps with high funding, long those with low funding,
    neutral. This harvests a known premium rather than predicting prices. Hyperliquid funding
    only starts in 2023, so it needs another exchange's funding history.
  - **A wider universe:** the top 30–50 coins, with survivorship-safe membership.
