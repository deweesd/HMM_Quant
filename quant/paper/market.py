"""
quant/paper/market.py
─────────────────────
Market data for the paper trader: the SAME sources and panel builder the
backtest uses (yfinance ETFs + ccxt hourly crypto → load_daily_panel), plus
unadjusted opens for measuring fill slippage.

  refresh()          incremental store update (ETFs from ~10 days back, crypto incremental)
  panel()            (panel, cash_rate) exactly as the backtest builds it
  expected_opens(d)  price each fill is measured against: unadjusted 09:30 open
                     for ETFs, the 10:00 ET hourly open for crypto (already raw)
"""

import logging
from datetime import date, timedelta
from typing import Dict, Protocol

import pandas as pd

from quant.multiasset.data import CRYPTO, ETF_DATASET, ETFS, RATE, fetch_etfs, load_daily_panel
from quant.paper.config import NY

logger = logging.getLogger(__name__)


class MarketData(Protocol):
    def refresh(self) -> None: ...
    def panel(self): ...
    def expected_opens(self, session: date) -> Dict[str, float]: ...


def session_dates(index: pd.DatetimeIndex) -> pd.Index:
    return pd.Index(index.tz_convert(NY).date)


class StoreMarketData:
    def __init__(self):
        self._panel = None

    def refresh(self) -> None:
        from quant.data import store
        from quant.data.universe import get_asset
        from quant.data.update import update_asset
        last = store.last_timestamp(ETF_DATASET, "SPY")
        start = "2005-01-01" if last is None else (last - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
        fetch_etfs(tuple(ETFS) + (RATE,), start=start)
        exchanges = {}
        for s in CRYPTO:
            update_asset(get_asset(s), exchanges=exchanges)
        self._panel = None

    def panel(self):
        if self._panel is None:
            self._panel = load_daily_panel()
        return self._panel

    def expected_opens(self, session: date) -> Dict[str, float]:
        import yfinance as yf
        out: Dict[str, float] = {}
        df = yf.download(list(ETFS), start=(session - timedelta(days=7)).isoformat(),
                         end=(session + timedelta(days=1)).isoformat(), auto_adjust=False,
                         progress=False, group_by="ticker")
        for s in ETFS:
            try:
                x = df[s]["Open"].dropna()
                x.index = pd.DatetimeIndex(x.index).date
                if session in x.index:
                    out[s] = float(x.loc[session])
            except KeyError:
                logger.warning("No raw open for %s on %s", s, session)
        panel, _ = self.panel()
        o = panel["open"]
        days = session_dates(o.index)
        if session in days:
            row = o.iloc[list(days).index(session)]
            for s in CRYPTO:
                if s in row and pd.notna(row[s]):
                    out[s] = float(row[s])
        return out
