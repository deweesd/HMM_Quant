"""
quant/paper/live.py
───────────────────
The M3 paper trader: one idempotent `tick(now)`, run every 30 minutes by the
Railway cron service. Each tick works out where it is in the trading calendar
and runs whichever steps are due and not yet done.

For the latest completed session d and the next session n:

  mark:d           (d close + 75 min → n open − 15 min)
                   sync session d's fills · refresh data · mark-to-market equity · reconcile positions ·
                   fill slippage · strategy weights · parity · feasible + frozen shadow ·
                   stop rules · plan for n (funding rule + engine brake + band + gross cap)
  etf_submit:n     (19:05 ET on d → n open − 10 min)   opg market orders, whole shares
  etf_fallback:n   (n open + 15 min → n close − 15 min) unfilled opg → day market order
  crypto_submit:n  (n open + 30 min → n close)          BTC/ETH market orders
  reconcile:n      (n open + 60 min →, after both submit steps)

The strategy is evaluated every session, as in the engine: weekly decisions
are held, while the ES cap, drawdown brake, circuit breaker and 2% band act daily.
"""

import logging
import math
import os
from datetime import date, datetime, time, timedelta
from typing import Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from quant.backtest.engine import band_hold, risk_scale, run_backtest
from quant.paper import rules as R
from quant.paper.broker import TERMINAL, Broker, NotPaperError, Session
from quant.paper.config import (ASSETS, CRYPTO_FEE_EST, CRYPTO_QTY_STEP, MIN_ORDER_NOTIONAL, NY, RULES, SCHEDULE,
                                engine_config, fund_crypto_from_etfs, is_crypto, make_strategy)
from quant.paper.ledger import Ledger
from quant.paper.market import MarketData, session_dates

logger = logging.getLogger(__name__)
TZ = ZoneInfo(NY)
NOT_YET = object()


def _at(d: date, t: time) -> datetime:
    return datetime(d.year, d.month, d.day, t.hour, t.minute, tzinfo=TZ)


def _sgn(side: str) -> int:
    return 1 if side == "buy" else -1


class PaperTrader:
    def __init__(self, broker: Broker, ledger: Ledger, market: MarketData,
                 strategy_factory: Callable = make_strategy, rules=RULES, schedule=SCHEDULE, dry_run: bool = False):
        if not getattr(broker, "is_paper", False):
            raise NotPaperError("PaperTrader only runs against a paper broker")
        self.b, self.L, self.m = broker, ledger, market
        self.dry_run = dry_run                 # compute + log everything, send no orders, no stop rules
        self.strategy_factory, self.rules, self.s = strategy_factory, rules, schedule
        self.now: Optional[datetime] = None

    # ── entry point ──────────────────────────────────────────────────────────
    def tick(self, now: datetime) -> List[str]:
        self.now = now.astimezone(TZ)
        ran: List[str] = []
        if self.L.status == "killed_flat":
            return ran
        sessions = self.b.calendar(self.now.date() - timedelta(days=14), self.now.date() + timedelta(days=14))
        mark_delay = timedelta(minutes=self.s.mark_after_close_min)
        done = [x for x in sessions if x.close + mark_delay <= self.now]
        if not done:
            return ran
        d = done[-1]
        later = [x for x in sessions if x.date > d.date]
        n = later[0] if later else None
        m = timedelta(minutes=1)

        mark_deadline = (n.open - 15 * m) if n else None
        self._run(f"mark:{d.date}", lambda: self._mark(d), ran, deadline=mark_deadline)
        if n is None:
            return ran
        marked = (self.L.step(f"mark:{d.date}") or {}).get("status") == "done"
        if marked and self.now >= _at(d.date, self.s.opg_earliest):
            self._run(f"etf_submit:{n.date}", lambda: self._etf_submit(d, n), ran,
                      deadline=n.open - self.s.opg_latest_before_open_min * m)
        elif self.now >= n.open - self.s.opg_latest_before_open_min * m:
            self._miss(f"etf_submit:{n.date}", n.date)
        if self.now >= n.open + self.s.etf_fallback_after_open_min * m:
            self._run(f"etf_fallback:{n.date}", lambda: self._etf_fallback(d, n), ran, deadline=n.close - 15 * m)
        if self.now >= n.open + self.s.crypto_after_open_min * m:
            self._run(f"crypto_submit:{n.date}", lambda: self._crypto_submit(d, n), ran, deadline=n.close)
        submitted = all(self.L.step_done(f"{k}:{n.date}") for k in ("etf_fallback", "crypto_submit"))
        if submitted and self.now >= n.open + self.s.reconcile_after_open_min * m:
            self._run(f"reconcile:{n.date}", lambda: self._reconcile(n, final=False), ran)
        return ran

    # ── step runner ──────────────────────────────────────────────────────────
    def _run(self, key: str, fn, ran: List[str], deadline: Optional[datetime] = None) -> None:
        if self.L.step_done(key):
            return
        if deadline is not None and self.now > deadline:
            self._miss(key, None)
            return
        try:
            res = fn()
        except Exception as e:                           # noqa: BLE001 — every failure is recorded
            logger.exception("step %s failed", key)
            n = self.L.fail_step(key, f"{type(e).__name__}: {e}")
            if n >= self.rules.step_fail_halt:
                self._halt("step_failed", f"{key} failed {n} times in a row: {type(e).__name__}: {e}")
            return
        if res is NOT_YET:
            return
        self.L.finish_step(key, res if isinstance(res, str) else "done")
        ran.append(key)

    def _miss(self, key: str, session: Optional[date]) -> None:
        if self.L.step_done(key):
            return
        self.L.finish_step(key, "missed")
        self.L.alert("warn", "deviation", f"Step {key} missed its window", session)

    # ── status / alerts ──────────────────────────────────────────────────────
    def _halt(self, code: str, msg: str, session: Optional[date] = None) -> None:
        st = self.L.status
        if st in ("killed", "killed_flat"):
            return
        codes = self.L.get("halt_codes", [])
        if code not in codes:
            self.L.alert("halt", code, msg, session)
            self.L.set("halt_codes", codes + [code])
        if st != "halted":
            self.L.set("status", "halted")
            self._cancel_open_orders()

    def _kill(self, code: str, msg: str, session: Optional[date] = None) -> None:
        if self.L.status in ("killed", "killed_flat"):
            return
        self.L.alert("kill", code, msg + " — M3 paper trading stopped; flattening.", session)
        self.L.set("status", "killed")
        self.L.set("kill_code", code)
        self._cancel_open_orders()

    def resume(self, note: str) -> None:
        if self.L.status != "halted":
            raise RuntimeError(f"Can only resume from halted (status is {self.L.status})")
        self.L.set("status", "active")
        self.L.set("halt_codes", [])
        self.L.alert("info", "resumed", f"Resumed by operator: {note}")

    def _cancel_open_orders(self) -> None:
        o = self.L.orders()
        for cid, stt in zip(o.get("client_order_id", []), o.get("status", [])):
            if stt not in TERMINAL:
                try:
                    self.b.cancel(cid)
                    bo = self.b.order(cid)
                    if bo:
                        self.L.save_order({"client_order_id": cid, **self._order_fields(bo)})   # row exists
                except Exception:                        # noqa: BLE001
                    logger.exception("cancel %s failed", cid)

    def _warn_episodes(self, breaches, session: date) -> None:
        active = {c for lvl, c, _ in breaches if lvl == "warn"}
        for lvl, code, msg in breaches:
            if lvl == "warn" and not self.L.get(f"warn_active:{code}"):
                self.L.alert("warn", code, msg, session)
                self.L.set(f"warn_active:{code}", True)
        for code in ("dd_warn", "te_warn", "gap3m_warn"):
            if code not in active and self.L.get(f"warn_active:{code}"):
                self.L.delete(f"warn_active:{code}")

    # ── orders ───────────────────────────────────────────────────────────────
    @staticmethod
    def _order_fields(o) -> dict:
        return {"status": o.status, "broker_id": o.broker_id, "filled_qty": o.filled_qty,
                "filled_avg_price": o.filled_avg_price, "filled_at": o.filled_at}

    def _record(self, o, session: date) -> None:
        """Save a broker order; adopt it as a full row if the ledger never saw it (crash after submit)."""
        if self.L.order(o.client_order_id):
            self.L.save_order({"client_order_id": o.client_order_id, **self._order_fields(o)})
        else:
            self.L.save_order({"client_order_id": o.client_order_id, "session_date": session, "asset": o.asset,
                               "side": o.side, "qty": o.qty, "tif": o.tif, "submitted_at": self.now,
                               **self._order_fields(o)})

    def _submit(self, cid: str, session: date, asset: str, side: str, qty: float, tif: str):
        if self.dry_run:
            self.L.save_order({"client_order_id": cid, "session_date": session, "asset": asset, "side": side,
                               "qty": float(qty), "tif": tif, "submitted_at": self.now, "status": "dry_run",
                               "filled_qty": 0.0})
            return None
        existing = self.b.order(cid)                     # crashed after submit, before saving?
        o = existing or self.b.submit(cid, asset, side, qty, tif)
        self._record(o, session)
        return o

    def _reconcile(self, s: Session, final: bool):
        orders = self.L.orders(s.date)
        pending = []
        for row in orders.to_dict("records"):
            o = self.b.order(row["client_order_id"])
            if o is None:
                continue
            self.L.save_order({"client_order_id": row["client_order_id"], **self._order_fields(o)})
            if o.status not in TERMINAL:
                pending.append(row["client_order_id"])
            elif o.status in ("rejected", "expired", "canceled") and o.filled_qty < row["qty"] - 1e-9:
                superseded = row["tif"] == "opg" and self.L.order(row["client_order_id"][:-4] + "-day")
                if not superseded and self.L.status == "active":
                    self._halt("order_rejected", f"{row['client_order_id']} {o.status}, filled "
                                                 f"{o.filled_qty:g}/{row['qty']:g}", s.date)
        if pending and not final:
            return NOT_YET
        if pending and self.L.status == "active":
            for cid in pending:
                self.b.cancel(cid)
            self._halt("order_rejected", f"Unfilled at session end: {', '.join(pending)}", s.date)
        return "done"

    # ── mark: the after-close step ───────────────────────────────────────────
    def _mark(self, d: Session):
        self._reconcile(d, final=True)                   # always sync session d's fills before marking
        self.m.refresh()
        panel, cash_rate = self.m.panel()
        close = panel["close"]
        days = list(session_dates(close.index))
        if d.date not in days or pd.isna(close.iloc[days.index(d.date)].get("SPY")):
            if self.now >= _at(d.date + timedelta(days=1), self.s.stale_data_next_day):
                self._halt("data_stale", f"No ETF bar for session {d.date} by 09:00 ET next day", d.date)
                return "missed"
            return NOT_YET
        i_d = days.index(d.date)
        px = close.ffill().iloc[i_d].reindex(list(ASSETS))

        acct = self.b.account()
        pos = self.b.positions()
        unknown = sorted(set(pos) - set(ASSETS))
        if unknown:
            self._halt("recon", f"Account holds assets outside the universe: {unknown}", d.date)
        q = np.array([pos.get(a, 0.0) for a in ASSETS])
        pxv = np.nan_to_num(px.to_numpy())
        mark_eq = acct.cash + float((q * pxv).sum())

        # Reconcile positions against the ledger's expectation (last snapshot + fills since).
        eq_hist = self.L.equity()
        if len(eq_hist):
            import json
            prev = json.loads(eq_hist["positions"].iloc[-1] or "{}")
            since = eq_hist["session_date"].iloc[-1]
            od = self.L.orders()
            exp = {a: prev.get(a, 0.0) for a in ASSETS}
            if len(od):
                f = od[(pd.to_datetime(od["session_date"]).dt.date > since)]
                for r in f.to_dict("records"):
                    exp[r["asset"]] = exp.get(r["asset"], 0.0) + _sgn(r["side"]) * (r["filled_qty"] or 0.0)
            diff = sum(abs(pos.get(a, 0.0) - exp.get(a, 0.0)) * (px.get(a) if pd.notna(px.get(a)) else 0.0)
                       for a in ASSETS)
            if mark_eq > 0 and diff > self.rules.recon_tol * mark_eq:
                self._halt("recon", f"Positions differ from ledger by ${diff:,.0f} "
                                    f"({100*diff/mark_eq:.2f}% of equity)", d.date)

        if self.L.get("start_date") is None:
            if pos:
                self._halt("recon", f"Account is not flat at the start: {pos}", d.date)
                return "missed"
            self.L.set("start_date", d.date.isoformat())
            self.L.set("start_equity", mark_eq)
            self.L.alert("info", "started", f"M3 paper trading started on {d.date} with ${mark_eq:,.2f}", d.date)
        start_date = date.fromisoformat(self.L.get("start_date"))
        start_eq = float(self.L.get("start_equity"))
        gross = float(np.abs(q * pxv).sum() / mark_eq) if mark_eq else 0.0
        self.L.save_equity({"session_date": d.date, "mark_equity": mark_eq, "broker_equity": acct.equity,
                            "cash": acct.cash, "gross": gross,
                            "positions": {a: float(v) for a, v in pos.items() if a in ASSETS}})

        self._fill_costs(d.date)

        # Strategy weights on everything known at d's close (same code path as the backtest).
        W = self.strategy_factory().weights(panel).reindex(columns=list(ASSETS)).fillna(0.0)
        raw = W.iloc[i_d].to_numpy()
        self._parity(W, days, d.date)
        self._shadow(panel, cash_rate, W, days, start_date, start_eq)

        eqdf = self.L.equity()
        marks = pd.Series(eqdf["mark_equity"].to_numpy(), index=eqdf["session_date"])
        shadow = pd.Series(eqdf["shadow_equity"].to_numpy(dtype=float), index=eqdf["session_date"])
        od = self.L.orders()
        total_cost = float(pd.to_numeric(od["cost"], errors="coerce").fillna(0).sum()) if len(od) else 0.0
        breaches = [] if self.dry_run else R.evaluate(marks, shadow, start_eq, total_cost, self.rules)
        self._warn_episodes(breaches, d.date)
        for lvl, code, msg in breaches:
            if lvl == "halt":
                self._halt(code, msg, d.date)
            elif lvl == "kill":
                self._kill(code, msg, d.date)

        self._plan(d.date, raw, fund_crypto_from_etfs(raw), q, px, mark_eq, marks, start_eq)
        if self.L.status == "killed" and all(abs(v) < 1e-9 for v in pos.values()):
            self.L.set("status", "killed_flat")
            self.L.alert("info", "flat", "Book is flat after kill; the service is idle.", d.date)
        return "done"

    def _fill_costs(self, session: date) -> None:
        od = self.L.orders(session)
        if not len(od):
            return
        filled = od[pd.to_numeric(od["filled_qty"], errors="coerce").fillna(0) > 0]
        if not len(filled):
            return
        opens = self.m.expected_opens(session)
        for r in filled.to_dict("records"):
            exp = opens.get(r["asset"])
            if not exp or not r["filled_avg_price"]:
                continue
            s = _sgn(r["side"])
            fee = CRYPTO_FEE_EST * r["filled_qty"] * r["filled_avg_price"] if is_crypto(r["asset"]) else 0.0
            self.L.save_order({"client_order_id": r["client_order_id"], "expected_px": exp,
                               "slippage_bps": s * (r["filled_avg_price"] / exp - 1.0) * 1e4,
                               "cost": s * (r["filled_avg_price"] - exp) * r["filled_qty"] + fee})

    def _parity(self, W: pd.DataFrame, days: list, d: date) -> None:
        t = self.L.targets()
        if not len(t):
            return
        t = t[pd.to_datetime(t["session_date"]).dt.date < d]
        worst, where = 0.0, ""
        for r in t.to_dict("records"):
            sd = r["session_date"] if isinstance(r["session_date"], date) else pd.Timestamp(r["session_date"]).date()
            if sd not in days:
                continue
            now_w = float(W.iloc[days.index(sd)][r["asset"]])
            diff = abs(now_w - r["raw_w"])
            if diff > worst:
                worst, where = diff, f"{r['asset']} on {sd}: stored {r['raw_w']:.6f}, recomputed {now_w:.6f}"
        if worst > self.rules.parity_halt:
            self._halt("parity", f"Target weight mismatch {worst:.4f} — {where}", d)
        elif worst > self.rules.parity_ok:
            self.L.alert("warn", "data_revision", f"Target weight revised by {worst:.2e} — {where}", d)

    def _shadow(self, panel, cash_rate, W, days, start_date: date, start_eq: float) -> None:
        """Two shadows from the paper start: 'feasible' (frozen weights through the funding rule —
        what the stop rules compare against) and 'frozen' (pure M3, reported only)."""
        k = days.index(start_date)
        sub = {f: v.iloc[k:] for f, v in panel.items()}
        cfg = lambda: engine_config(start_eq)
        feas = run_backtest(sub, fund_crypto_from_etfs(W.iloc[k:]), None, cfg(), cash_rate=cash_rate.iloc[k:])
        froz = run_backtest(sub, W.iloc[k:], None, cfg(), cash_rate=cash_rate.iloc[k:])
        self.L.set_shadow(pd.Series(feas.equity.to_numpy(), index=days[k:]),
                          pd.Series(froz.equity.to_numpy(), index=days[k:]))

    def _plan(self, d: date, raw: np.ndarray, funded: np.ndarray, q: np.ndarray, px: pd.Series, mark_eq: float,
              marks: pd.Series, start_eq: float) -> None:
        """raw = frozen M3 weights (stored, parity-checked); funded = after the crypto funding rule (traded)."""
        cfg = engine_config(start_eq)
        status = self.L.status
        pxv = px.to_numpy()
        scale = 1.0
        if status == "killed":
            target = np.zeros_like(raw)
        else:
            i = len(marks)
            peak = max(start_eq, float(marks.max()))
            ref = float(marks.iloc[-1 - cfg.cb_window]) if i > cfg.cb_window else None
            flat_until = int(self.L.get("flat_until", -1))
            scale, flat_until, tripped = risk_scale(cfg, i, float(marks.iloc[-1]), peak, ref, flat_until)
            self.L.set("flat_until", flat_until)
            if tripped:
                self.L.alert("info", "circuit_breaker", f"In-strategy circuit breaker tripped: flat for "
                                                        f"{cfg.cb_cooldown} sessions", d)
            target = funded * scale
            target[np.isnan(pxv)] = 0.0
            g = np.abs(target).sum()
            if g > cfg.max_gross:
                target *= cfg.max_gross / g
        cur = np.where(np.isnan(pxv), 0.0, q * np.nan_to_num(pxv)) / mark_eq if mark_eq else np.zeros_like(q)
        hold = band_hold(target, cur, cfg.rebalance_band)
        trading = status in ("active", "killed")
        rows = []
        for j, a in enumerate(ASSETS):
            delta = None
            if not is_crypto(a):
                if not trading or hold[j] or np.isnan(pxv[j]):
                    delta = 0.0
                elif target[j] == 0:
                    delta = -q[j]
                else:
                    delta = float(math.trunc(target[j] * mark_eq / pxv[j]) - q[j])
            rows.append({"asset": a, "raw_w": float(raw[j]), "risk_scale": float(scale), "target_w": float(target[j]),
                         "current_w": float(cur[j]), "hold": bool(hold[j] or not trading), "planned_delta": delta,
                         "close_px": None if np.isnan(pxv[j]) else float(pxv[j])})
        self.L.save_targets(d, rows)

    # ── execution steps ──────────────────────────────────────────────────────
    def _planned(self, d: date, crypto: bool) -> List[dict]:
        t = self.L.targets(d)
        if not len(t):
            return []
        return [r for r in t.to_dict("records") if is_crypto(r["asset"]) == crypto]

    def _etf_submit(self, d: Session, n: Session):
        if self.L.status not in ("active", "killed"):
            return "skipped"
        for r in self._planned(d.date, crypto=False):
            dq = r["planned_delta"] or 0.0
            if abs(dq) >= 1:
                self._submit(f"m3-{n.date}-{r['asset']}-opg", n.date, r["asset"], "buy" if dq > 0 else "sell",
                             abs(dq), "opg")
        return "done"

    def _etf_fallback(self, d: Session, n: Session):
        if self.dry_run or self.L.status not in ("active", "killed"):
            return "skipped"
        fell = []
        for r in self._planned(d.date, crypto=False):
            dq = r["planned_delta"] or 0.0
            if abs(dq) < 1:
                continue
            cid = f"m3-{n.date}-{r['asset']}-opg"
            o = self.b.order(cid)
            if o and o.status not in TERMINAL:
                self.b.cancel(cid)
                o = self.b.order(cid)
            if o:
                self._record(o, n.date)
            remaining = abs(dq) - (o.filled_qty if o else 0.0)
            if remaining >= 1:
                self._submit(f"m3-{n.date}-{r['asset']}-day", n.date, r["asset"], "buy" if dq > 0 else "sell",
                             math.floor(remaining + 1e-9), "day")
                fell.append(f"{r['asset']} {math.floor(remaining + 1e-9):g}")
        if fell:
            self.L.alert("warn", "deviation", f"Opening-auction orders unfilled; day market orders sent: "
                                              f"{', '.join(fell)}", n.date)
        return "done"

    def _crypto_submit(self, d: Session, n: Session):
        if self.L.status not in ("active", "killed"):
            return "skipped"
        pos = self.b.positions()
        rows = [r for r in self._planned(d.date, crypto=True)              # flat and staying flat: no-op,
                if r["target_w"] != 0 or abs(pos.get(r["asset"], 0.0)) > 0]  # and no price call
        if not rows:
            return "done"
        acct = self.b.account()
        band = engine_config().rebalance_band
        live = []
        for r in rows:
            # The rebalance band is decided HERE, at the trade price, as the engine decides it at the open
            # (crypto's open = 10:00 ET). The plan's close-based `hold` is 18 h stale for crypto.
            price = self.b.latest_price(r["asset"])
            cur = pos.get(r["asset"], 0.0) * price / acct.equity if acct.equity else 0.0
            if r["target_w"] != 0 and abs(r["target_w"] - cur) < band:
                continue
            live.append((r, price, cur))
        bp = acct.non_marginable_buying_power * 0.99
        for r, price, cur in sorted(live, key=lambda x: x[0]["target_w"] - x[2]):     # sells first
            a = r["asset"]
            held = pos.get(a, 0.0)
            tq = 0.0 if r["target_w"] == 0 else r["target_w"] * acct.equity / price
            dq = tq - held
            if r["target_w"] == 0:
                dq = -held
            if dq > 0:
                dq = math.floor(dq / CRYPTO_QTY_STEP) * CRYPTO_QTY_STEP
                if dq * price > bp:
                    capped = max(0.0, math.floor(max(bp, 0.0) / price / CRYPTO_QTY_STEP) * CRYPTO_QTY_STEP)
                    self.L.alert("warn", "deviation", f"{a} buy capped by non-marginable buying power: "
                                                      f"{dq:.6f} → {capped:.6f}", n.date)
                    dq = capped
                bp -= dq * price
            else:
                dq = -min(held, math.ceil(-dq / CRYPTO_QTY_STEP) * CRYPTO_QTY_STEP) if r["target_w"] else -held
                bp += -dq * price
            dq = max(dq, -held)                              # long-only: never sell more than held
            if abs(dq) * price < MIN_ORDER_NOTIONAL:
                continue
            self._submit(f"m3-{n.date}-{a}", n.date, a, "buy" if dq > 0 else "sell", round(abs(dq), 9), "gtc")
        return "done"


def git_sha() -> str:
    return os.environ.get("RAILWAY_GIT_COMMIT_SHA", "")[:40]
