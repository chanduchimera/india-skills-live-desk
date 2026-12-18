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
        "instruments": {s: {"yahoo": s + ".NS", "long": True, "short": False, "trend_ma": 200, "rsi": 5,
                            "exit_ma": 10, "max_days": 15, "stop_atr": 3.0} for s in NIFTY50},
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


def simulate(bars: list[tuple], cfg: dict[str, Any], cost: float, mkt_up: dict | None = None) -> list[dict[str, Any]]:
    """Every trade the rules took on these bars; the last one may still be open."""
    ind = _indicators(bars, cfg)
    o = [b[1] for b in bars]
    h = [b[2] for b in bars]
    l = [b[3] for b in bars]
    c = [b[4] for b in bars]
    trades: list[dict[str, Any]] = []
    i = 0
    while i < len(c):
        side = _signal_side(i, c, ind, cfg, True if mkt_up is None else mkt_up.get(bars[i][0], False))
        if not side:
            i += 1
            continue
        entry = c[i]
        stop = entry - side * cfg["stop_atr"] * ind["atr"][i]
        t = {"side": "BUY" if side == 1 else "SELL", "signal_date": str(bars[i][0]), "entry": round(entry, 2),
             "stop": round(stop, 2), "stop_pct": round(abs(entry - stop) / entry * 100, 2), "status": "open",
             "exit_rule": f"close {'above' if side == 1 else 'below'} {cfg['exit_ma']}-day average or day {cfg['max_days']}"}
        j = i + 1
        while j < len(c):
            if (side == 1 and l[j] <= stop) or (side == -1 and h[j] >= stop):
                x, why = (min(o[j], stop) if side == 1 else max(o[j], stop)), "stop"
            elif (side == 1 and c[j] > ind["exit"][j]) or (side == -1 and c[j] < ind["exit"][j]):
                x, why = c[j], "exit average"
            elif j - i >= cfg["max_days"]:
                x, why = c[j], "time"
            else:
                j += 1
                continue
            t.update(status="closed", exit_date=str(bars[j][0]), exit=round(x, 2), reason=why, days=j - i,
                     ret_pct=round(side * (x / entry - 1) * 100 - cost, 2))
            break
        if t["status"] == "open":
            last = c[-1]
            t.update(days=len(c) - 1 - i, now=round(last, 2), ret_pct=round(side * (last / entry - 1) * 100 - cost, 2),
                     exit_avg=round(ind["exit"][-1], 2) if ind["exit"][-1] else None)
            trades.append(t)
            break
        trades.append(t)
        i = j + 1
    return trades


def _market_up(symbol: str | None, rng: str) -> dict | None:
    if not symbol:
        return None
    bars = fetch_daily(symbol, rng)
    c = [b[4] for b in bars]
    out = {}
    s = 0.0
    for i, x in enumerate(c):
        s += x
        if i >= 200:
            s -= c[i - 200]
        if i >= 199:
            out[bars[i][0]] = x > s / 200
    return out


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
    mkt = _market_up(seg["market_filter"], "10y")
    data = _fetch_many([c["yahoo"] for c in seg["instruments"].values()], "10y")
    trades: list[dict[str, Any]] = []
    per: list[dict[str, Any]] = []
    for name, cfg in seg["instruments"].items():
        bars = data.get(cfg["yahoo"])
        if not bars:
            continue
        tr = [{**t, "symbol": name} for t in simulate(bars, cfg, seg["cost_pct"], mkt)]
        trades += tr
        st = _stats(tr)
        per.append({"symbol": name, **{k: st.get(k) for k in ("trades", "win_rate", "avg_pct", "profit_factor")}})
    closed = [t for t in trades if t["status"] == "closed"]
    out = {
        "ok": True, "segment": segment, "label": seg["label"],
        "period": f"{min(t['signal_date'] for t in trades)} to {max(t['signal_date'] for t in trades)}" if trades else "",
        "summary": _stats(trades),
        "by_instrument": sorted(per, key=lambda x: -(x["trades"] or 0)),
        "trades": sorted(closed, key=lambda t: t["signal_date"], reverse=True)[:300],
        "all_trades": trades,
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
    mkt = _market_up(seg["market_filter"], "2y")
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
    rows, signals, open_pos = [], [], []
    for name, cfg in seg["instruments"].items():
        bars = data.get(cfg["yahoo"])
        if not bars or len(bars) < cfg["trend_ma"] + 5:
            rows.append({"symbol": name, "error": "no data"})
            continue
        if name in live and live[name] and bars[-1][0] == now.date():
            d, o, h, l, _c = bars[-1]
            px = live[name]
            bars = bars[:-1] + [(d, o, max(h, px), min(l, px), px)]
        mk = None
        if mkt is not None:
            mk = dict(mkt)
            mk[bars[-1][0]] = market_ok
        trades = simulate(bars, cfg, seg["cost_pct"], mk)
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
                       + (["Nifty is above its 200-day average (market filter on)"] if seg["market_filter"] else []),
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
        "market_filter": None if not seg["market_filter"] else {"symbol": "Nifty 50", "above_200dma": market_ok},
        "signals": signals, "open": open_pos, "rows": rows, "when": when, "how": seg["how"],
        "price_source": "Groww live + Yahoo daily" if live else "Yahoo daily",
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
