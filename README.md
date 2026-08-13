# HMM_Quant

Regime-based crypto trading dashboard powered by Hidden Markov Models.

Detects latent market regimes in hourly BTC, ETH, SOL, and ADA data using a 6-state GaussianHMM, then generates trade signals when 8 of 10 technical confirmation signals align with a Bull regime. Includes a live dashboard with regime detection, signal display, and backtesting.

**Live app: [btgtraders.com](https://btgtraders.com)**


---

## Hosting & Infrastructure

The app ships as a self-contained Docker image and is **host-neutral** — it reads `$PORT` at startup, so it runs as-is on any container host (Render, Fly.io, Cloud Run, Heroku, a VPS).

> **Hosting status:** the Railway deployment has been retired. `railway.toml` is gone and the Dockerfile no longer assumes Railway's volume conventions. A replacement host has not been selected yet.

| Layer | Technology |
|---|---|
| Frontend / UI | Streamlit (Python) |
| Charting | Plotly |
| Containerization | Docker (python:3.11-slim, multi-stage) |
| Hosting | *not currently deployed* |
| Domain | btgtraders.com via Namecheap |
| Market Data | yfinance (Yahoo Finance) |
| Regime Model | hmmlearn GaussianHMM |

### Disk cache

Pre-computed pipeline results are cached to disk so visitors don't wait 30–60s for a cold start. The location resolves in this order:

1. `CACHE_DIR` environment variable, if set;
2. `/data/cache` on POSIX hosts that mount a writable `/data`;
3. a directory under the system temp dir.

Mounting a persistent volume and pointing `CACHE_DIR` at it gives warm restarts. **Without one the app still works** — it falls back to ephemeral temp storage and shows a notice in the UI rather than failing silently.

---

## Quick Start (Local Development)

```bash
# Install dependencies
pip install -r requirements.txt

# Run the dashboard locally
streamlit run app/dashboard.py
```

The app is also fully containerized for local Docker use:

```bash
docker build -t hmm-quant .
docker run -p 8501:8501 hmm-quant
# Visit http://localhost:8501
```

---

## Project Structure

```
HMM_Quant/
├── app/           # Streamlit dashboard, charts, metrics, CSS design system
├── pipeline/      # Data download, feature engineering, cache, scheduler
├── models/        # GaussianHMM regime detection
├── strategy/      # Signal scoring, exit ladder, backtesting, explainability
├── docs/          # Architecture and strategy documentation
├── tests/         # pytest suite
└── assets/        # Images and design references
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full module map and data flow.

---

## Strategy

The system uses a 3-feature HMM (Returns, Intrabar Range, Volume Change) to classify each hourly bar into one of 6 regimes. States are automatically labelled Bull (highest mean return) and Bear (lowest mean return), then smoothed so runs shorter than 3 bars don't count as a regime change.

A **LONG** signal fires when:
- Current regime is Bull
- At least 8 of 10 technical confirmation signals are true (RSI, MACD, ADX, EMA, Momentum, Volatility, Volume)
- Realised volatility is at or below the 8% σ gate

Positions exit on a Bear regime flip, a 5% trailing stop, or a 5-tier partial profit-taking ladder.

See [docs/STRATEGY.md](docs/STRATEGY.md) for the full signal table, exit rules, and the data caveats that shape them.

> ⚠️ **Read this before drawing conclusions from the signals.**
> [docs/CURRENT_STATUS_BUILD.md](docs/CURRENT_STATUS_BUILD.md) reviews the model
> empirically. In short: the fitted HMM does not detect persistent regimes
> (expected dwell time 1.1–1.9 bars), its Bull/Bear states are large-candle
> states rather than trends, and the LONG signal shows **no statistically
> significant forward edge** on any of the four assets — it is negative on BTC.
> The engineering is sound; the modelling premise is not yet validated.

---

## Tickers

| Ticker | Name |
|--------|------|
| BTC-USD | Bitcoin |
| ETH-USD | Ethereum |
| SOL-USD | Solana |
| ADA-USD | Cardano |

---

## Dependencies

See `requirements.txt`. Key libraries: `streamlit`, `hmmlearn`, `yfinance`, `scikit-learn`, `plotly`, `pandas`, `numpy`.

---

## Testing

```bash
pip install pytest
pytest
```

Note that `app/dashboard.py` is a top-to-bottom Streamlit script — importing it runs the app and downloads live data. Testable logic lives in `app/charts.py`, `app/metrics.py`, and the `pipeline` / `strategy` / `models` packages.

---

## Deployment

Key deployment files:
- `Dockerfile` — multi-stage build, Python 3.11, binds `$PORT` (default 8501)
- `.dockerignore` — keeps tests, docs, and local artifacts out of the image
- `.streamlit/config.toml` — headless server config

```bash
docker build -t hmm-quant .
docker run -p 8501:8501 -e CACHE_DIR=/data/cache -v hmm-cache:/data/cache hmm-quant
```

> `.streamlit/config.toml` currently sets `enableCORS = false` and `enableXsrfProtection = false`. These were workarounds for the old host's proxy. Re-enable both unless the replacement host demonstrably needs them off.

---

*For educational purposes only. Not financial advice.*
