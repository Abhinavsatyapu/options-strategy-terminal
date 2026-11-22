"""Alpaca options market data (free with an Alpaca paper-trading account).

Free accounts get the 'indicative' feed: live, but derived from OPRA rather than the exact exchange quotes.
Paid accounts can set ALPACA_OPTIONS_FEED=opra for exact live quotes. Keys stay server-side (Render env vars).
"""
from __future__ import annotations
from datetime import date, timedelta
from .base import client, CACHE, ProviderError, NotEntitled, fnum, mk_quote, now_iso, parse_occ
from ..config import settings

NAME = "Alpaca"
DATA = "https://data.alpaca.markets"
TRADE = "https://paper-api.alpaca.markets"


def enabled():
    return bool(settings.alpaca_key and settings.alpaca_secret)


def label():
    if settings.alpaca_feed == "opra":
        return "Alpaca OPRA (live exchange quotes)"
    return "Alpaca indicative (live, derived from OPRA, not exact exchange quotes)"


async def _get(url, params):
    if not enabled():
        raise ProviderError("no API key")
    r = await client().get(url, params=params, headers={"APCA-API-KEY-ID": settings.alpaca_key,
                                                         "APCA-API-SECRET-KEY": settings.alpaca_secret,
                                                         "Accept": "application/json"})
    if r.status_code in (401, 403):
        raise NotEntitled(f"Alpaca HTTP {r.status_code}: {r.text[:120]}")
    if r.status_code != 200:
        raise ProviderError(f"Alpaca HTTP {r.status_code}: {r.text[:120]}")
    return r.json()


async def _contracts(symbol, gte, lte):
    out, token = [], None
    for _ in range(10):
        p = {"underlying_symbols": symbol, "expiration_date_gte": gte, "expiration_date_lte": lte,
             "status": "active", "limit": 10000}
        if token:
            p["page_token"] = token
        j = await _get(TRADE + "/v2/options/contracts", p)
        out += j.get("option_contracts") or []
        token = j.get("next_page_token")
        if not token:
            break
    return out


async def expirations(symbol):
    async def fetch():
        today = date.today()
        cs = await _contracts(symbol, today.isoformat(), (today + timedelta(days=120)).isoformat())
        exps = sorted({c["expiration_date"] for c in cs if c.get("expiration_date")})
        if not exps:
            raise ProviderError("has no options for this ticker")
        return exps
    return await CACHE.get(("ap_exp", symbol), 600, fetch)


async def chain(symbol, expiry):
    async def fetch():
        cs = await CACHE.get(("ap_con", symbol, expiry), 900, lambda: _contracts(symbol, expiry, expiry))
        meta = {c["symbol"]: c for c in cs}
        snaps, token = {}, None
        for _ in range(10):
            p = {"feed": settings.alpaca_feed, "expiration_date": expiry, "limit": 1000}
            if token:
                p["page_token"] = token
            j = await _get(f"{DATA}/v1beta1/options/snapshots/{symbol}", p)
            snaps.update(j.get("snapshots") or {})
            token = j.get("next_page_token")
            if not token:
                break
        out = []
        for occ, s in snaps.items():
            parsed = parse_occ(occ)
            if not parsed:
                continue
            _, adj, exp, kind, strike = parsed
            q = s.get("latestQuote") or {}
            t = s.get("latestTrade") or {}
            g = s.get("greeks") or {}
            m = meta.get(occ, {})
            size = int(fnum(m.get("size")) or 100)
            bid, ask = fnum(q.get("bp")), fnum(q.get("ap"))
            out.append(mk_quote(kind, strike, exp, bid, ask, fnum(t.get("p")), fnum(s.get("impliedVolatility")),
                                fnum(g.get("delta")), fnum(g.get("gamma")), fnum(g.get("theta")), fnum(g.get("vega")),
                                fnum(m.get("open_interest")), fnum((s.get("dailyBar") or {}).get("v")), occ,
                                None if adj else size, q.get("t")))
        if not out:
            raise ProviderError("empty Alpaca chain")
        return {"provider": label(), "realtime": True, "indicative": settings.alpaca_feed != "opra",
                "delay_minutes": 0, "fetched_at": now_iso(), "quotes": out}
    return await CACHE.get(("ap_chain", symbol, expiry), max(2, settings.realtime_ttl), fetch)
