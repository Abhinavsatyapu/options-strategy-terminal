"""Replays every PDF record through the engine's formulas and reports where the reconstruction matches the sheet."""
from __future__ import annotations
import json
import statistics as st
from collections import defaultdict
from datetime import date
from pathlib import Path
from .engine.portfolio import Leg, Hedge, Params, options_pnl
from .engine.pdf_rules import apy, PDF

RECS = json.loads((Path(__file__).parent / "data" / "pdf_records.json").read_text())


def _legs(r):
    if any(l["price"] is None for l in r["legs"]):
        return None
    return [Leg(kind=l["type"], strike=l["strike"], qty=l["qty"], entry=l["price"]) for l in r["legs"]]


def _ok(a, b, tol):
    return None if a is None or b is None else abs(a - b) <= tol


def replay_one(r) -> dict:
    res = {"page": r["page"], "ticker": r["tkr"], "date": r["date"], "status": r["status"], "checks": {}}
    c = res["checks"]
    c["fut_up"] = {"sheet": r["upF"], "engine": r["futq"] * r["up"], "ok": _ok(r["upF"], r["futq"] * r["up"], 1.5)}
    c["fut_down"] = {"sheet": r["dnF"], "engine": -r["futq"] * r["dn"], "ok": _ok(r["dnF"], -r["futq"] * r["dn"], 1.5)}
    for key, o, f, e in (("net_up_today", "upT", "upF", "eUT"), ("net_down_today", "dnT", "dnF", "eDT"),
                         ("net_up_expiry", "upE", "upF", "eUE"), ("net_down_expiry", "dnE", "dnF", "eDE")):
        if None in (r.get(o), r.get(f), r.get(e)):
            continue
        val = r[o] + r[f] + r["mml"]
        c[key] = {"sheet": r[e], "engine": val, "ok": _ok(val, r[e], 1.5)}
    legs = _legs(r)
    if legs:
        sc = next(l for l in legs if l.kind == "C" and l.qty < 0)
        sp = next(l for l in legs if l.kind == "P" and l.qty < 0)
        p = Params()
        ue, de = options_pnl(legs, sc.strike, 0, p), options_pnl(legs, sp.strike, 0, p)
        c["opt_up_expiry"] = {"sheet": r["upE"], "engine": ue, "ok": _ok(ue, r["upE"], 60)}
        c["opt_down_expiry"] = {"sheet": r["dnE"], "engine": de, "ok": _ok(de, r["dnE"], 60)}
        c["net_premium"] = {"engine": sum(-l.qty * l.entry for l in legs)}
    if r.get("upT") is not None and r.get("dnT") is not None:
        bal = (r["dnT"] - r["upT"]) / (r["up"] + r["dn"])
        rule = PDF["hedge_balance_factor"]["value"] * bal
        c["futures_rule"] = {"sheet": r["futq"], "engine": rule, "balance": bal, "ratio": r["futq"] / bal if bal else None,
                             "ok": abs(r["futq"] - rule) <= max(0.1 * abs(r["futq"]), 5)}
    if r.get("apy") and r.get("inv") and r.get("end"):
        days = (date.fromisoformat(r["end"]) - date.fromisoformat(r["date"])).days
        v = apy(r["booked"] + r["mmpl"], r["inv"], days)
        c["apy"] = {"sheet": r["apy"], "engine": v, "days": max(days, 1), "ok": _ok(v, r["apy"], 1.0)}
    res["matched"] = sum(1 for v in c.values() if v.get("ok") is True)
    res["tested"] = sum(1 for v in c.values() if v.get("ok") is not None)
    return res


def replay_all() -> dict:
    rows = [replay_one(r) for r in RECS if r["page"] != 71]
    agg = defaultdict(lambda: [0, 0])
    for row in rows:
        for k, v in row["checks"].items():
            if v.get("ok") is not None:
                agg[k][1] += 1
                agg[k][0] += bool(v["ok"])
    return {"summary": {k: {"matched": a, "tested": b, "rate": a / b if b else None} for k, (a, b) in agg.items()},
            "rows": rows, "excluded": [{"page": 71, "reason": "broken copy (swapped/added cells)"}]}


def summary() -> dict:
    closed, seen = [], set()
    for r in RECS:
        if r["status"] != "CLOSED" or r.get("booked") is None:
            continue
        key = (r["tkr"], r["date"], r["exp"], r["futq"], tuple(l["strike"] for l in r["legs"]), r["booked"])
        if key in seen:
            continue
        seen.add(key)
        closed.append(r)
    by_t, by_e = defaultdict(list), defaultdict(list)
    for r in closed:
        tot = r["booked"] + r["mmpl"]
        by_t[r["tkr"]].append(tot)
        by_e[r["exp"]].append(tot)
    def agg(d):
        return [{"key": k, "trades": len(v), "total_pnl": sum(v), "avg_pnl": sum(v) / len(v), "losers": sum(x < 0 for x in v)} for k, v in sorted(d.items())]
    bull = sum(1 for r in closed if next(l for l in r["legs"] if l["type"] == "C" and l["qty"] > 0)["strike"] < next(l for l in r["legs"] if l["type"] == "C" and l["qty"] < 0)["strike"])
    tots = [r["booked"] + r["mmpl"] for r in closed]
    return {"records": len(RECS), "unique_closed": len(closed), "bull_form": bull, "bear_form": len(closed) - bull,
            "total_pnl": sum(tots), "median_pnl": st.median(tots) if tots else None, "losers": sum(t < 0 for t in tots),
            "options_futures_share": sum(r["booked"] for r in closed) / sum(tots) if tots else None,
            "median_hold_days": st.median([(date.fromisoformat(r["end"]) - date.fromisoformat(r["date"])).days for r in closed]) if closed else None,
            "by_ticker": agg(by_t), "by_expiry": agg(by_e),
            "caveat": "Only closed trades that were recorded appear; no losing closes are present. This sample cannot establish profitability."}
