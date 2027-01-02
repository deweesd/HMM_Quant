"""
quant/paper/replay.py
─────────────────────
Pre-go-live verification: replay the REAL PaperTrader over dev data (before
2025) against a broker simulator that enforces Alpaca's cash rules, and measure
paper vs the feasible shadow with every stop rule live.

  AlpacaSim   FakeBroker + Alpaca's crypto funding rules:
              crypto buys are checked against non-marginable buying power =
              settled cash − pending crypto buys (rejected above it, as Alpaca does);
              ETF sale proceeds settle after `settle_lag` sessions; ETF buys debit
              cash at once (margin); crypto fee taken from the coin received.
  replay()    walks each session on Alpaca's clock (opg fills at the open,
              fallback, crypto at 10:00 ET, reconcile, mark, evening submit).
              A halt is logged and resumed; a kill is logged and overridden,
              so one run measures the whole window.

Dev data only: holdout discipline forbids touching 2025+. Adds no Deflated
Sharpe trial: nothing here selects or tunes the strategy.

    python -m quant.paper.replay --start 2018-01-02 --settle-lag 1
"""

import argparse
import json
import time as _time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List

import numpy as np
import pandas as pd
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from quant.paper import rules as R
from quant.paper.broker import OPEN, TERMINAL, Account, FakeBroker, make_sessions
from quant.paper.config import ASSETS, CRYPTO_FEE_EST, is_crypto, make_strategy
from quant.paper.ledger import Ledger
from quant.paper.live import PaperTrader
from quant.paper.market import session_dates

DEV_END = "2025-01-01"


@dataclass
class AlpacaSim(FakeBroker):
    settle_lag: int = 1
    k: int = 0                                           # current session index
    unsettled: List[list] = field(default_factory=list)  # [settles_at_k, amount]
    crypto_rejects: int = 0

    def settle(self, k: int) -> None:
        self.k = k
        self.unsettled = [u for u in self.unsettled if u[0] > k]

    def _pending_crypto_buys(self) -> float:
        return sum(o.qty * self.prices.get(o.asset, 0.0) for o in self.orders.values()
                   if is_crypto(o.asset) and o.side == "buy" and o.status in OPEN)

    def non_marginable_bp(self) -> float:
        settled = self.cash - sum(u[1] for u in self.unsettled)
        return max(0.0, settled - self._pending_crypto_buys())

    def account(self) -> Account:
        a = super().account()
        a.non_marginable_buying_power = self.non_marginable_bp()
        return a

    def submit(self, client_order_id, asset, side, qty, tif):
        if is_crypto(asset) and side == "buy" and qty * self.prices[asset] > self.non_marginable_bp() * (1 + 1e-9):
            self.crypto_rejects += 1
            o = super().submit(client_order_id, asset, side, qty, tif)
            self.orders[client_order_id].status = "rejected"
            o.status = "rejected"
            return o
        return super().submit(client_order_id, asset, side, qty, tif)

    def fill(self, client_order_id, price, when=None):
        o = self.orders[client_order_id]
        if o.status in TERMINAL:
            return
        super().fill(client_order_id, price, when)
        if not is_crypto(o.asset) and o.side == "sell" and self.settle_lag > 0:
            self.unsettled.append([self.k + self.settle_lag, o.qty * price])


class ReplayMarket:
    def __init__(self, panel, cash):
        self.full, self.cash = panel, cash
        self.days = list(session_dates(panel["close"].index))
        self.through = None

    def refresh(self):
        pass

    def panel(self):
        k = self.days.index(self.through) + 1
        return {f: v.iloc[:k] for f, v in self.full.items()}, self.cash.iloc[:k]

    def row(self, f, d):
        return self.full[f].iloc[self.days.index(d)]

    def expected_opens(self, d):
        return {a: float(v) for a, v in self.row("open", d).items() if pd.notna(v)}


class _Precomputed:
    """Strategy stub returning full-sample weights truncated to the panel. Valid because M3's
    weights are causal (tests/test_paper_trader.py::test_strategy_weights_are_causal)."""
    def __init__(self, W):
        self.W = W

    def weights(self, panel):
        return self.W.iloc[:len(panel["close"])]


def replay(start: str = "2018-01-02", end: str = DEV_END, settle_lag: int = 1, equity: float = 100_000.0,
           fee_rate_crypto: float = CRYPTO_FEE_EST, verbose: bool = True) -> dict:
    from quant.multiasset.data import load_daily_panel
    if pd.Timestamp(end) > pd.Timestamp(DEV_END):
        raise ValueError("replay is dev-only: end must be ≤ 2025-01-01")
    panel, cash = load_daily_panel(end=end)
    W = make_strategy().weights(panel).reindex(columns=list(ASSETS)).fillna(0.0)
    mkt = ReplayMarket(panel, cash)
    days = mkt.days
    k0 = next(i for i, d in enumerate(days) if d >= pd.Timestamp(start).date())
    sessions = make_sessions(days)
    bk = AlpacaSim(cash=equity, sessions=sessions, settle_lag=settle_lag, fee_rate_crypto=fee_rate_crypto)
    eng = sa.create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    L = Ledger(engine=eng)
    L.create_all()
    tr = PaperTrader(bk, L, mkt, strategy_factory=lambda: _Precomputed(W))
    events: List[dict] = []

    def tick(t):
        tr.tick(t)
        st = L.status
        if st == "halted":
            events.append({"t": str(t), "type": "halt", "codes": L.get("halt_codes", [])})
            tr.resume("replay: auto-resume")
        elif st in ("killed", "killed_flat"):
            events.append({"t": str(t), "type": "kill", "code": L.get("kill_code")})
            L.set("status", "active")
            L.delete("kill_code")

    def close_ticks(s):
        mkt.through = s.date
        bk.prices = {a: float(v) for a, v in mkt.row("close", s.date).items() if pd.notna(v)}
        tick(s.close + timedelta(minutes=76))
        tick(datetime(s.date.year, s.date.month, s.date.day, 19, 6, tzinfo=s.close.tzinfo))

    t0 = _time.time()
    bk.settle(k0)
    close_ticks(sessions[k0])
    for k in range(k0 + 1, len(sessions)):
        s = sessions[k]
        bk.settle(k)
        opens = {a: float(v) for a, v in mkt.row("open", s.date).items() if pd.notna(v)}
        bk.prices = dict(opens)
        bk.fill_open("opg", opens)
        tick(s.open + timedelta(minutes=16))
        bk.fill_open("day", opens)
        tick(s.open + timedelta(minutes=31))
        bk.fill_open("gtc", opens)
        tick(s.open + timedelta(minutes=61))
        close_ticks(s)
        if verbose and (k - k0) % 250 == 0:
            print(f"  {s.date}  {k - k0} sessions  {(_time.time() - t0):.0f}s", flush=True)

    e = L.equity()
    idx = pd.Index(e["session_date"])
    marks = pd.Series(e["mark_equity"].to_numpy(float), index=idx)
    feas = pd.Series(e["shadow_equity"].to_numpy(float), index=idx)
    froz = pd.Series(e["shadow_frozen"].to_numpy(float), index=idx)
    al = L.alerts()
    dev = al[al["code"] == "deviation"]
    capped = dev[dev["message"].str.contains("capped", na=False)]

    def te(a, b, w=None):
        d = (a.pct_change() - b.pct_change()).dropna()
        if w:
            return float(d.rolling(w).std().max() * np.sqrt(252))
        return float(d.std() * np.sqrt(252))

    def worst_gap(a, b, w):
        g = np.log(a / b)
        return float((g - g.shift(w)).min())

    yrs = len(marks) / 252
    out = {
        "start": str(idx[0]), "end": str(idx[-1]), "sessions": len(marks), "settle_lag": settle_lag,
        "paper_cagr": float((marks.iloc[-1] / marks.iloc[0]) ** (1 / yrs) - 1),
        "feasible_cagr": float((feas.iloc[-1] / feas.iloc[0]) ** (1 / yrs) - 1),
        "frozen_cagr": float((froz.iloc[-1] / froz.iloc[0]) ** (1 / yrs) - 1),
        "paper_max_dd": float((marks / marks.cummax() - 1).min()),
        "te_vs_feasible": te(marks, feas), "te63_max_vs_feasible": te(marks, feas, 63),
        "gap_total_vs_feasible": float(np.log(marks.iloc[-1] / feas.iloc[-1])),
        "worst_gap_252": worst_gap(marks, feas, 252), "worst_gap_63": worst_gap(marks, feas, 63),
        "te_vs_frozen": te(marks, froz), "worst_gap_252_vs_frozen": worst_gap(marks, froz, 252),
        "crypto_caps": int(len(capped)), "crypto_rejects": bk.crypto_rejects,
        "min_cash_frac": float((e["cash"] / e["mark_equity"]).min()),
        "max_gross": float(e["gross"].max()),
        "halts": [x for x in events if x["type"] == "halt"], "kills": [x for x in events if x["type"] == "kill"],
        "alerts": al.groupby(["level", "code"]).size().to_dict() if len(al) else {},
        "seconds": round(_time.time() - t0),
    }
    out["alerts"] = {f"{a}/{b}": int(n) for (a, b), n in out["alerts"].items()}
    out["_ledger"] = L
    out["_series"] = pd.DataFrame({"paper": marks, "feasible": feas, "frozen": froz})
    return out


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--start", default="2018-01-02")
    p.add_argument("--end", default=DEV_END)
    p.add_argument("--settle-lag", type=int, default=1)
    p.add_argument("--out", default=None, help="write series CSV + summary JSON with this prefix")
    a = p.parse_args(argv)
    r = replay(a.start, a.end, a.settle_lag)
    s = r.pop("_series")
    r.pop("_ledger")
    print(json.dumps(r, indent=2, default=str))
    if a.out:
        s.to_csv(a.out + ".csv")
        with open(a.out + ".json", "w") as f:
            json.dump(r, f, indent=2, default=str)


if __name__ == "__main__":
    main()
