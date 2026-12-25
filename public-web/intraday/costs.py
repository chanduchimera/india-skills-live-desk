"""Trading costs for one intraday (MIS) NSE equity round trip: Zerodha charges plus a slippage model.
Delivery (CNC) charges for swing trades are at the end (`delivery_charges`, `delivery_round_trip`).

Charges are Zerodha's published list (same formula as india-timemachine/timemachine.py `charges`):
brokerage min(Rs 20, 0.03 %) per executed order, STT 0.025 % on the sell, NSE exchange 0.00297 % of
turnover, SEBI Rs 10 a crore, stamp 0.003 % on the buy, GST 18 % on brokerage + exchange + SEBI.

Slippage is an assumption, not a measurement: orders up to Rs 1 lakh in NIFTY 100 names, filled at
market. It is charged per side in basis points of price, by liquidity tier (median traded value of a
5-minute bar), 1.5x in the first 15 minutes, and 1.5x again on stop exits (fills in a fast move)."""

from __future__ import annotations

import math

CAPITAL = 100_000.0   # rupees per trade (agreed order size)

# (minimum median 5-minute traded value in rupees, slippage per side in bps)
SLIP_TIERS = ((2e7, 2.0), (5e6, 3.0), (0.0, 5.0))
OPEN_MINUTES = 15
OPEN_MULT = 1.5
STOP_MULT = 1.5


def charges(buy_value: float, sell_value: float) -> dict[str, float]:
    """Zerodha intraday NSE round-trip charges in rupees, itemised, with 'total'."""
    turnover = buy_value + sell_value
    brokerage = sum(min(20.0, 0.0003 * v) for v in (buy_value, sell_value) if v > 0)
    stt = 0.00025 * sell_value
    exch = 0.0000297 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_value
    gst = 0.18 * (brokerage + exch + sebi)
    parts = {"brokerage": brokerage, "stt": stt, "exchange": exch, "sebi": sebi, "stamp": stamp, "gst": gst}
    out = {k: round(v, 2) for k, v in parts.items()}
    out["total"] = round(sum(parts.values()), 2)
    return out


def slippage_bps(median_bar_value: float | None, minute: int = 60, stop: bool = False) -> float:
    """Per-side slippage in bps. median_bar_value: median rupee value traded in a 5-minute bar (None =
    unknown, worst tier). minute: minutes since 09:15 when the order fills."""
    v = median_bar_value if median_bar_value is not None else 0.0
    bps = next(b for floor, b in SLIP_TIERS if v >= floor)
    if 0 <= minute < OPEN_MINUTES:
        bps *= OPEN_MULT
    if stop:
        bps *= STOP_MULT
    return bps


def quantity(price: float, capital: float = CAPITAL) -> int:
    """Whole shares that fit in `capital` (MIS, no leverage assumed)."""
    return int(math.floor(capital / price)) if price > 0 else 0


def round_trip(side: str, entry: float, exit_: float, qty: int, entry_slip_bps: float = 0.0,
               exit_slip_bps: float = 0.0) -> dict[str, float]:
    """Rupee P&L of one trade. side 'BUY' (long) or 'SELL' (short). Slippage always moves the fill
    against the trader. -> gross, slippage, charges, net, fill prices."""
    side = side.upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    long = side == "BUY"
    e_fill = entry * (1 + entry_slip_bps / 1e4) if long else entry * (1 - entry_slip_bps / 1e4)
    x_fill = exit_ * (1 - exit_slip_bps / 1e4) if long else exit_ * (1 + exit_slip_bps / 1e4)
    gross = (exit_ - entry) * qty if long else (entry - exit_) * qty
    after_slip = (x_fill - e_fill) * qty if long else (e_fill - x_fill) * qty
    buy_value, sell_value = (e_fill * qty, x_fill * qty) if long else (x_fill * qty, e_fill * qty)
    ch = charges(buy_value, sell_value)["total"]
    return {"gross": round(gross, 2), "slippage": round(gross - after_slip, 2), "charges": ch,
            "net": round(after_slip - ch, 2), "entry_fill": round(e_fill, 4), "exit_fill": round(x_fill, 4)}


# Zerodha equity delivery (CNC), from zerodha.com/charges on 2026-12-25. Keep old versions when rates change so
# earlier backtests stay reproducible.
DELIVERY_RATES = {
    "version": "zerodha-delivery-2026-12-25",
    "brokerage": 0.0,          # per order
    "stt": 0.001,              # buy and sell
    "exchange": 0.0000307,     # NSE transaction charge, both sides
    "sebi": 0.000001,          # Rs 10 a crore, both sides
    "stamp": 0.00015,          # buy side
    "gst": 0.18,               # on brokerage + exchange + SEBI
    "dp_per_sell": 15.34,      # per scrip per sell day, incl. GST
}

# Slippage per side for next-open / stop fills in a swing trade, by the 20-day median daily traded value in
# rupees. An assumption (no historical spread data); the backtests also report 2x and 3x of it.
DAILY_SLIP_TIERS = ((2e9, 3.0), (5e8, 5.0), (0.0, 10.0))


def delivery_charges(buy_value: float, sell_value: float, rates: dict = DELIVERY_RATES) -> dict[str, float]:
    """Zerodha delivery round-trip charges in rupees, itemised, with 'total' and the rate 'version'."""
    turnover = buy_value + sell_value
    brokerage = rates["brokerage"] * sum(1 for v in (buy_value, sell_value) if v > 0)
    exch = rates["exchange"] * turnover
    sebi = rates["sebi"] * turnover
    parts = {"brokerage": brokerage, "stt": rates["stt"] * turnover, "exchange": exch, "sebi": sebi,
             "stamp": rates["stamp"] * buy_value, "gst": rates["gst"] * (brokerage + exch + sebi),
             "dp": rates["dp_per_sell"] if sell_value > 0 else 0.0}
    out: dict = {k: round(v, 2) for k, v in parts.items()}
    out["total"] = round(sum(parts.values()), 2)
    out["version"] = rates["version"]
    return out


def daily_slippage_bps(median_daily_value: float | None, stop: bool = False, mult: float = 1.0) -> float:
    """Per-side swing slippage in bps (None = unknown, worst tier); 1.5x on stop exits; mult for sensitivity."""
    v = median_daily_value if median_daily_value is not None else 0.0
    bps = next(b for floor, b in DAILY_SLIP_TIERS if v >= floor)
    return bps * (STOP_MULT if stop else 1.0) * mult


def delivery_round_trip(entry: float, exit_: float, qty: int, entry_slip_bps: float = 0.0,
                        exit_slip_bps: float = 0.0, rates: dict = DELIVERY_RATES) -> dict[str, float]:
    """Rupee P&L of one long delivery trade (cash equity cannot be held short overnight)."""
    e_fill = entry * (1 + entry_slip_bps / 1e4)
    x_fill = exit_ * (1 - exit_slip_bps / 1e4)
    gross = (exit_ - entry) * qty
    after_slip = (x_fill - e_fill) * qty
    ch = delivery_charges(e_fill * qty, x_fill * qty, rates)["total"]
    return {"gross": round(gross, 2), "slippage": round(gross - after_slip, 2), "charges": ch,
            "net": round(after_slip - ch, 2), "entry_fill": round(e_fill, 4), "exit_fill": round(x_fill, 4)}


def cost_pct(price: float, median_bar_value: float | None = None, capital: float = CAPITAL) -> float:
    """Typical round-trip cost (charges + both slippage sides, no stop) as % of position value: the hurdle a
    setup's average move must clear."""
    q = quantity(price, capital)
    if q == 0:
        return float("inf")
    s = slippage_bps(median_bar_value)
    r = round_trip("BUY", price, price, q, s, s)
    return -r["net"] / (price * q) * 100
