import math, random, asyncio, pytest
from app.engine import bs, strategy as S_
from app.engine.portfolio import Leg, Hedge, Params, options_pnl, evaluate, pdf_targets
from app.engine.hedge import hedge_report
from app import pdf_replay

def test_bs_put_call_parity():
    S,K,T,s,r=100,105,0.1,0.5,0.04
    c=bs.price("C",S,K,T,s,r); p=bs.price("P",S,K,T,s,r)
    assert abs((c-p)-(S-K*math.exp(-r*T)))<1e-9
    iv=bs.implied_vol("C",c,S,K,T,r); assert abs(iv-s)<1e-4

def test_crwv_page1_exact():
    legs=[Leg("C",101,1000,0.45),Leg("C",97,-1000,1.15),Leg("P",86,-500,0.55),Leg("P",92,500,2.2)]
    p=Params(mm_reserve=-30)
    assert options_pnl(legs,97,0,p)==pytest.approx(-125)
    assert options_pnl(legs,86,0,p)==pytest.approx(2875)
    t=pdf_targets(legs,Hedge(270,92.6),92.6,0,p)
    assert t["up_fut"]==pytest.approx(1188) and t["down_fut"]==pytest.approx(-1782)
    assert t["est_up_net_expiry"]==pytest.approx(1033) and t["est_down_net_expiry"]==pytest.approx(1063)

def test_replay_rates():
    s=pdf_replay.replay_all()["summary"]
    assert s["fut_up"]["rate"]>0.97 and s["net_up_expiry"]["rate"]>0.95
    assert s["futures_rule"]["rate"]>0.8

def test_summary():
    s=pdf_replay.summary(); assert s["unique_closed"]>=25

def synth_chain(S=100.0, iv=0.6, T=5/365, step=1.0, skew=0.15, seed=1):
    random.seed(seed); qs=[]
    k=S*0.7
    while k<=S*1.3:
        k=round(k/step)*step
        vol=iv*(1+skew*abs(math.log(k/S))*5)
        for kind in "CP":
            m=bs.price(kind,S,k,T,vol)
            if m<0.02: continue
            sp=max(0.02,m*0.04)
            qs.append({"kind":kind,"strike":k,"bid":round(m-sp/2,2),"ask":round(m+sp/2,2),"mid":m,"iv":vol,"oi":500,
                       "multiplier":100,"contract":f"X{kind}{k}","usable":True})
        k+=step
    return qs

@pytest.mark.parametrize("S,iv,dte,step",[(100,0.6,4,1),(240,0.8,7,2.5),(500,0.45,9,5),(25,0.9,3,0.5),(180,0.35,14,2.5)])
def test_generator_obeys_pdf_rules(S,iv,dte,step):
    T=dte/365; qs=synth_chain(S,iv,T,step)
    p=Params(capital=15000)
    c,err=S_.enumerate_candidates(qs,S,T,p)
    assert c, err
    best=c[0]; n=S_.size_candidate(best,S,p)
    legs,h,hr,ev=S_.finalize(best,n,S,T,p,None,S)
    assert len(legs)==4
    deb=[l for l in legs if l.qty>0 and abs(l.qty)==n*100]
    cr=[l for l in legs if abs(l.qty)==2*n*100]
    assert len(deb)==1 and len(cr)==2                       # 2:1 credit:debit
    debit_kind=deb[0].kind
    assert (h.qty<0)==(debit_kind=="C")                     # futures opposite debit spread
    t=ev["targets"]
    assert min(t["est_up_net_expiry"]-t["mm_reserve"],t["est_down_net_expiry"]-t["mm_reserve"])>0
    # default rule: net P&L at the two targets roughly balanced AT EXPIRY (user's aim)
    # (not exact: the adopted 96% hedge factor and rounding futures to 5 shares leave a small gap)
    assert abs(t["est_up_net_expiry"]-t["est_down_net_expiry"]) < 0.35*max(abs(t["est_up_net_expiry"]),abs(t["est_down_net_expiry"]))
    # hedge report arithmetic
    assert hr["net_delta"]==pytest.approx(hr["options_delta"]+h.qty)
    assert ev["max"]["unbounded_loss_upside"] == (debit_kind=="C" or sum(l.qty for l in legs if l.kind=="C")+h.qty<0)


@pytest.mark.parametrize("S,iv,dte,step",[(100,0.6,4,1),(240,0.8,7,2.5),(500,0.45,9,5),(25,0.9,3,0.5),(180,0.35,14,2.5)])
def test_generator_today_rule_as_in_pdf(S,iv,dte,step):
    T=dte/365; qs=synth_chain(S,iv,T,step)
    p=Params(capital=15000, hedge_balance="today")
    c,err=S_.enumerate_candidates(qs,S,T,p)
    assert c, err
    best=c[0]; n=S_.size_candidate(best,S,p)
    legs,h,hr,ev=S_.finalize(best,n,S,T,p,None,S)
    t=ev["targets"]
    assert abs(t["est_up_net_today"]-t["est_down_net_today"]) < 0.5*max(abs(t["est_up_net_expiry"]),abs(t["est_down_net_expiry"]))

def test_manage_actions():
    from app import decision as D
    snap={"management":{"take_profit":{"value":300},"stop_loss":{"value":-400},"invalidation":{"levels":{"debit_short_strike":126,"credit_wing":102}},"hedge":{"drift_frac":0.2},"direction":"BULL"}}
    assert D.manage(snap,{"total_exec":350,"spot":118,"futures_qty":-185},-185,4,[])["action"]=="EXIT"
    assert D.manage(snap,{"total_exec":-500,"spot":118,"futures_qty":-185},-185,4,[])["action"]=="EXIT"
    assert D.manage(snap,{"total_exec":0,"spot":127,"futures_qty":-185},-185,4,[])["action"]=="EXIT"
    a=D.manage(snap,{"total_exec":0,"spot":118,"futures_qty":-185},-250,4,[])
    assert a["action"]=="ADJUST" and a["adjust"]["futures_change"]==-65
    assert D.manage(snap,{"total_exec":0,"spot":118,"futures_qty":-185},-190,4,[])["action"]=="HOLD"

def test_eulerpool_parser():
    from app.providers.eulerpool import parse
    j={"ticker":"AAPL","asOf":"2026-06-10T00:00:00.000Z","expirations":{"expiration_date":"2026-03-21T00:00:00.000Z","calls":[{"strike":180,"bid":5.2,"ask":5.35,"iv":0.234,"delta":0.542,"gamma":0.031,"theta":-0.082,"volume":12450}],"puts":[{"strike":175,"bid":2.1,"ask":2.2,"iv":0.25}]}}
    q=parse(j); assert len(q)==2 and q[0]["kind"]=="C" and q[0]["mid"]==pytest.approx(5.275) and q[1]["expiry"]=="2026-03-21"

def test_engine_reproduces_pdf_hood_page72_exactly():
    """PDF p72: HOOD 114.10, 8 DTE -> +5 115C / -5 122C, -10 108P / +10 104P, futures -200, investment 18,800."""
    import math
    from app import pdf_profile as P
    S,T=114.10,8/365; iv=bs.implied_vol("C",3.6,S,115,T)
    ref=P.reference("HOOD"); rm=ref["metrics"]; em=iv*math.sqrt(T)
    win={"up":(0.5*em,1.25*em),"down":(0.5*em,1.25*em),"up_mid":rm["up_sigma"]["median"]*em,"down_mid":rm["down_sigma"]["median"]*em}
    pp=Params(capital=18800, hedge_balance="today"); qs=synth_chain(S,iv,T,1.0,skew=0.15)  # the PDF balanced today's P&L
    c,_=S_.enumerate_candidates(qs,S,T,pp,"BULL",bands=win,ref=ref)
    n=S_.size_candidate(c[0],S,pp); legs,h,hr,ev=S_.finalize(c[0],n,S,T,pp,None,S)
    got=sorted((l.kind,l.strike,int(l.qty)) for l in legs)
    assert got==sorted([("C",115,500),("C",122,-500),("P",108,-1000),("P",104,1000)]) and h.qty==-200


def test_weekly_expiry_rule():
    from datetime import date
    from app.market import weekly_default
    e=["2026-11-23","2026-11-25","2026-11-27","2026-12-04","2026-12-11"]
    assert weekly_default(e,date(2026,11,23))=="2026-11-27"   # Monday -> this Friday
    assert weekly_default(e,date(2026,11,24))=="2026-11-27"   # Tuesday -> this Friday
    assert weekly_default(e,date(2026,11,25))=="2026-12-04"   # Wednesday -> next Friday
    assert weekly_default(e,date(2026,11,27))=="2026-12-04"   # Friday -> next Friday
    assert weekly_default(e,date(2026,11,21))=="2026-11-27"   # Saturday -> coming Friday
    assert weekly_default(["2026-04-02","2026-04-09"],date(2026,3,30))=="2026-04-02"  # Good Friday holiday -> Thursday


def test_alpaca_chain_parser(monkeypatch):
    import asyncio
    from app.providers import alpaca
    from app.config import settings
    monkeypatch.setattr(settings, "alpaca_key", "k"); monkeypatch.setattr(settings, "alpaca_secret", "s")
    async def fake_get(url, params):
        if "contracts" in url:
            return {"option_contracts": [{"symbol": "HOOD261127C00064000", "expiration_date": "2026-11-27", "open_interest": "120", "size": "100"}]}
        return {"snapshots": {"HOOD261127C00064000": {"latestQuote": {"bp": 2.1, "ap": 2.3, "t": "2026-11-23T15:00:00Z"},
                "latestTrade": {"p": 2.2}, "greeks": {"delta": 0.45, "gamma": 0.05, "theta": -0.1, "vega": 0.03}, "impliedVolatility": 0.85}}}
    monkeypatch.setattr(alpaca, "_get", fake_get)
    c = asyncio.run(alpaca.chain("HOOD", "2026-11-27"))
    q = c["quotes"][0]
    assert c["realtime"] and "indicative" in c["provider"]
    assert (q["kind"], q["strike"], q["bid"], q["ask"], q["iv"], q["oi"], q["multiplier"]) == ("C", 64.0, 2.1, 2.3, 0.85, 120.0, 100)


def test_marketdata_parser_and_live_flag(monkeypatch):
    import asyncio, time
    from app.providers import marketdata as md
    from app.config import settings
    monkeypatch.setattr(settings, "marketdata_token", "t")
    now = int(time.time())
    async def fake_get(path, params=None):
        return {"s": "ok", "optionSymbol": ["HOOD261127C00064000", "HOOD261127P00064000"], "side": ["call", "put"],
                "strike": [64, 64], "updated": [now - 5, now - 3], "bid": [2.1, 4.0], "ask": [2.3, 4.4], "last": [2.2, 4.2],
                "iv": [0.85, 0.9], "delta": [0.45, -0.55], "gamma": [0.05, 0.05], "theta": [-0.1, -0.1], "vega": [0.03, 0.03],
                "openInterest": [120, 300], "volume": [10, 20]}
    monkeypatch.setattr(md, "_get", fake_get)
    c = asyncio.run(md.chain("HOOD", "2026-11-27"))
    assert c["realtime"] and c["delay_minutes"] == 0
    p = [q for q in c["quotes"] if q["kind"] == "P"][0]
    assert (p["strike"], p["bid"], p["ask"], p["oi"], p["multiplier"]) == (64, 4.0, 4.4, 300, 100)


def test_hl_cold_start_uses_live_book_when_metadata_rate_limited(monkeypatch):
    from app.providers import perps
    async def boom(*a, **k):
        raise perps.ProviderError("Hyperliquid HTTP 429")
    async def book(coin):
        assert coin == "xyz:ZZTEST"
        return {"bid": 9.9, "ask": 10.1, "mid": 10.0}
    monkeypatch.setattr(perps, "hl_dexes", boom)
    monkeypatch.setattr(perps, "hl_dex_ctx", boom)
    monkeypatch.setattr(perps, "hl_book", book)
    perps._LISTINGS.pop("ZZTEST", None)
    out = asyncio.run(perps.hyperliquid("ZZTEST"))
    assert len(out) == 1 and out[0]["price"] == 10.0 and out[0]["symbol"] == "xyz:ZZTEST" and out[0]["metadata_stale"]

    async def nobook(coin):
        raise perps.ProviderError("empty book")
    monkeypatch.setattr(perps, "hl_book", nobook)
    assert asyncio.run(perps.hyperliquid("ZZTEST")) == []


def test_distance_window_follows_pdf_fit_by_dte():
    from app import service
    w3, _ = service.distance_window("AAPL", 0.03, 3 / 365)   # no PDF history: the all-trade fit
    w7, _ = service.distance_window("AAPL", 0.05, 7 / 365)
    assert abs(w3["up_mid"] - (0.0326 + 0.0165 * 3 ** 0.5)) < 1e-9 and abs(w7["down_mid"] - (0.0384 + 0.0123 * 7 ** 0.5)) < 1e-9
    assert w7["up_mid"] > w3["up_mid"]                      # longer expiry -> wider, as in the sheet
    wc, _ = service.distance_window("CRCL", 0.1, 4 / 365)    # ticker factor applied
    assert abs(wc["down_mid"] - 1.146 * (0.0384 + 0.0123 * 2)) < 1e-9


def test_generator_places_short_strikes_near_pdf_distance():
    from app.engine import strategy as S_
    from app.engine.portfolio import Params
    from app import service
    S, T = 100.0, 4 / 365
    q = synth_chain(S, 0.9, T, 1.0, 0.1, 1)
    win, _ = service.distance_window("ZZZZ", 0.9 * (T ** 0.5), T)
    c, err = S_.enumerate_candidates(q, S, T, Params(), "BULL", bands=win)
    assert c, err
    sc = next(l.strike for l in c[0]["legs"] if l.kind == "C" and l.qty < 0)
    sp = next(l.strike for l in c[0]["legs"] if l.kind == "P" and l.qty < 0)
    assert 0.054 <= sc / S - 1 <= 0.085 and 0.052 <= 1 - sp / S <= 0.08, (sc, sp)


def test_stale_chain_repriced_to_live_spot():
    from app.market import _reprice_stale
    from app.engine import bs as B
    T = 4 / 365
    q = synth_chain(100, 0.7, T, 1.0, 0.1, 1)
    for x in q:
        x["stale"] = True
    info = _reprice_stale(q, 93.0, T, 0.04)  # stock fell 7% since the snapshot
    assert info["applied"] and abs(info["chain_underlying"] - 100) < 0.5
    c95 = next(x for x in q if x["kind"] == "C" and x["strike"] == 95)
    assert c95["repriced"] and abs(c95["mid"] - B.price("C", 93, 95, T, c95["iv"], 0.04)) < 1e-3


def test_max_two_sided_picks_best_smaller_side():
    from app.engine import strategy as S_
    from app.engine.portfolio import Params
    from app import service
    S, T = 100.0, 4 / 365
    q = synth_chain(S, 0.9, T, 1.0, 0.1, 1)
    win, _ = service.distance_window("ZZZZ", 0.9 * T ** 0.5, T)
    p = Params(capital=15000)
    c, err = S_.enumerate_candidates(q, S, T, p, "BULL", bands=win)
    assert c, err
    r = service.max_two_sided(c, c[0], S, T, p, None, S, {})
    assert r and len(r["legs"]) == 4 and r["futures_qty"] != 0
    assert r["min_side"] == min(r["up_net_expiry"], r["down_net_expiry"])
    for cand in c[:60]:  # nothing PDF-valid beats it on the smaller side
        if cand["metrics"]["theta_positive"] and cand["metrics"]["pdf_financing_ok"]:
            n = S_.size_candidate(cand, S, p)
            _, _, _, ev = S_.finalize(cand, n, S, T, p, None, S)
            cost = ev["fees"]["total_roundtrip_est"]
            assert min(ev["targets"]["est_up_net_expiry"], ev["targets"]["est_down_net_expiry"]) - cost <= r["min_side"] + 1


def test_ml_walk_forward_has_no_lookahead_and_gate():
    import math, random
    from datetime import date, timedelta
    from app import synth_backtest as B, ml
    def gbm(S, vol, n, seed):
        random.seed(seed); bars = []; d = date(2025, 9, 1); px = S
        while len(bars) < n:
            d += timedelta(days=1)
            if d.weekday() > 4:
                continue
            c = px * math.exp(random.gauss(0, vol / math.sqrt(252)))
            bars.append({"date": d.isoformat(), "open": px, "high": max(px, c) * 1.005, "low": min(px, c) * 0.995, "close": c}); px = c
        return bars
    bars = gbm(80, 0.6, 140, 3)
    f_full = ml.market_features(bars[:100], 1.1, 7)
    bars2 = bars[:100] + [dict(b, close=b["close"] * 3) for b in bars[100:]]  # change the future only
    assert ml.market_features(bars2[:100], 1.1, 7) == f_full                  # features ignore anything after entry
    per = {f"T{i}": B.run_ticker("ZZZZ", gbm(60 + 10 * i, 0.6, 150, i + 1), 1.1, 40) for i in range(4)}
    rep = ml.train_and_evaluate(per)
    assert rep["n_oos"] > 0 and "auc" in rep["metrics"]["gbm"] and "passed" in rep["gate"]
    assert all(len(r.get("pool") or []) <= B.POOL_SIZE for t in per.values() for r in t)
    assert "ml_pick_best_candidate" in rep["trading_oos"] and rep["champion"] in rep["metrics"]
    assert any(k.startswith("baseline_always_") for k in rep["trading_oos"])
    for f in rep["folds"]:
        assert f["train_until"] <= (f["test_to"] if f["test_to"] != "end" else "9999")


def test_adopt_from_picks_best_total_pnl_across_rules():
    from app import service
    saved = dict(service.ADOPTED)
    cfg = {
        "A@0.96": {"overall": {"trades": 600, "total": -49000, "max_drawdown": -58000, "win_rate": 0.46, "sharpe": -0.7}},
        "M": {"overall": {"trades": 600, "total": -13000, "max_drawdown": -34000, "win_rate": 0.49, "sharpe": -0.2}},
        "old:D2": {"overall": {"trades": 700, "total": 47000, "max_drawdown": -20000, "win_rate": 0.54, "sharpe": 0.4}},
        "old:C@0.96": {"overall": {"trades": 700, "total": 90000, "max_drawdown": -10000, "win_rate": 0.6, "sharpe": 1}},  # excluded
        "old:B@0.96": {"overall": {"trades": 50, "total": 99000, "max_drawdown": -1, "win_rate": 0.9, "sharpe": 2}},  # too few trades
    }
    try:
        b = service.adopt_from(cfg)
        assert b["key"] == "old:D2" and service.ADOPTED["dist"] == "sigma" and service.ADOPTED["variant"] == "D2"
        cfg["M"]["overall"]["total"] = 44000; cfg["M"]["overall"]["max_drawdown"] = -15000  # within 10% -> smaller drawdown wins
        assert service.adopt_from(cfg)["key"] == "M"
        cfg["M"]["overall"]["total"] = 30000  # far behind on P&L -> best P&L still wins
        assert service.adopt_from(cfg)["key"] == "old:D2"
        assert service._variant_of("old:A@0.97") == ("sigma", "A", 0.97)
    finally:
        service.ADOPTED.clear(); service.ADOPTED.update(saved)


def test_old_sigma_rule_still_generates():
    from app.engine import strategy as S_
    from app.engine.portfolio import Params
    from app import service, pdf_profile
    S, T = 100.0, 4 / 365
    q = synth_chain(S, 0.9, T, 1.0, 0.1, 1)
    win, bands = service.sigma_window(0.9 * (T ** 0.5), pdf_profile.reference("ZZZZ")["metrics"])
    c, err = S_.enumerate_candidates(q, S, T, Params(), "BULL", bands=win)
    assert c, err
    assert bands["up_band_pct"][0] < bands["up_band_pct"][1]


def test_user_pdf_trades_become_training_rows():
    import math, random
    from datetime import date, timedelta
    from app import ml, pdf_profile
    def gbm(S, n, seed):
        random.seed(seed); bars = []; d = date(2026, 6, 1); px = S
        while len(bars) < n:
            d += timedelta(days=1)
            if d.weekday() > 4:
                continue
            c = px * math.exp(random.gauss(0, 0.5 / math.sqrt(252)))
            bars.append({"date": d.isoformat(), "open": px, "high": max(px, c) * 1.005, "low": min(px, c) * 0.995, "close": c}); px = c
        return bars
    tick = {r["tkr"] for r in pdf_profile.RECS}
    X, y, meta, skipped = ml.user_rows(pdf_profile.RECS, {t: gbm(100, 150, i) for i, t in enumerate(sorted(tick))}, {})
    closed = [r for r in pdf_profile.RECS if r.get("status") == "CLOSED" and r.get("booked") is not None]
    assert len(y) + skipped == len(closed) and len(y) >= 30
    assert all(m["w"] == ml.USER_WEIGHT and m["src"] == "user" for m in meta) and len(X[0]) == len(ml.POOL_FEATURES)


def test_replay_pdf_setups_on_price_path():
    import math, random
    from datetime import date, timedelta
    from app import synth_backtest as B, pdf_profile
    def path(S, seed):
        random.seed(seed); bars = []; d = date(2026, 6, 1); px = S
        while d < date(2026, 11, 1):
            d += timedelta(days=1)
            if d.weekday() > 4:
                continue
            c = px * math.exp(random.gauss(0, 0.5 / math.sqrt(252)))
            bars.append({"date": d.isoformat(), "open": px, "high": max(px, c) * 1.005, "low": min(px, c) * 0.995, "close": c}); px = c
        return bars
    tick = sorted({r["tkr"] for r in pdf_profile.RECS})
    rp = B.replay_pdf(pdf_profile.RECS, {t: path(100, i) for i, t in enumerate(tick)}, {})
    assert rp["all"]["trades"] + len(rp["skipped"]) == len(pdf_profile.RECS)
    assert rp["closed_replayed"]["trades"] == rp["closed_pdf_recorded"]["trades"] > 30
    assert all(x["exit"] for x in rp["rows"])


def test_scanner_strategies_returns_pdf_card_for_any_ticker(monkeypatch):
    import asyncio
    from app import main, market, service
    async def fake_exp(sym):
        return {"default": "2026-12-04", "provider": "x", "realtime": False}
    async def fake_gen(sym, exp, opts):
        c = lambda i: {"id": i, "label": i, "legs": ["+3 100C", "−3 110C", "+6 85P", "−6 90P"], "futures_qty": -50,
                       "up_expiry_net": 500, "down_expiry_net": 400, "capital_required": 9000, "short_call_pct": 0.1, "short_put_pct": 0.1}
        return {"comparison": [c("A"), c("M")], "recommended": "M", "picks": {"best_score": "A", "max_both_directions": "M", "ml": None},
                "decision": {"decision": "NO TRADE"}, "data": {"spot": {"price": 100}, "chain_realtime": False}, "distance_bands": {"source": "fit"}}
    monkeypatch.setattr(market, "expirations", fake_exp)
    monkeypatch.setattr(service, "generate", fake_gen)
    out = asyncio.run(main.scanner_strategies({"symbols": ["ZZZZ", "HOOD"]}))
    a, h = out["rows"]
    assert not a["in_pdf"] and h["in_pdf"] and a["cards"][0]["role"] == "pdf" and a["cards"][0]["futures_qty"] == -50
    assert {c["role"] for c in a["cards"]} == {"pdf", "adopted", "best_score", "max_both"}


def test_finnhub_chain_parser(monkeypatch):
    import asyncio
    from app.providers import finnhub
    from app.config import settings
    monkeypatch.setattr(settings, "finnhub_key", "x")
    async def fake_get(path, params):
        return {"lastTradePrice": 100, "data": [{"expirationDate": "2026-12-04", "options": {
            "CALL": [{"contractName": "ZZ261204C00100000", "strike": 100, "bid": 2.0, "ask": 2.2, "impliedVolatility": 35.0,
                      "delta": 0.5, "openInterest": 10, "contractSize": "REGULAR", "updatedAt": "2026-11-27 16:00:00"}],
            "PUT": [{"contractName": "ZZ261204P00095000", "strike": 95, "bid": 1.0, "ask": 1.1, "impliedVolatility": 0.4}]}}]}
    monkeypatch.setattr(finnhub, "_get", fake_get)
    c = asyncio.run(finnhub.options_all("ZZ"))
    assert len(c["quotes"]) == 2 and not c["realtime"] and c["delay_minutes"] > 60
    call = next(q for q in c["quotes"] if q["kind"] == "C")
    assert abs(call["iv"] - 0.35) < 1e-9 and call["mid"] == 2.1 and call["multiplier"] == 100
