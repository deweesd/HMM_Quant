"""
quant/paper/ledger.py
─────────────────────
Paper-trading ledger (SQLAlchemy Core: Postgres on Railway, SQLite in tests).

  state       key/value: status (active|halted|killed|killed_flat), start_date,
              start_equity, flat_until, warn_active:<code>, …
  steps       one row per scheduled step (e.g. mark:2027-01-04): done|missed|failed,
              attempts, last_error — the idempotency and retry record
  targets     per decision session × asset: raw weight, risk scale, target weight,
              current weight, band hold, planned ETF share delta
  orders      every order: client id, session, side, qty, tif, status, fills,
              expected price, slippage, cost
  equity_eod  per session: mark equity, broker equity, cash, gross, feasible and
              frozen shadow equity, positions (JSON)
  alerts      level (info|warn|halt|kill), code, message — read by the local
              alerts watcher only (never by the dashboard)
  runs        one row per tick: start/finish, git sha, steps, error
"""

import json
import os
from datetime import date, datetime, timezone
from typing import Dict, List, Optional

import pandas as pd
import sqlalchemy as sa

meta = sa.MetaData()

state_t = sa.Table("paper_state", meta,
                   sa.Column("key", sa.String(80), primary_key=True),
                   sa.Column("value", sa.Text, nullable=False))

steps_t = sa.Table("paper_steps", meta,
                   sa.Column("key", sa.String(80), primary_key=True),
                   sa.Column("status", sa.String(16), nullable=False),
                   sa.Column("attempts", sa.Integer, nullable=False, default=0),
                   sa.Column("last_error", sa.Text),
                   sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))

targets_t = sa.Table("paper_targets", meta,
                     sa.Column("session_date", sa.Date, primary_key=True),
                     sa.Column("asset", sa.String(12), primary_key=True),
                     sa.Column("raw_w", sa.Float, nullable=False),
                     sa.Column("risk_scale", sa.Float, nullable=False),
                     sa.Column("target_w", sa.Float, nullable=False),
                     sa.Column("current_w", sa.Float, nullable=False),
                     sa.Column("hold", sa.Boolean, nullable=False),
                     sa.Column("planned_delta", sa.Float),
                     sa.Column("close_px", sa.Float))

orders_t = sa.Table("paper_orders", meta,
                    sa.Column("client_order_id", sa.String(64), primary_key=True),
                    sa.Column("session_date", sa.Date, nullable=False, index=True),
                    sa.Column("asset", sa.String(12), nullable=False),
                    sa.Column("side", sa.String(4), nullable=False),
                    sa.Column("qty", sa.Float, nullable=False),
                    sa.Column("tif", sa.String(4), nullable=False),
                    sa.Column("status", sa.String(24), nullable=False),
                    sa.Column("broker_id", sa.String(64)),
                    sa.Column("submitted_at", sa.DateTime(timezone=True)),
                    sa.Column("filled_qty", sa.Float, default=0.0),
                    sa.Column("filled_avg_price", sa.Float),
                    sa.Column("filled_at", sa.DateTime(timezone=True)),
                    sa.Column("expected_px", sa.Float),
                    sa.Column("slippage_bps", sa.Float),
                    sa.Column("cost", sa.Float))

equity_t = sa.Table("paper_equity_eod", meta,
                    sa.Column("session_date", sa.Date, primary_key=True),
                    sa.Column("mark_equity", sa.Float, nullable=False),
                    sa.Column("broker_equity", sa.Float),
                    sa.Column("cash", sa.Float),
                    sa.Column("gross", sa.Float),
                    sa.Column("shadow_equity", sa.Float),          # feasible shadow (stop rules)
                    sa.Column("shadow_frozen", sa.Float),          # pure frozen M3 (reported only)
                    sa.Column("positions", sa.Text))

alerts_t = sa.Table("paper_alerts", meta,
                    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
                    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("level", sa.String(8), nullable=False),
                    sa.Column("code", sa.String(32), nullable=False),
                    sa.Column("message", sa.Text, nullable=False),
                    sa.Column("session_date", sa.Date))

runs_t = sa.Table("paper_runs", meta,
                  sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
                  sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
                  sa.Column("finished_at", sa.DateTime(timezone=True)),
                  sa.Column("git_sha", sa.String(40)),
                  sa.Column("steps", sa.Text),
                  sa.Column("error", sa.Text))

LEVELS = ("info", "warn", "halt", "kill")


def db_url(url: Optional[str] = None) -> str:
    url = url or os.environ.get("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _now():
    return datetime.now(timezone.utc)


class Ledger:
    def __init__(self, url: Optional[str] = None, engine: Optional[sa.Engine] = None):
        self.engine = engine or sa.create_engine(db_url(url), pool_pre_ping=True, future=True)

    def create_all(self):
        meta.create_all(self.engine)

    # ── state ────────────────────────────────────────────────────────────────
    def get(self, key: str, default=None):
        with self.engine.connect() as c:
            v = c.execute(sa.select(state_t.c.value).where(state_t.c.key == key)).scalar()
        return json.loads(v) if v is not None else default

    def set(self, key: str, value) -> None:
        self._upsert(state_t, {"key": key, "value": json.dumps(value)}, ["key"])

    def delete(self, key: str) -> None:
        with self.engine.begin() as c:
            c.execute(sa.delete(state_t).where(state_t.c.key == key))

    @property
    def status(self) -> str:
        return self.get("status", "active")

    # ── generic upsert (portable: select then insert/update) ────────────────
    def _upsert(self, table, row: dict, keys: List[str]) -> None:
        cond = sa.and_(*[table.c[k] == row[k] for k in keys])
        with self.engine.begin() as c:
            if c.execute(sa.select(sa.func.count()).select_from(table).where(cond)).scalar():
                c.execute(sa.update(table).where(cond).values(**{k: v for k, v in row.items() if k not in keys}))
            else:
                c.execute(sa.insert(table).values(**row))

    # ── steps ────────────────────────────────────────────────────────────────
    def step(self, key: str) -> Optional[dict]:
        with self.engine.connect() as c:
            r = c.execute(sa.select(steps_t).where(steps_t.c.key == key)).mappings().first()
        return dict(r) if r else None

    def step_done(self, key: str) -> bool:
        s = self.step(key)
        return bool(s and s["status"] in ("done", "missed"))

    def finish_step(self, key: str, status: str = "done") -> None:
        s = self.step(key) or {"attempts": 0}
        self._upsert(steps_t, {"key": key, "status": status, "attempts": s["attempts"] + 1,
                               "last_error": None, "updated_at": _now()}, ["key"])

    def fail_step(self, key: str, error: str) -> int:
        s = self.step(key) or {"attempts": 0}
        n = s["attempts"] + 1
        self._upsert(steps_t, {"key": key, "status": "failed", "attempts": n, "last_error": error[:4000],
                               "updated_at": _now()}, ["key"])
        return n

    # ── targets ──────────────────────────────────────────────────────────────
    def save_targets(self, session_date: date, rows: List[dict]) -> None:
        for r in rows:
            self._upsert(targets_t, {"session_date": session_date, **r}, ["session_date", "asset"])

    def targets(self, session_date: Optional[date] = None) -> pd.DataFrame:
        q = sa.select(targets_t)
        if session_date is not None:
            q = q.where(targets_t.c.session_date == session_date)
        with self.engine.connect() as c:
            return pd.DataFrame(c.execute(q.order_by(targets_t.c.session_date)).mappings().all())

    # ── orders ───────────────────────────────────────────────────────────────
    def save_order(self, row: dict) -> None:
        self._upsert(orders_t, row, ["client_order_id"])

    def order(self, client_order_id: str) -> Optional[dict]:
        with self.engine.connect() as c:
            r = c.execute(sa.select(orders_t).where(orders_t.c.client_order_id == client_order_id)).mappings().first()
        return dict(r) if r else None

    def orders(self, session_date: Optional[date] = None) -> pd.DataFrame:
        q = sa.select(orders_t)
        if session_date is not None:
            q = q.where(orders_t.c.session_date == session_date)
        with self.engine.connect() as c:
            return pd.DataFrame(c.execute(q.order_by(orders_t.c.session_date)).mappings().all(),
                                columns=[col.name for col in orders_t.columns])

    # ── equity ───────────────────────────────────────────────────────────────
    def save_equity(self, row: dict) -> None:
        if isinstance(row.get("positions"), dict):
            row = {**row, "positions": json.dumps(row["positions"])}
        self._upsert(equity_t, row, ["session_date"])

    def set_shadow(self, feasible: pd.Series, frozen: Optional[pd.Series] = None) -> None:
        with self.engine.begin() as c:
            for d, v in feasible.items():
                vals = {"shadow_equity": float(v)}
                if frozen is not None and d in frozen.index:
                    vals["shadow_frozen"] = float(frozen.loc[d])
                c.execute(sa.update(equity_t).where(equity_t.c.session_date == d).values(**vals))

    def equity(self) -> pd.DataFrame:
        with self.engine.connect() as c:
            df = pd.DataFrame(c.execute(sa.select(equity_t).order_by(equity_t.c.session_date)).mappings().all(),
                              columns=[col.name for col in equity_t.columns])
        return df

    # ── alerts ───────────────────────────────────────────────────────────────
    def alert(self, level: str, code: str, message: str, session_date: Optional[date] = None) -> None:
        assert level in LEVELS, level
        with self.engine.begin() as c:
            c.execute(sa.insert(alerts_t).values(created_at=_now(), level=level, code=code, message=message,
                                                 session_date=session_date))

    def alerts(self, since_id: int = 0) -> pd.DataFrame:
        with self.engine.connect() as c:
            return pd.DataFrame(c.execute(sa.select(alerts_t).where(alerts_t.c.id > since_id)
                                          .order_by(alerts_t.c.id)).mappings().all(),
                                columns=[col.name for col in alerts_t.columns])

    # ── runs ─────────────────────────────────────────────────────────────────
    def start_run(self, git_sha: str = "") -> int:
        with self.engine.begin() as c:
            return c.execute(sa.insert(runs_t).values(started_at=_now(), git_sha=git_sha)).inserted_primary_key[0]

    def finish_run(self, run_id: int, steps: List[str], error: Optional[str] = None) -> None:
        with self.engine.begin() as c:
            c.execute(sa.update(runs_t).where(runs_t.c.id == run_id)
                      .values(finished_at=_now(), steps=json.dumps(steps), error=error))

    def last_run(self) -> Optional[dict]:
        with self.engine.connect() as c:
            r = c.execute(sa.select(runs_t).order_by(runs_t.c.id.desc()).limit(1)).mappings().first()
        return dict(r) if r else None
