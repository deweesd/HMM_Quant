# M3 paper trading: pre-registered rules

**Status:** pre-registered on 2027-01-01, before any paper-trading code or order existed.
**Strategy:** M3 (risk parity with a long/flat trend filter), frozen at commit `92479ee`:
`RiskManagedStrategy(TrendOnRiskParity(long_only=True), overlays())` with `config()` from
`quant/multiasset/study.py`. Changing any parameter creates a new strategy and adds a Deflated Sharpe trial.
Paper trading itself adds none, so the count stays at **22**.
**Calibration:** `python -m quant.paper.calibrate`, run on development data only (2006-01-05 → 2024-12-31).
The spent 2025–26 holdout was not used.

## What paper trading tests
Paper trading tests **implementation fidelity**, not the strategy's edge. On development data, a healthy M3
has an 18–20% chance of a negative Sharpe over 12 months, so no rule based on returns can pass or fail it
in the first year. The questions are:
1. Does the live code produce the backtest's target weights?
2. Do fills land near the prices the backtest assumed, with costs inside the model?
3. Does paper equity track a shadow backtest of the same period?
4. Do the operations work (data, scheduling, idempotent orders, reconciliation, halts)?

## Account and period
- Alpaca **paper** account at **$100,000**. The calibration found no tracking-error penalty from
  whole-share rounding at or above $25k (0.38%/yr); at $10k it was 0.42%/yr.
- Start: the first trading session after go-live. The first plan is the book M3 holds at that close.
- **Gate 1 (implementation):** at least 3 months **and** 13 weekly rebalances with no open HALT and no
  unexplained drift.
- **Gate 2 (before any live-capital decision):** at least 6 months.

## Execution, matching the backtest's bar convention
- The strategy is evaluated **every trading day** at the close, as in the engine. Weekly decisions are
  held between decision days; the expected-shortfall cap, the drawdown brake, the circuit breaker and
  the 2% rebalance band apply every day.
- ETFs: orders for the opening auction (`opg`), submitted between 19:05 and 09:20 ET, in whole shares
  (Alpaca accepts fractional shares only on `day` orders). If an `opg` order is not filled by 09:45 ET,
  a `day` market order replaces it and the deviation is logged.
- BTC/ETH: market orders at or after 10:00 ET, the backtest's crypto open. Crypto cannot be bought on
  margin, so crypto buys are capped at non-marginable buying power; every cap is logged.
- The drawdown brake and circuit breaker use the paper account's own mark-to-market equity, through the
  same engine function the backtest uses.

## Known, accepted deviations from the backtest
- Whole-share ETF rounding.
- Alpaca crypto fee (tier 1 taker is 0.25%) vs 0.10% in the model. The calibration's stressed costs
  (0.25% crypto fees, slippage ×2) were 0.53%/yr, inside the limit.
- The paper account may not charge margin interest; the model does. Neither pays interest on idle cash.
- Alpaca's crypto prices vs the ccxt exchange used for signals (a basis, recorded separately).
- ETF sizing uses the last close and current equity. The engine uses the next open, which is unknowable
  at submission time.

## Stop rules
All windows count trading sessions. "Paper equity" is mark-to-market: positions × panel closes + cash.
"Shadow" is `run_backtest` of the frozen M3 weights from the paper start date, at the same starting equity.

### Operational HALT: stop new orders, cancel open ones, alert; resume only by hand
| Code | Condition |
|---|---|
| `data_stale` | The ETF panel has no bar for the session by 09:00 ET the next day |
| `parity` | A stored target weight differs by **> 0.005** from the same weight recomputed on later data (look-ahead, code path or data bug). Differences of 1e-6 to 0.005 are logged as WARN `data_revision` (vendor revisions). |
| `recon` | Broker and ledger positions differ by more than **1% of equity**, or the account holds an asset outside the universe |
| `order_rejected` | The broker rejects an order, or an order is unfilled after its fallback |
| `not_paper` | The broker is not the paper endpoint, or the key is not a paper key. The service refuses to start. |
| `step_failed` | The same step fails on 3 consecutive runs |
| `te_halt` | 63-session tracking error vs shadow, annualised, **≥ 1.5%** (about 4× the expected 0.38%) |

### Strategy KILL: flatten, stop M3 paper trading, write up the result
| Code | Condition | Calibration (healthy M3: chance of firing within 12 months) |
|---|---|---|
| `dd_kill` | Paper drawdown from peak **≤ −13%** | 0.1–0.4%. The worst development drawdown was −12.25% (2018). Detection is weak by design; the brake acts from −8%. |
| `vol_kill` | 63-session realised vol, annualised, **≥ 12%** (evaluated once 63 returns exist) | ~1%. Catches a 2× sizing bug 86–90% of the time within 12 months. The development maximum was 11.5%. |
| `gap_kill` | Cumulative paper-vs-shadow gap **≤ −2%** | The worst simulated 12-month gap was −1.5% to −1.7% |
| `cost_kill` | Annualised implementation cost **> 0.8%/yr**, after at least 63 sessions | 0%. The stressed case was 0.53%/yr. |

Implementation cost = Σ side × (fill − expected price) × qty + the fee estimate (0.25% of crypto notional,
0 for ETFs). The expected price is the unadjusted 09:30 open for ETFs and the 10:00 ET hourly open for
crypto. It is annualised over mean equity.

### WARN: alert only, keep trading
| Code | Condition |
|---|---|
| `dd_warn` | Paper drawdown ≤ −10% (2–3% chance within 12 months for a healthy M3) |
| `te_warn` | 63-session tracking error ≥ 1.0% |
| `gap3m_warn` | 63-session paper-vs-shadow gap ≤ −1% (the worst simulated 3-month gap was −0.9%) |
| `deviation` | An `opg` fallback, a crypto buying-power cap, or a missed submission window |

## Calibration summary (development data, block bootstrap, 20,000 paths, 21- and 63-day blocks)
| Threshold | Healthy, 12 months | 2× size bug, 12 months | Zero edge, 12 months |
|---|---|---|---|
| DD −10% | 1.8–3.0% | 29–36% | 7–10% |
| **DD −13% (adopted)** | 0.1–0.4% | 12–17% | 1.1–2.2% |
| DD −15% (first proposal) | 0.0–0.1% | 7.5–10% | 0.2–0.7% |
| Vol 12% | 0.9–1.0% | 86–90% | 0.9–1.0% |
| Vol 10% | 12–18% | 97–99% | 12–18% |

Standard practice compared: drawdown kills at about 1–1.5× the historical maximum (−13% is 1.06×);
tracking-error alarms at 2–4× expected; vol stops at about 1.2–1.5× the budget (12% vs a realised ~6%
and a 10% target). M3's internal brakes are part of the strategy, not stop rules.
