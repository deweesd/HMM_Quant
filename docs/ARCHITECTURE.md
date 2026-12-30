# Architecture

## Folder Structure

```
cryptoforecasttool/
├── pipeline/          # Data acquisition, feature engineering, caching
│   ├── download.py    # OHLCV fetch from yfinance
│   ├── features.py    # Returns, Range, Vol_Change + IQR clipping
│   ├── indicators.py  # EMA, RSI, MACD, ADX, Vol SMA, Momentum, Volatility
│   ├── timegrid.py    # Irregular-bar-index helpers (density, wall-clock lookbacks)
│   ├── cache.py       # Versioned disk cache with graceful degradation
│   └── scheduler.py   # APScheduler singleton; hourly pre-computation
├── models/            # Machine learning models
│   └── hmm.py         # GaussianHMM fit + Bull/Bear/Neutral labelling + smoothing
├── strategy/          # Trading logic
│   ├── signals.py     # 10-confirmation scoring + σ gate + get_ticker_data()
│   ├── exits.py       # Trailing stop + partial exit ladder (pure functions)
│   ├── backtest.py    # Regime-based backtest engine with partial exits
│   └── explain.py     # Scenario calculator + historical replay
├── app/               # Streamlit dashboard
│   ├── dashboard.py   # Interactive UI (run with: streamlit run app/dashboard.py)
│   ├── charts.py      # Plotly figure builders (pure)
│   ├── metrics.py     # Risk statistics (pure)
│   └── css.py         # Design system
├── docs/              # Documentation
│   ├── ARCHITECTURE.md
│   └── STRATEGY.md
├── tests/             # pytest suite
└── assets/            # Images and design references
    └── regime_detection.png
```

## Data Flow

```
pipeline/download.py        → pd.DataFrame (OHLCV)
    ↓
pipeline/features.py        → pd.DataFrame (+ Returns, Range, Vol_Change)
    ↓
pipeline/indicators.py      → pd.DataFrame (+ EMA, RSI, MACD, ADX, …)
    ↓
models/hmm.py               → pd.DataFrame (+ HMM_State, Regime, HMM_Confidence)
    ↓
strategy/signals.py         → pd.DataFrame (+ Confirmations, Signal, Vol_Gated)
    ↓
strategy/backtest.py        → equity_curve, bh_curve, trades_df, metrics
    ↓
app/dashboard.py            → Streamlit UI
```

`get_ticker_data()` in `strategy/signals.py` orchestrates steps 1–5 as a single call. The dashboard calls `get_ticker_data()`, `run_backtest()`, `get_scenario()` and `get_historical_replay()` independently, each behind its own `st.cache_data` wrapper.

## Module Boundaries

`app/dashboard.py` is a **top-to-bottom Streamlit script**, not an importable module — importing it executes the whole app, starts the background scheduler, and downloads live market data. Anything that needs a unit test therefore lives outside it:

| Pure (testable, no Streamlit) | Impure (script only) |
|---|---|
| `app/charts.py`, `app/metrics.py` | `app/dashboard.py` |
| `strategy/*`, `models/*`, `pipeline/*` | — |

`strategy/explain.py` and `app/metrics.py` deliberately contain no `st.*` calls; caching is the caller's responsibility.

## Caching & Scheduling

Two layers, with different lifetimes:

| Layer | Scope | TTL |
|---|---|---|
| `st.cache_data` | in-process, per parameter set | 3600s (4200s for `load_ticker`) |
| `pipeline/cache.py` | on disk, shared across restarts if a volume is mounted | 70 min |

`pipeline/scheduler.py` warms cold entries at startup **on a background thread** (the page renders immediately; `load_ticker` calls `wait_for_ticker()` so it reuses the warm-up result instead of computing it twice) and refreshes all four tickers every 60 minutes. If the disk write fails, results are kept in process memory for the TTL. Each pipeline run logs one INFO timing line (download / features / HMM fit / signals) to stdout, which is visible in the host's deploy logs.

**Cache location** resolves in order: `CACHE_DIR` env var → `/data/cache` on POSIX hosts with a writable `/data` → a directory under the system temp dir. Writes never raise; on failure the app degrades to recomputing per request and `cache_status()` reports it so the dashboard can surface a warning.

**Schema version** — `CACHE_SCHEMA_VERSION` is part of every cache filename. Bump it whenever the shape or meaning of a cached DataFrame changes, so stale pickles are ignored rather than silently mixed with fresh data.

> Only the scheduler's defaults (`730d`, 6 states) are pre-warmed. Selecting a different Data Window or HMM State count in the sidebar is a guaranteed cache miss and triggers a live recompute for all four tickers.

## Public API Reference

### `pipeline/download.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `download_ohlcv(ticker, period, interval)` | function | Returns flat OHLCV DataFrame |
| `TICKERS` | list | `["BTC-USD", "ETH-USD", "SOL-USD", "ADA-USD"]` |
| `TICKER_LABELS` | dict | Maps ticker → short name |
| `PERIOD` / `INTERVAL` | str | Defaults: `"730d"` / `"1h"` |

### `pipeline/features.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `engineer_features(df)` | function | Adds Returns, Range, Vol_Change; drops NaN/inf; IQR clips |
| `robust_clip(series, mult)` | function | IQR-based clip |
| `FEATURE_COLS` | list | `["Returns", "Range", "Vol_Change"]` |

### `pipeline/indicators.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `add_indicators(df)` | function | Adds all 10 technical indicators |
| `compute_adx(df, period)` | function | Wilder-smoothed ADX (period=14) |
| `MOMENTUM_HOURS` / `VOLATILITY_HOURS` | float | Wall-clock windows (24.0 each) |

### `pipeline/timegrid.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `median_bar_hours(index)` | function | Median spacing between bars, in hours |
| `bars_per_year(index)` | function | Observed bar **density** over the covered span |
| `annualisation_factor(index)` | function | `sqrt(bars_per_year)` — for Sharpe |
| `lookback_values(series, hours)` | function | Gap-aware replacement for `shift(n_bars)` |

### `pipeline/cache.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `write_cache(ticker, period, n_states, data)` | function | → `bool`; never raises |
| `read_cache(ticker, period, n_states)` | function | → `dict \| None` |
| `get_last_refreshed(ticker)` | function | → `datetime \| None` (UTC, tz-aware) |
| `cache_dir()` / `is_persistent()` / `cache_status()` | function | Location and health |
| `CACHE_SCHEMA_VERSION` / `TTL_MINUTES` | int | `2` / `70` |

### `pipeline/scheduler.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `create_scheduler()` | function | Starts the background warm-up thread and the 60-min job. Call via `st.cache_resource` |
| `refresh_all_tickers()` | function | Full pipeline for all 4 tickers → disk |
| `DEFAULT_PERIOD` / `DEFAULT_N_STATES` | — | `"730d"` / `6` |

### `models/hmm.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `fit_hmm(df, n_states, random_state)` | function | → `(df, bull_id, bear_id, state_summary, model, scaler)` |
| `N_STATES` / `RANDOM_SEED` / `MIN_REGIME_BARS` | int | `6` / `42` / `3` |

`HMM_Confidence` is added to the returned DataFrame, **not** to the return tuple.

### `strategy/signals.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `get_ticker_data(ticker, period, interval, n_states, rand_seed)` | function | Full pipeline → dict with `df`, `bull_state_id`, `bear_state_id`, `state_summary`, `ticker` |
| `score_signals(df)` | function | Adds 10 confirmations + Confirmations + Signal + Vol_Gated |
| `CONFIRM_COLS` / `CONFIRM_LABELS` | list / dict | The 10 confirmation columns and their labels |

### `strategy/exits.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `check_trailing_stop(price, peak, stop_pct)` | function | → `bool` |
| `check_partial_exits(gain_pct, position_fraction, thresholds, tiers_fired)` | function | → `list[dict]` |
| `build_exit_thresholds(mode, user_ladder)` | function | Validates and returns a ladder |
| `TRAILING_STOP_PCT` / `RECOMMENDED_LADDER` | — | `0.05` / 5-tier schedule |

### `strategy/backtest.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `run_backtest(df, initial_capital, leverage, position_mode, user_exit_ladder)` | function | → `(equity_curve, bh_curve, trades_df, metrics)` |
| `INITIAL_CAPITAL` / `LEVERAGE` / `COOLDOWN_HOURS` | float | `20000.0` / `1.5` / `72.0` |

`trades_df` has 14 columns; one row per partial *and* per full close. Per-trade statistics (Win Rate, Total Trades, Avg Trade Return) count full-close rows only.

### `strategy/explain.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `get_scenario(df, ticker, position_usd, exit_thresholds)` | function | Forward-looking exit schedule for the latest bar |
| `get_historical_replay(df, n)` | function | Last `n` completed LONG trades, aggregated across partials |

### `app/charts.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `build_candlestick(df_plot, ticker)` | function | Candles + EMAs + BUY/SELL markers + regime bands + volume |
| `build_equity_chart(equity, bh, ticker)` | function | Strategy vs Buy & Hold |
| `get_regime_spans(df)` | function | Consolidates consecutive same-regime bars |
| `style_summary(df)` | function | Styler for the regime state table |

### `app/metrics.py`
| Symbol | Type | Description |
|--------|------|-------------|
| `compute_risk_metrics(df)` | function | σ, annualised Sharpe, t-stat, significance, rating |
| `compute_sr_ranking(all_data)` | function | Tickers sorted by Sharpe descending |
| `T_STAT_95` | float | `1.96` |
