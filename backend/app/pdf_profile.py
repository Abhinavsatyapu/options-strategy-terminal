"""Reference profile of the PDF trades at entry: P&L shape, Greeks, financing and size, normalised by investment.
Leg IVs are backed out from the sheet's own entry premiums (Black-Scholes, r=4%), so the Greeks are model estimates."""
from __future__ import annotations
import json, statistics as st
from datetime import date
from pathlib import Path
from .engine import bs
from .engine.portfolio import Leg, Hedge, Params, options_pnl

RECS = json.loads((Path(__file__).parent / "data" / "pdf_records.json").read_text())
METRICS = ["up_sigma", "down_sigma", "up_exp_net_inv", "down_exp_net_inv", "today_gap_inv", "exp_balance",
           "financing", "wing_ratio", "theta_inv", "vega_inv", "gamma_dollar_inv", "net_delta_notional", "fut_notional_inv"]
LABELS = {"up_pct": "Up distance (% of price)", "down_pct": "Down distance (% of price)",
          "up_sigma": "Up distance (in σ of the move to expiry)", "down_sigma": "Down distance (in σ of the move to expiry)",
          "up_exp_net_inv": "Up-target expiry net (% of capital)", "down_exp_net_inv": "Down-target expiry net (% of capital)",
          "today_gap_inv": "Today: |up net − down net| (% of capital)", "exp_balance": "Expiry balance (smaller / larger target)",
          "financing": "Credit pays for debit", "wing_ratio": "Credit width / debit width",
          "theta_inv": "Theta per day (% of capital)", "vega_inv": "Vega per vol point (% of capital)",
          "gamma_dollar_inv": "Gamma: P&L change for a 1% move² (% of capital)", "net_delta_notional": "Net delta after hedge (% of notional)",
          "fut_notional_inv": "Futures notional / capital"}


def record_metrics(r: dict) -> dict | None:
    if any(l["price"] is None for l in r["legs"]) or not r.get("inv") or r["page"] == 71:
        return None
    S = r["fute"]
    T = max((date.fromisoformat(r["exp"]) - date.fromisoformat(r["date"])).days, 1) / 365
    legs = []
    for l in r["legs"]:
        iv = bs.implied_vol(l["type"], l["price"], S, l["strike"], T, 0.04)
        if iv is None:
            return None
        legs.append(Leg(kind=l["type"], strike=l["strike"], qty=l["qty"], entry=l["price"], iv=iv))
    return metrics_for(legs, r["futq"], S, T, r["inv"])


def metrics_for(legs, futq, S, T, inv, p: Params | None = None) -> dict:
    p = p or Params()
    sc = next(l for l in legs if l.kind == "C" and l.qty < 0)
    sp = next(l for l in legs if l.kind == "P" and l.qty < 0)
    up, dn = sc.strike - S, S - sp.strike
    upT, dnT = options_pnl(legs, sc.strike, T, p), options_pnl(legs, sp.strike, T, p)
    upE, dnE = options_pnl(legs, sc.strike, 0, p), options_pnl(legs, sp.strike, 0, p)
    eUE, eDE = upE + futq * up, dnE - futq * dn
    eUT, eDT = upT + futq * up, dnT - futq * dn
    g = {"delta": 0, "gamma": 0, "theta": 0, "vega": 0}
    for l in legs:
        x = bs.greeks(l.kind, S, l.strike, T, l.iv or 0, 0.04)
        for k in g:
            g[k] += l.qty * x[k]
    bull = any(l.kind == "C" and l.qty > 0 and l.strike < sc.strike for l in legs)
    dk = "C" if bull else "P"
    debit = sum(l.qty * l.entry for l in legs if l.kind == dk)
    credit = -sum(l.qty * l.entry for l in legs if l.kind != dk)
    dw = abs(next(l.strike for l in legs if l.kind == dk and l.qty > 0) - next(l.strike for l in legs if l.kind == dk and l.qty < 0))
    cw = abs(next(l.strike for l in legs if l.kind != dk and l.qty > 0) - next(l.strike for l in legs if l.kind != dk and l.qty < 0))
    atm = min(legs, key=lambda l: abs(l.strike - S))
    sig = (atm.iv or 0) * S * (T ** 0.5)
    return {"up_pct": up / S, "down_pct": dn / S, "up_sigma": up / sig if sig else 0, "down_sigma": dn / sig if sig else 0, "up_exp_net_inv": eUE / inv, "down_exp_net_inv": eDE / inv,
            "today_gap_inv": abs(eUT - eDT) / inv, "exp_balance": min(eUE, eDE) / max(eUE, eDE) if max(eUE, eDE) > 0 else 0,
            "financing": credit / debit if debit > 0 else 0, "wing_ratio": cw / dw if dw else 0,
            "theta_inv": g["theta"] / inv, "vega_inv": g["vega"] / inv, "gamma_dollar_inv": 0.5 * g["gamma"] * (0.01 * S) ** 2 / inv,
            "net_delta_notional": (g["delta"] + futq) / (abs(futq) or 1), "fut_notional_inv": abs(futq) * S / inv}


def reference(ticker: str | None = None) -> dict:
    rows = [(r, record_metrics(r)) for r in RECS]
    rows = [(r, m) for r, m in rows if m]
    sel = [m for r, m in rows if ticker and r["tkr"] == ticker.upper()]
    bull = [r for r, m in rows if ticker and r["tkr"] == ticker.upper() and
            next(l for l in r["legs"] if l["type"] == "C" and l["qty"] > 0)["strike"] < next(l for l in r["legs"] if l["type"] == "C" and l["qty"] < 0)["strike"]]
    use = sel if len(sel) >= 3 else [m for _, m in rows]
    out = {}
    for k in METRICS + ["up_pct", "down_pct"]:
        v = sorted(m[k] for m in use)
        q = st.quantiles(v, n=4) if len(v) >= 4 else [v[0], st.median(v), v[-1]]
        out[k] = {"median": st.median(v), "p25": q[0], "p75": q[2], "n": len(v), "label": LABELS[k]}
    return {"scope": f"{ticker.upper()} ({len(sel)} rows)" if len(sel) >= 3 else f"all PDF trades ({len(use)} rows)", "metrics": out,
            "ticker_rows": len(sel), "ticker_bull_share": (len(bull) / len(sel)) if sel else None}


def distance(m: dict, ref: dict, keys=METRICS) -> tuple[float, dict]:
    """Mean absolute IQR-normalised distance to the sheet's medians. 0 = typical PDF trade."""
    d, per = 0.0, {}
    for k in keys:
        rr = ref["metrics"][k]
        iqr = max(rr["p75"] - rr["p25"], 1e-6)
        z = (m[k] - rr["median"]) / iqr
        per[k] = {"value": m[k], "z": z, "in_iqr": rr["p25"] <= m[k] <= rr["p75"]}
        d += min(abs(z), 4)
    return d / len(keys), per


def record_summary(symbol=None):
    """The user's real trades from the PDF: closed trades with booked P&L, plus the count still open."""
    closed = [r for r in RECS if r.get("status") == "CLOSED" and r.get("booked") is not None]
    open_ = [r for r in RECS if r.get("status") != "CLOSED"]
    inv = sum(r.get("inv") or 0 for r in closed)
    b = [r["booked"] for r in closed]
    out = {"trades": len(RECS), "closed": len(closed), "open": len(open_), "booked_total": round(sum(b), 2),
           "avg_booked": round(sum(b) / len(b), 2) if b else None, "min_booked": min(b, default=None), "max_booked": max(b, default=None),
           "winners": sum(1 for x in b if x > 0), "return_per_trade": round(sum(b) / inv, 4) if inv else None,
           "first": min((r["date"] for r in RECS), default=None), "last": max((r["date"] for r in RECS), default=None),
           "tickers": sorted({r["tkr"] for r in RECS})}
    from . import synth_backtest as _SB
    rp = _SB.LAST.get("pdf_replay")
    if rp:
        out["replay"] = {k: v for k, v in rp.items() if k not in ("rows", "skipped")}
        out["replay_skipped"] = len(rp.get("skipped") or [])
    if symbol:
        mine = [r for r in closed if r["tkr"] == symbol.upper()]
        out["this_ticker"] = {"closed": len(mine), "booked_total": round(sum(r["booked"] for r in mine), 2),
                              "open": sum(1 for r in open_ if r["tkr"] == symbol.upper())}
    return out
