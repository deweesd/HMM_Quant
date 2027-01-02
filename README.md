# forecasttool

Systematic forecasting and trading research tool. It began as a crypto regime-forecasting dashboard and is now a
pre-registered research pipeline for a **multi-asset, risk-managed trend strategy**.

**Live app: [btgtraders.com](https://btgtraders.com)**: the original v1 HMM dashboard (a research artefact, not an edge).

## Status (2027-01-01)

| Part | State |
|---|---|
| **M3 strategy**: risk parity with a long/flat trend filter, 7 ETFs + BTC/ETH | Passed development testing and its one-shot 2025–26 holdout |
| **Paper trading** (`quant/paper/`) | Built and verified by a replay on development data. Not yet live |
| **v1 HMM dashboard** (`app/`, `pipeline/`, `strategy/`) | Live, but retired as a strategy: the model was shown to be unsound |

### The current strategy: M3
A daily-bar book of SPY, EFA, EEM, IEF, TLT, GLD, DBC, BTC and ETH:
- **Sizing:** each asset is sized by inverse volatility, and the book targets 10% volatility.
- **Trend filter:** each position is scaled by a trend score (1, 3 and 12-month returns); assets in a
  downtrend go to cash.
- **Trading:** weekly, with position limits, an expected-shortfall cap, a drawdown brake and a circuit
  breaker.

| After all costs | Sharpe | CAGR | Max drawdown |
|---|---|---|---|
| Development out-of-sample, 2006–24 | 0.78 | 4.6% | −12.3% |
| One-shot holdout, 2025–26 | 0.81 | 4.6% | −5.0% (SPY: −18.8%) |

It made +10.5% in the GFC and −0.4% in 2022. **Set expectations accordingly:** this strategy
preserves capital and compounds slowly. It passed every pre-registered criterion, but by a thin
margin. See [docs/THESIS_MULTIASSET.md](docs/THESIS_MULTIASSET.md),
[docs/MULTIASSET_RESULTS.md](docs/MULTIASSET_RESULTS.md) and
[docs/MULTIASSET_HOLDOUT.md](docs/MULTIASSET_HOLDOUT.md).

### Paper trading
A scheduled service trades M3 in an Alpaca **paper** account. It refuses live keys, keeps a Postgres
ledger, and checks every session against the frozen backtest. Its stop rules (operational halts and
strategy kills on drawdown, volatility, tracking error, gap to the backtest and cost) were
**pre-registered before any code existed**:
[docs/PAPER_TRADING_RULES.md](docs/PAPER_TRADING_RULES.md).

- **Amendment 1:** Alpaca crypto is cash-only, so crypto is funded by scaling down the ETFs, and the rules
  compare paper against a *feasible* backtest that follows the same rule.
- **Verification:** the real trader was replayed over 2018–24 data against a simulator of Alpaca's cash
  rules. Tracking error was 0.11%/yr, with no halts or kills
  ([docs/PAPER_REPLAY.md](docs/PAPER_REPLAY.md)).
- **Operations:** [docs/PAPER_TRADING_OPS.md](docs/PAPER_TRADING_OPS.md).

## Research record
Every study was pre-registered (thesis and pass criteria written before results) and tested with
walk-forward validation, the Deflated Sharpe Ratio and a block bootstrap.

| Study | Result | Write-up |
|---|---|---|
| v1 HMM regime signals | No significant forward edge; retired | [CURRENT_STATUS_BUILD.md](docs/CURRENT_STATUS_BUILD.md) |
| Crypto trend-following, long/short | Failed its 2025–26 holdout (Sharpe 0.49) | [OOS_RESULTS.md](docs/OOS_RESULTS.md) |
| Risk stack under the 2017–18 bubble and crash | Passed | [RESULTS_2017_2018.md](docs/RESULTS_2017_2018.md) |
| Crypto market-neutral core | Neutral, but no edge | [CORE_STUDY.md](docs/CORE_STUDY.md) |
| **Multi-asset hybrid (M3)** | **Passed development and holdout** | [MULTIASSET_RESULTS.md](docs/MULTIASSET_RESULTS.md) |

**Rules this project keeps:**
- Development uses only data before 2025.
- Each strategy gets exactly one holdout run, which is then spent.
- Every variant tried counts toward the Deflated Sharpe trial count (**22** so far).
- Paper-trading rules change only through a dated amendment, never after seeing paper results.

**Next:** finish paper-trading deployment. After that, a pre-registered study on whether to scale M3
toward its full volatility budget (it runs at about 6% against 10%). Later, a Bayesian changepoint risk
overlay and an allocation layer across strategies.

## Project structure
```
forecast_tool/
├── quant/                  # v2 research foundation
│   ├── data/               #   point-in-time store (ccxt crypto, yfinance ETFs), cleaning
│   ├── backtest/           #   long/short engine: costs, funding, margin, liquidation, drawdown brake, circuit breaker
│   ├── research/           #   walk-forward, Deflated Sharpe, block bootstrap, study runners
│   ├── risk/               #   overlays: smoothing, vol target, position limits, ES cap
│   ├── sleeves/            #   crypto market-neutral core sleeve
│   ├── multiasset/         #   M3 and its study / holdout runners
│   ├── bayes/              #   Bayesian forecasting module
│   └── paper/              #   M3 paper trader, ledger, stop rules, calibration, replay
├── app/                    # Streamlit dashboard (v1 HMM tabs + a password-gated paper view)
├── pipeline/, models/, strategy/   # v1 HMM pipeline
├── tools/                  # local utilities
├── docs/                   # pre-registrations, results, design and ops docs
└── tests/                  # pytest suite (296 tests)
```
Design of the research foundation: [docs/PHASE0_DESIGN.md](docs/PHASE0_DESIGN.md). v1 module map:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start
```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt pytest

export QUANT_DATA_DIR=/path/to/quant_data        # local point-in-time data store
pytest -q                                        # some research tests read the data store

streamlit run app/dashboard.py                   # v1 dashboard on http://localhost:8501

python -m quant.paper.calibrate                  # stop-rule calibration (development data only)
python -m quant.paper.replay --settle-lag 1      # replay the paper trader over 2018–24
```
`app/dashboard.py` is a top-to-bottom Streamlit script: importing it runs the app and downloads live
data. Testable logic lives in the modules it imports.

## Hosting and infrastructure
The dashboard ships as a Docker image (`python:3.12-slim`, multi-stage, Streamlit on port **8501**) on
**Railway**, behind **Cloudflare** (`btgtraders.com`, `www`). **Every push to `main` redeploys the site.**

- **Port.** The Dockerfile hardcodes 8501 rather than reading Railway's injected `$PORT` (8080); reading
  `$PORT` caused the Dec 2026 502s. If you change the port, change the domain's target port in
  Railway → Networking too.
- **Root user.** The container runs as root so it can write the root-owned `/data` volume and
  Streamlit's `$HOME` files.
- **Cache.** Pipeline results are cached on disk. It uses `CACHE_DIR` if set, then `/data/cache`,
  then the system temp dir. The app still works without a volume: it shows a notice and recomputes.
- **Paper trader.** It runs as a separate Railway cron service (`railway.paper.json`) with its own
  Postgres database.
- **Streamlit config.** `.streamlit/config.toml` sets `enableCORS = false` and
  `enableXsrfProtection = false`, workarounds for an old host's proxy. Re-enable both unless the host
  needs them off.

```bash
docker build -t forecast_tool .
docker run -p 8501:8501 -e CACHE_DIR=/data/cache -v cft-cache:/data/cache forecast_tool
```

| Layer | Technology |
|---|---|
| UI / charts | Streamlit, Plotly |
| Research | pandas, NumPy, SciPy, scikit-learn, pyarrow |
| Market data | ccxt (crypto), yfinance (ETFs, rates) |
| Paper trading | alpaca-py (paper only), SQLAlchemy, PostgreSQL |
| Hosting | Docker on Railway, Cloudflare |

## v1: the HMM dashboard
The live site runs a 6-state Gaussian HMM on hourly BTC, ETH, SOL and ADA (returns, intrabar range,
volume change). A LONG signal fires in the Bull state when at least 8 of 10 technical confirmations
agree and volatility is under the gate. Exits come from a Bear flip, a 5% trailing stop or a 5-tier
profit ladder. Details: [docs/STRATEGY.md](docs/STRATEGY.md).

> ⚠️ **Read [docs/CURRENT_STATUS_BUILD.md](docs/CURRENT_STATUS_BUILD.md) before using the signals.**
> The fitted HMM does not detect persistent regimes (expected dwell time 1.1–1.9 bars). Its Bull and
> Bear states are large-candle states, not trends. The LONG signal shows **no statistically significant
> forward edge** on any asset, and it is negative on BTC. This is why the project moved on to `quant/`.

---

*For educational and research purposes only. Not financial advice. Paper trading uses simulated money.*
