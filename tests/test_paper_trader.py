"""
M3 paper trader: end-to-end on a synthetic panel with a fake broker.

The harness walks real trading-day timestamps (09:31 open fills, 09:46
fallback, 10:01 crypto, 10:31 reconcile, 17:16 mark, 19:06 submit) and fills
orders at the panel's opens, so a correct trader must track the shadow
backtest closely.
"""
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from quant.paper import rules as R
from quant.paper.broker import AlpacaBroker, FakeBroker, NotPaperError, make_sessions
from quant.paper.config import ASSETS, RULES, engine_config, make_strategy
from quant.paper.ledger import Ledger
from quant.paper.live import PaperTrader
from quant.paper.market import session_dates

HIST, LIVE = 420, 45
DRIFT = {"SPY": 6e-4, "EFA": 3e-4, "EEM": 2e-4, "IEF": 1e-4, "TLT": -1e-4, "GLD": 4e-4, "DBC": -2e-4,
         "BTC": 1.5e-3, "ETH": 1e-3}
VOL = {"SPY": .01, "EFA": .011, "EEM": .013, "IEF": .004, "TLT": .008, "GLD": .009, "DBC": .012, "BTC": .035, "ETH": .045}


def _panel(days):
    rng = np.random.default_rng(7)
    idx = pd.DatetimeIndex([pd.Timestamp(d).tz_localize(None) + pd.Timedelta(hours=16) for d in days])
    idx = idx.tz_localize("America/New_York").tz_convert("UTC").rename("timestamp")
    close, open_ = {}, {}
    for a in ASSETS:
        r = rng.normal(DRIFT[a], VOL[a], len(days))
        c = 100 * np.exp(np.cumsum(r))
        gap = rng.normal(0, VOL[a] / 4, len(days))
        o = np.r_[c[0], c[:-1]] * np.exp(gap)
        close[a], open_[a] = c, o
    C, O = pd.DataFrame(close, index=idx), pd.DataFrame(open_, index=idx)
    H, L = np.maximum(C, O) * 1.002, np.minimum(C, O) * 0.998
    return {"open": O, "high": H, "low": L, "close": C, "volume": C * 0 + 1e6}, pd.Series(0.0, index=idx)


class FakeMarket:
    def __init__(self, panel, cash):
        self.full, self.cash = panel, cash
        self.days = list(session_dates(panel["close"].index))
        self.through = None            # last session date whose bar is visible
        self.refreshes = 0

    def refresh(self):
        self.refreshes += 1

    def panel(self):
        k = self.days.index(self.through) + 1
        return {f: v.iloc[:k] for f, v in self.full.items()}, self.cash.iloc[:k]

    def row(self, field, d):
        return self.full[field].iloc[self.days.index(d)]

    def expected_opens(self, d):
        return {a: float(v) for a, v in self.row("open", d).items()}


class Harness:
    def __init__(self, n_live=LIVE, dry_run=False, **bk):
        days = list(pd.bdate_range("2025-06-02", periods=HIST + n_live).date)
        self.days = days
        self.panel, self.cash = _panel(days)
        self.market = FakeMarket(self.panel, self.cash)
        self.sessions = make_sessions(days)
        self.broker = FakeBroker(cash=100_000.0, sessions=self.sessions, **bk)
        eng = sa.create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.ledger = Ledger(engine=eng)
        self.ledger.create_all()
        self.trader = PaperTrader(self.broker, self.ledger, self.market, dry_run=dry_run)
        self.k = HIST - 1                  # index of the first session the trader marks

    def tick(self, t):
        return self.trader.tick(t)

    def start(self):
        """Mark session k (paper start) and submit for k+1."""
        s = self.sessions[self.k]
        self.market.through = s.date
        self.broker.prices = dict(self.market.row("close", s.date))
        self.tick(s.close + timedelta(minutes=76))
        self.tick(datetime(s.date.year, s.date.month, s.date.day, 19, 6, tzinfo=s.close.tzinfo))

    def session(self, fill_opg=True):
        """Run the next full session: open fills → fallback → crypto → reconcile → mark → submit."""
        self.k += 1
        s = self.sessions[self.k]
        opens = dict(self.market.row("open", s.date))
        self.broker.prices = opens
        if fill_opg:
            self.broker.fill_open("opg", opens)
        else:
            self.broker.expire("opg")
        self.tick(s.open + timedelta(minutes=16))
        self.broker.fill_open("day", opens)
        self.tick(s.open + timedelta(minutes=31))
        self.broker.fill_open("gtc", opens)
        self.tick(s.open + timedelta(minutes=61))
        self.market.through = s.date
        self.broker.prices = dict(self.market.row("close", s.date))
        self.tick(s.close + timedelta(minutes=76))
        self.tick(datetime(s.date.year, s.date.month, s.date.day, 19, 6, tzinfo=s.close.tzinfo))
        return s

    def marks(self):
        e = self.ledger.equity()
        return pd.Series(e["mark_equity"].to_numpy(), index=e["session_date"]), \
            pd.Series(e["shadow_equity"].to_numpy(dtype=float), index=e["session_date"])


@pytest.fixture(scope="module")
def run_full():
    h = Harness()
    h.start()
    for _ in range(LIVE - 1):
        h.session()
    return h


# ── end to end ───────────────────────────────────────────────────────────────
def test_tracks_shadow_backtest(run_full):
    h = run_full
    marks, shadow = h.marks()
    assert len(marks) == LIVE
    assert h.ledger.status == "active"
    gap = R.gap(marks, shadow)
    te = (marks.pct_change() - shadow.pct_change()).dropna().std() * np.sqrt(252)
    assert abs(gap) < 0.005, gap
    assert te < 0.01, te
    assert len(h.ledger.orders()) > 0
    assert (h.ledger.alerts()["level"].isin(["halt", "kill"])).sum() == 0


def test_targets_equal_strategy_weights(run_full):
    h = run_full
    W = make_strategy().weights(h.panel).reindex(columns=list(ASSETS)).fillna(0.0)
    t = h.ledger.targets()
    for r in t.sample(40, random_state=0).to_dict("records"):
        sd = pd.Timestamp(r["session_date"]).date()
        assert r["raw_w"] == pytest.approx(W.iloc[h.days.index(sd)][r["asset"]], abs=1e-12)


def test_fill_slippage_recorded_against_opens(run_full):
    o = run_full.ledger.orders()
    filled = o[o["filled_qty"] > 0]
    assert filled["expected_px"].notna().all()
    assert filled["slippage_bps"].abs().max() < 1e-6          # fake fills at the exact open


def test_tick_is_idempotent(run_full):
    h = run_full
    s = h.sessions[h.k]
    n_orders, n_alerts = len(h.ledger.orders()), len(h.ledger.alerts())
    for t in (s.close + timedelta(minutes=76), s.close + timedelta(minutes=200)):
        assert h.tick(t) == []
    assert (len(h.ledger.orders()), len(h.ledger.alerts())) == (n_orders, n_alerts)


# ── causality: the assumption parity checking rests on ──────────────────────
def test_strategy_weights_are_causal():
    days = list(pd.bdate_range("2025-06-02", periods=HIST + 10).date)
    panel, _ = _panel(days)
    full = make_strategy().weights(panel)
    for k in (HIST, HIST + 4, HIST + 9):
        part = make_strategy().weights({f: v.iloc[:k + 1] for f, v in panel.items()})
        assert np.allclose(part.iloc[-1].to_numpy(), full.iloc[k].to_numpy(), atol=1e-12)


# ── halts, kills, deviations ─────────────────────────────────────────────────
def _short_run(n, **bk):
    h = Harness(n_live=n + 8, **bk)
    h.start()
    for _ in range(n):
        h.session()
    return h


def test_unfilled_opg_falls_back_to_day_order():
    h = _short_run(0)                       # first session after start always has opg buys
    s = h.session(fill_opg=False)
    o = h.ledger.orders(s.date)
    opg = o[o["client_order_id"].str.endswith("-opg")]
    day = o[o["client_order_id"].str.endswith("-day")]
    assert len(opg) > 0
    assert set(opg["status"]) == {"expired"}
    assert sorted(day["asset"]) == sorted(opg["asset"])
    assert (day["status"] == "filled").all()
    assert "deviation" in set(h.ledger.alerts()["code"])
    assert h.ledger.status == "active"


def test_rejected_order_halts_and_stops_trading():
    h = _short_run(0, reject={"SPY", "GLD", "EFA", "IEF", "EEM", "TLT", "DBC"})
    h.session()
    assert h.ledger.status == "halted"
    assert "order_rejected" in set(h.ledger.alerts()["code"])
    n = len(h.ledger.orders())
    h.session()
    assert len(h.ledger.orders()) == n                          # no new orders while halted
    h.trader.resume("test")
    assert h.ledger.status == "active"


def test_unknown_position_halts():
    h = _short_run(1)
    h.broker.pos["AAPL"] = 3.0
    h.session()
    assert h.ledger.status == "halted"
    assert "recon" in set(h.ledger.alerts()["code"])


def test_not_flat_at_start_halts():
    h = Harness(n_live=3)
    h.broker.pos["SPY"] = 10.0
    h.start()
    assert h.ledger.status == "halted"
    assert h.ledger.get("start_date") is None


def test_drawdown_kill_flattens_then_idles():
    h = _short_run(2)
    h.broker.cash -= 20_000.0                                   # a 20% hole the strategy did not make
    h.session()
    assert h.ledger.status == "killed"
    assert "dd_kill" in set(h.ledger.alerts()["code"])
    h.session()                                                 # flatten orders fill
    h.session()                                                 # mark sees a flat book
    assert h.ledger.status == "killed_flat"
    assert not h.broker.positions()
    n = len(h.ledger.orders())
    h.session()
    assert len(h.ledger.orders()) == n


def test_stale_data_waits_then_halts():
    h = _short_run(1)
    h.k += 1
    s = h.sessions[h.k]
    h.broker.prices = dict(h.market.row("open", s.date))
    h.broker.fill_open("opg", h.broker.prices)
    # market never exposes session s's bar
    h.tick(s.close + timedelta(minutes=76))
    assert h.ledger.status == "active"
    nxt = s.date + timedelta(days=1)
    h.tick(datetime(nxt.year, nxt.month, nxt.day, 9, 1, tzinfo=s.close.tzinfo))
    assert h.ledger.status == "halted"
    assert "data_stale" in set(h.ledger.alerts()["code"])


def test_parity_mismatch_halts():
    h = _short_run(1)
    t = h.ledger.targets()
    r = t[t["raw_w"] > 0.02].iloc[0].to_dict()
    sd = r.pop("session_date")
    h.ledger.save_targets(sd, [{**r, "raw_w": r["raw_w"] + 0.05}])      # a stored weight the code did not make
    h.session()
    assert h.ledger.status == "halted"
    assert "parity" in set(h.ledger.alerts()["code"])


def test_funding_rule_keeps_crypto_cash_funded():
    from quant.paper.config import fund_crypto_from_etfs
    w = np.array([0.5, 0.3, 0.2, 0.2, 0.2, 0.1, 0.0, 0.05, 0.05])       # ETFs 1.5, crypto 0.10
    f = fund_crypto_from_etfs(w)
    assert f[-2:].tolist() == [0.05, 0.05]
    assert f[:7].sum() == pytest.approx(1 - 0.005 - 0.10)
    assert np.allclose(f[:7] / f[:7].sum(), w[:7] / w[:7].sum())       # sleeve scaled, mix kept
    no_crypto = np.r_[w[:7], 0.0, 0.0]
    assert np.array_equal(fund_crypto_from_etfs(no_crypto), no_crypto)  # levered ETFs alone are fine
    df = pd.DataFrame([w, no_crypto], columns=list(ASSETS))
    assert np.allclose(fund_crypto_from_etfs(df).to_numpy(), [f, no_crypto])


def test_crypto_buy_capped_by_cash_never_becomes_a_sell():
    h = _short_run(1)
    h.broker.cash = -5_000.0                                            # margin loan outstanding
    with h.ledger.engine.begin() as c:                                  # force a crypto buy into the plan
        c.execute(sa.text("UPDATE paper_targets SET target_w = 0.05, hold = 0 WHERE asset = 'BTC' AND "
                          "session_date = (SELECT MAX(session_date) FROM paper_targets)"))
    held = h.broker.pos.get("BTC", 0.0)
    h.session()
    o = h.ledger.orders()
    assert not ((o["asset"] == "BTC") & (o["side"] == "sell")).any() or held > 0
    assert h.broker.pos.get("BTC", 0.0) >= 0.0
    assert any("capped" in m for m in h.ledger.alerts()["message"])


def test_missed_submit_window_is_a_deviation():
    h = Harness(n_live=4)
    h.start()
    h.k += 1
    s = h.sessions[h.k]
    # pretend the 19:06 submit never happened: wipe that step and its orders
    with h.ledger.engine.begin() as c:
        c.execute(sa.text("DELETE FROM paper_orders"))
        c.execute(sa.text("DELETE FROM paper_steps WHERE key LIKE 'etf_submit:%'"))
    opens = dict(h.market.row("open", s.date))
    h.broker.prices = opens
    h.tick(s.open + timedelta(minutes=16))
    codes = set(h.ledger.alerts()["code"])
    assert "deviation" in codes
    assert h.ledger.orders()["client_order_id"].str.endswith("-day").any()


# ── safety ───────────────────────────────────────────────────────────────────
def test_refuses_non_paper_broker():
    b = FakeBroker()
    b.is_paper = False
    with pytest.raises(NotPaperError):
        PaperTrader(b, None, None)


def test_alpaca_refuses_live_key():
    with pytest.raises(NotPaperError):
        AlpacaBroker("AKLIVEKEY123", "secret")
    with pytest.raises(NotPaperError):
        AlpacaBroker("", "secret")


def test_dry_run_sends_nothing_and_never_kills():
    h = Harness(n_live=10, dry_run=True)
    h.start()
    for _ in range(8):
        h.session()
    assert h.broker.orders == {}                                 # nothing reached the broker
    o = h.ledger.orders()
    assert len(o) > 0 and set(o["status"]) == {"dry_run"}
    assert h.ledger.status == "active"
    assert not set(h.ledger.alerts()["level"]) & {"halt", "kill"}
    assert h.ledger.equity()["shadow_equity"].notna().all()


def test_flat_crypto_with_zero_target_needs_no_price():
    """Crypto flat and staying flat is a no-op: no price lookup (pre-2017 replay had no BTC price;
    live, a flaky price call on a no-op must not count toward a step_failed halt)."""
    h = _short_run(2)
    for a in ("BTC", "ETH"):                                   # sell any crypto, then force zero targets
        h.broker.pos.pop(a, None)
    t = h.ledger.targets()
    d = max(pd.to_datetime(t["session_date"]).dt.date)
    rows = [{**r, "target_w": 0.0, "hold": False} if r["asset"] in ("BTC", "ETH") else r
            for r in h.ledger.targets(d).to_dict("records")]
    h.ledger.save_targets(d, [{k: v for k, v in r.items() if k != "session_date"} for r in rows])
    real = h.broker.latest_price
    h.broker.latest_price = lambda a: (_ for _ in ()).throw(AssertionError(f"price asked for {a}")) \
        if a in ("BTC", "ETH") else real(a)
    n = h.sessions[h.k + 1]
    assert h.trader._crypto_submit(h.sessions[h.k], n) == "done"
    assert not h.ledger.orders(n.date)["asset"].isin(["BTC", "ETH"]).any() if len(h.ledger.orders(n.date)) else True


def _crypto_case(target_w, close_w, live_move):
    """Book: cash + BTC only. BTC is `close_w` of equity at the close; at 10:00 it has moved by `live_move`."""
    h = _short_run(2)
    d, n = h.sessions[h.k], h.sessions[h.k + 1]
    px = 50_000.0
    h.broker.pos = {"BTC": close_w * 100_000.0 / px}
    h.broker.cash = 100_000.0 * (1 - close_w)
    rows = []
    for r in h.ledger.targets(d.date).to_dict("records"):
        r = {k: v for k, v in r.items() if k != "session_date"}
        if r["asset"] == "BTC":
            r.update(target_w=target_w, current_w=close_w, hold=abs(target_w - close_w) < 0.02)
        elif r["asset"] == "ETH":
            r.update(target_w=0.0, current_w=0.0, hold=False)
        rows.append(r)
    h.ledger.save_targets(d.date, rows)
    h.broker.prices = {**h.broker.prices, "BTC": px * (1 + live_move)}
    assert h.trader._crypto_submit(d, n) == "done"
    o = h.ledger.orders(n.date)
    return o[o["asset"] == "BTC"] if len(o) else o


def test_crypto_band_decided_at_trade_price_not_stale_close():
    # in band at the close (5.0% vs target 4.0%), out of band after a +30% move by 10:00 → must trade
    o = _crypto_case(target_w=0.04, close_w=0.05, live_move=0.30)
    assert len(o) == 1 and o["side"].iloc[0] == "sell"
    # out of band at the close (6.5% vs 4.0%), back inside after a −30% move by 10:00 → must hold
    o = _crypto_case(target_w=0.04, close_w=0.065, live_move=-0.30)
    assert len(o) == 0
