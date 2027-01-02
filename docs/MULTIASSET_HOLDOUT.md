# M3 one-shot holdout — 2025-01-02 → 2026-12-31 (500 trading days)

**Strategy:** M3, trend long/flat on risk parity, frozen at commit 92479ee.
**Criteria:** pre-registered in commit ba4661c, before the run.
**Run:** `python -m quant.multiasset.holdout`, with data refreshed to the 2026-12-31 close.
**Status:** this span is now **spent** for M3.

| | M3 | SPY | 60/40 |
|---|---|---|---|
| Total return | +9.3% | +26.6% | +18.2% |
| CAGR | 4.6% | 12.6% | 8.8% |
| Vol | 5.7% | 17.8% | 10.9% |
| Sharpe | 0.81 | 0.76 | 0.83 |
| Max drawdown | −5.0% (trough 2025-04-07) | −18.8% | −10.6% |
| Costs + financing | 0.31%/yr | | |
| 2025 / 2026 | +6.2% / +2.9% | +18.0% / +7.3% | +14.4% / +3.4% |

## Criteria
- ✓ Sharpe ≥ 0.4 (0.81)
- ✓ Max drawdown ≥ −15% (−5.0%)
- ✓ Vol ≤ 10% (5.7%)
- ✓ No liquidation, and costs plus financing ≤ 0.8%/yr (0.31%)

**VERDICT: PASS → paper trading.**

## Reading it
- **The holdout matched development closely.** CAGR was 4.6% in both, and Sharpe 0.81 vs 0.78. The dev Sharpe
  recomputes to 0.78 from the same run, so the refreshed data reproduces the earlier study. This is what
  a strategy that was not overfit is expected to look like.
- **It did its job in the April 2025 sell-off.** Its drawdown was −5% while SPY's was −19%.
- **It did not beat 60/40 on Sharpe** (0.81 vs 0.83), and it made about half of 60/40's return in a strong
  equity market. That comparison was context, not a criterion. The case for M3 is drawdown control and
  low correlation to stocks, not beating a stock-heavy portfolio in a bull market.
- **It is currently very defensive.** On 2026-12-31 it held only about 9.5% in equities (SPY, EFA, EEM), and
  bonds, gold, commodities, BTC and ETH were all in cash because their trends were negative or flat.
  Paper trading starts from a mostly-cash book.
- **Small sample.** Over two years a Sharpe ratio carries an uncertainty of about ±0.7. Passing means "not broken", not "proven".
