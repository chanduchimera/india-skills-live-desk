"""India Skills Public Web — Kite live data + skill runners. Paper orders only."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from kite_client import (
    exchange_token,
    get_ltp,
    get_profile,
    login_url,
    normalize_ltp_map,
    write_prices_json,
)
from formatters import (
    entry_view,
    exit_view,
    generic_view,
    ltp_view,
    news_view,
    scan_view,
    text_view,
)
from sessions import STORE, Session
from skill_runner import SKILLS, TRADER_IN, catalog, ensure_workspace, run_skill

STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "iskills_sid"
PUBLIC_BASE = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")

app = FastAPI(title="India Skills Public Web", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


class ConnectIn(BaseModel):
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


def _sid(request: Request) -> str | None:
    return request.cookies.get(COOKIE)


def _session(request: Request, required: bool = False) -> Session | None:
    sess = STORE.get(_sid(request))
    if required and (sess is None or not sess.connected()):
        raise HTTPException(401, "Connect Kite for live data first")
    return sess


def _base(request: Request) -> str:
    if PUBLIC_BASE:
        return PUBLIC_BASE
    return str(request.base_url).rstrip("/")


@app.get("/", response_class=HTMLResponse)
def home() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "india-skills-public-web", "orders": "paper_only"}


@app.get("/api/catalog")
def api_catalog() -> dict[str, Any]:
    return {"skills": catalog(), "broker": "zerodha_kite", "orders": "paper_only"}


@app.get("/api/session")
def api_session(request: Request) -> dict[str, Any]:
    sess = _session(request)
    if not sess:
        return {"connected": False, "broker": "zerodha_kite", "orders": "paper_only", "live_data": False}
    return sess.public()


@app.post("/api/kite/connect")
def kite_connect(body: ConnectIn, request: Request, response: Response) -> dict[str, Any]:
    sess = STORE.create(body.api_key, body.api_secret)
    response.set_cookie(
        COOKIE,
        sess.sid,
        httponly=True,
        samesite="lax",
        secure=bool(PUBLIC_BASE.startswith("https")),
        max_age=60 * 60 * 14,
    )
    # Redirect URL must be whitelisted in Kite developer app.
    redirect = f"{_base(request)}/api/kite/callback"
    return {
        "ok": True,
        "login_url": login_url(sess.api_key),
        "redirect_url_to_whitelist": redirect,
        "message": "Open login_url, sign in at Zerodha. Then you return here with live access.",
    }


@app.get("/api/kite/callback")
def kite_callback(request: Request, request_token: str | None = None, status: str | None = None) -> RedirectResponse:
    if status and status != "success":
        return RedirectResponse(url="/?kite=failed", status_code=302)
    if not request_token:
        raise HTTPException(400, "Missing request_token")
    sess = _session(request)
    if not sess:
        raise HTTPException(401, "Start connect from the website first (API key form)")
    try:
        data = exchange_token(sess.api_key, sess.api_secret, request_token)
        access = data.get("access_token")
        if not access:
            raise RuntimeError("No access_token from Kite")
        profile = {}
        try:
            profile = get_profile(sess.api_key, access)
        except Exception:
            profile = {}
        STORE.set_token(
            sess.sid,
            access,
            user_id=str(data.get("user_id") or profile.get("user_id") or ""),
            user_name=str(profile.get("user_name") or data.get("user_name") or ""),
        )
    except Exception as e:
        return RedirectResponse(url=f"/?kite=error&msg={str(e)[:80]}", status_code=302)
    return RedirectResponse(url="/?kite=ok", status_code=302)


@app.post("/api/kite/disconnect")
def kite_disconnect(request: Request, response: Response) -> dict[str, Any]:
    STORE.delete(_sid(request))
    response.delete_cookie(COOKIE)
    return {"ok": True, "connected": False}


@app.post("/api/ltp")
def api_ltp(body: LtpIn, request: Request) -> dict[str, Any]:
    sess = _session(request, required=True)
    assert sess and sess.access_token
    instruments = [f"NSE:{s.strip().upper()}" for s in body.symbols if s.strip()]
    raw = get_ltp(sess.api_key, sess.access_token, instruments)
    prices = normalize_ltp_map(raw)
    ensure_workspace()
    write_prices_json(TRADER_IN / "prices.json", prices, source="kite")
    return {
        "ok": True,
        "source": "kite",
        "prices": prices,
        "view": ltp_view(prices),
    }


def _push_live_prices(sess: Session, symbols: list[str]) -> dict[str, float]:
    if not sess.connected() or not symbols:
        return {}
    instruments = [f"NSE:{s.strip().upper()}" for s in symbols if s.strip()]
    raw = get_ltp(sess.api_key, sess.access_token or "", instruments)
    prices = normalize_ltp_map(raw)
    ensure_workspace()
    write_prices_json(TRADER_IN / "prices.json", prices, source="kite")
    # Also write a kite-ltp file for skill CLIs that accept --kite-ltp / --price
    kite_dir = TRADER_IN / "kite"
    kite_dir.mkdir(parents=True, exist_ok=True)
    (kite_dir / "ltp-live.json").write_text(
        __import__("json").dumps({"status": "success", "data": raw}, indent=2),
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
    if sess and sess.connected() and syms:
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
    if sess and sess.connected():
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


@app.post("/api/skills/timemachine")
def skill_timemachine() -> dict[str, Any]:
    result = run_skill(SKILLS["timemachine"], ["run", "--json"], timeout=300)
    return {"ok": result.get("ok"), "result": result, "view": generic_view("Time Machine", result)}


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
