"""Portfolio evaluation: Greeks, PDF-style target P&L, expiry payoff, MTM scenarios, break-evens, max P/L, margin, fees.

Quantities are in SHARES (signed): +100 = long 1 standard contract. This matches the PDF sheet.
"""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
import math
from . import bs
from .pdf_rules import PDF

@dataclass
class Leg:
    kind: str                 # "C" | "P"
    strike: float
    qty: float                # signed shares
    entry: float              # per-share premium used as entry (mid unless overridden)
    iv: float | None = None   # leg implied vol (decimal)
    bid: float | None = None
    ask: float | None = None
    multiplier: int = 100
    contract: str | None = None
    quote_time: str | None = None

    @property
    def contracts(self) -> float:
        return self.qty / self.multiplier

    def natural(self) -> float | None:
        """Executable price: pay the ask to buy, receive the bid to sell."""
        if self.qty > 0:
            return self.ask
        return self.bid


@dataclass
class Hedge:
    qty: float = 0.0          # signed shares-equivalent (perp units × unit_size)
    entry: float = 0.0        # futures/perp entry price
    instrument: dict | None = None


@dataclass
class Params:
    r: float = 0.04
    q: float = 0.0
    commission_per_contract: float = 0.65
    perp_fee_rate: float = 0.00045      # taker, per side
    mm_reserve: float = -50.0           # PDF "TOTAL MM LOSS" (negative)
    futures_leverage: float = 5.0
    capital: float = 15000.0
    hedge_factor: float = 0.95          # PDF value; the live generator uses the backtest-adopted value (service.ADOPTED)
    hedge_balance: str = "expiry"       # "expiry" (default, user's aim 16 Dec 2026): P&L at the two targets about equal AT
                                        # EXPIRY (within expiry_tolerance), and within that the futures are moved toward
                                        # today's balance so a target hit TODAY loses as little as possible;
                                        # "expiry_exact" = exactly equal at expiry; "today" = the PDF's rule (equal today)
    expiry_tolerance: float = 0.15      # allowed up/down gap at expiry, as a fraction of the larger side

    def balance_T(self, T: float) -> float:
        return 0.0 if self.hedge_balance == "expiry" else T


def option_value(leg: Leg, S: float, T: float, r: float, q: float) -> float:
    if T <= 0:
        return bs.intrinsic(leg.kind, S, leg.strike)
    sig = leg.iv if leg.iv and leg.iv > 0 else None
    if sig is None:
        return bs.intrinsic(leg.kind, S, leg.strike)
    return bs.price(leg.kind, S, leg.strike, T, sig, r, q)


def options_pnl(legs: list[Leg], S: float, T: float, p: Params) -> float:
    return sum(l.qty * (option_value(l, S, T, p.r, p.q) - l.entry) for l in legs)


def futures_pnl(h: Hedge, S_fut: float) -> float:
    return h.qty * (S_fut - h.entry)


def total_pnl(legs, h, S, T, p, basis: float = 0.0):
    return options_pnl(legs, S, T, p) + futures_pnl(h, S + basis)


def net_premium(legs: list[Leg], price_fn=lambda l: l.entry) -> float:
    """Positive = net credit received, negative = net debit paid."""
    tot = 0.0
    for l in legs:
        px = price_fn(l)
        if px is None:
            return float("nan")
        tot += -l.qty * px
    return tot


def portfolio_greeks(legs: list[Leg], h: Hedge, S: float, T: float, p: Params) -> dict:
    rows, tot = [], {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    for l in legs:
        g = bs.greeks(l.kind, S, l.strike, T, l.iv or 0.0, p.r, p.q)
        pos = {k: v * l.qty for k, v in g.items()}
        rows.append({"kind": l.kind, "strike": l.strike, "qty": l.qty, "per_share": g, "position": pos})
        for k in tot:
            tot[k] += pos[k]
    opt = dict(tot)
    net = dict(tot)
    net["delta"] += h.qty
    return {"legs": rows, "options": opt, "futures": {"delta": h.qty, "gamma": 0, "theta": 0, "vega": 0}, "net": net}


def expiry_curve(legs, h, S0, p, lo=0.6, hi=1.4, n=241, basis=0.0):
    xs = [S0 * (lo + (hi - lo) * i / (n - 1)) for i in range(n)]
    return [{"S": x, "options": options_pnl(legs, x, 0, p), "futures": futures_pnl(h, x + basis),
             "total": options_pnl(legs, x, 0, p) + futures_pnl(h, x + basis)} for x in xs]


def mtm_curve(legs, h, S0, T, p, lo=0.85, hi=1.15, n=121, basis=0.0):
    xs = [S0 * (lo + (hi - lo) * i / (n - 1)) for i in range(n)]
    return [{"S": x, "options": options_pnl(legs, x, T, p), "futures": futures_pnl(h, x + basis),
             "total": options_pnl(legs, x, T, p) + futures_pnl(h, x + basis)} for x in xs]


def breakevens(curve: list[dict], key="total") -> list[float]:
    out = []
    for a, b in zip(curve, curve[1:]):
        ya, yb = a[key], b[key]
        if ya == 0:
            out.append(a["S"])
        elif ya * yb < 0:
            out.append(a["S"] + (b["S"] - a["S"]) * (-ya) / (yb - ya))
    return [round(x, 2) for x in out]


def tail_slopes(legs, h):
    """dP/dS at expiry for S above every strike and below every strike."""
    up = sum(l.qty for l in legs if l.kind == "C") + h.qty
    down = -sum(l.qty for l in legs if l.kind == "P") + h.qty  # dP/dS below all strikes
    return up, down


def max_profit_loss(legs, h, S0, p, basis=0.0):
    strikes = sorted({l.strike for l in legs})
    pts = set(strikes) | {0.0, S0 * 0.5, S0 * 1.5}
    vals = {x: options_pnl(legs, x, 0, p) + futures_pnl(h, x + basis) for x in pts}
    up_slope, down_slope = tail_slopes(legs, h)
    hi_k = max(strikes)
    mx = max(vals.values()); mn = min(vals.values())
    unbounded_profit = up_slope > 1e-9
    unbounded_loss = up_slope < -1e-9
    return {
        "max_profit": None if unbounded_profit else mx,
        "max_loss": None if unbounded_loss else mn,
        "max_profit_in_range": mx, "max_loss_in_range": mn,
        "unbounded_profit_upside": unbounded_profit,
        "unbounded_loss_upside": unbounded_loss,
        "upside_slope_per_$": up_slope, "downside_slope_per_$": down_slope,
        "loss_at_zero": vals[0.0],
        "range_checked": [round(S0 * 0.5, 2), round(S0 * 1.5, 2)],
        "downside_loss_to_zero": down_slope > 1e-9,
        "note": ("Loss grows without limit above $%.2f (net short %.0f shares)" % (hi_k, -up_slope)) if unbounded_loss
                else ("Loss grows as price falls below $%.2f (net long %.0f shares); worst case at $0 = $%.0f" % (min(strikes), down_slope, vals[0.0]))
                if down_slope > 1e-9 else None,
    }


def margin_estimate(legs: list[Leg], h: Hedge, p: Params, fut_leverage: float | None = None) -> dict:
    """Reg-T style estimate for defined-risk verticals + futures initial margin (notional / leverage)."""
    calls = sorted([l for l in legs if l.kind == "C"], key=lambda l: l.strike)
    puts = sorted([l for l in legs if l.kind == "P"], key=lambda l: l.strike)
    opt_req = 0.0
    detail = []
    for grp, kind in ((calls, "C"), (puts, "P")):
        shorts = [l for l in grp if l.qty < 0]
        longs = [l for l in grp if l.qty > 0]
        debit = sum(l.qty * l.entry for l in longs)
        credit = sum(-l.qty * l.entry for l in shorts)
        short_q = sum(-l.qty for l in shorts)
        long_q = sum(l.qty for l in longs)
        if short_q == 0:
            req = debit
            detail.append({"group": kind, "type": "long", "requirement": req})
        else:
            # width-based requirement on the covered quantity, naked remainder at 20% rule
            ks, kl = shorts[0].strike, longs[0].strike if longs else None
            covered = min(short_q, long_q)
            width = abs(ks - kl) if kl is not None else 0
            is_credit = (kind == "C" and kl is not None and kl > ks) or (kind == "P" and kl is not None and kl < ks)
            if is_credit:
                req = covered * width - (credit - debit)
            else:
                req = max(debit - credit, 0.0)
            naked = max(short_q - long_q, 0)
            if naked:
                req += naked * 0.20 * shorts[0].strike
            detail.append({"group": kind, "type": "credit" if is_credit else "debit", "covered_shares": covered,
                           "naked_shares": naked, "width": width, "requirement": max(req, 0.0)})
            req = max(req, 0.0)
        opt_req += req
    lev = fut_leverage or p.futures_leverage
    fut_notional = abs(h.qty) * (h.entry or 0)
    fut_req = fut_notional / lev if lev else fut_notional
    return {"options": opt_req, "options_detail": detail, "futures_notional": fut_notional,
            "futures_leverage": lev, "futures": fut_req, "total": opt_req + fut_req}


def fees(legs: list[Leg], h: Hedge, p: Params) -> dict:
    contracts = sum(abs(l.contracts) for l in legs)
    opt = contracts * p.commission_per_contract
    fut = abs(h.qty) * (h.entry or 0) * p.perp_fee_rate
    slip = 0.0
    for l in legs:
        if l.bid is not None and l.ask is not None:
            slip += abs(l.qty) * max(l.ask - l.bid, 0) / 2
    return {"option_commissions_open": opt, "option_commissions_roundtrip": 2 * opt,
            "futures_fees_open": fut, "futures_fees_roundtrip": 2 * fut,
            "half_spread_slippage_open": slip, "total_open": opt + fut + slip,
            "total_roundtrip_est": 2 * (opt + fut) + 2 * slip}


def pdf_targets(legs: list[Leg], h: Hedge, S0: float, T: float, p: Params, basis=0.0) -> dict:
    """Reproduce the sheet's columns: up/down distance = distance to the short call / short put strike."""
    sc = [l for l in legs if l.kind == "C" and l.qty < 0]
    sp = [l for l in legs if l.kind == "P" and l.qty < 0]
    up_t = sc[0].strike if sc else S0
    dn_t = sp[0].strike if sp else S0
    up, dn = up_t - S0, S0 - dn_t
    upT, dnT = options_pnl(legs, up_t, T, p), options_pnl(legs, dn_t, T, p)
    upE, dnE = options_pnl(legs, up_t, 0, p), options_pnl(legs, dn_t, 0, p)
    upF, dnF = h.qty * up, -h.qty * dn
    m = p.mm_reserve
    return {"up_target": up_t, "down_target": dn_t, "up_distance": up, "down_distance": dn,
            "up_option_today": upT, "down_option_today": dnT, "up_option_expiry": upE, "down_option_expiry": dnE,
            "up_fut": upF, "down_fut": dnF, "mm_reserve": m,
            "est_up_net_today": upT + upF + m, "est_down_net_today": dnT + dnF + m,
            "est_up_net_expiry": upE + upF + m, "est_down_net_expiry": dnE + dnF + m}


def scenarios(legs, h, S0, T, p, pcts=(-3, -2, -1, 0, 1, 2, 3), extra: dict | None = None, basis=0.0):
    rows = []
    pts = [(f"{x:+d}%" if x else "Current", S0 * (1 + x / 100)) for x in pcts]
    for k, v in (extra or {}).items():
        pts.append((k, v))
    for label, S in pts:
        o_now = options_pnl(legs, S, T, p)
        o_exp = options_pnl(legs, S, 0, p)
        f = futures_pnl(h, S + basis)
        rows.append({"label": label, "S": S, "options_today": o_now, "futures": f, "total_today": o_now + f,
                     "options_expiry": o_exp, "total_expiry": o_exp + f})
    return rows


def evaluate(legs: list[Leg], h: Hedge, S0: float, T: float, p: Params, fut_leverage=None, basis=0.0) -> dict:
    mid_prem = net_premium(legs)
    nat_prem = net_premium(legs, lambda l: l.natural())
    g = portfolio_greeks(legs, h, S0, T, p)
    exp_curve = expiry_curve(legs, h, S0, p, basis=basis)
    mtm = mtm_curve(legs, h, S0, T, p, basis=basis)
    mpl = max_profit_loss(legs, h, S0, p, basis=basis)
    tg = pdf_targets(legs, h, S0, T, p, basis=basis)
    marg = margin_estimate(legs, h, p, fut_leverage)
    fe = fees(legs, h, p)
    rr = None
    if mpl["max_profit_in_range"] and mpl["max_loss_in_range"] < 0:
        rr = mpl["max_profit_in_range"] / abs(mpl["max_loss_in_range"])
    # current MTM at entry: options at mid vs entry
    cur_mid = sum(l.qty * (((l.bid + l.ask) / 2 if l.bid is not None and l.ask is not None else l.entry) - l.entry) for l in legs)
    cur_exec = 0.0
    for l in legs:  # mark to the price you could close at
        close_px = (l.bid if l.qty > 0 else l.ask)
        cur_exec += l.qty * ((close_px if close_px is not None else l.entry) - l.entry)
    return {
        "net_premium_mid": mid_prem, "net_premium_natural": nat_prem,
        "greeks": g, "targets": tg, "max": mpl, "risk_reward_in_range": rr,
        "breakevens_expiry": breakevens(exp_curve), "breakevens_today": breakevens(mtm),
        "expiry_curve": exp_curve, "mtm_curve": mtm,
        "scenarios": scenarios(legs, h, S0, T, p, extra={"PDF up target": tg["up_target"], "PDF down target": tg["down_target"]}, basis=basis),
        "margin": marg, "fees": fe,
        "current_pnl": {"theoretical_mid": cur_mid, "executable": cur_exec, "fees_open": fe["total_open"],
                         "net_executable_after_fees": cur_exec - fe["option_commissions_open"] - fe["futures_fees_open"]},
    }


def legs_to_dict(legs):
    return [asdict(l) | {"contracts": l.contracts} for l in legs]
