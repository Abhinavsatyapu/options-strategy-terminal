"""Trade decision, execution instructions and trade-management rules.

Every rule carries a source tag:
  PDF      - extracted from the sheet (formula or construction confirmed by replay)
  PDF-OBS  - behaviour observed across the sheet's closed trades (no written rule exists)
  INTERP   - my quantitative interpretation of a PDF rule
  RISK     - an additional risk-management rule I recommend (not in the PDF)
"""
from __future__ import annotations
import math

# Observed in the PDF's 32 unique closed trades (see docs/STRATEGY_SPEC.md §9)
PDF_OBS = {
    "booked_to_min_target": {"median": 0.23, "iqr": [0.13, 0.33]},
    "fraction_of_dte_held": {"median": 0.54, "iqr": [0.38, 0.75]},
    "dte_at_entry": {"min": 2, "max": 9, "median": 7},
    "return_on_investment": {"median": 0.02},
}

DEFAULT_LIMITS = {
    "max_risk_pct_2sigma": 0.15,    # RISK: worst expiry loss within ±2σ ≤ 15% of capital
    "max_leg_spread_pct": 0.35,     # RISK: (ask-bid)/mid per leg
    "min_open_interest": 50,        # RISK
    "min_edge_to_cost": 1.5,        # RISK: expected take-profit ≥ 1.5× round-trip costs
    "stop_pct_capital": 0.02,       # RISK: stop at −2% of capital ...
    "stop_frac_target": 0.5,        # ... or −50% of the smaller expiry target, whichever is smaller
    "hedge_drift_frac": 0.20,       # RISK: rebalance when PDF hedge qty drifts > 20%
    "limit_concession": 0.25,       # INTERP: accept up to 25% of the way from mid to natural
}

import json as _json
from pathlib import Path as _Path
PROFILES = _json.loads((_Path(__file__).parent / "data" / "ticker_profiles.json").read_text())

RULEBOOK = {
    "extracted": [
        ("Structure", "Debit vertical near the money + credit vertical on the opposite side; four legs, one expiry.", "78/78 rows"),
        ("Short strikes", "Short call at spot + up distance, short put at spot − down distance.", "median error 0.00"),
        ("Quantities", "Credit-spread quantity = 2 × debit-spread quantity.", "70/78 rows (rest are typos)"),
        ("Premium", "Credit spread finances most of the debit spread.", "median 82%, IQR 68–98%"),
        ("Futures direction", "Futures opposite the debit spread (short in bull form, long in bear form).", "78/78 rows"),
        ("Futures size", "0.95 × (down-target option P&L today − up-target option P&L today) / (up + down distance).", "77/78 within ±10%"),
        ("Net P&L", "Option P&L + futures P&L + total MM-loss reserve, at both targets, today and at expiry.", "308/312 cells"),
        ("Futures P&L", "Futures qty × distance to target.", "154/156 cells"),
        ("APY", "Total P&L / investment × 365 / days held × 100.", "33/38 rows"),
        ("Market making", "Grid on the futures leg: basket distance, number of baskets, loss reserve; booked separately.", "columns present on every page"),
    ],
    "observed": [
        ("Expiry choice", "Weekly options, 2–9 days to expiry at entry (median 7).", "32 trades"),
        ("Time decay", "Positions collect theta at entry (median 0.32% of capital per day).", "65/73 rows; the 8 exceptions are typo/blurred rows"),
        ("Exit timing", "Every trade closed before expiry, after a median 54% of the time to expiry (IQR 38–75%).", "32 trades"),
        ("Profit taken", "Realised option+futures P&L was a median 23% of the smaller expiry target (IQR 13–33%).", "32 trades"),
        ("Investment", "Investment ≈ 0.88 × futures notional.", "median 0.88"),
        ("Basket distance", "≈ 1.2% of price, rounded to a round number.", "median 1.24%"),
    ],
    "interpretation": [
        ("Target distance", "Short strikes by % of price, wider for longer expiries, fitted on the sheet's 79 trades: up = 3.26% + 1.65%·√DTE, down = 3.84% + 1.23%·√DTE (3 days ≈ 6.1%/6.0%, 7 days ≈ 7.6%/7.1%), times the ticker's own factor where the PDF traded it ≥3 times."),
        ("Leg choice", "Among valid candidates, pick the one closest to the sheet's reference profile: target distances, target P&L, today balance, theta, vega, gamma, net delta, financing, size."),
        ("Bull vs bear", "Follow the sheet's form for a ticker it traded ≥75% one way (HOOD: 8/8 bull); otherwise build both and keep the better sheet match."),
        ("Debit long strike", "Listed strike nearest spot (sheet median +0.3% OTM)."),
        ("Credit wing", "Wing width 0.33–1.0× the debit width, picked so the credit pays 68–98% of the debit."),
        ("Today P&L", "Black-Scholes with each leg's live IV (sheet values came from a broker analyser)."),
        ("Limit prices", "Work each vertical at the net mid; accept up to 25% of the way to the natural price."),
    ],
    "improvements": [
        ("No-trade gates", "Skip when: a hedge venue is missing, earnings fall before expiry, quotes are stale, a leg is illiquid, worst loss within ±2σ exceeds 15% of capital, or expected profit < 1.5× round-trip costs."),
        ("Stop loss", "Exit when combined executable P&L ≤ −min(2% of capital, 50% of the smaller expiry target), or price trades through the debit spread's short strike."),
        ("Hedge rebalancing", "Recompute the PDF hedge at the current price; adjust when it differs by more than 20% (min 5 shares)."),
        ("Time stop", "Close by the last session before expiry; the sheet never held a trade to expiry."),
        ("Never average down", "Never add option contracts to a losing position; only the hedge is adjusted."),
    ],
}


def _m(v):
    return ("−$" if v < 0 else "$") + f"{abs(v):,.0f}"


def _gate(name, ok, detail, source, hard=True):
    return {"name": name, "pass": bool(ok), "detail": detail, "source": source, "hard": hard}


def decide(r: dict, limits=DEFAULT_LIMITS) -> dict:
    """r = generated report (service.generate). Returns decision, gates, orders, management."""
    gates = []
    if r.get("error"):
        gates.append(_gate("PDF-valid strategy exists", False, r["error"], "PDF"))
        return {"decision": "NO TRADE", "gates": gates, "summary": r["error"], "orders": [], "management": None}
    ev, t, legs, h = r["evaluation"], r["evaluation"]["targets"], r["legs"], r["hedge"]
    cap = r["params"]["capital"]
    fees = ev["fees"]
    min_t = min(t["est_up_net_expiry"], t["est_down_net_expiry"])
    rt_cost = fees["total_roundtrip_est"]
    gates.append(_gate("Both targets profitable at expiry after costs", min_t - rt_cost > 0,
                       f"smaller target {_m(min_t)} − round-trip costs ${rt_cost:,.0f}", "PDF"))
    gates.append(_gate("Futures hedge venue available (Hyperliquid preferred)", bool(r.get("hedge_instrument")),
                       (r["hedge_instrument"]["venue"] + " " + r["hedge_instrument"]["symbol"]) if r.get("hedge_instrument") else "none listed for this ticker", "PDF"))
    ev_known = r["data"]["events"].get("available")
    evs = r["data"]["events"].get("events") or []
    gates.append(_gate("No earnings before expiry", ev_known and not evs,
                       ("none scheduled" if ev_known and not evs else ", ".join(e["date"] for e in evs)) if ev_known else "earnings calendar unavailable — unknown",
                       "RISK", hard=bool(evs)))
    stale = [l for l in legs if l.get("stale")]
    gates.append(_gate("Leg quotes are current", not stale,
                       "fresh quotes on all four legs" if not stale else f"stale: {', '.join(str(l['strike']) + l['kind'] for l in stale)} (market closed?)",
                       "RISK"))
    rt = r["data"]["chain_realtime"]
    dm = r["data"].get("chain_delay_minutes")
    gates.append(_gate("Realtime option feed", rt,
                       ("live, but indicative (derived from OPRA): confirm each leg's bid/ask in your broker before placing"
                        if "indicative" in r["data"]["chain_provider"] else "realtime") if rt else f"delayed{f' {dm} min' if dm else ''} ({r['data']['chain_provider']}): check each leg's bid/ask in your broker before placing",
                       "RISK", hard=False))
    wide = []
    thin = []
    for l in legs:
        if l.get("bid") is not None and l.get("ask") is not None and l["entry"] > 0:
            if (l["ask"] - l["bid"]) / l["entry"] > limits["max_leg_spread_pct"] and (l["ask"] - l["bid"]) > 0.20:  # cheap OTM weeklies quote $0.10-0.20 wide
                wide.append(f"{l['strike']:g}{l['kind']}")
        if l.get("oi") is not None and l["oi"] < limits["min_open_interest"]:
            thin.append(f"{l['strike']:g}{l['kind']} (OI {l['oi']:.0f})")
    gates.append(_gate("Legs are liquid", not wide and not thin,
                       "spreads and open interest OK" if not (wide or thin) else "; ".join(filter(None, [("wide spread: " + ", ".join(wide)) if wide else "", ("low OI: " + ", ".join(thin)) if thin else ""])),
                       "RISK"))
    comp = next((c for c in r["comparison"] if c["id"] == "A"), None)
    wl = comp and comp.get("loss_within_2sigma")
    lim = limits["max_risk_pct_2sigma"] * cap
    gates.append(_gate("Worst loss within ±2σ inside risk budget", wl is not None and wl > -lim,
                       f"worst ±2σ expiry P&L {_m(wl)} vs limit −${lim:,.0f}" if wl is not None else "not computed", "RISK"))
    gates.append(_gate("Margin fits capital", ev["margin"]["total"] <= cap,
                       f"${ev['margin']['total']:,.0f} required of ${cap:,.0f}", "RISK"))
    tp = PDF_OBS["booked_to_min_target"]["median"] * min_t
    gates.append(_gate("Expected take-profit covers costs", tp >= limits["min_edge_to_cost"] * rt_cost,
                       f"take-profit ${tp:,.0f} (23% of smaller target) vs 1.5 × costs ${limits['min_edge_to_cost'] * rt_cost:,.0f}", "RISK"))
    th = ev["greeks"]["net"]["theta"]
    sug = r.get("expiry_suggestion")
    gates.append(_gate("Collects time decay (theta > 0)", th > 0,
                       f"net theta ${th:,.2f}/day" + ("" if th > 0 else (f"; try expiry {sug['expiry']} (theta ${sug['theta']:,.2f}/day)" if sug else "; no nearby expiry fixes it")),
                       "PDF-OBS"))
    prof = r.get("ticker_profile")
    if prof:
        usual_bull = prof["bull_rows"] >= prof["bear_rows"]
        gates.append(_gate("Direction consistent with the PDF's history for this ticker", (r["direction"] == "BULL") == usual_bull,
                           f"PDF: {prof['bull_rows']} bull / {prof['bear_rows']} bear; now {r['direction'].lower()}", "PDF-OBS", hard=False))
    dte = r["dte_days"]
    gates.append(_gate("Days to expiry inside the PDF's range (2–9)", 2 <= dte <= 9.99, f"{dte:.1f} days", "PDF-OBS", hard=False))
    from datetime import date as _date
    wd = _date.fromisoformat(r["expiry"]).weekday()
    gates.append(_gate("Friday weekly expiry (as in every PDF trade)", wd == 4, _date.fromisoformat(r["expiry"]).strftime("%A"), "PDF-OBS", hard=False))
    from .synth_backtest import LAST as _BT
    from .service import ADOPTED as _AD
    _k = (r.get("adopted") or {}).get("key") or _AD["key"]
    bt = ((_BT.get("summary") or {}).get("configs") or {}).get(_k, {}).get("per_ticker", {}).get(r.get("symbol"))
    if bt and r.get("direction") == "BULL":
        gates.append(_gate(f"52-week model backtest positive for this ticker (adopted {_k}, touch exit)", bt["total"] > 0,
                           f"{bt['trades']} weeks: total {_m(bt['total'])}, win rate {bt['win_rate']:.0%}, worst week {_m(bt['worst'])} "
                           "(model-priced options on real prices — a warning, not proof)", "BACKTEST", hard=False))
    hard_fail = [g for g in gates if not g["pass"] and g["hard"]]
    only_timing = hard_fail and all(g["name"] == "Leg quotes are current" for g in hard_fail)
    decision = "TAKE TRADE" if not hard_fail else "NO TRADE"
    if only_timing:
        summary = "Structure passes every check except quote freshness. Re-run when the US market is open with a realtime feed before placing orders."
    elif hard_fail:
        summary = "Failed: " + "; ".join(g["name"] for g in hard_fail)
    else:
        summary = "All gates pass."
    orders = execution_orders(r, limits)
    mgmt = management_plan(r, min_t, limits)
    return {"decision": decision, "wait_for_open": bool(only_timing), "summary": summary, "gates": gates,
            "orders": orders, "management": mgmt, "obs": PDF_OBS}


def _limit(mid, natural, side, conc):
    """side +1 = paying (debit), −1 = receiving (credit)."""
    if mid is None:
        return None, None
    if natural is None or (isinstance(natural, float) and math.isnan(natural)):
        return round(mid, 2), None
    worst = mid + conc * (natural - mid)
    return round(mid, 2), round(worst, 2)


def execution_orders(r, limits=DEFAULT_LIMITS):
    legs = r["legs"]
    exp = r["expiry"]
    sym = r["symbol"]
    deb_kind = "C" if r["direction"] == "BULL" else "P"
    out = []
    for kind, label in ((deb_kind, "debit"), ("P" if deb_kind == "C" else "C", "credit")):
        grp = sorted([l for l in legs if l["kind"] == kind], key=lambda l: l["strike"])
        buy = next(l for l in grp if l["qty"] > 0)
        sell = next(l for l in grp if l["qty"] < 0)
        n = abs(buy["contracts"])
        mid_net = buy["entry"] - sell["entry"] * abs(sell["qty"]) / abs(buy["qty"])  # per spread unit
        nat_net = (buy["ask"] - sell["bid"]) if buy.get("ask") is not None and sell.get("bid") is not None else None
        if label == "debit":
            lim, worst = _limit(mid_net, nat_net, +1, limits["limit_concession"])
            out.append({"step": len(out) + 1, "type": "option spread",
                        "text": f"BUY {n:g} {sym} {exp} {buy['strike']:g}/{sell['strike']:g} {'call' if kind == 'C' else 'put'} vertical (buy {buy['strike']:g}, sell {sell['strike']:g}) "
                                f"— limit debit {lim:.2f}" + (f", do not pay more than {worst:.2f}" if worst is not None else ""),
                        "legs": [{"side": "BUY", "kind": kind, "strike": buy["strike"], "contracts": n, "limit": round(buy["entry"], 2), "bid": buy.get("bid"), "ask": buy.get("ask")},
                                 {"side": "SELL", "kind": kind, "strike": sell["strike"], "contracts": n, "limit": round(sell["entry"], 2), "bid": sell.get("bid"), "ask": sell.get("ask")}],
                        "net_limit": lim, "worst_acceptable": worst})
        else:
            sell_l, buy_l = sell, buy
            mid_c = sell_l["entry"] - buy_l["entry"]
            nat_c = (sell_l["bid"] - buy_l["ask"]) if sell_l.get("bid") is not None and buy_l.get("ask") is not None else None
            lim, worst = _limit(mid_c, nat_c, -1, limits["limit_concession"])
            out.append({"step": len(out) + 1, "type": "option spread",
                        "text": f"SELL {n:g} {sym} {exp} {sell_l['strike']:g}/{buy_l['strike']:g} {'call' if kind == 'C' else 'put'} vertical (sell {sell_l['strike']:g}, buy {buy_l['strike']:g}) "
                                f"— limit credit {lim:.2f}" + (f", do not accept less than {worst:.2f}" if worst is not None else ""),
                        "legs": [{"side": "SELL", "kind": kind, "strike": sell_l["strike"], "contracts": n, "limit": round(sell_l["entry"], 2), "bid": sell_l.get("bid"), "ask": sell_l.get("ask")},
                                 {"side": "BUY", "kind": kind, "strike": buy_l["strike"], "contracts": n, "limit": round(buy_l["entry"], 2), "bid": buy_l.get("bid"), "ask": buy_l.get("ask")}],
                        "net_limit": lim, "worst_acceptable": worst})
    inst = r.get("hedge_instrument")
    q = r["hedge"]["qty"]
    if inst and q:
        px = inst.get("price") or inst.get("mid") or inst.get("mark")
        side = "BUY" if q > 0 else "SELL"
        lim = px
        worst = inst.get("ask") if q > 0 else inst.get("bid")
        book = (f" Live book: bid {inst['bid']:.3f} / ask {inst['ask']:.3f}." if inst.get("bid") and inst.get("ask") else "")
        out.append({"step": len(out) + 1, "type": "futures",
                    "text": f"{side} {abs(q):g} {inst['symbol']} on {inst['venue']} (≈ {abs(q):g} shares) — limit {lim:.2f} (live mid)"
                            + (f", accept down to the {'ask' if q > 0 else 'bid'} {worst:.2f}" if worst else "") + "."
                            + book + " Place only after both spreads are filled; scale it by the filled fraction if a spread fills partially.",
                    "side": side, "qty": abs(q), "limit": round(lim, 3), "worst_acceptable": worst, "instrument": inst["symbol"],
                    "price_source": inst.get("price_source")})
    elif q:
        out.append({"step": len(out) + 1, "type": "futures", "text": f"No hedge venue — the required {'long' if q > 0 else 'short'} {abs(q):g}-share hedge cannot be placed. Do not trade the options alone."})
    out.append({"step": len(out) + 1, "type": "check",
                "text": "After filling, open Live strategy monitor with your actual fill prices; it recomputes P&L, hedge drift and the HOLD/ADJUST/EXIT call."})
    return out


def management_plan(r, min_t, limits=DEFAULT_LIMITS):
    cap = r["params"]["capital"]
    tp = PDF_OBS["booked_to_min_target"]["median"] * min_t
    stop = -min(limits["stop_pct_capital"] * cap, limits["stop_frac_target"] * min_t)
    deb_kind = "C" if r["direction"] == "BULL" else "P"
    deb_short = next(l["strike"] for l in r["legs"] if l["kind"] == deb_kind and l["qty"] < 0)
    cred_wing = next(l["strike"] for l in r["legs"] if l["kind"] != deb_kind and l["qty"] > 0)
    hold_days = PDF_OBS["fraction_of_dte_held"]["median"] * r["dte_days"]
    deb_short_k = deb_short
    cred_short = next(l["strike"] for l in r["legs"] if l["kind"] != deb_kind and l["qty"] < 0)
    return {
        "target_exit": {"levels": {"upside": max(deb_short_k, cred_short), "downside": min(deb_short_k, cred_short)},
                        "rule": f"Unwind everything when price touches a short strike ({min(deb_short_k, cred_short):g} or {max(deb_short_k, cred_short):g}) — "
                                "the max-profit points. Backtest (14 tickers × 52 weeks, model-priced): ~3× the P&L of holding to expiry and half the worst loss.",
                        "source": "USER+BACKTEST"},
        "take_profit": {"value": tp, "rule": "Close everything when combined executable P&L ≥ 23% of the smaller expiry target (PDF median realised; IQR 13–33%).", "source": "PDF-OBS"},
        "stop_loss": {"value": stop, "rule": "Close everything when combined executable P&L ≤ −min(2% of capital, 50% of the smaller expiry target).", "source": "RISK"},
        "invalidation": {"levels": {"debit_short_strike": deb_short, "credit_wing": cred_wing},
                         "rule": f"Exit if price trades through {deb_short:g} (debit spread capped, futures keeps losing) or through {cred_wing:g} (credit spread at max loss).", "source": "RISK"},
        "time": {"review_after_days": hold_days, "rule": f"PDF trades were closed after a median {hold_days:.1f} days here (54% of time to expiry); close by the last session before expiry at the latest.", "source": "PDF-OBS"},
        "hedge": {"rule": "Recompute the PDF hedge at the current price; adjust the futures by the difference when it moves > 20% (min 5 shares).", "source": "RISK", "drift_frac": limits["hedge_drift_frac"]},
        "no_averaging": {"rule": "Never add option contracts to a losing trade; only the hedge is resized.", "source": "RISK"},
        "min_target": min_t, "capital": cap, "direction": r["direction"],
    }


def manage(snapshot: dict, mark: dict, pdf_hedge_now: float | None, days_left: float, events: list) -> dict:
    """HOLD / REDUCE / ADJUST / EXIT for a monitored position."""
    m = (snapshot or {}).get("management") or {}
    reasons, action = [], "HOLD"
    pnl = mark["total_exec"]
    S = mark["spot"]
    inv = (m.get("invalidation") or {}).get("levels") or {}
    te = (m.get("target_exit") or {}).get("levels")
    if te and (S >= te["upside"] or S <= te["downside"]):
        action, reasons = "EXIT", [f"Price {S:.2f} touched a short strike ({te['downside']:g} / {te['upside']:g}): unwind all legs and the futures (max-profit point)."]
    elif m.get("take_profit") and pnl >= m["take_profit"]["value"]:
        action, reasons = "EXIT", [f"Take-profit reached: {_m(pnl)} ≥ {_m(m['take_profit']['value'])} (PDF-observed exit level)."]
    elif m.get("stop_loss") and pnl <= m["stop_loss"]["value"]:
        action, reasons = "EXIT", [f"Stop-loss hit: {_m(pnl)} ≤ {_m(m['stop_loss']['value'])}."]
    elif inv and m.get("direction") == "BULL" and (S >= inv["debit_short_strike"] or S <= inv["credit_wing"]):
        action, reasons = "EXIT", [f"Price {S:.2f} is through an invalidation level ({inv['credit_wing']:g} / {inv['debit_short_strike']:g})."]
    elif inv and m.get("direction") == "BEAR" and (S <= inv["debit_short_strike"] or S >= inv["credit_wing"]):
        action, reasons = "EXIT", [f"Price {S:.2f} is through an invalidation level ({inv['debit_short_strike']:g} / {inv['credit_wing']:g})."]
    elif days_left <= 1.0:
        action, reasons = "EXIT", [f"{days_left:.1f} days left — the PDF never held a trade into expiry."]
    elif events:
        action, reasons = "REDUCE", ["Earnings now fall before expiry: close or cut size before the event."]
    adjust = None
    cur = mark.get("futures_qty") or 0
    if pdf_hedge_now is not None and action == "HOLD":
        diff = pdf_hedge_now - cur
        drift = abs(diff) / max(abs(cur), 1)
        step = 5 if abs(diff) >= 20 else 1
        diff_r = math.copysign(math.floor(abs(diff) / step) * step, diff)
        if drift > (m.get("hedge") or {}).get("drift_frac", 0.2) and abs(diff_r) >= 5:
            action = "ADJUST"
            adjust = {"futures_change": diff_r, "new_qty": cur + diff_r,
                      "text": f"{'BUY' if diff_r > 0 else 'SELL'} {abs(diff_r):g} futures (hedge {cur:g} → {cur + diff_r:g}); PDF formula at the current price gives {pdf_hedge_now:.1f}."}
            reasons.append(f"Hedge drifted {drift:.0%} from the PDF balance quantity.")
    if action == "HOLD":
        reasons.append("Within take-profit and stop, price inside the invalidation levels, hedge within tolerance.")
    return {"action": action, "reasons": reasons, "adjust": adjust, "days_left": days_left,
            "take_profit": m.get("take_profit", {}).get("value"), "stop_loss": m.get("stop_loss", {}).get("value")}
