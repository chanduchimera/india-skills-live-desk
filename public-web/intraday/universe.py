"""The research universe: today's NIFTY 100 (NSE list with ISINs) plus the indices used for context.

Survivorship note: history is fetched for today's members only. Stocks that left the index since 2022
are missing, which flatters any 'universe' baseline slightly; results notes must say so."""

from __future__ import annotations

import csv
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIST_FILE = HERE.parent / "data" / "ind_nifty100list.csv"

# short name -> Upstox instrument key (each checked against the v3 candle API)
INDICES = {
    "NIFTY50": "NSE_INDEX|Nifty 50",
    "NIFTY100": "NSE_INDEX|Nifty 100",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "INDIAVIX": "NSE_INDEX|India VIX",
    "NIFTYFIN": "NSE_INDEX|Nifty Fin Service",
    "NIFTYPVTBANK": "NSE_INDEX|Nifty Pvt Bank",
    "NIFTYPSUBANK": "NSE_INDEX|Nifty PSU Bank",
    "NIFTYAUTO": "NSE_INDEX|Nifty Auto",
    "NIFTYMETAL": "NSE_INDEX|Nifty Metal",
    "NIFTYPHARMA": "NSE_INDEX|Nifty Pharma",
    "NIFTYHEALTH": "NSE_INDEX|NIFTY HEALTHCARE",
    "NIFTYFMCG": "NSE_INDEX|Nifty FMCG",
    "NIFTYENERGY": "NSE_INDEX|Nifty Energy",
    "NIFTYOILGAS": "NSE_INDEX|NIFTY OIL AND GAS",
    "NIFTYIT": "NSE_INDEX|Nifty IT",
    "NIFTYINFRA": "NSE_INDEX|Nifty Infra",
    "NIFTYREALTY": "NSE_INDEX|Nifty Realty",
    "NIFTYCONSUMPTION": "NSE_INDEX|Nifty Consumption",
    "NIFTYCONSDUR": "NSE_INDEX|NIFTY CONSR DURBL",
    "NIFTYCOMMODITIES": "NSE_INDEX|Nifty Commodities",
    "NIFTYSERVICES": "NSE_INDEX|Nifty Serv Sector",
    "NIFTYCPSE": "NSE_INDEX|Nifty CPSE",
    "NIFTYMEDIA": "NSE_INDEX|Nifty Media",
}

# NSE industry (the list's 'Industry' column) -> the closest sector index
SECTOR_INDEX = {
    "Financial Services": "NIFTYFIN",
    "Capital Goods": "NIFTYINFRA",
    "Automobile and Auto Components": "NIFTYAUTO",
    "Metals & Mining": "NIFTYMETAL",
    "Healthcare": "NIFTYHEALTH",
    "Fast Moving Consumer Goods": "NIFTYFMCG",
    "Power": "NIFTYENERGY",
    "Oil Gas & Consumable Fuels": "NIFTYOILGAS",
    "Information Technology": "NIFTYIT",
    "Construction Materials": "NIFTYINFRA",
    "Construction": "NIFTYINFRA",
    "Consumer Services": "NIFTYCONSUMPTION",
    "Consumer Durables": "NIFTYCONSDUR",
    "Services": "NIFTYSERVICES",
    "Telecommunication": "NIFTYINFRA",
    "Chemicals": "NIFTYCOMMODITIES",
    "Realty": "NIFTYREALTY",
}


def stocks(path: Path = LIST_FILE) -> list[dict[str, str]]:
    """-> [{symbol, name, industry, isin, key, sector_index}] for the EQ rows of the NSE list."""
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for r in rows:
        sym, isin = (r.get("Symbol") or "").strip(), (r.get("ISIN Code") or "").strip()
        if not sym or not isin or (r.get("Series") or "EQ").strip() != "EQ":
            continue
        ind = (r.get("Industry") or "").strip()
        out.append({"symbol": sym, "name": (r.get("Company Name") or "").strip(), "industry": ind, "isin": isin,
                    "key": "NSE_EQ|" + isin, "sector_index": SECTOR_INDEX.get(ind, "NIFTY100")})
    return out


INSTRUMENT_CACHE = HERE.parent / "workspace" / "upstox_nse_instruments.csv"


def live_keys(cache: Path = INSTRUMENT_CACHE) -> dict[str, list[str]]:
    """Upstox's NSE equity rows: symbol -> instrument keys, traded ones (last price > 0) first. {} offline.
    Upstox's public instrument file, refreshed at most once a day."""
    try:
        import upstox_client
        upstox_client.ensure_symbol_map(cache)
        with open(cache, encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, list[tuple[bool, str]]] = {}
    for r in rows:
        if r.get("exchange") != "NSE_EQ" or r.get("instrument_type") != "EQUITY":
            continue
        try:
            dead = float(r.get("last_price") or 0) <= 0
        except ValueError:
            dead = True
        out.setdefault(r["tradingsymbol"].upper(), []).append((dead, r["instrument_key"]))
    return {s: [k for _, k in sorted(v, key=lambda x: x[0])] for s, v in out.items()}


def resolve(listed_key: str, keys: list[str] | None) -> str:
    """The list's NSE_EQ|ISIN while Upstox still has it; else Upstox's key for the symbol (the ISIN changed
    after a corporate action, e.g. BOSCHLTD in 2026, before the NSE list caught up)."""
    if not keys or listed_key in keys:
        return listed_key
    return keys[0]


def instruments(path: Path = LIST_FILE, live: dict[str, list[str]] | None = None) -> dict[str, str]:
    """Every symbol the store fetches -> Upstox key: the stocks, then the indices."""
    live = live_keys() if live is None else live
    out = {s["symbol"]: resolve(s["key"], live.get(s["symbol"])) for s in stocks(path)}
    out.update(INDICES)
    return out
