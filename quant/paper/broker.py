"""
quant/paper/broker.py
─────────────────────
Broker interface for the paper trader, in the project's asset names
(SPY … DBC, BTC, ETH).

  Broker         the protocol the trader depends on
  FakeBroker     in-memory broker for tests (fills on demand)
  AlpacaBroker   Alpaca PAPER only — refuses live keys and live endpoints

Orders carry a deterministic client_order_id, so a re-run finds the existing
order instead of placing a second one.
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Protocol
from zoneinfo import ZoneInfo

from quant.paper.config import ASSETS, NY, is_crypto

TERMINAL = {"filled", "canceled", "expired", "rejected", "done_for_day", "replaced"}
OPEN = {"new", "accepted", "pending_new", "partially_filled", "accepted_for_bidding", "held", "pending_replace",
        "calculated", "pending_cancel"}


class NotPaperError(RuntimeError):
    pass


@dataclass
class Account:
    equity: float
    cash: float
    buying_power: float
    non_marginable_buying_power: float
    blocked: bool = False


@dataclass
class Order:
    client_order_id: str
    asset: str
    side: str                  # "buy" | "sell"
    qty: float
    tif: str                   # "opg" | "day" | "gtc"
    status: str = "new"
    broker_id: str = ""
    filled_qty: float = 0.0
    filled_avg_price: Optional[float] = None
    filled_at: Optional[datetime] = None


@dataclass
class Session:
    date: date
    open: datetime             # tz-aware, New York
    close: datetime


class Broker(Protocol):
    is_paper: bool

    def account(self) -> Account: ...
    def positions(self) -> Dict[str, float]: ...
    def submit(self, client_order_id: str, asset: str, side: str, qty: float, tif: str) -> Order: ...
    def order(self, client_order_id: str) -> Optional[Order]: ...
    def cancel(self, client_order_id: str) -> None: ...
    def latest_price(self, asset: str) -> float: ...
    def calendar(self, start: date, end: date) -> List[Session]: ...


# ── Fake ─────────────────────────────────────────────────────────────────────
@dataclass
class FakeBroker:
    cash: float = 100_000.0
    pos: Dict[str, float] = field(default_factory=dict)
    prices: Dict[str, float] = field(default_factory=dict)
    orders: Dict[str, Order] = field(default_factory=dict)
    sessions: List[Session] = field(default_factory=list)
    reject: set = field(default_factory=set)        # assets whose orders get rejected
    fee_rate_crypto: float = 0.0
    is_paper: bool = True

    def account(self) -> Account:
        eq = self.cash + sum(q * self.prices.get(a, 0.0) for a, q in self.pos.items())
        return Account(equity=eq, cash=self.cash, buying_power=2 * eq, non_marginable_buying_power=max(self.cash, 0.0))

    def positions(self) -> Dict[str, float]:
        return {a: q for a, q in self.pos.items() if abs(q) > 1e-12}

    def submit(self, client_order_id, asset, side, qty, tif) -> Order:
        if client_order_id in self.orders:
            raise ValueError(f"duplicate client_order_id {client_order_id}")
        o = Order(client_order_id, asset, side, float(qty), tif, status="accepted", broker_id=f"b-{len(self.orders)}")
        if asset in self.reject:
            o.status = "rejected"
        if is_crypto(asset) and side == "sell" and qty > self.pos.get(asset, 0.0) + 1e-9:
            o.status = "rejected"                     # Alpaca: crypto cannot be shorted
        self.orders[client_order_id] = o
        return replace(o)

    def order(self, client_order_id):
        o = self.orders.get(client_order_id)
        return replace(o) if o else None

    def cancel(self, client_order_id):
        o = self.orders.get(client_order_id)
        if o and o.status not in TERMINAL:
            o.status = "canceled"

    def latest_price(self, asset):
        return self.prices[asset]

    def calendar(self, start, end):
        return [s for s in self.sessions if start <= s.date <= end]

    # test helpers
    def fill(self, client_order_id: str, price: float, when: Optional[datetime] = None) -> None:
        o = self.orders[client_order_id]
        if o.status in TERMINAL:
            return
        sgn = 1 if o.side == "buy" else -1
        fee_units = o.qty * self.fee_rate_crypto if is_crypto(o.asset) else 0.0
        self.pos[o.asset] = self.pos.get(o.asset, 0.0) + sgn * o.qty - (fee_units if sgn > 0 else 0.0)
        self.cash -= sgn * o.qty * price + (fee_units * price if sgn < 0 else 0.0)
        o.status, o.filled_qty, o.filled_avg_price, o.filled_at = "filled", o.qty, price, when

    def fill_open(self, tif: str, prices: Dict[str, float], when: Optional[datetime] = None) -> None:
        for cid, o in list(self.orders.items()):
            if o.tif == tif and o.status not in TERMINAL and o.asset in prices:
                self.fill(cid, prices[o.asset], when)

    def expire(self, tif: str) -> None:
        for o in self.orders.values():
            if o.tif == tif and o.status not in TERMINAL:
                o.status = "expired"


def make_sessions(days, open_t=(9, 30), close_t=(16, 0)) -> List[Session]:
    tz = ZoneInfo(NY)
    return [Session(d, datetime(d.year, d.month, d.day, *open_t, tzinfo=tz),
                    datetime(d.year, d.month, d.day, *close_t, tzinfo=tz)) for d in days]


# ── Alpaca (paper only) ──────────────────────────────────────────────────────
def _order_symbol(asset: str) -> str:
    return f"{asset}/USD" if is_crypto(asset) else asset


def _asset_of(symbol: str) -> str:
    s = symbol.replace("/", "")
    return s[:-3] if s.endswith("USD") and s[:-3] in ASSETS else s


class AlpacaBroker:
    is_paper = True

    def __init__(self, api_key: str, secret_key: str):
        from alpaca.common.enums import BaseURL
        from alpaca.data.historical import CryptoHistoricalDataClient
        from alpaca.trading.client import TradingClient

        if not api_key or not api_key.startswith("PK"):
            raise NotPaperError("Refusing to start: ALPACA key is not a paper key (paper keys start with 'PK').")
        self._tc = TradingClient(api_key, secret_key, paper=True)
        if self._tc._base_url != BaseURL.TRADING_PAPER:
            raise NotPaperError(f"Refusing to start: trading endpoint is {self._tc._base_url}, not paper.")
        self._cd = CryptoHistoricalDataClient(api_key, secret_key)

    @classmethod
    def from_env(cls) -> "AlpacaBroker":
        import os
        return cls(os.environ.get("ALPACA_API_KEY_ID", ""), os.environ.get("ALPACA_API_SECRET_KEY", ""))

    def account(self) -> Account:
        a = self._tc.get_account()
        return Account(equity=float(a.equity), cash=float(a.cash), buying_power=float(a.buying_power),
                       non_marginable_buying_power=float(a.non_marginable_buying_power),
                       blocked=bool(a.trading_blocked or a.account_blocked))

    def positions(self) -> Dict[str, float]:
        return {_asset_of(p.symbol): float(p.qty) for p in self._tc.get_all_positions()}

    @staticmethod
    def _conv(o) -> Order:
        st = o.status.value if hasattr(o.status, "value") else str(o.status)
        tif = o.time_in_force.value if hasattr(o.time_in_force, "value") else str(o.time_in_force)
        side = o.side.value if hasattr(o.side, "value") else str(o.side)
        return Order(client_order_id=o.client_order_id, asset=_asset_of(o.symbol), side=side,
                     qty=float(o.qty or 0), tif=tif, status=st, broker_id=str(o.id),
                     filled_qty=float(o.filled_qty or 0),
                     filled_avg_price=float(o.filled_avg_price) if o.filled_avg_price else None,
                     filled_at=o.filled_at)

    def submit(self, client_order_id, asset, side, qty, tif) -> Order:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest
        req = MarketOrderRequest(symbol=_order_symbol(asset), qty=qty,
                                 side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                                 time_in_force={"opg": TimeInForce.OPG, "day": TimeInForce.DAY,
                                                "gtc": TimeInForce.GTC}[tif],
                                 client_order_id=client_order_id)
        return self._conv(self._tc.submit_order(req))

    def order(self, client_order_id):
        from alpaca.common.exceptions import APIError
        try:
            return self._conv(self._tc.get_order_by_client_id(client_order_id))
        except APIError as e:
            if getattr(e, "status_code", None) == 404 or "not found" in str(e).lower():
                return None
            raise

    def cancel(self, client_order_id):
        o = self.order(client_order_id)
        if o and o.status not in TERMINAL:
            self._tc.cancel_order_by_id(o.broker_id)

    def latest_price(self, asset):
        from alpaca.data.requests import CryptoLatestTradeRequest
        if not is_crypto(asset):
            raise ValueError("latest_price is only used for crypto")
        sym = _order_symbol(asset)
        return float(self._cd.get_crypto_latest_trade(CryptoLatestTradeRequest(symbol_or_symbols=sym))[sym].price)

    def calendar(self, start, end):
        from alpaca.trading.requests import GetCalendarRequest
        tz = ZoneInfo(NY)
        out = []
        for c in self._tc.get_calendar(GetCalendarRequest(start=start, end=end)):
            o, cl = c.open, c.close
            o = o.replace(tzinfo=tz) if o.tzinfo is None else o.astimezone(tz)
            cl = cl.replace(tzinfo=tz) if cl.tzinfo is None else cl.astimezone(tz)
            out.append(Session(c.date, o, cl))
        return out
