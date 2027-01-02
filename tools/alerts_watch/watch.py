"""
tools/alerts_watch/watch.py — private, local-only M3 paper-trading alerts.

Runs on YOUR machines only. Reads the `paper_alerts` table with a per-device
read-only Postgres login (created by `python -m quant.paper.run add-device NAME`)
and shows each new alert as a Windows notification. Alerts never go to a third
party or appear on the shared dashboard.

    python watch.py setup          # paste this device's DSN once; stored in Windows Credential Manager
    python watch.py poll           # fetch new alerts, notify, log (Task Scheduler runs this every 15 min)
    python watch.py list [-n 20]   # print recent alerts
    python watch.py test           # show a test notification
    python watch.py forget         # delete the stored DSN from Credential Manager

State and a local log live in %LOCALAPPDATA%\\forecast_tool_alerts\\.
"""

import argparse
import getpass
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SERVICE, USER = "forecast_tool_alerts", "dsn"
HOME = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "forecast_tool_alerts"
STATE, LOG = HOME / "last_id.txt", HOME / "alerts.log"
ICON = {"info": "i", "warn": "!", "halt": "HALT", "kill": "KILL"}

_TOAST_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$t = [System.Security.SecurityElement]::Escape($env:FT_TITLE)
$b = [System.Security.SecurityElement]::Escape($env:FT_BODY)
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>")
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def format_alert(row) -> tuple:
    """row = (id, created_at, level, code, message, session_date) → (title, body)."""
    _id, created, level, code, message, session = row
    title = f"M3 paper [{ICON.get(level, level)}] {code}"
    when = created.strftime("%Y-%m-%d %H:%M UTC") if hasattr(created, "strftime") else str(created)
    body = f"{message}\n{when}" + (f" · session {session}" if session else "")
    return title, body


def read_last_id() -> int:
    try:
        return int(STATE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return -1


def write_last_id(i: int) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    STATE.write_text(str(i))


def notify(title: str, body: str) -> None:
    env = {**os.environ, "FT_TITLE": title, "FT_BODY": body}
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _TOAST_PS], env=env,
                       check=True, capture_output=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:                                   # noqa: BLE001 — the log still has it
        _log(f"(notification failed: {e})")


def _log(line: str) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {line}\n")


def _dsn() -> str:
    import keyring
    dsn = keyring.get_password(SERVICE, USER)
    if not dsn:
        raise SystemExit("No DSN stored. Run: python watch.py setup")
    return dsn


def _fetch(since: int, limit: int = 200):
    import psycopg
    with psycopg.connect(_dsn(), connect_timeout=10) as conn, conn.cursor() as cur:
        if since < 0:
            cur.execute("SELECT id, created_at, level, code, message, session_date FROM paper_alerts "
                        "ORDER BY id DESC LIMIT 5")
            return list(reversed(cur.fetchall()))
        cur.execute("SELECT id, created_at, level, code, message, session_date FROM paper_alerts "
                    "WHERE id > %s ORDER BY id LIMIT %s", (since, limit))
        return cur.fetchall()


def cmd_setup(_a):
    import keyring
    print("Paste this device's read-only DSN (from `python -m quant.paper.run add-device NAME`).")
    print("It looks like postgresql://alerts_NAME:...@HOST:PORT/railway?sslmode=require  (input is hidden)")
    dsn = getpass.getpass("DSN: ").strip()
    if not dsn.startswith("postgresql://") or "sslmode=require" not in dsn:
        raise SystemExit("Refusing: DSN must start with postgresql:// and include sslmode=require")
    keyring.set_password(SERVICE, USER, dsn)
    print("Stored in Windows Credential Manager. Testing the connection…")
    rows = _fetch(-1)
    print(f"OK — {len(rows)} recent alert(s) visible.")


def cmd_poll(_a):
    last = read_last_id()
    try:
        rows = _fetch(last)
    except Exception as e:                                   # noqa: BLE001
        _log(f"poll failed: {type(e).__name__}: {e}")
        return 1
    for r in rows:
        title, body = format_alert(r)
        _log(f"{title} — {body.splitlines()[0]}")
        if last >= 0 or r is rows[-1]:                       # first run: one toast for the latest only
            notify(title, body)
    if rows:
        write_last_id(max(r[0] for r in rows))
    elif last < 0:
        write_last_id(0)
    return 0


def cmd_list(a):
    import psycopg
    with psycopg.connect(_dsn(), connect_timeout=10) as conn, conn.cursor() as cur:
        cur.execute("SELECT id, created_at, level, code, message, session_date FROM paper_alerts "
                    "ORDER BY id DESC LIMIT %s", (a.n,))
        for r in reversed(cur.fetchall()):
            t, b = format_alert(r)
            print(f"#{r[0]:<5} {t}\n       {b.replace(chr(10), chr(10) + '       ')}")
    return 0


def cmd_test(_a):
    notify("M3 paper [i] test", "Local alerts are working on this device.")
    return 0


def cmd_forget(_a):
    import keyring
    try:
        keyring.delete_password(SERVICE, USER)
        print("Deleted the stored DSN.")
    except Exception:                                        # noqa: BLE001
        print("Nothing stored.")
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("setup", cmd_setup), ("poll", cmd_poll), ("test", cmd_test), ("forget", cmd_forget)):
        sub.add_parser(name).set_defaults(fn=fn)
    ls = sub.add_parser("list")
    ls.add_argument("-n", type=int, default=20)
    ls.set_defaults(fn=cmd_list)
    a = p.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
