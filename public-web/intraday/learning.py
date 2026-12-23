"""Phase 8: which strategy is live for each stock, and why it changed. Every change is a new version; old ones
are kept so any change can be rolled back.

Rules (fixed, not tuned on the paper results):
  promote   a stock gets a strategy only from Phase 4 validation (its own, or a validated sector / universe
            strategy that applies to it). A different validated setting (a challenger) replaces an ACTIVE one
            only if its walk-forward 90 % lower bound is higher.
  retire    an ACTIVE strategy whose stock no longer validates is retired.
  demote    after at least MIN_LIVE closed paper trades with the active version, if the day-clustered bootstrap
            90 % interval of the paper expectancy lies wholly below zero (decay). A demoted setting is not
            promoted again; a different validated setting can be.
  rollback  makes the previous version ACTIVE again (by hand, `py -m intraday.learning rollback SYM`), unless
            that version was demoted for decay.

State: workspace/intraday/learning/state.json = {"current": {symbol: version}, "history": [events]}, published
to the research-data branch with the profiles and strategies."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import store
from .signals import key_of

DIR = store.HERE.parent / "workspace" / "intraday" / "learning"
MIN_LIVE = 20


def _now() -> str:
    return store.ist_now().isoformat(timespec="seconds")


def load(path: Path | None = None) -> dict:
    p = path or DIR / "state.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"current": {}, "history": []}


def save(state: dict, path: Path | None = None) -> None:
    p = path or DIR / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=1), encoding="utf-8")


def candidates(summary: dict, pooled: dict | None) -> dict[str, dict]:
    """Validated settings per stock from the Phase 4 outputs."""
    groups = {g["group"]: g for g in (pooled or {}).get("groups", [])}
    out = {}
    for r in summary.get("rows", []):
        if r["verdict"] == "VALIDATED" and r.get("strategy"):
            ho = r.get("holdout") or {}
            out[r["symbol"]] = {"key": key_of(r["strategy"]), "source": "own",
                                "validation": {"wf_trades": r.get("wf_trades"), "wf_expectancy_r": r.get("wf_expectancy_r"),
                                               "wf_lb_r": (r.get("wf_ci90_r") or [None])[0],
                                               "holdout_n": ho.get("n"), "holdout_r": ho.get("mean_r")}}
        elif r["verdict"] == "VALIDATED (group)" and r.get("strategy"):
            g = groups.get(r.get("group"), {})
            fc = g.get("final_choice") or {}
            out[r["symbol"]] = {"key": key_of(r["strategy"]), "source": "group: %s" % r.get("group"),
                                "validation": {"wf_trades": g.get("wf_trades"), "wf_expectancy_r": g.get("wf_fold_mean_r"),
                                               "wf_lb_r": g.get("wf_fold_lb90_r"), "holdout_n": fc.get("holdout_n"),
                                               "holdout_r": fc.get("holdout_mean_r")}}
    return out


def _event(state: dict, sym: str, action: str, reason: str, version: dict | None) -> None:
    e = {"t": _now(), "symbol": sym, "action": action, "reason": reason,
         "version": version and version["version"], "key": version and version["key"]}
    if action == "promote":
        e.update(source=version["source"], validation=version["validation"])
    state["history"].append(e)


def _new_version(state: dict, sym: str, cand: dict, reason: str) -> dict:
    n = 1 + max((e["version"] or 0 for e in state["history"] if e["symbol"] == sym), default=0)
    v = {"symbol": sym, "version": n, "key": cand["key"], "source": cand["source"], "validation": cand["validation"],
         "status": "ACTIVE", "since": _now()}
    state["current"][sym] = v
    _event(state, sym, "promote", reason, v)
    return v


def _demoted(state: dict, sym: str, key: str) -> bool:
    return any(e["symbol"] == sym and e["key"] == key and e["action"] == "demote" for e in state["history"])


def sync(state: dict, summary: dict, pooled: dict | None) -> dict:
    """Apply a Phase 4 run: promote, replace (challenger), retire."""
    cands = candidates(summary, pooled)
    for sym in sorted(set(cands) | set(state["current"])):
        cur, c = state["current"].get(sym), cands.get(sym)
        active = cur and cur["status"] == "ACTIVE"
        if c is None:
            if active:
                cur["status"] = "RETIRED"
                _event(state, sym, "retire", "no longer passes validation", cur)
            continue
        if active and cur["key"] == c["key"]:
            cur["validation"] = c["validation"]
            continue
        if _demoted(state, sym, c["key"]):
            _event(state, sym, "skip", "this setting was demoted for decay before", None)
            continue
        if active:
            old_lb, new_lb = cur["validation"].get("wf_lb_r"), c["validation"].get("wf_lb_r")
            if new_lb is None or (old_lb is not None and new_lb <= old_lb):
                _event(state, sym, "keep", "challenger %s not better on the walk-forward lower bound (%s vs %s)"
                       % (c["key"], new_lb, old_lb), cur)
                continue
            cur["status"] = "REPLACED"
            _new_version(state, sym, c, "challenger better on the walk-forward lower bound (%s vs %s)" % (new_lb, old_lb))
        else:
            _new_version(state, sym, c, "validated (%s)" % c["source"])
    return state


def bootstrap_ci(trades: list[dict]) -> tuple[float | None, float | None]:
    from .discovery import bootstrap_mean
    return bootstrap_mean([(t["date"], t["net_r"]) for t in trades])


def decay(state: dict, calls: list[dict]) -> list[str]:
    """Demote ACTIVE versions whose paper record is significantly negative. Returns the demoted symbols."""
    out = []
    for sym, cur in state["current"].items():
        if cur["status"] != "ACTIVE":
            continue
        mine = [c for c in calls if c.get("symbol") == sym and c.get("key") == cur["key"]
                and c.get("version") == cur["version"] and c.get("status") == "closed"]
        cur["paper"] = {"n": len(mine), "expectancy_r": round(sum(c["net_r"] for c in mine) / len(mine), 3) if mine else None}
        if len(mine) < MIN_LIVE:
            continue
        lo, hi = bootstrap_ci(mine)
        cur["paper"]["ci90_r"] = [lo, hi]
        if hi is not None and hi < 0:
            cur["status"] = "DEMOTED"
            _event(state, sym, "demote", "paper expectancy %s R over %d trades, 90 %% interval below zero"
                   % (cur["paper"]["expectancy_r"], len(mine)), cur)
            out.append(sym)
    return out


def rollback(state: dict, sym: str) -> dict | None:
    """Re-activate the version before the current one (a new version number, same setting)."""
    cur = state["current"].get(sym)
    prev = [e for e in state["history"] if e["symbol"] == sym and e["action"] == "promote"
            and (cur is None or e["key"] != cur["key"])]
    if not prev or _demoted(state, sym, prev[-1]["key"]):
        return None
    p = prev[-1]
    if cur:
        cur["status"] = "ROLLED_BACK"
        _event(state, sym, "rollback", "replaced by version %s" % p["version"], cur)
    return _new_version(state, sym, {"key": p["key"], "source": p["source"], "validation": p["validation"]},
                        "rollback to version %s" % p["version"])


def active(state: dict) -> dict[str, dict]:
    return {s: v for s, v in state["current"].items() if v["status"] == "ACTIVE"}


def main(argv: list[str]) -> int:
    from .discovery import OUT
    state = load()
    if argv[:1] == ["sync"]:
        summ = json.loads((OUT / "_summary.json").read_text(encoding="utf-8"))
        pooled_p = OUT / "_pooled.json"
        pooled = json.loads(pooled_p.read_text(encoding="utf-8")) if pooled_p.exists() else None
        sync(state, summ, pooled)
    elif argv[:1] == ["decay"] and len(argv) > 1:
        calls = json.loads(Path(argv[1]).read_text(encoding="utf-8")).get("calls", [])
        print("demoted:", decay(state, calls))
    elif argv[:1] == ["rollback"] and len(argv) > 1:
        print(rollback(state, argv[1].upper()) or "nothing to roll back to")
    else:
        print("usage: py -m intraday.learning sync | decay JOURNAL.json | rollback SYMBOL")
        return 2
    save(state)
    print("active: %d, history events: %d" % (len(active(state)), len(state["history"])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
