"""
app/paper_tab.py
────────────────
The password-gated M3 paper-trading tab (?tab=paper; no nav link).

Reads the ledger through PAPER_DB_URL, a read-only role that can see only
paper_equity_eod, paper_targets and paper_orders. Alerts, halt reasons and
run logs are deliberately not readable here; they go to the owner's local
alerts watcher only.

Pure helpers (summary, index_curves, gap_series, weights_table, fills_table,
gate_progress) are unit tested; render_paper_tab() is the Streamlit layer.
"""

import json
import os
from datetime import timedelta
from typing import Dict

import numpy as np
import pandas as pd

BARS = 252.0
# Categorical slots 1–3 (dark steps), all-pairs validated; ≥5.5:1 on the #0e0e18 surface.
SERIES = {"Paper": "#338ced", "Feasible shadow": "#e76624", "Frozen M3": "#00a888"}
TEXT, MUTED, GRID = "#e0e0e0", "#9c9c9c", "rgba(255,255,255,0.08)"
GAP_KILL, GATE_SESSIONS, GATE_WEEKS = -0.02, 63, 13


# ── pure helpers ─────────────────────────────────────────────────────────────
def index_curves(eq: pd.DataFrame) -> pd.DataFrame:
    """Equity curves re-based to 100 at the paper start."""
    cols = {"mark_equity": "Paper", "shadow_equity": "Feasible shadow", "shadow_frozen": "Frozen M3"}
    df = eq.set_index(pd.to_datetime(eq["session_date"]))[list(cols)].rename(columns=cols).astype(float)
    return 100 * df / df.iloc[0]


def gap_series(eq: pd.DataFrame) -> pd.Series:
    c = index_curves(eq)
    return c["Paper"] / c["Feasible shadow"] - 1.0


def summary(eq: pd.DataFrame) -> Dict[str, float]:
    c = index_curves(eq)
    p = c["Paper"]
    r = p.pct_change().dropna()
    d = (p.pct_change() - c["Feasible shadow"].pct_change()).dropna()
    peak = p.cummax()
    return {
        "sessions": len(p) - 1,
        "paper_ret": p.iloc[-1] / 100 - 1,
        "feasible_ret": c["Feasible shadow"].iloc[-1] / 100 - 1,
        "frozen_ret": c["Frozen M3"].iloc[-1] / 100 - 1,
        "gap": p.iloc[-1] / c["Feasible shadow"].iloc[-1] - 1,
        "te63": float(d.iloc[-63:].std() * np.sqrt(BARS)) if len(d) >= 63 else float("nan"),
        "vol63": float(r.iloc[-63:].std() * np.sqrt(BARS)) if len(r) >= 63 else float("nan"),
        "drawdown": float(p.iloc[-1] / max(100.0, peak.iloc[-1]) - 1),
        "gross": float(eq["gross"].iloc[-1]),
    }


def gate_progress(eq: pd.DataFrame) -> Dict[str, int]:
    d = pd.to_datetime(eq["session_date"])
    iso = d.dt.isocalendar()
    weeks = int((iso["year"] * 100 + iso["week"]).nunique()) - 1     # rebalances after the start week
    return {"sessions": len(d) - 1, "weeks": max(weeks, 0), "days": int((d.iloc[-1] - d.iloc[0]).days)}


def weights_table(targets: pd.DataFrame) -> pd.DataFrame:
    if not len(targets):
        return pd.DataFrame()
    t = targets[targets["session_date"] == targets["session_date"].max()]
    out = pd.DataFrame({"Asset": t["asset"], "M3 weight": t["raw_w"], "Target (funded, braked)": t["target_w"],
                        "Held": t["current_w"]})
    for col in ("M3 weight", "Target (funded, braked)", "Held"):
        out[col] = (100 * out[col]).round(2)
    return out.sort_values("M3 weight", ascending=False).reset_index(drop=True)


def fills_table(orders: pd.DataFrame, n: int = 30) -> pd.DataFrame:
    if not len(orders):
        return pd.DataFrame()
    f = orders[pd.to_numeric(orders["filled_qty"], errors="coerce").fillna(0) > 0].copy()
    f = f.sort_values(["session_date", "asset"], ascending=[False, True]).head(n)
    return pd.DataFrame({"Session": f["session_date"], "Asset": f["asset"], "Side": f["side"],
                         "Qty": f["filled_qty"].round(6), "Order": f["tif"], "Fill": f["filled_avg_price"].round(4),
                         "Expected": f["expected_px"].round(4), "Slippage (bps)": f["slippage_bps"].round(1)}
                        ).reset_index(drop=True)


# ── charts ───────────────────────────────────────────────────────────────────
def _layout(fig, height, yfmt):
    fig.update_layout(height=height, margin=dict(l=56, r=130, t=36, b=40), paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", font=dict(color=TEXT, size=12), hovermode="x unified",
                      legend=dict(orientation="h", y=1.08, x=0, font=dict(color=TEXT)),
                      hoverlabel=dict(bgcolor="#1c1c2c", font=dict(color=TEXT)))
    fig.update_xaxes(showgrid=False, linecolor=GRID, tickfont=dict(color=MUTED), showspikes=True,
                     spikemode="across", spikethickness=1, spikecolor=MUTED, spikedash="solid")
    fig.update_yaxes(gridcolor=GRID, zeroline=False, tickfont=dict(color=MUTED), tickformat=yfmt)
    return fig


def equity_figure(eq: pd.DataFrame):
    import plotly.graph_objects as go
    c = index_curves(eq)
    fig = go.Figure()
    for name, color in SERIES.items():
        s = c[name]
        fig.add_trace(go.Scatter(x=s.index, y=s, name=name, mode="lines", line=dict(color=color, width=2),
                                 hovertemplate=f"{name} %{{y:.2f}}<extra></extra>"))
    # direct labels at the line ends, nudged apart so they never collide
    ends = sorted(((c[n].iloc[-1], n) for n in SERIES), key=lambda t: t[0])
    span = max(c.max().max() - c.min().min(), 1e-6)
    last_y = -np.inf
    for y, n in ends:
        y_lab = max(y, last_y + 0.06 * span)
        last_y = y_lab
        fig.add_annotation(x=c.index[-1], y=y_lab, text=f"{n} {y:.1f}", showarrow=False, xanchor="left",
                           xshift=8, font=dict(color=TEXT, size=11))
    return _layout(fig, 360, ".0f")


def gap_figure(eq: pd.DataFrame):
    import plotly.graph_objects as go
    g = gap_series(eq)
    fig = go.Figure(go.Scatter(x=g.index, y=g, mode="lines", line=dict(color=SERIES["Paper"], width=2),
                               name="Paper vs feasible shadow", hovertemplate="Gap %{y:+.2%}<extra></extra>"))
    fig.add_hline(y=0, line=dict(color=MUTED, width=1))
    fig.add_hline(y=GAP_KILL, line=dict(color=MUTED, width=1, dash="dot"),
                  annotation_text="kill line −2%", annotation_position="bottom right",
                  annotation_font=dict(color=MUTED, size=11))
    lo = min(float(g.min()), GAP_KILL) * 1.2
    fig.update_yaxes(range=[lo, max(float(g.max()), 0.005) * 1.2])
    fig.update_layout(showlegend=False)
    return _layout(fig, 220, ".1%")


# ── Streamlit ────────────────────────────────────────────────────────────────
def _session_key(st) -> str:
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        return get_script_run_ctx().session_id
    except Exception:                                  # noqa: BLE001
        return str(id(st.session_state))


def _gate(st) -> bool:
    import time
    from app.auth import THROTTLE, verify_password
    encoded = os.environ.get("PAPER_TAB_PASSWORD_HASH", "")
    if not encoded:
        st.info("This tab is not configured.")
        return False
    until = st.session_state.get("paper_auth_until", 0)
    if until > time.time():
        return True
    key = _session_key(st)
    wait = THROTTLE.locked_for(key)
    if wait > 0:
        st.error(f"Too many attempts. Try again in {int(wait // 60) + 1} min.")
        return False
    with st.form("paper_login", clear_on_submit=True):
        pw = st.text_input("Password", type="password")
        ok = st.form_submit_button("Unlock")
    if ok:
        if verify_password(pw, encoded):
            THROTTLE.success(key)
            st.session_state["paper_auth_until"] = time.time() + 12 * 3600
            st.rerun()
        THROTTLE.fail(key)
        time.sleep(1.0)
        st.error("Incorrect password.")
    return False


def _engine():
    import sqlalchemy as sa
    from quant.paper.ledger import db_url
    return sa.create_engine(db_url(os.environ["PAPER_DB_URL"]), pool_pre_ping=True, pool_size=2, max_overflow=0)


def _load(engine):
    import sqlalchemy as sa
    with engine.connect() as c:
        eq = pd.read_sql(sa.text("SELECT * FROM paper_equity_eod ORDER BY session_date"), c)
        tg = pd.read_sql(sa.text("SELECT * FROM paper_targets WHERE session_date = "
                                 "(SELECT MAX(session_date) FROM paper_targets)"), c)
        od = pd.read_sql(sa.text("SELECT * FROM paper_orders ORDER BY session_date DESC LIMIT 200"), c)
    return eq, tg, od


import streamlit as _st  # noqa: E402  (the dashboard already depends on streamlit)


@_st.cache_resource(show_spinner=False)
def _cached_engine():
    return _engine()


@_st.cache_data(ttl=300, show_spinner=False)
def _cached_load(_engine):            # leading underscore: Streamlit does not hash the engine
    return _load(_engine)


def render_paper_tab() -> None:
    import streamlit as st
    st.markdown('<div class="hmm-section-label">M3 paper trading</div>', unsafe_allow_html=True)
    if not _gate(st):
        return
    if not os.environ.get("PAPER_DB_URL"):
        st.info("Ledger connection is not configured.")
        return
    eq, tg, od = _cached_load(_cached_engine())
    if len(eq) < 2 or eq["shadow_equity"].isna().all():
        st.info("Paper trading has not completed its first two sessions yet.")
        return

    s, g = summary(eq), gate_progress(eq)
    st.caption(f"Alpaca paper account · started {eq['session_date'].iloc[0]} · as of {eq['session_date'].iloc[-1]} "
               f"close · frozen at commit 92479ee")
    cols = st.columns(5)
    cols[0].metric("Paper return", f"{100*s['paper_ret']:+.2f}%")
    cols[1].metric("Gap vs feasible shadow", f"{1e4*s['gap']:+.0f} bps")
    cols[2].metric("Tracking error (63d)", "n/a" if s["te63"] != s["te63"] else f"{100*s['te63']:.2f}%")
    cols[3].metric("Drawdown", f"{100*s['drawdown']:.2f}%")
    cols[4].metric("Gate 1 progress", f"{min(g['weeks'], GATE_WEEKS)}/{GATE_WEEKS} wk",
                   f"{g['sessions']}/{GATE_SESSIONS} sessions", delta_color="off")

    st.plotly_chart(equity_figure(eq), use_container_width=True, config={"displayModeBar": False})
    st.caption("Indexed to 100 at the start. Feasible shadow = frozen M3 through Alpaca's cash-only crypto "
               "funding rule (what the stop rules compare against). Frozen M3 = the backtest as pre-registered.")
    st.plotly_chart(gap_figure(eq), use_container_width=True, config={"displayModeBar": False})
    with st.expander("Table view: equity"):
        st.dataframe(index_curves(eq).round(3), use_container_width=True)

    left, right = st.columns([2, 3])
    with left:
        st.markdown("**Book (latest close, % of equity)**")
        st.dataframe(weights_table(tg), hide_index=True, use_container_width=True)
        st.caption(f"Gross exposure {s['gross']:.2f}×")
    with right:
        st.markdown("**Recent fills vs the backtest's expected price**")
        st.dataframe(fills_table(od), hide_index=True, use_container_width=True)
