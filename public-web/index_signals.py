"""Index option call generator for NIFTY, BANKNIFTY and SENSEX.

Reads today's 5-minute index bars, classifies the trend, finds the nearest
support and resistance, looks for a reversal candlestick inside the reversal
zone, and builds a strict 1:3 call. A call is READY only when every check
passes. Education and paper trading only.
"""

from __future__ import annotations

import json
import time as _time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

INDICES: dict[str, dict[str, Any]] = {
    "NIFTY": {"label": "Nifty 50", "yahoo": "^NSEI", "step": 50, "exchange": "NSE", "expiry": ("weekly", 1)},
    "BANKNIFTY": {"label": "Bank Nifty", "yahoo": "^NSEBANK", "step": 100, "exchange": "NSE", "expiry": ("monthly", 1)},
    "SENSEX": {"label": "Sensex", "yahoo": "^BSESN", "step": 100, "exchange": "BSE", "expiry": ("weekly", 3)},
}

RR = 3.0
BAR_MIN = 5
SESSION_OPEN = dtime(9, 15)
SESSION_CLOSE = dtime(15, 30)
FIRST_ENTRY = dtime(9, 30)
LAST_ENTRY = dtime(14, 30)
OPTION_DELTA = 0.5
MAX_RISK_ATR = 2.5
MIN_RISK_ATR = 0.0
MIN_ROOM_R = 2.0  # next opposite level must be 2R+ away: the strongest filter in the backtest
CONFIRM = False  # wait for the next candle to close beyond the pattern before calling
MIN_STOP_ATR = 1.0  # stops tighter than 1 ATR were mostly hit by 5-minute noise
BREAKEVEN_AT_R = 1.5  # move the stop to entry once price has gone this many R in favour (0 = off)
RULES_VERSION = "v2 2026-12-25: SL to entry at +1.5R (v1 moved it at +1R)"
V1_RULES = "v1: SL to entry at +1R"
TRAIL_AT_R = 2.0  # once this many R in favour, lock in +1R (0 = off)
SKIP_LUNCH = True  # no new calls 12:00-13:00
# setups whose lunch block was lifted by the shadow-trade gate (paper.lunch_gate): "reversal", "flush"
LUNCH_OPEN: set[str] = set()
LUNCH_SETUPS = ("reversal", "flush")
BLOCKED_PATTERNS: set[str] = {"Tweezer bottom", "Tweezer top", "Hammer", "Shooting star"}
ENTRY_PULLBACK_R = 0.0  # limit entry this many R back toward the stop (0 = buy at the signal close)
PULLBACK_BARS = 2  # how many bars the limit entry stays valid
REQUIRE_FULL_TREND = False  # trending calls need every trend vote to agree
LUNCH = (dtime(12, 0), dtime(13, 0))

_CACHE: dict[str, tuple[float, list["Bar"]]] = {}
_CACHE_TTL = 60.0


@dataclass
class Bar:
    t: datetime
    o: float
    h: float
    l: float
    c: float

    @property
    def body(self) -> float:
        return abs(self.c - self.o)

    @property
    def rng(self) -> float:
        return self.h - self.l

    @property
    def upper(self) -> float:
        return self.h - max(self.o, self.c)

    @property
    def lower(self) -> float:
        return min(self.o, self.c) - self.l

    @property
    def green(self) -> bool:
        return self.c > self.o

    @property
    def red(self) -> bool:
        return self.c < self.o

    @property
    def end(self) -> datetime:
        return self.t + timedelta(minutes=BAR_MIN)


# ---------------------------------------------------------------- data

UPSTOX_KEYS = {"^NSEI": "NSE_INDEX|Nifty 50", "^NSEBANK": "NSE_INDEX|Nifty Bank", "^BSESN": "BSE_INDEX|SENSEX"}
BAR_SOURCE: dict[str, str] = {}


def _upstox_bars(yahoo_symbol: str, rng: str) -> list[Bar]:
    """Exchange 5-min candles from Upstox's public API (Yahoo's SENSEX candles near the close can be off by
    hundreds of points). Past sessions come in calendar-month requests, today from the intraday endpoint."""
    from intraday import store

    key = urllib.parse.quote(UPSTOX_KEYS[yahoo_symbol], safe="")
    today = datetime.now(IST).date()
    start = today - timedelta(days=10 if rng == "5d" else 60)
    raw = []
    frm = start
    while frm < today:
        to = min(date(frm.year + (frm.month == 12), frm.month % 12 + 1, 1) - timedelta(days=1), today - timedelta(days=1))
        doc = store._get_json(store.API.format(key=key, to=to.isoformat(), frm=frm.isoformat()))
        raw += store.parse_candles((doc.get("data") or {}).get("candles") or [])
        frm = to + timedelta(days=1)
    raw += store.fetch_today(UPSTOX_KEYS[yahoo_symbol])
    bars = [Bar(b.t.replace(tzinfo=IST), b.o, b.h, b.l, b.c) for b in raw if SESSION_OPEN <= b.t.time() < SESSION_CLOSE]
    if rng == "5d":
        keep = sorted({b.t.date() for b in bars})[-5:]
        bars = [b for b in bars if b.t.date() in keep]
    return bars


def fetch_bars(yahoo_symbol: str, rng: str = "5d") -> list[Bar]:
    key = f"{yahoo_symbol}|{rng}"
    cached = _CACHE.get(key)
    if cached and _time.time() - cached[0] < (_CACHE_TTL if rng == "5d" else 900):
        return cached[1]
    if yahoo_symbol in UPSTOX_KEYS:
        try:
            bars = _upstox_bars(yahoo_symbol, rng)
            if bars and bars[-1].t.date() >= datetime.now(IST).date() - timedelta(days=4):
                BAR_SOURCE[yahoo_symbol] = "Upstox"
                _CACHE[key] = (_time.time(), bars)
                return bars
        except Exception:  # noqa: BLE001
            pass
    BAR_SOURCE[yahoo_symbol] = "Yahoo"
    sym = urllib.parse.quote(yahoo_symbol)
    last_err: Exception | None = None
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=5m&includePrePost=false"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
    else:
        raise RuntimeError(f"Yahoo fetch failed for {yahoo_symbol}: {last_err}")
    res = (data.get("chart") or {}).get("result") or []
    if not res:
        raise RuntimeError(f"No chart data for {yahoo_symbol}")
    res = res[0]
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    bars: list[Bar] = []
    for i, ts in enumerate(res.get("timestamp") or []):
        try:
            o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        except (KeyError, IndexError):
            continue
        if None in (o, h, l, c):
            continue
        dt = datetime.fromtimestamp(ts, IST)
        if not (SESSION_OPEN <= dt.time() < SESSION_CLOSE):
            continue
        bars.append(Bar(dt, float(o), float(h), float(l), float(c)))
    _CACHE[key] = (_time.time(), bars)
    return bars


# ---------------------------------------------------------------- maths

def ema(values: list[float], n: int) -> list[float]:
    if not values:
        return []
    k = 2 / (n + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def atr(bars: list[Bar], n: int = 14) -> float:
    if len(bars) < 2:
        return bars[0].rng if bars else 0.0
    trs = []
    for prev, cur in zip(bars, bars[1:]):
        trs.append(max(cur.h - cur.l, abs(cur.h - prev.c), abs(cur.l - prev.c)))
    tail = trs[-n:]
    return sum(tail) / len(tail)


def r2(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


# ---------------------------------------------------------------- patterns

def _bullish_pattern(b: list[Bar], a: float) -> dict[str, Any] | None:
    if len(b) < 3:
        return None
    x1, x2, x3 = b[-3], b[-2], b[-1]
    recent_low = min(x.l for x in b[-6:])
    min_rng = 0.3 * a

    if (x1.red and x1.body >= 0.5 * a and x2.body <= 0.4 * x1.body
            and x3.green and x3.c > (x1.o + x1.c) / 2):
        return {"name": "Morning star", "bars": [x1, x2, x3], "low": min(x1.l, x2.l, x3.l),
                "why": "Strong red bar, small indecision bar, then a green bar closing above the red bar's midpoint: sellers exhausted."}
    if (x2.red and x3.green and x3.c >= x2.o and x3.o <= x2.c and x3.body > x2.body and x3.rng >= min_rng):
        return {"name": "Bullish engulfing", "bars": [x2, x3], "low": min(x2.l, x3.l),
                "why": "Green bar's body fully covers the previous red body: buyers took control."}
    if (x2.red and x2.body >= 0.5 * a and x3.green and x3.body >= 0.5 * x2.body
            and x3.c > (x2.o + x2.c) / 2 and x3.c < x2.o):
        return {"name": "Piercing line", "bars": [x2, x3], "low": min(x2.l, x3.l),
                "why": "Green bar closed above the middle of the previous red body: strong rejection of lower prices."}
    if (x3.rng >= min_rng and x3.lower >= 2 * max(x3.body, 0.05 * x3.rng)
            and x3.upper <= max(x3.body, 0.25 * x3.rng) and x3.l <= recent_low):
        return {"name": "Hammer", "bars": [x3], "low": x3.l,
                "why": "Long lower wick (at least 2x the body) at the session's recent low: dip was bought."}
    if (x2.red and x3.green and abs(x2.l - x3.l) <= 0.1 * a and min(x2.l, x3.l) <= recent_low):
        return {"name": "Tweezer bottom", "bars": [x2, x3], "low": min(x2.l, x3.l),
                "why": "Two bars made the same low and the second closed green: a double rejection of that price."}
    return None


def _bearish_pattern(b: list[Bar], a: float) -> dict[str, Any] | None:
    if len(b) < 3:
        return None
    x1, x2, x3 = b[-3], b[-2], b[-1]
    recent_high = max(x.h for x in b[-6:])
    min_rng = 0.3 * a

    if (x1.green and x1.body >= 0.5 * a and x2.body <= 0.4 * x1.body
            and x3.red and x3.c < (x1.o + x1.c) / 2):
        return {"name": "Evening star", "bars": [x1, x2, x3], "high": max(x1.h, x2.h, x3.h),
                "why": "Strong green bar, small indecision bar, then a red bar closing below the green bar's midpoint: buyers exhausted."}
    if (x2.green and x3.red and x3.c <= x2.o and x3.o >= x2.c and x3.body > x2.body and x3.rng >= min_rng):
        return {"name": "Bearish engulfing", "bars": [x2, x3], "high": max(x2.h, x3.h),
                "why": "Red bar's body fully covers the previous green body: sellers took control."}
    if (x2.green and x2.body >= 0.5 * a and x3.red and x3.body >= 0.5 * x2.body
            and x3.c < (x2.o + x2.c) / 2 and x3.c > x2.o):
        return {"name": "Dark cloud cover", "bars": [x2, x3], "high": max(x2.h, x3.h),
                "why": "Red bar closed below the middle of the previous green body: strong rejection of higher prices."}
    if (x3.rng >= min_rng and x3.upper >= 2 * max(x3.body, 0.05 * x3.rng)
            and x3.lower <= max(x3.body, 0.25 * x3.rng) and x3.h >= recent_high):
        return {"name": "Shooting star", "bars": [x3], "high": x3.h,
                "why": "Long upper wick (at least 2x the body) at the session's recent high: rally was sold."}
    if (x2.green and x3.red and abs(x2.h - x3.h) <= 0.1 * a and max(x2.h, x3.h) >= recent_high):
        return {"name": "Tweezer top", "bars": [x2, x3], "high": max(x2.h, x3.h),
                "why": "Two bars made the same high and the second closed red: a double rejection of that price."}
    return None


# ---------------------------------------------------------------- levels

def _levels(prev: list[Bar], today: list[Bar]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if prev:
        H = max(x.h for x in prev)
        L = min(x.l for x in prev)
        C = prev[-1].c
        P = (H + L + C) / 3
        out += [
            {"name": "Prev day high", "price": H},
            {"name": "Prev day low", "price": L},
            {"name": "Prev close", "price": C},
            {"name": "Pivot", "price": P},
            {"name": "R1", "price": 2 * P - L},
            {"name": "R2", "price": P + (H - L)},
            {"name": "S1", "price": 2 * P - H},
            {"name": "S2", "price": P - (H - L)},
        ]
    if len(today) >= 3:
        orb = today[:3]
        out += [
            {"name": "Opening range high", "price": max(x.h for x in orb)},
            {"name": "Opening range low", "price": min(x.l for x in orb)},
        ]
    # swing points; skip the last 4 bars so a pattern never becomes its own level
    for i in range(2, len(today) - 4):
        w = today[i - 2:i + 3]
        if today[i].h == max(x.h for x in w):
            out.append({"name": f"Swing high {today[i].t:%H:%M}", "price": today[i].h})
        if today[i].l == min(x.l for x in w):
            out.append({"name": f"Swing low {today[i].t:%H:%M}", "price": today[i].l})
    return out


def _cpr(prev: list[Bar]) -> tuple[float, float] | None:
    if not prev:
        return None
    H = max(x.h for x in prev)
    L = min(x.l for x in prev)
    C = prev[-1].c
    P = (H + L + C) / 3
    BC = (H + L) / 2
    TC = 2 * P - BC
    return (min(BC, TC), max(BC, TC))


# ---------------------------------------------------------------- trend

def _trend(prev: list[Bar], today: list[Bar], history: list[Bar]) -> dict[str, Any]:
    last = today[-1]
    votes: list[dict[str, Any]] = []
    prev_close = prev[-1].c if prev else today[0].o
    v = 1 if last.c > prev_close else -1
    votes.append({"factor": "Price vs previous close", "vote": v,
                  "detail": f"{last.c:.2f} vs {prev_close:.2f} ({(last.c / prev_close - 1) * 100:+.2f}%)"})

    closes = [x.c for x in history]
    e9, e21 = ema(closes, 9)[-1], ema(closes, 21)[-1]
    v = 1 if e9 > e21 else -1
    votes.append({"factor": "EMA 9 vs EMA 21 (5-min)", "vote": v, "detail": f"EMA9 {e9:.2f}, EMA21 {e21:.2f}"})

    cpr = _cpr(prev)
    if cpr:
        lo, hi = cpr
        v = 1 if last.c > hi else (-1 if last.c < lo else 0)
        votes.append({"factor": "Price vs CPR", "vote": v, "detail": f"CPR {lo:.2f} to {hi:.2f}"})

    if len(today) >= 12:
        a, b = today[-12:-6], today[-6:]
        hh = max(x.h for x in b) > max(x.h for x in a)
        hl = min(x.l for x in b) > min(x.l for x in a)
        lh = max(x.h for x in b) < max(x.h for x in a)
        ll = min(x.l for x in b) < min(x.l for x in a)
        v = 1 if (hh and hl) else (-1 if (lh and ll) else 0)
        label = "higher highs + higher lows" if v == 1 else ("lower highs + lower lows" if v == -1 else "mixed")
        votes.append({"factor": "Structure (last 30 min vs 30 min before)", "vote": v, "detail": label})

    score = sum(x["vote"] for x in votes)
    trend = "bullish" if score >= 3 else ("bearish" if score <= -3 else "sideways")
    return {"trend": trend, "score": score, "max": len(votes), "votes": votes,
            "ema9": e9, "ema21": e21}


# ---------------------------------------------------------------- expiry

def _expiry(kind: str, weekday: int, today: date) -> date:
    if kind == "weekly":
        d = today
        while d.weekday() != weekday:
            d += timedelta(days=1)
        return d

    def last_wd(y: int, m: int) -> date:
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        d = nxt - timedelta(days=1)
        while d.weekday() != weekday:
            d -= timedelta(days=1)
        return d

    d = last_wd(today.year, today.month)
    if d < today:
        d = last_wd(today.year + (today.month == 12), today.month % 12 + 1)
    return d


# ---------------------------------------------------------------- core

def _build_call(name: str, cfg: dict[str, Any], direction: str, pat: dict[str, Any],
                level: dict[str, Any], opposite: dict[str, Any] | None,
                entry: float, a: float, buf: float, day: date) -> dict[str, Any]:
    if direction == "long":
        struct_sl = min(pat["low"], level["price"]) - 0.1 * a
        sl = min(struct_sl, entry - MIN_STOP_ATR * a)
        risk = entry - sl
        target = entry + RR * risk
        room = (opposite["price"] - entry) if opposite else None
        opt = "CE"
    else:
        struct_sl = max(pat["high"], level["price"]) + 0.1 * a
        sl = max(struct_sl, entry + MIN_STOP_ATR * a)
        risk = sl - entry
        target = entry - RR * risk
        room = (entry - opposite["price"]) if opposite else None
        opt = "PE"
    step = cfg["step"]
    strike = int(round(entry / step) * step)
    kind, wd = cfg["expiry"]
    exp = _expiry(kind, wd, day)
    prem_risk = OPTION_DELTA * risk
    sign = 1 if direction == "long" else -1
    return {
        "stop_widened": abs(sl - struct_sl) > 0.05 * risk,
        "structure_stop": r2(struct_sl),
        "sl_points": r2(risk),
        "target_points": r2(RR * risk),
        "breakeven_trigger": r2(entry + sign * BREAKEVEN_AT_R * risk) if BREAKEVEN_AT_R else None,
        "breakeven_r": BREAKEVEN_AT_R,
        "rules": RULES_VERSION,
        "trail_trigger": r2(entry + sign * TRAIL_AT_R * risk) if TRAIL_AT_R else None,
        "trail_stop": r2(entry + sign * risk) if TRAIL_AT_R else None,
        "index": name,
        "direction": direction,
        "option": f"{name} {exp:%d-%b-%Y} {strike} {opt}",
        "option_type": opt,
        "strike": strike,
        "expiry": exp.isoformat(),
        "expiry_kind": kind,
        "entry": r2(entry),
        "stop_loss": r2(sl),
        "target": r2(target),
        "risk_points": r2(risk),
        "reward_points": r2(RR * risk),
        "rr": f"1:{RR:g}",
        "room_points": r2(room),
        "room_r": r2(room / risk) if room is not None and risk > 0 else None,
        "premium_sl_points": r2(prem_risk),
        "premium_target_points": r2(prem_risk * RR),
        "risk_atr": r2(risk / a) if a else None,
        "expiry_today": exp == day,
    }


FLUSH = False  # flush-reversal setup (-0.04R avg over the last 55 sessions): sharp drop/rally holds a level, then a strong candle breaks the base
FLUSH_ATR = 2.5  # the move into the base must be at least this many ATR
FLUSH_BASE = 3  # bars that form the base before the trigger candle
FLUSH_BASE_MAX_ATR = 1.6  # base range no wider than this
FLUSH_BODY_ATR = 0.5
FLUSH_LOOKBACK = 12  # bars before the base searched for where the move started
FLUSH_ROOM_R = 3.0  # origin of the move must be this many R away (that is where price came from)
FLUSH_SL = "base"  # stop below the base ("base") or below the trigger candle ("trigger")
FLUSH_NEED_LEVEL = True  # base must sit on a named level (a double test alone was not enough)


def _flush_reversal(today: list[Bar], prev: list[Bar], levels: list[dict[str, Any]], a: float,
                    buf: float) -> dict[str, Any] | None:
    """Sharp move into a level, a tight base that holds it, then a strong candle out of the base."""
    if len(today) < FLUSH_BASE + 3:
        return None
    x = today[-1]
    base = today[-1 - FLUSH_BASE:-1]
    before = today[:-1 - FLUSH_BASE]
    window = (prev + today)[-1 - FLUSH_BASE - FLUSH_LOOKBACK:-1 - FLUSH_BASE]
    if not window:
        return None
    b_lo, b_hi = min(b.l for b in base), max(b.h for b in base)
    if b_hi - b_lo > FLUSH_BASE_MAX_ATR * a or x.rng <= 0:
        return None
    close_pos_up = (x.c - x.l) / x.rng
    for direction in ("long", "short"):
        if direction == "long":
            origin = max(b.h for b in window)
            move = origin - b_lo
            day_extreme = min([b.l for b in before] + [b_lo])
            ok = (x.green and x.c > b_hi and x.body >= FLUSH_BODY_ATR * a and close_pos_up >= 0.7
                  and move >= FLUSH_ATR * a and b_lo <= day_extreme + 0.1 * a)
            lv = [l for l in levels if b_lo - buf <= l["price"] <= b_lo + 2 * buf]
            level = max(lv, key=lambda l: l["price"]) if lv else None
            touches = sum(1 for b in base if b.l <= b_lo + 0.15 * a)
        else:
            origin = min(b.l for b in window)
            move = b_hi - origin
            day_extreme = max([b.h for b in before] + [b_hi])
            ok = (x.red and x.c < b_lo and x.body >= FLUSH_BODY_ATR * a and close_pos_up <= 0.3
                  and move >= FLUSH_ATR * a and b_hi >= day_extreme - 0.1 * a)
            lv = [l for l in levels if b_hi - 2 * buf <= l["price"] <= b_hi + buf]
            level = min(lv, key=lambda l: l["price"]) if lv else None
            touches = sum(1 for b in base if b.h >= b_hi - 0.15 * a)
        if ok:
            return {"direction": direction, "origin": origin, "move": move, "base_lo": b_lo, "base_hi": b_hi,
                    "base": base, "trigger": x, "level": level, "touches": touches}
    return None


STRUCT = True  # higher-low breakout / lower-high breakdown after the day's extreme holds
STRUCT_MIN_BARS = 6  # the day's low/high must be at least this many bars old
STRUCT_BOUNCE_ATR = 1.0  # first bounce off the day's low before a higher low can form
STRUCT_HL_ATR = 1.0  # the higher low must sit this many ATR above the day's low
STRUCT_BODY_ATR = 1.0
STRUCT_CLOSE_POS = 0.7  # trigger closes in the top (bottom) 30% of its range
STRUCT_ROOM_R = 0.0  # next level this many R away (0 = levels are not checked: the breakout clears them)
STRUCT_LUNCH = True  # allow the breakout during 12:00-13:00 (still positive there in the backtest)
STRUCT_SL = "trigger"  # "trigger" = below the trigger candle, "hl" = below the higher low


def _structure_break(today: list[Bar], a: float) -> dict[str, Any] | None:
    """Day's low holds, a higher low forms, then a strong candle closes above everything since the low."""
    if len(today) < STRUCT_MIN_BARS + 2:
        return None
    x, done = today[-1], today[:-1]
    rp = (x.c - x.l) / x.rng if x.rng > 0 else 0.5
    for direction in ("long", "short"):
        long = direction == "long"
        k = min(range(len(done)), key=lambda i: done[i].l) if long else max(range(len(done)), key=lambda i: done[i].h)
        after = done[k + 1:]
        if len(after) < STRUCT_MIN_BARS:
            continue
        ext = done[k].l if long else done[k].h
        # the higher low is the pullback after the first bounce away from the extreme, not the bottoming bars
        j = next((i for i, b in enumerate(after)
                  if (b.h >= ext + STRUCT_BOUNCE_ATR * a if long else b.l <= ext - STRUCT_BOUNCE_ATR * a)), None)
        if j is None or j + 1 >= len(after):
            continue
        pull = after[j + 1:]
        if long:
            hl = min(b.l for b in pull)
            box = max(b.h for b in done[k:])
            ok = (hl >= ext + STRUCT_HL_ATR * a and x.green and x.c > box and x.body >= STRUCT_BODY_ATR * a
                  and rp >= STRUCT_CLOSE_POS and x.l >= hl)
        else:
            hl = max(b.h for b in pull)
            box = min(b.l for b in done[k:])
            ok = (hl <= ext - STRUCT_HL_ATR * a and x.red and x.c < box and x.body >= STRUCT_BODY_ATR * a
                  and rp <= 1 - STRUCT_CLOSE_POS and x.h <= hl)
        if ok:
            return {"direction": direction, "extreme": ext, "extreme_t": done[k].t, "hl": hl, "box": box,
                    "trigger": x, "bars_since": len(after)}
    return None


def _try_struct(out: dict[str, Any], name: str, cfg: dict[str, Any], today: list[Bar],
                levels: list[dict[str, Any]], a: float, buf: float, now: datetime, day: date,
                tr: dict[str, Any]) -> None:
    sb = _structure_break(today, a)
    if not sb:
        out["structure"] = None
        return
    long = sb["direction"] == "long"
    x = sb["trigger"]
    if STRUCT_SL == "hl":
        anchor = {"name": "Higher low" if long else "Lower high", "price": sb["hl"]}
    else:
        anchor = {"name": "Trigger candle " + ("low" if long else "high"), "price": x.l if long else x.h}
    pat = {"low": anchor["price"], "high": anchor["price"], "bars": [x]}
    opposite = (min((l for l in levels if l["price"] > x.c + 0.1 * a), key=lambda l: l["price"], default=None) if long
                else max((l for l in levels if l["price"] < x.c - 0.1 * a), key=lambda l: l["price"], default=None))
    call = _build_call(name, cfg, sb["direction"], pat, anchor, opposite, x.c, a, buf, day)
    checks: list[dict[str, Any]] = []

    def check(n: str, ok: bool, d: str) -> None:
        checks.append({"check": n, "ok": bool(ok), "detail": d})

    check("Day's " + ("low" if long else "high") + " held", True,
          f"{sb['extreme']:.2f} at {sb['extreme_t']:%H:%M}, not broken for {sb['bars_since']} candles")
    check("Higher low" if long else "Lower high", True,
          f"{sb['hl']:.2f}, {abs(sb['hl'] - sb['extreme']) / a:.1f} ATR {'above' if long else 'below'} the day's "
          f"{'low' if long else 'high'} (need {STRUCT_HL_ATR:g}+)")
    check("Breakout candle", True,
          f"{x.t:%H:%M} closed {x.c:.2f} {'above' if long else 'below'} the range since the "
          f"{'low' if long else 'high'} ({sb['box']:.2f}), body {x.body / a:.1f} ATR")
    check("Stop loss width OK", call["risk_points"] <= MAX_RISK_ATR * a,
          f"SL {call['sl_points']:.2f} pts = {call['risk_atr']} ATR (max {MAX_RISK_ATR:g})")
    if STRUCT_ROOM_R:
        check("Room to the next opposite level", (call["room_r"] or 99) >= STRUCT_ROOM_R,
              f"{opposite['name'] if opposite else 'none'} is {call['room_r']}R away (need {STRUCT_ROOM_R:g}R+)")
    t = now.time()
    check("Inside trading window", out["live_session"] and FIRST_ENTRY <= t <= LAST_ENTRY,
          f"New calls only {FIRST_ENTRY:%H:%M} to {LAST_ENTRY:%H:%M} IST on a live session (now {now:%H:%M})")
    if SKIP_LUNCH and not STRUCT_LUNCH:
        check("Not lunch-hour chop", not (LUNCH[0] <= t < LUNCH[1]), "No new calls 12:00-13:00")
    out["structure"] = {"direction": sb["direction"], "passed": sum(c["ok"] for c in checks), "total": len(checks),
                        "checks": checks}
    if not all(c["ok"] for c in checks):
        return
    word = "low" if long else "high"
    call["reasons"] = [
        f"Trend change: the day's {word} {sb['extreme']:.2f} ({sb['extreme_t']:%H:%M}) held for {sb['bars_since']} "
        f"candles and price made a {'higher low' if long else 'lower high'} at {sb['hl']:.2f}.",
        f"Breakout: {x.t:%H:%M} candle closed {x.c:.2f}, {'above' if long else 'below'} everything since the "
        f"{word} ({sb['box']:.2f}), with a {x.body:.1f}-pt body: "
        f"{'buyers' if long else 'sellers'} took over (intraday trend read was {tr['trend']}).",
        f"Stop loss {call['stop_loss']:.2f} = {call['sl_points']:.2f} pts "
        f"({anchor['name'].lower()}{', widened to 1 ATR' if call['stop_widened'] else ''}).",
        f"Target {call['target']:.2f} = {call['target_points']:.2f} pts (1:3).",
        f"Manage: at {call['breakeven_trigger']:.2f} (+{BREAKEVEN_AT_R:g}R) move SL to entry; at {call['trail_trigger']:.2f} "
        f"(+2R) move SL to {call['trail_stop']:.2f}.",
    ]
    call.update({
        "id": f"{name}-{day.isoformat()}-{x.t:%H%M}-{sb['direction']}-struct",
        "generated_at": f"{x.end:%H:%M}", "pattern": "Higher-low breakout" if long else "Lower-high breakdown",
        "trend": tr["trend"],
        "data_points": [
            {"item": "Index LTP", "value": out["ltp"]},
            {"item": f"Day's {word}", "value": r2(sb["extreme"])},
            {"item": "Higher low" if long else "Lower high", "value": r2(sb["hl"])},
            {"item": "Range since the " + word, "value": r2(sb["box"])},
            {"item": "ATR(14, 5-min)", "value": out["atr"]},
            {"item": "Trigger candle", "value": f"{x.t:%H:%M} O{x.o:.1f} H{x.h:.1f} L{x.l:.1f} C{x.c:.1f}"},
        ],
    })
    out.update({"checks": checks, "passed": len(checks), "total": len(checks), "status": "READY", "missing": [],
                "call": call, "setup": "Structure breakout",
                "looking_for": "CE (higher-low breakout)" if long else "PE (lower-high breakdown)"})


def analyse(name: str, bars: list[Bar], now: datetime,
            extra_levels: list[dict[str, Any]] | None = None,
            lunch_open: set[str] | frozenset[str] | None = None) -> dict[str, Any]:
    cfg = INDICES[name]
    lunch_open = LUNCH_OPEN if lunch_open is None else lunch_open
    bars = [x for x in bars if x.end <= now]
    by_day: dict[date, list[Bar]] = {}
    for x in bars:
        by_day.setdefault(x.t.date(), []).append(x)
    days = sorted(by_day)
    out: dict[str, Any] = {"index": name, "label": cfg["label"], "status": "NO_DATA", "checks": [], "reasons": []}
    if not days:
        out["message"] = "No closed 5-minute bars yet."
        return out
    day = days[-1]
    today = by_day[day]
    prev = by_day[days[-2]] if len(days) >= 2 else []
    history = [x for d in days[-2:] for x in by_day[d]]
    out["session_date"] = day.isoformat()
    out["live_session"] = day == now.date()
    last = today[-1]
    out["ltp"] = r2(last.c)
    out["last_bar"] = f"{last.t:%H:%M}"
    out["day_high"] = r2(max(x.h for x in today))
    out["day_low"] = r2(min(x.l for x in today))
    if prev:
        out["prev_close"] = r2(prev[-1].c)
        out["change_pct"] = r2((last.c / prev[-1].c - 1) * 100)

    if len(today) < 6:
        out["status"] = "WAIT"
        out["message"] = "Need at least 6 closed bars (09:45) to read the trend."
        return out

    a = atr(history)
    buf = max(0.35 * a, last.c * 0.0005)
    tr = _trend(prev, today, history)
    out["trend"] = tr["trend"]
    out["trend_score"] = f"{tr['score']:+d} of {tr['max']}"
    out["trend_votes"] = tr["votes"]
    out["atr"] = r2(a)
    out["zone_buffer"] = r2(buf)

    levels = _levels(prev, today) + (extra_levels or [])
    below = [lv for lv in levels if lv["price"] <= last.c]
    above = [lv for lv in levels if lv["price"] > last.c]
    sup = max(below, key=lambda lv: lv["price"]) if below else None
    res = min(above, key=lambda lv: lv["price"]) if above else None
    out["support"] = {"name": sup["name"], "price": r2(sup["price"])} if sup else None
    out["resistance"] = {"name": res["name"], "price": r2(res["price"])} if res else None
    out["levels"] = [{"name": lv["name"], "price": r2(lv["price"])}
                     for lv in sorted(levels, key=lambda lv: -lv["price"])]

    allowed = {"bullish": ["long"], "bearish": ["short"], "sideways": ["long", "short"]}[tr["trend"]]
    pat_bars = today[:-1] if CONFIRM else today
    candidates = []
    for direction in allowed:
        if direction == "long":
            pat = _bullish_pattern(pat_bars, a)
            if pat and pat["name"] in BLOCKED_PATTERNS:
                pat = None
            if pat and CONFIRM:
                pb = pat["bars"][-1]
                pat["confirmed"] = last.green and last.c > pb.h
                pat["confirm_txt"] = (f"Confirmation candle {last.t:%H:%M} closed {last.c:.2f} "
                                      f"{'above' if pat['confirmed'] else 'NOT above'} pattern high {pb.h:.2f}")
            level = sup
            # the dip can wick below the nearest support; look a little lower too
            if pat and below:
                near = [lv for lv in levels if pat["low"] - buf <= lv["price"] <= last.c]
                if near:
                    level = max(near, key=lambda lv: lv["price"])
            in_zone = bool(pat and level and level["price"] - 2 * buf <= pat["low"] <= level["price"] + buf
                           and last.c > level["price"])
            if tr["trend"] == "sideways" and pat:
                # range trade: only at the bottom edge of the day's range
                in_zone = in_zone and pat["low"] <= min(x.l for x in today) + buf
            opposite = min((lv for lv in levels if lv["price"] > last.c + 0.1 * a),
                           key=lambda lv: lv["price"], default=None)
        else:
            pat = _bearish_pattern(pat_bars, a)
            if pat and pat["name"] in BLOCKED_PATTERNS:
                pat = None
            if pat and CONFIRM:
                pb = pat["bars"][-1]
                pat["confirmed"] = last.red and last.c < pb.l
                pat["confirm_txt"] = (f"Confirmation candle {last.t:%H:%M} closed {last.c:.2f} "
                                      f"{'below' if pat['confirmed'] else 'NOT below'} pattern low {pb.l:.2f}")
            level = res
            if pat and above:
                near = [lv for lv in levels if last.c <= lv["price"] <= pat["high"] + buf]
                if near:
                    level = min(near, key=lambda lv: lv["price"])
            in_zone = bool(pat and level and level["price"] - buf <= pat["high"] <= level["price"] + 2 * buf
                           and last.c < level["price"])
            if tr["trend"] == "sideways" and pat:
                in_zone = in_zone and pat["high"] >= max(x.h for x in today) - buf
            opposite = max((lv for lv in levels if lv["price"] < last.c - 0.1 * a),
                           key=lambda lv: lv["price"], default=None)
        candidates.append((direction, pat, level, in_zone, opposite))

    candidates.sort(key=lambda c: (c[3], c[1] is not None), reverse=True)
    direction, pat, level, in_zone, opposite = candidates[0]
    side_word = "CE (bullish)" if direction == "long" else "PE (bearish)"
    out["looking_for"] = side_word

    checks: list[dict[str, Any]] = []

    def check(name_: str, ok: bool, detail: str) -> None:
        checks.append({"check": name_, "ok": bool(ok), "detail": detail})

    trend_txt = {"bullish": "Bullish: only CE (buy-the-dip at support)",
                 "bearish": "Bearish: only PE (sell-the-rise at resistance)",
                 "sideways": "Sideways: CE at range support or PE at range resistance"}[tr["trend"]]
    full = abs(tr["score"]) == tr["max"]
    check("Trend identified", tr["trend"] == "sideways" or full or not REQUIRE_FULL_TREND,
          f"{trend_txt} (score {out['trend_score']}"
          f"{'' if not REQUIRE_FULL_TREND or tr['trend'] == 'sideways' else ', all votes must agree'})")
    check("Support and resistance found", bool(sup and res),
          f"Support {sup['name']} {sup['price']:.2f} / Resistance {res['name']} {res['price']:.2f}"
          if sup and res else "Missing a level on one side")
    zone_lvl = level or (sup if direction == "long" else res)
    if zone_lvl:
        zlo, zhi = zone_lvl["price"] - buf, zone_lvl["price"] + buf
        zone_txt = f"{zone_lvl['name']} {zone_lvl['price']:.2f}, zone {zlo:.2f} to {zhi:.2f}"
    else:
        zone_txt = "No level for a reversal zone"
    if tr["trend"] == "sideways":
        zone_txt += " (sideways: must also be at the day's range edge)"
    check("Reversal candlestick pattern", pat is not None,
          f"{pat['name']} on {', '.join(f'{x.t:%H:%M}' for x in pat['bars'])}" if pat
          else f"No {'bullish' if direction == 'long' else 'bearish'} reversal pattern on the last closed bars")
    check("Price reacted inside reversal zone", in_zone, zone_txt)
    if CONFIRM:
        check("Confirmation candle", bool(pat and pat.get("confirmed")),
              pat["confirm_txt"] if pat else "Needs a pattern first")

    call = None
    if pat and zone_lvl:
        call = _build_call(name, cfg, direction, pat, zone_lvl, opposite, last.c, a, buf, day)
        risk_ok = MIN_RISK_ATR * a <= call["risk_points"] <= MAX_RISK_ATR * a
        check("Stop loss width OK", risk_ok,
              f"SL {call['sl_points']:.2f} pts = {call['risk_atr']} ATR "
              f"(floor {MIN_STOP_ATR} ATR so noise can't hit it, max {MAX_RISK_ATR} ATR)")
        room_ok = call["room_r"] is None or call["room_r"] >= MIN_ROOM_R
        opp_name = opposite["name"] if opposite else "none"
        check("Room to the next opposite level", room_ok,
              f"{opp_name} is {call['room_r']}R away (need {MIN_ROOM_R}R+)" if call["room_r"] is not None
              else "No opposite level in the way")
    else:
        check("Stop loss width OK", False, "Needs a pattern and a zone first")
        check("Room to the next opposite level", False, "Needs a pattern and a zone first")

    t = now.time()
    time_ok = out["live_session"] and FIRST_ENTRY <= t <= LAST_ENTRY
    check("Inside trading window", time_ok,
          f"New calls only {FIRST_ENTRY:%H:%M} to {LAST_ENTRY:%H:%M} IST on a live session (now {now:%H:%M})")
    if SKIP_LUNCH and "reversal" not in lunch_open:
        in_lunch = LUNCH[0] <= t < LUNCH[1]
        check("Not lunch-hour chop", not in_lunch,
              f"No new calls {LUNCH[0]:%H:%M}-{LUNCH[1]:%H:%M}: most calls in this hour hit the stop in the backtest")

    out["checks"] = checks
    out["passed"] = sum(1 for c in checks if c["ok"])
    out["total"] = len(checks)
    ready = all(c["ok"] for c in checks)
    out["status"] = "READY" if ready else "WATCH"
    out["missing"] = [c["check"] for c in checks if not c["ok"]]

    if call:
        reasons = [
            f"Trend is {tr['trend']} ({out['trend_score']}): " + "; ".join(
                f"{v['factor']} {'+' if v['vote'] > 0 else ('-' if v['vote'] < 0 else '0')}" for v in tr["votes"]),
            f"Reversal zone at {zone_txt}.",
            f"{pat['name']}: {pat['why']}",
            *( [pat["confirm_txt"] + "."] if pat.get("confirm_txt") else [] ),
            (f"Stop loss {call['stop_loss']:.2f} = {call['sl_points']:.2f} pts. The pattern/level stop "
             f"{call['structure_stop']:.2f} was closer than {MIN_STOP_ATR:g} ATR ({a:.2f} pts), so it was widened: "
             f"in the backtest most stops under 1 ATR were hit by normal 5-minute noise."
             if call["stop_widened"] else
             f"Stop loss {call['stop_loss']:.2f} = {call['sl_points']:.2f} pts, beyond the pattern "
             f"{'low' if direction == 'long' else 'high'} and the level plus a 0.1 ATR buffer."),
            f"Target {call['target']:.2f} = {call['target_points']:.2f} pts, exactly 3x the stop loss points.",
        ]
        if call["breakeven_trigger"] is not None:
            reasons.append(f"Manage: when index reaches {call['breakeven_trigger']:.2f} (+{BREAKEVEN_AT_R:g}R), move SL to entry "
                           f"{call['entry']:.2f}; at {call['trail_trigger']:.2f} (+2R) move SL to "
                           f"{call['trail_stop']:.2f} to lock +1R.")
        if opposite:
            reasons.append(f"Next {'resistance' if direction == 'long' else 'support'}: {opposite['name']} "
                           f"{opposite['price']:.2f} ({call['room_r']}R away); book partial there if price stalls.")
        if call["expiry_today"]:
            reasons.append("Expiry day: premiums decay fast after 13:30, prefer the next expiry or exit quickly.")
        call["id"] = f"{name}-{day.isoformat()}-{last.t:%H%M}-{direction}"
        call["generated_at"] = f"{last.end:%H:%M}"
        call["pattern"] = pat["name"]
        call["trend"] = tr["trend"]
        call["reasons"] = reasons
        call["data_points"] = [
            {"item": "Index LTP (last 5-min close)", "value": out["ltp"]},
            {"item": "Previous close", "value": out.get("prev_close")},
            {"item": "Change %", "value": out.get("change_pct")},
            {"item": "Day high / low", "value": f"{out['day_high']} / {out['day_low']}"},
            {"item": "EMA9 / EMA21", "value": f"{tr['ema9']:.2f} / {tr['ema21']:.2f}"},
            {"item": "ATR(14, 5-min)", "value": out["atr"]},
            {"item": "Support", "value": f"{sup['name']} {sup['price']:.2f}" if sup else "—"},
            {"item": "Resistance", "value": f"{res['name']} {res['price']:.2f}" if res else "—"},
            {"item": "Pattern bars", "value": ", ".join(
                f"{x.t:%H:%M} O{x.o:.1f} H{x.h:.1f} L{x.l:.1f} C{x.c:.1f}" for x in pat["bars"])},
            {"item": "Option premium SL / target (approx, delta 0.5)",
             "value": f"-{call['premium_sl_points']} / +{call['premium_target_points']} pts"},
        ]
        out["call"] = call
    out["reasons"] = [v["factor"] + ": " + v["detail"] for v in tr["votes"]]
    out["setup"] = "Trend reversal at level"
    if FLUSH and out["status"] != "READY":
        _try_flush(out, name, cfg, today, prev, levels, a, buf, now, day, tr, "flush" in lunch_open)
    if STRUCT and out["status"] != "READY":
        _try_struct(out, name, cfg, today, levels, a, buf, now, day, tr)
    return out


def _try_flush(out: dict[str, Any], name: str, cfg: dict[str, Any], today: list[Bar], prev: list[Bar],
               levels: list[dict[str, Any]], a: float, buf: float, now: datetime, day: date,
               tr: dict[str, Any], lunch_ok: bool = False) -> None:
    fl = _flush_reversal(today, prev, levels, a, buf)
    if not fl:
        out["flush"] = None
        return
    long = fl["direction"] == "long"
    x = fl["trigger"]
    if FLUSH_SL == "trigger":
        level = {"name": "Trigger candle " + ("low" if long else "high"), "price": x.l if long else x.h}
        pat = {"low": x.l, "high": x.h, "bars": fl["base"] + [x]}
    else:
        level = fl["level"] or {"name": "Base " + ("low" if long else "high"),
                                "price": fl["base_lo"] if long else fl["base_hi"]}
        pat = {"low": fl["base_lo"], "high": fl["base_hi"], "bars": fl["base"] + [x]}
    origin = {"name": "Start of the " + ("drop" if long else "rally"), "price": fl["origin"]}
    call = _build_call(name, cfg, fl["direction"], pat, level, origin, x.c, a, buf, day)
    checks: list[dict[str, Any]] = []

    def check(n: str, ok: bool, d: str) -> None:
        checks.append({"check": n, "ok": bool(ok), "detail": d})

    word = "drop" if long else "rally"
    check(f"Sharp {word} into the level", True,
          f"{fl['move']:.1f} pts = {fl['move'] / a:.1f} ATR from {fl['origin']:.2f} (need {FLUSH_ATR:g} ATR+)")
    check("Base held support" if long else "Base held resistance",
          bool(fl["level"]) or (fl["touches"] >= 2 and not FLUSH_NEED_LEVEL),
          (f"Held {fl['level']['name']} {fl['level']['price']:.2f}" if fl["level"] else "No key level")
          + f"; base {fl['base_lo']:.2f}-{fl['base_hi']:.2f} tested {fl['touches']}x")
    check("Strong candle out of the base", True,
          f"{x.t:%H:%M} closed {x.c:.2f} {'above' if long else 'below'} base {'high' if long else 'low'} "
          f"{fl['base_hi'] if long else fl['base_lo']:.2f}, body {x.body:.1f} pts")
    check("Stop loss width OK", call["risk_points"] <= MAX_RISK_ATR * a,
          f"SL {call['sl_points']:.2f} pts = {call['risk_atr']} ATR (max {MAX_RISK_ATR:g})")
    check("Room back to where the move started", (call["room_r"] or 0) >= FLUSH_ROOM_R,
          f"{origin['name']} {fl['origin']:.2f} is {call['room_r']}R away (need {FLUSH_ROOM_R:g}R+)")
    t = now.time()
    check("Inside trading window", out["live_session"] and FIRST_ENTRY <= t <= LAST_ENTRY,
          f"New calls only {FIRST_ENTRY:%H:%M} to {LAST_ENTRY:%H:%M} IST on a live session (now {now:%H:%M})")
    if SKIP_LUNCH and not lunch_ok:
        check("Not lunch-hour chop", not (LUNCH[0] <= t < LUNCH[1]), "No new calls 12:00-13:00")
    passed = all(c["ok"] for c in checks)
    out["flush"] = {"direction": fl["direction"], "passed": sum(c["ok"] for c in checks), "total": len(checks),
                    "checks": checks}
    if not passed:
        return
    call["reasons"] = [
        f"Flush reversal: price {'fell' if long else 'rose'} {fl['move']:.1f} pts ({fl['move'] / a:.1f} ATR) from "
        f"{fl['origin']:.2f}, against the intraday trend ({tr['trend']}), then stopped.",
        f"Base {fl['base_lo']:.2f}-{fl['base_hi']:.2f} for {FLUSH_BASE} candles"
        + (f" at {fl['level']['name']} {fl['level']['price']:.2f}" if fl["level"] else "")
        + f", tested {fl['touches']}x: {'sellers' if long else 'buyers'} could not push further.",
        f"Trigger: {x.t:%H:%M} candle closed {x.c:.2f}, {'above' if long else 'below'} the base with a "
        f"{x.body:.1f}-pt body: {'buyers' if long else 'sellers'} took over.",
        f"Stop loss {call['stop_loss']:.2f} = {call['sl_points']:.2f} pts "
        f"({'below' if long else 'above'} the base{', widened to 1 ATR' if call['stop_widened'] else ''}).",
        f"Target {call['target']:.2f} = {call['target_points']:.2f} pts (1:3). Price usually heads back toward "
        f"{origin['name'].lower()} {fl['origin']:.2f}, {call['room_r']}R away.",
        f"Manage: at {call['breakeven_trigger']:.2f} (+{BREAKEVEN_AT_R:g}R) move SL to entry; at {call['trail_trigger']:.2f} "
        f"(+2R) move SL to {call['trail_stop']:.2f}.",
    ]
    call.update({
        "id": f"{name}-{day.isoformat()}-{x.t:%H%M}-{fl['direction']}-flush",
        "generated_at": f"{x.end:%H:%M}", "pattern": "Flush reversal", "trend": tr["trend"],
        "data_points": [
            {"item": "Index LTP", "value": out["ltp"]},
            {"item": "Move origin", "value": r2(fl["origin"])},
            {"item": "Base low / high", "value": f"{fl['base_lo']:.2f} / {fl['base_hi']:.2f}"},
            {"item": "ATR(14, 5-min)", "value": out["atr"]},
            {"item": "Trigger candle", "value": f"{x.t:%H:%M} O{x.o:.1f} H{x.h:.1f} L{x.l:.1f} C{x.c:.1f}"},
        ],
    })
    out.update({"checks": checks, "passed": len(checks), "total": len(checks), "status": "READY", "missing": [],
                "call": call, "setup": "Flush reversal",
                "looking_for": "CE (flush reversal)" if long else "PE (flush reversal)"})


EXIT_BY = dtime(15, 15)
COOLDOWN_MIN = 30


PARTIAL_AT_R = 0.0  # book this share of the position at +2R (0 = off)


def _outcome(call: dict[str, Any], after: list[Bar]) -> dict[str, Any]:
    long = call["direction"] == "long"
    entry, sl, tgt, risk = call["entry"], call["stop_loss"], call["target"], call["risk_points"]
    be_r = call.get("breakeven_r", BREAKEVEN_AT_R)
    stage = "stop"
    booked = 0.0  # R already banked by the partial exit
    share = 1.0  # share of the position still open
    for x in after:
        if x.t.time() >= EXIT_BY:
            break
        hit_sl = x.l <= sl if long else x.h >= sl
        hit_tg = x.h >= tgt if long else x.l <= tgt
        if hit_sl:  # a bar touching both counts as the stop
            r = ((sl - entry) if long else (entry - sl)) / risk
            return {"result": stage, "R": round(booked + share * r, 2), "exit_time": f"{x.t:%H:%M}",
                    "exit": round(sl, 2)}
        if hit_tg:
            return {"result": "target", "R": round(booked + share * RR, 2), "exit_time": f"{x.t:%H:%M}", "exit": tgt}
        if PARTIAL_AT_R and share == 1.0 and ((x.h - entry) if long else (entry - x.l)) / risk >= TRAIL_AT_R:
            booked, share = PARTIAL_AT_R * TRAIL_AT_R, 1.0 - PARTIAL_AT_R
        # manage the stop only after this bar is done, never inside it
        best = ((x.h - entry) if long else (entry - x.l)) / risk
        if TRAIL_AT_R and best >= TRAIL_AT_R and stage != "trail +1R":
            sl = entry + risk if long else entry - risk
            stage = "trail +1R"
        elif be_r and best >= be_r and stage == "stop":
            sl = entry
            stage = "breakeven"
    last = [x for x in after if x.t.time() < EXIT_BY]
    if not last:
        return {"result": "open", "R": 0.0, "exit_time": None, "exit": None}
    px = last[-1].c
    r = booked + share * ((px - entry) if long else (entry - px)) / risk
    return {"result": "time exit", "R": round(r, 2), "exit_time": f"{last[-1].end:%H:%M}", "exit": round(px, 2)}


def _pullback_fill(call: dict[str, Any], after: list[Bar]) -> tuple[dict[str, Any], list[Bar]] | None:
    """Limit entry ENTRY_PULLBACK_R back toward the stop; same stop, target re-based to 3x the new risk."""
    long = call["direction"] == "long"
    sl = call["stop_loss"]
    limit = call["entry"] - ENTRY_PULLBACK_R * call["risk_points"] * (1 if long else -1)
    for k, b in enumerate(after[:PULLBACK_BARS]):
        if (b.l <= limit) if long else (b.h >= limit):
            risk = abs(limit - sl)
            c = dict(call, entry=round(limit, 2), risk_points=round(risk, 2),
                     target=round(limit + (RR * risk if long else -RR * risk), 2))
            stopped_in_bar = (b.l <= sl) if long else (b.h >= sl)
            rest = [b] if stopped_in_bar else []
            return c, rest + after[k + 1:]
    return None


def setup_of(pattern: str | None) -> str:
    """Which lunch-gated setup a call pattern belongs to ("structure" breakouts are never blocked)."""
    if pattern == "Flush reversal":
        return "flush"
    if pattern in ("Higher-low breakout", "Lower-high breakdown"):
        return "structure"
    return "reversal"


def in_lunch(hhmm: str) -> bool:
    return LUNCH[0] <= dtime.fromisoformat(hhmm) < LUNCH[1]


def lunch_shadow(sessions: int = 5) -> list[dict[str, Any]]:
    """Calls the lunch block stopped: the replay with the block lifted, keeping only the 12:00-13:00 calls
    of the blocked setups. Scored with the same exits as real calls; never booked as calls."""
    blocked = {s for s in LUNCH_SETUPS if s not in LUNCH_OPEN}
    if not blocked:
        return []
    bt = backtest(sessions, lunch_open=frozenset(LUNCH_SETUPS))
    return [dict(t, setup=setup_of(t["pattern"])) for t in bt["trades"]
            if in_lunch(t["time"]) and setup_of(t["pattern"]) in blocked]


def backtest(sessions: int = 20, lunch_open: frozenset[str] | None = None) -> dict[str, Any]:
    """Replay every closed bar of recent sessions and score each READY call."""
    trades: list[dict[str, Any]] = []
    errors: list[str] = []
    sessions = max(1, min(int(sessions), 55))
    for name, cfg in INDICES.items():
        try:
            all_bars = fetch_bars(cfg["yahoo"], "60d" if sessions > 4 else "5d")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            continue
        by_day: dict[date, list[Bar]] = {}
        for x in all_bars:
            by_day.setdefault(x.t.date(), []).append(x)
        ordered = sorted(by_day)
        for i, d in enumerate(ordered):
            if i == 0 or i < len(ordered) - sessions:
                continue
            day_bars = by_day[d]
            bars = by_day[ordered[i - 1]] + day_bars
            last_call: datetime | None = None
            for x in day_bars:
                now = x.end
                if not (FIRST_ENTRY <= now.time() <= LAST_ENTRY):
                    continue
                if last_call and now - last_call < timedelta(minutes=COOLDOWN_MIN):
                    continue
                res = analyse(name, bars, now, lunch_open=lunch_open)
                # replay is not live, so judge every check except the clock
                if not res.get("call") or any(not c["ok"] for c in res["checks"]
                                               if c["check"] != "Inside trading window"):
                    continue
                call = res["call"]
                after = [b for b in day_bars if b.t >= now]
                if ENTRY_PULLBACK_R:
                    filled = _pullback_fill(call, after)
                    if filled is None:
                        last_call = now
                        continue
                    call, after = filled
                trades.append({
                    "date": d.isoformat(), "time": call["generated_at"], "index": name,
                    "direction": call["direction"],
                    "option": call["option"], "trend": call["trend"], "pattern": call["pattern"],
                    "entry": call["entry"], "stop_loss": call["stop_loss"], "target": call["target"],
                    "sl_points": call["sl_points"], "target_points": call["target_points"],
                    **_outcome(call, after),
                })
                last_call = now
    trades.sort(key=lambda t: (t["date"], t["time"], t["index"]))
    points: dict[str, dict[str, float]] = {}
    for name in INDICES:
        mine = [t for t in trades if t["index"] == name]
        if mine:
            points[name] = {
                "calls": len(mine),
                "avg_sl_points": round(sum(t["sl_points"] for t in mine) / len(mine), 1),
                "avg_target_points": round(sum(t["target_points"] for t in mine) / len(mine), 1),
                "min_sl_points": round(min(t["sl_points"] for t in mine), 1),
                "max_sl_points": round(max(t["sl_points"] for t in mine), 1),
            }
    n = len(trades)
    wins = sum(1 for t in trades if t["result"] == "target")
    losses = sum(1 for t in trades if t["result"] == "stop")
    be = sum(1 for t in trades if t["result"] == "breakeven")
    trail = sum(1 for t in trades if t["result"] == "trail +1R")
    total_r = round(sum(t["R"] for t in trades), 2)
    return {
        "ok": True,
        "sessions": sessions,
        "trades": trades,
        "summary": {
            "calls": n, "target_hit": wins, "stop_hit": losses,
            "breakeven_exit": be, "trail_exit": trail,
            "time_exit": n - wins - losses - be - trail,
            "win_rate": round(wins / n * 100, 1) if n else None,
            "not_lost_rate": round((n - losses) / n * 100, 1) if n else None,
            "profitable_rate": round(sum(1 for t in trades if t["R"] > 0) / n * 100, 1) if n else None,
            "total_R": total_r,
            "avg_R": round(total_r / n, 2) if n else None,
            "breakeven_win_rate": round(100 / (1 + RR), 1),
        },
        "points": points,
        "errors": errors,
        "note": f"Index points, before option premium decay and charges. Exit by {EXIT_BY:%H:%M}. "
                f"A bar touching both stop and target counts as stop. SL moves to entry at "
                f"+{BREAKEVEN_AT_R:g}R and locks +1R at +{TRAIL_AT_R:g}R. {COOLDOWN_MIN}-min cooldown per index.",
    }


def live_quotes(results: list[dict[str, Any]]) -> None:
    """Show the live index level (Groww) instead of the last, possibly lagging, Yahoo 5-min close."""
    import groww

    for r in results:
        q = _safe(groww.index_quote, r.get("index"))
        if q and q.get("ltp"):
            r["bar_close"] = r.get("ltp")
            r["ltp"] = r2(q["ltp"])
            if q.get("change_pct") is not None:
                r["change_pct"] = r2(q["change_pct"])
            r["price_source"] = "Groww live"


def _safe(fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except Exception:  # noqa: BLE001
        return None


def _gap(bars: list[Bar], now: datetime) -> dict[str, Any]:
    done = [b for b in bars if b.end <= now]
    if not done:
        return {}
    day = done[-1].t.date()
    today = [b for b in done if b.t.date() == day]
    prev = [b for b in done if b.t.date() < day]
    if not prev:
        return {}
    pc, op, last = prev[-1].c, today[0].o, today[-1].c
    pct = (op / pc - 1) * 100
    kind = "gap up" if pct >= 0.25 else ("gap down" if pct <= -0.25 else "flat open")
    filled = (min(b.l for b in today) <= pc) if pct > 0 else (max(b.h for b in today) >= pc)
    return {"kind": kind, "pct": r2(pct), "prev_close": r2(pc), "open": r2(op),
            "filled": bool(filled) if kind != "flat open" else None,
            "from_open_pct": r2((last / op - 1) * 100)}


def _grade_and_context(res: dict[str, Any], glob: dict[str, Any], vix: dict[str, Any]) -> None:
    """Grade the call and list the bigger picture. Information only: in the 55-session backtest,
    blocking on daily trend, US futures or VIX made results worse, so none of these veto a call."""
    call = res["call"]
    long = call["direction"] == "long"
    ctx = res.get("context") or {}
    rows: list[dict[str, str]] = []

    def add(factor: str, reading: str, stance: str) -> None:
        rows.append({"factor": factor, "reading": reading, "stance": stance})

    def side(up: bool | None) -> str:
        if up is None:
            return "neutral"
        return "with" if up == long else "against"

    d = ctx.get("daily") or {}
    if d.get("trend") in ("up", "down", "range"):
        add("Daily trend (long term)", f"{d['trend']} - {d.get('detail', '')}",
            side(None if d["trend"] == "range" else d["trend"] == "up"))
    t = ctx.get("tf15") or {}
    if t.get("trend") in ("up", "down", "mixed"):
        add("15-min trend", f"{t['trend']} - {t.get('detail', '')}",
            side(None if t["trend"] == "mixed" else t["trend"] == "up"))
    g = ctx.get("gap") or {}
    if g.get("kind"):
        fill = "" if g.get("filled") is None else (", gap filled" if g["filled"] else ", gap not filled")
        add("Opening gap", f"{g['kind']} {g['pct']:+.2f}% vs prev close {g['prev_close']}{fill}",
            "neutral" if g["kind"] == "flat open" else side(g["kind"] == "gap up"))
    if glob.get("bias") in ("positive", "negative", "neutral"):
        top = ", ".join(f"{r['name']} {r['change_pct']:+.2f}%" for r in glob.get("rows", [])[:4])
        add("Global markets", f"{glob['bias']} (score {glob.get('score')}) - {top}",
            side(None if glob["bias"] == "neutral" else glob["bias"] == "positive"))
    if vix.get("level") is not None:
        hot = vix["regime"] in ("high", "extreme") or (vix.get("change_pct") or 0) >= 5
        add("India VIX", f"{vix['level']} ({vix['regime']}, {vix.get('change_pct', 0):+.2f}% today)",
            "caution" if hot else "neutral")
    oi = ctx.get("oi") or {}
    if oi.get("ok"):
        add("Option chain OI", f"PCR {oi['pcr']}, max pain {oi['max_pain']}, call wall {oi['call_wall']}, "
            f"put wall {oi['put_wall']}, {oi['buildup']} ({oi['source']})",
            side(None if oi["bias"] == "neutral" else oi["bias"] == "bullish"))
    else:
        add("Option chain OI", oi.get("error") or "unavailable", "neutral")

    w = sum(1 for r in rows if r["stance"] == "with")
    a = sum(1 for r in rows if r["stance"] == "against")
    pattern = call.get("pattern")
    grade = "B" if pattern in ("Flush reversal", "Higher-low breakout", "Lower-high breakdown") else "A"
    call["grade"] = grade
    call["grade_note"] = {
        "Flush reversal": "Counter-trend flush reversal: no edge in the last 55 sessions, take half size",
        "Higher-low breakout": "Trend-change breakout: smaller edge in backtest (+0.58R avg), take half size",
        "Lower-high breakdown": "Trend-change breakdown: smaller edge in backtest (+0.30R avg), take half size",
    }.get(pattern, "Trend setup at a level: main strategy (+1.2R avg in backtest)")
    call["context"] = rows
    call["context_score"] = {"with": w, "against": a}
    call["reasons"].append(f"Big picture: {w} factor(s) with the trade, {a} against "
                           f"(information only, not a filter).")


def _attach_option(res: dict[str, Any], now: datetime, ltp_fetch: Any, vix: float | None,
                   replay: bool = False) -> None:
    import options  # options imports this module

    call = res["call"]
    try:
        op = options.plan(call, now, ltp_fetch=ltp_fetch, vix=vix)
    except Exception as e:  # noqa: BLE001
        op = {"ok": False, "error": str(e)}
    if replay and op.get("ok"):
        if op["source"] != "live":
            op["why"].append("Replay: no traded prices for this contract at that time, so the contract and "
                             "premiums are illustrative estimates.")
        elif now.date() < datetime.now(IST).date():
            op["why"].append("Replay of a past session: premiums are that time's real candle closes, but the "
                             "contract is picked from today's listed expiries.")
    call["option_plan"] = op
    if op.get("ok"):
        call["option"] = f"{call['index']} {op['expiry']} {op['strike']} {op['type']}"
        call["strike"] = op["strike"]
        call["expiry"] = op["expiry_dt"][:10]
        call["expiry_today"] = False
        call["premium_sl_points"] = op["premium_sl_points"]
        call["premium_target_points"] = op["premium_target_points"]
        call["reasons"] += op["why"]
        ok = (op["premium_rr"] or 0) >= options.MIN_PREMIUM_RR
        detail = (f"{op['contract']}: buy ~{op['premium_entry']}, SL {op['premium_sl']} "
                  f"(-{op['premium_sl_points']}), target {op['premium_target']} (+{op['premium_target_points']}), "
                  f"premium R:R 1:{op['premium_rr']} (need 1:{options.MIN_PREMIUM_RR:g}+ after time decay)")
    else:
        ok, detail = False, op.get("error") or "No option contract"
    res["checks"].append({"check": "Option premium still 1:2.5+", "ok": ok, "detail": detail})
    res["passed"] = sum(1 for c in res["checks"] if c["ok"])
    res["total"] = len(res["checks"])
    if not ok:
        res["status"] = "WATCH"
        res["missing"] = [c["check"] for c in res["checks"] if not c["ok"]]


def _replay_fetcher(now: datetime) -> Any:
    import option_prices

    return option_prices.fetcher(now)


def generate(as_of: str | None = None, ltp_fetch: Any = None, upstox_token: str | None = None) -> dict[str, Any]:
    import context

    now = datetime.now(IST)
    if as_of:
        s = as_of.strip()
        try:
            now = datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        except ValueError:
            hh, mm = (int(p) for p in s.split(":"))
            now = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    rng = "60d" if (datetime.now(IST) - now) > timedelta(days=3) else "5d"
    replay = bool(as_of)
    results = []
    for name, cfg in INDICES.items():
        try:
            bars = fetch_bars(cfg["yahoo"], rng)
            oi = {"ok": False, "error": "Replay: option chain OI is only available live"} if replay \
                else _safe(context.option_oi, name, upstox_token) or {"ok": False, "error": "OI fetch failed"}
            extra = []
            if oi.get("ok"):
                if oi.get("call_wall"):
                    extra.append({"name": f"OI call wall {oi['call_wall']}", "price": float(oi["call_wall"])})
                if oi.get("put_wall"):
                    extra.append({"name": f"OI put wall {oi['put_wall']}", "price": float(oi["put_wall"])})
            res = analyse(name, bars, now, extra)
            res["context"] = {
                "daily": _safe(context.daily_trend, name, now.date()) or {"trend": "unknown"},
                "tf15": _safe(context.tf15_trend, bars, now) or {"trend": "unknown"},
                "gap": _safe(_gap, bars, now) or {},
                "oi": oi,
            }
            results.append(res)
        except Exception as e:  # noqa: BLE001
            results.append({"index": name, "label": cfg["label"], "status": "ERROR", "message": str(e),
                            "checks": [], "reasons": []})
    if not replay:
        live_quotes(results)
    glob = {"rows": [], "bias": "unknown", "score": None} if replay else (
        _safe(context.global_snapshot) or {"rows": [], "bias": "unknown", "score": None})
    vix_now = _safe(context.vix_state, now) or {"level": None}
    for r in results:
        if r.get("status") == "READY" and r.get("call"):
            r["call"]["signal_time"] = f"{now:%Y-%m-%d} {r['call']['generated_at']}"
            _grade_and_context(r, glob, vix_now)
    if any(r.get("status") == "READY" for r in results):
        import options

        vix = options.india_vix()
        for r in results:
            if r.get("status") == "READY" and r.get("call"):
                # a replay is priced from the option's real candles at that time, not from live quotes
                _attach_option(r, now, _replay_fetcher(now) if as_of else ltp_fetch, vix, replay=bool(as_of))
    ready = [r["call"] for r in results if r.get("status") == "READY" and r.get("call")]
    return {
        "ok": True,
        "as_of": now.strftime("%Y-%m-%d %H:%M IST"),
        "replay": bool(as_of),
        "global": glob,
        "vix": vix_now,
        "source": "Signals: " + "/".join(sorted({BAR_SOURCE.get(c["yahoo"], "Yahoo") for c in INDICES.values()}))
                  + " 5-min bars · live index, premiums and OI: "
                  + ("Groww (free)" if any(r.get("price_source") for r in results) else "estimates (Groww unreachable)"),
        "rules": {
            "rr": f"1:{RR:g}",
            "window": f"{FIRST_ENTRY:%H:%M}-{LAST_ENTRY:%H:%M} IST",
            "stop": f"beyond pattern + level, at least {MIN_STOP_ATR:g} ATR, max {MAX_RISK_ATR:g} ATR; "
                    f"SL to entry at +{BREAKEVEN_AT_R:g}R, lock +1R at +{TRAIL_AT_R:g}R; no calls 12:00-13:00; "
                    f"next level {MIN_ROOM_R:g}R+ away; option delta ~0.55, premium 1:2.5+",
        },
        "indices": results,
        "ready": ready,
        "disclaimer": "Education and paper trading only. Not investment advice. Options can lose 100% of premium.",
    }
