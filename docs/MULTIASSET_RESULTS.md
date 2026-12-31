# Multi-asset hybrid — development results (2006 → 2024)

Pre-registration: [THESIS_MULTIASSET.md](THESIS_MULTIASSET.md) (commit 448a6b6, made before this run).
Run: `python -m quant.multiasset.study`. Development data only; the holdout (2025-01-01 →) was not loaded.
The run uses the universe, costs, overlays and criteria exactly as pre-registered. DSR trial count: 22.

## Headline (walk-forward out-of-sample, after fees, slippage, borrow and margin interest)

| | SPY | 60/40 | M1 risk parity | M2 trend L/S | **M3 trend long/flat** |
|---|---|---|---|---|---|
| CAGR | 10.4% | 8.0% | 5.7% | 3.0% | **4.6%** |
| Vol | 19.4% | 11.1% | 8.6% | 7.8% | **5.9%** |
| Sharpe | 0.61 | 0.75 | 0.69 | 0.42 | **0.78** |
| Max drawdown | −55.2% | −31.3% | −18.9% | −14.9% | **−12.3%** |
| Deflated Sharpe | 0.76 | 0.91 | 0.85 | 0.45 | **0.93** |
| Sharpe 2017–24 (crypto era) | 0.81 | 0.81 | 1.03 | 0.61 | **0.94** |
| Correlation to SPY | 1.00 | 0.97 | 0.52 | −0.28 | **0.09** |
| GFC (Oct 07–Mar 09) | −55.2% | −31.3% | −4.9% | +3.6% | **+10.5%** |
| COVID (Feb–Mar 20) | −33.7% | −19.5% | −5.9% | +10.4% | **−0.5%** |
| 2022 (stocks + bonds down) | −18.7% | −16.7% | −14.4% | +7.1% | **−0.4%** |
| Avg gross / avg crypto weight | 1.00 / 0% | 1.00 / 0% | 1.16 / 1.5% | 0.83 / 1.2% | **0.61 / 0.8%** |
| Costs + financing, %/yr | 0.0 | 0.0 | 0.8 | 0.7 | **0.4** |
| Bootstrap Sharpe p5/p50/p95 | | | −1.14/0.87/2.87 | −1.31/0.50/2.32 | **−0.93/0.96/2.88** |
| P(losing year) / P(DD > 15% in a year) | | | 25% / 4% | 34% / 2% | **20% / 0%** |

## Pre-registered criteria
| | Sharpe ≥ 0.6 | MaxDD ≤ 25% | Sharpe ≥ 60/40 | 2022 > 60/40 | Result |
|---|---|---|---|---|---|
| M1 | ✓ | ✓ | ✗ (0.69 < 0.75) | ✓ | FAIL |
| M2 | ✗ | ✓ | ✗ | ✓ | FAIL |
| **M3** | ✓ | ✓ | ✓ (0.78 ≥ 0.75) | ✓ | **PASS → the only holdout candidate** |

## Diagnostics (not candidates)
- **Crypto adds a little.** ETF-only Sharpe vs hybrid: M1 0.54 → 0.69, M3 0.68 → 0.78. BTC/ETH get only
  about 1% average weight under inverse-vol sizing. Their contribution comes from rare, large trending
  moves, and their size is capped by risk.
- **Crypto fees don't matter at this turnover.** At 25 bp instead of 10 bp, the Sharpe ratios are unchanged to two decimals.

## Reading the result honestly
- **M3 is a capital-preservation engine, not a growth engine.** It made 4.6%/yr with a −12% worst drawdown,
  against SPY's 10.4%/yr with −55%. It made money in the GFC and was flat in 2022.
- **It underuses its risk budget.** Realised vol was 5.9% against the 10% target. That's because the trend
  filter moves part of the book to cash, which, conservatively, earns nothing in this test, and because the
  ES cap and brakes bind. Scaling it to use the full budget would be a **new trial** and
  must be pre-registered before it is run. Its Sharpe would stay roughly the same; returns and drawdowns would
  scale with it, and financing costs would rise.
- **The margins are thin.** Its Sharpe beats 60/40 by only 0.03, its DSR is 0.93 (just under 0.95), and the
  bootstrap's 5th-percentile Sharpe is negative. It passed the bar that was set; it does not clear it by a wide margin.
- **Its weakest stretch was 2012–2016.** M3 earned about 0% a year while equities rallied, which is the
  well-known cost of trend filters in a calm bull market.

## Next (per protocol)
One-shot holdout of **M3 only**, from 2025-01-01 to the latest data, with nothing changed. Then paper trading.
