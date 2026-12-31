"""
quant/multiasset/data.py
────────────────────────
Daily panel on the US trading calendar: ETFs from yfinance (dividend-adjusted)
plus BTC/ETH resampled from the hourly crypto store onto the same bars.

Bar convention (one row per NYSE trading day d, labelled at 16:00 New York in UTC):
  ETFs    open = 09:30 open, close = 16:00 close (adjusted OHLC).
  Crypto  open = open of the hourly bar starting 10:00 ET on d,
          close = last hourly close ending at or before 16:00 ET on d,
          high/low over every hour since the previous bar's close (weekends
          and holidays included — conservative for the liquidation check).
A decision at row d uses only data known by 16:00 ET on d and fills at the
next row's open (engine one-bar lag), so crypto and ETFs are time-aligned and
nothing from after the decision leaks in.

Cash rate: 13-week T-bill yield (^IRX), converted to a per-bar rate.
"""

from typing import Dict, Iterable, Optional, Tuple

import numpy as np
import pandas as pd

from quant.data import quality, store

ETF_DATASET = "etf_1d"
ETFS = ("SPY", "EFA", "EEM", "IEF", "TLT", "GLD", "DBC")
CRYPTO = ("BTC", "ETH")
RATE = "^IRX"
BARS_PER_YEAR = 252.0
NY = "America/New_York"


def _close_stamp(dates: pd.DatetimeIndex) -> pd.DatetimeIndex:
    local = pd.DatetimeIndex(dates).tz_localize(None).normalize() + pd.Timedelta(hours=16)
    return local.tz_localize(NY).tz_convert("UTC").rename("timestamp")


def fetch_etfs(symbols: Iterable[str] = ETFS + (RATE,), start: str = "2005-01-01",
               end: Optional[str] = None) -> Dict[str, int]:
    """Download adjusted daily OHLCV from yfinance into the store. Returns rows per symbol."""
    import yfinance as yf
    syms = list(symbols)
    df = yf.download(syms, start=start, end=end, auto_adjust=True, progress=False, group_by="ticker")
    out = {}
    for s in syms:
        x = df[s].dropna(how="all").rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
        x.index = _close_stamp(x.index)
        x["available_at"] = x.index
        out[s] = store.upsert(ETF_DATASET, s.replace("^", ""), x)
    return out


def crypto_daily(hourly: pd.DataFrame, closes: pd.DatetimeIndex) -> pd.DataFrame:
    """Resample an hourly OHLC frame (index = bar open, UTC) onto the trading-day closes."""
    h = hourly.dropna(subset=["close"])
    end = h.index + pd.Timedelta(hours=1)
    pos = np.searchsorted(closes.asi8, end.asi8, side="left")      # first close ≥ bar end
    inside = pos < len(closes)
    h, end, pos = h[inside], end[inside], pos[inside]
    g = h.assign(_bar=pos)
    agg = g.groupby("_bar").agg(high=("high", "max"), low=("low", "min"), close=("close", "last"),
                                volume=("volume", "sum"))
    # Open: first hour starting at or after 10:00 ET of the session day (= close − 6h).
    session_open = closes[pos] - pd.Timedelta(hours=6)
    op = g[h.index >= session_open].groupby("_bar")["open"].first()
    agg["open"] = op
    out = agg.reindex(range(len(closes)))
    out.index = closes
    return out[["open", "high", "low", "close", "volume"]]


def load_daily_panel(etfs: Iterable[str] = ETFS, crypto: Iterable[str] = CRYPTO,
                     start: Optional[str] = None, end: Optional[str] = None
                     ) -> Tuple[Dict[str, pd.DataFrame], pd.Series]:
    """(panel, cash_rate_per_bar). `end` is exclusive."""
    frames = {s: store.read(ETF_DATASET, s) for s in etfs}
    frames = {s: f for s, f in frames.items() if len(f)}
    if not frames:
        raise RuntimeError("No ETF data stored — run quant.multiasset.data.fetch_etfs() first")
    closes = pd.DatetimeIndex(sorted(set().union(*[f.index for f in frames.values()])), name="timestamp")
    for s in crypto:
        hr = store.read(store.OHLCV, s)
        if len(hr):
            frames[s] = crypto_daily(quality.clean_ohlcv(hr)[0], closes)
    panel = {k: pd.DataFrame({s: f[k] for s, f in frames.items()}).reindex(closes)
             for k in ("open", "high", "low", "close", "volume")}
    rate = store.read(ETF_DATASET, RATE.replace("^", ""))
    cash = (rate["close"].reindex(closes).ffill() / 100.0 / BARS_PER_YEAR) if len(rate) else pd.Series(0.0, index=closes)
    keep = np.ones(len(closes), bool)
    if start is not None:
        keep &= closes >= pd.Timestamp(start, tz="UTC")
    if end is not None:
        keep &= closes < pd.Timestamp(end, tz="UTC")
    panel = {k: v[keep] for k, v in panel.items()}
    return panel, cash[keep].fillna(0.0)
