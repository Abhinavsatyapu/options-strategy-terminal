"""Tradier market data (optional). Real-time for funded brokerage accounts; sandbox tokens are 15-min delayed."""
from __future__ import annotations
from datetime import datetime, timezone, date, timedelta
from .base import client, CACHE, ProviderError, fnum, mk_quote, now_iso
from ..config import settings

NAME = "Tradier"


def enabled():
    return bool(settings.tradier_token)


def _base():
    return "https://sandbox.tradier.com/v1" if settings.tradier_sandbox else "https://api.tradier.com/v1"


async def _get(path, params):
    if not enabled():
        raise ProviderError("TRADIER_TOKEN not set")
    r = await client().get(_base() + path, params=params,
                           headers={"Authorization": f"Bearer {settings.tradier_token}", "Accept": "application/json"})
    if r.status_code != 200:
        raise ProviderError(f"Tradier HTTP {r.status_code}")
    return r.json()


def _rt():
    return not settings.tradier_sandbox


async def expirations(symbol):
    async def fetch():
        j = await _get("/markets/options/expirations", {"symbol": symbol, "includeAllRoots": "false"})
        d = (j.get("expirations") or {}).get("date") or []
        return [d] if isinstance(d, str) else d
    return await CACHE.get(("tr_exp", symbol), 600, fetch)


async def chain(symbol, expiry):
    async def fetch():
        j = await _get("/markets/options/chains", {"symbol": symbol, "expiration": expiry, "greeks": "true"})
        opts = (j.get("options") or {}).get("option") or []
        if isinstance(opts, dict):
            opts = [opts]
        out = []
        for o in opts:
            g = o.get("greeks") or {}
            bd = o.get("bid_date")
            qt = datetime.fromtimestamp(bd / 1000, tz=timezone.utc).isoformat() if bd else None
            out.append(mk_quote("C" if o.get("option_type") == "call" else "P", fnum(o.get("strike")), expiry,
                                fnum(o.get("bid")), fnum(o.get("ask")), fnum(o.get("last")), fnum(g.get("mid_iv")) or fnum(g.get("smv_vol")),
                                fnum(g.get("delta")), fnum(g.get("gamma")), fnum(g.get("theta")), fnum(g.get("vega")),
                                fnum(o.get("open_interest")), fnum(o.get("volume")), o.get("symbol"),
                                int(o.get("contract_size") or 100), qt))
        if not out:
            raise ProviderError("empty Tradier chain")
        return {"provider": NAME, "realtime": _rt(), "delay_minutes": 0 if _rt() else 15, "fetched_at": now_iso(), "quotes": out}
    return await CACHE.get(("tr_chain", symbol, expiry), settings.realtime_ttl, fetch)


async def quote(symbol):
    async def fetch():
        j = await _get("/markets/quotes", {"symbols": symbol})
        q = (j.get("quotes") or {}).get("quote") or {}
        if isinstance(q, list):
            q = q[0]
        px = fnum(q.get("last"))
        if not px:
            raise ProviderError("no Tradier quote")
        return {"provider": NAME, "price": px, "prev_close": fnum(q.get("prevclose")), "realtime": _rt(),
                "delay_minutes": 0 if _rt() else 15, "fetched_at": now_iso()}
    return await CACHE.get(("tr_q", symbol), settings.realtime_ttl, fetch)


async def daily(symbol):
    async def fetch():
        start = (date.today() - timedelta(days=200)).isoformat()
        j = await _get("/markets/history", {"symbol": symbol, "interval": "daily", "start": start})
        days = (j.get("history") or {}).get("day") or []
        if isinstance(days, dict):
            days = [days]
        bars = [{"date": d["date"], "open": d["open"], "high": d["high"], "low": d["low"], "close": d["close"], "volume": d.get("volume")} for d in days]
        if not bars:
            raise ProviderError("no Tradier history")
        return bars
    return await CACHE.get(("tr_d", symbol), 3600, fetch)
