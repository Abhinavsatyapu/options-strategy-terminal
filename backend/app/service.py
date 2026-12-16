"""Strategy generation service: live data -> PDF methodology -> report."""
from __future__ import annotations
import asyncio
import math
from dataclasses import asdict, replace
from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo
from . import market
from .config import settings
from .engine import analytics, strategy as S_, bs
from .engine.portfolio import Leg, Hedge, Params, evaluate, legs_to_dict
from .engine.hedge import hedge_report, round_toward_zero, lot_step
from .engine.risk import strategy_checks
from .engine.pdf_rules import PDF, default_mm_reserve, nice_basket_distance
from . import decision as D

ET = ZoneInfo("America/New_York")
import json as _json
from pathlib import Path as _Path
# Adopted strategy = the backtest variant with the best total P&L (tie-break: smaller max drawdown), re-chosen after every
# backtest run (user instruction 2026-11-28: "adopt to better PNL"). Default until the boot backtest finishes = 27 Nov result.
ADOPTED = {"key": "M", "variant": "M", "dist": "pdf", "hedge_factor": 0.96, "exit": "unwind at short-strike touch",
           "total": -13587, "max_drawdown": -34472, "source": "27 Nov 2026 backtest (default until today's run finishes)",
           "candidates": []}
DIST_LABEL = {"pdf": "current rule (PDF distance by days to expiry, downside = upside)",
              "sigma": "old rule (0.5–1.25σ of the expected move)"}


def _variant_of(key):
    """'old:A@0.97' -> ('sigma', 'A', 0.97); 'M' -> ('pdf', 'M', None)."""
    dist = "sigma" if key.startswith("old:") else "pdf"
    k = key[4:] if dist == "sigma" else key
    v, _, h = k.partition("@")
    return dist, v, (float(h) if h else None)


def adopt_from(configs: dict, min_trades=100):
    """configs: {key: {"overall": stats}} with old-rule keys prefixed 'old:'. Picks best total P&L, then smaller drawdown.
    C (credit 1.5x debit) is excluded: rejected by the user's sizing rule (3 call / 6 put lots)."""
    rows = []
    for k, c in configs.items():
        o = c.get("overall") or {}
        dist, v, h = _variant_of(k)
        if v == "C" or (o.get("trades") or 0) < min_trades:
            continue
        rows.append({"key": k, "dist": dist, "variant": v, "hedge_factor": h or 0.96, "total": o["total"],
                     "max_drawdown": o["max_drawdown"], "win_rate": o["win_rate"], "sharpe": o.get("sharpe"), "trades": o["trades"]})
    if not rows:
        return None
    rows.sort(key=lambda r: (-r["total"], -r["max_drawdown"]))
    # near-ties on P&L (within 10% of the best, or $2,500) go to the smallest max drawdown
    tol = max(2500.0, abs(rows[0]["total"]) * 0.10)
    near = [r for r in rows if rows[0]["total"] - r["total"] <= tol]
    b = max(near, key=lambda r: (r["max_drawdown"], r["total"]))
    rows.remove(b); rows.insert(0, b)
    ADOPTED.update({k: b[k] for k in ("key", "variant", "dist", "hedge_factor", "total", "max_drawdown")})
    ADOPTED.update(source=f"backtest run {datetime.now(timezone.utc).date().isoformat()}: best total P&L of {len(rows)} variants "
                          "(within 10% of the best P&L, the smaller drawdown wins)",
                   profitable=b["total"] > 0, candidates=rows[:12])
    return b


def sigma_window(em_frac, rm):
    """The old distance rule, kept so the backtest can compare it and adopt it if it wins."""
    win = {"up": (0.5 * em_frac, 1.25 * em_frac), "down": (0.5 * em_frac, 1.25 * em_frac),
           "up_mid": rm["up_sigma"]["median"] * em_frac, "down_mid": rm["down_sigma"]["median"] * em_frac}
    bands = {"source": "old rule: 0.5–1.25σ of the expected move (adopted because it won the backtest)", "dte": None,
             "up_target_pct": win["up_mid"], "down_target_pct": win["down_mid"],
             "up_band_pct": [round(x, 4) for x in win["up"]], "down_band_pct": [round(x, 4) for x in win["down"]],
             "up_sigma": rm["up_sigma"]["median"], "down_sigma": rm["down_sigma"]["median"], "rule": "sigma window"}
    return win, bands
PROFILES = _json.loads((_Path(__file__).parent / "data" / "ticker_profiles.json").read_text())


# Short-strike distance rule, fitted on the PDF's 79 rows (distance ÷ entry price vs days to expiry; corr 0.55 with sqrt(DTE)):
#   up = 3.26% + 1.65%·sqrt(DTE)   down = 3.84% + 1.23%·sqrt(DTE)   (3d: 6.1%/6.0%, 7d: 7.6%/7.1%)
# A ticker the sheet traded >=3 times scales that by its own median ratio (actual / fitted).
PDF_DIST_FIT = {"up": (0.0326, 0.0165), "down": (0.0384, 0.0123)}
PDF_DIST_MULT = {"BE": (1.114, 1.076), "CRCL": (1.038, 1.146), "CRWV": (0.856, 1.192), "HOOD": (0.973, 0.788),
                 "MSTR": (0.653, 0.708), "NBIS": (1.298, 1.076), "PLTR": (0.746, 0.972), "SPCX": (0.814, 0.793)}


def distance_window(symbol, em_frac, T):
    """Where the two short strikes go: % of price by days to expiry, as fitted on the PDF (see above).
    Returns (window for the candidate search, bands for the report)."""
    dte = max(1.0, T * 365)
    up_mid = PDF_DIST_FIT["up"][0] + PDF_DIST_FIT["up"][1] * math.sqrt(dte)
    dn_mid = PDF_DIST_FIT["down"][0] + PDF_DIST_FIT["down"][1] * math.sqrt(dte)
    mu, md = PDF_DIST_MULT.get((symbol or "").upper(), (1.0, 1.0))
    up_mid, dn_mid = up_mid * mu, dn_mid * md
    src = (f"{symbol}: PDF fit for {dte:.1f} days × this ticker's own factor ({mu:.2f} up / {md:.2f} down)"
           if (symbol or "").upper() in PDF_DIST_MULT else f"PDF fit for {dte:.1f} days to expiry (all 79 trades)")
    win = {"up": (0.85 * up_mid, 1.25 * up_mid), "down": (0.85 * dn_mid, 1.25 * dn_mid), "up_mid": up_mid, "down_mid": dn_mid}
    bands = {"source": src, "dte": round(dte, 1), "up_target_pct": up_mid, "down_target_pct": dn_mid,
             "up_band_pct": [round(x, 4) for x in win["up"]], "down_band_pct": [round(x, 4) for x in win["down"]],
             "up_sigma": up_mid / em_frac if em_frac else None, "down_sigma": dn_mid / em_frac if em_frac else None,
             "rule": "PDF-extracted: short strikes by % of price, wider for longer expiries (fitted on the sheet's 79 trades)"}
    return win, bands


# PDF: the credit side (puts in the bull form, calls in the bear form) sat closer than the debit side —
# bull dn/up median 0.80 (middle half 0.70-0.85, 49 trades); bear up/dn median 0.80. Wider credit side earned more at that
# target (corr 0.49). Modes: "pdf" keeps the fitted distance; "wide" = 0.90x the debit side (top of the PDF's range);
# "match" = same distance as the debit side (user choice 2026-11-25).
CREDIT_RATIO = {"pdf": None, "wide": 0.90, "match": 1.00}


def credit_side_distance(win, bands, direction, mode):
    ratio = CREDIT_RATIO.get(mode)
    deb, cred = ("up", "down") if direction == "BULL" else ("down", "up")
    bands = dict(bands, credit_mode=mode, credit_side=cred)
    if ratio is None:
        return win, bands
    want = max(win[f"{cred}_mid"], ratio * win[f"{deb}_mid"])
    win = dict(win, **{f"{cred}_mid": want, cred: (0.9 * want, 1.1 * want)})
    bands[f"{cred}_target_pct"] = want
    bands[f"{cred}_band_pct"] = [round(0.9 * want, 4), round(1.1 * want, 4)]
    bands["source"] = bands["source"] + f"; {'down' if cred == 'down' else 'up'}side set to {ratio:.0%} of the {deb}side distance ({mode})"
    return win, bands


def years_to_expiry(expiry: str, now: datetime | None = None) -> float:
    now = now or datetime.now(timezone.utc)
    y, m, d = map(int, expiry.split("-"))
    exp = datetime(y, m, d, 16, 0, tzinfo=ET)
    return max((exp - now).total_seconds() / (365 * 86400), 1 / (365 * 24))


def _clean(o):
    """Make floats JSON-safe (NaN/inf -> None) recursively."""
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else o
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


async def gather_market(symbol: str, expiry: str):
    symbol = symbol.upper()
    spot_task = asyncio.create_task(market.spot(symbol))
    bars_task = asyncio.create_task(market.daily(symbol))
    ev_task = asyncio.create_task(market.events(symbol, expiry))
    sp = await spot_task
    oc = await market.options_all(symbol)
    # reference price: Hyperliquid live perp mid when listed (market.spot), else the chain's own underlying
    chain_spot = sp["price"] if sp.get("source") == "hyperliquid_perp" else (oc.get("spot") or sp["price"])
    T = years_to_expiry(expiry)
    ch = await market.chain(symbol, expiry, chain_spot, T)
    hedges_task = asyncio.create_task(market.hedges(symbol, sp.get("stock_price") or sp["price"]))
    bars, events, hedges = await bars_task, await ev_task, await hedges_task
    return {"symbol": symbol, "spot": sp, "chain_spot": chain_spot, "T": T, "chain": ch, "bars": bars, "events": events, "hedges": hedges}


def _params(opts: dict, S: float, symbol: str | None = None) -> Params:
    prof = PROFILES.get((symbol or "").upper()) or {}
    cap = opts.get("capital") or prof.get("investment") or 15000
    mm = opts.get("mm_reserve")
    if mm in (None, ""):
        mm = prof.get("mm_reserve")
    return Params(r=settings.risk_free, capital=float(cap),
                  commission_per_contract=float(opts.get("commission", 0.65)),
                  perp_fee_rate=float(opts.get("perp_fee_rate", 0.00045)),
                  mm_reserve=float(mm) if mm not in (None, "") else default_mm_reserve(S),
                  futures_leverage=float(opts.get("futures_leverage", 5)),
                  hedge_factor=float(opts.get("hedge_factor") or ADOPTED["hedge_factor"]),
                  hedge_balance=(lambda v: v if v in ("today", "expiry_exact") else "expiry")(str(opts.get("hedge_balance") or "").lower()))


def _window_loss(ev, S, em, k=2.0):
    lo, hi = S - k * em, S + k * em
    pts = [p for p in ev["expiry_curve"] if lo <= p["S"] <= hi]
    return min((p["total"] for p in pts), default=None)


def _config_summary(name, label, legs, hr, ev, S, em, capital, hedge_available):
    t = ev["targets"]
    wl = _window_loss(ev, S, em)
    worst_t = min(t["est_up_net_expiry"], t["est_down_net_expiry"])
    od = hr["options_delta"]
    eff = 1 - abs(hr["net_delta"]) / abs(od) if abs(od) > 1e-9 else None
    marg = ev["margin"]["total"]
    score = (worst_t + 0.5 * (wl if wl is not None else 0)) / max(marg, 1) * 100
    sc = next((l.strike for l in legs if l.kind == "C" and l.qty < 0), None)
    sp = next((l.strike for l in legs if l.kind == "P" and l.qty < 0), None)
    return {"id": name, "label": label, "short_call_pct": sc / S - 1 if sc else None, "short_put_pct": 1 - sp / S if sp else None,
            "debit_lots": max((abs(l.contracts) for l in legs), default=0) / 2 if legs else 0,
            "legs": [f"{'+' if l.qty > 0 else '−'}{abs(l.contracts):g} {l.strike:g}{l.kind}" for l in legs],
            "futures_qty": hr["qty"], "net_premium": ev["net_premium_mid"], "net_premium_natural": ev["net_premium_natural"],
            "capital_required": marg, "greeks": ev["greeks"]["net"],
            "up_expiry_net": t["est_up_net_expiry"], "down_expiry_net": t["est_down_net_expiry"],
            "up_today_net": t["est_up_net_today"], "down_today_net": t["est_down_net_today"],
            "max_profit": ev["max"]["max_profit"], "max_loss": ev["max"]["max_loss"],
            "max_loss_in_range": ev["max"]["max_loss_in_range"], "loss_within_2sigma": wl,
            "unbounded_loss": ev["max"]["unbounded_loss_upside"], "risk_reward": ev["risk_reward_in_range"],
            "hedge_efficiency": eff, "score": score,
            "score_formula": "(min(up,down expiry net) + 0.5 × worst P&L within ±2σ at expiry) / capital required × 100"}


def _ml_block(m, ana, T, comps, picks):
    """Win probability from the walk-forward-tested model for the recommended picks (only if it passed its release gate)."""
    from . import ml
    out = {"summary": ml.summary(), "predictions": {}}
    try:
        bars = (m.get("bars") or {}).get("bars") or []
        rv20 = ml._rv([b["close"] for b in bars], 20)
        ivrv = (ana.get("atm_iv") or 0) / rv20 if rv20 else None
        mf = ml.market_features(bars, ivrv, T * 365)
        role = {"M": "M", "A": "A@0.96", "D2": "D2"}
        for c in comps:
            v = "BEST" if c["id"] == picks.get("best_score") else role.get(c["id"])
            if not v:
                continue
            v = ("old:" if ADOPTED.get("dist") == "sigma" else "") + v
            p = ml.predict(mf, v, c.get("short_call_pct"), c.get("short_put_pct"), c.get("futures_qty"), max(1, round(c.get("debit_lots") or 1)))
            if p is not None:
                out["predictions"][c["id"]] = round(p, 3)
        if out["predictions"]:
            import logging
            logging.getLogger("uvicorn.error").info("MLPRED %s %s %s", m["symbol"], out["summary"].get("enabled"), out["predictions"])
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)[:120]
    return out


def bt_per_ticker():
    """52-week backtest by ticker: PDF version (A at 96%) against M, with the same prices, sizing and exit rule."""
    from . import synth_backtest as SB
    cfg = ((SB.LAST.get("summary") or {}).get("configs") or {})
    a, mm = (cfg.get("A@0.96") or {}).get("per_ticker") or {}, (cfg.get("M") or {}).get("per_ticker") or {}
    if not a:
        return None
    pick = lambda s: s and {k: s.get(k) for k in ("trades", "total", "win_rate", "max_drawdown", "worst", "sharpe")}
    rows = [{"ticker": t, "pdf": pick(a.get(t)), "m": pick(mm.get(t))} for t in sorted(set(a) | set(mm))]
    return {"at": SB.LAST.get("at"), "rows": rows,
            "totals": {"pdf": pick((cfg.get("A@0.96") or {}).get("overall")), "m": pick((cfg.get("M") or {}).get("overall"))}}


def ml_candidate_pick(m, ana, T, cands, S, p, inst, fut_px, n, scan=12):
    """ML picks among the top PDF-valid candidates (current rules): the 4 legs + futures each model rates most likely to
    profit. v1 = ml.py candidate model; v2 = ml_v2 ensemble (shadow unless its benchmark checks passed).
    Returns {"v1": best|None, "v2": best|None}."""
    from . import ml, ml_v2
    have1 = ml.STATE.get("model") is not None and ml.POOL_MODE
    have2 = ml_v2.STATE.get("model") is not None
    if not (have1 or have2):
        return {"v1": None, "v2": None}
    bars = (m.get("bars") or {}).get("bars") or []
    rv20 = ml._rv([b["close"] for b in bars], 20)
    mf = ml.market_features(bars, (ana.get("atm_iv") or 0) / rv20 if rv20 else None, T * 365)
    rows = []
    for rank, c in enumerate(cands[:scan]):
        try:
            legs, h, hr, ev = S_.finalize(c, n, S, T, p, inst, fut_px)
            cf = ml.cand_features(c["metrics"], rank, legs, hr["qty"], S)
            rows.append({"rank": rank, "cf": cf, "_objs": (legs, hr, ev)})
        except Exception:  # noqa: BLE001
            continue
    out = {"v1": None, "v2": None}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if have1:
        for r in rows:
            x = ml.pool_vector(mf, r["cf"])
            if x is None:
                continue
            pr = float(ml.STATE["model"].predict_proba([x])[0, 1])
            if out["v1"] is None or pr > out["v1"]["p"]:
                out["v1"] = {"p": pr, "rank": r["rank"], "_objs": r["_objs"]}
        if out["v1"]:
            ml.STATE["recent"].append({"at": now, "symbol": m["symbol"], "variant": f"ML rank{out['v1']['rank']}", "p": round(out["v1"]["p"], 3)})
    if have2 and mf and rows:
        try:
            ranked = ml_v2.rank_candidates(mf, [r["cf"] for r in rows])
            if ranked:
                i, pw, pr = ranked[0]
                out["v2"] = {"p": pw, "risk": pr, "rank": rows[i]["rank"], "_objs": rows[i]["_objs"],
                             "all": [{"rank": rows[j]["rank"], "p": round(a, 3), "big_loss_risk": round(b, 3)} for j, a, b in ranked]}
                ml_v2.STATE.setdefault("recent", []).append({"at": now, "symbol": m["symbol"], "rank": rows[i]["rank"],
                                                             "p": round(pw, 3), "big_loss_risk": round(pr, 3)})
                del ml_v2.STATE["recent"][:-200]
        except Exception:  # noqa: BLE001
            pass
    return out


def max_two_sided(cands, best, S, T, p, inst, fut_px, opts, scan=60):
    """Among the PDF-valid candidates (same distance band, theta and financing rules), the one whose SMALLER target
    profit is largest: net P&L at the up target and at the down target, at expiry, after round-trip costs — i.e. the
    most profit available in both directions. Sized and hedged exactly like the main strategy."""
    out = None
    for c in cands[:scan]:
        if not (c["metrics"].get("theta_positive") and c["metrics"].get("pdf_financing_ok")):
            continue
        try:
            n_c = int(opts.get("debit_contracts") or S_.size_candidate(c, S, p))
            legs_c, h_c, hr_c, ev_c = S_.finalize(c, n_c, S, T, p, inst, fut_px)
        except Exception:  # noqa: BLE001
            continue
        tg, cost = ev_c["targets"], (ev_c.get("fees") or {}).get("total_roundtrip_est", 0)
        up, dn = tg["est_up_net_expiry"] - cost, tg["est_down_net_expiry"] - cost
        key = (min(up, dn), up + dn)
        if out is None or key > out["_key"]:
            _keep = (legs_c, hr_c, ev_c)
            sc = next(l.strike for l in legs_c if l.kind == "C" and l.qty < 0)
            sp = next(l.strike for l in legs_c if l.kind == "P" and l.qty < 0)
            out = {"_key": key, "legs": legs_to_dict(legs_c),
                   "legs_text": [f"{'BUY' if l.qty > 0 else 'SELL'} {abs(l.contracts):g} × {l.strike:g}{l.kind}" for l in legs_c],
                   "futures_qty": h_c.qty, "futures_side": "SHORT" if h_c.qty < 0 else "LONG", "futures_symbol": (inst or {}).get("symbol"),
                   "futures_price": fut_px, "up_target": tg.get("up_target"), "down_target": tg.get("down_target"),
                   "up_net_expiry": round(up), "down_net_expiry": round(dn),
                   "up_net_today": round(tg["est_up_net_today"] - cost), "down_net_today": round(tg["est_down_net_today"] - cost),
                   "min_side": round(min(up, dn)), "costs_roundtrip": round(cost), "margin": (ev_c.get("margin") or {}).get("total"),
                   "theta_day": ev_c["greeks"]["net"]["theta"], "up_pct": sc / S - 1, "down_pct": 1 - sp / S,
                   "same_as_recommended": {(l.kind, l.strike) for l in legs_c} == {(l.kind, l.strike) for l in best["legs"]}}
    if out and out["min_side"] <= 0:  # nothing profits at both targets after costs: don't recommend it
        return None
    if out:
        out.pop("_key")
        out["_objs"] = _keep
        out["rule"] = ("Chosen because its weaker side is the strongest: of all candidates meeting the PDF rules (distance band, "
                       "theta > 0, credit finances debit), this one has the largest profit at whichever target pays less, at expiry after costs.")
    return out


async def generate(symbol: str, expiry: str, opts: dict) -> dict:
    m = await gather_market(symbol, expiry)
    S = m["chain_spot"]
    T = m["T"]
    ch = m["chain"]
    quotes = ch["quotes"]
    ana = analytics.market_analysis(m["bars"]["bars"], quotes, S, T)
    p = _params(opts, S, m["symbol"])
    prof = PROFILES.get(m["symbol"])
    direction = (opts.get("direction") or "auto").upper()
    direction = "auto" if direction == "AUTO" else direction
    sig = opts.get("sigma_range") or PDF["target_sigma_range"]["value"]
    from . import pdf_profile
    ref = pdf_profile.reference(m["symbol"])
    # Short-strike distances by % of price, as in the PDF (per ticker where it has >=3 trades) — see distance_window()
    atm_iv = ana["atm_iv"] or 0.5
    em_frac = atm_iv * math.sqrt(T)
    rm = ref["metrics"]
    dist_rule = (opts.get("distance_rule") or ADOPTED["dist"]).lower()
    win, bands = distance_window(m["symbol"], em_frac, T)
    if dist_rule == "sigma":
        w2, b2 = sigma_window(em_frac, rm)
        win, bands = w2, dict(b2, dte=bands["dte"])
    # Follow the sheet's direction for a ticker it traded consistently (>=75% one form, >=3 rows)
    forced_by_sheet = None
    if direction == "auto" and (ref.get("ticker_rows") or 0) >= 3 and ref.get("ticker_bull_share") is not None:
        if ref["ticker_bull_share"] >= 0.75:
            direction, forced_by_sheet = "BULL", f"bull form: the PDF traded {m['symbol']} that way in {ref['ticker_bull_share']:.0%} of rows"
        elif ref["ticker_bull_share"] <= 0.25:
            direction, forced_by_sheet = "BEAR", f"bear form: the PDF traded {m['symbol']} that way in {1 - ref['ticker_bull_share']:.0%} of rows"
    if direction == "auto":  # adopted from the backtest: bull form (calls debit, puts 2x credit); trend-switching lost money
        direction, forced_by_sheet = "BULL", "bull form: adopted from the 52-week backtest (trend-based switching lost money)"
    if dist_rule != "sigma":
        win, bands = credit_side_distance(win, bands, direction, (opts.get("credit_distance") or "match").lower())
    cands, err = S_.enumerate_candidates(quotes, S, T, p, direction, sigma_range=sig, bands=win, ref=ref)
    inst = m["hedges"]["instruments"][0] if m["hedges"]["instruments"] else None
    if opts.get("hedge_symbol"):
        inst = next((i for i in m["hedges"]["instruments"] if i["symbol"] == opts["hedge_symbol"]), inst)
    fut_px = (inst or {}).get("price") or (inst or {}).get("mark") or S
    base = {"symbol": m["symbol"], "expiry": expiry, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "data": {"spot": m["spot"], "chain_provider": ch["provider"], "chain_realtime": ch["realtime"],
                     "chain_delay_minutes": ch["delay_minutes"], "chain_fetched_at": ch["fetched_at"], "chain_as_of": ch.get("as_of"), "chain_repriced": ch.get("repriced"),
                     "chain_spot": S, "daily_provider": m["bars"]["provider"], "fallback_errors": ch.get("fallback_errors"),
                     "events": m["events"], "stale_quotes": sum(1 for q in quotes if q.get("stale")),
                     "unusable_quotes": sum(1 for q in quotes if not q.get("usable")), "quotes": len(quotes)},
            "market": ana, "hedge_venues": m["hedges"], "T_years": T, "dte_days": T * 365}
    if not cands:
        base["error"] = err or "No candidate satisfied the PDF design (both targets profitable at expiry) with usable quotes."
        base["decision"] = D.decide(base)
        return _clean(base)
    best = cands[0]
    n = int(opts.get("debit_contracts") or S_.size_candidate(best, S, p))
    legs, h, hr, ev = S_.finalize(best, n, S, T, p, inst, fut_px)
    em = ana["expected_move"]["iv_1sigma"] or S * 0.05
    two_sided = max_two_sided(cands, best, S, T, p, inst, fut_px, opts)
    why = S_.explain(best, legs, hr, S, T, em, ana["atm_iv"] or 0, n, p)
    checks = strategy_checks(legs, h, ev, p.capital, bool(inst), m["events"]["events"], expiry, not ch["realtime"])
    if not m["events"]["available"]:
        checks.append({"level": "warn", "code": "EVENTS_UNKNOWN", "message": m["events"]["message"]})
    sq = m["spot"]
    if sq.get("source") == "hyperliquid_perp" and sq.get("stock_price"):
        gap = (sq["price"] - sq["stock_price"]) / sq["stock_price"]
        if abs(gap) > 0.01:
            checks.append({"level": "warn", "code": "PERP_GAP", "message": f"Hyperliquid perp {sq['price']:.2f} is {gap:+.1%} from the stock's last price {sq['stock_price']:.2f} ({sq.get('stock_provider')}). Option quotes reflect the stock; expect the gap to close at the open."})
    stale_legs = [f"{l.strike:g}{l.kind}" for l in legs for q in quotes if q.get("contract") == l.contract and q.get("stale")]
    if stale_legs:
        if (ch.get("repriced") or {}).get("applied"):
            checks.append({"level": "warn", "code": "REPRICED", "message": ch["repriced"]["note"]})
        checks.append({"level": "warn", "code": "STALE", "message": f"Stale quotes on {', '.join(stale_legs)} (market closed or illiquid) — prices not executable now."})
    # If the chosen expiry cannot collect theta, look for the nearest expiry that can (same rules)
    if ev["greeks"]["net"]["theta"] <= 0 and not opts.get("_no_scan"):
        try:
            exps = (await market.expirations(m["symbol"]))["expirations"]
            today = date.today()
            near = sorted([e for e in exps if e != expiry and date.fromisoformat(e).weekday() == 4 and 2 <= (date.fromisoformat(e) - today).days <= 14],
                          key=lambda e: abs((date.fromisoformat(e) - today).days - 7))[:4]
            for e in near:
                T2 = years_to_expiry(e)
                ch2 = await market.chain(m["symbol"], e, S, T2)
                c2, _ = S_.enumerate_candidates(ch2["quotes"], S, T2, p, direction, sigma_range=sig, bands=distance_window(m["symbol"], atm_iv * math.sqrt(T2), T2)[0], ref=ref)
                if c2 and c2[0]["metrics"]["theta_positive"]:
                    report_suggestion = {"expiry": e, "theta": c2[0]["metrics"]["theta_unit"] * S_.size_candidate(c2[0], S, p),
                                         "legs": [f"{'+' if l.qty > 0 else '−'}{abs(l.contracts):g} {l.strike:g}{l.kind}" for l in c2[0]["legs"]]}
                    base["expiry_suggestion"] = report_suggestion
                    break
        except Exception:  # noqa: BLE001
            pass
    # funding carry to expiry
    funding = None
    if inst and inst.get("funding_rate") is not None:
        periods = T * 365 * 24 / inst["funding_interval_h"]
        funding = {"rate": inst["funding_rate"], "interval_h": inst["funding_interval_h"], "periods_to_expiry": periods,
                   "est_pnl_to_expiry": -h.qty * fut_px * inst["funding_rate"] * periods,
                   "note": "Positive funding: longs pay shorts. Assumes the current rate persists."}
    # basket / market-making parameters (PDF columns)
    mm = {"basket_distance": float(opts.get("basket_distance") or (prof or {}).get("basket_distance") or nice_basket_distance(S)),
          "total_baskets": int(opts.get("total_baskets") or 6), "total_mm_loss_reserve": p.mm_reserve,
          "note": "Grid P&L is realised separately in the PDF and is not forecast; the reserve is subtracted from every net estimate."}
    # ---- comparison A-D ------------------------------------------------------------
    comps = [_config_summary("A", "PDF methodology (best-ranked)", legs, hr, ev, S, em, p.capital, bool(inst))]
    alt = next((c for c in cands[1:] if len({(l.kind, l.strike) for l in c["legs"]} ^ {(l.kind, l.strike) for l in best["legs"]}) >= 4), None)
    if alt:
        nb = S_.size_candidate(alt, S, p)
        lb, hb, hrb, evb = S_.finalize(alt, nb, S, T, p, inst, fut_px)
        comps.append(_config_summary("B", "Alternative strikes (next-best distinct set)", lb, hrb, evb, S, em, p.capital, bool(inst)))
    # C: alternative quantity ratio 1.5:1 on A's strikes
    deb_l = [l for l in best["legs"] if l.qty > 0 and l.qty == l.multiplier][0]
    try:
        qmap = {(q["kind"], q["strike"]): q for q in quotes}
        lk = deb_l
        dk = next(l for l in best["legs"] if l.kind == lk.kind and l.qty < 0)
        ck = next(l for l in best["legs"] if l.kind != lk.kind and l.qty < 0)
        wk = next(l for l in best["legs"] if l.kind != lk.kind and l.qty > 0)
        n2 = max(2, n - n % 2)
        unitC = S_.build_unit(best["direction"], qmap[(lk.kind, lk.strike)], qmap[(dk.kind, dk.strike)], qmap[(ck.kind, ck.strike)], qmap[(wk.kind, wk.strike)], 2, 1.5)
        candC = {"direction": best["direction"], "legs": unitC, "metrics": {}}
        lc, hc, hrc, evc = S_.finalize(candC, n2 // 2, S, T, p, inst, fut_px)
        comps.append(_config_summary("C", "Alternative quantities (credit 1.5× debit)", lc, hrc, evc, S, em, p.capital, bool(inst)))
    except Exception:  # noqa: BLE001
        pass
    ld, hd, hrd, evd = S_.finalize(best, n, S, T, p, inst, fut_px, hedge_method="delta")
    comps.append(_config_summary("D1", "Same legs, delta-neutral futures hedge", ld, hrd, evd, S, em, p.capital, bool(inst)))
    le, he, hre, eve = S_.finalize(best, n, S, T, p, inst, fut_px, hedge_scale=0.75)
    comps.append(_config_summary("D2", "Same legs, 0.75× PDF hedge", le, hre, eve, S, em, p.capital, bool(inst)))
    if two_sided and two_sided.get("_objs"):
        lm, hrm, evm = two_sided.pop("_objs")
        if not two_sided["same_as_recommended"]:
            comps.append(_config_summary("M", "Max profit in both directions (strongest weaker side)", lm, hrm, evm, S, em, p.capital, bool(inst)))
    ml_pick = ml2_pick = None
    try:
        picks_ml = ml_candidate_pick(m, ana, T, cands, S, p, inst, fut_px, n)
        ml_pick, ml2_pick = picks_ml["v1"], picks_ml["v2"]
        if ml_pick:
            lml, hrml, evml = ml_pick.pop("_objs")
            comps.append(_config_summary("ML", f"ML pick: candidate #{ml_pick['rank'] + 1} of {min(12, len(cands))}, highest predicted win probability",
                                         lml, hrml, evml, S, em, p.capital, bool(inst)))
            comps[-1]["ml_p"] = round(ml_pick["p"], 3)
        if ml2_pick:
            from . import ml_v2 as _v2
            l2, hr2, ev2 = ml2_pick.pop("_objs")
            comps.append(_config_summary("ML2", f"ML v2 pick: candidate #{ml2_pick['rank'] + 1} of {min(12, len(cands))} "
                                         f"(5-model ensemble: ExtraTrees, LightGBM, XGBoost, CatBoost, logistic)",
                                         l2, hr2, ev2, S, em, p.capital, bool(inst)))
            comps[-1].update(ml_p=round(ml2_pick["p"], 3), big_loss_risk=round(ml2_pick["risk"], 3),
                             ml_trade=ml2_pick["p"] > _v2.PICK_THRESHOLD, ml_ranking=ml2_pick["all"],
                             ml_note=(f"Win probability {ml2_pick['p']:.0%}, big-loss (>=8% of margin) risk {ml2_pick['risk']:.0%}. "
                                      + ("Above" if ml2_pick["p"] > _v2.PICK_THRESHOLD else "Below")
                                      + f" the {_v2.PICK_THRESHOLD:.0%} trade threshold"
                                      + ("" if ml2_pick["p"] > _v2.PICK_THRESHOLD else ": the v2 policy would skip this week") + "."))
    except Exception:  # noqa: BLE001
        ml_pick = ml2_pick = None
    best_score = max(comps, key=lambda c: c["score"])
    two_id = "M" if any(c["id"] == "M" for c in comps) else "A"
    from .synth_backtest import LAST as _BT
    cfgs = ((_BT.get("summary") or {}).get("configs") or {})
    for c in comps:
        key = ("old:" if dist_rule == "sigma" else "") + (c["id"] if c["id"] in ("D1", "D2", "M") else f"{c['id']}@{p.hedge_factor:.2f}")
        bt = cfgs.get(key)
        if bt:
            o, t = bt["overall"], (bt["per_ticker"] or {}).get(m["symbol"])
            c["backtest"] = {"key": key, "total": o["total"], "win_rate": o["win_rate"], "worst": o["worst"], "sharpe": o["sharpe"],
                             "max_drawdown": o["max_drawdown"], "prediction_error": (o.get("prediction_error_at_target") or {}).get("median_abs"),
                             "ticker_total": t and t["total"], "ticker_win_rate": t and t["win_rate"]}
        if c["id"] == "C":
            c["backtest_note"] = "Rejected by backtest: credit 1.5× debit lost money in every run (14 tickers × 52 weeks)."
    for c in comps:
        c["pick"] = [x for x, ok in (("best_score", c["id"] == best_score["id"]), ("max_both_directions", c["id"] == two_id)) if ok]
    # adopted from the backtest: the variant with the best total P&L (see adopt_from); BEST = this week's best-score row
    from . import ml as _ml
    want = best_score["id"] if ADOPTED["variant"] == "BEST" else ADOPTED["variant"]
    if _ml.STATE.get("enabled") and any(c["id"] == "ML" for c in comps):
        want = "ML"  # the candidate model passed its gate: it beat every always-trade baseline out of sample
    from . import ml_v2 as _v2
    if (_v2.STATE.get("enabled") and (_v2.STATE.get("scope") == "all" or m["symbol"] in (_v2.STATE.get("tickers") or ())) and ml2_pick
            and ml2_pick["p"] > _v2.PICK_THRESHOLD and any(c["id"] == "ML2" for c in comps)):
        want = "ML2"  # v2 passed its benchmark checks on this ticker set and clears its trade threshold
    if want == "M" and not any(c["id"] == "M" for c in comps):
        want = "A"  # M picked the same legs as A this week
    rec = next((c for c in comps if c["id"] == want), None) or next(c for c in comps if c["id"] == "A")
    rec["adopted_note"] = (f"Adopted from the 52-week backtest: {ADOPTED['key']} ({DIST_LABEL[ADOPTED['dist']]}), best total P&L "
                           f"{ADOPTED['total']:+,.0f} with max drawdown {ADOPTED['max_drawdown']:,.0f}; hedge {p.hedge_factor:.0%}, unwind at short-strike touch."
                           + ("" if ADOPTED.get("profitable", ADOPTED["total"] > 0) else " No variant was profitable in the backtest: this is the least-bad one, not a proven edge."))
    if rec["id"] == "ML2":
        b = (_v2.STATE.get("report") or {})
        m1 = (b.get("metrics_win") or {}).get(b.get("v1_champion"), {}); m2 = (b.get("metrics_win") or {}).get("v2:ensemble", {})
        t1 = (b.get("trading_oos") or {}).get(b.get("v1_policy"), {}); t2 = (b.get("trading_oos") or {}).get(b.get("v2_policy"), {})
        rec["adopted_note"] = (f"ML v2 pick: out of sample AUC {m2.get('auc')} vs v1 {m1.get('auc')}, Brier {m2.get('brier')} vs {m1.get('brier')}; "
                               f"policy P&L {t2.get('total')} vs {t1.get('total')} (model-priced backtest, {b.get('n_oos_weeks')} ticker-weeks). "
                               + ("" if _v2.STATE.get("scope") == "all" else " Adopted for your own tickers, where it beat the previous model; other tickers use the previous model."))
    if rec["id"] == "ML":
        g = (_ml.STATE.get("report") or {}).get("gate") or {}
        rec["adopted_note"] = (f"ML pick ({g.get('champion')}): passed its out-of-sample gate — AUC {g.get('auc')}, ML P&L "
                               f"{g.get('best_ml_total')} vs best baseline {g.get('best_baseline_total')}.")
    for c in comps:
        c["adopted"] = c is rec
    trend = ana["trend"]["label"]
    risks = [
        f"Beyond ${max(l.strike for l in legs if l.kind == 'C'):g} (upside) or below ${min(l.strike for l in legs if l.kind == 'P'):g} (downside) the futures leg is no longer offset by option payoff."
        + (" " + ev["max"]["note"] + "." if ev["max"].get("note") else ""),
        "‘Today’ P&L uses Black-Scholes with current leg IVs; an IV move changes it before expiry.",
        "Perp and stock trade on different hours; perp basis and funding move independently of the options.",
        "Early assignment is possible on short in-the-money American options.",
    ]
    invalid = [
        f"Price closes beyond the debit spread's short strike ({next(l.strike for l in legs if l.qty < 0 and l.kind == ('C' if best['direction'] == 'BULL' else 'P')):g}) — futures loss accelerates while option gain is capped.",
        "Any short leg's bid disappears or spreads widen past limits (cannot exit at modelled prices).",
        "Earnings or a corporate event is scheduled before expiry.",
        "No hedge venue is available or perp price deviates >5% from the stock.",
        "Today-balanced P&L drifts so one target becomes negative at expiry after re-pricing.",
    ]
    report = dict(base)
    report.setdefault("expiry_suggestion", None)
    report.update({
        "direction": best["direction"], "trend_context": trend,
        "legs": legs_to_dict(legs), "why": why, "debit_contracts": n,
        "hedge": hr, "hedge_instrument": inst, "futures_price": fut_px, "basis": fut_px - S,
        "evaluation": ev, "funding": funding, "market_making": mm,
        "params": asdict(p), "checks": checks,
        "comparison": comps, "recommended": rec["id"],
        "adopted": dict(ADOPTED) | {"distance_rule": dist_rule, "label": DIST_LABEL[dist_rule]},
        "bt_per_ticker": bt_per_ticker(),
        "picks": {"best_score": best_score["id"], "max_both_directions": two_id, "ml": "ML" if ml_pick else None, "ml2": "ML2" if ml2_pick else None},
        "pdf_record": pdf_profile.record_summary(m["symbol"]),
        "recommendation": {
            "suggested": rec["label"], "id": rec["id"],
            "why_strategy": (f"{best['direction'].title()} form chosen: it scored highest among {len(cands)} PDF-valid candidates "
                             f"(both targets profitable at expiry). Trend context: {trend}."),
            "why_strikes": why, "why_futures": why["futures"], "risks": risks, "invalidation": invalid,
            "pdf_rules_applied": {k: v for k, v in PDF.items()},
        },
        "candidates_evaluated": len(cands),
        "top_candidates": [{"direction": c["direction"], "legs": [f"{'+' if l.qty > 0 else '−'}{abs(l.contracts):g} {l.strike:g}{l.kind}" for l in c["legs"]],
                            **{k: c["metrics"][k] for k in ("score", "worst", "eUE", "eDE", "net_premium", "F_unit", "edge_after_costs")}}
                           for c in cands[:10]],
    })
    # per-leg quote context and Greeks (Black-Scholes on the leg's provider IV; provider delta kept alongside)
    qbyc = {q.get("contract"): q for q in quotes}
    for i, l in enumerate(report["legs"]):
        q = qbyc.get(l.get("contract")) or {}
        g = ev["greeks"]["legs"][i]
        l.update(oi=q.get("oi"), volume=q.get("volume"), stale=q.get("stale"), issues=q.get("issues"),
                 delta=g["per_share"]["delta"], gamma=g["per_share"]["gamma"], theta=g["per_share"]["theta"], vega=g["per_share"]["vega"],
                 provider_delta=q.get("delta"), greeks_source="Black-Scholes estimate (leg IV from " + str(q.get("iv_source") or ch["provider"]) + ")",
                 premium_total=-l["qty"] * l["entry"])
    od = hr["options_delta"]
    report["hedge_metrics"] = {
        "hedge_pct": abs(hr["qty"]) / abs(od) if abs(od) > 1e-9 else None,
        "notional": abs(hr["qty"]) * fut_px, "basis": fut_px - S, "basis_pct": (fut_px - S) / S,
        "basis_pnl_if_converges": -hr["qty"] * (fut_px - S),
        "funding_to_expiry": funding["est_pnl_to_expiry"] if funding else None,
        "execution_cost": abs(hr["qty"]) * fut_px * p.perp_fee_rate * 2,
        "tracking_note": "Perp tracks the stock via its oracle/index; it trades 24/7 while options trade 9:30–16:00 ET, so the hedge is imperfect (basis and correlation risk).",
    }
    report["capital_utilisation"] = ev["margin"]["total"] / p.capital if p.capital else None
    report["ticker_profile"] = prof
    report["distance_bands"] = {k: v for k, v in bands.items()}
    report["max_two_sided"] = two_sided
    report["ml"] = _ml_block(m, ana, T, comps, report.get("picks") or {})
    try:
        from . import ml_v2 as _v2s
        report["ml2"] = _v2s.summary()
    except Exception as e:  # noqa: BLE001
        report["ml2"] = {"available": False, "note": str(e)[:120]}
    # how the final, sized trade compares with the sheet
    fm = pdf_profile.metrics_for(legs, hr["qty"], S, T, p.capital, p)
    dist, per = pdf_profile.distance(fm, ref)
    report["sheet_match"] = {"scope": ref["scope"], "distance": dist, "inside_iqr": sum(1 for v in per.values() if v["in_iqr"]), "of": len(per),
                             "rows": [{"key": k, "label": ref["metrics"][k]["label"], "pdf_median": ref["metrics"][k]["median"],
                                       "pdf_p25": ref["metrics"][k]["p25"], "pdf_p75": ref["metrics"][k]["p75"], **per[k]} for k in per],
                             "note": "PDF Greeks use IVs backed out from the sheet's entry premiums; this trade uses live IVs. Distance 0 = a typical PDF trade."}
    if forced_by_sheet:
        report["why"]["direction"] = "Direction set by the sheet's history: " + forced_by_sheet + "."
    report["why"]["sheet_match"] = (f"Chosen as the closest of {len(cands)} candidates to the sheet's reference profile ({ref['scope']}): "
                                    f"{report['sheet_match']['inside_iqr']} of {len(per)} metrics (distances, target P&L, today balance, theta, vega, gamma, "
                                    f"net delta, financing, size) fall inside the PDF's middle 50%.")
    if prof:
        t = ev["targets"]
        report["why"]["pdf_ticker_history"] = (
            f"The PDF traded {m['symbol']} {prof['rows']} times ({prof['bull_rows']} bull / {prof['bear_rows']} bear form) with median up/down distances "
            f"{prof['up_pct']:.1%} / {prof['down_pct']:.1%}, basket distance {prof['basket_distance']:g}, MM reserve {prof['mm_reserve']:g}, investment ≈ ${prof['investment'] or 0:,.0f}. "
            f"This setup: {best['direction'].lower()} form, distances {t['up_distance'] / S:.1%} / {t['down_distance'] / S:.1%} (PDF target {bands['up_target_pct']:.1%} / {bands['down_target_pct']:.1%} for {bands['dte']:g} days). "
            + ("Direction matches the PDF's history for this ticker." if (best['direction'] == 'BULL') == (prof['bull_rows'] >= prof['bear_rows'])
               else "Direction differs from the PDF's usual form for this ticker — review before trading."))
    else:
        report["why"]["pdf_ticker_history"] = f"{m['symbol']} does not appear in the PDF; global PDF rules are used (MM reserve and basket distance from price)."
    report["decision"] = D.decide(report)
    return _clean(report)


async def evaluate_custom(symbol: str, expiry: str, body: dict) -> dict:
    """Payoff simulator: user-edited legs / premiums / futures. Re-prices with live IVs when available."""
    m_sp = await market.spot(symbol)
    oc = await market.options_all(symbol)
    S = float(body.get("spot") or oc.get("spot") or m_sp["price"])
    if m_sp.get("source") == "hyperliquid_perp" and not body.get("spot"):
        S = m_sp["price"]
    T = years_to_expiry(expiry)
    if body.get("days_forward"):
        T = max(T - float(body["days_forward"]) / 365, 0)
    ch = await market.chain(symbol, expiry, S, years_to_expiry(expiry))
    qmap = {(q["kind"], q["strike"]): q for q in ch["quotes"]}
    p = _params(body, S, symbol)
    legs = []
    for l in body["legs"]:
        q = qmap.get((l["kind"], float(l["strike"])))
        entry = l.get("entry")
        if entry in (None, ""):
            if not q or q.get("mid") is None:
                raise ValueError(f"No live quote for {l['strike']}{l['kind']} on {expiry}; enter a premium manually.")
            entry = q["mid"]
        iv = l.get("iv") or (q and q.get("iv")) or (bs.implied_vol(l["kind"], float(entry), S, float(l["strike"]), T, p.r) if T > 0 else None)
        legs.append(Leg(kind=l["kind"], strike=float(l["strike"]), qty=float(l["qty"]), entry=float(entry), iv=iv,
                        bid=q and q.get("bid"), ask=q and q.get("ask"), contract=q and q.get("contract")))
    fq = float(body.get("futures_qty") or 0)
    fe = float(body.get("futures_entry") or S)
    h = Hedge(qty=fq, entry=fe)
    ev = evaluate(legs, h, S, T, p, basis=fe - S)
    sc = [l for l in legs if l.kind == "C" and l.qty < 0]
    spp = [l for l in legs if l.kind == "P" and l.qty < 0]
    hr = hedge_report(legs, S, T, p, sc[0].strike if sc else S * 1.05, spp[0].strike if spp else S * 0.95, None) if legs else None
    checks = strategy_checks(legs, h, ev, p.capital, True, [], expiry, not ch["realtime"]) if legs else []
    return _clean({"symbol": symbol.upper(), "expiry": expiry, "spot": S, "T_years": T, "legs": legs_to_dict(legs),
                   "evaluation": ev, "hedge": hr, "checks": checks, "chain_provider": ch["provider"], "realtime": ch["realtime"]})
