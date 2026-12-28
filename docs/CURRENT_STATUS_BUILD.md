# Current Status — Build Review

**Date:** 2026-08-13
**Commit reviewed:** `d05746e`
**Scope:** the modelling logic end to end — the math, what it assumes, and where it breaks down.

This document is deliberately blunt. Every empirical claim below was measured against the live 730-day hourly dataset (BTC/ETH/SOL/ADA, ~8,450–8,540 bars each) and the method is stated so the numbers can be reproduced.

**Headline:** the pipeline is well-engineered and the code is now correct at the arithmetic level. The *modelling premise* does not hold up. The fitted HMM does not detect persistent market regimes; it classifies individual bars by size and direction, after the fact. The resulting signal is essentially contemporaneous, not predictive.

---

## Update — 2026-12-28 (re-run on current data and pinned libraries)

Re-ran the diagnostics on fresh data (pandas 3.1.2, numpy 2.6.0, hmmlearn 0.3.3). **The conclusions above stand.**

- **Data:** Yahoo now returns a near-complete hourly grid (~17,480 bars), but ~50% of bars have `Volume == 0` and are dropped by the `Vol_Change` feature, so ~8,650 bars are modelled, about the same as before. The time-grid fixes remain necessary.
- **EM:** now genuinely converges (54–92 iterations, under the 100 cap).
- **Regimes are still not persistent:** mean dwell 1.1–2.3 bars; median regime run 1 bar; 64.6% of runs are shorter than 3 bars (BTC).
- **No forward edge:** Bull next-bar t-stats +1.06 to +1.98 (not significant). The 24h-forward return after a Bull bar is negative on all four tickers (BTC −0.38%, t = −3.40).
- **Backtest (730d):** BTC −32.4% vs B&H −48.2%; ETH −50.2% vs −54.6%; SOL −62.8% vs −69.2%; ADA +21.7% vs −86.0%. Win rate 32–37%. "Beats buy & hold" here mostly means "was in cash during a falling market."

**Operational fixes in the same change:**

- Live-tab chart drew one regime band per run with `fig.add_shape`, which is quadratic. Thousands of 1-bar runs made each render take minutes. The bands are now assigned in one batch (cold Live tab: minutes → ~14s).
- Startup warm-up is no longer synchronous.
- The container runs as root (the volume write and `$HOME` PermissionErrors are gone).
- The port is hardcoded to 8501.
- BLAS threads are capped at 1.
- `median_bar_hours` was 1000× off under pandas 3's microsecond datetimes; it is now resolution-safe.
- `requirements.txt` is pinned exactly.

---

## 1. What the system computes

```
OHLCV (yfinance, 1h)
  → 3 features            Returns, Range, Vol_Change
  → IQR clip + z-score
  → GaussianHMM (K=6)     hidden state per bar
  → label states          Bull / Bear / Neutral by mean return
  → min-duration smoothing
  → 10 confirmations + σ gate  → LONG / SHORT / NEUTRAL
  → backtest              trailing stop + partial-exit ladder
```

---

## 2. The math, step by step

### 2.1 Features

For each bar $t$:

$$r_t = \frac{C_t}{C_{t-1}} - 1 \qquad g_t = \frac{H_t - L_t}{C_t} \qquad v_t = \frac{V_t}{V_{t-1}} - 1$$

giving $x_t = (r_t, g_t, v_t) \in \mathbb{R}^3$ — return, intrabar range, volume change.

Each is IQR-clipped to $[Q_{25} - m\cdot\text{IQR},\; Q_{75} + m\cdot\text{IQR}]$ with $m = 10$ for $r,g$ and $m = 5$ for $v$, then standardised to zero mean and unit variance. Standardisation is not cosmetic here: the three features differ by orders of magnitude in scale, and without it the full covariance matrices become ill-conditioned and EM fails.

### 2.2 The Hidden Markov Model

The model assumes an unobserved state sequence $z_1,\dots,z_T$ with $z_t \in \{1,\dots,K\}$, $K=6$, where

- $z_t$ is Markov: $P(z_t \mid z_{1:t-1}) = P(z_t \mid z_{t-1}) = A_{z_{t-1},z_t}$
- observations are conditionally Gaussian: $x_t \mid z_t = k \;\sim\; \mathcal{N}(\mu_k, \Sigma_k)$, with $\Sigma_k$ a full $3\times3$ matrix

Parameters $\theta = (\pi, A, \{\mu_k, \Sigma_k\})$ are fitted by Baum–Welch (EM), maximising the marginal likelihood

$$\log P(x_{1:T} \mid \theta) = \log \sum_{z_{1:T}} P(x_{1:T}, z_{1:T} \mid \theta)$$

- **E-step** — forward–backward yields the smoothed posteriors $\gamma_t(k) = P(z_t = k \mid x_{1:T}, \theta)$ and the pairwise $\xi_t(i,j)$.
- **M-step** — closed-form reestimation of $\pi, A, \mu_k, \Sigma_k$.

Free parameters: $K^2$ transitions + $K\cdot d$ means + $K \cdot d(d{+}1)/2$ covariance entries $= 36 + 18 + 36 = 90$, fitted on ~8,500 observations. That ratio is comfortable; overfitting the *likelihood* is not the problem here.

**Decoding.** `model.predict()` runs Viterbi, returning the single most likely *path* $\arg\max_{z_{1:T}} P(z_{1:T} \mid x_{1:T})$.

**Confidence.** `HMM_Confidence` $= \max_k \gamma_t(k)$. Note $\gamma_t$ conditions on $x_{1:T}$ — the **entire** series, including bars after $t$. See §4.

### 2.3 State labelling

States carry no intrinsic meaning; EM returns them in arbitrary order. The code assigns semantics post hoc:

$$\text{Bull} = \arg\max_k \tilde\mu_k^{(r)} \qquad \text{Bear} = \arg\min_k \tilde\mu_k^{(r)}$$

where $\tilde\mu_k = \text{scaler}^{-1}(\mu_k)$ and the superscript picks the return component. All other states are Neutral.

> Minor inconsistency: the label uses the *fitted* Gaussian mean $\tilde\mu_k^{(r)}$, while the Regime State Profiles table displays the *empirical* mean of `Returns` within each state. They agree in rank order on current data, but they are different quantities.

### 2.4 Regime smoothing

Raw Viterbi output flickers. `_smooth_regimes` reverts any run shorter than `MIN_REGIME_BARS = 3` to the previous confirmed label, where a label becomes "confirmed" once it has survived a run of ≥3 bars (bar 0 is confirmed immediately).

### 2.5 Signal

$$\text{LONG} \iff (\text{Regime}=\text{Bull}) \wedge \Big(\textstyle\sum_{i=1}^{10} C_i \ge 8\Big) \wedge (\sigma_t \le 8\%)$$

### 2.6 Backtest accounting

$E_0$ is snapshotted at entry and held fixed for the trade's life. On each exit of fraction $f$ at price $P$:

$$\Delta E = E_0 \cdot f \cdot \left(\frac{P}{P_{\text{entry}}} - 1\right) \cdot L, \qquad L = 1.5$$

Mark-to-market uses the same form with the currently open fraction. Equity compounds across trades.

---

## 3. Empirical findings

### 3.1 EM does not converge

| Measure | Value |
|---|---|
| Iterations used | 100 of 100 (the cap) |
| Final Δ log-likelihood | 0.0305 |
| Tolerance | 0.01 |
| `monitor_.converged` | `True` |

The model stops because it exhausts its iteration budget, not because it converged. **`monitor_.converged` is misleading** — hmmlearn defines it as `iter == n_iter or Δ < tol`, so hitting the cap reports success. The likelihood is still climbing when fitting stops.

### 3.2 The fitted states are not persistent

This is the central problem. For a regime model, the diagonal of $A$ should dominate — regimes should last. Expected dwell time is $1/(1 - A_{kk})$.

| State | Occupancy | $A_{kk}$ | Expected dwell | Mean return |
|---|---|---|---|---|
| s0 | 20.0% | 0.291 | 1.4 bars | +0.03% |
| s1 | 5.5% | 0.185 | 1.2 bars | **+1.05%** |
| s2 | 11.3% | 0.072 | 1.1 bars | +0.10% |
| s3 | 34.1% | 0.481 | 1.9 bars | −0.01% |
| s4 | 22.2% | 0.427 | 1.7 bars | +0.04% |
| s5 | 6.9% | 0.198 | 1.2 bars | **−1.03%** |

Every state has an expected dwell of **1.1 to 1.9 bars**. The model has effectively learned a Gaussian *mixture* — near-independent per-bar classification — with the Markov structure contributing almost nothing.

Confirming this on the labelled series: 1,548 distinct regime runs, **median run length 1 bar**, and **65.9% of runs shorter than 3 bars**. The `MIN_REGIME_BARS = 3` filter is not a refinement; it is load-bearing, suppressing two-thirds of all transitions.

### 3.3 Bull and Bear are volatility tail states

| | Occupancy | Mean return | Mean Range | Mean Vol_Change |
|---|---|---|---|---|
| **Bull** (s1) | 5.5% | +0.92% | 1.56% | +2.03 |
| **Bear** (s5) | 6.9% | −0.95% | 1.41% | +1.87 |
| Typical (s0/s3) | 54% | ~0.00% | 0.36–0.44% | −0.43 / −1.00 |

Bull and Bear are near-mirror images: large moves, ~3–4× the typical intrabar range, on heavy volume. They are not trending regimes — they are **big-candle states**.

So "Regime = Bull" translates to: *the bar that just closed was a large green candle on high volume.* This is a description of the present bar, not a forecast.

### 3.4 The signal is contemporaneous, not predictive

The acid test. If Bull is tradable, the return of the **next** bar should stay positive.

| Ticker | Bull, same bar | Bull, next bar | t |
|---|---|---|---|
| BTC | +1.0361% | +0.0300% | +0.71 |
| ETH | +1.4475% | +0.0927% | +1.73 |
| SOL | +0.9683% | −0.0019% | −0.05 |
| ADA | +1.0226% | +0.2087% | +1.76 |

The effect collapses by a factor of **30–500** from the current bar to the next, and **no ticker reaches significance** (|t| < 1.96). On SOL it flips sign.

Testing the full LONG entry condition on forward returns:

| Ticker | n LONG | Next bar | Next 24h | t (24h) |
|---|---|---|---|---|
| BTC | 169 | +0.043% | **−0.591%** | **−2.34** |
| ETH | 185 | +0.137% | −0.310% | −0.79 |
| SOL | 427 | +0.010% | +0.278% | +0.96 |
| ADA | 126 | +0.164% | +2.942% | +3.35 |

BTC's LONG signal is followed by a **significantly negative** 24-hour return. ADA is significantly positive. The two cancel and the sign is inconsistent across assets — which is what noise looks like when tested four times.

Because entry fills at the close of the very bar whose ~+1% move defined the Bull state, the strategy systematically **buys the top of spike bars**.

### 3.5 Sensitivity to the fitting window

Refitting the scaler, HMM and Bull/Bear labels on the first 60% only, then evaluating on the held-out 40%:

| Ticker | In-sample (as shipped) | Walk-forward |
|---|---|---|
| BTC | −4.1%, Sharpe −0.17, 31 trades | −2.4%, Sharpe 0.00, 29 trades |
| ETH | −25.8%, Sharpe −0.83, 30 trades | **+34.5%**, Sharpe +1.44, 41 trades |
| SOL | −22.4%, Sharpe −0.42, 34 trades | −32.8%, Sharpe −2.06, 24 trades |
| ADA | +9.5%, Sharpe +0.49, 23 trades | **0.0%, 0 trades** |

Note what this does *and does not* show. In-sample fitting is **not** systematically inflating returns — the honest version is sometimes better. What it shows is that results swing by 60 percentage points on ETH and vanish entirely on ADA depending on the fitting window. The backtest numbers carry error bars far wider than the effects being claimed.

### 3.6 Look-ahead, quantified

Four distinct channels. Measured individually:

| Channel | Mechanism | Measured impact |
|---|---|---|
| Parameter | HMM/scaler/IQR/labels fitted on the full series | 92.8% label agreement on held-out data, but Bull-bar count 191 (full-fit) vs 306 (walk-forward) |
| Decoding | Viterbi picks the best path over $x_{1:T}$ | **4.0%** of bars change state when decoded causally |
| Confidence | $\gamma_t$ conditions on $x_{1:T}$ | `HMM_Confidence` is a hindsight quantity by construction |
| Smoothing | run length measured forward | negligible — 4 bars of 8,450 (0.05%) |

Smoothing look-ahead is far smaller than expected; the "confirmed set" logic contains it. The dominant channel is parameter fitting.

### 3.7 State identity permutes, the partition does not

Across seeds {42, 0, 1, 7, 2024} the Bull state is variously s1, s5, s5, s3, s2 — but the resulting **Bull/Bear/Neutral partition agrees 96.2–100%** with the seed-42 baseline. Labelling-by-mean-return is doing its job and is robust.

One consequence: the raw integer shown as "HMM State 1" in the hero banner is **seed-dependent and carries no stable meaning**. It should not be surfaced to users.

### 3.8 Posterior confidence is saturated

`HMM_Confidence`: mean 0.909, median 0.979, **38.4% of bars above 0.99**, only 6.4% below 0.6. With near-zero state persistence and well-separated Gaussians, the posterior is almost always near-certain. It measures how cleanly a bar fits a Gaussian, not how reliable the regime call is — and it is displayed in the Scenario panel where it reads as the latter.

---

## 4. Assumptions

Stated explicitly, since most are implicit in the code:

1. **Markov, order 1** — tomorrow depends only on today's state. No memory of duration.
2. **Gaussian emissions** — crypto returns are heavily fat-tailed; IQR clipping at 10×IQR is what keeps this tractable, at the cost of discarding the tail events a regime model most wants to catch.
3. **Stationarity** — one parameter set for 730 days. Contradicted by §3.5.
4. **Fixed K = 6** — not selected by AIC/BIC/cross-validation; the 4–8 slider is exposed to users with no guidance.
5. **Regimes are recoverable from 3 features** — return, range, volume change; no order book, funding, cross-asset or macro input.
6. **Volume is meaningful** — yfinance crypto volume is aggregated across venues and patchy; it drives one of three features.
7. **Bars are hourly** — false; see `docs/STRATEGY.md` §0.
8. **Execution at the signal bar's close**, no fees, no slippage, no funding cost on leverage, unlimited liquidity.
9. **Full-sample fitting is acceptable** — §3.6.

---

## 5. Gaps, ranked

### Critical — invalidates the current interpretation

1. **The signal has no demonstrated forward edge** (§3.4). Same-bar effects of ~1% collapse to ~0.03–0.2% next bar, none significant; BTC's 24h forward return after LONG is significantly *negative*. Nothing in the app tests this, so the failure is invisible.
2. **The HMM is not finding regimes** (§3.2). Dwell times of 1.1–1.9 bars mean the Markov structure is inert. A Gaussian mixture would produce nearly the same labels far more cheaply — which is a diagnosis, not a suggestion.
3. **Backtest results are not robust to the fitting window** (§3.5): −25.8% → +34.5% on ETH; ADA's edge disappears entirely.

### High

4. **EM does not converge** (§3.1) and the convergence flag says otherwise.
5. **Full-sample fitting** (§3.6) — no walk-forward or expanding-window evaluation exists anywhere in the codebase.
6. **No benchmark for the confirmation filter.** Nothing measures whether requiring 8-of-10 beats 0-of-10. The threshold, the ten conditions, and their cutoffs (RSI 80, ADX 30, σ 6%/8%) are unvalidated free parameters — roughly 15 tunable knobs against four assets.
7. **No transaction costs.** At 23–86 trades per asset with partial exits, realistic fees plus slippage would consume a large share of any edge, and the leverage carries no funding cost.

### Medium

8. **`HMM_Confidence` is a hindsight quantity** presented as live confidence (§3.8).
9. **Raw `HMM_State` is surfaced in the UI** but is seed-dependent and meaningless (§3.7).
10. **`K` is exposed without model selection** — no AIC/BIC comparison.
11. **Bull/Bear labelled by fitted mean, tabulated by empirical mean** (§2.3).
12. **Bull/Bear are defined as extremes**, so they always exist — even in a flat market, some state wins the argmax. There is no "no clear regime" outcome.

### Low

13. Charts hardcode dark-theme colours; light mode leaves axes near-illegible.
14. `streamlit>=1.35` is unpinned, and 1.55 deprecates the `use_container_width` that commit `53928f0` standardised on — it now warns on every render.
15. Only the scheduler's defaults (730d, K=6) are pre-warmed; any other sidebar combination is a guaranteed cold recompute.

---

## 6. Fixed in `7c82f70` (this build)

Arithmetic-level defects, all with regression tests:

- **t-statistic** was `annualised_Sharpe × √N`, inflating t by ~94×. BTC read t = 148.6; the correct value is 1.73 — *not* significant.
- **Sharpe annualisation** assumed 8,760 bars/year; observed density is ~4,250, a 1.44× overstatement.
- **Momentum/Volatility/cooldown/duration** used bar counts as if bars were hourly.
- **Cache** was hardcoded to a mounted-volume path and failed silently off it.
- **Scenario Calculator** had been built and tested but was not rendered.

These were real bugs and the numbers are now right. None of them touch §5's critical items — correct arithmetic on an unvalidated signal is still an unvalidated signal.

---

## 7. Recommended next steps

In priority order:

1. **Build an event study harness.** Forward returns at 1/6/24/72h conditioned on Bull, on LONG, and on confirmation count, with confidence intervals. This is ~50 lines and settles whether anything here has an edge. Everything else is premature until it exists.
2. **Make evaluation walk-forward by default.** Expanding-window refit, out-of-sample labels only. Report in-sample and out-of-sample side by side in the UI.
3. **Fix convergence.** Raise `n_iter` until Δ < tol, or accept the latency; assert on `Δ`, not on `monitor_.converged`.
4. **Add transaction costs** (fees + slippage + funding) as a sidebar parameter, defaulting to something realistic rather than zero.
5. **Test the regime premise directly.** Compare the HMM against a Gaussian mixture and a simple volatility-quantile classifier. If they perform alike — which §3.2 predicts — the HMM is not earning its complexity, and either the features need to carry persistence (multi-bar aggregates) or the model choice should change.
6. **Model selection for K** via BIC across 4–8, per ticker.
7. Stop surfacing raw `HMM_State`; relabel `HMM_Confidence` as a fit statistic or drop it.

---

## 8. Reproducing these numbers

All figures come from the cached 730d/K=6 pipeline output. The diagnostics were run ad hoc against `pipeline`, `models` and `strategy` directly — they are **not** currently part of the test suite, which is itself gap #1 above. Step 7.1 should land them as a committed, runnable harness.

*Educational project. Nothing here is financial advice, and §3.4 is the reason.*
