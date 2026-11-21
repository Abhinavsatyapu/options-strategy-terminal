"""Cboe delayed quotes (public, no key). Full chain with bid/ask, IV and Greeks. ~15-minute delay — never labelled live."""
from __future__ import annotations
from datetime import datetime
from zoneinfo import ZoneInfo
from .base import client, CACHE, ProviderError, fnum, mk_quote, parse_occ, now_iso
from ..config import settings

NAME = "Cboe delayed quotes"
ET = ZoneInfo("America/New_York")


def _sym(symbol: str) -> str:
    return symbol.upper().replace(".", "/") if False else symbol.upper()


def _ts(s):
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).replace(" ", "T"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=ET)
        return t.isoformat()
    except Exception:
        return None


async def _chain(symbol: str) -> dict:
    async def fetch():
        url = f"https://cdn.cboe.com/api/global/delayed_quotes/options/{_sym(symbol)}.json"
        r = await client().get(url)
        if r.status_code == 404 or r.status_code == 403:
            raise ProviderError(f"Cboe refused the request or has no chain for {symbol} (HTTP {r.status_code}); Cboe often refuses cloud servers")
        if r.status_code != 200:
            raise ProviderError(f"Cboe HTTP {r.status_code}")
        j = r.json()
        d = j.get("data") or {}
        stamp = _ts(j.get("timestamp"))
        quotes = []
        for o in d.get("options") or []:
            p = parse_occ(o.get("option", ""))
            if not p:
                continue
            root, adjusted, exp, kind, k = p
            q = mk_quote(kind, k, exp, fnum(o.get("bid")), fnum(o.get("ask")), fnum(o.get("last_trade_price")),
                         fnum(o.get("iv")) or None, fnum(o.get("delta")), fnum(o.get("gamma")), fnum(o.get("theta")),
                         fnum(o.get("vega")), fnum(o.get("open_interest")), fnum(o.get("volume")), o.get("option"),
                         None if (adjusted or root != symbol.upper()) else 100, stamp)
            q["last_trade_time"] = o.get("last_trade_time")
            quotes.append(q)
        if not quotes:
            raise ProviderError(f"Cboe returned no options for {symbol}")
        spot = fnum(d.get("current_price")) or fnum(d.get("close"))
        return {"provider": NAME, "realtime": False, "delay_minutes": 15, "fetched_at": now_iso(), "as_of": stamp,
                "quotes": quotes, "spot": spot, "spot_bid": fnum(d.get("bid")), "spot_ask": fnum(d.get("ask")),
                "iv30": fnum(d.get("iv30")), "prev_close": fnum(d.get("prev_day_close"))}
    return await CACHE.get(("cboe", symbol), settings.delayed_ttl, fetch)


async def options_all(symbol: str) -> dict:
    return await _chain(symbol)


async def quote(symbol: str) -> dict:
    c = await _chain(symbol)
    if not c.get("spot"):
        raise ProviderError("no spot in Cboe payload")
    return {"provider": NAME, "price": c["spot"], "prev_close": c.get("prev_close"), "as_of": c.get("as_of"),
            "realtime": False, "delay_minutes": 15, "fetched_at": c["fetched_at"]}
