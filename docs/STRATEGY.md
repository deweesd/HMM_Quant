# Strategy Documentation

## Overview

The v1 dashboard (cryptoforecasttool, formerly HMM_Quant) uses a Hidden Markov Model (HMM) to detect latent market regimes in hourly crypto price data, then generates trade signals when multiple technical indicators confirm the regime.

**Tickers:** BTC-USD, ETH-USD, SOL-USD, ADA-USD
**Data:** Hourly OHLCV via yfinance (up to 730 calendar days)

---

## 0. Data Caveat — the bar index is irregular

This shapes several definitions below, so it comes first.

The *modelled* series covers only about half the hourly grid. As of Dec 2026 Yahoo returns a near-complete grid (~17,480 bars over 729 days), but about half of those bars report `Volume == 0`; `Vol_Change = Volume.pct_change()` is then inf/NaN and `engineer_features` drops them, leaving **~8,650 bars**. (In Aug 2026 the gaps came from Yahoo itself; the outcome is the same.) The surviving bars are scattered, so the index has many multi-hour holes.

Two consequences:

| Concern | How it's handled |
|---|---|
| "N bars" ≠ "N hours" | Momentum, Volatility, cooldown and trade duration use **wall-clock windows**, computed via `pipeline/timegrid.py`. |
| Annualisation | Sharpe uses **observed bar density** over the covered span (~4,250 bars/year), not a hardcoded 8,760. |

The classical TA indicators — EMA, RSI, MACD, ADX, Vol_SMA20 — remain **bar-based**, which is how they are conventionally defined. Their effective horizon therefore stretches with the gaps: `EMA200` spans closer to 400 hours than 200. This is a known, accepted approximation, not an oversight.

---

## 1. HMM Regime Detection

### Features

The HMM is trained on three features computed from OHLCV data:

| Feature | Formula | What it captures |
|---------|---------|-----------------|
| Returns | `Close.pct_change()` | Momentum / direction |
| Range | `(High - Low) / Close` | Intrabar volatility |
| Vol_Change | `Volume.pct_change()` | Liquidity shifts |

Features are IQR-clipped, then standardised (zero mean, unit variance) before fitting to prevent ill-conditioned covariance matrices.

### Model

- **Type:** `hmmlearn.hmm.GaussianHMM`, `covariance_type="full"`
- **States:** 6 hidden states (configurable in dashboard: 4–8)
- **Training:** `n_iter=100`, convergence tolerance `tol=1e-2`
- **Fitted independently per ticker** — BTC and ADA have different volatility profiles

> Iterations were reduced from 1,000 (`tol=1e-4`) in commit `ae138fe` to cut cold-start time roughly 10×. The looser tolerance is a deliberate latency trade-off.

### State Labelling

After fitting, states are automatically labelled by mean return:
- **Bull** — state with highest mean hourly return
- **Bear** — state with lowest mean hourly return
- **Neutral** — all remaining states

### Regime Smoothing

Raw HMM output flickers between states on single bars. A minimum-duration filter (`MIN_REGIME_BARS = 3`) reverts any regime run shorter than 3 consecutive bars to the previous *confirmed* regime.

- `Regime` — the smoothed label. This is what the strategy trades on.
- `HMM_State` — the raw per-bar model output, retained for display.
- `HMM_Confidence` — row-wise max posterior probability from `predict_proba`. Reflects the **raw** model output and is *not* adjusted for smoothing.

---

## 2. Confirmation Signals

A signal only fires as LONG when the HMM regime is Bull **and** at least 8 of 10 confirmation signals are true.

| # | Signal | Condition | Rationale |
|---|--------|-----------|-----------|
| C1 | RSI not overbought | RSI < 80 | Avoid buying at peak |
| C2 | Momentum positive | 24-**hour** return > 1.5% | Confirms upward drift |
| C3 | Low volatility | 24-**hour** realised vol < 6% | Calmer entry conditions |
| C4 | MACD nearing positive | MACD_Hist > −0.1% of price | Trend turning bullish |
| C5 | Volume surge | Volume > 20-bar SMA | Liquidity confirmation |
| C6 | Strong trend | ADX > 30 | Not a choppy range |
| C7 | Price above EMA20 | Close > EMA20 | Short-term bullish |
| C8 | Price above EMA200 | Close > EMA200 | Long-term bullish |
| C9 | MACD crossover | MACD > Signal line | Bullish momentum cross |
| C10 | RSI not oversold | RSI > 20 | Not in panic territory |

C2 and C3 are wall-clock windows; the rest are bar-based (see §0).

---

## 3. Volatility Gate

Independent of the 10 confirmations, a **σ gate** suppresses LONG signals in high-volatility conditions:

```
LONG requires:  Regime == Bull  AND  Confirmations >= 8  AND  Volatility <= 8%
```

When the first two conditions hold but σ exceeds 8%, the bar is marked `Vol_Gated = True` and the signal is downgraded to NEUTRAL. The dashboard surfaces this as "🔴 Gated" rather than hiding it, since a suppressed setup is still information.

Note C3 (σ < 6%) and the gate (σ ≤ 8%) are separate thresholds: C3 is one of ten votes, the gate is an absolute veto.

---

## 4. Trade Signals

| Signal | Condition |
|--------|-----------|
| **LONG** | Regime == Bull AND Confirmations ≥ 8 AND σ ≤ 8% |
| **SHORT** | Regime == Bear (informational — not traded in backtest) |
| **NEUTRAL** | Everything else, including vol-gated setups |

---

## 5. Backtest Rules

| Parameter | Value |
|-----------|-------|
| Starting capital | $20,000 |
| Leverage | 1.5× |
| Entry | Signal == LONG |
| Position size | 100% of current equity per trade |
| Cooldown | 72 **hours** of wall-clock time after any exit |

### Exits

Three mechanisms, checked in this order each bar:

1. **Bear regime flip** — immediate full close.
2. **Trailing stop** — full close when price falls 5% below the peak reached since entry (`TRAILING_STOP_PCT = 0.05`).
3. **Partial exit ladder** — scales out as gains accrue.

### Recommended Exit Ladder

| Tier | Trigger (gain from entry) | Sells |
|---|---|---|
| 1 | +15% | 10% of original position |
| 2 | +30% | 15% |
| 3 | +45% | 20% |
| 4 | +60% | 30% |
| 5 | +100% | **50% of whatever remains** (remainder tier) |

The final tier is a *remainder* tier: its `sell_fraction` is ignored at runtime and it always sells half of what is still open. After all five tiers fire, ~12.5% of the original position stays open until a Bear flip, the trailing stop, or end of data closes it.

A custom ladder can be supplied from the sidebar. Validation requires strictly ascending `gain_pct` and non-remainder `sell_fraction` values summing to less than 1.0.

### PnL Formula

`equity_at_entry` is recorded once at entry and never changed during the trade.

```
On each partial or full exit:
  equity += equity_at_entry × resolved_fraction × (exit_price/entry_price − 1) × leverage

Mark-to-market:
  equity_mtm = equity + equity_at_entry × position_fraction × leverage × (price/entry_price − 1)
```

Equity compounds across trades. At 1.5× leverage, a 2% price move produces a 3% equity move — losses are amplified symmetrically.

### Performance Metrics

| Metric | Description |
|--------|-------------|
| Total Return | Strategy equity growth from start to end (%) |
| Buy & Hold | Passive hold return over same period (%) |
| Alpha | Total Return minus Buy & Hold (percentage points) |
| Win Rate | % of **full-close** trades that were profitable (partial rows excluded) |
| Max Drawdown | Largest peak-to-trough equity decline (%) |
| Sharpe Ratio | `mean(r) / std(r) × √(bars per year)`, with bars-per-year inferred from the index (see §0) |

### Risk panel statistics

The dashboard's Risk Overview reports two figures that are easy to confuse:

- **Asset Sharpe** — annualised Sharpe of the *asset's* returns, not the strategy's.
- **t-statistic** — `mean(r) / std(r) × √N` on per-bar returns, tested two-sided against 1.96.

  The t-statistic is deliberately **not** `annualised_Sharpe × √N`. That was the original formula and it inflated t by √(bars per year) — roughly 94× — so every asset appeared significant. A correctly computed t of ~1.7 on two years of hourly BTC data does **not** clear the 5% threshold.

---

## 6. Known Limitations

> **The largest limitation is the model itself.** See
> [CURRENT_STATUS_BUILD.md](CURRENT_STATUS_BUILD.md) for the empirical review:
> the fitted states have expected dwell times of 1.1–1.9 bars (no persistence),
> Bull/Bear resolve to large-candle states rather than trends, and forward
> returns after a LONG signal are not statistically distinguishable from zero.
> The rules documented above are implemented correctly; that is a separate
> question from whether they work.


- **No transaction costs** — real trading incurs fees, spread, and slippage.
- **Entry timing is optimistic** — a LONG entry fills at the close of the same bar that produced the signal, and that signal is computed *from* that close. Shifting entry one bar forward would be the conservative treatment.
- **HMM instability** — state labels can shift between runs; the fit is seeded (`RANDOM_SEED = 42`) for reproducibility.
- **Sparse hourly data** — see §0.
- **Survivorship bias** — only currently-listed assets are analysed.

---

## 7. Disclaimer

This tool is for educational and research purposes only. It does not constitute financial advice. Past backtested performance does not guarantee future results.
