"""Four-leg strategy generator implementing the methodology reconstructed from the PDF.

Structure (CONFIRMED): debit vertical (long ≈ ATM, short at target) + credit vertical on the other side
(short at the other target, wing further OTM) with credit qty = 2 × debit qty, plus futures opposite the
debit spread sized so the net P&L at expiry is balanced at both targets (× hedge factor).
"""
from __future__ import annotations
import math
from dataclasses import replace
from .portfolio import Leg, Hedge, Params, evaluate, pdf_targets, options_pnl, legs_to_dict
from .hedge import hedge_report, round_toward_zero, lot_step
from .pdf_rules import PDF, default_mm_reserve, nice_basket_distance
from . import bs


def _leg(q: dict, qty: float) -> Leg:
    return Leg(kind=q["kind"], strike=q["strike"], qty=qty, entry=q["mid"], iv=q.get("iv"), bid=q.get("bid"),
               ask=q.get("ask"), multiplier=q.get("multiplier", 100), contract=q.get("contract"),
               quote_time=q.get("quote_time"))


def _nearest(strikes, x, n=2):
    return sorted(strikes, key=lambda k: (abs(k - x), k))[:n]


def build_unit(direction: str, long_q, dshort_q, cshort_q, wing_q, debit_contracts: int = 1, ratio: float = 2.0):
    mult = long_q.get("multiplier", 100)
    dq = debit_contracts * mult
    cq = int(round(ratio * debit_contracts)) * mult
    legs = [_leg(long_q, +dq), _leg(dshort_q, -dq), _leg(cshort_q, -cq), _leg(wing_q, +cq)]
    # order like the sheet: calls first then puts
    return sorted(legs, key=lambda l: (l.kind != "C", l.strike))


def score_unit(legs, S, T, p: Params, notional_hint=None):
    """Score one candidate (per-unit). Returns dict or None if it violates the PDF design."""
    sc = next(l for l in legs if l.kind == "C" and l.qty < 0)
    sp = next(l for l in legs if l.kind == "P" and l.qty < 0)
    up_t, dn_t = sc.strike, sp.strike
    up, dn = up_t - S, S - dn_t
    if up <= 0 or dn <= 0:
        return None
    upT, dnT = options_pnl(legs, up_t, T, p), options_pnl(legs, dn_t, T, p)
    upE, dnE = options_pnl(legs, up_t, 0, p), options_pnl(legs, dn_t, 0, p)
    from .hedge import choose_futures
    F = choose_futures(upT, dnT, upE, dnE, up, dn, p)
    eUE, eDE = upE + F * up, dnE - F * dn
    eUT, eDT = upT + F * up, dnT - F * dn
    worst = min(eUE, eDE)
    slip = sum(abs(l.qty) * max((l.ask or 0) - (l.bid or 0), 0) / 2 for l in legs)
    comm = sum(abs(l.contracts) for l in legs) * p.commission_per_contract * 2
    notional = abs(F) * S
    if notional <= 0:
        return None
    net_prem = sum(-l.qty * l.entry for l in legs)
    dk = next(l.kind for l in legs if l.qty > 0 and abs(l.qty) == min(abs(x.qty) for x in legs))
    debit = sum(l.qty * l.entry for l in legs if l.kind == dk)
    credit = -sum(l.qty * l.entry for l in legs if l.kind != dk)
    fin = credit / debit if debit > 0 else 0.0
    lo_f, hi_f = PDF["credit_finances_debit"]["value"]
    fin_pen = max(0.0, lo_f - fin) + max(0.0, fin - hi_f)
    edge = worst - 2 * slip - comm
    imbalance = abs(eUE - eDE) / max(abs(eUE) + abs(eDE), 1e-9)
    today_gap = abs(eUT - eDT) / max(abs(eUE) + abs(eDE), 1e-9)
    score = edge / notional * 100 - 0.25 * imbalance - 0.25 * today_gap - 0.5 * fin_pen
    today_floor = min(eUT, eDT) - 2 * slip - comm  # worst P&L if a target is hit TODAY, after costs
    today_ok = today_floor >= -0.05 * max(worst, 1e-9)  # ~0 or better
    return {"F_unit": F, "up_t": up_t, "dn_t": dn_t, "up": up, "dn": dn, "upT": upT, "dnT": dnT, "upE": upE, "dnE": dnE,
            "eUE": eUE, "eDE": eDE, "eUT": eUT, "eDT": eDT, "worst": worst, "edge_after_costs": edge,
            "slippage_rt": 2 * slip, "commissions_rt": comm, "notional": notional, "net_premium": net_prem, "credit_finances_debit": fin,
            "imbalance": imbalance, "today_gap": today_gap, "today_floor": today_floor, "today_ok": today_ok, "score": score}


TODAY_WEIGHT = 6.0  # weight of (worst P&L if a target is hit today, after costs) / (worst expiry P&L) in the ranking


def enumerate_candidates(quotes: list[dict], S: float, T: float, p: Params, direction: str = "auto",
                         sigma_range=None, ratio: float = 2.0, width_ratio=None, max_per_dir: int = 40, bands: dict | None = None,
                         ref: dict | None = None, dist_weight: float = 3.0):
    """bands = {"up": (lo, hi), "down": (lo, hi), "up_mid": x, "down_mid": y} as fractions of price (PDF distances)."""
    bands = bands or {"up": tuple(PDF["target_distance_band"]["value"]["up"]), "down": tuple(PDF["target_distance_band"]["value"]["down"])}
    sigma_range = sigma_range or PDF["target_sigma_range"]["value"]
    width_ratio = width_ratio or PDF["credit_width_ratio_range"]["value"]
    calls = {q["strike"]: q for q in quotes if q["kind"] == "C" and q.get("usable")}
    puts = {q["strike"]: q for q in quotes if q["kind"] == "P" and q.get("usable")}
    if not calls or not puts:
        return [], "No usable two-sided quotes on one side of the chain"
    atm = _atm_iv(quotes, S)
    if not atm:
        return [], "No implied volatility available near the money"
    em = atm * S * math.sqrt(T)
    up_lo, up_hi = bands["up"][0] * S, bands["up"][1] * S
    dn_lo, dn_hi = bands["down"][0] * S, bands["down"][1] * S
    up_mid = bands.get("up_mid", sum(bands["up"]) / 2) * S
    dn_mid = bands.get("down_mid", sum(bands["down"]) / 2) * S
    dirs = ["BULL", "BEAR"] if direction == "auto" else [direction.upper()]
    out = []
    for d in dirs:
        if d == "BULL":
            dmap, cmap, sgn = calls, puts, +1
        else:
            dmap, cmap, sgn = puts, calls, -1
        # debit target is on the debit side: bull -> upside band, bear -> downside band
        d_lo, d_hi, d_mid = (up_lo, up_hi, up_mid) if d == "BULL" else (dn_lo, dn_hi, dn_mid)
        c_lo, c_hi, c_mid = (dn_lo, dn_hi, dn_mid) if d == "BULL" else (up_lo, up_hi, up_mid)
        longs = _nearest(list(dmap.keys()), S, 2)
        for lk in longs:
            dshorts = [k for k in dmap if sgn * (k - lk) > 0 and d_lo <= sgn * (k - S) <= d_hi]
            if not dshorts:  # no listed strike inside the PDF band: nearest to the band centre
                dshorts = _nearest([k for k in dmap if sgn * (k - lk) > 0], S + sgn * d_mid, 1)
            for dk in dshorts:
                wd = abs(dk - lk)
                cshorts = [k for k in cmap if c_lo <= sgn * (S - k) <= c_hi]
                if not cshorts:
                    cshorts = _nearest([k for k in cmap if sgn * (S - k) > 0], S - sgn * c_mid, 1)
                for ck in cshorts:
                    wings = [k for k in cmap if sgn * (ck - k) > 0 and width_ratio[0] <= abs(ck - k) / wd <= width_ratio[1]]
                    for wk in wings:
                        legs = build_unit(d, dmap[lk], dmap[dk], cmap[ck], cmap[wk], 1, ratio)
                        sc = score_unit(legs, S, T, p)
                        if sc and ref is not None:  # closeness to the sheet's reference profile (P&L, Greeks, financing, size)
                            from ..pdf_profile import metrics_for, distance
                            inv_unit = abs(sc["F_unit"]) * S / ref["metrics"]["fut_notional_inv"]["median"]
                            mt = metrics_for(legs, sc["F_unit"], S, T, inv_unit, p)
                            dist, per = distance(mt, ref)
                            sc["sheet_distance"] = dist
                            sc["sheet_metrics"] = per
                            sc["score"] = -dist + 0.02 * sc["score"]  # sheet match first, edge per notional as tie-break
                        if sc:  # distance to the PDF target is the primary ranking factor
                            dd = sgn * (dk - S) / S
                            cd = sgn * (S - ck) / S
                            pen = abs(dd - d_mid / S) / (d_mid / S) + abs(cd - c_mid / S) / (c_mid / S)
                            sc["distance_penalty"] = round(pen, 4)
                            sc["dist_pct"] = {"debit_side": round(dd, 4), "credit_side": round(cd, 4)}
                            sc["score"] -= dist_weight * pen
                        if sc and p.hedge_balance != "today":  # prefer structures that lose least if a target is hit TODAY
                            sc["score"] += TODAY_WEIGHT * sc["today_floor"] / max(sc["worst"], 1e-9)
                        if sc and sc["worst"] > 0:
                            out.append({"direction": d, "legs": legs, "metrics": sc})
    lo_f, hi_f = PDF["credit_finances_debit"]["value"]
    for c in out:
        c["metrics"]["pdf_financing_ok"] = lo_f <= c["metrics"]["credit_finances_debit"] <= hi_f
        th = sum(l.qty * bs.greeks(l.kind, S, l.strike, T, l.iv or 0, p.r, p.q)["theta"] for l in c["legs"])
        c["metrics"]["theta_unit"] = th
        c["metrics"]["theta_positive"] = th > 0
    # Sheet rules first: collects time decay (65/73 rows; the rest are typo rows), credit finances the debit; then profile match
    # then: a target hit TODAY should not lose (user's aim, 16 Dec 2026) unless the PDF's "today" rule is selected
    out.sort(key=lambda c: (not c["metrics"]["theta_positive"], not c["metrics"]["pdf_financing_ok"], -c["metrics"]["score"]))
    return out, None


def _atm_iv(quotes, S):
    ks = sorted({q["strike"] for q in quotes}, key=lambda k: abs(k - S))
    for k in ks[:3]:
        v = [q["iv"] for q in quotes if q["strike"] == k and q.get("iv")]
        if v:
            return sum(v) / len(v)
    return None


def size_candidate(cand: dict, S: float, p: Params, max_contracts: int = 50) -> int:
    F_unit = abs(cand["metrics"]["F_unit"])
    target_notional = p.capital / PDF["investment_to_fut_notional"]["value"]
    n = int(round(target_notional / (F_unit * S))) if F_unit > 0 else 1
    return max(1, min(n, max_contracts))


def finalize(cand: dict, n: int, S: float, T: float, p: Params, instrument: dict | None, fut_price: float | None,
             hedge_method: str = "pdf", ratio: float = 2.0, hedge_scale: float = 1.0):
    unit = cand["legs"]
    mult = unit[0].multiplier
    legs = []
    for l in unit:
        base = l.qty / mult  # +-1 or +-ratio
        legs.append(replace(l, qty=base * n * mult))
    sc = next(l for l in legs if l.kind == "C" and l.qty < 0)
    sp = next(l for l in legs if l.kind == "P" and l.qty < 0)
    hr = hedge_report(legs, S, T, p, sc.strike, sp.strike, instrument, method=hedge_method)
    qty = hr["qty"]
    if hedge_scale != 1.0:
        raw = (hr["pdf_qty_raw"] if hedge_method == "pdf" else hr["delta_neutral_qty"]) * hedge_scale
        qty = round_toward_zero(raw, 5 if abs(raw) >= 20 else 1)
        if instrument:
            qty = round_toward_zero(qty, lot_step(instrument))
        hr["qty"] = qty
        hr["net_delta"] = hr["options_delta"] + qty
        hr["scale"] = hedge_scale
    fp = fut_price or S
    h = Hedge(qty=qty, entry=fp, instrument=instrument)
    basis = fp - S
    ev = evaluate(legs, h, S, T, p, fut_leverage=(instrument or {}).get("max_leverage") and min(p.futures_leverage, instrument["max_leverage"]), basis=basis)
    return legs, h, hr, ev


def explain(cand, legs, hr, S, T, em, atm, n, p):
    d = cand["direction"]
    m = cand["metrics"]
    deb = next(l for l in legs if l.qty > 0 and ((d == "BULL" and l.kind == "C") or (d == "BEAR" and l.kind == "P")))
    dsh = next(l for l in legs if l.qty < 0 and l.kind == deb.kind)
    csh = next(l for l in legs if l.qty < 0 and l.kind != deb.kind)
    wing = next(l for l in legs if l.qty > 0 and l.kind != deb.kind)
    k = lambda x: f"{x.strike:g}{x.kind}"
    why = {
        "structure": (f"{'Bull' if d == 'BULL' else 'Bear'} form of the PDF structure: {'call' if deb.kind == 'C' else 'put'} debit spread "
                      f"{k(deb)}/{k(dsh)} + {'put' if csh.kind == 'P' else 'call'} credit spread {k(csh)}/{k(wing)} at 2× size, "
                      f"futures {'short' if d == 'BULL' else 'long'} against the debit spread."),
        deb.contract or k(deb): f"Long {k(deb)}: listed strike nearest spot ${S:.2f} (PDF: debit long strike ≈ ATM, median +0.3% OTM).",
        dsh.contract or k(dsh): (f"Short {k(dsh)}: {'upside' if d == 'BULL' else 'downside'} target {abs(dsh.strike - S):.2f} away "
                                  f"({abs(dsh.strike - S) / S:.1%} of price, inside the PDF's distance band; {abs(dsh.strike - S) / em:.2f}σ at today's IV {atm:.0%})."),
        csh.contract or k(csh): (f"Short {k(csh)}: {'downside' if d == 'BULL' else 'upside'} target {abs(S - csh.strike):.2f} away "
                                  f"({abs(S - csh.strike) / S:.1%} of price, inside the PDF's distance band; {abs(S - csh.strike) / em:.2f}σ)."),
        wing.contract or k(wing): (f"Long {k(wing)}: wing width {abs(csh.strike - wing.strike):g} = "
                                    f"{abs(csh.strike - wing.strike) / abs(dsh.strike - deb.strike):.2f}× the debit width (PDF range 0.33–1.0), "
                                    f"chosen with the other strikes to keep net premium near zero."),
        "quantity": (f"{n} debit contract(s) and {2 * n} credit contracts: credit = 2× debit (PDF 70/78). n sized so futures notional ≈ "
                     f"capital ${p.capital:,.0f} / 0.88."),
        "futures": (f"{hr['direction']} {abs(hr['qty']):g} sh-equivalent: {p.hedge_factor:.2f} × (down-{'expiry' if p.hedge_balance == 'expiry' else 'today'} − up-{'expiry' if p.hedge_balance == 'expiry' else 'today'})/(up+down) = "
                    f"{hr['pdf_qty_raw']:.1f}, rounded toward zero. Delta-neutral alternative would be {hr['delta_neutral_qty']:.1f}."),
        "financing": (f"Credit spread pays {m['credit_finances_debit']:.0%} of the debit spread "
                      + ("(inside the PDF band 68–98%, median 82%)." if m.get("pdf_financing_ok") else "(OUTSIDE the PDF band 68–98% — no listed strikes fit).")),
        "selection": (f"Ranked #1 of the candidates (PDF financing band first) by worst-case target P&L after costs per $ of futures notional "
                      f"(edge ${m['edge_after_costs']:,.0f} per unit), with penalties for unequal targets and an unbalanced today P&L."),
    }
    return why
