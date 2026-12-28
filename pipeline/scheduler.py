"""
pipeline/scheduler.py
──────────────────────
Background scheduler that pre-computes all 4 tickers every 60 minutes.

Use create_scheduler() via st.cache_resource for a process-level singleton.

Startup warm-up runs in the background
──────────────────────────────────────
create_scheduler() used to compute every cold ticker *synchronously* before
returning. Because it is called at the top of the dashboard script, the first
visitor after each deploy saw "Running _start_scheduler()" and a blank page for
the whole 4-ticker computation. The warm-up now runs on a background thread,
and the dashboard calls wait_for_ticker() so a request
for a ticker that is being warmed waits for that result instead of computing
the same thing a second time in parallel.

Public API
──────────
  create_scheduler()             → BackgroundScheduler (call via st.cache_resource)
  refresh_all_tickers()          → None (also callable directly for testing)
  wait_for_ticker(ticker, secs)  → bool  True once the ticker is ready or no
                                          warm-up is running
  warmup_status()                → dict  {"running": bool, "done": int, "total": int}
  DEFAULT_PERIOD                 — "730d"
  DEFAULT_N_STATES               — 6
"""

import logging
import threading
import time

from apscheduler.schedulers.background import BackgroundScheduler

from pipeline.cache import read_cache, write_cache
from pipeline.download import TICKERS
from strategy.signals import get_ticker_data

DEFAULT_PERIOD   = "730d"
DEFAULT_N_STATES = 6

logger = logging.getLogger(__name__)

# Warm-up state. _warming is set for the duration of the startup warm-up; each
# ticker's event is set once that ticker is done (successfully or not), so
# waiters never block on a ticker that failed.
_warming = threading.Event()
_ticker_ready = {t: threading.Event() for t in TICKERS}


def _compute_and_store(ticker: str, label: str) -> None:
    try:
        data = get_ticker_data(
            ticker   = ticker,
            period   = DEFAULT_PERIOD,
            n_states = DEFAULT_N_STATES,
        )
        write_cache(ticker, DEFAULT_PERIOD, DEFAULT_N_STATES, data)
        logger.info("Scheduler: %s %s", label, ticker)
    except Exception as exc:
        logger.error("Scheduler: %s failed for %s — %s", label, ticker, exc)


def refresh_all_tickers() -> None:
    """Run the full pipeline for all 4 tickers and write results to the cache."""
    logger.info("Scheduler: starting hourly refresh")
    t0 = time.perf_counter()
    for ticker in TICKERS:
        _compute_and_store(ticker, "refreshed")
    logger.info("Scheduler: refresh complete in %.1fs", time.perf_counter() - t0)


def _warm_stale_tickers() -> None:
    """Compute any ticker whose cache is missing or stale, flagging each when done."""
    t0 = time.perf_counter()
    try:
        for ticker in TICKERS:
            try:
                if read_cache(ticker, DEFAULT_PERIOD, DEFAULT_N_STATES) is None:
                    _compute_and_store(ticker, "warmed")
            finally:
                _ticker_ready[ticker].set()
    finally:
        _warming.clear()
        for ev in _ticker_ready.values():
            ev.set()
        logger.info("Scheduler: warm-up finished in %.1fs", time.perf_counter() - t0)


def wait_for_ticker(ticker: str, timeout: float = 180.0) -> bool:
    """
    Block until the startup warm-up has finished with `ticker`.

    Returns immediately (True) when no warm-up is running or the ticker is not
    one the warm-up handles. Returns False only on timeout.
    """
    if not _warming.is_set() or ticker not in _ticker_ready:
        return True
    return _ticker_ready[ticker].wait(timeout)


def warmup_status() -> dict:
    done = sum(ev.is_set() for ev in _ticker_ready.values())
    return {"running": _warming.is_set(), "done": done, "total": len(_ticker_ready)}


def create_scheduler() -> BackgroundScheduler:
    """
    Start the background scheduler, with the cold-cache warm-up as an immediate
    one-off job and the hourly refresh after it.
    Must be called via @st.cache_resource to ensure one instance per process.
    """
    for ev in _ticker_ready.values():
        ev.clear()
    _warming.set()

    # Plain daemon thread for the one-off warm-up. (An APScheduler "date" job
    # races with shutdown and gains nothing here.) The first hourly refresh is
    # 60 minutes out, far beyond the warm-up's duration, so they don't overlap.
    threading.Thread(target=_warm_stale_tickers, name="hmm-warmup", daemon=True).start()

    scheduler = BackgroundScheduler()
    scheduler.add_job(refresh_all_tickers, "interval", minutes=60, id="refresh")
    scheduler.start()
    logger.info("Scheduler: started — warm-up running in background, interval=60min")
    return scheduler
