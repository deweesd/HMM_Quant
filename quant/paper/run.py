"""
quant/paper/run.py
──────────────────
    python -m quant.paper.run tick              # the cron entry point (every 30 min)
    python -m quant.paper.run smoke             # check Alpaca paper + DB, place nothing
    python -m quant.paper.run status            # state, last run, recent equity and alerts
    python -m quant.paper.run resume --note "…" # clear a HALT after checking it by hand
    python -m quant.paper.run bootstrap-data    # one-off full data backfill into QUANT_DATA_DIR
    python -m quant.paper.run reset --confirm   # wipe the ledger after the dry run (refused if real orders exist)

  Database roles (run with the Postgres admin URL in DATABASE_URL):
    python -m quant.paper.run db-init           # tables + the dashboard's read-only role
    python -m quant.paper.run add-device NAME   # a read-only login for ONE device's alerts watcher
    python -m quant.paper.run revoke-device NAME

Environment: ALPACA_API_KEY_ID, ALPACA_API_SECRET_KEY (paper keys, "PK…"),
DATABASE_URL, QUANT_DATA_DIR, PAPER_DRY_RUN=1 for the dry-run week.
"""

import argparse
import logging
import re
import secrets
import sys
from datetime import datetime, timezone

logger = logging.getLogger("quant.paper")

# The dashboard role sees only what it charts: no state (halt/kill reasons), steps, runs or alerts.
READ_TABLES = ("paper_targets", "paper_orders", "paper_equity_eod")
ALERTS_TABLE = "paper_alerts"
DASH_ROLE = "dash_reader"


def _trader():
    from quant.paper.broker import AlpacaBroker
    from quant.paper.ledger import Ledger
    from quant.paper.live import PaperTrader
    from quant.paper.market import StoreMarketData
    import os
    led = Ledger()
    led.create_all()
    dry = os.environ.get("PAPER_DRY_RUN", "0").strip().lower() in ("1", "true", "yes")
    return PaperTrader(AlpacaBroker.from_env(), led, StoreMarketData(), dry_run=dry), led


def cmd_tick(_args) -> int:
    from quant.paper.live import git_sha
    trader, led = _trader()
    run_id = led.start_run(git_sha())
    try:
        ran = trader.tick(datetime.now(timezone.utc))
    except Exception as e:                                   # noqa: BLE001
        logger.exception("tick failed")
        led.finish_run(run_id, [], f"{type(e).__name__}: {e}")
        led.alert("warn", "tick_failed", f"{type(e).__name__}: {e}")
        return 1
    led.finish_run(run_id, ran)
    logger.info("tick done: %s (status %s)", ran or "nothing due", led.status)
    return 0


def cmd_smoke(_args) -> int:
    from datetime import date, timedelta
    from quant.paper.broker import AlpacaBroker
    from quant.paper.ledger import Ledger
    b = AlpacaBroker.from_env()
    a = b.account()
    print(f"Alpaca PAPER ok: equity ${a.equity:,.2f}, cash ${a.cash:,.2f}, buying power ${a.buying_power:,.2f}, "
          f"non-marginable ${a.non_marginable_buying_power:,.2f}, blocked={a.blocked}")
    print(f"Positions: {b.positions() or 'none'}")
    for s in b.calendar(date.today(), date.today() + timedelta(days=7))[:3]:
        print(f"Session {s.date}: {s.open:%H:%M}–{s.close:%H:%M} ET")
    print(f"BTC latest ${b.latest_price('BTC'):,.2f}")
    led = Ledger()
    led.create_all()
    print(f"Ledger ok: status={led.status}, start={led.get('start_date')}")
    return 0


def cmd_status(_args) -> int:
    from quant.paper.ledger import Ledger
    led = Ledger()
    print(f"status: {led.status}   start: {led.get('start_date')}   start equity: {led.get('start_equity')}")
    print(f"halt codes: {led.get('halt_codes', [])}   kill: {led.get('kill_code')}")
    print(f"last run: {led.last_run()}")
    e = led.equity()
    if len(e):
        print(e.tail(10)[["session_date", "mark_equity", "shadow_equity", "shadow_frozen", "gross"]].to_string(index=False))
    a = led.alerts()
    if len(a):
        print(a.tail(10)[["created_at", "level", "code", "message"]].to_string(index=False))
    return 0


def cmd_resume(args) -> int:
    trader, _ = _trader()
    trader.resume(args.note)
    print("resumed")
    return 0


def cmd_reset(args) -> int:
    from quant.paper.ledger import Ledger, meta
    led = Ledger()
    led.create_all()
    o = led.orders()
    real = o[o["status"] != "dry_run"] if len(o) else o
    if len(real):
        raise SystemExit(f"Refusing: {len(real)} real (non-dry-run) orders exist. The live ledger is never wiped.")
    if not args.confirm:
        raise SystemExit("Add --confirm to wipe the dry-run ledger.")
    with led.engine.begin() as c:
        for t in reversed(meta.sorted_tables):
            c.execute(t.delete())
    print("Ledger wiped. Set PAPER_DRY_RUN=0; the next mark starts paper trading.")
    return 0


def cmd_bootstrap(_args) -> int:
    from quant.paper.market import StoreMarketData
    m = StoreMarketData()
    m.refresh()
    panel, _ = m.panel()
    print(f"panel: {panel['close'].index[0]} → {panel['close'].index[-1]}, {panel['close'].shape}")
    return 0


# ── roles ────────────────────────────────────────────────────────────────────
def _pg():
    import psycopg
    from quant.paper.ledger import db_url
    url = db_url().replace("postgresql+psycopg://", "postgresql://")
    return psycopg.connect(url, autocommit=True)


def _role_name(name: str) -> str:
    if not re.fullmatch(r"[a-z0-9_]{1,24}", name):
        raise SystemExit("device name: lowercase letters, digits, underscore; up to 24 chars")
    return f"alerts_{name}"


def _create_role(cur, role: str, tables) -> str:
    from psycopg import sql
    pw = secrets.token_urlsafe(32)
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    verb = "ALTER" if cur.fetchone() else "CREATE"
    cur.execute(sql.SQL(verb + " ROLE {} LOGIN PASSWORD {} CONNECTION LIMIT 3").format(
        sql.Identifier(role), sql.Literal(pw)))
    cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
        sql.Identifier(cur.connection.info.dbname), sql.Identifier(role)))
    cur.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
    for t in tables:
        cur.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(sql.Identifier(t), sql.Identifier(role)))
    cur.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(sql.Identifier(role)))
    return pw


def _print_dsn(role: str, pw: str, conn) -> None:
    i = conn.info
    print(f"\n  role:     {role}\n  password: {pw}\n"
          f"  DSN:      postgresql://{role}:{pw}@<PUBLIC_HOST>:<PUBLIC_PORT>/{i.dbname}?sslmode=require\n"
          "  Shown once. Store it in a password manager; it cannot be recovered (re-run to rotate).\n")


def cmd_db_init(_args) -> int:
    from quant.paper.ledger import Ledger
    Ledger().create_all()
    with _pg() as conn, conn.cursor() as cur:
        pw = _create_role(cur, DASH_ROLE, READ_TABLES)          # never alerts, state or runs
        print("Tables ready. Dashboard read-only role (equity, targets, orders only; never alerts or halt reasons):")
        _print_dsn(DASH_ROLE, pw, conn)
        print("  For the web service use the PRIVATE host (postgres.railway.internal:5432) as PAPER_DB_URL.")
    return 0


def cmd_add_device(args) -> int:
    role = _role_name(args.name)
    with _pg() as conn, conn.cursor() as cur:
        pw = _create_role(cur, role, (ALERTS_TABLE,))
        print(f"Read-only alerts login for device '{args.name}' (sees paper_alerts only):")
        _print_dsn(role, pw, conn)
    return 0


def cmd_revoke_device(args) -> int:
    from psycopg import sql
    role = _role_name(args.name)
    with _pg() as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("REVOKE ALL ON {} FROM {}").format(sql.Identifier(ALERTS_TABLE), sql.Identifier(role)))
        cur.execute(sql.SQL("REVOKE ALL ON SCHEMA public FROM {}").format(sql.Identifier(role)))
        cur.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
            sql.Identifier(conn.info.dbname), sql.Identifier(role)))
        cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
    print(f"revoked {role}")
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):              # Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("tick", cmd_tick), ("smoke", cmd_smoke), ("status", cmd_status),
                     ("bootstrap-data", cmd_bootstrap), ("db-init", cmd_db_init)):
        sub.add_parser(name).set_defaults(fn=fn)
    z = sub.add_parser("reset")
    z.add_argument("--confirm", action="store_true")
    z.set_defaults(fn=cmd_reset)
    r = sub.add_parser("resume")
    r.add_argument("--note", required=True)
    r.set_defaults(fn=cmd_resume)
    for name, fn in (("add-device", cmd_add_device), ("revoke-device", cmd_revoke_device)):
        a = sub.add_parser(name)
        a.add_argument("name")
        a.set_defaults(fn=fn)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
