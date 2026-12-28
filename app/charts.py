"""
app/charts.py
─────────────
Plotly figure builders for the dashboard.

Pure functions — no Streamlit imports, no side effects — so they can be unit
tested without executing the dashboard script.

Public API
──────────
  get_regime_spans(df)                  → list[dict]
  build_candlestick(df_plot, ticker)    → go.Figure
  build_equity_chart(equity, bh, ticker)→ go.Figure
  style_summary(df)                     → pandas Styler
  REGIME_FILL                           — {regime: rgba fill}
"""

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from pipeline.download import TICKER_LABELS
from strategy.exits    import RECOMMENDED_LADDER

REGIME_FILL = {
    "Bull":    "rgba(0,201,106,0.10)",
    "Bear":    "rgba(224,53,53,0.13)",
    "Neutral": "rgba(150,150,150,0.06)",
}


def get_regime_spans(df: pd.DataFrame) -> list:
    """
    Consolidate consecutive same-regime bars into (start, end, regime) tuples.
    On the real data regimes flip almost every bar, so ~8.6k bars still give
    thousands of spans; build_candlestick assigns them in one batch.
    """
    if df.empty:
        return []
    spans  = []
    regime = df["Regime"].iloc[0]
    start  = df.index[0]
    for ts, r in zip(df.index[1:], df["Regime"].iloc[1:]):
        if r != regime:
            spans.append({"start": start, "end": ts, "regime": regime})
            regime = r
            start  = ts
    spans.append({"start": start, "end": df.index[-1], "regime": regime})
    return spans


def build_candlestick(df_plot: pd.DataFrame, ticker: str) -> go.Figure:
    """
    2-row plotly chart:
      Row 1 (75%): Candlestick + EMA20 + EMA200 + BUY/SELL markers + regime background
      Row 2 (25%): Volume bars coloured by up/down candle

    Default view: last 90 calendar days. Full history available via rangeslider.
    BUY  markers: green triangle at signal transition to LONG (with exit-target hover)
    SELL markers: red triangle at Bear regime flip while previously LONG

    NOTE: Regime bands are layout shapes referenced to row 1's axes
    (xref="x", yref="y domain"), not fig.add_vrect(), which ignores row= and
    bleeds onto the volume subplot. They are assigned in one batch because
    per-shape add_shape calls are quadratic.
    """
    spans = get_regime_spans(df_plot)

    fig = make_subplots(
        rows             = 2,
        cols             = 1,
        shared_xaxes     = True,
        row_heights      = [0.75, 0.25],
        vertical_spacing = 0.02,
        subplot_titles   = ("", ""),
    )

    # ── Regime background (row 1 only) ────────────────────────────────────────
    # Built as plain dicts and assigned once. Calling fig.add_shape per span
    # re-validates every shape already on the figure, so it is quadratic: with
    # the real data's ~5,000 one-or-two-bar regime runs it took minutes.
    # xref "x" / yref "y domain" pin the bands to row 1 of the subplot grid.
    regime_shapes = [
        dict(
            type      = "rect",
            xref      = "x",
            yref      = "y domain",
            x0        = span["start"],
            x1        = span["end"],
            y0        = 0,
            y1        = 1,
            fillcolor = REGIME_FILL.get(span["regime"], REGIME_FILL["Neutral"]),
            line      = dict(width=0),
            layer     = "below",
        )
        for span in spans
    ]
    fig.update_layout(shapes=regime_shapes)

    # ── Candlestick ───────────────────────────────────────────────────────────
    fig.add_trace(go.Candlestick(
        x      = df_plot.index,
        open   = df_plot["Open"],
        high   = df_plot["High"],
        low    = df_plot["Low"],
        close  = df_plot["Close"],
        name   = "Price",
        increasing_line_color = "#26a69a",
        decreasing_line_color = "#ef5350",
        whiskerwidth = 0.3,
    ), row=1, col=1)

    # ── EMA20 & EMA200 ────────────────────────────────────────────────────────
    fig.add_trace(go.Scatter(
        x    = df_plot.index,
        y    = df_plot["EMA20"],
        mode = "lines",
        name = "EMA 20",
        line = dict(color="#f5a623", width=1.2, dash="dot"),
    ), row=1, col=1)

    fig.add_trace(go.Scatter(
        x    = df_plot.index,
        y    = df_plot["EMA200"],
        mode = "lines",
        name = "EMA 200",
        line = dict(color="#7b68ee", width=1.5),
    ), row=1, col=1)

    # ── BUY markers ───────────────────────────────────────────────────────────
    if "Signal" in df_plot.columns:
        buy_mask = (df_plot["Signal"] == "LONG") & (df_plot["Signal"].shift(1) != "LONG")
        df_buy   = df_plot[buy_mask]
        if not df_buy.empty:
            custom_buy = []
            for _, row in df_buy.iterrows():
                ep      = row["Close"]
                targets = "<br>".join(
                    f"  +{t['gain_pct']}% → ${ep * (1 + t['gain_pct'] / 100):,.0f}"
                    f" (sell {int(t['sell_fraction'] * 100)}%)"
                    for t in RECOMMENDED_LADDER
                )
                custom_buy.append(
                    f"Entry: ${ep:,.2f}<br>Exit targets:<br>{targets}"
                    f"<br>Stop loss: ${ep * 0.95:,.2f} (−5% trailing)"
                )
            fig.add_trace(go.Scatter(
                x             = df_buy.index,
                y             = df_buy["Low"] * 0.995,
                mode          = "markers",
                name          = "BUY",
                marker        = dict(
                    symbol = "triangle-up",
                    size   = 10,
                    color  = "#00c96a",
                    line   = dict(color="#00c96a", width=1),
                ),
                customdata    = custom_buy,
                hovertemplate = "<b>🟢 BUY SIGNAL</b><br>%{customdata}<extra></extra>",
                showlegend    = False,
            ), row=1, col=1)

    # ── SELL markers ──────────────────────────────────────────────────────────
    # Track "in a long run" with a forward pass so σ-gated NEUTRAL bars between
    # a BUY and a Bear flip don't break the exit detection (C4 fix).
    if "Regime" in df_plot.columns and "Signal" in df_plot.columns:
        _in_long = False
        _in_long_list = []
        for _sig, _reg in zip(df_plot["Signal"], df_plot["Regime"]):
            if _sig == "LONG":
                _in_long = True
            elif _reg == "Bear":
                _in_long = False
            _in_long_list.append(_in_long)
        _in_long_s = pd.Series(_in_long_list, index=df_plot.index)

        sell_mask = (
            (df_plot["Regime"] == "Bear") &
            (df_plot["Regime"].shift(1) != "Bear") &
            _in_long_s.shift(1).fillna(False)
        )
        df_sell = df_plot[sell_mask]
        if not df_sell.empty:
            custom_sell = [
                f"Exit price: ${row['Close']:,.2f}"
                for _, row in df_sell.iterrows()
            ]
            fig.add_trace(go.Scatter(
                x             = df_sell.index,
                y             = df_sell["High"] * 1.005,
                mode          = "markers",
                name          = "SELL",
                marker        = dict(
                    symbol = "triangle-down",
                    size   = 10,
                    color  = "#ef4444",
                    line   = dict(color="#ef4444", width=1),
                ),
                customdata    = custom_sell,
                hovertemplate = "<b>🔴 EXIT — Bear Regime</b><br>%{customdata}<extra></extra>",
                showlegend    = False,
            ), row=1, col=1)

    # ── Volume bars ───────────────────────────────────────────────────────────
    vol_colors = [
        "#26a69a" if c >= o else "#ef5350"
        for o, c in zip(df_plot["Open"], df_plot["Close"])
    ]
    fig.add_trace(go.Bar(
        x            = df_plot.index,
        y            = df_plot["Volume"],
        name         = "Volume",
        marker_color = vol_colors,
        opacity      = 0.7,
        showlegend   = False,
    ), row=2, col=1)

    # ── 90-day default range (floor: first available bar) ────────────────────
    range_end   = df_plot.index[-1]
    range_start = max(df_plot.index[0], range_end - pd.Timedelta(days=90))

    # ── Layout ────────────────────────────────────────────────────────────────
    fig.update_layout(
        xaxis_rangeslider_visible   = True,
        xaxis_rangeslider_thickness = 0.04,
        height        = 580,
        paper_bgcolor = "rgba(0,0,0,0)",
        plot_bgcolor  = "rgba(0,0,0,0)",
        font          = dict(color="#e0e0e0"),
        legend        = dict(
            orientation = "h",
            yanchor     = "bottom",
            y           = 1.02,
            xanchor     = "left",
            x           = 0,
            font        = dict(size=10),
        ),
        margin = dict(l=10, r=10, t=50, b=10),
        xaxis  = dict(range=[range_start, range_end]),
    )
    fig.update_xaxes(
        showgrid       = True,
        gridcolor      = "#222",
        gridwidth      = 0.5,
        showspikes     = True,
        spikecolor     = "#555",
        spikethickness = 1,
    )
    fig.update_yaxes(showgrid=True,  gridcolor="#222", gridwidth=0.5, row=1, col=1)
    fig.update_yaxes(showgrid=False, row=2, col=1)

    # ── Regime legend annotations ─────────────────────────────────────────────
    for regime, color in [("Bull", "#00c96a"), ("Bear", "#e03535"), ("Neutral", "#888")]:
        fig.add_annotation(
            text      = f"■ {regime}",
            xref      = "paper",
            yref      = "paper",
            x         = {"Bull": 0.70, "Bear": 0.80, "Neutral": 0.90}[regime],
            y         = 1.04,
            showarrow = False,
            font      = dict(color=color, size=11),
        )

    return fig


def build_equity_chart(equity: pd.Series, bh: pd.Series, ticker: str) -> go.Figure:
    """Strategy equity vs buy-and-hold."""
    label = TICKER_LABELS.get(ticker, ticker)
    fig   = go.Figure()

    fig.add_trace(go.Scatter(
        x    = equity.index,
        y    = equity.values,
        mode = "lines",
        name = "Strategy",
        line = dict(color="#00c96a", width=2),
        fill = "tozeroy",
        fillcolor = "rgba(0,201,106,0.06)",
    ))
    fig.add_trace(go.Scatter(
        x    = bh.index,
        y    = bh.values,
        mode = "lines",
        name = f"Buy & Hold {label}",
        line = dict(color="#7b68ee", width=1.5, dash="dash"),
    ))
    fig.update_layout(
        title        = "Portfolio Equity vs Buy & Hold",
        height       = 380,
        paper_bgcolor = "rgba(0,0,0,0)",
        plot_bgcolor  = "rgba(0,0,0,0)",
        font          = dict(color="#e0e0e0"),
        yaxis_title   = "Portfolio Value ($)",
        xaxis_title   = "Date",
        legend        = dict(x=0.01, y=0.99),
        margin        = dict(l=10, r=10, t=40, b=10),
    )
    fig.update_xaxes(showgrid=True, gridcolor="#222")
    fig.update_yaxes(showgrid=True, gridcolor="#222")
    return fig


def style_summary(df: pd.DataFrame):
    """Colour the Bull/Bear rows of the regime state summary table."""
    def row_color(row):
        base = "background-color:#141420; color:#e0e0e0;"
        if row["Label"] == "Bull":
            return [base + "color:#00c96a;"] + [base] * (len(row) - 1)
        if row["Label"] == "Bear":
            return [base + "color:#e03535;"] + [base] * (len(row) - 1)
        return [base] * len(row)

    return (
        df.style
        .apply(row_color, axis=1)
        .format({
            "Mean_Return": "{:.5f}",
            "Volatility":  "{:.5f}",
            "Avg_Range":   "{:.5f}",
        })
        .set_properties(**{"font-size": "12px"})
    )
