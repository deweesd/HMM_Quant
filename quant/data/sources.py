"""
quant/data/sources.py
─────────────────────
Paginated, retrying fetchers over ccxt. Both return tidy DataFrames indexed by
a tz-aware UTC timestamp.

  fetch_ohlcv_range(exchange, symbol, timeframe, since, until)
      → DataFrame[open, high, low, close, volume], index = bar OPEN time.
        Only fully closed bars are returned.
  fetch_funding_range(exchange, symbol, since, until)
      → DataFrame[funding_rate], index = funding time floored to the hour.

`exchange` is any object with ccxt's fetch_ohlcv / fetch_funding_rate_history
signatures, so tests can pass a fake.
"""

import logging
import time
from typing import Callable, Optional

import pandas as pd

logger = logging.getLogger(__name__)

OHLCV_COLUMNS = ["open", "high", "low", "close", "volume"]

_MAX_RETRIES = 5
_MAX_EMPTY_SKIPS = 400          # windows to skip forward over before giving up


def make_exchange(exchange_id: str):
    """A ccxt client with built-in rate limiting."""
    import ccxt
    return getattr(ccxt, exchange_id)({"enableRateLimit": True, "timeout": 30000})


def _to_ms(ts) -> int:
    """Epoch milliseconds. Ints are taken as already being milliseconds."""
    if isinstance(ts, int):
        return ts
    t = pd.Timestamp(ts)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return int(t.value // 1_000_000)          # .value is always nanoseconds


def _now_ms() -> int:
    return int(time.time() * 1000)


def _is_retryable(exc: Exception) -> bool:
    try:
        import ccxt
        if isinstance(exc, (ccxt.BadSymbol, ccxt.BadRequest, ccxt.AuthenticationError)):
            return False
        return isinstance(exc, (ccxt.NetworkError, ccxt.ExchangeNotAvailable,
                                ccxt.RateLimitExceeded, ccxt.RequestTimeout))
    except ImportError:            # tests with fakes
        return isinstance(exc, (ConnectionError, TimeoutError))


def _with_retries(fn: Callable, *args, sleep: Callable = time.sleep, **kwargs):
    for attempt in range(_MAX_RETRIES):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            if attempt == _MAX_RETRIES - 1 or not _is_retryable(exc):
                raise
            wait = min(2 ** attempt, 30)
            logger.warning("Retry %d/%d after %s: %s", attempt + 1, _MAX_RETRIES,
                           type(exc).__name__, exc)
            sleep(wait)


def timeframe_ms(timeframe: str) -> int:
    unit, n = timeframe[-1], int(timeframe[:-1])
    return n * {"m": 60_000, "h": 3_600_000, "d": 86_400_000}[unit]


def fetch_ohlcv_range(exchange, symbol: str, timeframe: str = "1h",
                      since=None, until=None, limit: int = 300,
                      now_ms: Optional[int] = None, sleep: Callable = time.sleep) -> pd.DataFrame:
    """
    All closed bars with open time in [since, until).

    Paginates forward from `since`. An empty page is ambiguous (before listing,
    or a hole in the exchange's history), so the cursor skips one page-width
    forward and keeps going, up to _MAX_EMPTY_SKIPS consecutive empty pages.
    """
    step = timeframe_ms(timeframe)
    now = now_ms if now_ms is not None else _now_ms()
    end = min(_to_ms(until) if until is not None else now, now)
    cursor = _to_ms(since) if since is not None else end - 1000 * step

    rows, empty_run = [], 0
    while cursor < end:
        batch = _with_retries(exchange.fetch_ohlcv, symbol, timeframe,
                              since=cursor, limit=limit, sleep=sleep)
        batch = [b for b in (batch or []) if b[0] >= cursor]
        if not batch:
            empty_run += 1
            if empty_run > _MAX_EMPTY_SKIPS:
                break
            cursor += limit * step
            continue
        empty_run = 0
        rows.extend(batch)
        cursor = batch[-1][0] + step

    if not rows:
        return pd.DataFrame(columns=OHLCV_COLUMNS, index=pd.DatetimeIndex([], tz="UTC", name="timestamp"),
                            dtype="float64")

    df = pd.DataFrame(rows, columns=["timestamp"] + OHLCV_COLUMNS)
    df = df[(df["timestamp"] < end) & (df["timestamp"] + step <= now)]   # closed bars only
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.drop_duplicates("timestamp", keep="last").set_index("timestamp").sort_index()
    return df.astype("float64")


def fetch_funding_range(exchange, symbol: str, since=None, until=None, limit: int = 500,
                        now_ms: Optional[int] = None, sleep: Callable = time.sleep) -> pd.DataFrame:
    """Funding prints with time in [since, until), floored to the hour."""
    now = now_ms if now_ms is not None else _now_ms()
    end = min(_to_ms(until) if until is not None else now, now)
    cursor = _to_ms(since) if since is not None else end - 30 * 86_400_000

    rows = []
    while cursor < end:
        batch = _with_retries(exchange.fetch_funding_rate_history, symbol,
                              since=cursor, limit=limit, sleep=sleep)
        batch = [b for b in (batch or []) if b.get("timestamp") is not None and b["timestamp"] >= cursor]
        if not batch:
            break
        rows.extend((b["timestamp"], b["fundingRate"]) for b in batch)
        nxt = batch[-1]["timestamp"] + 1
        if nxt <= cursor:
            break
        cursor = nxt

    if not rows:
        return pd.DataFrame({"funding_rate": pd.Series(dtype="float64")},
                            index=pd.DatetimeIndex([], tz="UTC", name="timestamp"))

    df = pd.DataFrame(rows, columns=["timestamp", "funding_rate"])
    df = df[df["timestamp"] < end]
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True).dt.floor("h")
    df = df.drop_duplicates("timestamp", keep="last").set_index("timestamp").sort_index()
    df["funding_rate"] = df["funding_rate"].astype("float64")
    return df
