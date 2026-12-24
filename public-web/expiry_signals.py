"""Expiry-day risk trades for NIFTY, BANKNIFTY and SENSEX.

Runs only on an index's own expiry day. Fires only on two setups:
  * Breakout: a strong 5-minute candle closes through a key level for the first time today.
  * News shock: a sudden candle several times the normal size (the price footprint of news).
Calls use the same-day expiry option, where small index moves give large premium moves,
so they are high risk / high reward. Education and paper trading only.
"""

from __future__ import annotations

import re
import time as _time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, time as dtime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from index_signals import IST, INDICES, Bar, atr, ema, fetch_bars, r2

RR = 4.0
FIRST_ENTRY = dtime(9, 30)
LAST_ENTRY = dtime(14, 30)
EXIT_BY = dtime(15, 15)
AVG_BARS = 12  # "normal" candle size = average range of the previous 12 bars
BODY_ATR = 0.6  # breakout candle body at least this many ATR
BODY_SHARE = 0.6  # body at least this share of the candle range
CLOSE_NEAR_EXTREME = 0.3  # close in the top (CE) / bottom (PE) 30% of the candle
EXPANSION = 1.5  # breakout candle range vs the normal candle size
SHOCK = 2.5  # news shock: candle range this many times the normal size
SHOCK_BODY_SHARE = 0.6
SHOCK_MIN_BARS = 6  # no shock calls on the first 30 minutes of candles
SL_MODE = "mid"  # stop at the breakout candle's midpoint ("mid"), its far end ("bar"), or the level ("level")
MIN_STOP_ATR = 0.6
MAX_STOP_ATR = 2.0
TREND_FILTER = True  # candle must close on the right side of EMA21
BREAKEVEN_AT_R = 1.0
TRAIL_AT_R = 2.0
MAX_CALLS_PER_DAY = 2  # per index; also stops for the day after a stopped-out call
COOLDOWN_MIN = 30
# option leg
OTM_DELTA = 0.45  # ATM or one step OTM: cheap premium with full gamma on expiry day
DELTA_BAND = (0.35, 0.55)
MIN_PREMIUM_RR = 3.0
TARGET_HOLD_MIN = 20  # backtest: targets came in ~10-20 min, stops within ~5
STOP_HOLD_MIN = 5
CHASE_LIMIT_R = 0.2

NEWS_FEED = "https://news.google.com/rss/search?q=%s&hl=en-IN&gl=IN&ceid=IN:en"
NEWS_QUERY = ("(Nifty OR Sensex OR \"Bank Nifty\" OR RBI OR Fed OR \"stock market\" OR "
              "inflation OR GDP OR crude OR tariff OR rupee) when:1d")
NEWS_HOT = re.compile(
    r"\b(RBI|Fed|FOMC|rate cut|rate hike|repo|inflation|CPI|GDP|tariff|war|ceasefire|crude|"
    r"budget|SEBI|crash|surge|plunge|rally|sell-?off|record high|FII|election|policy)\b", re.I)
_NEWS: tuple[float, list[dict[str, Any]]] | None = None


# ---------------------------------------------------------------- expiry calendar

def _rule_expiry(name: str, d: date) -> date:
    kind, wd = INDICES[name]["expiry"]
    if kind == "weekly":
        return d + timedelta(days=wd - d.weekday())
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    while last.weekday() != wd:
        last -= timedelta(days=1)
    return last


def is_expiry_day(name: str, d: date, trading_days: list[date]) -> bool:
    """Rule-based expiry (Nifty Tue weekly, Sensex Thu weekly, Bank Nifty last Tue monthly);
    if that day was a holiday, the previous trading day of the same week expires."""
    target = _rule_expiry(name, d)
    if d == target:
        return True
    if d > target or target - d > timedelta(days=4):
        return False
    if target <= max(trading_days):  # target is in the data and was skipped: holiday
        week = [x for x in trading_days if target - timedelta(days=target.weekday()) <= x <= target]
        return bool(week) and week[-1] == d and target not in trading_days
    return False


def live_expiry_today(name: str, now: datetime) -> tuple[bool, str | None]:
    """Exact answer from the listed contracts; falls back to the weekday rule."""
    try:
        import options

        exps = sorted({c["expiry"] for c in options._contracts(INDICES[name]["exchange"])
                       if c["index"] == name and c["expiry"].date() >= now.date()})
        if exps:
            return exps[0].date() == now.date(), exps[0].strftime("%a %d-%b-%Y")
    except Exception:  # noqa: BLE001
        pass
    nxt = _rule_expiry(name, now.date())
    if nxt < now.date():
        nxt = _rule_expiry(name, now.date() + timedelta(days=7 if INDICES[name]["expiry"][0] == "weekly" else 31))
    return nxt == now.date(), nxt.strftime("%a %d-%b-%Y")


# ---------------------------------------------------------------- news

def headlines(max_age_h: float = 6.0, limit: int = 8) -> list[dict[str, Any]]:
    global _NEWS
    if _NEWS and _time.time() - _NEWS[0] < 300:
        items = _NEWS[1]
    else:
        url = NEWS_FEED % urllib.parse.quote(NEWS_QUERY)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        items = []
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                root = ET.fromstring(r.read())
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                try:
                    when = parsedate_to_datetime(it.findtext("pubDate") or "").astimezone(IST)
                except Exception:  # noqa: BLE001
                    continue
                items.append({"title": title, "time": when, "link": it.findtext("link") or "",
                              "hot": bool(NEWS_HOT.search(title))})
        except Exception:  # noqa: BLE001
            items = []
        items.sort(key=lambda x: x["time"], reverse=True)
        _NEWS = (_time.time(), items)
    cutoff = datetime.now(IST) - timedelta(hours=max_age_h)
    out = [x for x in items if x["time"] >= cutoff]
    out.sort(key=lambda x: (not x["hot"], -x["time"].timestamp()))
    return [{"title": x["title"], "time": f"{x['time']:%d-%b %H:%M}", "link": x["link"], "hot": x["hot"]}
            for x in out[:limit]]


# ---------------------------------------------------------------- levels

def _break_levels(prev: list[Bar], before: list[Bar]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if prev:
        H, L, C = max(x.h for x in prev), min(x.l for x in prev), prev[-1].c
        P = (H + L + C) / 3
        out += [{"name": "Prev day high", "price": H}, {"name": "Prev day low", "price": L},
                {"name": "R1", "price": 2 * P - L}, {"name": "S1", "price": 2 * P - H},
                {"name": "R2", "price": P + (H - L)}, {"name": "S2", "price": P - (H - L)}]
    if len(before) >= 3:
        orb = before[:3]
        out += [{"name": "Opening range high", "price": max(x.h for x in orb)},
                {"name": "Opening range low", "price": min(x.l for x in orb)}]
    if len(before) >= 6:
        out += [{"name": "Day high so far", "price": max(x.h for x in before)},
                {"name": "Day low so far", "price": min(x.l for x in before)}]
    return out


# ---------------------------------------------------------------- core

def _signal(prev: list[Bar], today: list[Bar], history: list[Bar], a: float) -> dict[str, Any] | None:
    """Look at the last closed bar only. Returns the setup or None."""
    x = today[-1]
    before = today[:-1]
    if len(before) < 3:
        return None
    ref = history[-AVG_BARS - 1:-1]
    normal = sum(b.rng for b in ref) / len(ref) if ref else a
    if x.rng <= 0 or normal <= 0:
        return None
    e21 = ema([b.c for b in history], 21)[-1]
    long = x.green
    body_share = x.body / x.rng
    close_pos = (x.c - x.l) / x.rng if long else (x.h - x.c) / x.rng
    expansion = x.rng / normal
    base = {"bar": x, "normal": normal, "expansion": expansion, "body_share": body_share,
            "close_pos": close_pos, "ema21": e21, "direction": "long" if long else "short"}

    # opening candles are always big, so a shock only counts once the session has settled
    if (len(before) >= SHOCK_MIN_BARS and expansion >= SHOCK and body_share >= SHOCK_BODY_SHARE
            and close_pos >= 1 - CLOSE_NEAR_EXTREME):
        return {**base, "setup": "News shock", "level": None}

    if (x.body < BODY_ATR * a or body_share < BODY_SHARE or close_pos < 1 - CLOSE_NEAR_EXTREME
            or expansion < EXPANSION):
        return None
    levels = _break_levels(prev, before)
    crossed = []
    for lv in levels:
        p = lv["price"]
        if long and before[-1].c <= p < x.c and all(b.c <= p for b in before):
            crossed.append(lv)
        elif not long and before[-1].c >= p > x.c and all(b.c >= p for b in before):
            crossed.append(lv)
    if not crossed:
        return None
    lv = max(crossed, key=lambda l: l["price"]) if long else min(crossed, key=lambda l: l["price"])
    return {**base, "setup": "Breakout", "level": lv}


def _stop(sig: dict[str, Any], a: float) -> float:
    x, long = sig["bar"], sig["direction"] == "long"
    if SL_MODE == "bar" or sig["level"] is None and SL_MODE == "level":
        s = x.l if long else x.h
    elif SL_MODE == "level":
        s = sig["level"]["price"] - (0.2 * a if long else -0.2 * a)
    else:
        s = (x.h + x.l) / 2
    if long:
        return min(s, x.c - MIN_STOP_ATR * a)
    return max(s, x.c + MIN_STOP_ATR * a)


def analyse(name: str, bars: list[Bar], now: datetime, expiry: bool, taken: list[dict[str, Any]] | None = None
            ) -> dict[str, Any]:
    cfg = INDICES[name]
    bars = [x for x in bars if x.end <= now]
    by_day: dict[date, list[Bar]] = {}
    for x in bars:
        by_day.setdefault(x.t.date(), []).append(x)
    days = sorted(by_day)
    out: dict[str, Any] = {"index": name, "label": cfg["label"], "status": "NO_DATA", "checks": [],
                           "expiry_today": expiry}
    if not days:
        out["message"] = "No closed 5-minute bars yet."
        return out
    day = days[-1]
    today = by_day[day]
    prev = by_day[days[-2]] if len(days) >= 2 else []
    history = [x for d in days[-2:] for x in by_day[d]]
    last = today[-1]
    out.update({"session_date": day.isoformat(), "live_session": day == now.date(), "ltp": r2(last.c),
                "last_bar": f"{last.t:%H:%M}", "day_high": r2(max(x.h for x in today)),
                "day_low": r2(min(x.l for x in today))})
    if prev:
        out["change_pct"] = r2((last.c / prev[-1].c - 1) * 100)
    a = atr(history)
    out["atr"] = r2(a)
    checks: list[dict[str, Any]] = []

    def check(n: str, ok: bool, detail: str) -> None:
        checks.append({"check": n, "ok": bool(ok), "detail": detail})

    check("Expiry day for this index", expiry,
          "Today is this index's expiry: same-day options move fastest" if expiry
          else "Not this index's expiry day, so no risk trades here")
    sig = _signal(prev, today, history, a) if len(today) >= 4 else None
    if sig:
        x = sig["bar"]
        stats = (f"candle {x.t:%H:%M} range {x.rng:.1f} = {sig['expansion']:.1f}x normal ({sig['normal']:.1f}), "
                 f"body {sig['body_share'] * 100:.0f}% of range, closed in the "
                 f"{'top' if sig['direction'] == 'long' else 'bottom'} {(1 - sig['close_pos']) * 100:.0f}%")
        if sig["setup"] == "Breakout":
            lv = sig["level"]
            check("Breakout or news shock", True,
                  f"Breakout: first close {'above' if sig['direction'] == 'long' else 'below'} "
                  f"{lv['name']} {lv['price']:.2f} today; {stats}")
        else:
            check("Breakout or news shock", True, f"News-type shock: {stats} (need {SHOCK:g}x+)")
        trend_ok = not TREND_FILTER or ((x.c > sig["ema21"]) if sig["direction"] == "long" else (x.c < sig["ema21"]))
        check("With the short-term trend", trend_ok, f"Close {x.c:.2f} vs EMA21 {sig['ema21']:.2f}")
    else:
        check("Breakout or news shock", False,
              f"Last candle is neither a strong first-time break of a key level "
              f"({EXPANSION:g}x normal size, body {BODY_ATR:g} ATR+) nor a {SHOCK:g}x shock candle")

    call = None
    if sig:
        long = sig["direction"] == "long"
        entry = last.c
        sl = _stop(sig, a)
        risk = abs(entry - sl)
        target = entry + RR * risk if long else entry - RR * risk
        check("Stop loss width OK", risk <= MAX_STOP_ATR * a,
              f"SL {risk:.2f} pts = {risk / a:.2f} ATR (min {MIN_STOP_ATR:g}, max {MAX_STOP_ATR:g} ATR)")
        sign = 1 if long else -1
        call = {
            "index": name, "direction": direction_word(long), "setup": sig["setup"],
            "option_type": "CE" if long else "PE",
            "entry": r2(entry), "stop_loss": r2(sl), "target": r2(target),
            "risk_points": r2(risk), "sl_points": r2(risk), "target_points": r2(RR * risk), "rr": f"1:{RR:g}",
            "risk_atr": r2(risk / a),
            "breakeven_trigger": r2(entry + sign * BREAKEVEN_AT_R * risk) if BREAKEVEN_AT_R else None,
            "trail_trigger": r2(entry + sign * TRAIL_AT_R * risk) if TRAIL_AT_R else None,
            "trail_stop": r2(entry + sign * risk) if TRAIL_AT_R else None,
            "level": {"name": sig["level"]["name"], "price": r2(sig["level"]["price"])} if sig["level"] else None,
        }
    else:
        check("Stop loss width OK", False, "Needs a setup first")

    taken = taken or []
    today_calls = [c for c in taken if c["date"] == day.isoformat() and c["index"] == name]
    lost = any(c.get("result") == "stop" for c in today_calls)
    cooling = False
    if today_calls:
        hh, mm = (int(p) for p in today_calls[-1]["time"].split(":"))
        cooling = now - now.replace(hour=hh, minute=mm, second=0, microsecond=0) < timedelta(minutes=COOLDOWN_MIN)
    check("Daily risk limit", len(today_calls) < MAX_CALLS_PER_DAY and not lost and not cooling,
          f"Max {MAX_CALLS_PER_DAY} risk trades per index per day, none after a full stop-loss, "
          f"{COOLDOWN_MIN} min between calls ({len(today_calls)} taken"
          f"{', one stopped out' if lost else ''}{', cooling down' if cooling else ''})")
    t = now.time()
    check("Inside trading window", out["live_session"] and FIRST_ENTRY <= t <= LAST_ENTRY,
          f"New risk trades only {FIRST_ENTRY:%H:%M}-{LAST_ENTRY:%H:%M} IST on a live session (now {now:%H:%M})")

    out["checks"] = checks
    out["passed"] = sum(c["ok"] for c in checks)
    out["total"] = len(checks)
    out["status"] = "READY" if all(c["ok"] for c in checks) else ("WATCH" if expiry else "NOT_EXPIRY")
    out["missing"] = [c["check"] for c in checks if not c["ok"]]
    if call:
        x = sig["bar"]
        reasons = []
        if sig["setup"] == "Breakout":
            lv = sig["level"]
            reasons.append(f"Breakout: the {x.t:%H:%M} candle closed {x.c:.2f}, "
                           f"{'above' if long else 'below'} {lv['name']} {lv['price']:.2f} for the first time today.")
        else:
            reasons.append(f"News shock: the {x.t:%H:%M} candle moved {x.rng:.1f} pts, {sig['expansion']:.1f}x the "
                           f"normal {sig['normal']:.1f}-pt candle. Moves this sudden usually follow news or big orders.")
        reasons.append(f"Strong candle: body {sig['body_share'] * 100:.0f}% of its range, closed near the "
                       f"{'high' if long else 'low'}, {sig['expansion']:.1f}x normal size: buyers/sellers in control.")
        reasons.append(f"Stop loss {call['stop_loss']:.2f} = {call['sl_points']:.2f} pts "
                       + ("(middle of the breakout candle: if price gives back half the candle, the breakout failed)."
                          if SL_MODE == "mid" else "."))
        reasons.append(f"Target {call['target']:.2f} = {call['target_points']:.2f} pts (1:{RR:g}). "
                       f"Manage: SL to entry at {call['breakeven_trigger']}, lock +1R at {call['trail_trigger']}, "
                       f"exit by {EXIT_BY:%H:%M}.")
        reasons.append("Expiry-day risk: same-day options can double or go to zero within an hour. "
                       "Use 1 lot or half your normal size.")
        call.update({
            "id": f"EXP-{name}-{day.isoformat()}-{x.t:%H%M}-{call['direction']}",
            "generated_at": f"{x.end:%H:%M}", "date": day.isoformat(), "reasons": reasons,
            "data_points": [
                {"item": "Index LTP", "value": out["ltp"]},
                {"item": "Change %", "value": out.get("change_pct")},
                {"item": "Day high / low", "value": f"{out['day_high']} / {out['day_low']}"},
                {"item": "ATR(14, 5-min)", "value": out["atr"]},
                {"item": "Signal candle", "value": f"{x.t:%H:%M} O{x.o:.1f} H{x.h:.1f} L{x.l:.1f} C{x.c:.1f}"},
                {"item": "Normal candle size", "value": r2(sig["normal"])},
                {"item": "EMA21", "value": r2(sig["ema21"])},
            ],
        })
        out["call"] = call
    return out


def direction_word(long: bool) -> str:
    return "long" if long else "short"


def _outcome(call: dict[str, Any], after: list[Bar]) -> dict[str, Any]:
    long = call["direction"] == "long"
    entry, sl, tgt, risk = call["entry"], call["stop_loss"], call["target"], call["risk_points"]
    stage = "stop"
    for x in after:
        if x.t.time() >= EXIT_BY:
            break
        if (x.l <= sl) if long else (x.h >= sl):
            r = ((sl - entry) if long else (entry - sl)) / risk
            return {"result": stage, "R": round(r, 2), "exit_time": f"{x.t:%H:%M}", "exit": round(sl, 2),
                    "mins": (x.t - after[0].t).seconds // 60 if after else 0}
        if (x.h >= tgt) if long else (x.l <= tgt):
            return {"result": "target", "R": RR, "exit_time": f"{x.t:%H:%M}", "exit": tgt,
                    "mins": (x.t - after[0].t).seconds // 60}
        best = ((x.h - entry) if long else (entry - x.l)) / risk
        if TRAIL_AT_R and best >= TRAIL_AT_R and stage != "trail +1R":
            sl, stage = (entry + risk if long else entry - risk), "trail +1R"
        elif BREAKEVEN_AT_R and best >= BREAKEVEN_AT_R and stage == "stop":
            sl, stage = entry, "breakeven"
    rest = [x for x in after if x.t.time() < EXIT_BY]
    if not rest:
        return {"result": "open", "R": 0.0, "exit_time": None, "exit": None, "mins": 0}
    px = rest[-1].c
    return {"result": "time exit", "R": round(((px - entry) if long else (entry - px)) / risk, 2),
            "exit_time": f"{rest[-1].end:%H:%M}", "exit": round(px, 2), "mins": (rest[-1].t - after[0].t).seconds // 60}


def backtest(sessions: int = 55, all_days: bool = False) -> dict[str, Any]:
    """Replay expiry days (or every day with all_days=True, for a bigger sample of the same rules)."""
    trades: list[dict[str, Any]] = []
    errors: list[str] = []
    expiry_days: dict[str, int] = {}
    for name, cfg in INDICES.items():
        try:
            all_bars = fetch_bars(cfg["yahoo"], "60d")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            continue
        by_day: dict[date, list[Bar]] = {}
        for x in all_bars:
            by_day.setdefault(x.t.date(), []).append(x)
        ordered = sorted(by_day)
        expiry_days[name] = 0
        for i, d in enumerate(ordered):
            if i == 0 or i < len(ordered) - sessions:
                continue
            exp = is_expiry_day(name, d, ordered)
            expiry_days[name] += exp
            if not (exp or all_days):
                continue
            day_bars = by_day[d]
            bars = by_day[ordered[i - 1]] + day_bars
            taken: list[dict[str, Any]] = []
            last_call: datetime | None = None
            for x in day_bars:
                now = x.end
                if not (FIRST_ENTRY <= now.time() <= LAST_ENTRY):
                    continue
                if last_call and now - last_call < timedelta(minutes=COOLDOWN_MIN):
                    continue
                res = analyse(name, bars, now, True, taken)
                if not res.get("call") or any(not c["ok"] for c in res["checks"]
                                               if c["check"] != "Inside trading window"):
                    continue
                call = res["call"]
                o = _outcome(call, [b for b in day_bars if b.t >= now])
                rec = {"date": d.isoformat(), "time": call["generated_at"], "index": name, "expiry_day": exp,
                       "setup": call["setup"], "side": call["option_type"],
                       "level": call["level"]["name"] if call["level"] else "—",
                       "entry": call["entry"], "stop_loss": call["stop_loss"], "target": call["target"],
                       "sl_points": call["sl_points"], "target_points": call["target_points"], **o}
                trades.append(rec)
                taken.append(rec)
                last_call = now
    trades.sort(key=lambda t: (t["date"], t["time"], t["index"]))
    return {"ok": True, "sessions": sessions, "all_days": all_days, "trades": trades,
            "expiry_days": expiry_days, "summary": summarise(trades),
            "summary_expiry": summarise([t for t in trades if t["expiry_day"]]),
            "errors": errors,
            "note": f"Index points before option effects. 1:{RR:g}, SL to entry at +{BREAKEVEN_AT_R:g}R, "
                    f"lock +1R at +{TRAIL_AT_R:g}R, exit by {EXIT_BY:%H:%M}. A bar touching stop and target "
                    f"counts as stop. Max {MAX_CALLS_PER_DAY} per index per day, none after a stop."}


def _session_so_far(name: str, bars: list[Bar], now: datetime) -> list[dict[str, Any]]:
    """Calls this engine already gave today before `now`, with how they have played out so far."""
    day_bars = [b for b in bars if b.t.date() == now.date() and b.end <= now]
    if not day_bars:
        return []
    prior = [b for b in bars if b.t.date() < now.date()]
    prev = [b for b in prior if b.t.date() == prior[-1].t.date()] if prior else []
    taken: list[dict[str, Any]] = []
    last_call: datetime | None = None
    for x in day_bars[:-1]:
        t = x.end
        if not (FIRST_ENTRY <= t.time() <= LAST_ENTRY):
            continue
        if last_call and t - last_call < timedelta(minutes=COOLDOWN_MIN):
            continue
        res = analyse(name, prev + day_bars, t, True, taken)
        if not res.get("call") or any(not c["ok"] for c in res["checks"] if c["check"] != "Inside trading window"):
            continue
        c = res["call"]
        o = _outcome(c, [b for b in day_bars if b.t >= t])
        if o["result"] == "time exit":
            o["result"] = "open"
        taken.append({"date": now.date().isoformat(), "index": name, "time": c["generated_at"],
                      "setup": c["setup"], "side": c["option_type"], "entry": c["entry"],
                      "stop_loss": c["stop_loss"], "target": c["target"], **o})
        last_call = t
    return taken


def generate(as_of: str | None = None, ltp_fetch: Any = None) -> dict[str, Any]:
    import options

    real_now = datetime.now(IST)
    now = real_now
    if as_of:
        s = as_of.strip()
        try:
            now = datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        except ValueError:
            hh, mm = (int(p) for p in s.split(":"))
            now = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    replay = bool(as_of)
    rng = "60d" if (real_now - now) > timedelta(days=3) else "5d"
    results = []
    vix = None
    for name, cfg in INDICES.items():
        try:
            bars = fetch_bars(cfg["yahoo"], rng)
            days = sorted({b.t.date() for b in bars if b.end <= now})
            if now.date() == real_now.date():
                exp, nxt = live_expiry_today(name, now)
            else:
                exp, nxt = is_expiry_day(name, now.date(), days or [now.date()]), None
            taken = _session_so_far(name, bars, now) if exp else []
            res = analyse(name, bars, now, exp, taken)
            res["next_expiry"] = nxt
            res["today_calls"] = taken
            if res["status"] == "READY":
                if vix is None:
                    vix = options.india_vix()
                call = res["call"]
                try:
                    fetch = ltp_fetch
                    if replay:
                        import option_prices

                        fetch = option_prices.fetcher(now)
                    op = options.plan(call, now, ltp_fetch=fetch, vix=vix, same_day=True,
                                      target_delta=OTM_DELTA, band=DELTA_BAND, stop_hold=STOP_HOLD_MIN,
                                      target_hold=TARGET_HOLD_MIN, chase_r=CHASE_LIMIT_R)
                except Exception as e:  # noqa: BLE001
                    op = {"ok": False, "error": str(e)}
                call["option_plan"] = op
                if op.get("ok"):
                    call["option"] = f"{name} {op['expiry']} {op['strike']} {op['type']} (expires today)"
                    call["reasons"] += op["why"]
                    ok = (op["premium_rr"] or 0) >= MIN_PREMIUM_RR
                    detail = (f"{op['contract']}: buy ~{op['premium_entry']}, SL {op['premium_sl']} "
                              f"(-{op['premium_sl_points']}), target {op['premium_target']} "
                              f"(+{op['premium_target_points']}), premium R:R 1:{op['premium_rr']} "
                              f"(need 1:{MIN_PREMIUM_RR:g}+)")
                else:
                    call["option"] = f"{name} {call['option_type']} (expires today)"
                    ok, detail = False, op.get("error") or "No option contract"
                res["checks"].append({"check": f"Option premium reward 1:{MIN_PREMIUM_RR:g}+", "ok": ok,
                                      "detail": detail})
                res["passed"] = sum(c["ok"] for c in res["checks"])
                res["total"] = len(res["checks"])
                if not ok:
                    res["status"] = "WATCH"
                    res["missing"] = [c["check"] for c in res["checks"] if not c["ok"]]
            results.append(res)
        except Exception as e:  # noqa: BLE001
            results.append({"index": name, "label": cfg["label"], "status": "ERROR", "message": str(e),
                            "checks": []})
    if not replay:
        from index_signals import live_quotes

        live_quotes(results)
    news = [] if replay or not any(r.get("expiry_today") for r in results) else headlines()
    ready = [r["call"] for r in results if r.get("status") == "READY" and r.get("call")]
    if ready:
        import context
        from index_signals import _gap, _grade_and_context, _safe

        glob = {"rows": [], "bias": "unknown"} if replay else (_safe(context.global_snapshot) or {"rows": []})
        vix_now = _safe(context.vix_state, now) or {"level": None}
        for r in results:
            if r.get("status") != "READY" or not r.get("call"):
                continue
            bars = fetch_bars(INDICES[r["index"]]["yahoo"], rng)
            r["context"] = {
                "daily": _safe(context.daily_trend, r["index"], now.date()) or {},
                "tf15": _safe(context.tf15_trend, bars, now) or {},
                "gap": _safe(_gap, bars, now) or {},
                "oi": {"ok": False, "error": "Replay: OI only live"} if replay
                else (_safe(context.option_oi, r["index"], None) or {"ok": False}),
            }
            _grade_and_context(r, glob, vix_now)
            r["call"]["grade"] = "Risk"
            r["call"]["grade_note"] = "Expiry-day risk trade: same-day option, small size only"
            r["call"]["signal_time"] = f"{now:%Y-%m-%d} {r['call'].get('generated_at') or f'{now:%H:%M}'}"
    for c in ready:
        if c["setup"] == "News shock" and news:
            hot = [n for n in news if n["hot"]][:3]
            if hot:
                c["reasons"].append("Possible trigger in recent headlines: " + " | ".join(
                    f"{n['time']} {n['title']}" for n in hot))
            else:
                c["reasons"].append("No market headline found yet; the move may be big orders rather than news.")
    return {
        "ok": True,
        "as_of": now.strftime("%Y-%m-%d %H:%M IST"),
        "replay": replay,
        "any_expiry": any(r.get("expiry_today") for r in results),
        "indices": results,
        "ready": ready,
        "headlines": news,
        "rules": (f"Expiry day only · breakout (first close through a key level, candle {EXPANSION:g}x normal, "
                  f"body {BODY_ATR:g} ATR+) or news shock ({SHOCK:g}x normal candle, after 09:45) · with EMA21 · "
                  f"SL at the middle of the signal candle ({MIN_STOP_ATR:g}-{MAX_STOP_ATR:g} ATR) · target 1:{RR:g} · "
                  f"SL to entry at +1R, lock +1R at +2R · exit by {EXIT_BY:%H:%M} · max {MAX_CALLS_PER_DAY} per index, "
                  f"none after a stop · same-day option, delta ~{OTM_DELTA:g}, premium 1:{MIN_PREMIUM_RR:g}+"),
        "disclaimer": "HIGH RISK. Same-day options can go to zero in minutes. Use 1 lot or half size. "
                      "Education and paper trading only, not investment advice.",
    }


def summarise(trades: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(trades)
    if not n:
        return {"calls": 0}
    tot = round(sum(t["R"] for t in trades), 2)
    by = lambda k: sum(1 for t in trades if t["result"] == k)  # noqa: E731
    return {"calls": n, "target_hit": by("target"), "stop_hit": by("stop"), "breakeven_exit": by("breakeven"),
            "trail_exit": by("trail +1R"), "time_exit": by("time exit"),
            "win_rate": round(by("target") / n * 100, 1),
            "not_lost_rate": round((n - by("stop")) / n * 100, 1),
            "profitable_rate": round(sum(t["R"] > 0 for t in trades) / n * 100, 1),
            "total_R": tot, "avg_R": round(tot / n, 2),
            "breakout": sum(t["setup"] == "Breakout" for t in trades),
            "news_shock": sum(t["setup"] == "News shock" for t in trades)}
