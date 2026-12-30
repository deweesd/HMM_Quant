# Phase 0 — Research Foundation

**Status:** in progress on branch `phase0/foundation` (started 2026-12-29)
**Goal:** build the infrastructure a systematic fund would require before trusting any signal: point-in-time data, an honest long/short backtester with realistic costs, and walk-forward validation. Phase 0 changes nothing on btgtraders.com.

## Decisions (2026-12-29)

| Topic | Decision |
|---|---|
| Data | Exchange data via `ccxt` (replaces yfinance, whose hourly crypto bars are ~50% zero-volume) |
| Bars | Regime fit on 4h/daily bars (Phase 1); execution and accounting on hourly bars |
| Universe | BTC, ETH, BNB, XRP, SOL, TRX, DOGE, LINK, ADA, LTC (top-10 by market cap with HYPE/XMR/ZEC swapped for longer-history LINK/ADA/LTC) |
| Direction | Long/short via perpetuals; funding and liquidation modeled from the start |

## Data sources (measured from a US connection, 2026-12-29)

Binance and Bybit return HTTP 451/403 to US IPs and are not used.

| Asset | Price source (hourly OHLCV) | History from | Funding source | Funding from |
|---|---|---|---|---|
| BTC, LTC | Coinbase `X/USD` | 2017-01 | Hyperliquid | 2023-05 |
| ETH | Coinbase | 2017-01 | Hyperliquid | 2023-05 |
| XRP | Coinbase | 2019-02 | Hyperliquid | 2023-06 |
| LINK | Coinbase | 2019-06 | Hyperliquid | 2023-05 |
| ADA | Coinbase | 2021-03 | Hyperliquid | 2023-10 |
| DOGE | Coinbase | 2021-06 | Hyperliquid | 2023-05 |
| SOL | Coinbase | 2021-06 | Hyperliquid | 2023-05 |
| BNB | Binance.US `BNB/USD` until 2022, then OKX `BNB/USDT` (Binance.US became untraded) | 2019-09 | Hyperliquid | 2023-05 |
| TRX | OKX `TRX/USDT` (Binance.US TRX had a 3-year hole and ~40% zero-volume bars) | 2022-04 | Hyperliquid | 2023-08 |
| XRP gap | Bitstamp `XRP/USD` fills Coinbase's 2021-01 → 2023-07 delisting | | | |

**Spot as perp proxy.** Perpetuals are anchored to spot by funding; the basis is typically a few basis points, which is small next to fees and slippage. Backtests use spot prices plus funding cash flows.

**Funding before real data.** Before an asset's first Hyperliquid funding print, the backtest charges an assumed rate (default 0.01% per 8h ≈ 11%/yr, longs pay shorts). Every result reports what fraction of funding was assumed vs. observed.

**Assets enter when their history starts.** No back-filling. An asset becomes eligible once it has the minimum history a strategy needs.

## Known biases (accepted for Phase 0, recorded so results are read correctly)

1. **Survivorship:** the universe is today's top 10. A point-in-time universe needs historical market-cap data (Phase 4).
2. **Venue:** US persons cannot trade perps on Hyperliquid; its data is used for research only. Live execution would need a US venue.
3. **Spot proxy:** basis is ignored.

## Components

### 1. Data layer — `quant/data/`
- `universe.py` — the asset list with source exchange and symbol per asset.
- `sources.py` — `ccxt` fetchers with pagination, retries with backoff, and rate limiting. OHLCV and funding history.
- `store.py` — Parquet store (one file per asset per dataset) under `QUANT_DATA_DIR` (default `/data/quant` on Railway, temp dir locally). Incremental: each update fetches only past the last stored timestamp. Every row carries `available_at` (bar close time for OHLCV, print time for funding) so a backtest can enforce point-in-time reads.
- `quality.py` — gap, duplicate, zero-volume and outlier report per asset.
- CLI: `python -m quant.data.update [--assets BTC,ETH] [--since 2019-01-01]`.

### 2. Backtest engine v2 — `quant/backtest/`
- Hourly event loop over a panel of assets. Strategy returns **target weights** (signed, fraction of equity) using only data with `available_at <= t`.
- Orders fill at the **next bar's open**.
- Costs: taker fee (default 5 bps), slippage = `k × bar volatility` (default k = 0.1), applied to traded notional.
- Funding: hourly accrual on signed notional; longs pay positive funding, shorts receive it.
- Margin: gross leverage cap; an account-level liquidation check marks equity to the bar's adverse extreme.
- Output: equity curve, per-asset positions, trades, and a cost breakdown (fees / slippage / funding) that reconciles exactly to P&L.

### 3. Walk-forward — `quant/research/walkforward.py`
Rolling train → embargo gap → test windows. Strategies with fitted parameters are refit on each train window and evaluated on the following test window. Metrics are reported on the stitched out-of-sample equity only.

### 4. Metrics — `quant/research/metrics.py`
Annualised return/vol, Sharpe, Sortino, max drawdown, Calmar, turnover, hit rate, exposure, and the Deflated Sharpe Ratio (Bailey & López de Prado) given the number of trials.

### 5. Baselines
Equal-weight long buy-and-hold; long/short time-series momentum; the current HMM strategy re-run with filtered (forward-only) probabilities.

### 6. Tests (invariants, not just examples)
- P&L reconciles: equity change = price P&L − fees − slippage − funding.
- Funding signs correct for long and short.
- **No look-ahead:** perturbing data after time *t* never changes signals or positions at or before *t*.
- Store round-trips, incremental updates don't duplicate, pagination covers gaps.
