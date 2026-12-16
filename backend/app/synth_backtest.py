"""Model-priced backtest of the PDF four-leg strategy on real historical stock prices.

Why "model-priced": no free source of historical US option quotes exists. Underlying prices (open/high/low/close)
are REAL daily bars. Option prices are Black-Scholes with
  IV = 20-day realised vol x the ticker's live IV/RV ratio (measured once from today's real chain),
  a mild volatility smile, and a bid/ask spread of max($0.02, 4% of price) crossed on every entry and exit.
So the backtest measures the STRATEGY LOGIC (strike choice, sizing, hedge ratio, exit rule) on real price paths,
not real fills. Results are labelled that way everywhere.

Rules tested (per the user's spec):
  entry   last trading day of each week, at the close; expiry = last trading day of the following week (1-week)
  size    calls 3 lots (debit spread) / puts 6 lots (credit spread) -> bull form; C uses 4 / 6 (1.5x)
  hedge   futures short; PDF qty = h x (down - up)/(up+down) with option P&L at expiry (Params.hedge_balance), h in HEDGE_LEVELS
  exit    unwind everything when price touches the short call (upside target) or short put (downside target);
          a gap through the strike exits at the open; otherwise settle at the expiry close.
  costs   $0.65/contract per side, 0.045% perp fee per side, half-spread per leg per side. Funding/MM grid ignored.
"""
from __future__ import annotations
import math
import statistics as st
from dataclasses import replace
from datetime import date
from .engine import strategy as S_, bs
from .engine.portfolio import Params, Leg, Hedge, evaluate
from .engine.analytics import hist_vol
from .engine.pdf_rules import PDF
from . import pdf_profile

LAST: dict = {}
POOL_SIZE = 12  # per week, the top candidates (current rules) the ML model learns to choose between  # latest summary, read by decision.decide() as a soft per-ticker gate
HEDGE_LEVELS = [0.90, 0.95, 0.96, 0.97, 0.98, 1.00]
SPREAD_PCT, SPREAD_MIN = 0.04, 0.02
COMM, PERP_FEE = 0.65, 0.00045


def _step(S):
    return 0.5 if S < 25 else 1.0 if S < 100 else 2.5 if S < 250 else 5.0


def _vol(iv, k, S):
    return iv * (1 + 0.15 * abs(math.log(k / S)) * 5)


def synth_chain(S, iv, T):
    st_ = _step(S)
    qs, k = [], math.floor(S * 0.6 / st_) * st_
    while k <= S * 1.4:
        if k > 0:
            v = _vol(iv, k, S)
            for kind in "CP":
                m = bs.price(kind, S, k, T, v)
                if m < 0.02:
                    continue
                sp = max(SPREAD_MIN, m * SPREAD_PCT)
                qs.append({"kind": kind, "strike": round(k, 2), "bid": m - sp / 2, "ask": m + sp / 2, "mid": m, "iv": v,
                           "oi": 500, "multiplier": 100, "contract": f"{kind}{k:g}", "usable": True})
        k += st_
    return qs


def _val(legs, S, T, iv0, S0, side):
    """Liquidation value of legs at S with T left; side=+1 pays the half-spread (we cross on exit)."""
    tot = 0.0
    for l in legs:
        v = _vol(iv0, l.strike, S0)
        m = bs.price(l.kind, S, l.strike, T, v) if T > 1e-6 else bs.intrinsic(l.kind, S, l.strike)
        hs = 0.0 if T <= 1e-6 else max(SPREAD_MIN, m * SPREAD_PCT) / 2
        px = m - hs if l.qty > 0 else m + hs  # sell longs at bid, buy back shorts at ask
        tot += l.qty * px
    return tot


def _entry_cost(legs):
    return sum(l.qty * (l.ask if l.qty > 0 else l.bid) for l in legs)  # cross the spread


def _resize(legs, deb_lots, cred_lots, direction):
    out = []
    for l in legs:
        is_debit = (l.kind == "C") == (direction == "BULL")
        lots = deb_lots if is_debit else cred_lots
        out.append(replace(l, qty=math.copysign(lots * 100, l.qty)))
    return out


def _hedge_qty(legs, S, T, p, h):
    sc = next(l for l in legs if l.kind == "C" and l.qty < 0).strike
    sp = next(l for l in legs if l.kind == "P" and l.qty < 0).strike
    from .engine.portfolio import options_pnl
    upT, dnT = options_pnl(legs, sc, T, p), options_pnl(legs, sp, T, p)
    from .engine.hedge import choose_futures  # same balance rule as the live generator
    from dataclasses import replace as _rp
    upE, dnE = options_pnl(legs, sc, 0, p), options_pnl(legs, sp, 0, p)
    raw = choose_futures(upT, dnT, upE, dnE, sc - S, S - sp, _rp(p, hedge_factor=h))
    step = 5 if abs(raw) >= 20 else 1
    return math.copysign(math.floor(abs(raw) / step + 1e-9) * step, raw), upT, dnT


def _delta_qty(legs, S, T, p):
    d = sum(l.qty * bs.greeks(l.kind, S, l.strike, T, l.iv or 0, p.r, p.q)["delta"] for l in legs)
    raw = -d
    step = 5 if abs(raw) >= 20 else 1
    return math.copysign(math.floor(abs(raw) / step + 1e-9) * step, raw)


def _weeks(bars):
    """Index of the last bar of each ISO week."""
    out = []
    for i, b in enumerate(bars):
        y, w, _ = date.fromisoformat(b["date"]).isocalendar()
        nxt = bars[i + 1]["date"] if i + 1 < len(bars) else None
        if nxt is None or date.fromisoformat(nxt).isocalendar()[:2] != (y, w):
            out.append(i)
    return out


def _simulate(legs, fq, bars, i0, i1, S0, iv0, p, exit_rule=True):
    """Walk days i0+1..i1. Returns (pnl, exit_reason, exit_day, exit_price)."""
    exp = date.fromisoformat(bars[i1]["date"])
    entry_prem = _entry_cost(legs)
    n_contracts = sum(abs(l.qty) / 100 for l in legs)
    costs = n_contracts * COMM * 2 + abs(fq) * S0 * PERP_FEE
    kc = next(l for l in legs if l.kind == "C" and l.qty < 0).strike
    kp = next(l for l in legs if l.kind == "P" and l.qty < 0).strike
    for i in range(i0 + 1, i1 + 1):
        b = bars[i]
        days_left = (exp - date.fromisoformat(b["date"])).days
        hit = None
        if exit_rule:
            if b["open"] >= kc:
                hit = ("gap above short call", b["open"], 0.75)
            elif b["open"] <= kp:
                hit = ("gap below short put", b["open"], 0.75)
            elif b["high"] >= kc and b["low"] <= kp:  # both in one day: assume the one nearer the open came first
                hit = ("short call touched", kc, 0.5) if kc - b["open"] <= b["open"] - kp else ("short put touched", kp, 0.5)
            elif b["high"] >= kc:
                hit = ("short call touched", kc, 0.5)
            elif b["low"] <= kp:
                hit = ("short put touched", kp, 0.5)
        if hit:
            reason, Sx, frac = hit
            T = (days_left + frac * 0.27) / 365  # 0.27 day = 6.5h session
            val = _val(legs, Sx, T, iv0, S0, +1)
            fut = fq * (Sx - S0) - abs(fq) * Sx * PERP_FEE
            return val - entry_prem + fut - costs, reason, b["date"], Sx
    Sx = bars[i1]["close"]
    val = sum(l.qty * bs.intrinsic(l.kind, Sx, l.strike) for l in legs)
    fut = fq * (Sx - S0) - abs(fq) * Sx * PERP_FEE
    return val - entry_prem + fut - costs, "held to expiry", bars[i1]["date"], Sx


def _margin(legs, fq, S, p):
    from .engine.portfolio import margin_estimate, Hedge
    try:
        return round(margin_estimate(legs, Hedge(qty=fq, entry=S), p)["total"])
    except Exception:  # noqa: BLE001
        return None


def build_configs(S, T, iv, p, ref, direction="BULL", symbol=None, dist="pdf", dist_weight=3.0):
    """Return {config_id: (legs, direction)} for A, B, C (strikes) using the live generator on a model chain."""
    qs = synth_chain(S, iv, T)
    em_frac = iv * math.sqrt(T)
    rm = ref["metrics"]
    if dist == "pdf":  # live rule: short strikes by % of price from the PDF (per ticker where it has >=3 trades)
        from .service import distance_window, credit_side_distance
        win, b = distance_window(symbol or "", em_frac, T)
        win, _ = credit_side_distance(win, b, direction, "match")  # live default: downside as far as upside
    else:  # previous rule, kept for comparison: 0.5-1.25 sigma of the move to expiry
        win = {"up": (0.5 * em_frac, 1.25 * em_frac), "down": (0.5 * em_frac, 1.25 * em_frac),
               "up_mid": rm["up_sigma"]["median"] * em_frac, "down_mid": rm["down_sigma"]["median"] * em_frac}
    cands, err = S_.enumerate_candidates(qs, S, T, p, direction, sigma_range=PDF["target_sigma_range"]["value"], bands=win, ref=ref, dist_weight=dist_weight)
    if not cands:
        return None, err
    best = cands[0]
    out = {"A": (_resize(best["legs"], 3, 6, direction), best)}
    out["_pool"] = [] if dist != "pdf" else [(_resize(c["legs"], 3, 6, direction), c, i) for i, c in enumerate(cands[:POOL_SIZE])]  # ML candidate pool
    keyA = {(l.kind, l.strike) for l in best["legs"]}
    alt = next((c for c in cands[1:] if len({(l.kind, l.strike) for l in c["legs"]} ^ keyA) >= 4), None)
    if alt:
        out["B"] = (_resize(alt["legs"], 3, 6, direction), alt)
    out["C"] = (_resize(best["legs"], 4, 6, direction), best)
    try:  # M: the live "max profit in both directions" pick, at 3 / 6 lots
        from .service import max_two_sided
        m = max_two_sided(cands, best, S, T, p, None, S, {"debit_contracts": 3})
        if m and not m["same_as_recommended"]:
            out["M"] = (_resize(m["_objs"][0], 3, 6, direction), None)
    except Exception:  # noqa: BLE001
        pass
    return out, None


def _direction(mode, closes, ref):
    if mode == "trend":  # SMA20 vs SMA50 at entry
        if len(closes) < 50:
            return "BULL"
        return "BULL" if sum(closes[-20:]) / 20 >= sum(closes[-50:]) / 50 else "BEAR"
    return "BULL"


def run_ticker(symbol, bars, ivrv=1.15, weeks=None, capital=None, mode="bull", dist="pdf", dist_weight=3.0):
    p = Params(r=0.04, capital=capital or 15000, hedge_factor=0.96)
    ref = pdf_profile.reference(symbol)
    wk = _weeks(bars)
    if weeks:
        wk = wk[-(weeks + 1):]
    trades = []
    closes = [b["close"] for b in bars]
    for a, b_ in zip(wk[:-1], wk[1:]):
        rv = hist_vol(closes[: a + 1], 20)
        if not rv:
            continue
        S0 = bars[a]["close"]
        iv = max(0.15, min(3.0, rv * ivrv))
        exp = date.fromisoformat(bars[b_]["date"])
        T = ((exp - date.fromisoformat(bars[a]["date"])).days) / 365
        dirn = _direction(mode, closes[: a + 1], ref)
        cfg, err = build_configs(S0, T, iv, p, ref, dirn, symbol, dist, dist_weight)
        if not cfg:
            trades.append({"date": bars[a]["date"], "skipped": err})
            continue
        from .ml import market_features
        row = {"feat": market_features(bars[: a + 1], ivrv, T * 365), "dir": dirn, "date": bars[a]["date"], "expiry": bars[b_]["date"], "S0": round(S0, 2), "iv": round(iv, 3), "res": {}}
        A = cfg["A"][0]
        row["strikes"] = " / ".join(f"{'+' if l.qty > 0 else '-'}{abs(l.qty) / 100:g} {l.strike:g}{l.kind}" for l in A)
        pool = cfg.pop("_pool", [])
        from .ml import cand_features
        row["pool"] = []
        for legs, cand, rank in pool:
            fq, _, _ = _hedge_qty(legs, S0, T, p, 0.96)
            pnl, why, _, _ = _simulate(legs, fq, bars, a, b_, S0, iv, p)
            row["pool"].append({"rank": rank, "pnl": round(pnl), "exit": why, "fut": fq, "margin": _margin(legs, fq, S0, p),
                                "legs": " / ".join(f"{'+' if l.qty > 0 else '-'}{abs(l.qty) / 100:g} {l.strike:g}{l.kind}" for l in legs),
                                "cf": cand_features(cand["metrics"], rank, legs, fq, S0)})
        for cid, (legs, cand) in cfg.items():
            levels = HEDGE_LEVELS if cid in ("A", "B", "C") else [0.96]
            for h in levels:
                fq, upT, dnT = _hedge_qty(legs, S0, T, p, h)
                pnl, why, xd, xs = _simulate(legs, fq, bars, a, b_, S0, iv, p)
                hold, _, _, _ = _simulate(legs, fq, bars, a, b_, S0, iv, p, exit_rule=False)
                pred = (upT + fq * (next(l for l in legs if l.kind == 'C' and l.qty < 0).strike - S0),
                        dnT + fq * (next(l for l in legs if l.kind == 'P' and l.qty < 0).strike - S0))
                row["res"][cid if cid == "M" else f"{cid}@{h:.2f}"] = {"pnl": round(pnl), "hold": round(hold), "exit": why, "fut": fq,
                                               "up_pct": round(next(l for l in legs if l.kind == 'C' and l.qty < 0).strike / S0 - 1, 4),
                                               "dn_pct": round(1 - next(l for l in legs if l.kind == 'P' and l.qty < 0).strike / S0, 4),
                                               "pred_up": round(pred[0]), "pred_dn": round(pred[1]),
                                               "margin": _margin(legs, fq, S0, p)}
        # D1 delta-neutral and D2 0.75x PDF on A's legs
        fqA, _, _ = _hedge_qty(A, S0, T, p, 0.95)
        for cid, fq in (("D1", _delta_qty(A, S0, T, p)), ("D2", math.copysign(math.floor(abs(fqA * 0.75) / 5) * 5, fqA))):
            pnl, why, _, _ = _simulate(A, fq, bars, a, b_, S0, iv, p)
            hold, _, _, _ = _simulate(A, fq, bars, a, b_, S0, iv, p, exit_rule=False)
            row["res"][cid] = {"pnl": round(pnl), "hold": round(hold), "exit": why, "fut": fq, "margin": _margin(A, fq, S0, p),
                               "up_pct": row["res"]["A@0.96"]["up_pct"], "dn_pct": row["res"]["A@0.96"]["dn_pct"]}
        # BEST: the live "best score" pick — highest (smaller target profit + 0.5 x worst within +-2 sigma) / capital
        try:
            em = S0 * iv * math.sqrt(T)
            cand_legs = {"A@0.96": A, "B@0.96": (cfg.get("B") or (None,))[0], "C@0.96": cfg["C"][0], "D1": A, "D2": A,
                         "M": (cfg.get("M") or (None,))[0]}
            best_k, best_s = None, None
            for k, lg in cand_legs.items():
                if lg is None or k not in row["res"]:
                    continue
                ev = evaluate(lg, Hedge(qty=row["res"][k]["fut"], entry=S0), S0, T, p)
                t = ev["targets"]
                lo, hi = S0 - 2 * em, S0 + 2 * em
                wl = min((x["total"] for x in ev["expiry_curve"] if lo <= x["S"] <= hi), default=0)
                cap = (ev.get("margin") or {}).get("total") or 1
                sc = (min(t["est_up_net_expiry"], t["est_down_net_expiry"]) + 0.5 * wl) / cap
                if best_s is None or sc > best_s:
                    best_k, best_s = k, sc
            if best_k:
                row["res"]["BEST"] = dict(row["res"][best_k], pick=best_k)
        except Exception:  # noqa: BLE001
            pass
        if "M" not in row["res"] and "A@0.96" in row["res"]:
            row["res"]["M"] = dict(row["res"]["A@0.96"], pick="A")  # M falls back to A when nothing beats it both ways
        trades.append(row)
    return trades


def stats(pnls, margins=None):
    pnls = [x for x in pnls if x is not None]
    if not pnls:
        return None
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x <= 0]
    eq, peak, dd = 0, 0, 0
    for x in pnls:
        eq += x
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    sd = st.pstdev(pnls) if len(pnls) > 1 else 0
    sharpe = (st.mean(pnls) / sd * math.sqrt(52)) if sd > 0 else None
    avg_margin = st.mean([m for m in (margins or []) if m]) if margins and any(margins) else None
    return {"trades": len(pnls), "total": round(sum(pnls)), "avg": round(st.mean(pnls)), "win_rate": round(len(wins) / len(pnls), 3),
            "avg_win": round(st.mean(wins)) if wins else 0, "avg_loss": round(st.mean(losses)) if losses else 0,
            "worst": round(min(pnls)), "best": round(max(pnls)), "max_drawdown": round(dd),
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
            "sharpe": round(sharpe, 2) if sharpe is not None else None,
            "avg_margin": round(avg_margin) if avg_margin else None,
            "return_on_margin_per_week": round(st.mean(pnls) / avg_margin, 4) if avg_margin else None}


def summarise(per_ticker: dict):
    """per_ticker: {sym: trades}. Returns config ranking overall and per ticker."""
    keys = sorted({k for t in per_ticker.values() for r in t if "res" in r for k in r["res"]})
    by_cfg = {}
    for k in keys:
        allp, allm, holds, exits, err = [], [], [], {}, []
        tick = {}
        for sym, tr in per_ticker.items():
            ps = [r["res"][k]["pnl"] for r in tr if "res" in r and k in r["res"]]
            ms = [r["res"][k]["margin"] for r in tr if "res" in r and k in r["res"]]
            tick[sym] = stats(ps, ms)
            allp += ps
            allm += ms
            holds += [r["res"][k]["hold"] for r in tr if "res" in r and k in r["res"]]
            for r in tr:
                if "res" in r and k in r["res"]:
                    e = r["res"][k]["exit"]
                    exits[e] = exits.get(e, 0) + 1
                    x = r["res"][k]
                    if "pred_up" in x and x["exit"] in ("short call touched", "short put touched"):
                        pred = x["pred_up"] if "call" in x["exit"] else x["pred_dn"]
                        err.append(x["pnl"] - pred)
        s = stats(allp, allm)
        if s:
            s["hold_to_expiry"] = stats(holds)
            s["exits"] = exits
            s["prediction_error_at_target"] = {"n": len(err), "mean": round(st.mean(err)) if err else None,
                                               "median_abs": round(st.median([abs(e) for e in err])) if err else None}
            s["tickers_profitable"] = sum(1 for v in tick.values() if v and v["total"] > 0)
            s["tickers"] = len([v for v in tick.values() if v])
            by_cfg[k] = {"overall": s, "per_ticker": tick}
    # rank: risk-adjusted first (Sharpe), then breadth (tickers profitable), then total
    rank = sorted(by_cfg, key=lambda k: (-(by_cfg[k]["overall"]["sharpe"] or -9), -by_cfg[k]["overall"]["tickers_profitable"],
                                         -by_cfg[k]["overall"]["total"]))
    return {"ranking": rank, "configs": by_cfg}


def replay_pdf(records, bars_by_ticker, ivrv_by_ticker):
    """Replay every setup in the user's PDF (its exact legs, entry prices and futures) on the real daily price path,
    with the same engine and exit rule as the backtest (unwind at a short-strike touch, else hold to expiry).
    Closed setups are also compared with the P&L the PDF records."""
    p = Params(r=0.04)
    out, skipped = [], []
    for r in records:
        bars = bars_by_ticker.get(r["tkr"])
        if not bars:
            skipped.append((r["tkr"], r["date"], "no price history")); continue
        idx = [i for i, b in enumerate(bars) if b["date"] <= r["date"]]
        ix = [i for i, b in enumerate(bars) if b["date"] <= r["exp"]]
        if not idx or not ix or ix[-1] <= idx[-1] or bars[ix[-1]]["date"] < r["exp"]:
            skipped.append((r["tkr"], r["date"], "expiry not in price history")); continue
        a, b_ = idx[-1], ix[-1]
        S0 = r.get("fute") or bars[a]["close"]
        k = S0 / bars[a]["close"]  # align the stock path to the PDF's entry futures price
        path = [dict(x, open=x["open"] * k, high=x["high"] * k, low=x["low"] * k, close=x["close"] * k) for x in bars]
        rv = hist_vol([x["close"] for x in bars[: a + 1]], 20) or 0.6
        iv = max(0.15, min(3.0, rv * ivrv_by_ticker.get(r["tkr"], 1.0)))
        T = max(1, (date.fromisoformat(r["exp"]) - date.fromisoformat(bars[a]["date"])).days) / 365
        legs = []
        for l in r["legs"]:
            m = bs.price(l["type"], S0, l["strike"], T, _vol(iv, l["strike"], S0))
            px = l.get("price")
            if px is None:
                hs = max(SPREAD_MIN, m * SPREAD_PCT) / 2
                bid, ask = m - hs, m + hs
            else:
                bid = ask = px  # the PDF's own entry price
            legs.append(Leg(kind=l["type"], strike=l["strike"], qty=l["qty"], entry=px if px is not None else m, bid=bid, ask=ask))
        if not any(l.kind == "C" and l.qty < 0 for l in legs) or not any(l.kind == "P" and l.qty < 0 for l in legs):
            skipped.append((r["tkr"], r["date"], "no short call or short put")); continue
        fq = r.get("futq") or 0
        pnl, why, xd, xs = _simulate(legs, fq, path, a, b_, S0, iv, p)
        hold, _, _, _ = _simulate(legs, fq, path, a, b_, S0, iv, p, exit_rule=False)
        out.append({"tkr": r["tkr"], "date": r["date"], "exp": r["exp"], "status": r.get("status"), "pdf_booked": r.get("booked"),
                    "pnl": round(pnl), "hold": round(hold), "exit": why, "exit_date": xd, "inv": r.get("inv"),
                    "pdf_prices": all(l.get("price") is not None for l in r["legs"])})
    def stats(rows, key="pnl"):
        v = [x[key] for x in rows]
        if not v:
            return None
        eq = pk = dd = 0.0
        for x in sorted(rows, key=lambda x: x["date"]):
            eq += x[key]; pk = max(pk, eq); dd = min(dd, eq - pk)
        return {"trades": len(v), "total": round(sum(v)), "win_rate": round(sum(1 for x in v if x > 0) / len(v), 3),
                "avg": round(sum(v) / len(v)), "worst": min(v), "best": max(v), "max_drawdown": round(dd)}
    closed = [x for x in out if x["status"] == "CLOSED" and x["pdf_booked"] is not None]
    return {"all": stats(out), "all_hold": stats(out, "hold"), "open_only": stats([x for x in out if x["status"] != "CLOSED"]),
            "closed_replayed": stats(closed), "closed_pdf_recorded": stats(closed, "pdf_booked"),
            "closed_same_sign": round(sum(1 for x in closed if (x["pnl"] > 0) == (x["pdf_booked"] > 0)) / len(closed), 3) if closed else None,
            "skipped": skipped, "rows": out}
