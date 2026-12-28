"""Tests for pipeline/scheduler.py refresh logic."""
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from pipeline.scheduler import (
    DEFAULT_N_STATES,
    DEFAULT_PERIOD,
    _warm_stale_tickers,
    create_scheduler,
    refresh_all_tickers,
    wait_for_ticker,
    warmup_status,
)


def test_refresh_all_tickers_calls_get_ticker_data_for_all_four():
    mock_data = {"df": MagicMock()}
    with patch("pipeline.scheduler.get_ticker_data", return_value=mock_data) as mock_get, \
         patch("pipeline.scheduler.write_cache") as mock_write:
        refresh_all_tickers()
        assert mock_get.call_count == 4
        assert mock_write.call_count == 4


def test_refresh_all_tickers_uses_default_params():
    mock_data = {"df": MagicMock()}
    with patch("pipeline.scheduler.get_ticker_data", return_value=mock_data) as mock_get, \
         patch("pipeline.scheduler.write_cache"):
        refresh_all_tickers()
        for c in mock_get.call_args_list:
            assert c.kwargs["period"] == DEFAULT_PERIOD
            assert c.kwargs["n_states"] == DEFAULT_N_STATES


def test_refresh_all_tickers_continues_after_single_failure():
    call_count = 0

    def flaky(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise ValueError("yfinance timeout")
        return {"df": MagicMock()}

    with patch("pipeline.scheduler.get_ticker_data", side_effect=flaky), \
         patch("pipeline.scheduler.write_cache"):
        refresh_all_tickers()  # must not raise
    assert call_count == 4


def test_warm_stale_tickers_skips_fresh_cache():
    with patch("pipeline.scheduler.read_cache", return_value={"df": MagicMock()}), \
         patch("pipeline.scheduler.get_ticker_data") as mock_get, \
         patch("pipeline.scheduler.write_cache"):
        _warm_stale_tickers()
        mock_get.assert_not_called()


def test_warm_stale_tickers_refreshes_missing_cache():
    with patch("pipeline.scheduler.read_cache", return_value=None), \
         patch("pipeline.scheduler.get_ticker_data", return_value={"df": MagicMock()}) as mock_get, \
         patch("pipeline.scheduler.write_cache"):
        _warm_stale_tickers()
        assert mock_get.call_count == 4


def test_warm_stale_tickers_continues_after_failure():
    call_count = 0

    def flaky(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("warmup error")
        return {"df": MagicMock()}

    with patch("pipeline.scheduler.read_cache", return_value=None), \
         patch("pipeline.scheduler.get_ticker_data", side_effect=flaky), \
         patch("pipeline.scheduler.write_cache"):
        _warm_stale_tickers()  # must not raise
    assert call_count == 4


# ── background warm-up ────────────────────────────────────────────────────────

def test_wait_for_ticker_returns_immediately_when_no_warmup_running():
    assert warmup_status()["running"] is False
    assert wait_for_ticker("BTC-USD", timeout=0.01) is True


def test_create_scheduler_returns_before_warmup_finishes_and_waiters_unblock():
    gate = threading.Event()

    def slow(ticker, **kwargs):
        gate.wait(5)
        return {"df": MagicMock(), "ticker": ticker}

    with patch("pipeline.scheduler.read_cache", return_value=None), \
         patch("pipeline.scheduler.get_ticker_data", side_effect=slow), \
         patch("pipeline.scheduler.write_cache"):
        t0 = time.perf_counter()
        sched = create_scheduler()
        try:
            # Startup no longer blocks on the pipeline.
            assert time.perf_counter() - t0 < 2.0
            assert warmup_status()["running"] is True
            # A waiter on a ticker still being computed times out...
            assert wait_for_ticker("BTC-USD", timeout=0.05) is False
            # ...and unblocks once the warm-up finishes.
            gate.set()
            assert wait_for_ticker("ADA-USD", timeout=5) is True
            deadline = time.time() + 5
            while warmup_status()["running"] and time.time() < deadline:
                time.sleep(0.01)
            assert warmup_status() == {"running": False, "done": 4, "total": 4}
        finally:
            gate.set()
            sched.shutdown(wait=True)


def test_warmup_releases_waiters_even_when_every_ticker_fails():
    with patch("pipeline.scheduler.read_cache", return_value=None), \
         patch("pipeline.scheduler.get_ticker_data", side_effect=RuntimeError("no network")), \
         patch("pipeline.scheduler.write_cache"):
        sched = create_scheduler()
        try:
            assert wait_for_ticker("SOL-USD", timeout=5) is True
        finally:
            sched.shutdown(wait=True)
