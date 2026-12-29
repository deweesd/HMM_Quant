# Strategy Thesis & Pre-Registered Out-of-Sample Test

**Written:** 2026-12-29, **before** any backtest of these strategies on this dataset was run.
The commit that adds this file precedes the commit that adds the results, so the git
history shows the hypotheses and pass/fail bar were fixed in advance.

## 1. Thesis: why this could make money

**Core claim:** crypto prices trend over multi-week horizons, and a risk-managed system
that rides those trends (long in uptrends, short or flat in downtrends, with position size
set by volatility) earns a better risk-adjusted return than holding.

Why the effect should exist, and why it might persist:

1. **Behavioural under-reaction then herding.** The market is retail-heavy with no cash-flow
   anchor. News diffuses slowly, then momentum-chasing and FOMO extend the move. Time-series
   momentum is one of the best-documented effects across asset classes (Moskowitz, Ooi &
   Pedersen 2012) and is notably strong in crypto at 1–4 week horizons (Liu & Tsyvinski 2021).
2. **Reflexive leverage.** Perpetual-futures leverage means rising prices force short
   liquidations and falling prices force long liquidations. Cascades extend trends.
3. **Volatility clustering.** Crypto volatility is persistent. Scaling exposure inversely to
   recent volatility cuts risk in turbulent periods without proportionally cutting return
   (Moreira & Muir 2017, "Volatility-Managed Portfolios").
4. **The short side is paid.** Funding on major perps averaged roughly +8% to +16% a year in
   2023–26 (measured: BTC 13.8%, ETH 13.8%). Longs pay it and shorts receive it, so being short
   in downtrends earns carry as well as price.
5. **Avoiding the left tail.** Crypto suffers 70–85% drawdowns. A system that is flat or
   short during sustained declines avoids the losses that dominate buy-and-hold outcomes.

**What would make it fail:** trends getting arbitraged away as the market institutionalises
(ETFs, 2024+); choppy range-bound years that whipsaw signals; costs and funding eating a
thin edge; correlation across coins (one "crypto factor") making ten assets behave like one.

**Where the HMM fits:** the 2026-08 review found the current HMM regime model has no
forward edge on its own. In the target design, regimes are *context* (they scale risk and
weight signals) rather than the signal itself. Its current form is tested here, as built, so
its out-of-sample performance is on record.

## 2. Strategies under test (parameters fixed a priori; none tuned on this data)

| Strategy | Rule | Parameters (source) |
|---|---|---|
| **Equal-weight long** (benchmark) | 1/N long across live assets, rebalanced daily | — |
| **TSMOM long/short** (primary) | sign of trailing 30-day return per asset; size = 20% vol target / (asset vol × √N); cap 50% per asset; decided daily | 30d lookback, 30d vol, 20% target: standard literature values |
| **TSMOM long-only** | same, with shorts replaced by flat | same |
| **HMM regime (current site, ported)** | per-asset 6-state Gaussian HMM on hourly return, range and volume change; long 1/N when the filtered most-likely state is the Bull state, flat when Bear, else hold | K = 6, as on the live site; refit on each training window |

All strategies use the same engine: fills at the next bar's open, 5 bps fee per side,
slippage 0.1 × hourly σ, real Hyperliquid funding (assumed 0.01%/8h before May 2023),
2× gross cap, 2% rebalance band, liquidation checks, $100k start.

## 3. Test design

- **Universe:** BTC, ETH, BNB, XRP, SOL, TRX, DOGE, LINK, ADA, LTC (each enters when its history starts).
- **Development period:** 2019-01-01 → 2024-12-31. Walk-forward: 365-day train, 24h embargo, 90-day test, rolling.
- **Sealed holdout:** **2025-01-01 → 2026-12-29.** Not used for any design or parameter decision.
  The walk-forward continues into it with the frozen rules, and results are reported on the holdout alone.
- **Robustness (development period only):** TSMOM lookbacks 14 / 30 / 60 / 90 days, to show
  whether results depend on one lucky parameter. The holdout uses only the pre-registered 30 days.
- **Multiple testing:** the Deflated Sharpe Ratio counts every variant tried (4 strategies + 3 extra lookbacks = 7 trials).

## 4. Pass / fail criteria (holdout, net of all costs)

The primary strategy (**TSMOM long/short**) passes only if **all** of these hold:

1. Holdout Sharpe ≥ 0.5.
2. Holdout Sharpe > equal-weight long's holdout Sharpe.
3. Holdout max drawdown smaller in magnitude than equal-weight long's.
4. Development-period Sharpe > 0 for at least 3 of the 4 lookbacks (the result isn't one lucky parameter).

A Deflated Sharpe Ratio ≥ 0.95 would be strong evidence of skill. With under 2 years of
holdout it is reported but not required, since that bar is rarely cleared on short samples.

**If it fails,** the conclusion is recorded as-is. The parameters are not re-tuned to fit the
holdout, because that would turn the holdout into training data.
