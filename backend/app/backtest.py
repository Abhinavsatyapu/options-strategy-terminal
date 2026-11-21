"""Backtest of the PDF methodology on historical option chains (requires Alpha Vantage premium HISTORICAL_OPTIONS).

Entry: on each entry date, build the strategy from that day's chain with the same generator used live.
Exit: hold to expiry; options settle at intrinsic on the expiry close; futures marked to the stock's expiry close.
Limitations (reported with results): no funding, no perp basis, no grid/market-making P&L, mid-price fills plus
half-spread slippage, and only expiries present in the historical chain."""
from __future__ import annotations
from datetime import date, timedelta, datetime
from zoneinfo import ZoneInfo
from .providers import alphavantage as av
from .providers.base import NotEntitled, ProviderError
from . import market
from .engine import strategy as S_, bs
from .engine.portfolio import Params, options_pnl
from .config import settings

ET = ZoneInfo("America/New_York")


async def run(symbol: str, start: str, end: str, dte_min=2, dte_max=9, capital=15000.0, every_days=7) -> dict:
    if not av.enabled():
        return {"available": False, "message": "Backtesting needs ALPHAVANTAGE_API_KEY with HISTORICAL_OPTIONS access."}
    bars = (await market.daily(symbol))["bars"]
    closes = {b["date"]: b["close"] for b in bars}
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    trades, skipped = [], []
    d = d0
    while d <= d1:
        ds = d.isoformat()
        if ds not in closes:
            d += timedelta(days=1)
            continue
        try:
            chain = await av.historical_options(symbol, ds)
        except NotEntitled as e:
            return {"available": False, "message": f"Alpha Vantage key lacks HISTORICAL_OPTIONS: {e}"}
        except ProviderError as e:
            skipped.append({"date": ds, "reason": str(e)})
            d += timedelta(days=every_days)
            continue
        S = closes[ds]
        exps = sorted({q["expiry"] for q in chain if q["expiry"]})
        exp = next((e for e in exps if dte_min <= (date.fromisoformat(e) - d).days <= dte_max), None)
        if not exp or exp not in closes:
            skipped.append({"date": ds, "reason": "no expiry in DTE window with a known close"})
            d += timedelta(days=every_days)
            continue
        T = (date.fromisoformat(exp) - d).days / 365
        qs = [q for q in chain if q["expiry"] == exp]
        for q in qs:
            q["usable"] = q.get("bid") is not None and q.get("ask") is not None and q["ask"] > 0 and q["ask"] >= q["bid"]
            if q["usable"] and not q.get("iv") and q.get("mid"):
                q["iv"] = bs.implied_vol(q["kind"], q["mid"], S, q["strike"], T, settings.risk_free)
            q["usable"] = q["usable"] and bool(q.get("iv"))
        p = Params(capital=capital)
        cands, err = S_.enumerate_candidates(qs, S, T, p)
        if not cands:
            skipped.append({"date": ds, "reason": err or "no PDF-valid candidate"})
            d += timedelta(days=every_days)
            continue
        n = S_.size_candidate(cands[0], S, p)
        legs, h, hr, ev = S_.finalize(cands[0], n, S, T, p, None, S)
        Sx = closes[exp]
        opt = options_pnl(legs, Sx, 0, p)
        fut = h.qty * (Sx - S)
        costs = ev["fees"]["option_commissions_open"] + ev["fees"]["half_spread_slippage_open"]
        trades.append({"entry": ds, "expiry": exp, "spot": S, "exit_spot": Sx, "direction": cands[0]["direction"],
                       "legs": [f"{'+' if l.qty > 0 else '−'}{abs(l.contracts):g} {l.strike:g}{l.kind}" for l in legs],
                       "futures_qty": h.qty, "options_pnl": opt, "futures_pnl": fut, "costs": costs, "net": opt + fut - costs,
                       "planned_up": ev["targets"]["est_up_net_expiry"], "planned_down": ev["targets"]["est_down_net_expiry"]})
        d += timedelta(days=every_days)
    nets = [t["net"] for t in trades]
    eq, peak, mdd = 0, 0, 0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    return {"available": True, "symbol": symbol.upper(), "trades": trades, "skipped": skipped,
            "stats": {"n": len(nets), "total": sum(nets), "win_rate": sum(x > 0 for x in nets) / len(nets) if nets else None,
                      "avg": sum(nets) / len(nets) if nets else None, "worst": min(nets) if nets else None,
                      "best": max(nets) if nets else None, "max_drawdown": mdd},
            "limitations": __doc__.split("Limitations")[1].strip() if "Limitations" in __doc__ else ""}
