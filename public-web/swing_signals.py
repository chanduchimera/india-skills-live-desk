"""Swing segments: Nifty 50 stocks (cash) and Gold / Natural gas (MCX), one rule family.

Trend pullback: in the direction of the 200-day average, enter at the close of a day when the
2-day RSI is stretched against the trend; exit at the close once price is back across the short
exit average, after the time limit, or at the ATR stop. Daily bars from Yahoo (10 years for the
backtest), live last price from Groww for stocks.
"""

from __future__ import annotations

import json
import time as _time
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

NIFTY50 = """ADANIENT ADANIPORTS APOLLOHOSP ASIANPAINT AXISBANK BAJAJ-AUTO BAJFINANCE BAJAJFINSV BEL BHARTIARTL
CIPLA COALINDIA DRREDDY EICHERMOT ETERNAL GRASIM HCLTECH HDFCBANK HDFCLIFE HEROMOTOCO HINDALCO HINDUNILVR ICICIBANK
INDUSINDBK INFY ITC JIOFIN JSWSTEEL KOTAKBANK LT M&M MARUTI NESTLEIND NTPC ONGC POWERGRID RELIANCE SBILIFE SBIN
SHRIRAMFIN SUNPHARMA TATACONSUM TATASTEEL TCS TECHM TITAN TRENT ULTRACEMCO WIPRO""".split()

SEGMENTS: dict[str, dict[str, Any]] = {
    "equity": {
        "label": "Equity swing (Nifty 50 stocks)",
        "cost_pct": 0.25,
        "market_filter": "^NSEI",
        # v2 (2026-12-24), chosen on 2016-2021 and checked on 2022-2026: Nifty must also be above its 50-day
        # average (unseen-period avg +0.23% -> +0.55% a trade, worst month -116% -> -43%), a 5 ATR stop
        # (3 ATR stopped out normal dips), and a cap so a sell-off cannot stack correlated buys.
        "market_mas": (200, 50),
        "max_open": 10,
        "new_per_day": 3,
        "instruments": {s: {"yahoo": s + ".NS", "long": True, "short": False, "trend_ma": 200, "rsi": 5,
                            "exit_ma": 10, "max_days": 15, "stop_atr": 5.0} for s in NIFTY50},
        "how": "Buy the stock in cash (delivery / CNC). No shorting.",
    },
    "commodity": {
        "label": "Commodities (Gold, Natural gas)",
        "cost_pct": 0.05,
        "market_filter": None,
        "instruments": {
            "GOLD": {"yahoo": "GC=F", "long": True, "short": False, "trend_ma": 200, "rsi": 20, "exit_ma": 10,
                     "max_days": 10, "stop_atr": 2.0, "mcx": "MCX GOLDM / GOLD futures",
                     "proxy": "COMEX gold futures (USD)"},
            "NATURALGAS": {"yahoo": "NG=F", "long": True, "short": True, "trend_ma": 200, "rsi": 5, "exit_ma": 5,
                           "max_days": 10, "stop_atr": 3.0, "mcx": "MCX NATGASMINI / NATURALGAS futures",
                           "proxy": "NYMEX natural gas futures (USD)"},
        },
        "how": "Trade the MCX future in the same direction; use the % stop and the exit rule (the USD contract drives MCX).",
    },
}

RULES_VERSION = {"equity": "v2 2026-12-24: Nifty above 200- and 50-day averages, 5 ATR stop, max 10 open / 3 new a day",
                 "commodity": "v1"}

_BARS: dict[str, tuple[float, list]] = {}
BARS_TTL = 6 * 3600
_BT: dict[str, tuple[float, dict]] = {}
BT_TTL = 12 * 3600


def fetch_daily(symbol: str, rng: str = "10y") -> list[tuple]:
    key = f"{symbol}|{rng}"
    hit = _BARS.get(key)
    if hit and _time.time() - hit[0] < (300 if rng in ("1y", "2y") else BARS_TTL):
        return hit[1]
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?range={rng}&interval=1d&includePrePost=false")
    err: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.load(r)["chart"]["result"][0]
            break
        except Exception as e:  # noqa: BLE001
            err = e
            _time.sleep(1 + attempt)
    else:
        raise RuntimeError(f"{symbol}: {err}")
    q = res["indicators"]["quote"][0]
    out = []
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, l, c = (q[k][i] for k in ("open", "high", "low", "close"))
        if None in (o, h, l, c):
            continue
        d = datetime.fromtimestamp(ts, IST).date() if symbol.endswith(".NS") or symbol.startswith("^NSE") \
            else datetime.fromtimestamp(ts, timezone.utc).date()
        if out and out[-1][0] == d:
            out[-1] = (d, out[-1][1], max(out[-1][2], h), min(out[-1][3], l), c)
        else:
            out.append((d, o, h, l, c))
    _BARS[key] = (_time.time(), out)
    return out


def _fetch_many(symbols: list[str], rng: str) -> dict[str, list]:
    def one(s: str):
        try:
            return s, fetch_daily(s, rng)
        except Exception:  # noqa: BLE001
            return s, None
    with ThreadPoolExecutor(8) as ex:
        return {s: b for s, b in ex.map(one, symbols) if b}


def _indicators(bars: list[tuple], cfg: dict[str, Any]) -> dict[str, list]:
    c = [b[4] for b in bars]
    h = [b[2] for b in bars]
    l = [b[3] for b in bars]
    n = len(c)
    pre = [0.0]
    for x in c:
        pre.append(pre[-1] + x)

    def sma(p: int) -> list:
        return [(pre[i + 1] - pre[i + 1 - p]) / p if i >= p - 1 else None for i in range(n)]

    rsi: list = [None] * n
    if n > 3:
        g = l2 = 0.0
        for i in range(1, 3):
            d = c[i] - c[i - 1]
            g += max(d, 0)
            l2 += max(-d, 0)
        g /= 2
        l2 /= 2
        for i in range(2, n):
            if i > 2:
                d = c[i] - c[i - 1]
                g = (g + max(d, 0)) / 2
                l2 = (l2 + max(-d, 0)) / 2
            rsi[i] = 100.0 if l2 == 0 else 100 - 100 / (1 + g / l2)
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, n)]
    atr = [sum(tr[i - 13:i + 1]) / 14 if i >= 14 else None for i in range(n)]
    return {"trend": sma(cfg["trend_ma"]), "exit": sma(cfg["exit_ma"]), "rsi": rsi, "atr": atr}


def _signal_side(i: int, c: list, ind: dict, cfg: dict, mkt_ok: bool) -> int:
    t, r = ind["trend"][i], ind["rsi"][i]
    if t is None or r is None or ind["atr"][i] is None:
        return 0
    if cfg["long"] and mkt_ok and c[i] > t and r < cfg["rsi"]:
        return 1
    if cfg["short"] and c[i] < t and r > 100 - cfg["rsi"]:
        return -1
    return 0


def candidates(bars: list[tuple], cfg: dict[str, Any], cost: float,
               mkt_up: dict | None = None) -> list[dict[str, Any]]:
    """Every signal day with the trade it would give, before the portfolio caps; the last may still be open."""
    ind = _indicators(bars, cfg)
    o = [b[1] for b in bars]
    h = [b[2] for b in bars]
    l = [b[3] for b in bars]
    c = [b[4] for b in bars]
    out: list[dict[str, Any]] = []
    for i in range(len(c)):
        side = _signal_side(i, c, ind, cfg, True if mkt_up is None else mkt_up.get(bars[i][0], False))
        if not side:
            continue
        entry = c[i]
        stop = entry - side * cfg["stop_atr"] * ind["atr"][i]
        t = {"side": "BUY" if side == 1 else "SELL", "signal_date": str(bars[i][0]), "entry": round(entry, 2),
             "stop": round(stop, 2), "stop_pct": round(abs(entry - stop) / entry * 100, 2), "status": "open",
             "rsi2": round(ind["rsi"][i], 1),
             "exit_rule": f"close {'above' if side == 1 else 'below'} {cfg['exit_ma']}-day average or day {cfg['max_days']}"}
        for j in range(i + 1, len(c)):
            if (side == 1 and l[j] <= stop) or (side == -1 and h[j] >= stop):
                x, why = (min(o[j], stop) if side == 1 else max(o[j], stop)), "stop"
            elif (side == 1 and c[j] > ind["exit"][j]) or (side == -1 and c[j] < ind["exit"][j]):
                x, why = c[j], "exit average"
            elif j - i >= cfg["max_days"]:
                x, why = c[j], "time"
            else:
                continue
            t.update(status="closed", exit_date=str(bars[j][0]), exit=round(x, 2), reason=why, days=j - i,
                     ret_pct=round(side * (x / entry - 1) * 100 - cost, 2))
            break
        if t["status"] == "open":
            last = c[-1]
            t.update(days=len(c) - 1 - i, now=round(last, 2), ret_pct=round(side * (last / entry - 1) * 100 - cost, 2),
                     exit_avg=round(ind["exit"][-1], 2) if ind["exit"][-1] else None)
        out.append(t)
    return out


def select(cands: list[dict[str, Any]], max_open: int | None = None,
           new_per_day: int | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Take signals day by day, deepest dip first: one trade per instrument at a time, at most `max_open` open
    and `new_per_day` new. Returns (taken, skipped by a cap)."""
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in cands:
        by_day[t["signal_date"]].append(t)
    taken: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    busy: dict[str, str] = {}
    for d in sorted(by_day):
        held = [t for t in held if t["status"] == "open" or t["exit_date"] > d]
        new = 0
        for t in sorted(by_day[d], key=lambda t: t["rsi2"] if t["side"] == "BUY" else -t["rsi2"]):
            if busy.get(t["symbol"], "") >= d:
                continue
            if max_open and len(held) >= max_open:
                skipped.append(dict(t, skipped=f"{max_open} positions already open"))
                continue
            if new_per_day and new >= new_per_day:
                skipped.append(dict(t, skipped=f"{new_per_day} new trades already taken that day"))
                continue
            taken.append(t)
            held.append(t)
            busy[t["symbol"]] = "9999" if t["status"] == "open" else t["exit_date"]
            new += 1
    return taken, skipped


def simulate(bars: list[tuple], cfg: dict[str, Any], cost: float, mkt_up: dict | None = None) -> list[dict[str, Any]]:
    """Every trade the rules took on one instrument (no portfolio caps); the last one may still be open."""
    taken, _ = select([dict(t, symbol="") for t in candidates(bars, cfg, cost, mkt_up)])
    return [{k: v for k, v in t.items() if k != "symbol"} for t in taken]


def _market_up(symbol: str | None, rng: str, mas: tuple[int, ...] = (200,)) -> dict | None:
    """Date -> True when the market index closes above every one of the given moving averages."""
    if not symbol:
        return None
    bars = fetch_daily(symbol, rng)
    c = [b[4] for b in bars]
    pre = [0.0]
    for x in c:
        pre.append(pre[-1] + x)
    out = {}
    for i, x in enumerate(c):
        if i >= max(mas) - 1:
            out[bars[i][0]] = all(x > (pre[i + 1] - pre[i + 1 - p]) / p for p in mas)
    return out


def _portfolio(seg: dict[str, Any], data: dict[str, list], mkt: dict | None,
               patch=None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cands = []
    for name, cfg in seg["instruments"].items():
        bars = data.get(cfg["yahoo"])
        if not bars:
            continue
        if patch:
            bars = patch(name, bars)
        cands += [dict(t, symbol=name) for t in candidates(bars, cfg, seg["cost_pct"], mkt)]
    return select(cands, seg.get("max_open"), seg.get("new_per_day"))


def _stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    closed = sorted((t for t in trades if t["status"] == "closed"), key=lambda t: t["signal_date"])
    if not closed:
        return {"trades": 0}
    rs = [t["ret_pct"] for t in closed]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    h = len(rs) // 2 or 1
    years: dict[str, list] = defaultdict(list)
    for t in closed:
        years[t["signal_date"][:4]].append(t["ret_pct"])
    return {
        "trades": len(rs),
        "win_rate": round(len(wins) / len(rs) * 100, 1),
        "avg_pct": round(sum(rs) / len(rs), 2),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
        "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) else None,
        "avg_days": round(sum(t["days"] for t in closed) / len(closed), 1),
        "stops": sum(t["reason"] == "stop" for t in closed),
        "first_half_avg": round(sum(rs[:h]) / h, 2),
        "second_half_avg": round(sum(rs[h:]) / max(len(rs) - h, 1), 2),
        "years": [{"year": y, "trades": len(v), "win_rate": round(sum(x > 0 for x in v) / len(v) * 100, 1),
                   "avg_pct": round(sum(v) / len(v), 2), "sum_pct": round(sum(v), 1)} for y, v in sorted(years.items())],
    }


def backtest(segment: str, force: bool = False) -> dict[str, Any]:
    seg = SEGMENTS[segment]
    hit = _BT.get(segment)
    if hit and not force and _time.time() - hit[0] < BT_TTL:
        return hit[1]
    mkt = _market_up(seg["market_filter"], "10y", seg.get("market_mas", (200,)))
    data = _fetch_many([c["yahoo"] for c in seg["instruments"].values()], "10y")
    trades, skipped = _portfolio(seg, data, mkt)
    per: list[dict[str, Any]] = []
    for name in seg["instruments"]:
        st = _stats([t for t in trades if t["symbol"] == name])
        if st.get("trades"):
            per.append({"symbol": name, **{k: st.get(k) for k in ("trades", "win_rate", "avg_pct", "profit_factor")}})
    closed = [t for t in trades if t["status"] == "closed"]
    out = {
        "ok": True, "segment": segment, "label": seg["label"],
        "period": f"{min(t['signal_date'] for t in trades)} to {max(t['signal_date'] for t in trades)}" if trades else "",
        "summary": _stats(trades),
        "by_instrument": sorted(per, key=lambda x: -(x["trades"] or 0)),
        "trades": sorted(closed, key=lambda t: t["signal_date"], reverse=True)[:300],
        "all_trades": trades,
        "skipped_by_cap": len(skipped),
        "rules_version": RULES_VERSION[segment],
        "costs": f"{seg['cost_pct']}% round trip deducted from every trade",
        "note": ("Entry at the signal day's close, exit at a later close (or the stop). "
                 + ("Stocks are today's Nifty 50, so delisted / dropped names are missing (survivorship bias). "
                    if segment == "equity" else
                    "Uses COMEX / NYMEX continuous futures as the price history for MCX; roll gaps and the INR rate add noise. ")
                 + "Past results do not guarantee future returns."),
    }
    _BT[segment] = (_time.time(), out)
    return out


def scan(segment: str) -> dict[str, Any]:
    seg = SEGMENTS[segment]
    now = datetime.now(IST)
    mkt = _market_up(seg["market_filter"], "2y", seg.get("market_mas", (200,)))
    data = _fetch_many([c["yahoo"] for c in seg["instruments"].values()], "2y")
    live: dict[str, float] = {}
    if segment == "equity":
        try:
            import groww
            live = groww.stock_ltp(list(seg["instruments"]))
        except Exception:  # noqa: BLE001
            live = {}
    market_ok = True
    if mkt:
        last_day = max(mkt)
        market_ok = mkt[last_day]
    def patch(name: str, bars: list) -> list:
        if name in live and live[name] and bars[-1][0] == now.date():
            d, o, h, l, _c = bars[-1]
            px = live[name]
            return bars[:-1] + [(d, o, max(h, px), min(l, px), px)]
        return bars

    mk = None
    if mkt is not None:
        mk = dict(mkt)
        mk[max(mkt)] = market_ok
    taken, skipped = _portfolio(seg, data, mk, patch)
    last_by: dict[str, dict[str, Any]] = {}
    for t in taken:
        last_by[t["symbol"]] = t
    skipped_today = {(t["symbol"], t["signal_date"]): t["skipped"] for t in skipped}
    rows, signals, open_pos, capped = [], [], [], []
    for name, cfg in seg["instruments"].items():
        bars = data.get(cfg["yahoo"])
        if not bars or len(bars) < cfg["trend_ma"] + 5:
            rows.append({"symbol": name, "error": "no data"})
            continue
        bars = patch(name, bars)
        trades = [last_by[name]] if name in last_by else []
        ind = _indicators(bars, cfg)
        c = [b[4] for b in bars]
        i = len(c) - 1
        side = _signal_side(i, c, ind, cfg, market_ok)
        trend = "up" if c[i] > ind["trend"][i] else "down"
        row = {"symbol": name, "date": str(bars[i][0]), "price": round(c[i], 2),
               "change_pct": round((c[i] / c[i - 1] - 1) * 100, 2), "trend": trend,
               "trend_ma": round(ind["trend"][i], 2), "rsi2": round(ind["rsi"][i], 1),
               "exit_ma": round(ind["exit"][i], 2), "atr_pct": round(ind["atr"][i] / c[i] * 100, 2),
               "rule": (f"{'BUY' if cfg['long'] else ''}{' / ' if cfg['long'] and cfg['short'] else ''}"
                        f"{'SELL' if cfg['short'] else ''} when RSI2 "
                        f"{'< ' + str(cfg['rsi']) if cfg['long'] else ''}"
                        f"{' or > ' + str(100 - cfg['rsi']) if cfg['short'] else ''}"),
               "state": "watch"}
        if cfg.get("proxy"):
            row["proxy"] = cfg["proxy"]
            row["mcx"] = cfg["mcx"]
        last = trades[-1] if trades else None
        if last and last["status"] == "open" and last["signal_date"] != row["date"]:
            row["state"] = "in trade"
            open_pos.append({"symbol": name, **last, "mcx": cfg.get("mcx")})
        elif side and not (last and last["status"] == "open" and last["signal_date"] == row["date"]):
            row["state"] = "skipped"
            capped.append({"symbol": name, "price": row["price"], "rsi2": row["rsi2"],
                           "why": skipped_today.get((name, row["date"]), "portfolio cap")})
        elif side:
            row["state"] = "signal"
            stop = c[i] - side * cfg["stop_atr"] * ind["atr"][i]
            signals.append({
                "symbol": name, "side": "BUY" if side == 1 else "SELL", "date": row["date"], "price": row["price"],
                "stop": round(stop, 2), "stop_pct": round(abs(c[i] - stop) / c[i] * 100, 2),
                "rsi2": row["rsi2"], "trend_ma": row["trend_ma"], "exit_ma": row["exit_ma"],
                "exit_rule": f"Exit at a close {'above' if side == 1 else 'below'} the {cfg['exit_ma']}-day average "
                             f"(now {row['exit_ma']}) or after {cfg['max_days']} trading days, whichever first.",
                "mcx": cfg.get("mcx"), "proxy": cfg.get("proxy"),
                "why": [f"Trend {'up' if side == 1 else 'down'}: price {row['price']} {'above' if side == 1 else 'below'} the "
                        f"{cfg['trend_ma']}-day average {row['trend_ma']}",
                        f"2-day RSI {row['rsi2']} — a sharp {'dip' if side == 1 else 'rally'} against the trend",
                        f"Stop {cfg['stop_atr']} ATR away ({round(abs(c[i] - stop) / c[i] * 100, 2)}%)"]
                       + ([f"Nifty is above its {' and '.join(str(m) for m in seg.get('market_mas', (200,)))}-day "
                           f"averages (market filter on)"] if seg["market_filter"] else []),
            })
        rows.append(row)
    if segment == "equity":
        when = ("Market open: signals use the live price; act in the last 15 minutes (15:15–15:25) if the signal still holds at that time."
                if now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) < (15, 30)
                else "Market closed: signals are from the last close. Enter at the next close if the signal is still there, "
                     "or at the open if the price is close to the signal price.")
    else:
        when = ("Signals use the COMEX / NYMEX daily close (about 02:30–03:30 IST). Enter the MCX future in the morning "
                "session in the same direction; skip it if the price has already moved more than half the stop.")
    return {
        "ok": True, "segment": segment, "label": seg["label"], "as_of": now.strftime("%Y-%m-%d %H:%M"),
        "market_filter": None if not seg["market_filter"] else {
            "symbol": "Nifty 50", "ok": market_ok, "above_200dma": market_ok,
            "rule": "Nifty above its " + " and ".join(str(m) for m in seg.get("market_mas", (200,))) + "-day averages"},
        "signals": signals, "open": open_pos, "skipped_by_cap": capped, "rows": rows, "when": when, "how": seg["how"],
        "rules_version": RULES_VERSION[segment],
        "caps": {"max_open": seg.get("max_open"), "new_per_day": seg.get("new_per_day")},
        "price_source": "Groww live + Yahoo daily" if live else "Yahoo daily",
    }


def _day_pct(prev: float, now: float) -> float | None:
    if not prev:
        return None
    return round((now / prev - 1) * 100, 2)


def trade_day_pcts(trade: dict[str, Any], bars: list[tuple], cost: float) -> dict[str, float]:
    """Close-to-close percent of one commodity trade on each day it was held.

    Entry is the signal day's close, so that day is 0. Later days use the previous mark.
    The exit day uses the rule's exit price and deducts the round-trip cost.
    """
    dates = [str(b[0]) for b in bars]
    try:
        i = dates.index(trade["signal_date"])
    except ValueError:
        return {}
    side = 1 if trade["side"] == "BUY" else -1
    out = {trade["signal_date"]: 0.0}
    prev = float(trade["entry"])
    end = trade.get("exit_date") if trade.get("status") == "closed" else dates[-1]
    for j in range(i + 1, len(bars)):
        day = dates[j]
        if end and day > end:
            break
        closed_here = trade.get("status") == "closed" and day == trade.get("exit_date")
        mark = float(trade["exit"]) if closed_here else float(bars[j][4])
        pct = side * (mark / prev - 1) * 100
        if closed_here:
            pct -= cost
        out[day] = round(pct, 2)
        prev = mark
        if closed_here:
            break
    return out


def _commodity_bars() -> dict[str, list]:
    seg = SEGMENTS["commodity"]
    return _fetch_many([c["yahoo"] for c in seg["instruments"].values()], "10y")


def commodity_history(sessions: int = 260) -> dict[str, Any]:
    """Day-by-day Gold and Natural gas percent, plus the rule trades for the history table."""
    seg = SEGMENTS["commodity"]
    data = _commodity_bars()
    bt = backtest("commodity")
    trades = [t for t in bt.get("all_trades") or [] if t.get("symbol") in seg["instruments"]]
    by_sym = {name: data.get(cfg["yahoo"]) or [] for name, cfg in seg["instruments"].items()}
    marks = {id(t): trade_day_pcts(t, by_sym.get(t["symbol"]) or [], seg["cost_pct"]) for t in trades}
    closes: dict[str, dict[str, float]] = {}
    pcts: dict[str, dict[str, float | None]] = {}
    for name, bars in by_sym.items():
        closes[name] = {str(b[0]): b[4] for b in bars}
        pcts[name] = {}
        for i, b in enumerate(bars):
            pcts[name][str(b[0])] = None if i == 0 else _day_pct(bars[i - 1][4], b[4])
    dates = sorted({d for series in closes.values() for d in series})
    days = []
    for day in dates[-sessions:]:
        held = []
        for t in trades:
            mark = marks[id(t)].get(day)
            if mark is None:
                continue
            held.append({"symbol": t["symbol"], "side": t["side"], "signal_date": t["signal_date"],
                         "day_pct": mark,
                         "state": "entry" if day == t["signal_date"] else (
                             "exit" if t.get("exit_date") == day else "held")})
        row = {"date": day, "trades": held}
        for name, key in (("GOLD", "gold"), ("NATURALGAS", "ng")):
            px = closes.get(name, {}).get(day)
            row[f"{key}_close"] = round(px, 2) if px is not None else None
            row[f"{key}_pct"] = pcts.get(name, {}).get(day)
            mine = [h for h in held if h["symbol"] == name]
            row[f"{key}_trade_pct"] = round(sum(h["day_pct"] for h in mine), 2) if mine else None
        days.append(row)
    days.reverse()
    cutoff = days[-1]["date"] if days else ""
    shown = []
    for t in sorted(trades, key=lambda x: x["signal_date"], reverse=True):
        if t.get("status") == "open" or t["signal_date"] >= cutoff or (t.get("exit_date") or "") >= cutoff:
            shown.append({k: t.get(k) for k in (
                "symbol", "side", "signal_date", "entry", "stop", "stop_pct", "status", "exit_date",
                "exit", "reason", "days", "ret_pct", "now", "exit_rule")})
    return {
        "ok": True, "segment": "commodity", "sessions": len(days),
        "period": f"{days[-1]['date']} to {days[0]['date']}" if days else "",
        "days": days, "trades": shown,
        "costs": f"{seg['cost_pct']}% round trip is deducted on the exit day",
        "note": ("Gold % and Natural gas % are that day's close-to-close change on the COMEX / NYMEX daily bar. "
                 "Trade day % is the open position's change that day. Prices are the US futures, not MCX."),
    }


def commodity_chart(symbol: str, day: str | None = None, signal: str | None = None,
                    sessions: int = 260) -> dict[str, Any]:
    """Daily candles for Gold or Natural gas, with the rule trades drawn on them."""
    name = symbol.upper().replace(" ", "")
    if name in ("NG", "NATGAS", "NATURAL GAS"):
        name = "NATURALGAS"
    cfg = SEGMENTS["commodity"]["instruments"].get(name)
    if not cfg:
        return {"ok": False, "error": f"Unknown commodity {symbol}"}
    bars = fetch_daily(cfg["yahoo"], "10y")
    if not bars:
        return {"ok": False, "error": f"No daily bars for {name}"}
    ind = _indicators(bars, cfg)
    bt = backtest("commodity")
    trades = [t for t in bt.get("all_trades") or [] if t.get("symbol") == name]
    dates = [str(b[0]) for b in bars]
    end = len(bars) - 1
    if day:
        if day not in dates:
            return {"ok": False, "error": f"No {name} bar for {day}", "days": dates[-90:][::-1]}
        end = dates.index(day)
    start = max(0, end - sessions + 1)
    focus = None
    if signal:
        hit = next((t for t in trades if t["signal_date"] == signal), None)
        if hit:
            focus = hit
            i = dates.index(signal) if signal in dates else start
            last = dates.index(hit["exit_date"]) if hit.get("exit_date") in dates else end
            start = max(0, i - 40)
            end = min(len(bars) - 1, max(last + 8, i + 12))
    window = bars[start:end + 1]
    candles = [{"time": str(b[0]), "open": round(b[1], 2), "high": round(b[2], 2),
                "low": round(b[3], 2), "close": round(b[4], 2)} for b in window]
    def line(series: list) -> list[dict[str, Any]]:
        out = []
        for k, b in enumerate(window):
            val = series[start + k]
            if val is not None:
                out.append({"time": str(b[0]), "value": round(val, 2)})
        return out
    shown = []
    first, last = str(window[0][0]), str(window[-1][0])
    for t in trades:
        exit_day = t.get("exit_date") or last
        if t["signal_date"] > last or exit_day < first:
            continue
        shown.append({k: t.get(k) for k in (
            "symbol", "side", "signal_date", "entry", "stop", "status", "exit_date", "exit",
            "reason", "days", "ret_pct")})
    return {
        "ok": True, "symbol": name, "label": "Gold" if name == "GOLD" else "Natural gas",
        "date": last, "days": dates[-90:][::-1], "candles": candles,
        "trend_ma": line(ind["trend"]), "exit_ma": line(ind["exit"]),
        "trades": shown, "focus": focus["signal_date"] if focus else None,
        "source": f"Yahoo daily {cfg['yahoo']}",
        "proxy": cfg.get("proxy"),
    }


def paper_trades(go_live: str, since: str) -> dict[str, Any]:
    """Backtest trades since `since` for both segments, marked as paper from the go-live date."""
    out = []
    for seg in SEGMENTS:
        bt = backtest(seg, force=True)
        for t in bt["all_trades"]:
            if t["signal_date"] < since:
                continue
            out.append({**t, "segment": seg, "source": "paper" if t["signal_date"] >= go_live else "replay",
                        "key": f"{seg}|{t['symbol']}|{t['signal_date']}|{t['side']}"})
    out.sort(key=lambda t: t["signal_date"], reverse=True)
    return {"trades": out, "stats": {seg: _stats([t for t in out if t["segment"] == seg]) for seg in SEGMENTS}}


if __name__ == "__main__":
    import sys
    seg = sys.argv[1] if len(sys.argv) > 1 else "equity"
    bt = backtest(seg)
    s = bt["summary"]
    print(bt["period"], {k: v for k, v in s.items() if k != "years"})
    for y in s["years"]:
        print(y)
    print(json.dumps(scan(seg), default=str)[:1500])
