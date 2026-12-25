"""Swing strategies 09-15 of the master prompt plus simple baselines, as deterministic rules on a Panel
(builder.swing_backtest). A strategy is fn(P, i, params) -> structural stop price or None, evaluated at the
close of day i (entry next open). Parameter sets are fixed here before any result was seen; Phase 5 may only
pick among them on the validation period, never invent new ones from test results.

All strategies are long only: cash-equity shorts cannot be carried overnight."""

from __future__ import annotations

VERSION = "swing-strategies-v1 2026-12-25"

CATALYST_TAGS = {"results", "order", "deal", "regulatory", "capital", "buyback"}
MAIN_EXITS = ("target_2R", "target_3R", "trail_3ATR", "time_10", "time_20", "rule")


def _fresh_cross(P, i, level_now, level_prev) -> bool:
    return level_now is not None and level_prev is not None and P.c[i] > level_now and P.c[i - 1] <= level_prev


def s09(P, i, p):
    """Relative strength + sector momentum. 'relative': cross-sectional rank of 60-day return minus NIFTY's
    (the same order as a rank of raw returns, since every stock subtracts the same NIFTY return that day);
    'absolute': the stock's own 60-day return above min_ret %, whatever other stocks did."""
    if p["measure"] == "relative":
        rk = P.rank["rs60"]
        if rk[i] is None or rk[i - 1] is None or rk[i] < p["min_rank"]:
            return None
        was_in = rk[i - 1] >= p["min_rank"]
    else:
        r, r1 = P.ret[60][i], P.ret[60][i - 1]
        if r is None or r1 is None or r < p["min_ret"]:
            return None
        was_in = r1 >= p["min_ret"]
    if not (P.c[i] > P.ema[50][i] > P.ema[200][i]):
        return None
    if P.srs[60][i] is None or P.srs[60][i] <= 0:
        return None
    if p["breakout"]:
        if not _fresh_cross(P, i, P.hh[20][i], P.hh[20][i - 1]):
            return None
    elif was_in:
        return None                                   # trigger: crosses into the top group
    if p["volume"] and (P.vavg50[i] is None or P.v[i] < 1.5 * P.vavg50[i]):
        return None
    return P.ll[10][i]


def s10(P, i, p):
    """20/50 EMA trend pullback with a reversal day."""
    e20, e50, a = P.ema[20][i], P.ema[50][i], P.atr[i]
    if not (P.c[i] > P.ema[200][i] and e20 > e50):
        return None
    lows = P.l[i - 2: i + 1]
    if min(lows) > e20 + 0.25 * a or min(lows) < e50 - a:
        return None
    if not (P.c[i] > P.o[i] and P.c[i] > e20):
        return None
    if p["confirm"] == "prior_high" and P.c[i] <= P.h[i - 1]:
        return None
    if p["vol_contract"] and (P.vavg20[i] is None or sum(P.v[i - 3: i]) / 3 >= P.vavg20[i]):
        return None
    if p["sector"] and (P.srs[20][i] is None or P.srs[20][i] <= 0):
        return None
    return min(P.l[i - 4: i + 1]) - 0.1 * a


def s11(P, i, p):
    """Daily N-day breakout with volume."""
    n = p["n"]
    if not _fresh_cross(P, i, P.hh[n][i], P.hh[n][i - 1]):
        return None
    if P.vavg50[i] is None or P.v[i] < p["vol"] * P.vavg50[i]:
        return None
    rng = P.h[i] - P.l[i]
    if p["strong_close"] and (rng <= 0 or (P.c[i] - P.l[i]) / rng < 0.75):
        return None
    if p["room"] and P.hh[250][i] is not None and P.hh[250][i] > P.c[i] and (P.hh[250][i] - P.c[i]) < 2 * P.atr[i]:
        return None
    return P.l[i] - 0.25 * P.atr[i]


def s12(P, i, p):
    """Breakout, then a retest of the broken level that holds, then a continuation day."""
    a = P.atr[i]
    for k in range(i - 2, i - 11, -1):
        if k < 1 or P.hh[20][k] is None:
            continue
        if P.c[k] > P.hh[20][k] and P.c[k - 1] <= (P.hh[20][k - 1] or float("inf")):
            H = P.hh[20][k]
            after = range(k + 1, i + 1)
            if any(P.c[j] < H - 0.5 * a for j in after):
                return None                           # failed breakout: invalidated
            if min(P.l[j] for j in after) > H + p["zone"] * a:
                return None                           # no retest yet
            if P.l[i] < H - 0.5 * a or not (P.c[i] > P.o[i] and P.c[i] > P.c[i - 1] and P.c[i] > H):
                return None
            if p["vol_contract"] and sum(P.v[j] for j in range(k + 1, i)) / max(1, i - k - 1) >= P.v[k]:
                return None
            return min(P.l[j] for j in after) - 0.25 * a
    return None


def s13(P, i, p):
    """Trend continuation after a tight consolidation."""
    if i < 11 or P.ret[60][i - 10] is None or P.ret[60][i - 10] < p["trend"]:
        return None
    if not (P.c[i] > P.ema[50][i] > P.ema[200][i]):
        return None
    box_h, box_l = max(P.h[i - 10: i]), min(P.l[i - 10: i])
    if P.atr[i - 1] is None or box_h - box_l > p["tight"] * P.atr[i - 1]:
        return None
    if P.c[i] <= box_h:
        return None
    if P.vavg20[i] is None or P.v[i] < p["vol"] * P.vavg20[i]:
        return None
    if P.rs[60][i] is None or P.rs[60][i] <= 0:
        return None
    if p["sector"] and (P.srs[20][i] is None or P.srs[20][i] <= 0):
        return None
    if p["tr_exp"] and P.tr[i] < 1.2 * P.atr[i - 1]:
        return None
    return box_l - 0.1 * P.atr[i]


def s14(P, i, p):
    """Support reversal / mean reversion: oversold into support, then a reversal day."""
    a = P.atr[i]
    osc = P.rsi2[i - 1] if p["osc"] == "rsi2" else P.rsi14[i - 1]
    if osc is None or osc >= p.get("osc_max", 10 if p["osc"] == "rsi2" else 30):
        return None
    rng = P.h[i] - P.l[i]
    if not (P.c[i] > P.o[i] and P.c[i] > P.c[i - 1] and rng > 0 and (P.c[i] - P.l[i]) / rng >= 0.6):
        return None
    low = min(P.l[i - 3: i + 1])
    if P.ema[20][i] - low < p.get("stretch", 1.5) * a:
        return None                                   # not stretched from the average
    if p["support"] and not any(abs(low - s) <= p.get("support_tol", 1.0) * a for s in P.pivot_lows(i)):
        return None
    if p["trend"] and P.c[i] <= P.ema[200][i]:
        return None
    if p["market"] and not P.market_ok[i]:
        return None
    return low - 0.25 * a


def s15(P, i, p):
    """Catalyst + technical confirmation. Catalyst = results or a tagged NSE announcement moving day i."""
    has_cat = bool(P.cat[i] & CATALYST_TAGS)
    gap = (P.o[i] / P.c[i - 1] - 1) * 100
    tech = (gap >= p.get("gap_min", 2.0) and P.vavg50[i] is not None
            and P.v[i] >= p.get("vol_mult", 2.0) * P.vavg50[i] and P.c[i] > P.o[i])
    if p.get("sector") and (P.srs[20][i] is None or P.srs[20][i] <= 0):
        return None
    v = p["variant"]
    if v == "technical" and not tech:
        return None
    if v == "catalyst" and not has_cat:
        return None
    if v in ("catalyst_technical", "catalyst_technical_sector") and not (has_cat and tech):
        return None
    if v == "catalyst_technical_sector" and (P.srs[20][i] is None or P.srs[20][i] <= 0):
        return None
    return P.l[i] - 0.25 * P.atr[i]


# ---- baselines (what a complex rule must beat)

def b_sma(P, i, p):
    if P.sma[50][i - 1] is None or not (P.c[i] > P.sma[50][i] and P.c[i - 1] <= P.sma[50][i - 1]
                                        and P.c[i] > P.sma[200][i]):
        return None
    return P.c[i] - 2.5 * P.atr[i]


def b_breakout(P, i, p):
    if not _fresh_cross(P, i, P.hh[20][i], P.hh[20][i - 1]):
        return None
    return P.ll[10][i]


def b_rs_monthly(P, i, p):
    if P.d[i].month == P.d[i - 1].month:
        return None
    r = P.rank["ret120"][i]
    if r is None or r < 90:
        return None
    return P.c[i] - 3.0 * P.atr[i]


def b_dip(P, i, p):
    if P.rsi2[i] is None or P.rsi2[i] >= 5 or P.c[i] <= P.sma[200][i] or not P.market_ok[i]:
        return None
    return P.c[i] - 5.0 * P.atr[i]


def b_random(P, i, p):
    import zlib

    h = zlib.crc32(("%s|%s|%d" % (P.sym, P.d[i].isoformat(), p["seed"])).encode())
    return P.c[i] - 2.0 * P.atr[i] if h % 1000 < 20 else None


# ---- rule exits: evaluated at the close of day j, exit at the next open

def x_below_ema50(P, j, p):
    return P.c[j] < P.ema[50][j]


def x_below_ll10(P, j, p):
    return P.ll[10][j] is not None and P.c[j] < P.ll[10][j]


def x_above_ema20(P, j, p):
    return P.c[j] > P.ema[20][j]


def x_below_sma50(P, j, p):
    return P.c[j] < P.sma[50][j]


def x_above_sma10(P, j, p):
    return P.c[j] > P.sma[10][j]


def _ps(*dicts):
    return list(dicts)


STRATEGIES = {
    "09_rs_sector": {
        "name": "Relative strength + sector momentum", "kind": "strategy", "fn": s09, "exit_rule": x_below_ema50,
        "rule_desc": "close below EMA 50",
        "params": _ps({"measure": "relative", "min_rank": 80, "breakout": True, "volume": True},
                      {"measure": "relative", "min_rank": 80, "breakout": True, "volume": False},
                      {"measure": "absolute", "min_ret": 10, "breakout": True, "volume": True},
                      {"measure": "relative", "min_rank": 90, "breakout": False, "volume": False}),
        "exits": MAIN_EXITS},
    "10_ema_pullback": {
        "name": "20/50 EMA trend pullback", "kind": "strategy", "fn": s10, "exit_rule": x_below_ema50,
        "rule_desc": "close below EMA 50",
        "params": _ps({"confirm": "prior_high", "vol_contract": True, "sector": False},
                      {"confirm": "prior_high", "vol_contract": False, "sector": False},
                      {"confirm": "green", "vol_contract": True, "sector": False},
                      {"confirm": "prior_high", "vol_contract": True, "sector": True}),
        "exits": MAIN_EXITS},
    "11_breakout_volume": {
        "name": "Daily breakout + volume", "kind": "strategy", "fn": s11, "exit_rule": x_below_ll10,
        "rule_desc": "close below the prior 10-day low",
        "params": _ps({"n": 20, "vol": 1.5, "strong_close": True, "room": False},
                      {"n": 10, "vol": 1.5, "strong_close": True, "room": False},
                      {"n": 50, "vol": 1.5, "strong_close": True, "room": False},
                      {"n": 20, "vol": 1.5, "strong_close": True, "room": True}),
        "exits": MAIN_EXITS},
    "12_breakout_retest": {
        "name": "Breakout + retest", "kind": "strategy", "fn": s12, "exit_rule": x_below_ll10,
        "rule_desc": "close below the prior 10-day low",
        "params": _ps({"zone": 0.5, "vol_contract": True}, {"zone": 0.5, "vol_contract": False},
                      {"zone": 1.0, "vol_contract": True}),
        "exits": MAIN_EXITS},
    "13_continuation": {
        "name": "Trend continuation after consolidation", "kind": "strategy", "fn": s13, "exit_rule": x_below_ll10,
        "rule_desc": "close below the prior 10-day low",
        "params": _ps({"trend": 10, "tight": 2.5, "vol": 1.5, "sector": False, "tr_exp": False},
                      {"trend": 10, "tight": 3.5, "vol": 1.5, "sector": False, "tr_exp": False},
                      {"trend": 10, "tight": 2.5, "vol": 1.5, "sector": True, "tr_exp": True},
                      {"trend": 20, "tight": 3.0, "vol": 1.2, "sector": False, "tr_exp": False}),
        "exits": MAIN_EXITS},
    "14_support_reversal": {
        "name": "Support reversal / mean reversion", "kind": "strategy", "fn": s14, "exit_rule": x_above_ema20,
        "rule_desc": "close above EMA 20 (back to the mean)",
        "params": _ps({"osc": "rsi2", "support": True, "trend": True, "market": False},
                      {"osc": "rsi2", "support": True, "trend": True, "market": True},
                      {"osc": "rsi14", "support": True, "trend": False, "market": False},
                      {"osc": "rsi2", "support": False, "trend": True, "market": False}),
        "exits": MAIN_EXITS},
    "15_catalyst": {
        "name": "News / earnings catalyst + technical confirmation", "kind": "strategy", "fn": s15,
        "exit_rule": x_below_ll10, "rule_desc": "close below the prior 10-day low",
        "params": _ps({"variant": "technical"}, {"variant": "catalyst"}, {"variant": "catalyst_technical"},
                      {"variant": "catalyst_technical_sector"}),
        "exits": MAIN_EXITS,
        "data_note": "NSE results history starts in 2021 and announcements in 2022; no earnings-surprise data. "
                     "Catalyst variants cannot be tested on the train period: insufficiently validated."},
    "base_sma_trend": {
        "name": "Baseline: close crosses above SMA 50 (above SMA 200)", "kind": "baseline", "fn": b_sma,
        "exit_rule": x_below_sma50, "rule_desc": "close below SMA 50", "params": _ps({}),
        "exits": ("rule_long",)},
    "base_breakout20": {
        "name": "Baseline: 20-day breakout, exit at the 10-day low", "kind": "baseline", "fn": b_breakout,
        "exit_rule": x_below_ll10, "rule_desc": "close below the prior 10-day low", "params": _ps({}),
        "exits": ("rule_long",)},
    "base_rs_monthly": {
        "name": "Baseline: top 10 % by 120-day return, bought each month, held a month", "kind": "baseline",
        "fn": b_rs_monthly, "params": _ps({}), "exits": ("time_21",)},
    "base_dip_buy": {
        "name": "Baseline: existing dip-buy v2 rules (RSI-2 < 5, above SMA 200, NIFTY filter, 5 ATR stop)",
        "kind": "baseline", "fn": b_dip, "exit_rule": x_above_sma10, "rule_desc": "close above SMA 10 or 15 days",
        "params": _ps({}), "exits": ("rule_15",), "max_atr": 5.5},
    "base_random": {
        "name": "Baseline: random entries (2 % of days, 2 ATR stop)", "kind": "baseline", "fn": b_random,
        "params": _ps({"seed": 1}, {"seed": 2}), "exits": ("target_2R", "target_3R", "trail_3ATR", "time_10", "time_20")},
}

# Train-period screen for Phase 5 (pre-registered). Passing it is NOT validation: the out-of-sample periods
# decide, and the master prompt's promotion gates (profit factor 1.3 out of sample, 100+ trades, ...) apply there.
GATES = {"min_trades": 100, "min_expectancy_r": 0.0, "min_profit_factor": 1.2, "min_expectancy_r_2x_slip": 0.0,
         "min_positive_year_share": 0.6, "max_top_stock_share": 25.0, "beat_random_same_exit": True,
         "rule_exits_vs": "best random result of any exit"}


def configs():
    for sid, st in STRATEGIES.items():
        for pi, params in enumerate(st["params"]):
            for ex in st["exits"]:
                if ex in ("rule", "rule_long", "rule_15") and not st.get("exit_rule"):
                    continue
                yield sid, pi, params, ex


def apply_gates(rows: list[dict]) -> None:
    """Adds 'screen' (pass / fail reasons / insufficient) to each strategy row, in place."""
    rand = {}
    for r in rows:
        if r["strategy"] == "base_random" and r.get("n"):
            rand.setdefault(r["exit"], []).append(r["expectancy_r"])
    rand = {k: sum(v) / len(v) for k, v in rand.items()}
    best_rand = max(rand.values()) if rand else None   # rule exits have no random twin: compare with the best
    g = GATES
    for r in rows:
        if r["kind"] != "strategy":
            r["screen"] = "baseline"
            continue
        n = r.get("n", 0)
        if n < g["min_trades"]:
            r["screen"] = "insufficient trades (%d)" % n
            continue
        why = []
        if r["expectancy_r"] <= g["min_expectancy_r"]:
            why.append("net expectancy <= 0")
        if (r.get("profit_factor_r") or 0) < g["min_profit_factor"]:
            why.append("profit factor < %.1f" % g["min_profit_factor"])
        if r["expectancy_r_2x_slip"] <= g["min_expectancy_r_2x_slip"]:
            why.append("loses at 2x slippage")
        if r.get("years") and r["positive_years"] / r["years"] < g["min_positive_year_share"]:
            why.append("positive in %d of %d years" % (r["positive_years"], r["years"]))
        if r.get("top_stock_share") is not None and r["top_stock_share"] > g["max_top_stock_share"]:
            why.append("%.0f %% of profit from %s" % (r["top_stock_share"], r["top_stock"]))
        base = rand.get(r["exit"], best_rand)
        r["random_same_exit_r"] = round(base, 3) if base is not None else None
        if g["beat_random_same_exit"] and base is not None and r["expectancy_r"] <= base:
            why.append("no better than random entries with the same exit")
        r["screen"] = "shortlist" if not why else "fail: " + "; ".join(why)


def describe() -> dict:
    return {sid: {"name": st["name"], "kind": st["kind"], "doc": (st["fn"].__doc__ or "").strip(),
                  "rule_exit": st.get("rule_desc"), "params": st["params"], "exits": list(st["exits"]),
                  "data_note": st.get("data_note")} for sid, st in STRATEGIES.items()}
