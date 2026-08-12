"""
pipeline/indicators.py
──────────────────────
Technical indicators for the 10-confirmation signal.

Bar-count vs. wall-clock
────────────────────────
yfinance serves an irregular hourly series (~12 bars/day for crypto, with 2-8
hour gaps), so "24 bars" is NOT "24 hours". Indicators whose definition is
stated in *time* — Momentum and Volatility — are computed against wall-clock
windows via pipeline.timegrid. The classical TA indicators (EMA, RSI, MACD,
ADX, Vol_SMA20) remain bar-based, which is how they are conventionally defined;
their effective horizon stretches with the gaps and that is documented in
docs/STRATEGY.md rather than corrected here.

Public API
──────────
  add_indicators(df) → pd.DataFrame
  compute_adx(df, period) → pd.Series
  MOMENTUM_HOURS   — 24.0  (lookback for the Momentum confirmation)
  VOLATILITY_HOURS — 24.0  (window for realised Volatility)
"""

import numpy  as np
import pandas as pd

from pipeline.timegrid import lookback_values

MOMENTUM_HOURS   = 24.0
VOLATILITY_HOURS = 24.0


def compute_adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """
    Wilder-smoothed Average Directional Index (ADX).
    Uses alpha = 1/period (Wilder smoothing).
    """
    high  = df["High"]
    low   = df["Low"]
    close = df["Close"]
    alpha = 1.0 / period

    tr = pd.concat(
        [high - low,
         (high - close.shift(1)).abs(),
         (low  - close.shift(1)).abs()],
        axis=1,
    ).max(axis=1)

    up   = high - high.shift(1)
    down = low.shift(1) - low

    plus_dm  = up.where(  (up > down) & (up > 0),   0.0)
    minus_dm = down.where((down > up) & (down > 0),  0.0)

    atr      = tr.ewm(alpha=alpha, adjust=False).mean()
    plus_di  = 100 * plus_dm.ewm( alpha=alpha, adjust=False).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / atr

    denom = (plus_di + minus_di).replace(0, np.nan)
    dx    = 100 * (plus_di - minus_di).abs() / denom
    return dx.ewm(alpha=alpha, adjust=False).mean()


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    Add EMA20, EMA200, RSI, MACD, MACD_Signal, MACD_Hist, ADX,
    Vol_SMA20, Momentum, Volatility to the DataFrame.
    """
    out = df.copy()

    out["EMA20"]  = out["Close"].ewm(span=20,  adjust=False).mean()
    out["EMA200"] = out["Close"].ewm(span=200, adjust=False).mean()

    alpha_rsi = 1.0 / 14
    delta     = out["Close"].diff()
    gain      = delta.clip(lower=0)
    loss      = (-delta.clip(upper=0))
    avg_gain  = gain.ewm(alpha=alpha_rsi, adjust=False).mean()
    avg_loss  = loss.ewm(alpha=alpha_rsi, adjust=False).mean()
    rs        = avg_gain / (avg_loss + 1e-10)
    out["RSI"] = 100 - (100 / (1 + rs))

    ema12               = out["Close"].ewm(span=12, adjust=False).mean()
    ema26               = out["Close"].ewm(span=26, adjust=False).mean()
    out["MACD"]         = ema12 - ema26
    out["MACD_Signal"]  = out["MACD"].ewm(span=9, adjust=False).mean()
    out["MACD_Hist"]    = out["MACD"] - out["MACD_Signal"]

    out["ADX"]       = compute_adx(out, period=14)
    out["Vol_SMA20"] = out["Volume"].rolling(20).mean()

    # ── Time-based (gap-aware) indicators ─────────────────────────────────────
    # Momentum: price change over the last MOMENTUM_HOURS of wall-clock time.
    prev_close      = lookback_values(out["Close"], MOMENTUM_HOURS)
    out["Momentum"] = (out["Close"].to_numpy() / prev_close - 1.0) * 100

    # Volatility: realised vol over the last VOLATILITY_HOURS. Scaling by the
    # sqrt of the *observed* bar count in each window keeps the figure on a
    # 24-hour horizon regardless of how many bars actually landed in it. On a
    # complete hourly grid this reduces exactly to std * sqrt(24) * 100.
    window          = f"{int(VOLATILITY_HOURS)}h"
    win_std         = out["Returns"].rolling(window).std()
    win_count       = out["Returns"].rolling(window).count()
    out["Volatility"] = win_std * np.sqrt(win_count) * 100

    return out
