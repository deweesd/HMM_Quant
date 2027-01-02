"""
////// app/dashboard.py \\\\\\
──────────────────────────────────────────────────────────────────────────────
Regime-Based Trading Dashboard — Streamlit App

Run with:
    streamlit run app/dashboard.py

This module is a top-to-bottom Streamlit script, NOT an importable module —
importing it executes the app, starts the background scheduler and downloads
live market data. Pure logic lives in app/charts.py and app/metrics.py so it
can be unit tested; add new testable helpers there rather than here.

Tabs (routed by the ?tab= query param)
──────────────────────────────────────
  live      — Ticker cards, hero signal, risk panel, candlestick with regime
              background, confirmation detail, scenario calculator, backtest metrics
  backtest  — Historical replay, equity curve vs Buy & Hold, trade log table
  about     — Model guide, indicator reference, data caveats, disclaimers
  paper     — M3 paper trading (password-gated, not linked in the nav; app/paper_tab.py)
"""

import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from zoneinfo import ZoneInfo

import logging
import warnings
warnings.filterwarnings("ignore")


import numpy  as np
import pandas as pd
import streamlit as st
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import yfinance as yf

from strategy.signals  import get_ticker_data, CONFIRM_COLS, CONFIRM_LABELS
from pipeline.download import TICKERS, TICKER_LABELS
from models.hmm        import N_STATES
from strategy.backtest import run_backtest, LEVERAGE
from strategy.exits   import build_exit_thresholds, RECOMMENDED_LADDER  # noqa: F401
from strategy.explain import get_scenario, get_historical_replay
from app.css     import DASHBOARD_CSS, LIGHT_MODE_CSS
from app.charts  import (
    REGIME_FILL,        # noqa: F401  — re-exported for callers/tests
    build_candlestick,
    build_equity_chart,
    get_regime_spans,   # noqa: F401
    style_summary,
)
from app.metrics import compute_risk_metrics, compute_sr_ranking
from pipeline.cache     import read_cache, write_cache, get_last_refreshed, cache_status
from pipeline.scheduler import (
    create_scheduler, wait_for_ticker, DEFAULT_PERIOD, DEFAULT_N_STATES,
)


# ── Logging — the pipeline's INFO lines (timings, cache writes) go to stdout ───
# so the host's deploy logs show where startup time goes. Without a handler
# Python drops INFO and only prints WARNING+ via its last-resort handler.
def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    for name in ("pipeline", "strategy", "models"):
        lg = logging.getLogger(name)
        if not any(getattr(h, "_cft_handler", False) for h in lg.handlers):
            handler._cft_handler = True
            lg.addHandler(handler)
        lg.setLevel(logging.INFO)
        lg.propagate = False

_configure_logging()

# ══════════════════════════════════════════════════════════════════════════════
# PAGE CONFIG
# ══════════════════════════════════════════════════════════════════════════════

st.set_page_config(
    page_title = "BTG Traders",
    page_icon  = None,
    layout     = "wide",
    initial_sidebar_state = "expanded",
)

st.markdown(DASHBOARD_CSS, unsafe_allow_html=True)

# ── Theme state ────────────────────────────────────────────────────────────────
if "light_mode" not in st.session_state:
    st.session_state.light_mode = False
if st.session_state.light_mode:
    st.markdown(LIGHT_MODE_CSS, unsafe_allow_html=True)

# ── Active tab (driven by ?tab= query param) ───────────────────────────────────
_active_tab = st.query_params.get("tab", "live")

# ── Background scheduler — process-level singleton ─────────────────────────────
@st.cache_resource
def _start_scheduler():
    return create_scheduler()

_start_scheduler()


# ══════════════════════════════════════════════════════════════════════════════
# SIDEBAR
# ══════════════════════════════════════════════════════════════════════════════

with st.sidebar:
    st.markdown(
        '<div style="font-size:11px;font-weight:700;letter-spacing:0.09em;'
        'text-transform:uppercase;color:var(--t3);margin-bottom:10px;">Filters</div>',
        unsafe_allow_html=True,
    )

    selected_ticker = st.selectbox(
        "Focus Ticker",
        options = TICKERS,
        format_func = lambda t: TICKER_LABELS[t],
        index = 0,
    )

    period = st.selectbox(
        "Data Window",
        options = ["365d", "730d"],
        index   = 1,
        help    = "Max reliable hourly history via yfinance is ~730 days.",
    )

    n_states = st.slider(
        "HMM States",
        min_value = 4,
        max_value = 8,
        value     = N_STATES,
        help      = "Number of hidden market regimes to detect.",
    )

    st.subheader("Exit Strategy")

    position_mode = st.radio(
        "Position Mode",
        options=["recommended", "user_defined"],
        format_func=lambda x: "Recommended" if x == "recommended" else "User Defined",
        help="Recommended uses the built-in 5-tier profit-taking ladder.",
    )

    position_usd = st.number_input(
        "Position Size (USD)",
        min_value=100,
        value=1000,
        step=100,
        help="Hypothetical capital to allocate to one trade.",
    )

    user_exit_ladder = None
    if position_mode == "user_defined":
        with st.expander("Custom Exit Ladder", expanded=True):
            st.caption("Define 5 tiers. Last tier is always 'remainder' (50% of remaining).")
            default_gains = [15, 30, 45, 60, 100]
            default_fracs = [10, 15, 20, 30, 50]
            rows = []
            for k in range(5):
                c1, c2 = st.columns(2)
                gp = c1.number_input(
                    f"Tier {k+1} Gain %", min_value=1, max_value=1000,
                    value=default_gains[k], key=f"gp_{k}",
                )
                sf = c2.number_input(
                    f"Sell %", min_value=1, max_value=99,
                    value=default_fracs[k], key=f"sf_{k}",
                )
                rows.append({"gain_pct": gp, "sell_fraction": sf / 100.0})
            user_exit_ladder = rows

    st.divider()
    _TZ_OPTIONS = {
        "UTC":                    "UTC",
        "Pacific  (PST/PDT)":     "America/Los_Angeles",
        "Mountain (MST/MDT)":     "America/Denver",
        "Central  (CST/CDT)":     "America/Chicago",
        "Eastern  (EST/EDT)":     "America/New_York",
        "London   (GMT/BST)":     "Europe/London",
        "Paris / Berlin (CET)":   "Europe/Paris",
        "Dubai    (GST)":         "Asia/Dubai",
        "Singapore (SGT)":        "Asia/Singapore",
        "Tokyo    (JST)":         "Asia/Tokyo",
        "Sydney   (AEST/AEDT)":   "Australia/Sydney",
    }
    _tz_label = st.selectbox(
        "Display Timezone",
        list(_TZ_OPTIONS.keys()),
        index=1,          # defaults to Pacific
        key="tz_select",
    )
    _user_tz = ZoneInfo(_TZ_OPTIONS[_tz_label])

    _light = st.toggle("Light mode", value=st.session_state.light_mode, key="light_mode_toggle")
    if _light != st.session_state.light_mode:
        st.session_state.light_mode = _light
        st.rerun()

    st.caption("Data via yfinance · Model via hmmlearn")
    st.caption("For educational purposes only.")


# ══════════════════════════════════════════════════════════════════════════════
# CACHED DATA LOADERS
# ══════════════════════════════════════════════════════════════════════════════

@st.cache_data(ttl=4200, show_spinner="Computing HMM pipeline…")
def load_ticker(ticker: str, period: str, n_states: int) -> dict:
    """Load full pipeline: disk cache first, live compute fallback."""
    # If the startup warm-up is computing this exact result, wait for it rather
    # than running the same ~10-60s pipeline twice in parallel.
    if period == DEFAULT_PERIOD and n_states == DEFAULT_N_STATES:
        wait_for_ticker(ticker)
    cached = read_cache(ticker, period, n_states)
    if cached is not None:
        return cached
    data = get_ticker_data(ticker=ticker, period=period, n_states=n_states)
    write_cache(ticker, period, n_states, data)
    return data


@st.cache_data(ttl=3600, show_spinner=False)
def load_backtest(ticker: str, period: str, n_states: int,
                  position_mode: str = "recommended") -> tuple:
    """Run backtest for one ticker (cached 1 hour). position_mode defaults to 'recommended'."""
    result = load_ticker(ticker, period, n_states)
    return run_backtest(result["df"], position_mode=position_mode)


def _ladder_key(ladder: list) -> tuple:
    """Hashable cache key for a custom exit ladder (st.cache_data needs one)."""
    if not ladder:
        return ()
    return tuple((t["gain_pct"], t["sell_fraction"]) for t in ladder)


@st.cache_data(ttl=3600, show_spinner=False)
def load_scenario(ticker: str, period: str, n_states: int,
                  position_usd: float, position_mode: str = "recommended",
                  ladder_key: tuple = ()) -> dict:
    """
    Compute the forward-looking scenario for the latest bar (cached 1 hour).

    `ladder_key` only exists to key the cache; the ladder itself is rebuilt from
    it so a custom sidebar ladder produces a distinct cache entry.
    """
    result = load_ticker(ticker, period, n_states)

    if position_mode == "user_defined" and ladder_key:
        ladder = [{"gain_pct": g, "sell_fraction": f} for g, f in ladder_key]
        ladder = build_exit_thresholds("user_defined", ladder)
    else:
        ladder = RECOMMENDED_LADDER

    return get_scenario(result["df"], ticker, position_usd, ladder)


@st.cache_data(ttl=3600, show_spinner=False)
def load_replay(ticker: str, period: str, n_states: int) -> list:
    """Compute historical replay (cached 1 hour)."""
    result = load_ticker(ticker, period, n_states)
    return get_historical_replay(result["df"], n=5)


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_circ_supply(ticker: str) -> str:
    """
    Fetch Market Cap (Price × Circulating Supply) from yfinance.
    Uses .info['marketCap'] which is reliably populated for crypto tickers.
    Falls back to fast_info.market_cap, then price × shares_outstanding.
    """
    try:
        t = yf.Ticker(ticker)
        fast = t.fast_info
        mcap = getattr(fast, "market_cap", None)

        # Fallback: full .info if fast_info has no market cap
        if not mcap:
            info = t.info
            mcap = info.get("marketCap") or info.get("market_cap")
            if not mcap:
                price  = info.get("regularMarketPrice") or info.get("currentPrice")
                supply = info.get("circulatingSupply")
                if price and supply:
                    mcap = price * supply

        if not mcap or mcap == 0:
            return "N/A"

        if mcap >= 1e12:
            return f"${mcap/1e12:.2f}T"
        elif mcap >= 1e9:
            return f"${mcap/1e9:.2f}B"
        elif mcap >= 1e6:
            return f"${mcap/1e6:.2f}M"
        else:
            return f"${mcap:,.0f}"
    except Exception:
        return "N/A"



# ══════════════════════════════════════════════════════════════════════════════
# HELPER: Hero Signal Banner
# ══════════════════════════════════════════════════════════════════════════════

def render_hero_banner(df: pd.DataFrame, ticker: str, latest) -> None:
    """Render the hero signal banner for the selected ticker."""
    signal  = str(latest["Signal"])
    regime  = str(latest["Regime"])
    n_conf  = int(latest["Confirmations"])
    price   = float(df["Close"].iloc[-1])
    pct_24h = float((price / df["Close"].iloc[-25] - 1) * 100) if len(df) > 25 else 0.0
    label   = TICKER_LABELS.get(ticker, ticker)
    ts      = df.index[-1].strftime("%Y-%m-%d %H:%M UTC")
    hmm_st  = int(latest["HMM_State"])

    pill_cls   = {"LONG": "long", "SHORT": "short"}.get(signal, "neutral")
    regime_cls = {"Bull": "bull", "Bear": "bear"}.get(regime, "neut")
    regime_icon= {"Bull": "🟢", "Bear": "🔴"}.get(regime, "⚪")
    delta_cls  = "pos" if pct_24h >= 0 else "neg"
    delta_sign = "▲" if pct_24h >= 0 else "▼"

    pips_html = "".join(
        f'<div class="hmm-pip{"  filled" if i < n_conf else ""}"></div>'
        for i in range(10)
    )

    st.markdown(f"""
<div class="hmm-hero">
  <div>
    <div class="hmm-hero-ticker">{label}/USD — Current Signal</div>
    <div class="hmm-signal-pill {pill_cls}">
      <div class="hmm-pulse"></div>{signal}
    </div>
    <div style="font-size:11px;color:var(--t3);margin-top:6px;">
      {ts} &nbsp;·&nbsp; HMM State {hmm_st}
    </div>
  </div>
  <div class="hmm-hero-stats">
    <div class="hmm-hero-stat">
      <div class="hmm-stat-label">Regime</div>
      <div class="hmm-regime-badge {regime_cls}">{regime_icon} {regime}</div>
    </div>
    <div class="hmm-hero-stat">
      <div class="hmm-stat-label">Confirmations</div>
      <div class="hmm-stat-val">{n_conf}<span style="font-size:14px;color:var(--t3)">/10</span></div>
      <div class="hmm-conf-pips">{pips_html}</div>
    </div>
    <div class="hmm-hero-stat">
      <div class="hmm-stat-label">24h</div>
      <div class="hmm-stat-val {delta_cls}">{delta_sign} {abs(pct_24h):.2f}%</div>
    </div>
    <div class="hmm-hero-stat">
      <div class="hmm-stat-label">Price</div>
      <div class="hmm-stat-val acc">${price:,.2f}</div>
    </div>
  </div>
</div>
""", unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# HELPER: Regime-Coloured Ticker Cards
# ══════════════════════════════════════════════════════════════════════════════

def render_ticker_cards(all_data: dict) -> None:
    """Render 4 regime-coloured ticker cards as HTML."""
    cards_html = ['<div class="hmm-cards">']

    for ticker in TICKERS:
        if ticker not in all_data:
            cards_html.append(
                f'<div class="hmm-card neut"><div class="hmm-card-name">'
                f'{TICKER_LABELS[ticker]}</div><div style="color:var(--t3)">No data</div></div>'
            )
            continue

        df_t  = all_data[ticker]["df"]
        label = TICKER_LABELS[ticker]
        price = float(df_t["Close"].iloc[-1])

        def _pct(n):
            if len(df_t) > n:
                old = float(df_t["Close"].iloc[-(n + 1)])
                return (price / old - 1) * 100 if old else 0.0
            return 0.0

        pct_24h = _pct(24)
        pct_7d  = _pct(168)
        mcap    = fetch_circ_supply(ticker)
        regime  = str(df_t["Regime"].iloc[-1])
        reg_cls = {"Bull": "bull", "Bear": "bear"}.get(regime, "neut")
        reg_icon= {"Bull": "●", "Bear": "●"}.get(regime, "●")
        d_cls   = "pos" if pct_24h >= 0 else "neg"
        d_sign  = "▲" if pct_24h >= 0 else "▼"
        w_color = "var(--bull)" if pct_7d >= 0 else "var(--bear)"

        cards_html.append(f"""
<div class="hmm-card {reg_cls}">
  <div style="display:flex;justify-content:space-between;align-items:flex-start;">
    <div>
      <div class="hmm-card-name">{label}</div>
      <div class="hmm-card-tick">{label}/USD</div>
    </div>
    <div class="hmm-regime-pill {reg_cls}">{reg_icon} {regime}</div>
  </div>
  <div class="hmm-card-price">${price:,.2f}</div>
  <div class="hmm-card-delta {d_cls}">{d_sign} {abs(pct_24h):.2f}% (24h)</div>
  <div class="hmm-card-stats">
    <div class="hmm-card-stat">
      <div class="hmm-card-stat-label">7d</div>
      <div class="hmm-card-stat-val" style="color:{w_color}">{pct_7d:+.1f}%</div>
    </div>
    <div class="hmm-card-stat">
      <div class="hmm-card-stat-label">Mkt Cap</div>
      <div class="hmm-card-stat-val">{mcap}</div>
    </div>
  </div>
</div>""")

    cards_html.append('</div>')
    st.markdown("\n".join(cards_html), unsafe_allow_html=True)


def render_sentiment_strip(all_data: dict) -> None:
    """Render the compact market sentiment strip (replaces Plotly gauge)."""
    scores = []
    for t in TICKERS:
        if t in all_data:
            r = all_data[t]["df"]["Regime"].iloc[-1]
            scores.append(1 if r == "Bull" else (-1 if r == "Bear" else 0))

    if not scores:
        return

    avg        = sum(scores) / len(scores)       # -1 to +1
    gauge_pct  = (avg + 1) / 2 * 100             # 0 to 100

    if gauge_pct >= 67:
        label, color = "Bullish",  "var(--bull)"
    elif gauge_pct <= 33:
        label, color = "Bearish",  "var(--bear)"
    else:
        label, color = "Neutral",  "var(--neut)"

    bull_n = scores.count(1)
    neut_n = scores.count(0)
    bear_n = scores.count(-1)

    st.markdown(f"""
<div class="hmm-sent-strip">
  <div class="hmm-sent-label">Market Sentiment</div>
  <div class="hmm-gauge-wrap">
    <div class="hmm-gauge-track">
      <div class="hmm-gauge-needle" style="left:{gauge_pct:.0f}%"></div>
    </div>
    <div class="hmm-gauge-ticks"><span>Bearish</span><span>Neutral</span><span>Bullish</span></div>
  </div>
  <div class="hmm-sent-val" style="color:{color}">{label}</div>
  <div class="hmm-sent-pills">
    <div class="hmm-sent-pill bull">● Bull ×{bull_n}</div>
    <div class="hmm-sent-pill neut">● Neutral ×{neut_n}</div>
    <div class="hmm-sent-pill bear">● Bear ×{bear_n}</div>
  </div>
</div>
""", unsafe_allow_html=True)


def render_conf_panel(latest) -> None:
    """Render confirmation checklist as an open-by-default collapsible panel."""
    n_conf = int(latest["Confirmations"])
    rows = []
    for col_name in CONFIRM_COLS:
        val     = bool(latest.get(col_name, False))
        cls     = "pass" if val else "fail"
        icon    = "✓" if val else "✗"
        desc    = CONFIRM_LABELS[col_name]
        rows.append(
            f'<div class="hmm-conf-item">'
            f'<div class="hmm-conf-icon {cls}">{icon}</div>{desc}</div>'
        )

    items_html = "\n".join(rows)
    panel_id   = "hmmConfBody"

    st.markdown(f"""
<div class="hmm-conf-card">
  <div class="hmm-conf-header" onclick="
    var b=document.getElementById('{panel_id}');
    b.classList.toggle('collapsed');
    this.querySelector('.hmm-conf-count').textContent =
      b.classList.contains('collapsed') ? '{n_conf}/10 met ▾' : '{n_conf}/10 met ▴';
  ">
    <div class="hmm-conf-title">🔍 Confirmation Detail — Current Bar</div>
    <div class="hmm-conf-count">{n_conf}/10 met ▴</div>
  </div>
  <div class="hmm-conf-body" id="{panel_id}">
    {items_html}
  </div>
</div>
""", unsafe_allow_html=True)


def render_scenario_panel(sc: dict, ticker: str, position_usd: float) -> None:
    """
    Render the forward-looking Scenario Calculator for the current bar.

    Shows where the exit ladder would trigger if a position were opened at the
    latest close, what each tier realises, and where the trailing stop sits.
    """
    label      = TICKER_LABELS.get(ticker, ticker)
    signal     = sc["signal"]
    sig_cls    = {"LONG": "pos", "SHORT": "neg"}.get(signal, "acc")
    conf_pct   = sc["hmm_confidence"] * 100
    regime_cls = {"Bull": "pos", "Bear": "neg"}.get(sc["regime"], "acc")

    ladder_rows = "".join(
        f"""
<tr>
  <td class="hmm-ladder-tier">{step["label"]}</td>
  <td class="hmm-ladder-price">${step["trigger_price"]:,.2f}</td>
  <td class="hmm-ladder-realised">${step["usd_realised"]:,.2f}</td>
  <td>${step["usd_remaining"]:,.2f}</td>
</tr>"""
        for step in sc["exit_schedule"]
    )

    st.markdown(f"""
<div class="hmm-scenario-card">
  <div class="hmm-scenario-head">
    <div class="hmm-scenario-title">Scenario Calculator — {label}/USD</div>
    <div class="hmm-scenario-sub">
      Hypothetical ${position_usd:,.0f} position entered at the latest close
    </div>
  </div>
  <div class="hmm-scenario-stats">
    <div class="hmm-scenario-stat">
      <div class="hmm-scenario-lbl">Entry Reference</div>
      <div class="hmm-scenario-val acc">${sc["entry_price"]:,.2f}</div>
      <div class="hmm-scenario-ctx">Signal: {signal}</div>
    </div>
    <div class="hmm-scenario-stat">
      <div class="hmm-scenario-lbl">Regime</div>
      <div class="hmm-scenario-val {regime_cls}">{sc["regime"]}</div>
      <div class="hmm-scenario-ctx">{sc["regime_bars"]} bars · {conf_pct:.0f}% model confidence</div>
    </div>
    <div class="hmm-scenario-stat">
      <div class="hmm-scenario-lbl">Risk / Reward</div>
      <div class="hmm-scenario-val {sig_cls}">{sc["risk_reward_ratio"]:.2f}×</div>
      <div class="hmm-scenario-ctx">Ladder upside vs trailing stop</div>
    </div>
    <div class="hmm-scenario-stat">
      <div class="hmm-scenario-lbl">Avg Trade Length</div>
      <div class="hmm-scenario-val">{sc["avg_trade_duration_h"]:.0f}h</div>
      <div class="hmm-scenario-ctx">Historical mean, this ticker</div>
    </div>
  </div>
  <div class="hmm-ladder-scroll">
    <table class="hmm-ladder-table">
      <thead>
        <tr><th>Exit Tier</th><th>Trigger Price</th><th>Realised</th><th>Still Open</th></tr>
      </thead>
      <tbody>{ladder_rows}</tbody>
    </table>
  </div>
  <div class="hmm-scenario-stop">
    Trailing stop at ${sc["trailing_stop_price"]:,.2f}
    &nbsp;·&nbsp; max loss ${abs(sc["trailing_stop_loss"]):,.2f} at {LEVERAGE}× leverage
  </div>
  <div class="hmm-scenario-note">
    Illustrative only — assumes every tier fills at its trigger price, with no
    fees or slippage. Not a recommendation to trade.
  </div>
</div>
""", unsafe_allow_html=True)


def render_metrics_snapshot(m: dict, ticker: str) -> None:
    """Render the 6-cell backtest metrics grid card."""
    label      = TICKER_LABELS.get(ticker, ticker)
    ret_cls    = "pos" if m["Total Return (%)"] >= 0 else "neg"
    alpha_cls  = "pos" if m["Alpha (pp)"] >= 0 else "neg"
    dd_cls     = "neg"

    st.markdown(f"""
<div class="hmm-metrics-card">
  <div class="hmm-metrics-head">
    <div class="hmm-metrics-title">Backtest Snapshot — {label}/USD</div>
    <div class="hmm-metrics-sub">$20,000 start · 1.5× leverage · 72-hr cooldown</div>
  </div>
  <div class="hmm-metrics-grid">
    <div class="hmm-metric-cell">
      <div class="hmm-metric-lbl">Total Return</div>
      <div class="hmm-metric-val {ret_cls}">{m["Total Return (%)"]:+.1f}%</div>
      <div class="hmm-metric-ctx {alpha_cls}">α {m["Alpha (pp)"]:+.1f}pp vs B&H</div>
    </div>
    <div class="hmm-metric-cell">
      <div class="hmm-metric-lbl">Buy &amp; Hold</div>
      <div class="hmm-metric-val">{m["Buy & Hold (%)"]:+.1f}%</div>
      <div class="hmm-metric-ctx">Benchmark</div>
    </div>
    <div class="hmm-metric-cell">
      <div class="hmm-metric-lbl">Win Rate</div>
      <div class="hmm-metric-val acc">{m["Win Rate (%)"]:.0f}%</div>
      <div class="hmm-metric-ctx">of trades</div>
    </div>
    <div class="hmm-metric-cell">
      <div class="hmm-metric-lbl">Max Drawdown</div>
      <div class="hmm-metric-val {dd_cls}">{m["Max Drawdown (%)"]:.1f}%</div>
      <div class="hmm-metric-ctx {dd_cls}">Peak-to-trough</div>
    </div>
    <div class="hmm-metric-cell">
      <div class="hmm-metric-lbl">Sharpe Ratio</div>
      <div class="hmm-metric-val acc">{m["Sharpe Ratio"]:.2f}</div>
      <div class="hmm-metric-ctx">Risk-adjusted</div>
    </div>
    <div class="hmm-metric-cell">
      <div class="hmm-metric-lbl">Final Equity</div>
      <div class="hmm-metric-val pos">${m["Final Equity ($)"]:,.0f}</div>
      <div class="hmm-metric-ctx">{m["Total Trades"]} trades</div>
    </div>
  </div>
</div>
""", unsafe_allow_html=True)


def render_risk_panel(df: pd.DataFrame, all_data: dict, ticker: str) -> None:
    """Render the Risk Overview panel: σ, Sharpe, t-stat, vol-gate warning, SR ranking."""
    rm      = compute_risk_metrics(df)
    ranking = compute_sr_ranking(all_data)

    sigma_cls  = "bull" if rm["sigma"] <= 4 else ("neut" if rm["sigma"] <= 8 else "bear")
    sharpe_cls = "bull" if rm["sharpe"] >= 1.5 else ("acc" if rm["sharpe"] >= 0.5 else "bear")
    sig_text   = (
        '<span class="sig">✓ p &lt; 0.05 — returns ≠ 0</span>'
        if rm["sig"] else
        '<span class="warn">⚠ p &gt; 0.05 — insufficient evidence</span>'
    )

    gate_html = ""
    if "Vol_Gated" in df.columns and bool(df["Vol_Gated"].iloc[-1]):
        gate_html = f"""
<div class="hmm-vol-gate-warning">
  🔴 σ = {rm["sigma"]:.1f}% exceeds 8% threshold — LONG signal suppressed.
  High volatility reduces regime reliability.
</div>"""

    rank_rows = []
    for i, row in enumerate(ranking, 1):
        sr_color = (
            "var(--bull)"      if row["sharpe"] >= 1.5 else
            "var(--accent-lt)" if row["sharpe"] >= 0.5 else
            "var(--bear)"
        )
        sig_cls = "gated" if row["gated"] else row["signal"].lower()
        sig_lbl = (
            "🔴 Gated" if row["gated"] else
            "▲ LONG"   if row["signal"] == "LONG" else
            "▼ SHORT"  if row["signal"] == "SHORT" else
            "● NEUTRAL"
        )
        sigma_color = (
            "var(--bull)" if row["sigma"] <= 4 else
            "#e0a020"     if row["sigma"] <= 8 else
            "var(--bear)"
        )
        selected = " style='background:var(--bg1);'" if row["ticker"] == ticker else ""
        rank_rows.append(f"""
<tr{selected}>
  <td class="hmm-rank-num">{i}</td>
  <td>
    <div class="hmm-rank-asset">{row["label"]}</div>
    <div class="hmm-rank-tick">{row["ticker"]}/USD</div>
  </td>
  <td class="hmm-rank-sr" style="color:{sr_color}">{row["sharpe"]:.2f}</td>
  <td style="color:{sigma_color};font-size:12px;font-weight:600">{row["sigma"]:.1f}%</td>
  <td><span class="hmm-rank-sig {sig_cls}">{sig_lbl}</span></td>
</tr>""")

    label = TICKER_LABELS.get(ticker, ticker)
    st.markdown(f"""
<div class="hmm-risk-panel">
  <div class="hmm-risk-panel-head">
    <div class="hmm-risk-panel-title">Risk-Adjusted Performance — {label}/USD</div>
    <div class="hmm-risk-badge {rm['rating_cls']}">● {rm['rating']}</div>
  </div>
  <div class="hmm-risk-metrics">
    <div class="hmm-risk-metric">
      <div class="hmm-risk-metric-lbl">σ Realized Vol (24h)</div>
      <div class="hmm-risk-metric-val {sigma_cls}">{rm["sigma"]:.1f}%</div>
      <div class="hmm-risk-metric-sub">
        Rolling 24-bar std · gate: 8%<br>
        {'<span class="sig">✓ Below gate — signal active</span>' if rm["sigma"] <= 8 else '<span class="gate">✗ Above gate — signal suppressed</span>'}
      </div>
    </div>
    <div class="hmm-risk-metric">
      <div class="hmm-risk-metric-lbl">Asset Sharpe</div>
      <div class="hmm-risk-metric-val {sharpe_cls}">{rm["sharpe"]:.2f}</div>
      <div class="hmm-risk-metric-sub">
        Asset returns · all bars<br>
        {'<span class="sig">Strong risk-adjusted return</span>' if rm["sharpe"] >= 1.5 else ('<span class="warn">Moderate return</span>' if rm["sharpe"] >= 0.5 else '<span class="gate">Weak return</span>')}
      </div>
    </div>
    <div class="hmm-risk-metric">
      <div class="hmm-risk-metric-lbl">t-statistic</div>
      <div class="hmm-risk-metric-val acc">{rm["t_stat"]:.2f}</div>
      <div class="hmm-risk-metric-sub">
        mean ÷ σ × √N over {rm["n"]:,} bars<br>
        {sig_text}
      </div>
    </div>
  </div>
  {gate_html}
  <div>
    <div class="hmm-ranking-head">Asset Ranking by Sharpe Ratio</div>
    <table class="hmm-ranking-table">
      <thead>
        <tr>
          <th>#</th><th>Asset</th><th>Sharpe <span class="hmm-tip" title="Sharpe Ratio: annualised risk-adjusted return (mean ÷ std dev × √bars-per-year, inferred from the actual bar spacing). ≥1.5 = strong · ≥0.5 = moderate · &lt;0.5 = weak">ⓘ</span></th><th>σ</th><th>Signal</th>
        </tr>
      </thead>
      <tbody>{''.join(rank_rows)}</tbody>
    </table>
  </div>
</div>
""", unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# MAIN APP
# ══════════════════════════════════════════════════════════════════════════════

def _section_label(text: str) -> None:
    st.markdown(
        f'<div class="hmm-section-gap"></div>'
        f'<div class="hmm-section-label">{text}</div>',
        unsafe_allow_html=True,
    )


# ── BTG Traders navbar ────────────────────────────────────────────────────────
_live_cls     = "btg-nav-link btg-nav-active" if _active_tab == "live"     else "btg-nav-link"
_backtest_cls = "btg-nav-link btg-nav-active" if _active_tab == "backtest" else "btg-nav-link"
_about_cls    = "btg-nav-link btg-nav-active" if _active_tab == "about"    else "btg-nav-link"
st.markdown(f"""
<nav class="btg-navbar">
  <a class="btg-brand" href="?tab=live" target="_self">
    <div class="btg-brand-mark">B</div>
    <span class="btg-brand-name">BTG <span class="btg-brand-red">Traders</span></span>
  </a>
  <div class="btg-nav-links">
    <a class="{_live_cls}"     href="?tab=live"     target="_self">Live</a>
    <a class="{_backtest_cls}" href="?tab=backtest" target="_self">Backtest</a>
    <a class="{_about_cls}"    href="?tab=about"    target="_self">About</a>
    <span class="btg-nav-link btg-nav-disabled">Account</span>
  </div>
  <div class="btg-nav-actions">
    <a href="https://github.com/deweesd" target="_blank"
       class="btg-icon-btn" title="GitHub">
      <svg xmlns="http://www.w3.org/2000/svg" width="15" height="15"
           viewBox="0 0 24 24" fill="currentColor">
        <path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385
        .6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555
        -3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225
        -1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805
         1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335
        -5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18
         0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405
        c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23
         1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095
        .81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02
         12.02 0 0 0 24 12c0-6.63-5.37-12-12-12z"/>
      </svg>
    </a>
    <button class="btg-btn-ghost">Sign In</button>
    <button class="btg-btn-primary">Sign Up</button>
  </div>
</nav>
""", unsafe_allow_html=True)

# ── Alpha Build Banner ─────────────────────────────────────────────────────────
st.markdown("""
<div class="btg-alpha-banner" id="btgAlphaBanner">
  <span class="btg-alpha-badge">ALPHA</span>
  <span class="btg-alpha-text">
    <strong>Work in progress.</strong> This build may contain bugs, incomplete features, or breaking changes.
    Want to contribute or follow development?
    <a href="https://github.com/deweesd/cryptoforecasttool" target="_blank"
       style="color:#FCDD09;text-decoration:none;">Branch off&nbsp;main on GitHub →</a>
  </span>
  <button class="btg-alpha-close" onclick="document.getElementById('btgAlphaBanner').style.display='none'"
          title="Dismiss">✕</button>
</div>
""", unsafe_allow_html=True)

# ── Private M3 paper-trading tab (?tab=paper, password-gated, no nav link) ────
# Routed before the HMM data load so it never waits on (or triggers) the ticker pipeline.
if _active_tab == "paper":
    from app.paper_tab import render_paper_tab
    render_paper_tab()
    st.stop()

# ── Load all tickers with visible progress ─────────────────────────────────────
all_data = {}
with st.status("Loading market data…", expanded=False) as _load_status:
    for _t in [selected_ticker] + [t for t in TICKERS if t != selected_ticker]:
        st.write(f"Fetching {TICKER_LABELS[_t]}…")
        try:
            all_data[_t] = load_ticker(_t, period, n_states)
        except Exception as e:
            st.warning(f"Could not load {_t}: {e}")
    _load_status.update(label="Market data ready ✓", state="complete", expanded=False)

last_refreshed = get_last_refreshed(selected_ticker)
if last_refreshed:
    _local_dt = last_refreshed.astimezone(_user_tz)
    st.caption(f"Data as of {_local_dt.strftime('%H:%M %Z')} ({_local_dt.strftime('%Y-%m-%d')})")

# ── Cache health — say so rather than silently recomputing every cold start ───
_cache = cache_status()
if not _cache["writable"]:
    st.markdown(
        f'<div class="hmm-cache-warn">Disk cache unavailable at '
        f'<code>{_cache["dir"]}</code>. Results are kept in memory only, so the '
        f'first load after each restart or hourly refresh recomputes the '
        f'pipeline. {_cache["last_error"] or ""}</div>',
        unsafe_allow_html=True,
    )
elif not _cache["persistent"]:
    st.markdown(
        '<div class="hmm-cache-warn">Cache is on ephemeral temp storage — it '
        'will be lost on restart. Mount a persistent volume and point '
        '<code>CACHE_DIR</code> at it for warm restarts.</div>',
        unsafe_allow_html=True,
    )

# ─────────────────────────────────────────────────────────────────────────────
# TAB 1 — DASHBOARD
# ─────────────────────────────────────────────────────────────────────────────
if _active_tab == "live":

    # ── Hero Banner (full width) ───────────────────────────────────────────────
    if selected_ticker in all_data:
        res    = all_data[selected_ticker]
        df_sel = res["df"]
        latest = df_sel.iloc[-1]
        render_hero_banner(df_sel, selected_ticker, latest)

    # ── Two-column: Ticker Cards (left) | SR Ranking / Risk Panel (right) ─────
    _col_cards, _col_risk = st.columns([3, 2])
    with _col_cards:
        _section_label("Market Overview")
        render_ticker_cards(all_data)
        render_sentiment_strip(all_data)
    with _col_risk:
        if selected_ticker in all_data:
            render_risk_panel(df_sel, all_data, selected_ticker)

    # ── Price Chart (full width) ──────────────────────────────────────────────
    if selected_ticker in all_data:
        res    = all_data[selected_ticker]
        df_sel = res["df"]
        latest = df_sel.iloc[-1]
        _section_label("Price Chart")
        chart = build_candlestick(df_sel, selected_ticker)
        label = TICKER_LABELS.get(selected_ticker, selected_ticker)
        st.markdown(f"""
<div class="hmm-chart-card">
  <div class="hmm-chart-head">
    <div class="hmm-chart-title">{label}/USD — Hourly Chart with Regime Overlay</div>
    <div class="hmm-chart-badges">
      <span class="hmm-badge hmm-badge-buy">▲ BUY</span>
      <span class="hmm-badge hmm-badge-sell">▼ SELL</span>
      <span class="hmm-badge hmm-badge-ema20">EMA 20</span>
      <span class="hmm-badge hmm-badge-ema200">EMA 200</span>
      <span class="hmm-badge hmm-badge-vol">Volume</span>
    </div>
  </div>
</div>
""", unsafe_allow_html=True)
        st.plotly_chart(chart, width="stretch", key="main_chart")
        render_conf_panel(latest)

    # ── Scenario Calculator ───────────────────────────────────────────────────
    if selected_ticker in all_data:
        _section_label("Scenario Calculator")
        try:
            scenario = load_scenario(
                selected_ticker, period, n_states, float(position_usd),
                position_mode, _ladder_key(user_exit_ladder),
            )
            render_scenario_panel(scenario, selected_ticker, float(position_usd))
        except Exception as e:
            st.warning(f"Scenario unavailable: {e}")

    # ── Backtest Snapshot ─────────────────────────────────────────────────────
    _section_label("Backtest Snapshot")
    try:
        equity_curve, bh_curve, trades_df, metrics = load_backtest(
            selected_ticker, period, n_states
        )
        render_metrics_snapshot(metrics, selected_ticker)
    except Exception as e:
        st.error(f"Backtest error: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# TAB 2 — BACKTEST DETAILS
# ─────────────────────────────────────────────────────────────────────────────
elif _active_tab == "backtest":
    label = TICKER_LABELS.get(selected_ticker, selected_ticker)
    _section_label(f"Backtest — {label}/USD")
    try:
        if position_mode == "user_defined" and user_exit_ladder:
            try:
                validated_ladder = build_exit_thresholds("user_defined", user_exit_ladder)
                result_data = load_ticker(selected_ticker, period, n_states)
                equity_curve, bh_curve, trades_df, metrics = run_backtest(
                    result_data["df"],
                    position_mode="user_defined",
                    user_exit_ladder=validated_ladder,
                )
            except ValueError as e:
                st.warning(f"Invalid custom ladder: {e} — using recommended.")
                equity_curve, bh_curve, trades_df, metrics = load_backtest(
                    selected_ticker, period, n_states
                )
        else:
            equity_curve, bh_curve, trades_df, metrics = load_backtest(
                selected_ticker, period, n_states
            )

        # ── Historical Signal Replay ───────────────────────────────────────────
        try:
            replay = load_replay(selected_ticker, period, n_states)
            if replay:
                _section_label("Last 5 Completed LONG Trades")
                for trade in replay:
                    ret_color   = "#00c96a" if trade["total_return_pct"] >= 0 else "#e03535"
                    pnl_sign    = "+" if trade["pnl_usd"] >= 0 else ""
                    partials_str = "  ".join(
                        f"`{p}`" for p in trade["partials_fired"]
                    ) if trade["partials_fired"] else "*no partial exits*"
                    st.markdown(
                        f"**Trade {trade['trade_num']}** &nbsp; "
                        f"{trade['entry_time'][:10]} → {trade['exit_time'][:10]} "
                        f"({trade['duration_h']}h)&nbsp; | &nbsp;"
                        f"<span style='color:{ret_color}'>"
                        f"**{trade['total_return_pct']:+.1f}%** / "
                        f"{pnl_sign}${trade['pnl_usd']:,.0f}</span> &nbsp; | &nbsp;"
                        f"Exit: *{trade['exit_reason']}* &nbsp; | &nbsp;"
                        f"Regime: {trade['regime_at_entry']} · "
                        f"{trade['confirmations_entry']}/10 conf &nbsp;",
                        unsafe_allow_html=True,
                    )
                    st.caption(f"Partials fired: {partials_str}  ·  Peak gain: {trade['peak_gain_pct']:+.1f}%")
        except Exception as e:
            st.warning(f"Replay unavailable: {e}")

        # Equity chart
        eq_fig = build_equity_chart(equity_curve, bh_curve, selected_ticker)
        st.markdown(f"""
<div class="hmm-chart-card">
  <div class="hmm-chart-head">
    <div class="hmm-chart-title">Portfolio Equity vs Buy &amp; Hold — {label}/USD</div>
    <div class="hmm-chart-badges">
      <span class="hmm-badge hmm-badge-strat">Strategy</span>
      <span class="hmm-badge hmm-badge-bh">Buy &amp; Hold</span>
    </div>
  </div>
</div>
""", unsafe_allow_html=True)
        st.plotly_chart(eq_fig, width="stretch", key="eq_chart")

        # Trade log
        n_trades  = len(trades_df)
        avg_ret   = metrics.get("Avg Trade Return (%)", 0)
        caption   = f"{n_trades} trades · Avg {avg_ret:+.2f}% per trade"
        st.markdown(f"""
<div class="hmm-tradelog-card">
  <div class="hmm-tradelog-head">
    <div class="hmm-tradelog-title">Trade Log</div>
    <div class="hmm-tradelog-meta">{caption}</div>
  </div>
</div>
""", unsafe_allow_html=True)

        if n_trades == 0:
            st.info("No completed trades in this period. Try a longer window or different ticker.")
        else:
            def color_ret(val):
                try:
                    return "color: #00c96a" if float(val) > 0 else "color: #e03535"
                except Exception:
                    return ""
            st.dataframe(
                trades_df.style.map(color_ret, subset=["Return %"]),
                width="stretch",
                hide_index=False,
            )
    except Exception as e:
        st.error(f"Could not run backtest: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# TAB 3 — ABOUT
# ─────────────────────────────────────────────────────────────────────────────
elif _active_tab == "about":
    _section_label("About HMM Quant")
    left_html = """
<div class="hmm-about-card">
  <h3>What This App Does</h3>
  <p>Uses a <strong>Hidden Markov Model (HMM)</strong> to detect the current market regime
  (Bull, Bear, or Neutral) for BTC, ETH, SOL, and ADA. When the HMM identifies a
  <strong>Bull regime</strong> and at least <strong>8 of 10</strong> technical confirmations
  are met, the app generates a <strong>LONG</strong> signal.</p>
</div>
<div class="hmm-about-card">
  <h3>The 10-Point Confirmation System</h3>
  <ul>
    <li>RSI &lt; 80 — not yet overbought</li>
    <li>Momentum &gt; 1.5% — 24h upward thrust</li>
    <li>Volatility &lt; 6% — sustainable move</li>
    <li>MACD nearing positive — momentum turning</li>
    <li>Volume &gt; 20-bar SMA — conviction behind move</li>
    <li>ADX &gt; 30 — strong trend confirmed</li>
    <li>Price &gt; EMA 20 — short-term structure</li>
    <li>Price &gt; EMA 200 — long-term structure</li>
    <li>MACD &gt; Signal line — bullish cross</li>
    <li>RSI &gt; 20 — not in panic territory</li>
  </ul>
</div>
"""
    right_html = """
<div class="hmm-about-card">
  <h3>Model Parameters</h3>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Model</span><span class="hmm-stat-val">GaussianHMM</span></div>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Covariance</span><span class="hmm-stat-val">Full</span></div>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Iterations</span><span class="hmm-stat-val">100 (tol 1e-2)</span></div>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Scaler</span><span class="hmm-stat-val">StandardScaler</span></div>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Features</span><span class="hmm-stat-val">Returns, Range, Vol &#x394;</span></div>
</div>
<div class="hmm-about-card">
  <h3>Risk Management</h3>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Leverage</span><span class="hmm-stat-val">1.5&times;</span></div>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Start Capital</span><span class="hmm-stat-val">$20,000</span></div>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Cooldown</span><span class="hmm-stat-val">72 hrs post-exit</span></div>
  <div class="hmm-stat-row"><span class="hmm-stat-key">&sigma; Gate</span><span class="hmm-stat-val">LONG blocked above 8%</span></div>
  <div class="hmm-stat-row"><span class="hmm-stat-key">Exit Triggers</span><span class="hmm-stat-val">Bear flip &middot; &minus;5% trail &middot; ladder</span></div>
</div>
<div class="hmm-disclaimer">
  &#x26A0;&#xFE0F; <strong>Not financial advice.</strong> Educational use only.
  Past performance does not guarantee future results.
</div>
"""
    col_left, col_right = st.columns([2, 1])
    with col_left:
        st.markdown(left_html, unsafe_allow_html=True)
    with col_right:
        st.markdown(right_html, unsafe_allow_html=True)

    # ── Detailed model documentation ──────────────────────────────────────────
    st.markdown("""
---

## 2. The Hidden Markov Model (HMM)

### What is an HMM?
A **Hidden Markov Model** is a probabilistic model that assumes an observable
sequence (price data) is generated by an underlying sequence of *hidden states*
(market regimes) that we cannot observe directly.

At each hour, the market is in exactly one hidden state. The model learns:
- The **probability of transitioning** from one state to another
- The **emission distribution** — what feature values each state tends to produce

### Why an HMM was chosen
Unlike simple rules (e.g. "RSI > 70 = overbought"), an HMM:
- Models *multi-dimensional structure* — considers returns, volatility, and volume simultaneously
- Is **unsupervised** — no labelled data or manual regime definitions needed
- *In principle* captures regime persistence, since state transitions are modelled explicitly

> ⚠️ **What the fitted model actually does.** On current data that third
> property does not materialise. Every fitted state has an expected dwell time
> of 1.1–1.9 bars, and the median regime run is a single bar — the Markov
> structure contributes almost nothing, and the model behaves like a per-bar
> Gaussian mixture. The Bull and Bear states turn out to be *large-candle*
> states (~3–4× the typical intrabar range on heavy volume), so "Bull" describes
> the bar that just closed rather than forecasting the next one. Measured
> forward returns after a LONG signal are not statistically distinguishable from
> zero, and are negative on BTC. See
> [docs/CURRENT_STATUS_BUILD.md](https://github.com/deweesd/cryptoforecasttool/blob/main/docs/CURRENT_STATUS_BUILD.md)
> for the full analysis. Treat the signals here as a research artefact, not an edge.

### Implementation
| Parameter | Value | Reason |
|---|---|---|
| Model | `hmmlearn.GaussianHMM` | Continuous emission distributions |
| States | 6 (adjustable) | Captures Bull, Bear, and Neutral sub-regimes |
| Covariance | `full` | Each state has its own 3×3 covariance matrix |
| Iterations | 100 (`tol=1e-2`) | Latency trade-off — was 1,000 at `tol=1e-4`. **EM hits this cap without converging** (final Δ ≈ 0.03 > tol) |
| Scaler | `StandardScaler` | Required — prevents ill-conditioned covariances |

**State labelling** is automatic:
- 🟢 **Bull** — state with the highest mean hourly return
- 🔴 **Bear** — state with the lowest mean hourly return
- ⚪ **Neutral** — all remaining states

---

## 3. The Three HMM Training Features

| Feature | Formula | What It Captures |
|---|---|---|
| **Returns** | `Close.pct_change()` | Momentum and price direction |
| **Range** | `(High − Low) / Close` | Intrabar volatility |
| **Vol_Change** | `Volume.pct_change()` | Liquidity shifts — surges signal breakouts |

All three features are **IQR-clipped** before training to prevent extreme outliers
(e.g. flash crashes) from hijacking entire HMM states.

---

## 4. The 10-Point Confirmation System

The strategy requires a **Bull** regime AND at least **8 of 10** conditions below.
This double-filter reduces false signals.

| # | Condition | Rationale |
|---|---|---|
| 1 | RSI < 80 | Not yet overbought — room to run |
| 2 | Momentum > 1.5% | 24-hour price gain confirms upward thrust |
| 3 | Volatility < 6% | Low 24-hr realised vol = sustainable move |
| 4 | MACD nearing positive | MACD histogram > −0.1% of price |
| 5 | Volume > 20-bar SMA | Above-average volume = conviction |
| 6 | ADX > 30 | Strong trend confirmed |
| 7 | Price > EMA 20 | Short-term bullish structure |
| 8 | Price > EMA 200 | Long-term bullish structure |
| 9 | MACD > Signal line | Classic bullish MACD cross |
| 10 | RSI > 20 | Not in panic territory |

---

## 5. Risk Management Rules

| Rule | Detail |
|---|---|
| Exit — regime | Close in full when the regime flips to Bear |
| Exit — trailing stop | Close in full when price falls 5% below the peak since entry |
| Exit — partial ladder | Scale out at +15/30/45/60/100% (10/15/20/30% then half the remainder) |
| σ gate | LONG suppressed entirely when realised volatility exceeds 8% |
| Cooldown | 72 hours of wall-clock time before re-entry after any exit |
| Leverage | 1.5× simulated on PnL |
| Position size | 100% of current equity per trade |

---

## 6. Backtest Methodology

- **Data**: Yahoo Finance hourly OHLCV, up to 730 days
- **Starting capital**: $20,000 · No transaction costs or slippage
- **Compounding**: equity compounds across trades
- **Signals are computed bar-by-bar in sequence** — no future bar informs a past decision

| Metric | Definition |
|---|---|
| Total Return | `(final_equity / 20,000 − 1) × 100` |
| Buy & Hold | Passive hold over same period |
| Alpha | Total Return − Buy & Hold (pp) |
| Win Rate | % of full-close trades that were profitable (partial rows excluded) |
| Max Drawdown | Largest peak-to-trough equity decline |
| Sharpe Ratio | `mean(r) / std(r) × √(bars per year)`, inferred from the actual bar spacing |

> ⚠️ **Entry timing is optimistic.** A LONG fills at the close of the same bar
> that generated the signal — but that signal is derived *from* that close, so
> in live trading you could not have acted on it at that price. Treat backtest
> returns as an upper bound. Fees and slippage are also excluded.

---

## 7. Data Quality — the hourly series has holes

yfinance does not serve a complete hourly grid for crypto. Over a 727-day
window it returns roughly **8,500 bars where a full grid would hold ~17,450**.
Most consecutive gaps are exactly 1 hour, but scattered multi-hour holes account
for the shortfall.

Anything defined in *time* is therefore computed against wall-clock windows
rather than bar counts — Momentum, Volatility, the cooldown, trade durations,
and the Sharpe annualisation factor (~4,250 bars/year, not 8,760).

The classical indicators — EMA, RSI, MACD, ADX, volume SMA — remain bar-based,
as they are conventionally defined. Their effective horizon stretches with the
gaps: EMA 200 spans closer to 400 hours than 200.

---

## 8. Sidebar Controls

| Control | Effect |
|---|---|
| Focus Ticker | Selects asset for signal, chart, scenario, and backtest |
| Data Window | 365d or 730d of hourly history |
| HMM States | Number of hidden regimes (4–8) |
| Position Mode | Recommended ladder, or a custom 5-tier ladder |
| Position Size | Hypothetical capital used by the Scenario Calculator |
| Display Timezone | Timezone for the "Data as of" freshness stamp |
| Light mode | Toggles the light colour palette |

> Only the default 730d / 6-state combination is pre-warmed by the background
> scheduler. Changing either control forces a live recompute of all four
> tickers, which takes 30–60s.

---

## 9. Market Cap

> **Market Cap = Current Price × Circulating Supply**

Values sourced from `yfinance` and displayed as T / B / M.
Circulating supply figures can vary across data providers.

---

## 10. Data Sources

| Source | Purpose |
|---|---|
| yfinance | OHLCV price data from Yahoo Finance |
| hmmlearn | GaussianHMM implementation |
| scikit-learn | StandardScaler normalisation |
| Rabiner (1989) | *A Tutorial on HMMs* — foundational reference |
| Wilder (1978) | *New Concepts in Technical Trading Systems* — RSI, ADX |

---

## 11. Limitations

- **No transaction costs**: Real trading incurs fees, spread, and slippage
- **Optimistic entry fill**: Entries execute at the signal bar's own close (see §6)
- **Sparse hourly data**: Roughly half the hourly bars are missing (see §7)
- **HMM instability**: State labels can shift between runs due to random initialisation
- **Hourly granularity**: Signals lag intraday moves; crypto can gap significantly
- **Leverage risk**: 1.5× amplifies losses during fast Bear regime flips
- **Survivorship bias**: Only currently-listed assets are analysed
""")

    # Regime State Profiles
    _section_label("Regime State Profiles")
    if selected_ticker in all_data:
        res = all_data[selected_ticker]
        st.dataframe(
            style_summary(res["state_summary"]),
            width="stretch",
            hide_index=True,
        )
