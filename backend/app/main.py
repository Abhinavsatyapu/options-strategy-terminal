from __future__ import annotations
import asyncio
import hashlib
import hmac
import traceback
from datetime import date
from fastapi import FastAPI, HTTPException, Request, Depends, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select, insert, delete, update
from .config import settings
from . import db, market, service, pdf_replay, backtest, decision as D
from .providers import universe, perps
from .providers.base import ProviderError, now_iso
from .engine import analytics
from .engine.portfolio import Leg, Hedge, Params, evaluate, options_pnl
from .engine.pdf_rules import PDF, apy

app = FastAPI(title="Options Strategy Intelligence Terminal API", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"])


@app.on_event("startup")
async def _startup():
    db.init()
    asyncio.create_task(_selftest_loop())
    asyncio.create_task(_model_backtest_boot())


DIST_TICKERS = ("SNDK", "CRCL", "HOOD", "NBIS", "PLTR", "BE", "CRWV", "MSTR", "AMD", "INTC", "AAPL", "NVDA", "TSLA", "META", "COIN")


async def _distcheck():
    """Log, per ticker, where the generator put the short strikes vs the PDF target distance."""
    import json, logging
    log = logging.getLogger("uvicorn.error")
    for sym in DIST_TICKERS:
        row = {"t": sym}
        try:
            ex = await market.expirations(sym)
            r = await service.generate(sym, ex["default"], {})
            if r.get("error"):
                row["error"] = str(r["error"])[:90]
                try:  # what the chain holds inside the PDF distance bands
                    S0 = (await market.spot(sym))["price"]
                    ch = await market.chain(sym, ex["default"], S0, service.years_to_expiry(ex["default"]))
                    win, _ = service.distance_window(sym, 0.5, service.years_to_expiry(ex["default"]))
                    def side(kind, lo, hi):
                        qs = [q for q in ch["quotes"] if q["kind"] == kind and lo <= abs(q["strike"] / S0 - 1) <= hi
                              and ((q["strike"] > S0) == (kind == "C"))]
                        return {"n": len(qs), "usable": sum(1 for q in qs if q.get("usable")),
                                "eg": [(q["strike"], q.get("bid"), q.get("ask"), (q.get("issues") or [""])[0][:30]) for q in qs[:3]]}
                    row["S"] = round(S0, 2)
                    row["calls_up_band"] = side("C", *win["up"])
                    row["puts_down_band"] = side("P", *win["down"])
                except Exception as e2:  # noqa: BLE001
                    row["diag_exc"] = repr(e2)[:100]
            else:
                S = (r.get("futures_price") or 0) - (r.get("basis") or 0)
                legs = r.get("legs") or []
                shorts = [l for l in legs if l.get("qty", 0) < 0]
                sc = next((l["strike"] for l in shorts if l["kind"] == "C"), None)
                sp = next((l["strike"] for l in shorts if l["kind"] == "P"), None)
                db = r.get("distance_bands") or {}
                row.update(exp=ex["default"], S=round(S, 2), sigma_pct=round(db["up_target_pct"] / db["up_sigma"], 4) if db.get("up_sigma") else None,
                           legs=[f"{'+' if l['qty'] > 0 else '-'}{l['strike']:g}{l['kind']}" for l in legs],
                           up_pct=round(sc / S - 1, 4) if sc and S else None, dn_pct=round(1 - sp / S, 4) if sp and S else None,
                           tgt=[round(db.get("up_target_pct") or 0, 4), round(db.get("down_target_pct") or 0, 4)],
                           band=[db.get("up_band_pct"), db.get("down_band_pct")], src=(db.get("source") or "")[:40],
                           decision=(r.get("decision") or {}).get("decision"),
                           greeks={c["id"]: {"legs": c.get("legs"), "fut": c.get("futures_qty"), "up": round(c.get("up_expiry_net") or 0),
                                             "dn": round(c.get("down_expiry_net") or 0), "worst2s": c.get("loss_within_2sigma"),
                                             "cap": round(c.get("capital_required") or 0), "prem": round(c.get("net_premium") or 0),
                                             **{k: round(v, 3) for k, v in (c.get("greeks") or {}).items()}}
                                   for c in r.get("comparison") or [] if c["id"] in ("A", r.get("recommended"), "M")},
                           two_sided=(lambda x: x and {"legs": x["legs_text"], "fut": x["futures_qty"], "up": x["up_net_expiry"],
                                                       "dn": x["down_net_expiry"], "same": x["same_as_recommended"],
                                                       "dist": [round(x["up_pct"], 4), round(x["down_pct"], 4)]})(r.get("max_two_sided")))
        except Exception as e:  # noqa: BLE001
            row["exc"] = repr(e)[-400:]
        log.info("DISTCHECK %s", json.dumps(row, default=str))


async def _selftest_loop():
    """Self-check at startup and every 30 minutes, so the logs always show current health (read by the scheduled check)."""
    while True:
        try:
            await _selftest()
        except Exception:  # noqa: BLE001
            pass
        try:
            await _distcheck()
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(1800)


BT_TICKERS = ("SNDK", "HOOD", "NBIS", "CRCL", "PLTR", "BE", "MSTR", "AMD", "INTC", "CRWV", "AAPL", "NVDA", "TSLA", "META", "COIN")
MODEL_BT: dict = {}


async def _ivrv(sym, bars):
    """Today's real ATM IV / 20-day realised vol, from the live/EOD chain. Used to scale historical realised vol."""
    from .engine.analytics import hist_vol, atm_iv
    try:
        ex = await market.expirations(sym)
        e = ex["default"]
        rv = hist_vol([b["close"] for b in bars], 20)
        ch = await market.chain(sym, e, bars[-1]["close"], service.years_to_expiry(e))
        iv = atm_iv(ch["quotes"], bars[-1]["close"])
        if iv and rv:
            return max(0.8, min(2.0, iv / rv)), round(iv, 3), round(rv, 3)
    except Exception:  # noqa: BLE001
        pass
    return 1.15, None, None


async def run_model_backtest(tickers=BT_TICKERS, weeks=52, mode="bull", dist="pdf", dist_weight=3.0, cache=None):
    from . import synth_backtest as SB
    from .providers import yahoo
    import logging, time as _t
    log = logging.getLogger("uvicorn.error")
    per, meta = {}, {}
    for sym in tickers:
        t0 = _t.time()
        try:
            if cache is not None and sym in cache:  # same prices and IV/RV for every rule -> like-for-like comparison
                bars, r, iv, rv = cache[sym]
            else:
                bars = await asyncio.wait_for(yahoo.daily(sym, "2y"), 40)
                r, iv, rv = await asyncio.wait_for(_ivrv(sym, bars), 40)
                if cache is not None:
                    cache[sym] = (bars, r, iv, rv)
            per[sym] = await asyncio.to_thread(SB.run_ticker, sym, bars, r, weeks, None, mode, dist, dist_weight)
            log.info("BTPROG %s bars=%d ivrv=%.2f trades=%d secs=%.1f", sym, len(bars), r, len(per[sym]), _t.time() - t0)
            meta[sym] = {"ivrv": round(r, 2), "iv_now": iv, "rv_now": rv, "bars": len(bars), "from": bars[0]["date"], "to": bars[-1]["date"]}
        except Exception as e:  # noqa: BLE001
            meta[sym] = {"error": (str(e) or type(e).__name__)[:120]}
            log.info("BTPROG %s error %s", sym, meta[sym]["error"])
    summ = SB.summarise(per)
    MODEL_BT.setdefault("modes", {})[f"{mode}-{dist}"] = {"summary": summ, "meta": meta}
    if mode == "bull" and dist == "pdf":
        SB.LAST.clear(); SB.LAST.update({"summary": summ, "meta": meta, "at": now_iso()})
    elif mode == "bull" and dist == "sigma" and SB.LAST.get("summary"):  # old rule on the same data, keys prefixed "old:"
        SB.LAST["summary"]["configs"].update({f"old:{k}": v for k, v in summ["configs"].items()})
    MODEL_BT.update({"mode": mode, "at": now_iso(), "meta": meta, "summary": summ, "trades": per, "weeks": weeks,
                     "method": SB.__doc__})
    return MODEL_BT


async def yahoo_daily(sym, rng="2y"):
    from .providers import yahoo
    return await yahoo.daily(sym, rng)


async def _model_backtest_boot():
    import json, logging
    log = logging.getLogger("uvicorn.error")
    await asyncio.sleep(20)
    log.info("BTSTART model backtest")
    from . import synth_backtest as SB
    import os
    done = asyncio.Event()

    async def _keepalive():  # Render's free plan sleeps after 15 min without inbound requests; ping ourselves via the public URL
        url = os.environ.get("RENDER_EXTERNAL_URL")
        if not url:
            return
        import httpx
        while True:  # always on: the selftest loop and live monitoring need the server awake (fits the 750 free hours/month)
            try:
                async with httpx.AsyncClient(timeout=20) as c:
                    await c.get(url.rstrip("/") + "/api/health")
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(240)
    ka = asyncio.create_task(_keepalive())
    try:
        mode = "bull"
        cache = {}
        r = await run_model_backtest(mode=mode, cache=cache)
        s = r["summary"]
        trades_pdf = r["trades"]
        trades_old = None
        try:  # old sigma rule on identical prices / IV-RV, then adopt the variant with the best total P&L
            ro = await run_model_backtest(mode=mode, dist="sigma", cache=cache)
            so = ro["summary"]
            trades_old = ro["trades"]
            for k in so["ranking"]:
                o = dict(so["configs"][k]["overall"]); o.pop("hold_to_expiry", None)
                log.info("BTCFG %s old:%s %s", mode, k, json.dumps(o))
        except Exception as e:  # noqa: BLE001
            log.info("BTOLD error %r", e)
        try:  # the user's PDF setups, replayed on real price paths with the same engine
            from . import pdf_profile as _pp
            rp = SB.replay_pdf(_pp.RECS, {k: v[0] for k, v in cache.items()}, {k: v[1] for k, v in cache.items()})
            SB.LAST["pdf_replay"] = rp
            log.info("BTPDF %s", json.dumps({k: v for k, v in rp.items() if k != "rows"}, default=str))
        except Exception as e:  # noqa: BLE001
            log.info("BTPDF error %r %s", e, traceback.format_exc()[-600:])
        b = service.adopt_from(SB.LAST["summary"]["configs"])
        log.info("BTADOPT %s", json.dumps({k: v for k, v in service.ADOPTED.items()}, default=str))
        r = dict(r, trades=trades_pdf, summary=s)
        MODEL_BT.update(trades=trades_pdf, summary=SB.LAST["summary"], adopted=service.ADOPTED)
        log.info("BTMETA %s", json.dumps(r["meta"]))
        log.info("BTRANK %s", json.dumps(s["ranking"]))
        for k in s["ranking"]:
            o = dict(s["configs"][k]["overall"])
            o.pop("hold_to_expiry", None)
            log.info("BTCFG %s %s %s", mode, k, json.dumps(o))
        for sym in r["trades"]:
            line = {k: (lambda v: v and [v["total"], v["win_rate"], v["sharpe"], v["worst"]])(s["configs"][k]["per_ticker"].get(sym)) for k in s["ranking"]}
            log.info("BTTICK %s %s %s", mode, sym, json.dumps(line))
        best = s["ranking"][0]
        for sym, tr in r["trades"].items():
            g = lambda t, k, f: (t["res"].get(k) or {}).get(f)
            rows = [[t["date"], t["expiry"], t["S0"], t["iv"], t.get("strikes"), g(t, "A@0.96", "fut"), g(t, "A@0.96", "pnl"),
                     g(t, "A@0.96", "exit"), g(t, "A@0.96", "hold"), g(t, "A@0.95", "pnl"), g(t, "D2", "pnl"), g(t, "A@0.96", "margin"),
                     g(t, "M", "pnl"), g(t, "M", "exit"), g(t, "BEST", "pick"), g(t, "BEST", "pnl"), g(t, "D1", "pnl"), g(t, "B@0.96", "pnl"), g(t, "C@0.96", "pnl")]
                    for t in tr if "res" in t]
            for i in range(0, len(rows), 26):
                log.info("BTTRADES %s %d %s", sym, i, json.dumps(rows[i:i + 26]))
        # comparison: the previous sigma-window distances on the same weeks
        try:  # ML layer: walk-forward evaluation + release gate, then the final model for live use
            from . import ml
            from . import pdf_profile
            user = ml.user_rows(pdf_profile.RECS, {k: v[0] for k, v in cache.items()}, {k: v[1] for k, v in cache.items()})
            log.info("MLUSER rows=%d skipped=%d", len(user[1]), user[3])
            rep = await asyncio.to_thread(ml.train_and_evaluate, trades_pdf, trades_old, user[:3], service.ADOPTED["key"])
            log.info("MLEVAL %s", json.dumps({k: rep.get(k) for k in ("n_rows", "n_backtest_rows", "n_user_rows", "n_oos", "champion", "ensemble_members", "metrics", "gate", "trading_oos", "user_trades_check", "feature_importance", "folds")}, default=str))
        except Exception as e:  # noqa: BLE001
            log.info("MLEVAL error %r", e)
        try:  # ML v2 on the same data, unless the daily universe job already loaded trained models
            from . import ml_v2
            if ml_v2.STATE.get("model") is None:
                bars_v2 = {k: v[0] for k, v in cache.items()}
                try:
                    bars_v2[ml_v2.REGIME_SYMBOL] = await asyncio.wait_for(yahoo_daily(ml_v2.REGIME_SYMBOL), 40)
                except Exception:  # noqa: BLE001
                    pass
                rep2 = await asyncio.to_thread(ml_v2.benchmark, trades_pdf, bars_v2, user[:3], None, 5, 0.5, 300, lambda *a: None)
                ch = rep2["promotion"]["checks"]
                await asyncio.to_thread(ml_v2.train_live, trades_pdf, bars_v2, user[:3])
                ml_v2.STATE.update(report=rep2, enabled=all(ch.values()), scope="user_tickers", tickers=sorted(trades_pdf))
                log.info("MLV2 %s", json.dumps({"checks": ch, "v1": rep2["metrics_win"][rep2["v1_champion"]], "v2": rep2["metrics_win"]["v2:ensemble"]}, default=str))
        except Exception as e:  # noqa: BLE001
            log.info("MLV2 error %r %s", e, traceback.format_exc()[-400:])
        runs = [("pdf-w3", s)]  # comparison runs (pdf/sigma x ranking on/off) were done on 2026-11-24; see docs/STRATEGY_SPEC.md
        s2 = runs[-1][1]
        for k in ("A@0.96", "B@0.96", "D2"):
            for tag, ss in runs:
                o = (ss["configs"].get(k) or {}).get("overall") or {}
                log.info("BTCMP %s %s %s", tag, k, json.dumps({x: o.get(x) for x in ("trades", "total", "avg", "win_rate", "worst", "max_drawdown", "profit_factor", "sharpe", "avg_margin", "tickers_profitable", "exits")}))
        cmp = {sym: [((ss["configs"].get("A@0.96") or {}).get("per_ticker") or {}).get(sym, {}).get("total") for _, ss in runs] for sym in r["trades"]}
        log.info("BTCMPTICK %s A@0.96 %s", "/".join(t for t, _ in runs), json.dumps(cmp))
    except Exception as e:  # noqa: BLE001
        log.info("BTERROR %s %s", e, traceback.format_exc()[-800:])
    finally:
        done.set()
        log.info("BTDONE")


async def _selftest(symbols=("HOOD", "AAPL")):
    """Logs provider health once at boot (no prices, no secrets) so deployments can be verified from logs."""
    import json, logging
    from datetime import date as _d
    log = logging.getLogger("uvicorn.error")
    for sym in symbols:
        row = {"selftest": sym}
        try:
            ex = await market.expirations(sym)
            row.update(provider=ex["provider"], realtime=ex["realtime"], expirations=len(ex["expirations"]),
                       first=ex["expirations"][:3], fallback_errors=ex.get("fallback_errors"))
            exp = ex["default"]
            sp = await market.spot(sym)
            T = service.years_to_expiry(exp)
            oc = await market.options_all(sym)
            ch = await market.chain(sym, exp, oc.get("spot") or sp["price"], T)
            q = ch["quotes"]
            row.update(expiry=exp, spot_provider=sp["provider"], spot=sp.get("price"), stock_price=sp.get("stock_price"), basis=sp.get("basis_vs_stock"), chain_as_of=ch.get("as_of"), sample_keys=oc.get("sample_keys"),
                       atm=[{k: x.get(k) for k in ("kind", "strike", "bid", "ask", "iv", "delta", "oi", "quote_time")} for x in sorted(q, key=lambda x: abs(x["strike"] - (oc.get("spot") or sp["price"])))[:2]],
                       quotes=len(q), usable=sum(1 for x in q if x.get("usable")),
                       stale=sum(1 for x in q if x.get("stale")), with_iv=sum(1 for x in q if x.get("iv")),
                       sample_issue=next((x["issues"] for x in q if x.get("issues")), None))
            r = await service.generate(sym, exp, {})
            row.update(generate_error=r.get("error"), decision=(r.get("decision") or {}).get("decision"),
                       direction=r.get("direction"), legs=[f"{l['qty']:+.0f} {l['strike']:g}{l['kind']}" for l in r.get("legs", [])],
                       hedge=(r.get("hedge") or {}).get("qty"),
                       recommended=r.get("recommended"), picks=r.get("picks"),
                       cards={c["id"]: {"legs": c.get("legs"), "fut": c.get("futures_qty"), "up": c.get("up_expiry_net"), "dn": c.get("down_expiry_net")}
                              for c in r.get("comparison") or [] if c["id"] in {r.get("recommended"), *((r.get("picks") or {}).values())}})
            ev = r.get("evaluation") or {}
            if ev:
                t = ev["targets"]
                row["pnl"] = {k: round(v, 0) if isinstance(v, (int, float)) else v for k, v in {
                    "up_target": t["up_target"], "down_target": t["down_target"],
                    "up_opt_today": t["up_option_today"], "down_opt_today": t["down_option_today"],
                    "up_opt_expiry": t["up_option_expiry"], "down_opt_expiry": t["down_option_expiry"],
                    "up_fut": t["up_fut"], "down_fut": t["down_fut"], "mm_reserve": t["mm_reserve"],
                    "net_up_today": t["est_up_net_today"], "net_down_today": t["est_down_net_today"],
                    "net_up_expiry": t["est_up_net_expiry"], "net_down_expiry": t["est_down_net_expiry"],
                    "net_premium": ev["net_premium_mid"], "max_profit": ev["max"]["max_profit"], "max_loss": ev["max"]["max_loss"],
                    "max_loss_in_range": ev["max"]["max_loss_in_range"], "margin": ev["margin"]["total"],
                    "fees_roundtrip": ev["fees"]["total_roundtrip_est"], "theta_day": ev["greeks"]["net"]["theta"]}.items()}
                row["pnl"]["breakevens"] = ev["breakevens_expiry"]
                row["pnl"]["tail"] = ev["max"].get("note")
                row["scenarios"] = [(x["label"], round(x["S"], 2), round(x["total_today"]), round(x["total_expiry"])) for x in ev["scenarios"]]
                d = r.get("decision") or {}
                mg = d.get("management") or {}
                row["mgmt"] = {"take_profit": round((mg.get("take_profit") or {}).get("value") or 0), "stop": round((mg.get("stop_loss") or {}).get("value") or 0)}
                row["capital"] = r["params"]["capital"]
        except Exception as e:  # noqa: BLE001
            row["error"] = str(e)[:400]
        from .providers import finnhub as _fh
        row["finnhub_probe"] = dict(_fh.PROBE)
        log.info("SELFTEST " + json.dumps(row, default=str))


def _token() -> str:
    return hmac.new(settings.session_secret.encode(), settings.app_password.encode(), hashlib.sha256).hexdigest()


async def auth(request: Request):
    if not settings.app_password:
        return
    if request.headers.get("x-app-token") != _token():
        raise HTTPException(401, "Login required")


@app.exception_handler(ProviderError)
async def _perr(_, e: ProviderError):
    return JSONResponse(status_code=502, content={"error": str(e), "type": "data_provider"})


@app.exception_handler(ValueError)
async def _verr(_, e: ValueError):
    return JSONResponse(status_code=400, content={"error": str(e)})


@app.post("/api/auth/login")
async def login(body: dict = Body(...)):
    if not settings.app_password:
        return {"token": "", "auth": False}
    if not hmac.compare_digest(str(body.get("password", "")), settings.app_password):
        raise HTTPException(401, "Wrong password")
    return {"token": _token(), "auth": True}


@app.get("/api/health")
async def health():
    return {"ok": True, "time": now_iso(), "auth_required": bool(settings.app_password)}


@app.get("/api/status", dependencies=[Depends(auth)])
async def status():
    return {"time": now_iso(), "configured": {
        "marketdata": bool(settings.marketdata_token), "alpaca": bool(settings.alpaca_key and settings.alpaca_secret), "alpaca_feed": settings.alpaca_feed,
        "alphavantage": bool(settings.alphavantage_key), "tradier": bool(settings.tradier_token), "eulerpool": bool(settings.eulerpool_key),
        "tradier_mode": "sandbox (delayed)" if settings.tradier_sandbox else "production",
        "options_provider_order": settings.options_providers, "database": settings.database_url.split(":")[0]},
        "providers": market.STATUS,
        "notes": {
            "alphavantage": "Realtime options require the 600 or 1200 requests/min premium plan; otherwise the API returns sample data, which this app detects and rejects.",
            "cboe": "Public Cboe delayed quotes (~15 min). Always labelled DELAYED.",
            "marketdata": "Trader plan: real-time for non-professionals; free/Starter plans are delayed. Live/delayed is judged from each quote's timestamp.",
            "alpaca": "Free with an Alpaca paper account. 'indicative' feed is live but derived from OPRA (not exact exchange quotes); set ALPACA_OPTIONS_FEED=opra on a paid plan.",
            "tradier": "Real-time with a funded brokerage account token. Free sandbox token: options delayed 15 min, no Greeks (computed here and labelled).",
            "eulerpool": "Free key (100k requests/month). Options delay on the free plan is not documented, so it is labelled DELAYED.",
            "yahoo": "Daily bars, fallback spot, and option chains (no key). Option quotes delayed ~15 min, not exchange-grade: always labelled DELAYED; Greeks computed here from Yahoo's IV.",
            "hyperliquid": "Public info API; includes HIP-3 builder dexes (e.g. trade.xyz stock perps).",
            "binance": "Public USDⓈ-M API; TradFi stock perps. Binance blocks some server regions (e.g. US).",
        }}


@app.get("/api/symbols/search", dependencies=[Depends(auth)])
async def sym_search(q: str):
    return {"results": await universe.search(q)}


@app.get("/api/symbols/count", dependencies=[Depends(auth)])
async def sym_count():
    u = await universe.all_symbols()
    return {"source": u["source"], "count": len(u["symbols"])}


@app.get("/api/quote/{symbol}", dependencies=[Depends(auth)])
async def quote(symbol: str):
    return await market.spot(symbol.upper())


@app.get("/api/expirations/{symbol}", dependencies=[Depends(auth)])
async def expirations(symbol: str):
    return await market.expirations(symbol.upper())


@app.get("/api/chain/{symbol}/{expiry}", dependencies=[Depends(auth)])
async def chain(symbol: str, expiry: str):
    sym = symbol.upper()
    oc = await market.options_all(sym)
    sp = await market.spot(sym)
    S = sp["price"] if sp.get("source") == "hyperliquid_perp" else (oc.get("spot") or sp["price"])
    T = service.years_to_expiry(expiry)
    ch = await market.chain(sym, expiry, S, T)
    from .engine import bs
    for q in ch["quotes"]:  # model Greeks where the provider gave none
        if q.get("iv") and q.get("delta") is None:
            g = bs.greeks(q["kind"], S, q["strike"], T, q["iv"], settings.risk_free)
            q.update({k: g[k] for k in ("delta", "gamma", "theta", "vega")}, greeks_source="model")
    return service._clean({**ch, "spot": S, "spot_quote": sp, "T_years": T})


@app.get("/api/analysis/{symbol}/{expiry}", dependencies=[Depends(auth)])
async def analysis(symbol: str, expiry: str):
    m = await service.gather_market(symbol, expiry)
    ana = analytics.market_analysis(m["bars"]["bars"], m["chain"]["quotes"], m["chain_spot"], m["T"])
    return service._clean({"symbol": m["symbol"], "expiry": expiry, "spot": m["spot"], "chain_spot": m["chain_spot"], "analysis": ana,
                           "hedges": m["hedges"], "events": m["events"], "daily_provider": m["bars"]["provider"],
                           "bars": m["bars"]["bars"][-120:], "chain_provider": m["chain"]["provider"], "realtime": m["chain"]["realtime"]})


@app.get("/api/hedges/{symbol}", dependencies=[Depends(auth)])
async def hedges(symbol: str):
    sp = await market.spot(symbol.upper())
    return await market.hedges(symbol.upper(), sp["price"])


@app.post("/api/strategy/generate", dependencies=[Depends(auth)])
async def generate(body: dict = Body(...)):
    try:
        return await service.generate(body["symbol"], body["expiry"], body)
    except (ProviderError, ValueError):
        raise
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        raise HTTPException(500, f"Engine error: {e}")


@app.post("/api/strategy/evaluate", dependencies=[Depends(auth)])
async def evaluate_custom(body: dict = Body(...)):
    return await service.evaluate_custom(body["symbol"], body["expiry"], body)


@app.post("/api/scanner/strategies", dependencies=[Depends(auth)])
async def scanner_strategies(body: dict = Body(...)):
    """The PDF version (four legs + futures) and the other pick cards for every ticker in the list."""
    from . import pdf_profile
    syms = [s.upper().strip() for s in body.get("symbols", []) if s.strip()][:25]
    in_pdf = {r["tkr"] for r in pdf_profile.RECS}
    sem = asyncio.Semaphore(3)

    def card(c, role):
        return None if not c else {"role": role, "id": c["id"], "label": c.get("label"), "legs": c.get("legs"),
                                    "futures_qty": c.get("futures_qty"), "up": c.get("up_expiry_net"), "dn": c.get("down_expiry_net"),
                                    "capital": c.get("capital_required"), "short_call_pct": c.get("short_call_pct"),
                                    "short_put_pct": c.get("short_put_pct"), "ml_p": c.get("ml_p")}

    async def one(sym):
        async with sem:
            row = {"symbol": sym, "in_pdf": sym in in_pdf}
            try:
                ex = await market.expirations(sym)
                exp = ex["default"]
                r = await asyncio.wait_for(service.generate(sym, exp, {}), 90)
                comps = {c["id"]: c for c in r.get("comparison") or []}
                pk = r.get("picks") or {}
                row.update(expiry=exp, spot=(r.get("data") or {}).get("spot", {}).get("price") if isinstance((r.get("data") or {}).get("spot"), dict) else None,
                           realtime=(r.get("data") or {}).get("chain_realtime"), decision=(r.get("decision") or {}).get("decision"),
                           error=r.get("error"), rule_source=(r.get("distance_bands") or {}).get("source"),
                           cards=[x for x in (card(comps.get("A"), "pdf"), card(comps.get(r.get("recommended")), "adopted"),
                                              card(comps.get(pk.get("best_score")), "best_score"),
                                              card(comps.get(pk.get("max_both_directions")), "max_both"),
                                              card(comps.get(pk.get("ml")), "ml")) if x])
            except Exception as e:  # noqa: BLE001
                row["error"] = str(e)[:300]
            return row
    rows = await asyncio.gather(*[one(s) for s in syms])
    return service._clean({"rows": rows, "at": now_iso()})


@app.post("/api/scanner", dependencies=[Depends(auth)])
async def scanner(body: dict = Body(...)):
    syms = [s.upper().strip() for s in body.get("symbols", []) if s.strip()][:25]
    sem = asyncio.Semaphore(4)

    async def one(sym):
        async with sem:
            row = {"symbol": sym}
            try:
                ex = await market.expirations(sym)
                exp = ex["default"]  # Friday weekly, 2–9 DTE, as in the PDF
                row.update(expiry=exp, provider=ex["provider"], realtime=ex["realtime"])
                m = await service.gather_market(sym, exp)
                a = analytics.market_analysis(m["bars"]["bars"], m["chain"]["quotes"], m["chain_spot"], m["T"])
                inst = m["hedges"]["instruments"]
                row.update(spot=m["chain_spot"], atm_iv=a["atm_iv"], hv20=a["hv20"], atr_pct=a["atr_pct"],
                           em=a["expected_move"]["iv_1sigma"], trend=a["trend"]["label"], iv_hv=a["iv_hv_ratio"],
                           hedge=inst[0]["venue"] + " " + inst[0]["symbol"] if inst else None,
                           funding_apr=inst[0].get("funding_apr") if inst else None,
                           events=len(m["events"]["events"]), events_known=m["events"]["available"],
                           usable_quotes=sum(1 for q in m["chain"]["quotes"] if q.get("usable")))
            except Exception as e:  # noqa: BLE001
                row["error"] = str(e)[:300]
            return row
    rows = await asyncio.gather(*[one(s) for s in syms])
    return service._clean({"rows": rows, "at": now_iso()})


# ---------------- PDF history ----------------
@app.get("/api/pdf/records", dependencies=[Depends(auth)])
async def pdf_records():
    return {"records": pdf_replay.RECS}


@app.get("/api/pdf/validation", dependencies=[Depends(auth)])
async def pdf_validation():
    return pdf_replay.replay_all()


@app.get("/api/pdf/rulebook", dependencies=[Depends(auth)])
async def pdf_rulebook():
    return {"rulebook": D.RULEBOOK, "observed": D.PDF_OBS, "limits": D.DEFAULT_LIMITS, "rules": PDF, "ticker_profiles": D.PROFILES}


@app.get("/api/pdf/summary", dependencies=[Depends(auth)])
async def pdf_summary():
    return {**pdf_replay.summary(), "rules": PDF}


@app.get("/api/ml/report", dependencies=[Depends(auth)])
async def ml_report():
    from . import ml
    return service._clean({**ml.summary(), "recent_predictions": list(ml.STATE["recent"])[-50:]})


@app.get("/api/ml/v2", dependencies=[Depends(auth)])
async def ml_v2_report():
    """Previous (v1) vs new (v2) strategy ML: out-of-sample scores, trading results, holdout, adoption."""
    from . import ml_v2
    return service._clean(ml_v2.summary())


@app.get("/api/backtest/adoption", dependencies=[Depends(auth)])
async def backtest_adoption():
    """Which strategy is adopted and why: every variant (current and old rule) ranked by total P&L on the same data."""
    return service._clean(service.ADOPTED)


@app.get("/api/backtest/model", dependencies=[Depends(auth)])
async def model_backtest(refresh: bool = False, tickers: str | None = None, weeks: int = 52):
    if refresh or not MODEL_BT:
        t = tuple(x.strip().upper() for x in tickers.split(",")) if tickers else BT_TICKERS
        await run_model_backtest(t, weeks)
    return service._clean({k: v for k, v in MODEL_BT.items()})


@app.post("/api/backtest", dependencies=[Depends(auth)])
async def run_backtest(body: dict = Body(...)):
    return service._clean(await backtest.run(body["symbol"].upper(), body["start"], body["end"],
                                              capital=float(body.get("capital", 15000))))


# ---------------- Live monitor (saved strategies) ----------------
@app.get("/api/monitor", dependencies=[Depends(auth)])
async def monitor_list():
    with db.engine.begin() as c:
        rows = c.execute(select(db.strategies).order_by(db.strategies.c.id.desc())).mappings().all()
    return {"strategies": [dict(r) | {"created_at": r["created_at"].isoformat() if r["created_at"] else None} for r in rows]}


@app.post("/api/monitor", dependencies=[Depends(auth)])
async def monitor_save(body: dict = Body(...)):
    with db.engine.begin() as c:
        r = c.execute(insert(db.strategies).values(created_at=db.now(), symbol=body["symbol"].upper(), expiry=body["expiry"],
                                                   label=body.get("label", ""), status="OPEN", legs=body["legs"],
                                                   futures=body.get("futures"), params=body.get("params"),
                                                   snapshot=body.get("snapshot")))
        return {"id": r.inserted_primary_key[0]}


@app.put("/api/monitor/{sid}", dependencies=[Depends(auth)])
async def monitor_update(sid: int, body: dict = Body(...)):
    """Record actual fills: leg entry prices / quantities and futures qty / entry."""
    vals = {k: body[k] for k in ("legs", "futures", "label", "status") if k in body}
    with db.engine.begin() as c:
        c.execute(update(db.strategies).where(db.strategies.c.id == sid).values(**vals))
    return {"ok": True}


@app.delete("/api/monitor/{sid}", dependencies=[Depends(auth)])
async def monitor_delete(sid: int):
    with db.engine.begin() as c:
        c.execute(delete(db.strategies).where(db.strategies.c.id == sid))
    return {"ok": True}


@app.get("/api/monitor/{sid}/mark", dependencies=[Depends(auth)])
async def monitor_mark(sid: int):
    with db.engine.begin() as c:
        s = c.execute(select(db.strategies).where(db.strategies.c.id == sid)).mappings().first()
    if not s:
        raise HTTPException(404, "not found")
    sym, exp = s["symbol"], s["expiry"]
    oc = await market.options_all(sym)
    sp = await market.spot(sym)
    S = sp["price"] if sp.get("source") == "hyperliquid_perp" else (oc.get("spot") or sp["price"])
    T = service.years_to_expiry(exp)
    ch = await market.chain(sym, exp, S, T)
    qmap = {(q["kind"], q["strike"]): q for q in ch["quotes"]}
    rows, legs = [], []
    for l in s["legs"]:
        q = qmap.get((l["kind"], float(l["strike"])))
        mid = q and q.get("mid")
        close_px = q and (q.get("bid") if l["qty"] > 0 else q.get("ask"))
        rows.append({**l, "mid_now": mid, "close_px": close_px, "stale": q and q.get("stale"),
                     "mtm_mid": l["qty"] * (mid - l["entry"]) if mid is not None else None,
                     "mtm_exec": l["qty"] * (close_px - l["entry"]) if close_px is not None else None})
        legs.append(Leg(kind=l["kind"], strike=float(l["strike"]), qty=float(l["qty"]), entry=float(l["entry"]),
                        iv=q and q.get("iv"), bid=q and q.get("bid"), ask=q and q.get("ask")))
    fut = s["futures"] or {}
    mark = S
    if fut.get("symbol"):
        d = await perps.discover(sym, sp["price"])
        inst = next((i for i in d["instruments"] if i["symbol"] == fut["symbol"]), None)
        mark = (inst or {}).get("price") or (inst or {}).get("mark") or S
    fq, fe = float(fut.get("qty") or 0), float(fut.get("entry") or S)
    p = Params(**{k: v for k, v in (s["params"] or {}).items() if k in Params.__dataclass_fields__})
    ev = evaluate(legs, Hedge(qty=fq, entry=fe), S, T, p, basis=mark - S)
    from .engine.hedge import pdf_balance_qty
    sc = [l for l in legs if l.kind == "C" and l.qty < 0]
    spl = [l for l in legs if l.kind == "P" and l.qty < 0]
    pdf_now = None
    if sc and spl and T > 0:
        pdf_now = pdf_balance_qty(legs, S, sc[0].strike, spl[0].strike, T, p)["pdf_qty"]
    evs = (await market.events(sym, exp))["events"]
    opt_mid = sum(r["mtm_mid"] or 0 for r in rows)
    opt_exec = sum(r["mtm_exec"] or 0 for r in rows)
    fut_pnl = fq * (mark - fe)
    base_mark = {"total_exec": opt_exec + fut_pnl, "spot": S, "futures_qty": fq}
    mg = D.manage(s["snapshot"], base_mark, pdf_now, T * 365, evs)
    return service._clean({"id": sid, "symbol": sym, "expiry": exp, "spot": S, "futures_mark": mark, "legs": rows, "management": mg,
                           "pdf_hedge_now": pdf_now, "futures_qty": fq,
                           "options_mtm_mid": opt_mid, "options_mtm_exec": opt_exec, "futures_mtm": fut_pnl,
                           "total_mid": opt_mid + fut_pnl, "total_exec": opt_exec + fut_pnl,
                           "greeks": ev["greeks"]["net"], "targets": ev["targets"], "provider": ch["provider"],
                           "realtime": ch["realtime"], "at": now_iso()})


# ---------------- Trade journal ----------------
@app.get("/api/journal", dependencies=[Depends(auth)])
async def journal_list():
    with db.engine.begin() as c:
        rows = c.execute(select(db.journal).order_by(db.journal.c.id.desc())).mappings().all()
    out = []
    for r in rows:
        d = dict(r)
        d["created_at"] = d["created_at"].isoformat() if d["created_at"] else None
        tot = (d.get("booked_pnl") or 0) + (d.get("mm_pnl") or 0)
        d["total_pnl"] = tot
        if d.get("end_date") and d.get("date") and d.get("investment"):
            days = (date.fromisoformat(d["end_date"]) - date.fromisoformat(d["date"])).days
            d["apy"] = apy(tot, d["investment"], days)
        out.append(d)
    return {"entries": out}


@app.post("/api/journal", dependencies=[Depends(auth)])
async def journal_add(body: dict = Body(...)):
    cols = {c.name for c in db.journal.columns} - {"id", "created_at"}
    vals = {k: v for k, v in body.items() if k in cols}
    with db.engine.begin() as c:
        if body.get("id"):
            c.execute(update(db.journal).where(db.journal.c.id == int(body["id"])).values(**vals))
            return {"id": int(body["id"])}
        r = c.execute(insert(db.journal).values(created_at=db.now(), **vals))
        return {"id": r.inserted_primary_key[0]}


@app.delete("/api/journal/{jid}", dependencies=[Depends(auth)])
async def journal_delete(jid: int):
    with db.engine.begin() as c:
        c.execute(delete(db.journal).where(db.journal.c.id == jid))
    return {"ok": True}
