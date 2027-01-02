# M3 paper trading: operations runbook

Rules and thresholds: [PAPER_TRADING_RULES.md](PAPER_TRADING_RULES.md), pre-registered with amendment 1.
Code: `quant/paper/`, with the dashboard tab in `app/paper_tab.py` and the alerts watcher in `tools/alerts_watch/`.

## How it runs
A Railway **cron service** (`m3-paper`) runs `python -m quant.paper.run tick` every 30 minutes, from
branch `phase0/foundation`. Each tick is idempotent: it works out where it is in the Alpaca trading
calendar and runs only the steps that are due and not yet done.

| Step | When (ET) | What |
|---|---|---|
| mark | close + 75 min (17:15) | Refresh data, mark to market, reconcile, fill slippage, parity check, shadows, stop rules, plan |
| etf_submit | 19:05 → 09:20 | `opg` market orders, whole shares |
| etf_fallback | 09:45 → 15:45 | Unfilled `opg` → `day` market order (logged as a deviation) |
| crypto_submit | 10:00 → close | BTC/ETH market orders, cash-funded |
| reconcile | 10:30 → | Order status and fills |

The ledger is in Railway Postgres. The parquet data store is on a volume mounted at `/data` on the cron service.

## One-time setup
1. **Alpaca paper account.** Reset it to **$100,000** (Paper account → Reset). Keep margin on, which is the
   default, and make sure crypto trading is enabled. Create paper API keys; they start with `PK`. The
   service refuses any other key.
2. **Railway Postgres.** Add PostgreSQL to the project. Under Postgres → Settings → Networking, enable
   **TCP Proxy** (public access). Your local admin commands and the alerts watcher need it; the services
   use the private network.
3. **Railway cron service.** New service → GitHub repo `deweesd/forecast_tool` → branch `phase0/foundation`.
   - Settings → Config-as-code → path: `railway.paper.json`. This gives the start command, the
     `*/30 * * * *` cron and no restarts.
   - Add a **volume** mounted at `/data`.
   - Variables:
     ```
     ALPACA_API_KEY_ID      = PK…
     ALPACA_API_SECRET_KEY  = …
     DATABASE_URL           = ${{Postgres.DATABASE_URL}}
     QUANT_DATA_DIR         = /data/quant
     PAPER_DRY_RUN          = 1
     ```
   - The first tick backfills the data store (BTC/ETH hourly since 2017 takes a few minutes).
4. **Database roles, from your machine.** Put the Postgres *public* URL (`DATABASE_PUBLIC_URL` in Railway)
   in your shell only, never in a file:
   ```powershell
   $env:DATABASE_URL = "<DATABASE_PUBLIC_URL>"
   C:\Users\maxde\venvs\forecast_tool\Scripts\python -m quant.paper.run db-init          # dashboard role
   C:\Users\maxde\venvs\forecast_tool\Scripts\python -m quant.paper.run add-device desktop
   C:\Users\maxde\venvs\forecast_tool\Scripts\python -m quant.paper.run add-device laptop  # one per device
   Remove-Item Env:DATABASE_URL
   ```
   Each command prints a password once. Replace `<PUBLIC_HOST>:<PUBLIC_PORT>` in the printed DSN with the
   TCP proxy host and port.
5. **Smoke test (places nothing):**
   ```powershell
   $env:ALPACA_API_KEY_ID="PK…"; $env:ALPACA_API_SECRET_KEY="…"; $env:DATABASE_URL="<public URL>"
   C:\Users\maxde\venvs\forecast_tool\Scripts\python -m quant.paper.run smoke
   ```
6. **Alerts watcher, on each of your devices:**
   `powershell -ExecutionPolicy Bypass -File tools\alerts_watch\install.ps1` and paste that device's DSN.

## Dry run, then go live
- **Dry-run week** (`PAPER_DRY_RUN=1`): every step runs, and orders are logged as `dry_run` but never sent.
  Stop rules are skipped, because a flat book drifts from the shadow by design. The parity and data checks
  still halt. Check `status`, the alerts and the planned orders each day.
- **Go live:**
  ```powershell
  $env:DATABASE_URL = "<public URL>"
  C:\Users\maxde\venvs\forecast_tool\Scripts\python -m quant.paper.run reset --confirm   # refused if real orders exist
  ```
  Then set `PAPER_DRY_RUN=0` on the cron service. The next mark starts paper trading at the Alpaca
  account's equity.

## Dashboard tab (goes live only when merged to `main`)
`https://btgtraders.com/?tab=paper`. It has no nav link and needs a password. On the **web** service, set:
```
PAPER_TAB_PASSWORD_HASH = scrypt$…          (from python -m app.auth new-password)
PAPER_DB_URL            = postgresql://dash_reader:<pw>@postgres.railway.internal:5432/railway
```
The dashboard role reads equity, targets and orders only. It cannot see alerts, halt reasons or run logs.
To rotate the password, delete the password file, run `new-password` again and update the variable.

## When something fires
| Level | What the service did | What you do |
|---|---|---|
| warn | Nothing; trading continues | Read it. `deviation` = fallback order, cap or missed window |
| halt | Stopped new orders, cancelled open ones | Investigate (`status`, logs). If it is explained and fixed: `python -m quant.paper.run resume --note "why"` |
| kill | Flattening the book, then idle (`killed_flat`) | Write up the result. M3 paper trading is over; anything new is a new pre-registered strategy |

## Useful commands
```
python -m quant.paper.run status
python -m quant.paper.run resume --note "…"
python -m quant.paper.run revoke-device laptop
python tools\alerts_watch\watch.py list          (from %LOCALAPPDATA%\forecast_tool_alerts)
```
