"""Charts: Plotly index candles (Kite-first, Yahoo fallback) + TV helpers."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import pandas as pd

# Last fetch meta for UI badge (kite vs yahoo)
LAST_OHLC_META: dict[str, Any] = {}

# label, TradingView cash symbol (open link), Yahoo ticker, TV embed-safe ETF/index
INDEX_CHARTS = [
    ("Nifty 50", "NSE:NIFTY", "^NSEI", "NSE:NIFTYBEES"),
    ("Bank Nifty", "NSE:BANKNIFTY", "^NSEBANK", "NSE:BANKBEES"),
    ("Sensex", "BSE:SENSEX", "^BSESN", "BSE:SENSEX"),
    ("Fin Nifty", "NSE:FINNIFTY", None, "NSE:BANKBEES"),
    ("Midcap 100", "NSE:NIFTYMIDCAP100", "^NSEMDCP50", "NSE:NIFTYBEES"),
    ("Nifty IT", "NSE:NIFTYIT", "^CNXIT", "NSE:ITBEES"),
    ("Nifty Pharma", "NSE:NIFTYPHARMA", "^CNXPHARMA", "NSE:PHARMABEES"),
    ("Nifty Auto", "NSE:NIFTYAUTO", "^CNXAUTO", "NSE:AUTOBEES"),
    ("Nifty Metal", "NSE:NIFTYMETAL", "^CNXMETAL", "NSE:METAL"),
    ("Nifty Energy", "NSE:NIFTYENERGY", "^CNXENERGY", "NSE:ENERGY"),
]


def _cfg(obj: dict) -> str:
    return json.dumps(obj, separators=(",", ":"))


def tv_advanced(symbol: str, height: int = 360, interval: str = "5") -> str:
    """Iframe chart embed (avoids advanced-widget popups on restricted indices)."""
    enc = quote(symbol, safe="")
    src = (
        "https://s.tradingview.com/widgetembed/"
        f"?symbol={enc}&interval={interval}&theme=dark&style=1"
        "&timezone=Asia%2FKolkata&locale=in&toolbarbg=0b1220"
        "&hideideas=1&hidesidetoolbar=1&symboledit=0&withdateranges=0"
        "&hidevolume=0&support_host=https://www.tradingview.com"
    )
    return f"""
<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8"/>
  <style>
    html, body {{ margin:0; padding:0; background:#0b1220; overflow:hidden; }}
    iframe {{ border:0; width:100%; height:{height}px; display:block; }}
  </style>
</head>
<body>
  <iframe src="{src}" title="{symbol}" allowtransparency="true" scrolling="no"></iframe>
</body>
</html>
"""


def tv_mini(symbol: str, height: int = 170) -> str:
    cfg = _cfg(
        {
            "symbol": symbol,
            "width": "100%",
            "height": height,
            "locale": "in",
            "dateRange": "1D",
            "colorTheme": "dark",
            "isTransparent": True,
            "autosize": False,
            "largeChartUrl": "",
        }
    )
    return f"""
<!DOCTYPE html>
<html><head><meta charset="utf-8"/><style>
html,body{{margin:0;padding:0;background:transparent}}
</style></head><body>
<div class="tradingview-widget-container" style="height:{height}px;width:100%">
  <div class="tradingview-widget-container__widget"></div>
  <script type="text/javascript"
    src="https://s3.tradingview.com/external-embedding/embed-widget-mini-symbol-overview.js" async>
    {cfg}
  </script>
</div>
</body></html>
"""


def tv_ticker_tape() -> str:
    cfg = _cfg(
        {
            "symbols": [
                {"proName": "NSE:NIFTYBEES", "title": "NIFTY ETF"},
                {"proName": "NSE:BANKBEES", "title": "BANK ETF"},
                {"proName": "BSE:SENSEX", "title": "SENSEX"},
                {"proName": "NSE:ITBEES", "title": "IT ETF"},
                {"proName": "NSE:GOLDBEES", "title": "GOLD ETF"},
            ],
            "showSymbolLogo": True,
            "colorTheme": "dark",
            "isTransparent": True,
            "displayMode": "adaptive",
            "locale": "in",
        }
    )
    return f"""
<!DOCTYPE html>
<html><head><meta charset="utf-8"/><style>
html,body{{margin:0;padding:0;background:#0b1220}}
</style></head><body>
<div class="tradingview-widget-container">
  <div class="tradingview-widget-container__widget"></div>
  <script type="text/javascript"
    src="https://s3.tradingview.com/external-embedding/embed-widget-ticker-tape.js" async>
    {cfg}
  </script>
</div>
</body></html>
"""


def fetch_index_ohlc(
    yahoo_symbol: str,
    interval: str = "5m",
    period: str = "5d",
    last_session_only: bool = True,
) -> pd.DataFrame:
    """OHLC with Kite-first (undelayed), Yahoo fallback. Sets LAST_OHLC_META."""
    global LAST_OHLC_META
    try:
        import streamlit as st

        @st.cache_data(ttl=45, show_spinner=False)
        def _cached(sym: str, iv: str, per: str, last_only: bool):
            return _fetch_prefer_kite_then_yahoo(sym, iv, per, last_only)

        df, meta = _cached(yahoo_symbol, interval, period, last_session_only)
        LAST_OHLC_META.clear()
        LAST_OHLC_META.update(meta or {})
        return df
    except Exception:
        df, meta = _fetch_prefer_kite_then_yahoo(
            yahoo_symbol, interval, period, last_session_only
        )
        LAST_OHLC_META.clear()
        LAST_OHLC_META.update(meta or {})
        return df


def _fetch_prefer_kite_then_yahoo(
    yahoo_symbol: str,
    interval: str,
    period: str,
    last_session_only: bool,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    try:
        from kite_feed import fetch_index_ohlc_prefer_kite
    except ImportError:
        from phone_desk.kite_feed import fetch_index_ohlc_prefer_kite

    df_k, meta = fetch_index_ohlc_prefer_kite(
        yahoo_symbol,
        interval=interval,
        period=period,
        last_session_only=last_session_only,
    )
    if df_k is not None and not df_k.empty and meta.get("ok"):
        return df_k, {**meta, "feed": "KITE"}
    df_y = _fetch_index_ohlc_uncached(yahoo_symbol, interval, period, last_session_only)
    return df_y, {
        "ok": not df_y.empty,
        "source": "yahoo_delayed",
        "feed": "YAHOO",
        "kite_reason": meta.get("reason") or meta.get("kiteconnect_error"),
    }


def _fetch_index_ohlc_uncached(
    yahoo_symbol: str,
    interval: str = "5m",
    period: str = "5d",
    last_session_only: bool = True,
) -> pd.DataFrame:
    import yfinance as yf

    raw = yf.download(
        yahoo_symbol,
        period=period,
        interval=interval,
        progress=False,
        auto_adjust=False,
        threads=False,
    )
    if raw is None or raw.empty:
        return pd.DataFrame()

    if isinstance(raw.columns, pd.MultiIndex):
        raw = raw.copy()
        raw.columns = [str(c[0]) for c in raw.columns]

    cols = {str(c).title(): c for c in raw.columns}
    need = ["Open", "High", "Low", "Close"]
    if not all(k in cols for k in need):
        # already title-cased
        if not all(k in raw.columns for k in need):
            return pd.DataFrame()
        frame = raw[need].copy()
    else:
        frame = raw[[cols[k] for k in need]].copy()
        frame.columns = need

    frame = frame.apply(pd.to_numeric, errors="coerce").dropna()
    if frame.empty:
        return pd.DataFrame()

    # Drop impossible OHLC rows
    frame = frame[
        (frame["High"] >= frame["Low"])
        & (frame["High"] >= frame[["Open", "Close"]].max(axis=1) * 0.999)
        & (frame["Low"] <= frame[["Open", "Close"]].min(axis=1) * 1.001)
    ]

    out = frame.reset_index()
    ts = out.columns[0]
    out = out.rename(columns={ts: "Date"})
    out["Date"] = pd.to_datetime(out["Date"], utc=True).dt.tz_convert("Asia/Kolkata")

    if last_session_only and not out.empty:
        last_day = out["Date"].dt.date.max()
        out = out[out["Date"].dt.date == last_day].copy()

    out["Label"] = out["Date"].dt.strftime("%H:%M")
    return out.reset_index(drop=True)


def plotly_candles(df: pd.DataFrame, title: str) -> Any:
    import plotly.graph_objects as go

    if df is None or df.empty:
        fig = go.Figure()
        fig.update_layout(
            title=f"{title} — no data",
            template="plotly_white",
            height=380,
            paper_bgcolor="#ffffff",
            plot_bgcolor="#f3f6fa",
            font=dict(family="DM Sans, sans-serif", color="#1b2433"),
        )
        return fig

    x = df["Label"] if "Label" in df.columns else df["Date"]
    fig = go.Figure(
        data=[
            go.Candlestick(
                x=x,
                open=df["Open"],
                high=df["High"],
                low=df["Low"],
                close=df["Close"],
                name=title,
                increasing_line_color="#0c9a6a",
                decreasing_line_color="#d13b55",
                increasing_fillcolor="#0c9a6a",
                decreasing_fillcolor="#d13b55",
            )
        ]
    )
    # category axis removes overnight/weekend gaps that look like broken spikes
    session = ""
    if "Date" in df.columns and len(df):
        session = pd.Timestamp(df["Date"].iloc[-1]).strftime("%d %b %Y")
    fig.update_layout(
        title=f"{title} · {session}" if session else title,
        template="plotly_white",
        height=400,
        margin=dict(l=8, r=8, t=44, b=8),
        paper_bgcolor="#ffffff",
        plot_bgcolor="#f3f6fa",
        xaxis_rangeslider_visible=False,
        xaxis=dict(type="category", tickangle=-45, nticks=12, gridcolor="#e4ebf3", color="#5c6b7c"),
        yaxis=dict(side="right", gridcolor="#e4ebf3", color="#5c6b7c"),
        font=dict(family="DM Sans, sans-serif", color="#1b2433", size=12),
        showlegend=False,
    )
    return fig


def tv_open_link(symbol: str) -> str:
    return f"https://www.tradingview.com/chart/?symbol={quote(symbol, safe='')}"
