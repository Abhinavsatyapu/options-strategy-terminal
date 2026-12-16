"""Futures/perp hedge calculation with full working shown."""
from __future__ import annotations
import math
from . import bs
from .portfolio import Leg, Params, options_pnl
from .pdf_rules import PDF


def round_toward_zero(x: float, step: float) -> float:
    if step <= 0:
        return x
    return math.copysign(math.floor(abs(x) / step + 1e-9) * step, x)


def lot_step(instrument: dict | None) -> float:
    if not instrument:
        return 1.0
    return float(instrument.get("lot_step") or 1.0) * float(instrument.get("unit_shares") or 1.0)


def choose_futures(upT: float, dnT: float, upE: float, dnE: float, up: float, dn: float, p: Params) -> float:
    """Futures per the balance rule (signed shares; hedge factor applied). upT/dnT = option P&L at the targets today,
    upE/dnE = at expiry; up/dn = distances to the targets."""
    tot = up + dn
    if tot <= 0:
        return 0.0
    h = p.hedge_factor
    F_T, F_E = h * (dnT - upT) / tot, h * (dnE - upE) / tot
    if p.hedge_balance == "today":
        return F_T
    if p.hedge_balance == "expiry_exact":
        return F_E

    def gap(F):
        a, b = upE + F * up, dnE - F * dn
        return abs(a - b) / max(abs(a), abs(b), 1e-9)
    tol = max(gap(F_E), p.expiry_tolerance)
    best = F_E  # min(today up, today down) rises steadily from F_E toward F_T: go as far as the expiry tolerance allows
    for i in range(1, 41):
        F = F_E + (F_T - F_E) * i / 40
        if gap(F) > tol + 1e-9:
            break
        best = F
    return best


def pdf_balance_qty(legs: list[Leg], S: float, up_t: float, dn_t: float, T: float, p: Params) -> dict:
    up, dn = up_t - S, S - dn_t
    upT, dnT = options_pnl(legs, up_t, T, p), options_pnl(legs, dn_t, T, p)
    upE, dnE = options_pnl(legs, up_t, 0, p), options_pnl(legs, dn_t, 0, p)
    F = choose_futures(upT, dnT, upE, dnE, up, dn, p)
    return {"up_distance": up, "down_distance": dn, "up_option_today": upT, "down_option_today": dnT,
            "up_option_expiry": upE, "down_option_expiry": dnE,
            "net_up_today": upT + F * up, "net_down_today": dnT - F * dn, "net_up_expiry": upE + F * up, "net_down_expiry": dnE - F * dn,
            "balanced_at": p.hedge_balance, "balance_qty": F / p.hedge_factor if p.hedge_factor else F,
            "factor": p.hedge_factor, "pdf_qty": F}


def hedge_report(legs: list[Leg], S: float, T: float, p: Params, up_t: float, dn_t: float,
                 instrument: dict | None, method: str = "pdf") -> dict:
    steps = []
    rows = []
    total_delta = 0.0
    tg = {"gamma": 0.0, "theta": 0.0, "vega": 0.0}
    for l in legs:
        g = bs.greeks(l.kind, S, l.strike, T, l.iv or 0.0, p.r, p.q)
        pd = l.qty * g["delta"]
        total_delta += pd
        for k in tg:
            tg[k] += l.qty * g[k]
        rows.append({"leg": f"{'Buy' if l.qty > 0 else 'Sell'} {abs(l.contracts):.0f} × {l.strike:g}{l.kind}",
                     "iv": l.iv, "delta_per_share": g["delta"], "qty_shares": l.qty, "position_delta": pd,
                     "gamma": l.qty * g["gamma"], "theta": l.qty * g["theta"], "vega": l.qty * g["vega"]})
    steps.append({"step": 1, "title": "Delta of each option leg", "detail": rows})
    steps.append({"step": 2, "title": "Total options delta", "value": total_delta,
                  "formula": "Σ (signed qty in shares × per-share delta)"})
    steps.append({"step": 3, "title": "Equivalent underlying exposure",
                  "value": total_delta, "detail": f"{'long' if total_delta >= 0 else 'short'} {abs(total_delta):.1f} shares (${abs(total_delta) * S:,.0f} notional)"})
    bal = pdf_balance_qty(legs, S, up_t, dn_t, T, p)
    delta_neutral = -total_delta
    steps.append({"step": 4, "title": "Required futures quantity",
                  "pdf_rule": {"formula": ("expiry P&L at the two targets within "
                                           f"{p.expiry_tolerance:.0%} of each other, moved toward today's balance as far as that allows (× {p.hedge_factor:.2f})"
                                           if p.hedge_balance == "expiry" else
                                           f"{p.hedge_factor:.2f} × (DownOptionPnL_{p.hedge_balance} − UpOptionPnL_{p.hedge_balance}) / (UpDistance + DownDistance)"),
                               "inputs": bal, "value": bal["pdf_qty"]},
                  "delta_neutral": {"formula": "−(total options delta)", "value": delta_neutral},
                  "selected": method})
    raw = bal["pdf_qty"] if method == "pdf" else delta_neutral
    steps.append({"step": 5, "title": "Direction", "value": "LONG" if raw > 0 else "SHORT" if raw < 0 else "NONE",
                  "detail": "Futures sit opposite the debit spread (PDF: 78/78 trades)."})
    pdf_round = PDF["fut_rounding_shares"]["value"] if abs(raw) >= 20 else 1
    adj = round_toward_zero(raw, pdf_round)
    if instrument:
        adj = round_toward_zero(adj, lot_step(instrument))
    steps.append({"step": 6, "title": "Adjusted futures quantity",
                  "value": adj, "detail": f"rounded toward zero to {pdf_round} share(s) (PDF convention)"
                  + (f" and venue lot {lot_step(instrument):g}" if instrument else "")})
    net = total_delta + adj
    steps.append({"step": 7, "title": "Net portfolio delta after hedge", "value": net})
    steps.append({"step": 8, "title": "Residual delta exposure", "value": net,
                  "detail": f"≈ ${net:,.0f} P&L per $1 move in the underlying; ≈ ${net * S * 0.01:,.0f} per 1% move"})
    return {"steps": steps, "options_delta": total_delta, "options_gamma": tg["gamma"], "options_theta": tg["theta"],
            "options_vega": tg["vega"], "pdf_qty_raw": bal["pdf_qty"], "delta_neutral_qty": delta_neutral,
            "selected_method": method, "qty": adj, "net_delta": net,
            "instrument": instrument, "direction": "LONG" if adj > 0 else "SHORT" if adj < 0 else "NONE"}
