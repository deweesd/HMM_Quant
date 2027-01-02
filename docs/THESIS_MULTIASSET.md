# Multi-asset hybrid — pre-registration

Committed **before** any multi-asset backtest is run. Variants, costs and criteria below are
frozen; anything added later is a new trial and is disclosed as such.

## Thesis
The earlier studies found that the risk stack works and trend-following plausibly works, but our 10 coins
move together (pairwise correlation 0.5–0.7), so diversification ran out. Trend-following
and risk parity are among the best-documented systematic approaches when applied across
asset classes with low correlation to each other (equities, government bonds, gold,
commodities). BTC and ETH join as two more assets, sized by risk, so they cannot dominate.
The edge being claimed is **diversification plus trend-following's protection in drawdowns**, not prediction.

## Universe (chosen by asset class, not by past performance)
| Asset | Ticker | Role |
|---|---|---|
| US large-cap equities | SPY | equity beta |
| Developed ex-US equities | EFA | equity beta, non-US |
| Emerging-market equities | EEM | equity beta, EM |
| 7–10y US Treasuries | IEF | duration, moderate |
| 20y+ US Treasuries | TLT | duration, long |
| Gold | GLD | real asset / crisis hedge |
| Broad commodities | DBC | inflation |
| Bitcoin | BTC | crypto |
| Ether | ETH | crypto |

No sector, single-stock or leveraged ETFs. QQQ was deliberately excluded, because choosing it would rest on
knowing in hindsight that tech outperformed.

## Data and timing
- **ETFs:** daily OHLC adjusted for dividends and splits (yfinance).
- **Crypto:** Coinbase hourly data (cleaned) resampled onto the NYSE calendar. A bar closes at 16:00 ET and
  opens at 10:00 ET. Weekend and holiday crypto moves show up as gap P&L.
- **Execution:** each decision uses the 16:00 ET close and fills at the next trading day's open.
  Decisions are made on the first trading day of each week.
- **Cash:** the 13-week T-bill rate (^IRX). Idle cash earns **nothing** (conservative). Borrowed cash
  costs T-bill + 1.5%/yr.

## Costs
- **Fees:** 1 bp per side on ETFs, 10 bp on BTC/ETH.
- **Slippage:** 0.02 × the daily volatility of the bar × notional.
- **Short borrow:** 0.5%/yr on ETF shorts, 10%/yr on crypto shorts (a conservative stand-in for perp funding/basis).
- **Margin:** 25% maintenance (Reg T style).

## Variants (3 new trials → DSR trial count 22)
| ID | Strategy |
|---|---|
| **M1** | Risk parity: inverse-vol weights, book scaled to 10% ex-ante vol (EWMA covariance, 60-day halflife), leverage ≤ 2 |
| **M2** | M1 × trend score in [−1, 1] (average sign of 1/3/12-month returns): long/short |
| **M3** | M1 × trend score clipped to [0, 1]: long/flat trend filter |

Every variant gets the same risk overlays:
- PositionLimits: 60% per asset, gross ≤ 2, |net| ≤ 2.
- ES(97.5%, 1y window) cap at 2%/day.
- Engine drawdown brake, starting at 8% and full at 20% (floor 25%).
- Circuit breaker: −6% over 5 days → flat for 10 days.
- Rebalance band: 2%.

**Benchmarks** (not trials): SPY buy-and-hold, and 60/40 SPY/IEF rebalanced weekly.
**Diagnostics** (not candidates; reported so the crypto contribution is visible): M1–M3 on the ETF-only universe, and
the crypto fee raised to 25 bp.

## Development data and walk-forward
- **Data window:** 2005-01-03 → 2024-12-31 only. The script asserts that no bar on or after 2025-01-01 is loaded.
- **Walk-forward:** 365-day training window, 24h embargo, 90-day test folds. Out-of-sample begins in early 2006 and
  covers the GFC, the 2013 taper tantrum, 2020 and 2022 (when stocks and bonds fell together).
- **Crypto period:** BTC/ETH enter in 2017, once they have 126 days of history.

## Criteria for promotion to the one-shot holdout (2025-01-01 → present)
A variant is promoted only if it meets all of the following on the development out-of-sample data:
1. Sharpe ≥ 0.6, after all costs.
2. Max drawdown ≤ 25%.
3. Sharpe ≥ the 60/40 benchmark's.
4. A 2022 return better than 60/40's (the regime where stocks and bonds fall together).

At most one variant goes to the holdout: the passing one with the highest Deflated Sharpe.

**Disclosure:** BTC/ETH behaviour in 2025–26 was already seen in the crypto TSMOM holdout. The holdout
is therefore clean for the ETFs and for this strategy, but not fully clean for the crypto price paths.

## Addendum: holdout pass criteria (committed 2027-01-01, before the holdout run)
M3 was the only variant promoted. It runs exactly as frozen in commit 92479ee. The walk-forward runs from 2005,
and the report covers only the span from 2025-01-01 to the last close available. The holdout is about two years long, so its Sharpe ratio has a
standard error of roughly ±0.7. The criteria are therefore built to catch a broken strategy, not to prove an edge:
1. Sharpe ≥ 0.4.
2. Max drawdown no worse than −15% (1.25× the development worst case).
3. Realised vol ≤ 10% (the risk controls hold).
4. No liquidation, and costs plus financing ≤ 2× the development rate (0.4%/yr).

**PASS** (all four) → paper trading. **FAIL** → M3 does not go live. There are no re-runs and no tweaks on this span.
SPY and 60/40 over the same span are reported for context and are not criteria.
