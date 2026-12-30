"""
quant/data/store.py
───────────────────
Parquet store, one file per (dataset, symbol):

    {data_dir}/{dataset}/{SYMBOL}.parquet

Datasets: "ohlcv_1h" (index = bar open time) and "funding" (index = funding
time). Every row carries `available_at`, the moment the value became knowable:
bar open + 1h for OHLCV, the print time for funding. Backtests filter on it to
stay point-in-time.

Location: QUANT_DATA_DIR env var → /data/quant on POSIX hosts with a writable
/data volume (Railway) → a temp directory.
"""

import os
import tempfile
from typing import Iterable, Optional

import pandas as pd

OHLCV = "ohlcv_1h"
FUNDING = "funding"


def data_dir() -> str:
    env = os.environ.get("QUANT_DATA_DIR")
    if env:
        return env
    if os.name != "nt" and os.path.isdir("/data") and os.access("/data", os.W_OK):
        return "/data/quant"
    return os.path.join(tempfile.gettempdir(), "cryptoforecasttool_data")


def _path(dataset: str, symbol: str) -> str:
    return os.path.join(data_dir(), dataset, f"{symbol.upper()}.parquet")


def read(dataset: str, symbol: str) -> pd.DataFrame:
    """Stored frame, or an empty frame if nothing is stored yet."""
    path = _path(dataset, symbol)
    if not os.path.exists(path):
        return pd.DataFrame(index=pd.DatetimeIndex([], tz="UTC", name="timestamp"))
    df = pd.read_parquet(path)
    df.index = pd.DatetimeIndex(df.index, name="timestamp")
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    return df


def write(dataset: str, symbol: str, df: pd.DataFrame) -> None:
    """Atomic replace: write to a temp file in the same dir, then os.replace."""
    path = _path(dataset, symbol)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    os.close(fd)
    try:
        df.to_parquet(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def upsert(dataset: str, symbol: str, new: pd.DataFrame) -> int:
    """Merge `new` into the stored frame (new rows win on overlap). Returns rows added."""
    if new.empty:
        return 0
    old = read(dataset, symbol)
    before = len(old)
    merged = pd.concat([old, new]) if before else new.copy()
    merged = merged[~merged.index.duplicated(keep="last")].sort_index()
    write(dataset, symbol, merged)
    return len(merged) - before


def last_timestamp(dataset: str, symbol: str) -> Optional[pd.Timestamp]:
    df = read(dataset, symbol)
    return df.index[-1] if len(df) else None


def load_panel(symbols: Iterable[str], field: str = "close", dataset: str = OHLCV,
               as_of=None) -> pd.DataFrame:
    """
    Wide frame (timestamp × symbol) of one field.

    With `as_of`, only rows whose `available_at` <= as_of are included, which
    is what a strategy at time `as_of` could have known.
    """
    cols = {}
    for sym in symbols:
        df = read(dataset, sym)
        if df.empty or field not in df:
            continue
        if as_of is not None:
            df = df[df["available_at"] <= pd.Timestamp(as_of)]
        cols[sym.upper()] = df[field]
    if not cols:
        return pd.DataFrame()
    return pd.DataFrame(cols).sort_index()
