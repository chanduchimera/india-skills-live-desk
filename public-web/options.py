"""Option leg for an index call: contract, strike by delta, premium entry / SL / target.

Contracts (exact expiry dates, lot sizes, instrument keys) come from Upstox's
public instrument files, no login needed. Premiums come from the user's
broker when connected (implied volatility backed out of the live price),
otherwise from Black-Scholes with India VIX as the volatility estimate.
"""

from __future__ import annotations

import gzip
import json
import math
import time as _time
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Callable

from index_signals import IST, INDICES, fetch_bars

INSTRUMENT_URLS = {
    "NSE": "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz",
    "BSE": "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz",
}
KITE_EXCHANGE = {"NSE": "NFO", "BSE": "BFO"}
RATE = 0.065
TARGET_DELTA = 0.55
DELTA_BAND = (0.50, 0.65)
STRIKES_EACH_SIDE = 3
# median minutes to target / to stop in the 55-session backtest: decay applied to those prices
TARGET_HOLD_MIN = 45
STOP_HOLD_MIN = 15
CHASE_LIMIT_R = 0.25
MIN_PREMIUM_RR = 2.5
IV_FROM_VIX = {"NIFTY": 1.0, "SENSEX": 1.0, "BANKNIFTY": 1.2}

_INSTR: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_INSTR_TTL = 6 * 3600

LtpFetcher = Callable[[list[dict[str, Any]]], dict[str, float]]


# ---------------------------------------------------------------- contracts

def _contracts(exchange: str) -> list[dict[str, Any]]:
    hit = _INSTR.get(exchange)
    if hit and _time.time() - hit[0] < _INSTR_TTL:
        return hit[1]
    req = urllib.request.Request(INSTRUMENT_URLS[exchange], headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(gzip.decompress(r.read()))
    keep = []
    for d in data:
        if d.get("instrument_type") not in ("CE", "PE") or d.get("underlying_symbol") not in INDICES:
            continue
        keep.append({
            "index": d["underlying_symbol"],
            "type": d["instrument_type"],
            "strike": float(d["strike_price"]),
            "expiry": datetime.fromtimestamp(d["expiry"] / 1000, IST),
            "weekly": bool(d.get("weekly")),
            "lot": int(d.get("lot_size") or d.get("minimum_lot") or 1),
            "key": d["instrument_key"],
            "symbol": d.get("trading_symbol"),
            "exchange": exchange,
        })
    _INSTR[exchange] = (_time.time(), keep)
    return keep


def kite_symbol(c: dict[str, Any]) -> str:
    """NFO:NIFTY26D2226000CE (weekly) or NFO:NIFTY26DEC26000CE (monthly)."""
    e = c["expiry"]
    yy = e.strftime("%y")
    strike = int(c["strike"]) if c["strike"].is_integer() else c["strike"]
    if c["weekly"]:
        m = {10: "O", 11: "N", 12: "D"}.get(e.month, str(e.month))
        body = f"{c['index']}{yy}{m}{e.day:02d}{strike}{c['type']}"
    else:
        body = f"{c['index']}{yy}{e.strftime('%b').upper()}{strike}{c['type']}"
    return f"{KITE_EXCHANGE[c['exchange']]}:{body}"


# ---------------------------------------------------------------- pricing

def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs(S: float, K: float, T: float, vol: float, typ: str) -> tuple[float, float]:
    """Black-Scholes price and delta. T in years."""
    if T <= 0 or vol <= 0:
        intrinsic = max(0.0, S - K) if typ == "CE" else max(0.0, K - S)
        return intrinsic, (1.0 if typ == "CE" and S > K else (-1.0 if typ == "PE" and S < K else 0.0))
    sq = vol * math.sqrt(T)
    d1 = (math.log(S / K) + (RATE + vol * vol / 2) * T) / sq
    d2 = d1 - sq
    disc = math.exp(-RATE * T)
    if typ == "CE":
        return S * _ncdf(d1) - K * disc * _ncdf(d2), _ncdf(d1)
    return K * disc * _ncdf(-d2) - S * _ncdf(-d1), _ncdf(d1) - 1


def implied_vol(price: float, S: float, K: float, T: float, typ: str) -> float | None:
    lo, hi = 0.01, 3.0
    if T <= 0 or price <= bs(S, K, T, lo, typ)[0]:
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if bs(S, K, T, mid, typ)[0] > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def _years(until: datetime, now: datetime) -> float:
    return max((until - now).total_seconds(), 0) / (365 * 86400)


def _tick(x: float) -> float:
    return round(round(x / 0.05) * 0.05, 2)


def india_vix() -> float | None:
    try:
        bars = fetch_bars("^INDIAVIX")
        return bars[-1].c if bars else None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- plan

def plan(call: dict[str, Any], now: datetime, ltp_fetch: LtpFetcher | None = None,
         vix: float | None = None) -> dict[str, Any]:
    name = call["index"]
    cfg = INDICES[name]
    typ = call["option_type"]
    S = float(call["entry"])
    out: dict[str, Any] = {"ok": False}
    try:
        all_c = [c for c in _contracts(cfg["exchange"]) if c["index"] == name and c["type"] == typ]
    except Exception as e:  # noqa: BLE001
        out["error"] = f"Option contract list unavailable: {e}"
        return out
    expiries = sorted({c["expiry"] for c in all_c if c["expiry"] > now})
    # strong calls only: skip same-day expiry, premiums decay too fast for a 1:3 index move
    usable = [e for e in expiries if e.date() > now.date()]
    if not usable:
        out["error"] = "No upcoming expiry found"
        return out
    expiry = usable[0]
    skipped_0dte = bool(expiries) and expiries[0].date() == now.date()
    chain = sorted((c for c in all_c if c["expiry"] == expiry), key=lambda c: c["strike"])
    if not chain:
        out["error"] = "Empty option chain"
        return out
    atm = min(chain, key=lambda c: abs(c["strike"] - S))
    i = chain.index(atm)
    cands = chain[max(0, i - STRIKES_EACH_SIDE): i + STRIKES_EACH_SIDE + 1]
    T = _years(expiry, now)

    live: dict[str, float] = {}
    source = "estimate"
    if ltp_fetch:
        try:
            live = ltp_fetch(cands) or {}
            if live:
                source = "live"
        except Exception as e:  # noqa: BLE001
            out["live_error"] = str(e)[:160]

    vix = vix if vix is not None else india_vix()
    base_iv = (vix or 14.0) / 100 * IV_FROM_VIX.get(name, 1.0)

    rows = []
    for c in cands:
        ltp = live.get(c["key"])
        iv = implied_vol(ltp, S, c["strike"], T, typ) if ltp else None
        iv = iv or base_iv
        price, delta = bs(S, c["strike"], T, iv, typ)
        rows.append({**c, "iv": iv, "model_price": price, "ltp": ltp,
                     "price": ltp if ltp else price, "delta": abs(delta)})

    in_band = [r for r in rows if DELTA_BAND[0] <= r["delta"] <= DELTA_BAND[1]]
    pick = min(in_band or rows, key=lambda r: abs(r["delta"] - TARGET_DELTA))

    K, iv = pick["strike"], pick["iv"]
    p_entry = pick["price"]
    p_sl = bs(float(call["stop_loss"]), K, _years(expiry, now + timedelta(minutes=STOP_HOLD_MIN)), iv, typ)[0]
    p_tg = bs(float(call["target"]), K, _years(expiry, now + timedelta(minutes=TARGET_HOLD_MIN)), iv, typ)[0]
    if source == "live":
        # keep the live price as the anchor; shift model prices by the same mispricing
        diff = p_entry - pick["model_price"]
        p_sl, p_tg = p_sl + diff, p_tg + diff
    p_sl = max(p_sl, 0.05)
    risk = p_entry - p_sl
    reward = p_tg - p_entry
    lot = pick["lot"]
    sign = 1 if call["direction"] == "long" else -1

    def at(index_px: float | None) -> float | None:
        if index_px is None:
            return None
        v = bs(float(index_px), K, T, iv, typ)[0]
        return _tick(v + (p_entry - pick["model_price"] if source == "live" else 0))

    moneyness = "ATM" if pick is atm else (
        "ITM" if (typ == "CE" and K < S) or (typ == "PE" and K > S) else "OTM")
    steps = abs(round((K - atm["strike"]) / cfg["step"]))
    out.update({
        "ok": True,
        "source": source,
        "contract": pick["symbol"],
        "kite_symbol": kite_symbol(pick),
        "instrument_key": pick["key"],
        "strike": int(K) if K.is_integer() else K,
        "type": typ,
        "expiry": expiry.strftime("%d-%b-%Y"),
        "expiry_dt": expiry.isoformat(),
        "days_to_expiry": round((expiry - now).total_seconds() / 86400, 1),
        "skipped_same_day_expiry": skipped_0dte,
        "moneyness": f"{steps} step {moneyness}" if steps else "ATM",
        "lot_size": lot,
        "delta": round(pick["delta"], 2),
        "iv_pct": round(iv * 100, 1),
        "vix": round(vix, 2) if vix else None,
        "premium_entry": _tick(p_entry),
        "premium_max_entry": _tick(p_entry + CHASE_LIMIT_R * risk),
        "index_max_entry": round(S + sign * CHASE_LIMIT_R * float(call["risk_points"]), 2),
        "premium_sl": _tick(p_sl),
        "premium_target": _tick(p_tg),
        "premium_sl_points": round(risk, 2),
        "premium_target_points": round(reward, 2),
        "premium_rr": round(reward / risk, 2) if risk > 0 else None,
        "rupees_risk_per_lot": round(risk * lot),
        "rupees_reward_per_lot": round(reward * lot),
        "premium_at_breakeven_trigger": at(call.get("breakeven_trigger")),
        "premium_at_trail_trigger": at(call.get("trail_trigger")),
        "premium_at_trail_stop": at(call.get("trail_stop")),
        "theta_per_hour": round(
            pick["model_price"] - bs(S, K, _years(expiry, now + timedelta(hours=1)), iv, typ)[0], 2),
        "strikes": [{
            "strike": int(r["strike"]) if r["strike"].is_integer() else r["strike"],
            "premium": _tick(r["price"]),
            "delta": round(r["delta"], 2),
            "iv_pct": round(r["iv"] * 100, 1),
            "live": r["ltp"] is not None,
            "picked": r is pick,
        } for r in rows],
    })
    why = [f"Strike {out['strike']} {typ} ({out['moneyness']}): delta {out['delta']} is closest to {TARGET_DELTA} "
           f"in the {DELTA_BAND[0]}-{DELTA_BAND[1]} band, so the premium follows the index closely "
           f"without paying for a deep ITM option."]
    why.append(f"Expiry {out['expiry']} ({out['days_to_expiry']} days)"
               + ("; today's expiry was skipped because same-day premiums lose value too fast for a 1:3 move."
                  if skipped_0dte else "."))
    why.append(f"Premium SL / target priced at the index SL after ~{STOP_HOLD_MIN} min and the index target "
               f"after ~{TARGET_HOLD_MIN} min (median times in the backtest), so time decay is included.")
    why.append("Premiums are " + ("live from your broker." if source == "live" else
               f"estimated with India VIX {vix:.2f}" + (f" x{IV_FROM_VIX[name]}" if IV_FROM_VIX.get(name, 1) != 1 else "")
               + " (connect Kite or Upstox for live option prices)."
               if vix else "estimated with a default 14% volatility (VIX unavailable)."))
    out["why"] = why
    return out
