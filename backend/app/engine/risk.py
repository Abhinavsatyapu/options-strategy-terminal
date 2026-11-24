"""Quote validation and strategy-level risk checks."""
from __future__ import annotations
from datetime import datetime, timezone


DEFAULT_LIMITS = {
    "max_spread_pct": 0.35,       # (ask-bid)/mid
    "max_spread_abs_floor": 0.10,  # always allow spreads up to $0.10
    "unusable_spread_pct": 0.60,   # only quotes wider than this (or $0.25) are dropped; between the two it is a warning
    "unusable_spread_abs": 0.25,   # cheap 5-8% OTM weeklies (the PDF's strikes) often quote $0.10-0.20 wide
    "min_open_interest": 10,
    "max_quote_age_sec_realtime": 120,
    "max_quote_age_sec_delayed": 3600,
    "max_margin_to_capital": 1.5,
    "max_loss_to_capital": 0.35,
}


def quote_issues(q: dict, delayed: bool, now: datetime | None = None, limits=DEFAULT_LIMITS) -> list[str]:
    """Returns a list of reasons a quote should not be used. Empty list = usable."""
    out = []
    bid, ask = q.get("bid"), q.get("ask")
    if bid is None or ask is None:
        out.append("missing bid/ask")
        return out
    if ask <= 0:
        out.append("no ask")
    if bid < 0 or ask < bid:
        out.append("crossed/invalid quote")
    mid = (bid + ask) / 2
    if mid > 0:
        spread = ask - bid
        if spread > max(limits.get("unusable_spread_abs", 0.25), limits.get("unusable_spread_pct", 0.6) * mid):
            out.append(f"wide spread {spread:.2f} ({spread / mid:.0%} of mid)")
        elif spread > max(limits["max_spread_abs_floor"], limits["max_spread_pct"] * mid):
            out.append(f"warn: spread {spread:.2f} ({spread / mid:.0%} of mid) is wide — cost is counted at bid/ask")
    if q.get("multiplier", 100) != 100:
        out.append(f"non-standard multiplier {q.get('multiplier')}")
    qt = q.get("quote_time")
    if qt:
        try:
            t = datetime.fromisoformat(qt.replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            age = ((now or datetime.now(timezone.utc)) - t).total_seconds()
            lim = limits["max_quote_age_sec_delayed"] if delayed else limits["max_quote_age_sec_realtime"]
            q["age_sec"] = age
            if age > lim:
                out.append(f"stale quote ({age / 60:.0f} min old)")
        except Exception:
            pass
    return out


def strategy_checks(legs, hedge, ev: dict, capital: float, hedge_available: bool, events: list[dict],
                    expiry: str, delayed: bool, limits=DEFAULT_LIMITS) -> list[dict]:
    chk = []

    def add(level, code, msg):
        chk.append({"level": level, "code": code, "message": msg})

    # naked short exposure
    for kind in ("C", "P"):
        short = -sum(l.qty for l in legs if l.kind == kind and l.qty < 0)
        long = sum(l.qty for l in legs if l.kind == kind and l.qty > 0)
        if short > long:
            add("error", "NAKED", f"{short - long:.0f} short {kind} shares are not covered by long {kind}s")
    if len(legs) != 4:
        add("error", "LEG_COUNT", f"Expected 4 option legs, got {len(legs)}")
    for l in legs:
        if l.qty == 0 or abs(l.qty) % l.multiplier:
            add("error", "QTY", f"{l.kind}{l.strike}: quantity {l.qty} is not a whole number of contracts")
        if l.multiplier != 100:
            add("warn", "MULT", f"{l.kind}{l.strike}: multiplier {l.multiplier} (adjusted contract?)")
        if l.bid is None or l.ask is None:
            add("error", "QUOTE", f"{l.kind}{l.strike}: no live bid/ask")
    if not hedge_available:
        add("error", "NO_HEDGE", "No listed perpetual/future found for this ticker. Futures hedge cannot be executed.")
    if hedge_available and hedge.instrument and not str(hedge.instrument.get("venue", "")).startswith("Hyperliquid"):
        add("warn", "VENUE", f"Hyperliquid has no market for this ticker; hedge priced on {hedge.instrument.get('venue')}.")
    net_delta = ev["greeks"]["net"]["delta"]
    opt_delta = ev["greeks"]["options"]["delta"]
    if abs(opt_delta) > 1 and abs(net_delta) > 0.5 * abs(opt_delta):
        add("warn", "UNDERHEDGED", f"Net delta {net_delta:.0f} sh is >50% of option delta {opt_delta:.0f} sh")
    m = ev["max"]
    if m["unbounded_loss_upside"] or m.get("downside_loss_to_zero"):
        add("warn", "TAIL", m["note"])
    if m["max_loss_in_range"] < -limits["max_loss_to_capital"] * capital:
        add("warn", "MAXLOSS", f"Worst expiry loss in ±50% range −${abs(m['max_loss_in_range']):,.0f} exceeds {limits['max_loss_to_capital']:.0%} of capital")
    if ev["margin"]["total"] > limits["max_margin_to_capital"] * capital:
        add("warn", "MARGIN", f"Estimated margin ${ev['margin']['total']:,.0f} exceeds {limits['max_margin_to_capital']:.0%} of capital ${capital:,.0f}")
    for e in events:
        add("warn", "EVENT", f"{e.get('type', 'Event')} on {e.get('date')} falls before expiry {expiry}")
    if delayed:
        add("warn", "DELAYED", "Option quotes are delayed; P&L is indicative, not executable.")
    t = ev["targets"]
    if min(t["est_up_net_expiry"], t["est_down_net_expiry"]) <= 0:
        add("warn", "TARGET", "One of the PDF target scenarios loses money at expiry.")
    if ev["net_premium_natural"] != ev["net_premium_natural"]:
        add("warn", "NATURAL", "Executable premium unknown (missing bid/ask).")
    return chk
