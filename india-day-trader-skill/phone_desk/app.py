"""India Trade Desk — live charts, BUY/SELL boards, alerts, prompt/voice."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from boards import (
    arm_position,
    build_segment_boards,
    build_sell_board,
    check_entry_notifications,
    load_call_history,
    load_quotes,
    quiet_refresh_symbols,
    refresh_quotes_kite_first,
    refresh_quotes_yahoo,
    today_watchlist_view,
    try_toast,
)
from charts import (
    INDEX_CHARTS,
    LAST_OHLC_META,
    fetch_index_ohlc,
    plotly_candles,
    tv_open_link,
)
from kite_feed import (
    feed_status as kite_feed_status,
    refresh_all_kiteconnect,
    save_credentials as kite_save_credentials,
)
from call_analysis import build_analysis_report
from index_options_scanner import (
    SCAN_CATALOG as IDX_OPT_SCANS,
    load_index_options_wl,
    load_signal_log,
    scan_index_options,
)
from index_strategy import load_index_strategy, run_index_strategy
from paper_trading import (
    PLATFORMS as PAPER_PLATFORMS,
    close_position as paper_close_position,
    execute_idea as paper_execute_idea,
    load_config as paper_load_config,
    mark_positions as paper_mark_positions,
    reset_book as paper_reset_book,
    save_config as paper_save_config,
    summary as paper_summary,
    test_connection as paper_test_connection,
)
from market_brief import build_market_brief, format_brief_html, load_market_brief
from options_engine import UNDERLYINGS, scan_all_options
from orchestrator import SKILL_CATALOG, run_prompt
from screener_engine import (
    SCREEN_CATALOG,
    clear_scanner_watchlist,
    load_last_screener,
    load_scanner_watchlist,
    push_hits_to_watchlist,
    remove_from_scanner_watchlist,
    run_screener,
)

ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"

st.set_page_config(
    page_title="India Trade Desk",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
<style>
  @import url('https://fonts.googleapis.com/css2?family=DM+Sans:ital,opsz,wght@0,9..40,400;0,9..40,500;0,9..40,600;0,9..40,700;1,9..40,400&family=IBM+Plex+Mono:wght@400;500;600&display=swap');

  :root {
    --bg: #f3f6fa;
    --bg-elev: #ffffff;
    --bg-soft: #eaf0f6;
    --panel: #ffffff;
    --line: #d5dee9;
    --line-soft: #e4ebf3;
    --text: #1b2433;
    --muted: #5c6b7c;
    --teal: #0c9a6a;
    --teal-dim: rgba(12,154,106,0.12);
    --rose: #d13b55;
    --rose-dim: rgba(209,59,85,0.10);
    --sky: #1769d3;
    --sky-dim: rgba(23,105,211,0.10);
    --amber: #b87512;
    --amber-dim: rgba(184,117,18,0.12);
    --ink: #0f172a;
  }

  .stApp {
    background:
      radial-gradient(900px 420px at 8% -8%, rgba(23,105,211,0.08), transparent 55%),
      radial-gradient(700px 380px at 92% 0%, rgba(12,154,106,0.06), transparent 50%),
      linear-gradient(180deg, #eef3f8 0%, var(--bg) 42%, #f7f9fc 100%);
    color: var(--text);
  }
  html, body, [class*="css"], .stMarkdown, .stText, p, label {
    font-family: 'DM Sans', system-ui, sans-serif !important;
  }
  .block-container {
    padding-top: 1.1rem; padding-bottom: 2.4rem; max-width: 1120px;
  }
  header[data-testid="stHeader"] { background: rgba(243,246,250,0.88); backdrop-filter: blur(10px); }
  [data-testid="stToolbar"] { visibility: hidden; height: 0; }
  [data-testid="stSidebar"] { display: none; }
  #MainMenu, footer { visibility: hidden; }

  .hero {
    position: relative; overflow: hidden;
    background: linear-gradient(145deg, #ffffff 0%, #f1f6fb 100%);
    border: 1px solid var(--line);
    border-radius: 18px;
    padding: 1.25rem 1.35rem 1.15rem;
    color: var(--text);
    margin-bottom: 0.85rem;
    box-shadow: 0 10px 28px rgba(20,40,70,0.06);
  }
  .hero::before {
    content: ""; position: absolute; inset: 0 auto 0 0; width: 4px;
    background: linear-gradient(180deg, var(--teal), var(--sky));
  }
  .hero-brand {
    font-size: 0.72rem; font-weight: 700; letter-spacing: 0.14em; text-transform: uppercase;
    color: var(--sky); margin: 0 0 0.35rem;
  }
  .hero h1 {
    margin: 0; font-size: 1.72rem; font-weight: 700; letter-spacing: -0.02em;
    color: var(--ink);
  }
  .hero-sub { margin: 0.45rem 0 0; color: var(--muted); font-size: 0.9rem; line-height: 1.45; }
  .hero-pills { margin: 0.7rem 0 0; display: flex; flex-wrap: wrap; gap: 0.35rem; align-items: center; }
  .hero-ticks {
    margin: 0.85rem 0 0; display: grid; grid-template-columns: repeat(3, 1fr); gap: 0.55rem;
  }
  @media (max-width: 720px) {
    .hero-ticks { grid-template-columns: 1fr; }
    .hero h1 { font-size: 1.4rem; }
  }
  .tick {
    background: var(--bg-soft);
    border: 1px solid var(--line-soft);
    border-radius: 12px; padding: 0.55rem 0.7rem;
  }
  .tick-label { font-size: 0.68rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.08em; }
  .tick-val {
    font-family: 'IBM Plex Mono', monospace; font-size: 1.15rem; font-weight: 600;
    color: var(--ink); margin-top: 0.15rem;
  }
  .src-line { margin: 0.55rem 0 0; font-size: 0.78rem; color: var(--muted); }

  .brief-wrap {
    background: var(--panel); border: 1px solid var(--line); border-radius: 14px;
    padding: 0.95rem 1.05rem; margin: 0.55rem 0 0.75rem;
    box-shadow: 0 4px 16px rgba(20,40,70,0.04);
  }
  .brief-title {
    font-size: 0.72rem; font-weight: 700; letter-spacing: 0.12em; text-transform: uppercase;
    color: var(--sky); margin-bottom: 0.35rem;
  }
  .brief-headline {
    font-size: 1.05rem; font-weight: 700; color: var(--ink); margin: 0 0 0.4rem; line-height: 1.35;
  }
  .brief-body { font-size: 0.9rem; color: var(--text); line-height: 1.5; margin: 0 0 0.45rem; }
  .brief-bullets { margin: 0.2rem 0 0; padding-left: 1.1rem; color: var(--text); font-size: 0.88rem; line-height: 1.55; }
  .brief-bullets li { margin: 0.18rem 0; }
  .brief-meta { margin-top: 0.55rem; font-size: 0.74rem; color: var(--muted); }
  .brief-chapter {
    margin: 0.65rem 0 0.35rem; padding-top: 0.45rem;
    border-top: 1px solid var(--line-soft);
  }
  .brief-chapter:first-of-type { border-top: none; padding-top: 0.15rem; }
  .brief-chapter-title {
    font-size: 0.78rem; font-weight: 700; letter-spacing: 0.04em;
    color: var(--ink); margin: 0 0 0.25rem;
  }
  .chip-row { display: flex; flex-wrap: wrap; gap: 0.4rem; margin: 0.4rem 0 0.55rem; }
  .chip {
    display: inline-flex; align-items: center; gap: 0.3rem;
    background: var(--bg-soft); border: 1px solid var(--line);
    border-radius: 999px; padding: 0.26rem 0.62rem;
    font-size: 0.74rem; font-weight: 600; color: var(--text);
    font-family: 'IBM Plex Mono', monospace;
  }
  .chip.up { color: var(--teal); border-color: rgba(12,154,106,0.3); background: var(--teal-dim); }
  .chip.dn { color: var(--rose); border-color: rgba(209,59,85,0.3); background: var(--rose-dim); }
  .chip.flat { color: var(--muted); }

  .seg-label {
    font-size: 0.72rem; font-weight: 650; letter-spacing: 0.12em; text-transform: uppercase;
    color: var(--sky); margin: 0.15rem 0 0.35rem;
  }
  .prem-grid {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 0.55rem; margin: 0.35rem 0 0.85rem;
  }
  @media (max-width: 800px) {
    .prem-grid { grid-template-columns: 1fr; }
  }
  .prem-card {
    background: linear-gradient(160deg, #ffffff 0%, #f4f8fc 100%);
    border: 1px solid var(--line); border-radius: 14px; padding: 0.85rem 0.9rem;
    box-shadow: 0 6px 18px rgba(20,40,70,0.05);
  }
  .prem-card.ce { border-top: 3px solid var(--teal); }
  .prem-card.pe { border-top: 3px solid var(--rose); }
  .prem-card.sell { border-top: 3px solid var(--amber); }
  .prem-top {
    display: flex; justify-content: space-between; align-items: baseline; gap: 0.4rem;
    font-family: 'IBM Plex Mono', monospace; font-weight: 650;
  }
  .prem-side { font-size: 0.95rem; }
  .prem-strike { font-size: 1.25rem; color: var(--ink); }
  .prem-meta { margin-top: 0.35rem; font-size: 0.78rem; color: var(--muted); line-height: 1.35; }
  .prem-row {
    display: flex; justify-content: space-between; margin-top: 0.45rem;
    font-family: 'IBM Plex Mono', monospace; font-size: 0.82rem;
  }
  .prem-empty {
    border: 1px dashed var(--line); border-radius: 14px; padding: 1rem;
    color: var(--muted); text-align: center; margin: 0.35rem 0 0.85rem;
  }

  .pill {
    display: inline-flex; align-items: center; gap: 0.25rem;
    padding: 0.22rem 0.6rem; border-radius: 999px;
    font-size: 0.7rem; font-weight: 650; letter-spacing: 0.02em;
    border: 1px solid transparent;
  }
  .pill-buy { background: var(--teal-dim); color: var(--teal); border-color: rgba(12,154,106,0.28); }
  .pill-sell { background: var(--rose-dim); color: var(--rose); border-color: rgba(209,59,85,0.28); }
  .pill-live { background: var(--sky-dim); color: var(--sky); border-color: rgba(23,105,211,0.28); }
  .pill-amber { background: var(--amber-dim); color: var(--amber); border-color: rgba(184,117,18,0.28); }

  .card {
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: 14px; padding: 0.95rem 1.05rem; margin: 0.5rem 0;
    color: var(--text);
    box-shadow: 0 4px 14px rgba(20,40,70,0.04);
    transition: border-color 0.15s ease;
  }
  .card.buy { border-left: 4px solid var(--teal); }
  .card.sell { border-left: 4px solid var(--rose); }
  .card.opt { border-left: 4px solid var(--sky); }
  .card.fb { border-left: 4px solid var(--amber); background: #fffaf0; }
  .card.wait { border-left: 4px solid #94a3b8; }
  .card.form { border-left: 4px solid var(--amber); }
  .card.gap { border-left: 4px solid #a78b6c; opacity: 0.95; }
  .sym {
    font-size: 1.15rem; font-weight: 650; font-family: 'IBM Plex Mono', monospace;
    letter-spacing: -0.02em; display: flex; flex-wrap: wrap; gap: 0.4rem; align-items: center;
    color: var(--ink);
  }
  .row { margin: 0.28rem 0; font-size: 0.9rem; line-height: 1.4; }
  .label { color: var(--muted); font-weight: 560; margin-right: 0.2rem; }
  .ok { color: var(--teal); font-weight: 700; }
  .bad { color: var(--rose); font-weight: 700; }
  .muted { color: var(--muted); font-size: 0.8rem; }

  .section-head {
    margin: 0.9rem 0 0.35rem; padding-bottom: 0.35rem;
    border-bottom: 1px solid var(--line-soft);
  }
  .section-head h3, .section-head h4 {
    margin: 0; font-size: 1.05rem; font-weight: 650; letter-spacing: -0.01em; color: var(--ink);
  }
  .status-bar {
    display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap;
    padding: 0.45rem 0.75rem; margin: 0.35rem 0 0.75rem;
    background: var(--bg-soft); border: 1px solid var(--line-soft);
    border-radius: 10px; font-size: 0.82rem; color: var(--muted);
  }
  .dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; }
  .dot-on { background: var(--teal); box-shadow: 0 0 6px rgba(12,154,106,0.4); }
  .dot-off { background: #94a3b8; }

  div.stButton > button {
    width: 100%; min-height: 2.65rem; border-radius: 11px; font-weight: 650;
    border: 1px solid var(--line) !important;
    background: linear-gradient(180deg, #ffffff 0%, #f2f6fa 100%) !important;
    color: var(--text) !important;
    transition: border-color 0.15s ease, transform 0.1s ease;
  }
  div.stButton > button:hover {
    border-color: rgba(23,105,211,0.45) !important;
    transform: translateY(-1px);
  }
  div.stButton > button[kind="primary"],
  div.stButton > button[data-testid="baseButton-primary"] {
    background: linear-gradient(180deg, #0e8a5f 0%, #0c9a6a 100%) !important;
    border-color: rgba(12,154,106,0.45) !important;
    color: #ffffff !important;
  }
  div[data-testid="stLinkButton"] a {
    border-radius: 11px !important; font-weight: 600 !important;
    border: 1px solid var(--line) !important;
    background: var(--sky-dim) !important;
    color: var(--sky) !important;
  }
  .stTabs [data-baseweb="tab-list"] {
    gap: 0.35rem; background: transparent; border-bottom: 1px solid var(--line-soft);
    padding-bottom: 0.35rem;
  }
  .stTabs [data-baseweb="tab"] {
    background: var(--bg-elev); border: 1px solid var(--line-soft);
    border-radius: 10px; color: var(--muted); padding: 0.45rem 0.9rem;
    font-weight: 560;
  }
  .stTabs [aria-selected="true"] {
    background: var(--sky-dim) !important; color: var(--sky) !important;
    border-color: rgba(23,105,211,0.35) !important;
  }
  div[data-testid="stRadio"] > div {
    gap: 0.4rem; background: var(--bg-soft);
    border: 1px solid var(--line-soft); border-radius: 14px; padding: 0.35rem;
  }
  div[data-testid="stRadio"] label {
    background: transparent !important; border-radius: 10px !important;
    padding: 0.45rem 0.85rem !important; border: 1px solid transparent !important;
  }
  div[data-baseweb="select"] > div, .stTextInput input, .stNumberInput input, textarea {
    background: var(--bg-elev) !important; border-color: var(--line) !important;
    color: var(--text) !important; border-radius: 10px !important;
  }
  [data-testid="stMetric"] {
    background: var(--panel); border: 1px solid var(--line); border-radius: 12px;
    padding: 0.65rem 0.85rem;
  }
  [data-testid="stMetricLabel"] { color: var(--muted) !important; }
  [data-testid="stMetricValue"] { color: var(--ink) !important; font-family: 'IBM Plex Mono', monospace; }
  .stExpander {
    background: var(--panel) !important; border: 1px solid var(--line) !important;
    border-radius: 12px !important;
  }
  .stAlert { border-radius: 12px !important; }
  hr { border-color: var(--line-soft) !important; }
</style>
""",
    unsafe_allow_html=True,
)

# ---- Hero ----
q = load_quotes()
nifty = (q.get("quotes") or {}).get("NSE:NIFTY 50", {}).get("last_price")
bank = (q.get("quotes") or {}).get("NSE:NIFTY BANK", {}).get("last_price")
sensex = (q.get("quotes") or {}).get("BSE:SENSEX", {}).get("last_price")


def _fmt_px(v):
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return "—"


st.markdown(
    f"""
<div class="hero">
  <div class="hero-brand">India · Day trading desk</div>
  <h1>India Trade Desk</h1>
  <p class="hero-sub">Start with <b>Equity</b> or <b>Index options</b> · Screener &amp; refresh tools below</p>
  <div class="hero-ticks">
    <div class="tick"><div class="tick-label">Nifty 50</div><div class="tick-val">{_fmt_px(nifty)}</div></div>
    <div class="tick"><div class="tick-label">Bank Nifty</div><div class="tick-val">{_fmt_px(bank)}</div></div>
    <div class="tick"><div class="tick-label">Sensex</div><div class="tick-val">{_fmt_px(sensex)}</div></div>
  </div>
  <p class="src-line">Quotes · <b>{q.get('source','—')}</b> · Kite-first (undelayed) when synced</p>
</div>
""",
    unsafe_allow_html=True,
)

_ks = kite_feed_status()
_ks_ok = str(_ks.get("source") or "").startswith("kite") or bool(_ks.get("kiteconnect"))
st.markdown(
    f"""
<div class="status-bar">
  <span class="pill {'pill-live' if _ks_ok else 'pill-amber'}">{'KITE LIVE' if _ks_ok else 'YAHOO / WAIT KITE'}</span>
  {_ks.get('message') or '—'}
</div>
""",
    unsafe_allow_html=True,
)

# ---- Daily market wrap (pre + post) ----
_brief = load_market_brief()
if not _brief:
    with st.spinner("Building market wrap…"):
        _brief = build_market_brief()
_brief_html = format_brief_html(_brief)
if _brief_html:
    st.markdown(_brief_html, unsafe_allow_html=True)
_bc1, _bc2 = st.columns([1, 1])
with _bc1:
    if st.button("Refresh market wrap", key="btn_refresh_brief", use_container_width=True):
        build_market_brief()
        st.rerun()
with _bc2:
    st.caption(f"Session: {(_brief or {}).get('phase', '—')} · pre-market overnight + post-market why-moved")


# ---- 1) Primary focus: Equity | Index Option | Scanner ----
st.markdown('<p class="seg-label">Choose page</p>', unsafe_allow_html=True)
_pages = ["Equity", "Index Option", "Scanner"]
# Old session values (e.g. "Paper trading") break the radio — reset to Equity
if st.session_state.get("desk_segment") not in _pages:
    st.session_state.desk_segment = "Equity"
segment = st.radio(
    "Desk segment",
    _pages,
    horizontal=True,
    label_visibility="collapsed",
    key="desk_segment",
)
is_options = segment == "Index Option"
is_screener = segment == "Scanner"
is_paper = False  # MegaBull lives inside Index Option

if "last_result" not in st.session_state:
    st.session_state.last_result = None
if "flash_alerts" not in st.session_state:
    st.session_state.flash_alerts = []
if "options_scan" not in st.session_state:
    st.session_state.options_scan = None
if "quote_tick" not in st.session_state:
    st.session_state.quote_tick = 0

# ---- 2) Segment focus panels ----
if is_screener:
    st.markdown(
        """
<div class="status-bar">
  <span class="pill pill-amber">Scanner</span>
  Equity scanner ideas · copy into Equity Watchlist Buy when ready
</div>
""",
        unsafe_allow_html=True,
    )
elif is_options:
    st.markdown(
        """
<div class="status-bar">
  <span class="pill pill-opt">Index Option</span>
  CE / PE only · R:R ≥ 1:3 · auto 1-lot on MegaBull positions
</div>
""",
        unsafe_allow_html=True,
    )
else:
    st.markdown(
        """
<div class="status-bar">
  <span class="pill pill-buy">Equity</span>
  Buy · Sell · In progress · Completed · MegaBull auto ×100 shares on ENTRY_ZONE
</div>
""",
        unsafe_allow_html=True,
    )

# ---- Index options: premium showcase first ----
if is_options:
    st.markdown(
        """<div class="section-head"><h3>CE / PE tickets · MegaBull live prices</h3></div>""",
        unsafe_allow_html=True,
    )
    st.caption(
        "Entry / SL / TGT are **option premium** from MegaBull live LTP (same as positions). "
        "Index levels are separate. Tap Run CE/PE strategy to refresh."
    )
    _strat_payload = st.session_state.get("index_strategy") or load_index_strategy() or {}
    _strat_ideas = list(_strat_payload.get("ideas") or [])
    # Overlay open MegaBull/paper fills so cards match trade.megabull.in/positions
    _book_pos = {p.get("signal_id"): p for p in (paper_summary().get("positions") or []) if p.get("signal_id")}
    for _idea in _strat_ideas:
        _p = _book_pos.get(_idea.get("signal_id"))
        if not _p:
            continue
        _idea["trading_symbol"] = _p.get("symbol") or _idea.get("trading_symbol")
        _idea["premium_entry"] = _p.get("entry_premium")
        _idea["premium_stop"] = _p.get("premium_stop")
        _idea["premium_target"] = _p.get("premium_target")
        _idea["premium_source"] = "megabull_position"
        _idea["filled"] = True
        if _p.get("expiry"):
            _idea["expiry"] = _p.get("expiry")
    _prem_src = st.session_state.get("idx_opt_scan") or load_index_options_wl()
    _prem_items = (_strat_ideas or _prem_src.get("items") or _prem_src.get("ideas") or [])[:6]
    if _prem_items:
        cards_html = ['<div class="prem-grid">']
        for x in _prem_items:
            side = str(x.get("side") or "")
            action = str(x.get("action") or "")
            cls = "ce" if "CE" in side and action == "BUY" else ("pe" if "PE" in side else "sell")
            sym = x.get("trading_symbol") or x.get("instrument_name") or f"{x.get('underlying')} {x.get('strike')}{side}"
            src = x.get("premium_source") or "estimate"
            src_lbl = "MegaBull fill" if src.startswith("megabull") or x.get("filled") else "live LTP" if src == "megabull_ltp" else "estimate"
            exp_lbl = x.get("expiry_label") or x.get("expiry") or "—"
            cards_html.append(
                f"""
<div class="prem-card {cls}">
  <div class="prem-top">
    <span class="prem-side">{action} {side}</span>
    <span class="prem-strike">{x.get('strike')}</span>
  </div>
  <div class="prem-meta">{sym}</div>
  <div class="prem-meta">exp {exp_lbl} · {src_lbl} · {x.get('pattern') or ''}</div>
  <div class="prem-row"><span>Entry (prem)</span><span class="ok">₹{x.get('premium_entry')}</span></div>
  <div class="prem-row"><span>SL / TGT (prem)</span><span><span class="bad">₹{x.get('premium_stop')}</span> · <span class="ok">₹{x.get('premium_target')}</span></span></div>
  <div class="prem-row"><span>Index entry/SL/TGT</span><span>{_fmt_px(x.get('entry_index') or x.get('spot'))} / {_fmt_px(x.get('stop_index'))} / {_fmt_px(x.get('target_index'))}</span></div>
  <div class="prem-meta">{x.get('stop_structure') or x.get('invalidation') or 'structure S/R'} · 1 lot · spot {_fmt_px(x.get('spot'))}</div>
</div>
"""
            )
        cards_html.append("</div>")
        st.markdown("".join(cards_html), unsafe_allow_html=True)
    else:
        st.markdown(
            '<div class="prem-empty">No CE/PE calls yet — tap <b>Run CE/PE strategy → MegaBull</b>.</div>',
            unsafe_allow_html=True,
        )

# ---- 3) Tools & refresh (secondary) ----
with st.expander("Tools · refresh · scans", expanded=False):
    st.caption("Secondary controls — segment content is primary.")
    t1, t2, t3, t4, t5, t6 = st.columns(6)
    with t1:
        do_full = st.button("Full brief", type="primary")
    with t2:
        do_scan = st.button("Scan")
    with t3:
        do_refresh = st.button("Refresh quotes")
    with t4:
        do_orb = st.button("ORB scan")
    with t5:
        do_kite = st.button("Sync Kite feed")
    with t6:
        auto = st.toggle("Live boards (quiet)", value=True)
    st.markdown(
        f"""
<div class="status-bar">
  <span class="dot {'dot-on' if auto else 'dot-off'}"></span>
  {"Live boards on — Kite-first · charts cache ~45s"
   if auto else
   "Live boards off — tap Sync Kite / Refresh quotes"}
</div>
""",
        unsafe_allow_html=True,
    )
    with st.expander("Kite Connect credentials (undelayed like TradingView)", expanded=False):
        st.caption(
            "Paste daily **access_token** from Kite Connect login (api_key + token). "
            "Or keep using Cursor Kite MCP sync. Token file stays in `trader-in/kite_credentials.json`."
        )
        kk1, kk2 = st.columns(2)
        with kk1:
            kite_api_key = st.text_input("Kite api_key", type="password", key="kite_api_key_in")
        with kk2:
            kite_access = st.text_input("Kite access_token", type="password", key="kite_access_in")
        if st.button("Save Kite credentials", key="save_kite_creds"):
            if kite_api_key and kite_access:
                kite_save_credentials(kite_api_key, kite_access)
                st.success("Saved — use Sync Kite feed")
            else:
                st.error("Both api_key and access_token required")

if do_refresh:
    try:
        refresh_quotes_kite_first(quiet_refresh_symbols())
        st.toast("Quotes refreshed (Kite-first)")
    except Exception as exc:
        st.warning(f"Quote refresh failed: {exc}")

if do_kite:
    try:
        res = refresh_all_kiteconnect()
        if res.get("ok"):
            st.success("Kite Connect sync OK — indexes LTP + 5m candles updated")
            st.rerun()
        else:
            st.warning(
                res.get("error")
                or "No Kite Connect credentials — ask Cursor to sync Kite MCP, or save api_key + access_token above."
            )
            refresh_quotes_kite_first(quiet_refresh_symbols())
    except Exception as exc:
        st.error(f"Kite sync failed: {exc}")

# ---- Charts (collapsed on Equity so watchlists stay visible first) ----
if not is_screener and not is_paper:
    with st.expander(
        "Charts · 5m candles",
        expanded=False,
    ):
        st.caption("Last session · Asia/Kolkata · prefers Kite undelayed candles")
        _chart_rows = INDEX_CHARTS[:3] if is_options else INDEX_CHARTS
        _chart_labels = [row[0] for row in _chart_rows]
        _pick = st.selectbox("Index / sector", _chart_labels, index=0, label_visibility="collapsed")
        name, tv_sym, yahoo_sym, _widget_sym = next(r for r in _chart_rows if r[0] == _pick)
        c_a, c_b = st.columns([3, 1])
        with c_a:
            st.caption(f"{name} · `{tv_sym}`" + (f" · `{yahoo_sym}`" if yahoo_sym else ""))
        with c_b:
            st.link_button("TradingView", tv_open_link(tv_sym), use_container_width=True)
        if yahoo_sym:
            try:
                df = fetch_index_ohlc(yahoo_sym, interval="5m", period="5d", last_session_only=True)
                _feed = (LAST_OHLC_META or {}).get("feed") or (LAST_OHLC_META or {}).get("source") or "—"
                st.caption(
                    f"Feed · **{_feed}** · bars {len(df) if df is not None else 0} · "
                    f"{(LAST_OHLC_META or {}).get('updated_at_ist') or ''}"
                )
                st.plotly_chart(
                    plotly_candles(df, f"{name} · 5m · {_feed}"),
                    use_container_width=True,
                    config={"displayModeBar": False},
                )
                if df is not None and not df.empty:
                    last = df.iloc[-1]
                    st.caption(
                        f"Last bar {last['Label']} · O {last['Open']:.2f} H {last['High']:.2f} "
                        f"L {last['Low']:.2f} C {last['Close']:.2f}"
                    )
            except Exception as exc:
                st.error(f"Index candle load failed: {exc}")
        else:
            st.warning(f"No candle feed for {name}.")

# ===================== PAPER TRADING (merged into Index Option) =====================
# MegaBull auto-execute UI lives under Index Option page.

# ===================== SCREENER.IN SEGMENT =====================
elif is_screener:
    st.markdown(
        """<div class="section-head"><h3>Screener.in → Trade Desk</h3></div>""",
        unsafe_allow_html=True,
    )
    st.caption(
        "Reviewed [screener.in screens](https://www.screener.in/screens/) and cloned the ones that fit "
        "**intraday watchlist building** (not long-term value screens)."
    )
    with st.expander("Why these screens (conclusion)", expanded=True):
        st.markdown(
            """
**Chosen for this desk**
1. **INTRADAY SCREENER** — best fit: liquid, volume spike, already moving, near strength (50DMA / 52w).  
   Source: [screener.in/3467621](https://www.screener.in/screens/3467621/intraday-screener/)
2. **Intraday momentum picks** — green ≥1% + above 50DMA.  
   Source: [screener.in/2618923](https://www.screener.in/screens/2618923/intraday-momentum-picks/)
3. **Near 52w high / Darvas / breakout family** — leaders near highs.
4. **Price + volume surge** — participation expanding with up day.

**Skipped on purpose:** Magic Formula, Coffee Can, Graham/Buffett, dividend yield — investing screens, not day-trade setup forming.
"""
        )

    screen_labels = {k: v["label"] for k, v in SCREEN_CATALOG.items()}
    pick_label = st.selectbox("Screen", list(screen_labels.values()), index=0)
    screen_id = next(k for k, v in screen_labels.items() if v == pick_label)
    meta = SCREEN_CATALOG[screen_id]
    st.markdown(f"**Why:** {meta['why']}")
    st.markdown("**Rules:** " + " · ".join(meta["rules_human"]))
    st.link_button("Open original on Screener.in", meta["source"], use_container_width=True)

    c1, c2, c3 = st.columns(3)
    with c1:
        run_scr = st.button("Run → Scanner watchlist", type="primary")
    with c2:
        copy_eq = st.button("Copy → Watchlist Buy")
    with c3:
        clear_scr = st.button("Clear scanner watchlist")

    if "screener_result" not in st.session_state:
        st.session_state.screener_result = load_last_screener()

    if run_scr:
        with st.spinner("Scanning universe → writing scanner_watchlist.json…"):
            st.session_state.screener_result = run_screener(screen_id)
            st.toast("Scanner watchlist updated")

    if clear_scr:
        clear_scanner_watchlist()
        st.session_state.screener_result = None
        st.toast("Scanner watchlist cleared")
        st.rerun()

    sw = load_scanner_watchlist()
    items = sw.get("items") or []

    if copy_eq and items:
        n = push_hits_to_watchlist(items)
        st.success(f"Copied {n} new names into Watchlist Buy.")

    st.markdown(
        """<div class="section-head"><h3>Scanner watchlist</h3></div>""",
        unsafe_allow_html=True,
    )
    st.caption(
        f"Separate file `trader-in/scanner_watchlist.json` · "
        f"{sw.get('label') or 'no screen yet'} · {len(items)} names · "
        f"updated {sw.get('updated_at') or '—'}"
    )

    if not items:
        st.info("Scanner watchlist empty — pick a screen and tap **Run → Scanner watchlist**.")
    else:
        st.dataframe(
            [
                {
                    "symbol": h["symbol"],
                    "stage": h.get("stage", "SCANNER_WATCH"),
                    "price": h.get("price"),
                    "day%": h.get("day_ret_pct"),
                    "week%": h.get("week_ret_pct"),
                    "off_52w%": h.get("from_52w_high_pct"),
                    "range52%": h.get("range_pos_52w"),
                    "avgVol20": h.get("avg_vol_20"),
                    "score": h.get("score"),
                    "screen": h.get("screen_label") or sw.get("label"),
                    "why": ", ".join(h.get("reasons") or []),
                }
                for h in items
            ],
            use_container_width=True,
            hide_index=True,
        )
        st.markdown("#### Cards")
        for h in items:
            st.markdown(
                f"""
<div class="card form">
  <div class="sym">{h['symbol']} <span class="pill pill-live">SCANNER WL</span></div>
  <div class="row"><span class="label">Screen:</span> {h.get('screen_label') or sw.get('label')}</div>
  <div class="row"><span class="label">Price:</span> ₹{h.get('price')} · day {h.get('day_ret_pct')}% · week {h.get('week_ret_pct')}%</div>
  <div class="row"><span class="label">Structure:</span> {h.get('from_52w_high_pct')}% off 52w · range {h.get('range_pos_52w')}%</div>
  <div class="row"><span class="label">Why:</span> {', '.join(h.get('reasons') or [])}</div>
  <div class="muted">Scanner idea only — copy to Watchlist Buy when ready</div>
</div>
""",
                unsafe_allow_html=True,
            )
            b1, b2 = st.columns(2)
            with b1:
                st.link_button(
                    f"Screener.in · {h['symbol']}",
                    h.get("screener_url") or f"https://www.screener.in/company/{h['symbol']}/",
                    use_container_width=True,
                    key=f"scr_l_{h['symbol']}",
                )
            with b2:
                if st.button(f"Remove {h['symbol']}", key=f"scr_rm_{h['symbol']}"):
                    remove_from_scanner_watchlist(h["symbol"])
                    st.rerun()

    res = st.session_state.screener_result
    if res:
        st.caption(res.get("disclaimer") or "")

# ===================== OPTIONS SEGMENT =====================
elif is_options:
    st.markdown(
        """<div class="section-head"><h3>Index Option · CE / PE only</h3></div>""",
        unsafe_allow_html=True,
    )
    st.caption(
        "Generates **option CE/PE** tickets (not spot / futures). "
        "On each proper call → auto **1 lot** to [trade.megabull.in/positions](https://trade.megabull.in/positions) at live LTP."
    )

    # ---- MegaBull status (always on this page) ----
    _pcfg = paper_load_config()
    _psm = paper_summary()
    mb1, mb2, mb3, mb4 = st.columns(4)
    mb1.metric("MegaBull", "ON" if _pcfg.get("enabled") and _pcfg.get("auto_execute") else "OFF")
    mb2.metric("Open pos", _psm.get("open_positions") or 0)
    mb3.metric("Cash ₹", f"{_psm.get('cash')}")
    mb4.metric("Realized", f"₹{_psm.get('realized_pnl')}")
    mba, mbb, mbc = st.columns([1, 1, 1])
    with mba:
        st.link_button("Open MegaBull positions", "https://trade.megabull.in/positions", use_container_width=True)
    with mbb:
        if st.button("Sync exits (SL/TGT)", key="opt_mb_mark", use_container_width=True):
            spots = {}
            for u, meta in UNDERLYINGS.items():
                try:
                    df = fetch_index_ohlc(meta["yahoo"], interval="5m", period="1d", last_session_only=True)
                    if df is not None and not df.empty:
                        spots[u] = float(df.iloc[-1]["Close"])
                except Exception:
                    pass
            m = paper_mark_positions(spots)
            st.info(f"Open {m.get('open')} · closed now {m.get('closed_now')}")
            st.rerun()
    with mbc:
        if st.button("Test MegaBull", key="opt_mb_test", use_container_width=True):
            tr = paper_test_connection(_pcfg)
            (st.success if tr.get("ok") else st.error)(tr.get("message") or str(tr))
    with st.expander("MegaBull connection", expanded=not bool(_pcfg.get("api_key"))):
        api_key_in = st.text_input(
            "API key",
            value=_pcfg.get("api_key") or "",
            type="password",
            key="opt_mb_key",
            help="trade.megabull.in → Profile → Generate API key",
        )
        auto_on = st.toggle("Auto-send CE/PE to MegaBull", value=bool(_pcfg.get("auto_execute", True)), key="opt_mb_auto")
        if st.button("Save MegaBull settings", key="opt_mb_save"):
            paper_save_config(
                {
                    **_pcfg,
                    "platform": "megabull",
                    "enabled": True,
                    "auto_execute": auto_on,
                    "auto_exit": True,
                    "lots": 1,
                    "base_url": "https://api.megabull.in",
                    "api_key": api_key_in,
                    "strategy_name": _pcfg.get("strategy_name") or "IndiaTradeDesk",
                }
            )
            st.success("Saved — CE/PE calls will auto 1-lot on MegaBull")
            st.rerun()
    opens = _psm.get("positions") or []
    if opens:
        st.markdown("##### Live MegaBull / paper positions")
        for p in opens:
            st.markdown(
                f"""
<div class="card buy">
  <div class="sym">{p.get('symbol')} · {p.get('side')} {p.get('strike')} · OPEN</div>
  <div class="row">entry ₹{p.get('entry_premium')} · mark ₹{p.get('mark_premium')} · uPnL ₹{p.get('unrealized_pnl')}</div>
  <div class="muted">{p.get('opened_ist')} · {p.get('signal_id')}</div>
</div>
""",
                unsafe_allow_html=True,
            )

    # ---- Research-first strategy workflow ----
    st.markdown(
        """<div class="section-head"><h4>Generate CE / PE calls</h4></div>""",
        unsafe_allow_html=True,
    )
    sw1, sw2 = st.columns([1, 1])
    with sw1:
        run_strat = st.button("Run CE/PE strategy → MegaBull", type="primary", key="btn_run_index_strat")
    with sw2:
        st.caption("Regime + CPR + VWAP + OR → ATM CE/PE · R:R ≥ 1:3 · auto 1 lot")

    if "index_strategy" not in st.session_state:
        st.session_state.index_strategy = load_index_strategy()
    if run_strat:
        with st.spinner("Building CE/PE tickets + pushing to MegaBull…"):
            st.session_state.index_strategy = run_index_strategy()

    strat = st.session_state.index_strategy or {}
    if strat:
        _pex = strat.get("paper_executions") or []
        if _pex:
            st.markdown("##### MegaBull auto fills")
            for e in _pex:
                if e.get("ok"):
                    st.success(
                        f"{e.get('symbol') or e.get('signal_id')} · fill ₹{e.get('fill_premium')} · "
                        f"broker #{e.get('broker_order_id') or e.get('order_id')} → "
                        f"[positions](https://trade.megabull.in/positions)"
                    )
                else:
                    st.error(f"{e.get('signal_id') or 'order'}: {e.get('error') or 'failed'}")
        pre = strat.get("premarket") or {}
        st.markdown("##### 1 · Pre-market intelligence")
        st.markdown(
            f"""
<div class="card opt">
  <div class="sym">{pre.get('global_tone') or '—'} · VIX {(pre.get('india_vix') or {}).get('regime')}</div>
  <div class="row">India VIX {(pre.get('india_vix') or {}).get('last')} ({(pre.get('india_vix') or {}).get('chg_pct')}%) ·
    GIFT {(pre.get('gift_nifty') or {}).get('last') or '—'} ({(pre.get('gift_nifty') or {}).get('chg_pct')}%)</div>
  <div class="row">News · {(pre.get('news_bias') or {}).get('bias')} — {(pre.get('news_bias') or {}).get('note')}</div>
  <div class="muted">asof {pre.get('asof_ist') or strat.get('asof_ist')}</div>
</div>
""",
            unsafe_allow_html=True,
        )
        with st.expander("Overnight markets & headlines", expanded=False):
            for m in (pre.get("markets") or [])[:8]:
                st.write(f"- {m.get('name')}: {m.get('last')} ({m.get('chg_pct')}%)")
            for h in (pre.get("headlines") or [])[:5]:
                st.write(f"- {h.get('title')}")

        st.markdown("##### 2–6 · Per-index regime · levels · playbook · call")
        for b in strat.get("boards") or []:
            if b.get("status") != "OK":
                st.warning(f"{b.get('underlying')}: {b.get('reason') or b.get('status')}")
                continue
            reg = b.get("regime") or {}
            ds = b.get("day_strategy") or {}
            lv = b.get("levels") or {}
            cpr = b.get("cpr") or {}
            call = b.get("trade_call")
            strike = b.get("strike") or {}
            pill = "buy" if reg.get("bias") == "CE" else ("sell" if reg.get("bias") == "PE" else "wait")
            st.markdown(
                f"""
<div class="card {pill}">
  <div class="sym">{b.get('underlying')} · {reg.get('regime')} · {reg.get('day_type')} · {reg.get('playbook')}</div>
  <div class="row"><span class="label">Spot:</span> {b.get('spot')} · votes {reg.get('votes')} · gap {reg.get('gap_pct')}%</div>
  <div class="row"><span class="label">CPR:</span> BC {cpr.get('bc')} · piv {cpr.get('pivot')} · TC {cpr.get('tc')}
    ({'narrow' if cpr.get('narrow') else ('wide' if cpr.get('wide') else 'normal')})</div>
  <div class="row"><span class="label">OR / VWAP:</span> {lv.get('OR_LOW')}–{lv.get('OR_HIGH')} · VWAP {lv.get('VWAP')}</div>
  <div class="row"><span class="label">PDH/PDL/PDC:</span> {lv.get('PDH')} / {lv.get('PDL')} / {lv.get('PDC')}</div>
  <div class="row"><span class="label">Playbook:</span> {ds.get('name')}</div>
  <div class="row">{ds.get('why')}</div>
  <div class="row"><span class="label">Strike:</span> {strike.get('side')} ATM {strike.get('atm')} · nearby {strike.get('nearby')} · OI {strike.get('oi_status')}</div>
</div>
""",
                unsafe_allow_html=True,
            )
            with st.expander(f"Evidence · {b.get('underlying')}", expanded=False):
                for e in (reg.get("evidence") or [])[:8]:
                    st.write(f"- {e}")
                for r in (ds.get("rules") or []):
                    st.write(f"- {r}")
            if call:
                _cs = call.get("trading_symbol") or call.get("instrument_name") or ""
                _src = call.get("premium_source") or "estimate"
                st.markdown(
                    f"""
<div class="card buy">
  <div class="sym">OPTION · {call.get('underlying')} BUY {call.get('side')} {call.get('strike')}
    · {_cs} · R:R 1:{call.get('rr')}</div>
  <div class="row"><b>Premium (MegaBull)</b> entry ₹{call.get('premium_entry')} ·
    SL <span class="bad">₹{call.get('premium_stop')}</span> ·
    TGT <span class="ok">₹{call.get('premium_target')}</span>
    · {_src}</div>
  <div class="row">Index entry {call.get('entry_index')} · SL <span class="bad">{call.get('stop_index')}</span>
    · T3 <span class="ok">{call.get('target_3')}</span> · exp {call.get('expiry_label') or call.get('expiry')}</div>
  <div class="row">Qty {call.get('qty')} (1 lot) · {call.get('timestamp_ist')}</div>
  <div class="row">{call.get('invalidation')}</div>
</div>
""",
                    unsafe_allow_html=True,
                )
                if st.button(
                    f"Send {call.get('underlying')} {call.get('side')} → MegaBull",
                    key=f"strat_paper_{call.get('signal_id')}",
                ):
                    pr = paper_execute_idea(call, force=True)
                    if pr.get("ok"):
                        st.success(
                            f"MegaBull · {(pr.get('order') or {}).get('symbol')} · "
                            f"₹{(pr.get('order') or {}).get('fill_premium')} → "
                            f"[positions](https://trade.megabull.in/positions)"
                        )
                    else:
                        st.error(pr.get("error") or "MegaBull execute failed")
            else:
                st.info(f"{b.get('underlying')}: **NO TRADE** — wait for cleaner regime / OR acceptance.")
        st.caption(strat.get("disclaimer") or "")
    else:
        st.info("Tap **Run strategy engine** to classify regime and build CPR/VWAP/OR levels + calls.")

    # ---- Best index-options scanner (ChartInk CE/PE + ORB + VIX) ----
    st.markdown(
        """<div class="section-head"><h4>Secondary · ChartInk / ORB scanner</h4></div>""",
        unsafe_allow_html=True,
    )
    with st.expander("Best scanner conclusion (Nifty / BN / Sensex)", expanded=False):
        st.markdown(
            """
**Best public scan for index option *direction*:**  
[ChartInk — Nifty & BankNifty intraday CALL screener](https://chartink.com/screener/banknifty-and-nifty-intraday-call-option-screener)

| Bias | Rules (3m on ChartInk → we use 5m) |
|------|-------------------------------------|
| **CE BUY** | Close > Upper BB(20,2) + Close > prior + RSI(14) > 50 |
| **PE BUY** | Close < Lower BB + Close < prior + RSI < 50 |
| **+ ORB** | Day trend from 09:15–09:30 break (desk rule) |
| **VIX** | High/rising → prefer BUY premium; low + range → SELL premium only with hedge |
| **Sensex** | Same PA locally (ChartInk list is Nifty+BN) |

**Not best here:** screener.in equity screens (fundamentals) — wrong segment for index options.
"""
        )
    iol = {k: v["label"] for k, v in IDX_OPT_SCANS.items()}
    iol_pick = st.selectbox("Options scan mode", list(iol.values()), index=2)
    iol_id = next(k for k, v in iol.items() if v == iol_pick)
    io1, io2 = st.columns(2)
    with io1:
        run_idx_scan = st.button("Run index options scanner", type="primary")
    with io2:
        st.caption(IDX_OPT_SCANS[iol_id]["why"])
    st.info(
        "**Desk rule:** trade only when R:R ≥ **1:3** and setup is proper "
        "(dual confirm after 10:45 · RSI band · no global fight). Otherwise WAIT."
    )

    if "idx_opt_scan" not in st.session_state:
        st.session_state.idx_opt_scan = load_index_options_wl()
    if run_idx_scan:
        with st.spinner("Scanning Nifty / BankNifty / Sensex (ORB + ChartInk + VIX)…"):
            st.session_state.idx_opt_scan = scan_index_options(
                mode=iol_id,
                capital=None,
            )

    idx_res = st.session_state.idx_opt_scan or {}
    vix_r = idx_res.get("vix") or {}
    if vix_r:
        st.markdown(
            f"""
<div class="card opt">
  <div class="sym">India VIX · {vix_r.get('regime','—')}</div>
  <div class="row">Last {vix_r.get('last')} · day {vix_r.get('chg_pct')}%</div>
  <div class="muted">HIGH_VOL → BUY options bias · LOW_VOL + range → premium sell only with hedge</div>
</div>
""",
            unsafe_allow_html=True,
        )
    idx_items = idx_res.get("items") or idx_res.get("ideas") or []
    opt_tabs = st.tabs(
        [
            "Strategy calls",
            "Live CE/PE signals",
            "Signal history (backtest)",
            "Waiting",
            "Call analysis",
        ]
    )
    with opt_tabs[0]:
        ideas = (st.session_state.get("index_strategy") or {}).get("ideas") or []
        if not ideas:
            st.caption("No strategy calls yet — run the strategy engine above (NO TRADE days stay empty).")
        for call in ideas:
            st.markdown(
                f"""
<div class="card buy">
  <div class="sym">{call.get('underlying')} BUY {call.get('side')} {call.get('strike')} · {call.get('pattern')}</div>
  <div class="row">{call.get('strategy')}</div>
  <div class="row">Entry {call.get('entry_index')} · SL {call.get('stop_index')} · T1/T2/T3 {call.get('target_1')}/{call.get('target_2')}/{call.get('target_3')} · R:R 1:{call.get('rr')}</div>
  <div class="muted">{' · '.join((call.get('reasoning') or [])[:3])}</div>
</div>
""",
                unsafe_allow_html=True,
            )
    with opt_tabs[1]:
        if idx_items:
            logged = idx_res.get("signals_logged")
            st.success(
                f"Scanner WL · {len(idx_items)} idea(s) · {idx_res.get('label') or iol_pick}"
                + (f" · +{logged} new logged" if logged else "")
            )
            st.dataframe(
                [
                    {
                        "timestamp_ist": x.get("timestamp_ist"),
                        "bar_time_ist": x.get("bar_time_ist"),
                        "index": x.get("underlying"),
                        "action": x.get("action"),
                        "side": x.get("side"),
                        "strike": x.get("strike"),
                        "expiry": x.get("expiry"),
                        "spot": x.get("spot"),
                        "prem≈": x.get("premium_entry"),
                        "SL≈": x.get("premium_stop"),
                        "TGT≈": x.get("premium_target"),
                        "R:R": f"1:{int(x.get('rr') or 3)}",
                        "pattern": x.get("pattern"),
                        "signal_id": x.get("signal_id"),
                    }
                    for x in idx_items
                ],
                use_container_width=True,
                hide_index=True,
            )
            for x in idx_items:
                kind = "buy" if x.get("action") == "BUY" and x.get("side") == "CE" else (
                    "sell" if x.get("side") == "PE" or x.get("action") == "SELL" else "opt"
                )
                rr = int(x.get("rr") or 3)
                st.markdown(
                    f"""
<div class="card {kind}">
  <div class="sym">{x.get('underlying')} {x.get('action')} {x.get('side')} {x.get('strike')}
    <span class="pill pill-live">R:R 1:{rr}</span></div>
  <div class="row"><span class="label">Signal time (IST):</span> <b>{x.get('timestamp_ist') or '—'}</b></div>
  <div class="row"><span class="label">Bar time (IST):</span> {x.get('bar_time_ist') or '—'}</div>
  <div class="row"><span class="label">signal_id:</span> <span class="muted">{x.get('signal_id')}</span></div>
  <div class="row"><span class="label">Expiry:</span> {x.get('expiry')} · lots {x.get('lots')} · lot size {x.get('lot_size')}</div>
  <div class="row"><span class="label">Spot / entry / SL / TGT (index):</span>
    {x.get('spot')} / {x.get('entry_index')} / <span class="bad">{x.get('stop_index')}</span> / <span class="ok">{x.get('target_index')}</span>
    · risk {x.get('risk_pts')} → reward {x.get('reward_pts')}</div>
  <div class="row"><span class="label">Premium est:</span> ₹{x.get('premium_entry')} → SL ₹{x.get('premium_stop')} · TGT ₹{x.get('premium_target')}</div>
  <div class="row"><span class="label">Pattern:</span> {x.get('pattern')} · setup {x.get('setup') or 'PROPER'}</div>
  <div class="row"><span class="label">Reason:</span> {x.get('reason')}</div>
  <div class="muted">Fallback opposite: {x.get('fallback_side')} · {x.get('note') or ''}</div>
</div>
""",
                    unsafe_allow_html=True,
                )
                if (
                    str(x.get("action") or "").upper() == "BUY"
                    and x.get("side") in ("CE", "PE")
                    and st.button(
                        "Send CE/PE → MegaBull",
                        key=f"to_paper_{x.get('signal_id')}",
                        use_container_width=True,
                    )
                ):
                    pr = paper_execute_idea(x, force=False)
                    if pr.get("ok"):
                        st.success(
                            f"MegaBull · {(pr.get('order') or {}).get('order_id')} · {(pr.get('order') or {}).get('symbol')} · "
                            f"{(pr.get('order') or {}).get('platform')}"
                        )
                    else:
                        st.error(pr.get("error") or "Paper execute failed")
        else:
            st.info(
                "No live call — waiting for a **proper setup** with **R:R ≥ 1:3**. "
                "Check the Waiting tab."
            )

    with opt_tabs[2]:
        st.caption(
            "Append-only log `trader-in/index_options_signal_log.json` — use timestamps to backtest CE/PE hits."
        )
        today_ist = __import__("datetime").datetime.now(
            __import__("zoneinfo").ZoneInfo("Asia/Kolkata")
        ).strftime("%Y-%m-%d")
        hist_all = load_signal_log()
        hist_today = [h for h in hist_all if h.get("day") == today_ist]
        st.markdown(f"**Today ({today_ist})** · {len(hist_today)} signals")
        if hist_today:
            st.dataframe(
                [
                    {
                        "timestamp_ist": h.get("timestamp_ist"),
                        "bar_time_ist": h.get("bar_time_ist"),
                        "index": h.get("underlying"),
                        "action": h.get("action"),
                        "side": h.get("side"),
                        "strike": h.get("strike"),
                        "spot": h.get("spot"),
                        "pattern": h.get("pattern"),
                        "outcome": h.get("outcome"),
                        "pnl_pts_est": h.get("pnl_pts_est"),
                        "outcome_ts_ist": h.get("outcome_ts_ist"),
                        "signal_id": h.get("signal_id"),
                    }
                    for h in reversed(hist_today)
                ],
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.caption("No signals logged today yet.")
        with st.expander(f"Full history ({len(hist_all)} rows)"):
            if hist_all:
                st.dataframe(
                    [
                        {
                            "timestamp_ist": h.get("timestamp_ist"),
                            "index": h.get("underlying"),
                            "side": h.get("side"),
                            "action": h.get("action"),
                            "strike": h.get("strike"),
                            "spot": h.get("spot"),
                            "outcome": h.get("outcome"),
                            "pnl_pts_est": h.get("pnl_pts_est"),
                            "signal_id": h.get("signal_id"),
                        }
                        for h in reversed(hist_all[-300:])
                    ],
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.caption("Log empty.")

    with opt_tabs[3]:
        for w in (idx_res.get("waits") or [])[:8]:
            st.markdown(
                f"""
<div class="card wait">
  <div class="sym">{w.get('underlying')} WAIT</div>
  <div class="row"><span class="label">Time:</span> {w.get('timestamp_ist') or '—'}</div>
  <div class="row">{w.get('reason')}</div>
</div>
""",
                unsafe_allow_html=True,
            )
        if not (idx_res.get("waits") or []):
            st.caption("No waits.")

    with opt_tabs[4]:
        st.caption(
            "Why each logged CE/PE call hit SL or target — lessons to tighten ORB / ChartInk / VIX filters."
        )
        ca1, ca2 = st.columns([1, 1])
        with ca1:
            analysis_day = st.selectbox(
                "Day",
                ["Today", "All days"],
                key="call_analysis_day",
            )
        with ca2:
            run_analysis = st.button("Refresh call analysis", type="primary", key="btn_call_analysis")

        day_key = None
        if analysis_day == "Today":
            from datetime import datetime
            from zoneinfo import ZoneInfo

            day_key = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")

        need_ca = (
            "call_analysis_report" not in st.session_state
            or st.session_state.get("call_analysis_day_key") != day_key
            or run_analysis
        )
        if need_ca:
            with st.spinner("Resolving outcomes from 5m path + writing postmortems…"):
                # Force path re-check when user clicks Refresh
                if run_analysis:
                    try:
                        from call_analysis import refresh_log_outcomes

                        refresh_log_outcomes(day=day_key, force=True)
                    except Exception:
                        pass
                st.session_state.call_analysis_report = build_analysis_report(
                    day=day_key, refresh=not run_analysis
                )
                st.session_state.call_analysis_day_key = day_key

        report = st.session_state.call_analysis_report or {}
        stats = report.get("stats") or {}
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Calls", stats.get("total") or 0)
        s2.metric("Wins (TGT)", stats.get("wins") or 0)
        s3.metric("Losses (SL)", stats.get("losses") or 0)
        s4.metric(
            "Win rate",
            f"{stats['win_rate_pct']}%" if stats.get("win_rate_pct") is not None else "—",
        )
        if stats.get("avg_win_pts") is not None or stats.get("avg_loss_pts") is not None:
            st.caption(
                f"Avg win ≈ {stats.get('avg_win_pts')} pts · "
                f"Avg loss ≈ {stats.get('avg_loss_pts')} pts · "
                f"asof {report.get('asof_ist') or '—'}"
            )

        tips = report.get("tips") or []
        if tips:
            st.markdown("##### Strategy improvements")
            for t in tips[:8]:
                st.markdown(f"- {t}")

        cards = report.get("cards") or []
        if not cards:
            st.info("No logged signals yet — run the index options scanner first.")
        for c in cards[:40]:
            outcome = c.get("outcome") or "OPEN"
            a = c.get("analysis") or {}
            if outcome == "HIT_TGT":
                css = "buy"
                badge = "SUCCEEDED · HIT TGT"
            elif outcome == "HIT_SL":
                css = "sell"
                badge = "FAILED · HIT SL"
            else:
                css = "wait"
                badge = "OPEN"
            reasons = a.get("fail_reasons") if outcome == "HIT_SL" else a.get("win_reasons")
            if outcome == "OPEN":
                reasons = a.get("risk_flags") or []
            reason_html = "".join(f"<div class='row'>• {r}</div>" for r in (reasons or [])[:4])
            lessons = a.get("lessons") or []
            lesson_html = "".join(
                f"<div class='row muted'>→ {x}</div>" for x in lessons[:3]
            )
            flags = a.get("risk_flags") or []
            flag_html = ""
            if outcome != "OPEN" and flags:
                flag_html = "".join(
                    f"<div class='row muted'>⚠ {f}</div>" for f in flags[:2]
                )
            m = a.get("metrics") or {}
            st.markdown(
                f"""
<div class="card {css}">
  <div class="sym">{c.get('underlying')} {c.get('action')} {c.get('side')} {c.get('strike')} · {badge}</div>
  <div class="row"><span class="label">When:</span> {c.get('timestamp_ist') or '—'} · {c.get('pattern') or '—'}</div>
  <div class="row"><span class="label">Levels:</span> entry {m.get('entry')} · SL {m.get('stop')} ({m.get('sl_width')} pts) · TGT {m.get('target')} · R:R {m.get('rr')}</div>
  <div class="row"><span class="label">Context:</span> RSI {m.get('rsi')} · VIX {m.get('vix_regime')} · {m.get('global')} · PnL≈ {c.get('pnl_pts_est')} pts</div>
  <div class="row"><span class="label">Why:</span> {a.get('summary') or '—'}</div>
  {reason_html}
  {flag_html}
  {lesson_html}
</div>
""",
                unsafe_allow_html=True,
            )

    be = idx_res.get("best_external") or {}
    if be.get("url"):
        st.link_button("Open ChartInk live CE screener", be["url"], use_container_width=True)
    st.caption(idx_res.get("disclaimer") or "")

    with st.expander("Advanced · legacy trend/news option scan (optional)", expanded=False):
        st.caption("Optional helper only. Primary path: **Run CE/PE strategy → MegaBull**.")
        if st.button("Run legacy option scan", key="adv_scan_btn"):
            with st.spinner("Reading day trend / news…"):
                st.session_state.options_scan = scan_all_options(
                    capital=None,
                    risk_pct=1.0,
                    prefer_itm=False,
                    quotes=load_quotes(),
                    activate=None,
                )
        opt = st.session_state.options_scan
        if opt:
            sigs = opt.get("signals") or []
            st.write(f"Legacy signals: {len(sigs)} · waits: {len(opt.get('waits') or [])}")
            for s in sigs[:6]:
                st.markdown(
                    f"- **{s.get('underlying')} {s.get('side')} {s.get('strike')}** · "
                    f"prem ₹{s.get('premium_entry')} · {s.get('pattern')}"
                )
            st.caption(opt.get("disclaimer") or "")

# ===================== EQUITY SEGMENT =====================
elif not is_options and not is_screener and not is_paper:
    # Keep equity watchlist visible — data was never deleted (trader-in/watchlist.json)
    try:
        from orchestrator import _load_watch as _eq_load_watch
    except ImportError:
        from phone_desk.orchestrator import _load_watch as _eq_load_watch
    _eq_hits = (_eq_load_watch().get("hits") or [])
    _eq_syms = [h.get("symbol") for h in _eq_hits if h.get("symbol")]
    st.markdown(
        f"""<div class="section-head"><h3>Equity watchlists · {len(_eq_syms)} names</h3></div>""",
        unsafe_allow_html=True,
    )
    if _eq_syms:
        st.caption(" · ".join(_eq_syms) + "  · from `trader-in/watchlist.json`")
    else:
        st.warning("Watchlist file empty — run **Scan** / **Full brief** in Tools to rebuild.")

    _eq_cfg = paper_load_config()
    with st.expander("MegaBull equity auto (×100 shares)", expanded=False):
        st.caption(
            "When a stock hits **ENTRY_ZONE**, desk places MegaBull **BUY qty 100** at live LTP "
            "(SL/TGT from ORB plan). EXIT signal / SL / TGT auto-sells. "
            "[Positions](https://trade.megabull.in/positions)"
        )
        eq_auto = st.toggle(
            "Auto-execute equity on ENTRY_ZONE",
            value=bool(_eq_cfg.get("auto_execute_equity", True)),
            key="eq_mb_auto",
        )
        eq_qty = st.number_input("Share size", min_value=1, max_value=1000, value=int(_eq_cfg.get("equity_qty") or 100), step=1)
        if st.button("Save equity MegaBull settings", key="eq_mb_save"):
            paper_save_config({**_eq_cfg, "auto_execute_equity": eq_auto, "equity_qty": int(eq_qty), "platform": "megabull", "enabled": True})
            st.success(f"Saved — equity auto {'ON' if eq_auto else 'OFF'} · qty {int(eq_qty)}")
            st.rerun()
        _eq_open = [p for p in (paper_summary().get("positions") or []) if p.get("instrument_type") == "EQUITY"]
        if _eq_open:
            st.markdown("##### Open equity MegaBull legs")
            for p in _eq_open:
                st.caption(
                    f"{p.get('symbol')} × {p.get('qty')} · entry ₹{p.get('entry_premium')} · "
                    f"SL ₹{p.get('premium_stop')} · TGT ₹{p.get('premium_target')} · uPnL ₹{p.get('unrealized_pnl')}"
                )

    with st.expander("Voice / text prompt · strategy · scanning", expanded=False):
        components.html(
            """
            <button id="vbtn" style="width:100%;padding:10px;border-radius:10px;background:#1b3a5f;color:#fff;border:0;font-weight:700">
              Speak prompt (copies to clipboard)
            </button>
            <p id="vstat" style="color:#9db0c9;font-size:12px">Then paste below and Run</p>
            <script>
            const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
            const btn=document.getElementById('vbtn'); const stat=document.getElementById('vstat');
            if(!SR){stat.innerText='Use phone keyboard mic or type';}
            else{
              const r=new SR(); r.lang='en-IN';
              r.onresult=(e)=>{ const t=e.results[0][0].transcript; navigator.clipboard.writeText(t);
                stat.innerText='Copied: '+t; };
              btn.onclick=()=>{stat.innerText='Listening…'; r.start();};
            }
            </script>
            """,
            height=80,
        )
        prompt = st.text_area(
            "Prompt",
            placeholder="e.g. Full brief for tomorrow · build strategy for MARUTI · news impact",
            height=80,
        )
        p1, p2 = st.columns(2)
        with p1:
            run_prompt_btn = st.button("Run prompt")
        with p2:
            st.caption("Skills on by default: " + ", ".join(s["name"] for s in SKILL_CATALOG[:5]) + "…")

    if do_full:
        with st.spinner("Running full desk…"):
            st.session_state.last_result = run_prompt("Full brief for tomorrow")
    if do_scan:
        with st.spinner("Scanning…"):
            st.session_state.last_result = run_prompt("Scan and find stocks")
    if do_orb:
        with st.spinner("ORB scan…"):
            st.session_state.last_result = run_prompt("ORB scan now")
    if run_prompt_btn:
        with st.spinner("Running prompt…"):
            st.session_state.last_result = run_prompt(prompt or "Full brief for tomorrow")

    def _stage_label(raw: str | None, kind: str = "buy") -> str:
        m = {
            "FORMING": "Watch",
            "NEAR_ENTRY": "Near entry",
            "ENTRY_ZONE": "Entry zone",
            "ACTIVE": "In progress",
            "EXIT_SIGNAL": "Exit now",
            "SELL_WATCH": "Sell watch",
            "GAP_SKIP": "Skipped",
        }
        return m.get(str(raw or ""), "Buy" if kind == "buy" else ("Sell" if kind == "sell" else "Watch"))

    def _render_equity_card(c: dict, kind: str = "buy") -> None:
        css = {"buy": "buy", "form": "form", "gap": "gap", "sell": "sell", "opt": "opt"}.get(kind, "buy")
        pill = "sell" if kind in ("sell", "gap") else ("amber" if kind == "opt" else "buy")
        stage = _stage_label(c.get("status"), kind)
        entry_txt = c.get("entry_level")
        entry_txt = f"₹{entry_txt}" if entry_txt is not None else "—"
        note = c.get("watch_note") or c.get("reason") or c.get("exit_reason") or "—"
        st.markdown(
            f"""
<div class="card {css}">
  <div class="sym">{c['symbol']} <span class="pill pill-{pill}">{stage}</span></div>
  <div class="row"><span class="label">Price:</span> ₹{c.get('ltp') if c.get('ltp') is not None else '—'}</div>
  <div class="row"><span class="label">Note:</span> {note}</div>
  <div class="row"><span class="label">Entry:</span> {entry_txt}
    &nbsp; <span class="bad">SL ₹{c.get('stop') or '—'}</span>
    &nbsp; <span class="ok">TGT ₹{c.get('target') or '—'}</span></div>
</div>
""",
            unsafe_allow_html=True,
        )

    def _live_equity_boards() -> None:
        """Fragment: refresh quotes + boards only (no full page blink)."""
        try:
            refresh_quotes_kite_first(quiet_refresh_symbols())
        except Exception:
            pass
        segs = build_segment_boards()
        new_alerts = check_entry_notifications()
        if new_alerts:
            st.session_state.flash_alerts = new_alerts[-8:]
        if st.session_state.flash_alerts:
            for a in st.session_state.flash_alerts[-5:]:
                st.info(a)
        # Mark MegaBull equity (and option) SL/TGT using live board LTPs
        try:
            spots = {}
            for c in segs.get("all") or []:
                if c.get("symbol") and c.get("ltp") is not None:
                    spots[str(c["symbol"]).upper()] = float(c["ltp"])
            for p in paper_summary().get("positions") or []:
                u = p.get("underlying") or p.get("symbol")
                if u and u not in spots and p.get("mark_premium") is not None:
                    spots[str(u).upper()] = float(p["mark_premium"])
            if spots:
                paper_mark_positions(spots)
        except Exception:
            pass

        buy_list = list(segs["FORMING"]) + list(segs["ENTRY"])
        sell_list = list(segs["EXIT"])
        for c in build_sell_board():
            if c.get("status") == "SELL_WATCH":
                sell_list.append(
                    {
                        **c,
                        "watch_note": c.get("reason"),
                        "entry_level": c.get("entry"),
                        "status": "SELL_WATCH",
                    }
                )
        in_prog = list(segs["ACTIVE"])
        hist = load_call_history(day=None)
        today = __import__("datetime").datetime.now(
            __import__("zoneinfo").ZoneInfo("Asia/Kolkata")
        ).strftime("%Y-%m-%d")
        done_today = [h for h in hist if h.get("day") == today]
        done_n = len(done_today) + len(segs["GAP_SKIP"])

        tabs = st.tabs(
            [
                f"Watchlist Buy ({len(buy_list)})",
                f"Watchlist Sell ({len(sell_list)})",
                f"In progress ({len(in_prog)})",
                f"Completed ({done_n})",
            ]
        )

        with tabs[0]:
            st.caption("Names to buy — watch setups + near/entry. Arm after you take the trade.")
            if not buy_list:
                st.info("Buy watchlist empty — run **Scan** or **Full brief**.")
            for c in buy_list:
                near = c.get("segment") == "ENTRY" or c.get("status") in ("NEAR_ENTRY", "ENTRY_ZONE")
                _render_equity_card(c, "buy" if near else "form")
                b1, b2 = st.columns([1, 1])
                with b1:
                    if near and st.button(
                        f"Start · {c['symbol']}",
                        key=f"arm_{c['symbol']}",
                        type="primary",
                        use_container_width=True,
                    ):
                        arm_position(c["symbol"], c)
                        st.success(f"{c['symbol']} moved to In progress")
                        st.rerun()
                with b2:
                    st.link_button(
                        "Chart",
                        tv_open_link(f"NSE:{c['symbol']}"),
                        use_container_width=True,
                        key=f"ch_buy_{c['symbol']}",
                    )

        with tabs[1]:
            st.caption("Names to sell / exit — armed exits + manual sell list.")
            if not sell_list:
                st.info("Sell watchlist empty.")
            for c in sell_list:
                _render_equity_card(c, "sell")
                st.link_button(
                    f"Chart {c['symbol']}",
                    tv_open_link(f"NSE:{c['symbol']}"),
                    use_container_width=True,
                    key=f"ch_sell_{c['symbol']}",
                )

        with tabs[2]:
            st.caption("Open trades you started — exit alerts on.")
            if not in_prog:
                st.info("Nothing in progress — open **Watchlist Buy** and tap **Start** after you buy.")
            for c in in_prog:
                _render_equity_card(c, "opt")
                st.link_button(
                    f"Chart {c['symbol']}",
                    tv_open_link(f"NSE:{c['symbol']}"),
                    use_container_width=True,
                    key=f"ch_prog_{c['symbol']}",
                )

        with tabs[3]:
            st.caption("Finished / logged calls for today.")
            if done_today:
                st.dataframe(
                    [
                        {
                            "symbol": h.get("symbol"),
                            "stage": _stage_label(h.get("status") or h.get("stage")),
                            "entry": h.get("entry_level") or h.get("entry"),
                            "stop": h.get("stop"),
                            "target": h.get("target"),
                            "note": h.get("watch_note") or h.get("reason") or h.get("exit_reason"),
                        }
                        for h in reversed(done_today)
                    ],
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.caption("No completed calls logged today yet.")
            if segs["GAP_SKIP"]:
                st.markdown("##### Skipped (gap past target)")
                for c in segs["GAP_SKIP"]:
                    _render_equity_card(c, "gap")
            with st.expander("Older history"):
                older = [h for h in hist if h.get("day") != today]
                if older:
                    st.dataframe(list(reversed(older[-100:])), use_container_width=True, hide_index=True)
                else:
                    st.caption("No older history.")
            _sw_eq = load_scanner_watchlist()
            _sw_items = _sw_eq.get("items") or []
            with st.expander(f"Scanner ideas ({len(_sw_items)}) — optional"):
                st.caption("From Screener.in desk — copy into Equity when you want.")
                if _sw_items:
                    st.dataframe(
                        [
                            {
                                "symbol": h["symbol"],
                                "price": h.get("price"),
                                "day%": h.get("day_ret_pct"),
                                "score": h.get("score"),
                            }
                            for h in _sw_items
                        ],
                        use_container_width=True,
                        hide_index=True,
                    )
                else:
                    st.caption("Empty.")

    if auto:
        @st.fragment(run_every=timedelta(seconds=12))
        def _boards_fragment() -> None:
            try:
                _live_equity_boards()
            except Exception as _eq_exc:
                st.error(f"Watchlist boards error: {_eq_exc}")
                st.caption("Names still on file: " + (", ".join(_eq_syms) if _eq_syms else "—"))

        _boards_fragment()
    else:
        try:
            _live_equity_boards()
        except Exception as _eq_exc:
            st.error(f"Watchlist boards error: {_eq_exc}")
            st.caption("Names still on file: " + (", ".join(_eq_syms) if _eq_syms else "—"))

# Manual sell list helper
with st.expander("Add to Watchlist Sell (manual)"):
    path = TRADER / "sell_watchlist.json"
    cur = []
    if path.exists():
        cur = (json.loads(path.read_text(encoding="utf-8")).get("symbols") or [])
    text = st.text_input("Symbol", placeholder="e.g. MAXHEALTH", key="manual_sell_sym")
    if st.button("Add to Watchlist Sell") and text.strip():
        syms = [x if isinstance(x, str) else x.get("symbol") for x in cur]
        if text.strip().upper() not in [str(s).upper() for s in syms if s]:
            cur.append({"symbol": text.strip().upper(), "reason": "Manual sell watch"})
            path.write_text(json.dumps({"symbols": cur}, indent=2), encoding="utf-8")
            st.success(f"Added {text.strip().upper()}")
            st.rerun()
    if cur:
        st.caption(", ".join(
            (x if isinstance(x, str) else x.get("symbol") or "?") for x in cur
        ))

# Orchestrator result / share
result = st.session_state.last_result
if result:
    with st.expander("Last prompt result / share", expanded=False):
        st.write(result.summary)
        st.download_button("Download share text", result.share_text, file_name="brief.txt")
        for block in result.logs[:4]:
            st.code(block[:2500])

with st.expander("All skills (always on)"):
    for s in SKILL_CATALOG:
        st.markdown(f"**{s['name']}** — {s['does']}")

st.caption(
    "Tooling only, not advice. Equity: Watchlist Buy → Start (In progress) → Watchlist Sell / Completed. "
    "Kite-first quotes when synced."
)
