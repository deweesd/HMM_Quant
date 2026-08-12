"""
app/metrics.py
──────────────
Risk statistics for the dashboard's Risk Overview panel.

Pure functions — no Streamlit imports, no side effects — so they can be unit
tested without executing the dashboard script.

Public API
──────────
  compute_risk_metrics(df)       → dict
  compute_sr_ranking(all_data)   → list[dict] sorted by Sharpe descending
  T_STAT_95                      — 1.96 (two-sided 5% critical value)
"""

import numpy  as np
import pandas as pd

from pipeline.download import TICKER_LABELS
from pipeline.timegrid import annualisation_factor

T_STAT_95 = 1.96


def compute_risk_metrics(df: pd.DataFrame) -> dict:
    """
    Compute sigma, annualised Sharpe, t-statistic, and a risk rating.

    Sharpe
    ──────
    per-bar Sharpe x sqrt(bars per year), where bars-per-year is inferred from
    the index rather than assumed to be 8760 — the series is irregular.

    t-statistic
    ───────────
    t = mean(r) / std(r) * sqrt(N), computed on *per-bar* returns.

    Note this is deliberately NOT `annualised_sharpe * sqrt(N)`, which was the
    previous formula and overstated t by sqrt(bars_per_year) — a factor of ~94
    on hourly data, making every asset appear significant.
    """
    sigma_raw = df["Volatility"].iloc[-1] if "Volatility" in df.columns and len(df) else np.nan
    sigma     = float(sigma_raw) if pd.notna(sigma_raw) else float("nan")

    returns = df["Returns"].dropna() if "Returns" in df.columns else pd.Series(dtype=float)
    n       = int(len(returns))
    std     = float(returns.std()) if n > 1 else 0.0

    if n < 2 or std <= 0 or not np.isfinite(std):
        return dict(
            sigma=sigma, sharpe=0.0, t_stat=0.0, sig=False,
            rating="Insufficient Data", rating_cls="neut", n=n,
        )

    per_bar_sharpe = float(returns.mean()) / std
    sharpe = per_bar_sharpe * annualisation_factor(returns.index)
    t_stat = per_bar_sharpe * np.sqrt(n)
    sig    = bool(abs(t_stat) > T_STAT_95)

    if np.isfinite(sigma) and sigma > 8:
        rating, rating_cls = "High Vol Risk", "bear"
    elif sharpe >= 1.5 and np.isfinite(sigma) and sigma <= 4:
        rating, rating_cls = "Low Risk", "bull"
    elif sharpe >= 0.5:
        rating, rating_cls = "Moderate", "neut"
    else:
        rating, rating_cls = "Weak Signal", "neut"

    return dict(
        sigma=sigma, sharpe=float(sharpe), t_stat=float(t_stat),
        sig=sig, rating=rating, rating_cls=rating_cls, n=n,
    )


def compute_sr_ranking(all_data: dict) -> list:
    """Return one dict per ticker, sorted by Sharpe descending."""
    rows = []
    for ticker, result in all_data.items():
        df = result["df"]
        rm = compute_risk_metrics(df)
        rows.append(dict(
            ticker = ticker,
            label  = TICKER_LABELS.get(ticker, ticker),
            sharpe = rm["sharpe"],
            sigma  = rm["sigma"],
            signal = str(df["Signal"].iloc[-1]) if "Signal" in df.columns else "NEUTRAL",
            gated  = bool(df["Vol_Gated"].iloc[-1]) if "Vol_Gated" in df.columns else False,
        ))
    return sorted(rows, key=lambda r: r["sharpe"], reverse=True)
