# M3 paper trader: pre-go-live replay on development data

Date: 2027-01-01, before any paper order. Development data only (before 2025). This adds no
Deflated Sharpe trial (the count stays at 22): nothing here selects or tunes the strategy, and no
threshold changed.

## What was run
`python -m quant.paper.replay` ([quant/paper/replay.py](../quant/paper/replay.py)) drives the **real
`PaperTrader`** through every session of a historical window on Alpaca's clock:
1. opening-auction fills;
2. the 09:45 fallback;
3. crypto at 10:00 ET;
4. reconciliation;
5. the 17:15 mark;
6. the 19:05 order submission.

All stop rules are live. Any halt would be logged and resumed, and any kill logged and overridden, so one
run measures the whole window.

The broker simulator (`AlpacaSim`) enforces Alpaca's cash rules:
- **Crypto buying power.** A crypto buy is checked against non-marginable buying power: settled cash
  minus pending crypto buys. A buy above that is **rejected**, as Alpaca does.
- **Settlement.** ETF sale proceeds reach settled cash after `settle_lag` sessions. Alpaca's support pages
  say sale proceeds reach crypto buying power only after settlement, so this is run at 0, 1 and
  2 sessions.
- **Margin.** ETF buys may use margin, as in the backtest.
- **Crypto fee.** The 0.25% tier-1 taker fee is taken from the coin received.
- **Fills.** Fills are at the panel's opens, with no fill noise.

## Two bugs found and fixed
1. **The crypto rebalance band was decided 18 hours early.** The trader decided whether BTC/ETH sat
   inside the 2% band at the *previous 16:00 close*, then traded at 10:00. The engine decides at the
   trade price (crypto's open, 10:00 ET). Crypto moves enough overnight that paper and shadow crossed the
   band on different days. On a 5% position with a 10% daily move, that opened 20–30 bps daily gaps.
   The effect: tracking error 0.31%/yr, worst 63-day tracking error 1.14%. That tripped `te_warn`
   and left only 0.36 percentage points to the `te_halt` at 1.5%.
   **Fix:** the crypto step now decides the band at 10:00 with the live price and equity, as the engine
   does. ETFs cannot do this: their opening-auction orders go in the evening before.
2. **Flat crypto still asked for a price.** With a zero target and nothing held, the crypto step
   still called the broker for a price. Before 2017, with no BTC price, it failed every session.
   Live, it would have meant an unneeded API call each day, and three failed calls in a row on a
   no-op would have been a false `step_failed` halt. **Fix:** rows that are flat and stay flat are skipped.

Both have regression tests that fail on the old code (`tests/test_paper_trader.py`:
`test_crypto_band_decided_at_trade_price_not_stale_close`, `test_flat_crypto_with_zero_target_needs_no_price`).

## Results: crypto era, 2018-01-02 to 2024-12-31 (1,761 sessions, $100k)
| | Before fix, T+1 | **After fix, same-day** | **After fix, T+1** | **After fix, T+2** | Rule |
|---|---|---|---|---|---|
| Tracking error vs feasible shadow | 0.32%/yr | 0.07%/yr | 0.11%/yr | 0.10%/yr | |
| Worst 63-day tracking error | 1.14% | 0.13% | 0.34% | 0.35% | warn 1.0%, halt 1.5% |
| Worst 63-day gap | −0.69% | −0.07% | −0.08% | −0.10% | warn −1% |
| Worst 252-day gap | −0.40% | −0.02% | −0.03% | −0.02% | kill −2% |
| Crypto buys capped by settled cash | 4 | 0 | 3 | 6 | logged as `deviation` |
| Crypto orders Alpaca would reject | 0 | 0 | 0 | 0 | |
| Halts / kills | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | |
| `te_warn` alerts | 1 | 0 | 0 | 0 | |

Other figures, after the fix, T+1:
- **Returns.** Paper CAGR was 5.38%, against 5.17% for the feasible shadow and 4.91% for frozen M3.
- **Drawdown.** Paper's maximum drawdown was −10.5%. `dd_warn` (−10%) fired in 4 episodes, as the
  calibration expected. The −13% kill never came close.
- **Funding cost.** Tracking error of paper against frozen M3 was 0.81%/yr, and the worst 12 months
  −0.55%. That is the reported cost of the funding rule; no rule uses it.
- **Exposure.** Gross exposure peaked at 1.40×, the most borrowed was 40% of equity (Reg T allows 100%),
  and cash funding held on every session.

**Why paper beats its shadow by about 0.2%/yr:**
- The simulator charges no ETF slippage and no margin interest. The engine charges both.
- Crypto fees are higher on paper (0.25% against 0.10%), which works the other way.

The real Alpaca paper account also charges no margin interest, so expect a similar small positive gap.
A live account would not have it.

**Settlement is immaterial.** Cash-settlement delays cap 3–6 crypto buys in seven years, and
tracking error moves from 0.07% to 0.11%/yr. Amendment 1's funding rule, together with capping to actual
buying power, is sufficient. No change to the rule is needed.

## Results: ETF-only era, 2006-01-03 to 2016-12-30 (T+1)
| 2,769 sessions | Result | Rule |
|---|---|---|
| Tracking error vs shadow | 0.11%/yr | |
| Worst 63-day tracking error | 0.30% | warn 1.0%, halt 1.5% |
| Worst 63-day / 252-day gap | −0.12% / −0.05% | warn −1% / kill −2% |
| Halts / kills / warnings | 0 / 0 / 0 | |
| Paper max drawdown (incl. GFC) | −6.6% | kill −13% |
| Gross exposure peak / most borrowed | 1.72× / 72% of equity | Reg T allows 100% |

With no crypto, the funding rule never acts, so the feasible and frozen shadows are identical. This
window tests whole-share ETF sizing, the evening opening-auction orders and heavy use of margin.

**Paper beat the shadow here by +4.8% over 11 years, about 0.45%/yr.** That is the margin interest
and ETF slippage the engine charges on up to 72% borrowing and the simulator does not. The gap rule
is one-sided: it kills only on underperformance. So if the Alpaca paper account also charges no
margin interest, this positive carry could hide up to about 0.4%/yr of real drift in heavily levered
periods. That is a reason to read the gap together with the cost rule (`cost_kill`, which uses measured
fill costs), not to change a threshold.

## Verdict
After the two fixes, the live trader tracks the feasible shadow at 0.11%/yr. That is in line with the
pre-registered calibration of 0.13%/yr. The worst 63-day tracking error (0.35%) has about 4×
headroom under `te_halt`, and the worst 12-month gap (−0.03%) is far inside the −2% `gap_kill`. Amendment 1 is verified, and the thresholds stay as pre-registered.

**What the replay cannot test:**
- real fill prices and opening-auction behaviour;
- the Alpaca-vs-ccxt crypto price basis;
- outages and API errors.

The dry-run week and paper trading itself exist to test those.
