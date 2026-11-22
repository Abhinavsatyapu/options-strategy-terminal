"""Yahoo Finance chart API — used ONLY for daily bars (HV/ATR/levels) and as a last-resort delayed spot.
Yahoo is not exchange-grade real-time; options data is never taken from Yahoo."""
from __future__ import annotations
from datetime import datetime, timezone
from .base import client, CACHE, ProviderError, now_iso

NAME = "Yahoo Finance (delayed)"


async def _chart(symbol, rng="9mo"):
    async def fetch():
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        r = await client().get(url, params={"range": rng, "interval": "1d", "includePrePost": "false"})
        if r.status_code != 200:
            raise ProviderError(f"Yahoo HTTP {r.status_code}")
        res = ((r.json().get("chart") or {}).get("result") or [None])[0]
        if not res:
            raise ProviderError("Yahoo: no data")
        return res
    return await CACHE.get(("y", symbol, rng), 300, fetch)


async def daily(symbol, rng="9mo"):
    res = await _chart(symbol, rng)
    ts = res.get("timestamp") or []
    q = (res.get("indicators") or {}).get("quote", [{}])[0]
    bars = []
    for i, t in enumerate(ts):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        bars.append({"date": datetime.fromtimestamp(t, tz=timezone.utc).date().isoformat(), "open": o, "high": h, "low": l,
                     "close": c, "volume": q["volume"][i]})
    if not bars:
        raise ProviderError("Yahoo: no bars")
    return bars


async def quote(symbol):
    res = await _chart(symbol, "5d")
    m = res.get("meta") or {}
    px = m.get("regularMarketPrice")
    if not px:
        raise ProviderError("Yahoo: no price")
    t = m.get("regularMarketTime")
    return {"provider": NAME, "price": px, "prev_close": m.get("chartPreviousClose"), "realtime": False, "delay_minutes": 15,
            "as_of": datetime.fromtimestamp(t, tz=timezone.utc).isoformat() if t else None, "fetched_at": now_iso()}
