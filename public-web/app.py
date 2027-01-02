"""India Skills Public Web — Kite/Upstox live data + skill runners. Paper orders only."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import expiry_signals
import groww
import index_signals
import kite_client
import live_runner
import lunch_gate
import option_test
import momentum_engine
import signal_calls
import swing_signals
from builder import service as builder_service
from intraday import service as intraday_service
import tracker
import upstox_client
from formatters import (
    entry_view,
    exit_view,
    generic_view,
    ltp_view,
    news_view,
    scan_view,
    strategy_lab_view,
    text_view,
    timemachine_view,
)
from kite_client import write_prices_json
from sessions import STORE, Session
from skill_runner import SKILLS, TRADER_IN, catalog, ensure_workspace, run_skill

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "iskills_sid"
PUBLIC_BASE = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")

app = FastAPI(title="India Skills Public Web", version="1.1.0")
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


class ConnectIn(BaseModel):
    broker: str = Field(default="kite", description="kite or upstox")
    api_key: str = Field(min_length=4)
    api_secret: str = Field(min_length=4)


class AlertIn(BaseModel):
    symbol: str
    above: float | None = None
    stop: float | None = None
    note: str | None = None
    date: str | None = None


class EntryIn(BaseModel):
    symbol: str
    setup: str = "orb"


class ExitIn(BaseModel):
    symbol: str
    entry: float
    or_high: float
    or_low: float
    stop: str = "or-mid"
    target: str = "1R"


class NewsIn(BaseModel):
    symbols: list[str] = Field(default_factory=list)
    hours: int = 24


class LtpIn(BaseModel):
    symbols: list[str] = Field(default_factory=list)


class SymbolIn(BaseModel):
    symbol: str


class BudgetIn(BaseModel):
    budget: float | None = None
    write: bool = True


class InsidersIn(BaseModel):
    symbol: str | None = None
    mode: str = "new"  # new | pit | deals


class StrategyLabIn(BaseModel):
    symbol: str
    setup: str = "orb"
    stop: str = "or-mid"
    target: str = "1R"
    risk_inr: float = 500
    entry_time: str = "09:50"
    replays: int = 5000


def _sid(request: Request) -> str | None:
    return request.cookies.get(COOKIE)


def _session(request: Request, required: bool = False) -> Session | None:
    sess = STORE.get(_sid(request))
    if required and (sess is None or not sess.connected()):
        raise HTTPException(401, "Connect Kite or Upstox for live data first")
    return sess


def _base(request: Request) -> str:
    if PUBLIC_BASE:
        return PUBLIC_BASE
    return str(request.base_url).rstrip("/")


def _set_session_cookie(response: Response, sid: str, request: Request | None = None) -> None:
    secure = PUBLIC_BASE.startswith("https")
    if request is not None and str(request.url).startswith("https://"):
        secure = True
    response.set_cookie(
        COOKIE,
        sid,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=60 * 60 * 14,
    )


@app.get("/", response_class=HTMLResponse)
def home() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "india-skills-public-web",
        "orders": "paper_only",
        "brokers": ["kite", "upstox"],
    }


@app.get("/api/catalog")
def api_catalog() -> dict[str, Any]:
    return {"skills": catalog(), "brokers": ["kite", "upstox"], "orders": "paper_only"}


@app.get("/api/session")
def api_session(request: Request) -> dict[str, Any]:
    sess = _session(request)
    if not sess:
        return {
            "connected": False,
            "broker": None,
            "brokers": ["kite", "upstox"],
            "orders": "paper_only",
            "live_data": False,
        }
    return sess.public()


@app.post("/api/broker/connect")
def broker_connect(body: ConnectIn, request: Request, response: Response) -> dict[str, Any]:
    broker = (body.broker or "kite").strip().lower()
    try:
        sess = STORE.create(broker, body.api_key, body.api_secret)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    _set_session_cookie(response, sess.sid, request)

    if sess.broker == "kite":
        redirect = f"{_base(request)}/api/kite/callback"
        return {
            "ok": True,
            "broker": "kite",
            "login_url": kite_client.login_url(sess.api_key),
            "redirect_url_to_whitelist": redirect,
            "message": "Sign in at Zerodha. Whitelist this redirect in Kite Connect app.",
            "apps_url": "https://developers.kite.trade",
        }

    redirect = f"{_base(request)}/api/upstox/callback"
    return {
        "ok": True,
        "broker": "upstox",
        "login_url": upstox_client.login_url(sess.api_key, redirect),
        "redirect_url_to_whitelist": redirect,
        "message": "Sign in at Upstox. Whitelist this redirect in your Upstox developer app.",
        "apps_url": "https://account.upstox.com/developer/apps",
    }


# Keep old path working
@app.post("/api/kite/connect")
def kite_connect(body: ConnectIn, request: Request, response: Response) -> dict[str, Any]:
    body.broker = "kite"
    return broker_connect(body, request, response)


@app.get("/api/kite/callback")
def kite_callback(request: Request, request_token: str | None = None, status: str | None = None) -> RedirectResponse:
    if status and status != "success":
        return RedirectResponse(url="/?broker=failed&name=kite", status_code=302)
    if not request_token:
        raise HTTPException(400, "Missing request_token")
    sess = _session(request)
    if not sess or sess.broker != "kite":
        raise HTTPException(401, "Start Kite connect from the website first")
    try:
        data = kite_client.exchange_token(sess.api_key, sess.api_secret, request_token)
        access = data.get("access_token")
        if not access:
            raise RuntimeError("No access_token from Kite")
        profile = {}
        try:
            profile = kite_client.get_profile(sess.api_key, access)
        except Exception:
            profile = {}
        STORE.set_token(
            sess.sid,
            access,
            user_id=str(data.get("user_id") or profile.get("user_id") or ""),
            user_name=str(profile.get("user_name") or data.get("user_name") or ""),
        )
    except Exception as e:
        return RedirectResponse(url=f"/?broker=error&name=kite&msg={str(e)[:80]}", status_code=302)
    return RedirectResponse(url="/?broker=ok&name=kite", status_code=302)


@app.get("/api/upstox/callback")
def upstox_callback(request: Request, code: str | None = None, state: str | None = None) -> RedirectResponse:
    _ = state
    if not code:
        return RedirectResponse(url="/?broker=failed&name=upstox", status_code=302)
    sess = _session(request)
    if not sess or sess.broker != "upstox":
        raise HTTPException(401, "Start Upstox connect from the website first")
    redirect = f"{_base(request)}/api/upstox/callback"
    try:
        data = upstox_client.exchange_token(sess.api_key, sess.api_secret, code, redirect)
        access = data.get("access_token")
        if not access:
            raise RuntimeError("No access_token from Upstox")
        STORE.set_token(
            sess.sid,
            access,
            user_id=str(data.get("user_id") or data.get("email") or ""),
            user_name=str(data.get("user_name") or data.get("user_id") or "Upstox user"),
        )
    except Exception as e:
        return RedirectResponse(url=f"/?broker=error&name=upstox&msg={str(e)[:80]}", status_code=302)
    return RedirectResponse(url="/?broker=ok&name=upstox", status_code=302)


@app.post("/api/kite/disconnect")
@app.post("/api/broker/disconnect")
def broker_disconnect(request: Request, response: Response) -> dict[str, Any]:
    STORE.delete(_sid(request))
    response.delete_cookie(COOKIE)
    return {"ok": True, "connected": False}


@app.post("/api/ltp")
def api_ltp(body: LtpIn, request: Request) -> dict[str, Any]:
    sess = _session(request)
    prices = _push_live_prices(sess, body.symbols)
    return {
        "ok": True,
        "source": sess.broker if sess and sess.connected() else "groww",
        "prices": prices,
        "view": ltp_view(prices),
    }


def _push_live_prices(sess: Session | None, symbols: list[str]) -> dict[str, float]:
    if not symbols:
        return {}
    ensure_workspace()
    kite_dir = TRADER_IN / "kite"
    kite_dir.mkdir(parents=True, exist_ok=True)

    if not (sess and sess.connected()):
        prices = groww.stock_ltp(symbols)
        if prices:
            write_prices_json(TRADER_IN / "prices.json", prices, source="groww")
            (kite_dir / "ltp-live.json").write_text(json.dumps(
                {"status": "success", "data": {f"NSE:{s}": {"last_price": p} for s, p in prices.items()}},
                indent=2), encoding="utf-8")
        return prices

    if sess.broker == "upstox":
        keys, reverse = upstox_client.symbols_to_keys(
            symbols,
            cache_path=TRADER_IN / "upstox" / "nse_instruments.csv",
        )
        raw = upstox_client.get_ltp(sess.access_token or "", keys)
        prices = upstox_client.normalize_ltp_map(raw, reverse)
        write_prices_json(TRADER_IN / "prices.json", prices, source="upstox")
        (kite_dir / "ltp-live.json").write_text(
            json.dumps(upstox_client.to_kite_style_ltp(prices), indent=2),
            encoding="utf-8",
        )
        return prices

    instruments = [f"NSE:{s.strip().upper()}" for s in symbols if s.strip()]
    raw = kite_client.get_ltp(sess.api_key, sess.access_token or "", instruments)
    prices = kite_client.normalize_ltp_map(raw)
    write_prices_json(TRADER_IN / "prices.json", prices, source="kite")
    (kite_dir / "ltp-live.json").write_text(
        json.dumps({"status": "success", "data": raw}, indent=2),
        encoding="utf-8",
    )
    return prices


@app.post("/api/skills/scan")
def skill_scan(request: Request, index: str = "nifty50") -> dict[str, Any]:
    ensure_workspace()
    uni = run_skill(SKILLS["scanner"], ["universe", "--index", index])
    daily = run_skill(SKILLS["scanner"], ["daily", "--json", "--show", "30"])
    sess = _session(request)
    live: dict[str, Any] = {}
    hits = (daily.get("json") or {}).get("hits") or []
    syms = [h.get("symbol") for h in hits if h.get("symbol")]
    if syms:
        try:
            live = _push_live_prices(sess, syms)
        except Exception as e:
            live = {"_error": str(e)}
    payload = {"ok": bool(daily.get("ok") or daily.get("json")), "universe": uni, "scan": daily, "live_ltp": live}
    payload["view"] = scan_view(payload)
    if not payload["view"]["rows"] and daily.get("stderr"):
        payload["view"]["empty"] = daily.get("stderr") or daily.get("stdout") or payload["view"]["empty"]
    return payload


@app.post("/api/skills/news")
def skill_news(body: NewsIn, request: Request) -> dict[str, Any]:
    args = ["--json", "--hours", str(body.hours)]
    if body.symbols:
        args += ["--symbols", *[s.upper() for s in body.symbols]]
    result = run_skill(SKILLS["news"], args, timeout=240)
    return {"ok": result.get("ok"), "result": result, "view": news_view(result)}


@app.post("/api/skills/entry")
def skill_entry(body: EntryIn, request: Request) -> dict[str, Any]:
    sess = _session(request)
    sym = body.symbol.upper().strip()
    try:
        _push_live_prices(sess, [sym])
    except Exception:
        pass
    args = ["check", sym, "--json", "--setup", body.setup]
    kite_ltp = TRADER_IN / "kite" / "ltp-live.json"
    if kite_ltp.is_file():
        args += ["--kite-ltp", str(kite_ltp)]
    result = run_skill(SKILLS["entry"], args)
    return {"ok": result.get("ok"), "result": result, "view": entry_view(result)}


@app.post("/api/skills/exit")
def skill_exit(body: ExitIn, request: Request) -> dict[str, Any]:
    args = [
        "plan",
        "--symbol", body.symbol.upper().strip(),
        "--entry", str(body.entry),
        "--or-high", str(body.or_high),
        "--or-low", str(body.or_low),
        "--stop", body.stop,
        "--target", body.target,
        "--json",
        "--write",
    ]
    result = run_skill(SKILLS["exit"], args)
    return {"ok": result.get("ok"), "result": result, "view": exit_view(result)}


def _option_ltp_fetcher(sess: Session | None):
    """Live option prices keyed by Upstox instrument key: the connected broker, else Groww's free public chain."""
    if not (sess and sess.connected()):
        return groww.ltp_fetcher()
    import options

    def fetch(contracts: list[dict[str, Any]]) -> dict[str, float]:
        out: dict[str, float] = {}
        if sess.broker == "upstox":
            raw = upstox_client.get_ltp(sess.access_token or "", [c["key"] for c in contracts])
            for val in (raw or {}).values():
                if isinstance(val, dict) and val.get("last_price") is not None:
                    key = val.get("instrument_token") or ""
                    out[key] = float(val["last_price"])
        else:
            by_sym = {options.kite_symbol(c): c["key"] for c in contracts}
            raw = kite_client.get_ltp(sess.api_key, sess.access_token or "", list(by_sym))
            for sym, val in (raw or {}).items():
                if isinstance(val, dict) and val.get("last_price") is not None and sym in by_sym:
                    out[by_sym[sym]] = float(val["last_price"])
        return out

    return fetch


@app.get("/api/index-calls")
def index_calls(request: Request, as_of: str | None = None) -> dict[str, Any]:
    sess = _session(request)
    token = sess.access_token if sess and sess.connected() and sess.broker == "upstox" else None
    return index_signals.generate(as_of, ltp_fetch=_option_ltp_fetcher(sess), upstox_token=token)


IST_OFFSET_S = 19800  # chart times are shifted so the UTC axis of the chart reads IST clock time


@app.get("/api/chart/index/{name}")
def index_chart(name: str, day: str | None = None) -> dict[str, Any]:
    """5-min candles of one session with the levels the engine sees and that day's paper trades."""
    from datetime import date, datetime

    name = name.upper()
    cfg = index_signals.INDICES.get(name)
    if not cfg:
        raise HTTPException(404, f"Unknown index {name}")
    want = date.fromisoformat(day) if day else None
    today = datetime.now(index_signals.IST).date()
    rng = "5d" if want is None or (today - want).days < 5 else "60d"
    bars = index_signals.fetch_bars(cfg["yahoo"], rng)
    by_day: dict[Any, list[Any]] = {}
    for b in bars:
        by_day.setdefault(b.t.date(), []).append(b)
    days = sorted(by_day)
    if not days:
        return {"ok": False, "error": "No candles available."}
    pick = want if want else days[-1]
    if pick not in by_day:
        return {"ok": False, "error": f"No {cfg['label']} candles for {pick} (only the last ~40 sessions are kept).",
                "days": [d.isoformat() for d in days]}
    k = days.index(pick)
    session = by_day[pick]
    prev = by_day[days[k - 1]] if k else []
    read = index_signals.analyse(name, prev + session, session[-1].end)
    try:
        j = paper_journal()
        trades = [t for t in (j.get("trades") or []) if t.get("index") == name and t.get("date") == pick.isoformat()]
    except Exception:  # noqa: BLE001
        trades = []
    return {
        "ok": True, "index": name, "label": cfg["label"], "date": pick.isoformat(),
        "days": [d.isoformat() for d in days][::-1],
        "candles": [{"time": int(b.t.timestamp()) + IST_OFFSET_S, "open": b.o, "high": b.h, "low": b.l, "close": b.c}
                    for b in session],
        "prev_close": prev[-1].c if prev else None,
        "levels": read.get("levels") or [],
        "support": read.get("support"), "resistance": read.get("resistance"), "trend": read.get("trend"),
        "trades": trades[::-1],
        "source": index_signals.BAR_SOURCE.get(cfg["yahoo"], "Yahoo"),
    }


PAPER_URL = os.environ.get(
    "PAPER_JOURNAL_URL",
    "https://raw.githubusercontent.com/chanduchimera/india-skills-live-desk/paper-data/journal.json")
_paper_cache: dict[str, Any] = {"at": 0.0, "data": None}
_missed_cache: dict[str, Any] = {"at": 0.0, "trades": []}


def _missed_calls(j: dict[str, Any]) -> list[dict[str, Any]]:
    """Calls from sessions after the runner's last update (including today so far), rebuilt by replay
    so the history never has gaps when the scheduled runner is late or skipped."""
    import time
    from datetime import date, datetime

    import paper

    if time.time() - _missed_cache["at"] < 180:
        return _missed_cache["trades"]
    try:
        last = date.fromisoformat((j.get("updated") or "2000-01-01")[:10])
        today = datetime.now(index_signals.IST).date()
        gap = sum(1 for k in range((today - last).days + 1)
                  if date.fromordinal(last.toordinal() + k).weekday() < 5)
        out = [{**t, "source": "replay", "site_replay": True}
               for t in paper._replay_trades(max(1, min(gap, 10))) if t["date"] >= last.isoformat()]
    except Exception:  # noqa: BLE001
        out = []
    _missed_cache.update(at=time.time(), trades=out)
    return out


@app.get("/api/paper")
def paper_journal() -> dict[str, Any]:
    """Server-side paper trades and daily history (written by the paper-trader GitHub workflow)."""
    import time
    import urllib.request

    import paper

    if time.time() - _paper_cache["at"] > 60 or _paper_cache["data"] is None:
        try:
            url = f"{PAPER_URL}?t={int(time.time() // 60)}" if PAPER_URL.startswith("http") else PAPER_URL
            req = urllib.request.Request(url,
                                         headers={"User-Agent": "india-public-web", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=20) as r:
                _paper_cache["data"] = json.load(r)
            _paper_cache["at"] = time.time()
        except Exception as e:  # noqa: BLE001
            if _paper_cache["data"] is None:
                return {"ok": False, "error": f"Journal not available yet: {e}"}
    j = _paper_cache["data"]
    local = live_runner.local_doc("journal.json")
    if local and (local.get("updated") or "") >= (j.get("updated") or ""):
        j = local
    lunch_gate.apply(j.get("lunch_gate"))
    trades = list(j.get("trades") or [])
    have = {t["key"] for t in trades}
    trades += [t for t in _missed_calls(j) if t["key"] not in have]
    trades.sort(key=lambda t: (t["signal_time"], t["index"]))
    return {"ok": True, "updated": j.get("updated"), "stats": paper.stats(trades),
            "stats_live": paper.stats([t for t in trades if t.get("source") == "live"]),
            "days": paper.summarise_days(trades), "trades": trades[::-1][:400], "runs": (j.get("runs") or [])[:10],
            "swing": j.get("swing"), "swing_go_live": j.get("swing_go_live"), "runner": live_runner.state,
            "swing_rules": j.get("swing_rules"), "swing_archive": j.get("swing_archive"),
            "lunch_gate": lunch_gate.summary(j.get("lunch_gate"))}


@app.on_event("startup")
def _start_live_runner() -> None:
    live_runner.start()


@app.get("/api/runner")
def runner_status() -> dict[str, Any]:
    return {"ok": True, **live_runner.state}


_swing_cache: dict[str, tuple[float, dict[str, Any]]] = {}


@app.get("/api/swing/commodity/history")
def commodity_history() -> dict[str, Any]:
    return swing_signals.commodity_history()


@app.get("/api/chart/commodity/{symbol}")
def commodity_chart(symbol: str, day: str | None = None, signal: str | None = None) -> dict[str, Any]:
    return swing_signals.commodity_chart(symbol, day, signal)


@app.get("/api/swing/{segment}")
def swing_scan(segment: str) -> dict[str, Any]:
    import time

    if segment not in swing_signals.SEGMENTS:
        raise HTTPException(404, "unknown segment")
    hit = _swing_cache.get(segment)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    res = swing_signals.scan(segment)
    _swing_cache[segment] = (time.time(), res)
    return res


@app.get("/api/swing/{segment}/backtest")
def swing_backtest(segment: str) -> dict[str, Any]:
    if segment not in swing_signals.SEGMENTS:
        raise HTTPException(404, "unknown segment")
    bt = swing_signals.backtest(segment)
    return {k: v for k, v in bt.items() if k != "all_trades"}


@app.get("/api/momentum")
def momentum_scan(force: bool = False) -> dict[str, Any]:
    return momentum_engine.scan(force=force)


@app.get("/api/momentum/backtest")
def momentum_backtest() -> dict[str, Any]:
    return momentum_engine.backtest()


@app.get("/api/momentum/stock/{symbol}")
def momentum_stock(symbol: str) -> dict[str, Any]:
    return momentum_engine.analyse(symbol)


@app.get("/api/intraday/scan")
def intraday_scan(force: bool = False) -> dict[str, Any]:
    return intraday_service.get_scan(force=force)


@app.get("/api/intraday/profiles")
def intraday_profiles() -> dict[str, Any]:
    return intraday_service.get_profiles()


@app.get("/api/intraday/strategies")
def intraday_strategies() -> dict[str, Any]:
    return intraday_service.get_strategies()


@app.get("/api/intraday/strategies/{symbol}")
def intraday_strategy(symbol: str) -> dict[str, Any]:
    return intraday_service.get_strategy(symbol)


@app.get("/api/intraday/calls")
def intraday_calls() -> dict[str, Any]:
    return intraday_service.get_calls()


@app.get("/api/intraday/failures")
def intraday_failures() -> dict[str, Any]:
    return intraday_service.get_failures()


@app.get("/api/intraday/learning")
def intraday_learning() -> dict[str, Any]:
    return intraday_service.get_learning()


@app.get("/api/intraday/levels/{symbol}")
def intraday_levels(symbol: str) -> dict[str, Any]:
    return intraday_service.get_levels(symbol)


@app.get("/api/intraday/stock/{symbol}")
def intraday_stock(symbol: str) -> dict[str, Any]:
    return intraday_service.get_stock(symbol)


@app.get("/api/builder/regime")
def builder_regime() -> dict[str, Any]:
    return builder_service.get_regime()


@app.get("/api/builder/scan")
def builder_scan() -> dict[str, Any]:
    return builder_service.get_scan()


@app.get("/api/builder/backtest")
def builder_backtest() -> dict[str, Any]:
    return builder_service.get_backtest()


@app.get("/api/builder/walkforward")
def builder_walkforward() -> dict[str, Any]:
    return builder_service.get_walkforward()


@app.get("/api/builder/signals")
def builder_signals() -> dict[str, Any]:
    return builder_service.get_signals()


@app.get("/api/builder/paper")
def builder_paper() -> dict[str, Any]:
    return builder_service.get_paper()


@app.get("/api/builder/intraday-retest")
def builder_intraday_retest() -> dict[str, Any]:
    return builder_service.get_intraday_retest()


@app.get("/api/builder/report")
def builder_report() -> dict[str, Any]:
    return builder_service.get_report()


@app.get("/api/builder/candles/{symbol}")
def builder_candles(symbol: str) -> dict[str, Any]:
    return builder_service.get_candles(symbol)


@app.get("/api/builder/levels/{symbol}")
def builder_levels(symbol: str) -> dict[str, Any]:
    return builder_service.get_levels(symbol)


@app.get("/api/builder/size")
def builder_size(entry: float, stop: float, capital: float | None = None, risk_pct: float | None = None,
                 symbol: str | None = None) -> dict[str, Any]:
    return builder_service.get_size(entry, stop, capital, risk_pct, symbol)


@app.get("/api/momentum/journal")
def momentum_journal() -> dict[str, Any]:
    return momentum_engine.resolve_journal()


@app.get("/api/data-source")
def data_source() -> dict[str, Any]:
    return groww.status()


class TrackBody(BaseModel):
    calls: list[dict[str, Any]] = Field(default_factory=list)


@app.post("/api/calls/track")
def calls_track(request: Request, body: TrackBody) -> dict[str, Any]:
    return tracker.track(body.calls, ltp_fetch=_option_ltp_fetcher(_session(request)))


@app.get("/api/index-calls/backtest")
def index_calls_backtest(sessions: int = 20) -> dict[str, Any]:
    return index_signals.backtest(sessions)


@app.get("/api/option-test")
def option_test_run(sessions: int = 55) -> dict[str, Any]:
    return option_test.run(sessions)


class SignalCallIn(BaseModel):
    text: str = ""
    paper: bool = True


@app.get("/api/signal-calls")
def signal_calls_book() -> dict[str, Any]:
    return signal_calls.snapshot()


@app.post("/api/signal-calls/parse")
def signal_calls_parse(body: SignalCallIn) -> dict[str, Any]:
    return {"ok": True, "results": signal_calls.parse_text(body.text), "live_orders": False}


@app.post("/api/signal-calls/run")
def signal_calls_run(body: SignalCallIn) -> dict[str, Any]:
    return signal_calls.run(body.text, paper=True)


@app.post("/api/signal-calls/reset")
def signal_calls_reset() -> dict[str, Any]:
    return signal_calls.reset()


@app.get("/api/expiry-calls")
def expiry_calls(request: Request, as_of: str | None = None) -> dict[str, Any]:
    return expiry_signals.generate(as_of, ltp_fetch=_option_ltp_fetcher(_session(request)))


@app.get("/api/expiry-calls/backtest")
def expiry_calls_backtest(sessions: int = 55, all_days: bool = False) -> dict[str, Any]:
    return expiry_signals.backtest(max(1, min(int(sessions), 55)), all_days=all_days)


@app.post("/api/skills/timemachine")
def skill_timemachine() -> dict[str, Any]:
    result = run_skill(SKILLS["timemachine"], ["run", "--json", "--write"], timeout=300)
    return {"ok": result.get("ok"), "result": result, "view": timemachine_view(result)}


@app.post("/api/skills/strategy-lab")
def skill_strategy_lab(body: StrategyLabIn, request: Request) -> dict[str, Any]:
    """One-click: Entry (ORB) → Exit plan → Time Machine backtest."""
    ensure_workspace()
    sym = body.symbol.upper().strip()
    sess = _session(request)
    try:
        _push_live_prices(sess, [sym])
    except Exception:
        pass

    entry_args = ["check", sym, "--json", "--write", "--setup", body.setup]
    kite_ltp = TRADER_IN / "kite" / "ltp-live.json"
    if kite_ltp.is_file():
        entry_args += ["--kite-ltp", str(kite_ltp)]
    entry_res = run_skill(SKILLS["entry"], entry_args, timeout=240)
    entry = entry_res.get("json") or {}
    orng = entry.get("opening_range") or {}
    or_high = orng.get("high")
    or_low = orng.get("low")
    if or_high is None or or_low is None:
        payload = {
            "ok": False,
            "error": entry_res.get("stderr") or entry_res.get("stdout") or "No opening range from Entry",
            "entry": entry_res,
        }
        payload["view"] = strategy_lab_view(payload)
        return payload

    trig = entry.get("trigger") or {}
    if trig.get("price") or trig.get("close"):
        entry_px = float(trig.get("price") or trig.get("close"))
        entry_time = str(trig.get("time") or trig.get("close_time") or body.entry_time)
        mode = "live_trigger"
    else:
        # Plan-ahead breakout at OR high so Time Machine can still backtest the rule
        entry_px = float(or_high)
        entry_time = body.entry_time
        mode = "plan_ahead_or_high"

    exit_args = [
        "plan",
        "--symbol", sym,
        "--entry", str(entry_px),
        "--or-high", str(or_high),
        "--or-low", str(or_low),
        "--stop", body.stop,
        "--target", body.target,
        "--time", entry_time,
        "--setup", body.setup,
        "--json",
        "--write",
    ]
    exit_res = run_skill(SKILLS["exit"], exit_args)
    if not (exit_res.get("json") or exit_res.get("ok")):
        payload = {
            "ok": False,
            "error": exit_res.get("stderr") or "Exit plan failed",
            "entry": entry_res,
            "plan": exit_res,
            "mode": mode,
        }
        payload["view"] = strategy_lab_view(payload)
        return payload

    tm_args = [
        "run", "--json", "--write",
        "--risk-inr", str(body.risk_inr),
        "--replays", str(max(500, min(int(body.replays), 10000))),
    ]
    tm_res = run_skill(SKILLS["timemachine"], tm_args, timeout=300)
    payload = {
        "ok": bool(tm_res.get("ok") or tm_res.get("json")),
        "mode": mode,
        "entry": entry_res,
        "plan": exit_res,
        "timemachine": tm_res,
    }
    if not payload["ok"]:
        payload["error"] = tm_res.get("stderr") or tm_res.get("stdout") or "Time Machine failed"
    payload["view"] = strategy_lab_view(payload)
    return payload


@app.post("/api/skills/budget")
def skill_budget(body: BudgetIn) -> dict[str, Any]:
    args = ["--json"]
    if body.budget is not None:
        args += ["--budget", str(body.budget)]
    if body.write:
        args += ["--write"]
    result = run_skill(SKILLS["budget"], args)
    return {"ok": result.get("ok"), "result": result, "view": generic_view("Budget / size", result)}


@app.post("/api/skills/risk")
def skill_risk(request: Request) -> dict[str, Any]:
    sess = _session(request)
    args = ["--json"]
    kite_ltp = TRADER_IN / "kite" / "ltp-live.json"
    if sess and sess.connected() and kite_ltp.is_file():
        args += ["--kite-ltp", str(kite_ltp)]
    result = run_skill(SKILLS["risk"], args)
    return {"ok": result.get("ok"), "result": result, "view": generic_view("Risk check", result)}


@app.post("/api/skills/alerts/add")
def skill_alerts_add(body: AlertIn) -> dict[str, Any]:
    sym = body.symbol.upper().strip()
    results = []
    if body.above is not None:
        args = ["add", "--symbol", sym, "--above", str(body.above)]
        if body.date:
            args += ["--date", body.date]
        if body.note:
            args += ["--note", body.note]
        results.append(run_skill(SKILLS["alerts"], args))
    if body.stop is not None:
        args = ["add", "--symbol", sym, "--stop", str(body.stop)]
        if body.date:
            args += ["--date", body.date]
        if body.note:
            args += ["--note", body.note]
        results.append(run_skill(SKILLS["alerts"], args))
    if not results:
        raise HTTPException(400, "Provide above and/or stop")
    text = "\n".join(r.get("stdout") or "" for r in results)
    return {"ok": all(r.get("ok") for r in results), "results": results, "view": text_view("Alerts added", text)}


@app.get("/api/skills/alerts/list")
def skill_alerts_list() -> dict[str, Any]:
    result = run_skill(SKILLS["alerts"], ["list"])
    return {"ok": True, "result": result, "view": text_view("Alert rules", result.get("stdout") or "")}


@app.post("/api/skills/alerts/check")
def skill_alerts_check(request: Request) -> dict[str, Any]:
    sess = _session(request)
    args = ["check"]
    if sess and sess.connected():
        kite_ltp = TRADER_IN / "kite" / "ltp-live.json"
        if kite_ltp.is_file():
            args += ["--kite-ltp", str(kite_ltp)]
    result = run_skill(SKILLS["alerts"], args)
    text = (result.get("stdout") or "") + (("\n" + result.get("stderr")) if result.get("stderr") else "")
    return {"ok": True, "result": result, "view": text_view("Alert check", text)}


@app.post("/api/skills/analyst")
def skill_analyst(body: SymbolIn) -> dict[str, Any]:
    result = run_skill(SKILLS["analyst"], [body.symbol.upper().strip(), "--json"], timeout=240)
    return {"ok": result.get("ok"), "result": result, "view": generic_view(f"Analyst — {body.symbol.upper()}", result)}


@app.post("/api/skills/insiders")
def skill_insiders(body: InsidersIn) -> dict[str, Any]:
    mode = (body.mode or "new").lower()
    if mode == "pit":
        if not body.symbol:
            raise HTTPException(400, "symbol required for PIT")
        args = ["pit", body.symbol.upper().strip(), "--json"]
    elif mode == "deals":
        args = ["deals", "--json"]
        if body.symbol:
            args += ["--symbol", body.symbol.upper().strip()]
    else:
        args = ["new", "--json"]
    result = run_skill(SKILLS["insiders"], args, timeout=240)
    return {"ok": result.get("ok"), "result": result, "view": generic_view("Insiders", result)}


@app.post("/api/skills/broker/show")
def skill_broker_show() -> dict[str, Any]:
    result = run_skill(SKILLS["broker"], ["show"])
    return {
        "ok": True,
        "result": result,
        "view": text_view("Broker tickets (paper only)", result.get("stdout") or result.get("stderr") or "No tickets"),
    }


@app.exception_handler(Exception)
async def on_error(request: Request, exc: Exception):  # noqa: ARG001
    if isinstance(exc, HTTPException):
        return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
