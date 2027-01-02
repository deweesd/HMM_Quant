"""
quant/backtest/engine.py
────────────────────────
Long/short portfolio backtester (any bar spacing: hourly crypto, daily multi-asset).

Timing (the no-look-ahead contract)
───────────────────────────────────
`weights.loc[t]` is a decision made at the CLOSE of the bar that opens at t,
using only information available by t + 1h. It is executed at the OPEN of the
next bar. The engine applies that one-bar lag itself; strategies must never
shift their own weights.

Accounting per bar i
────────────────────
  1. Mark to the open:   gap P&L  = Σ q · (open_i − close_{i−1})
  2. Trade to target:    q_new    = w · equity_at_open / open_i   (assets with a price)
                         fee      = fee_bps · |Δq| · open_i
                         slippage = slippage_k · σ_i · |Δq| · open_i
                         (σ_i = trailing hourly return std known at the decision)
  3. Hold through bar:   bar P&L  = Σ q_new · (close_i − open_i)
  4. Funding:            funding  = Σ q_new · close_i · rate_i   (longs pay rate > 0)
     Financing (optional): interest on borrowed cash (net long notional above
     equity) at `cash_rate_i` per bar, plus a short-borrow fee on short notional.
  2b. Path-dependent risk (optional): the drawdown brake scales targets by
     the account's drawdown at the previous close; the circuit breaker
     flattens and stays flat for a cooldown after a fast loss.
  5. Liquidation check:  equity at each position's adverse extreme (low for
     longs, high for shorts) vs maintenance margin on gross notional. If
     breached, everything is closed at those prices and trading stops.

  equity_i − equity_{i−1} = gap + bar P&L − fee − slippage − funding − financing  (exactly)

Funding before an asset's first observed print uses `assumed_funding_per_hour`;
the result reports what share of funding cost was assumed.
"""

from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple, Union

import numpy as np
import pandas as pd


@dataclass
class BacktestConfig:
    initial_equity: float = 100_000.0
    fee_bps: Union[float, Dict[str, float]] = 5.0   # taker fee per side; dict = per asset (key "default" as fallback)
    slippage_k: float = 0.1                    # slippage = k × hourly σ × notional
    max_gross: float = 2.0                     # Σ|w| cap (gross leverage)
    maintenance_margin: float = 0.05           # of gross notional
    liquidation_fee_bps: float = 50.0
    assumed_funding_per_hour: float = 0.0001 / 8   # 0.01% per 8h ≈ 11%/yr
    vol_lookback: int = 24                     # bars for σ in the slippage model
    rebalance_band: float = 0.0                # skip trades moving a weight by less than this
    # Drawdown brake: full size above −dd_brake_start; linearly down to
    # dd_brake_floor × size at −dd_brake_full; floor beyond. None = off.
    dd_brake_start: Optional[float] = None
    dd_brake_full: float = 0.30
    dd_brake_floor: float = 0.25
    # Circuit breaker: if equity falls more than cb_loss over cb_window bars,
    # go flat for cb_cooldown bars. None = off.
    cb_loss: Optional[float] = None
    cb_window: int = 24
    cb_cooldown: int = 72
    # Financing (both default off): short-borrow fee per bar on short notional
    # (float or per-asset dict), and a spread over `cash_rate` charged on
    # borrowed cash.
    short_fee_per_bar: Union[float, Dict[str, float]] = 0.0
    borrow_spread_per_bar: float = 0.0


@dataclass
class BacktestResult:
    equity: pd.Series                 # at each bar's close
    weights: pd.DataFrame             # realised weights after trading, at the open
    positions: pd.DataFrame           # units held through each bar
    ledger: pd.DataFrame              # per-bar P&L attribution
    trades: pd.DataFrame              # one row per (bar, asset) with a fill
    liquidated_at: Optional[pd.Timestamp] = None
    assumed_funding_share: float = 0.0
    circuit_breaker_trips: int = 0
    config: BacktestConfig = field(default_factory=BacktestConfig)


def risk_scale(cfg: BacktestConfig, i: int, prev_eq: float, peak: float,
               ref_eq: Optional[float], flat_until: int) -> Tuple[float, int, bool]:
    """
    Position scale for the trade at bar i, from equity known at bar i−1's close.
    Shared by the backtest loop and the live paper trader so both brake identically.

    prev_eq  — equity at bar i−1's close; peak — max equity through i−1 (incl. initial)
    ref_eq   — equity at bar i−1−cb_window, or None while i ≤ cb_window
    Returns (scale, flat_until, circuit_breaker_tripped_now).
    """
    scale = 1.0
    if cfg.dd_brake_start is not None and peak > 0:
        dd = 1.0 - prev_eq / peak
        if dd > cfg.dd_brake_start:
            frac = min(1.0, (dd - cfg.dd_brake_start) / max(cfg.dd_brake_full - cfg.dd_brake_start, 1e-9))
            scale = 1.0 - frac * (1.0 - cfg.dd_brake_floor)
    tripped = False
    if cfg.cb_loss is not None:
        if i > flat_until and ref_eq is not None:
            if ref_eq > 0 and prev_eq / ref_eq - 1.0 < -cfg.cb_loss:
                flat_until = i + cfg.cb_cooldown
                tripped = True
        if i <= flat_until:
            scale = 0.0
    return scale, flat_until, tripped


def band_hold(target: np.ndarray, current_w: np.ndarray, band: float) -> np.ndarray:
    """Assets whose trade the rebalance band skips: |Δw| < band, except exits to exactly flat."""
    return (np.abs(target - current_w) < band) & (target != 0)


def _align(panel: dict, weights: pd.DataFrame):
    cols = list(weights.columns)
    idx = panel["close"].index
    get = lambda k: panel[k].reindex(index=idx, columns=cols)
    return idx, cols, get("open"), get("high"), get("low"), get("close")


def _per_asset(value, cols, default=0.0) -> np.ndarray:
    if isinstance(value, dict):
        fallback = value.get("default", default)
        return np.array([float(value.get(c, fallback)) for c in cols])
    return np.full(len(cols), float(value))


def run_backtest(panel: dict, weights: pd.DataFrame, funding: Optional[pd.DataFrame] = None,
                 config: Optional[BacktestConfig] = None,
                 cash_rate: Optional[pd.Series] = None) -> BacktestResult:
    """
    panel   — {"open","high","low","close"}: wide frames (hourly index × asset).
    weights — target weights by decision time (same index/columns convention).
              NaN = 0. Rows are executed at the following bar's open.
    funding — hourly funding rate per asset (rate per hour); NaN → assumed rate.
    cash_rate — interest rate per bar on borrowed cash (e.g. T-bill / periods
              per year); with borrow_spread_per_bar. None → 0.
    """
    cfg = config or BacktestConfig()
    idx, cols, O, Hh, L, C = _align(panel, weights)
    n, m = len(idx), len(cols)

    w_dec = weights.reindex(index=idx, columns=cols).fillna(0.0).to_numpy()
    o, h, l, c = (x.to_numpy(dtype="float64") for x in (O, Hh, L, C))

    # Last known close for marking through holes; σ from closes known at decision.
    c_mark = C.ffill().to_numpy()
    rets = C.ffill().pct_change(fill_method=None)
    sigma = rets.rolling(cfg.vol_lookback, min_periods=2).std().fillna(0.0).to_numpy()

    if funding is not None:
        f_obs = funding.reindex(index=idx, columns=cols).to_numpy(dtype="float64")
    else:
        f_obs = np.full((n, m), np.nan)
    f_is_obs = ~np.isnan(f_obs)
    f = np.where(f_is_obs, f_obs, cfg.assumed_funding_per_hour)

    fee_rate = _per_asset(cfg.fee_bps, cols, 5.0) / 1e4
    short_fee = _per_asset(cfg.short_fee_per_bar, cols)
    cr = (cash_rate.reindex(idx).ffill().fillna(0.0).to_numpy(dtype="float64")
          if cash_rate is not None else np.zeros(n)) + cfg.borrow_spread_per_bar
    q = np.zeros(m)
    equity = cfg.initial_equity
    prev_mark = np.full(m, np.nan)

    eq_out = np.empty(n)
    w_out = np.zeros((n, m))
    q_out = np.zeros((n, m))
    led = np.zeros((n, 7))           # gap, bar, fee, slippage, funding, risk_scale, financing
    peak = equity
    flat_until = -1
    cb_trips = 0
    trades = []
    funding_assumed = funding_total = 0.0
    liquidated_at = None

    for i in range(n):
        # 1. gap P&L from the previous close to this open (or last mark if no open)
        mark_open = np.where(np.isnan(o[i]), c_mark[i], o[i])
        mark_open = np.where(np.isnan(mark_open), prev_mark, mark_open)
        gap = np.nansum(q * (mark_open - prev_mark)) if i else 0.0
        equity += gap

        # 2. trade to the decision made at the previous bar's close
        fee = slip = 0.0
        if liquidated_at is None and i > 0:
            target = w_dec[i - 1].copy()
            prev_eq = eq_out[i - 1]
            peak = max(peak, prev_eq)
            ref = eq_out[i - 1 - cfg.cb_window] if i > cfg.cb_window else None
            scale, flat_until, tripped = risk_scale(cfg, i, prev_eq, peak, ref, flat_until)
            cb_trips += tripped
            target *= scale
            led[i, 5] = scale
            tradable = ~np.isnan(o[i])
            target[~tradable & np.isnan(c_mark[i])] = 0.0          # never priced yet
            gross = np.abs(target).sum()
            if gross > cfg.max_gross:
                target *= cfg.max_gross / gross
            px = np.where(tradable, o[i], 1.0)
            q_target = np.where(tradable, target * equity / px, q)
            if cfg.rebalance_band > 0 and equity:
                q_target = np.where(band_hold(target, q * px / equity, cfg.rebalance_band), q, q_target)
            dq = q_target - q
            notional = np.abs(dq) * np.where(tradable, o[i], 0.0)
            fee_v = fee_rate * notional
            slip_v = cfg.slippage_k * sigma[i - 1] * notional
            fee, slip = fee_v.sum(), slip_v.sum()
            equity -= fee + slip
            for j in np.nonzero(notional > 0)[0]:
                trades.append((idx[i], cols[j], dq[j], o[i, j], notional[j], fee_v[j], slip_v[j]))
            q = q_target

        # realised weights right after trading, on equity at the open
        if equity:
            w_out[i] = np.where(np.isnan(mark_open), 0.0, q * mark_open) / equity

        # 3. bar P&L, 4. funding
        close_i = np.where(np.isnan(c[i]), mark_open, c[i])
        bar = np.nansum(q * (close_i - mark_open))
        fund_v = q * close_i * f[i]
        fund_v = np.where(np.isnan(fund_v), 0.0, fund_v)
        fund = fund_v.sum()
        held = q != 0
        notional_i = np.where(np.isnan(close_i), 0.0, q * close_i)
        borrowed = max(notional_i[notional_i > 0].sum() - equity, 0.0)  # longs beyond own capital
        fin = borrowed * cr[i] + (np.abs(notional_i[notional_i < 0]) * short_fee[notional_i < 0]).sum()
        fund_total_bar = fund + fin
        funding_total += np.abs(fund_v[held]).sum()
        funding_assumed += np.abs(fund_v[held & ~f_is_obs[i]]).sum()
        equity += bar - fund_total_bar

        # 5. liquidation at the bar's adverse extreme
        if liquidated_at is None and np.any(held):
            adverse = np.where(q > 0, np.where(np.isnan(l[i]), close_i, l[i]),
                               np.where(np.isnan(h[i]), close_i, h[i]))
            worst_equity = equity - np.nansum(q * (close_i - adverse))
            gross_worst = np.nansum(np.abs(q) * adverse)
            if worst_equity <= cfg.maintenance_margin * gross_worst:
                liq_fee = cfg.liquidation_fee_bps / 1e4 * gross_worst
                loss = equity - worst_equity
                bar -= loss
                fee += liq_fee
                # A liquidated account goes to zero, not below: the exchange's
                # insurance fund absorbs any shortfall (cross margin).
                new_equity = max(worst_equity - liq_fee, 0.0)
                bar += new_equity - (worst_equity - liq_fee)    # deficit covered by insurance fund
                equity = new_equity
                for j in np.nonzero(held)[0]:
                    trades.append((idx[i], cols[j], -q[j], adverse[j], abs(q[j]) * adverse[j],
                                   liq_fee * abs(q[j]) * adverse[j] / gross_worst, 0.0))
                q = np.zeros(m)
                close_i = adverse
                liquidated_at = idx[i]

        prev_mark = close_i
        eq_out[i] = equity
        q_out[i] = q
        led[i, :5] = (gap, bar, fee, slip, fund)
        led[i, 6] = fin
        if i == 0:
            led[i, 5] = 1.0             # nothing to scale before the first decision

    ledger = pd.DataFrame(led, index=idx, columns=["gap_pnl", "bar_pnl", "fees", "slippage", "funding", "risk_scale", "financing"])
    ledger["net"] = (ledger["gap_pnl"] + ledger["bar_pnl"] - ledger["fees"] - ledger["slippage"]
                     - ledger["funding"] - ledger["financing"])
    trades_df = pd.DataFrame(trades, columns=["time", "asset", "units", "price", "notional", "fee", "slippage"])

    return BacktestResult(
        equity=pd.Series(eq_out, index=idx, name="equity"),
        weights=pd.DataFrame(np.nan_to_num(w_out), index=idx, columns=cols),
        positions=pd.DataFrame(q_out, index=idx, columns=cols),
        ledger=ledger,
        trades=trades_df,
        liquidated_at=liquidated_at,
        assumed_funding_share=(funding_assumed / funding_total) if funding_total else 0.0,
        circuit_breaker_trips=cb_trips,
        config=cfg,
    )
