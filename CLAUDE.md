# cryptoforecasttool: project summary

Status as of 2027-01-01. Research happens on the branch `phase0/foundation`, which is not yet merged.
`main` is the live v1 dashboard at btgtraders.com.

## Current strategy
**A multi-asset hybrid on daily bars**: 7 ETFs (SPY, EFA, EEM, IEF, TLT, GLD, DBC) plus BTC and ETH.
- The lead candidate is **M3: risk parity with a long/flat trend filter** (`quant/multiasset/`).
- Each asset is sized by inverse volatility, and the book targets 10% volatility.
- Each position is scaled by a trend score (1, 3 and 12-month returns); assets in a downtrend go to cash.
- It trades weekly, with position limits, an expected-shortfall cap, a drawdown brake and a circuit breaker.
- Development out-of-sample, 2006–24, after all costs: Sharpe 0.78, CAGR 4.6%, max drawdown −12.3%.
  It made +10.5% in the GFC and −0.4% in 2022. It passed all four pre-registered criteria,
  but only by a thin margin ([docs/MULTIASSET_RESULTS.md](docs/MULTIASSET_RESULTS.md)).
- **The one-shot holdout (2025–26) passed**: Sharpe 0.81, CAGR 4.6%, max drawdown −5.0%, against −18.8% for SPY
  ([docs/MULTIASSET_HOLDOUT.md](docs/MULTIASSET_HOLDOUT.md)). The 2025–26 span is now spent for M3.
- Expectations: this strategy preserves capital and compounds slowly. It will not make 5–15% a month.

## Done
- **v1 HMM dashboard** (`app/`, `pipeline/`, `strategy/`): live on Railway + Cloudflare. The HMM is now retired as a
  strategy because it was unsound ([docs/CURRENT_STATUS_BUILD.md](docs/CURRENT_STATUS_BUILD.md)).
- **`quant/` research foundation:**
  - Point-in-time data store (ccxt crypto, yfinance ETFs).
  - Data cleaning.
  - Long/short backtester with exact P&L attribution: fees, slippage, funding, borrow, margin interest, liquidation.
  - Walk-forward validation, the Deflated Sharpe Ratio and a block bootstrap.
  - Risk overlays.
  - Bayesian forecasting module (`quant/bayes`).
- **Studies already run, all pre-registered:**
  - Crypto trend-following: failed its 2025–26 holdout (Sharpe 0.49) ([docs/OOS_RESULTS.md](docs/OOS_RESULTS.md)).
  - Risk stack: passed the 2017–18 stress test ([docs/RESULTS_2017_2018.md](docs/RESULTS_2017_2018.md)).
  - Crypto market-neutral core: neutral, but no edge ([docs/CORE_STUDY.md](docs/CORE_STUDY.md)).
  - Multi-asset hybrid: M3 passed development and the holdout ([docs/THESIS_MULTIASSET.md](docs/THESIS_MULTIASSET.md)).

## Next
1. ~~One-shot holdout of M3~~. Done 2027-01-01: PASS.
2. **Paper trading: built, not yet deployed** (`quant/paper/`). It runs as a Railway cron service from
   `phase0/foundation` with a Postgres ledger and an Alpaca paper account ($100k). Stop rules are
   pre-registered in [docs/PAPER_TRADING_RULES.md](docs/PAPER_TRADING_RULES.md), with amendment 1
   (crypto is cash-funded; the rules compare against a *feasible* shadow). Amendment 1 was verified by replaying
   the real trader over 2018–24 against Alpaca's cash rules: tracking error 0.11%/yr, no halts
   ([docs/PAPER_REPLAY.md](docs/PAPER_REPLAY.md); `python -m quant.paper.replay`). Setup, dry run and go-live are in
   [docs/PAPER_TRADING_OPS.md](docs/PAPER_TRADING_OPS.md). The `?tab=paper` dashboard tab (password,
   no nav link) is on `main`; it shows "not configured" until the Railway variables are set. Alerts stay private: a local watcher per device
   (`tools/alerts_watch/`), never shown on the dashboard.
3. **Sizing decision.** M3 runs at about 6% vol against its 10% budget. Scaling it up is a new strategy and must be
   pre-registered before testing.
4. **Later:** a Bayesian changepoint risk overlay, an allocation layer across sleeves
   (risk parity first, Black-Litterman only if it beats it), and optional cross-checks with NautilusTrader.

## Working rules
- **Holdout discipline:** develop only on data before 2025. Each new strategy gets one pre-registered holdout
  run, then paper trading. Never re-use a spent holdout. The Deflated Sharpe trial count so far is **22**.
  Every new variant adds to it.
- **Pushing to `main` redeploys btgtraders.com.** Confirm before pushing. The Docker image uses Python 3.12
  and port 8501, and runs as root.
- **Tests:** `pytest -q` (296 pass). Set `QUANT_DATA_DIR` to point at the local data store
  (locally `C:/Users/maxde/quant_data`; use the venv `C:\Users\maxde\venvs\forecast_tool`).
- **Paper-trading rules** change only through a dated, pre-registered amendment. Never tighten or loosen
  them after seeing paper data without one.
- **Never commit** secrets, `.xlsx` files or `.claude/`.
