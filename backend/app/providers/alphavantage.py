"""Alpha Vantage: realtime US options (premium 600/1200 rpm plans only), quotes, daily bars, earnings, listings."""
from __future__ import annotations
import csv
import io
from .base import client, CACHE, ProviderError, NotEntitled, fnum, mk_quote, now_iso
from ..config import settings

BASE = "https://www.alphavantage.co/query"
NAME = "Alpha Vantage"


def enabled() -> bool:
    return bool(settings.alphavantage_key)


async def _get(params: dict, as_text=False):
    if not enabled():
        raise ProviderError("ALPHAVANTAGE_API_KEY not set")
    params = dict(params, apikey=settings.alphavantage_key)
    r = await client().get(BASE, params=params)
    if r.status_code != 200:
        raise ProviderError(f"Alpha Vantage HTTP {r.status_code}")
    if as_text:
        t = r.text
        if t.lstrip().startswith("{"):
            j = r.json()
            msg = j.get("Information") or j.get("Note") or j.get("Error Message") or str(j)[:200]
            if "premium" in msg.lower():
                raise NotEntitled(msg)
            raise ProviderError(msg)
        return t
    j = r.json()
    msg = j.get("Information") or j.get("Note") or j.get("Error Message")
    if msg:
        if "premium" in msg.lower() or "subscribe" in msg.lower():
            raise NotEntitled(msg)
        raise ProviderError(msg)
    return j


async def options_all(symbol: str) -> dict:
    async def fetch():
        j = await _get({"function": "REALTIME_OPTIONS", "symbol": symbol, "require_greeks": "true", "datatype": "json"})
        msg = (j.get("message") or "")
        data = j.get("data") or []
        if "premium" in msg.lower() or "artificial" in msg.lower() or any(str(d.get("contractID", "")).startswith("XXYYZZ") for d in data[:3]):
            raise NotEntitled("Alpha Vantage key is not on a realtime-options plan (sample data returned)")
        if not data:
            raise ProviderError(f"No options returned for {symbol}: {msg[:120]}")
        quotes = []
        for d in data:
            exp = d.get("expiration")
            kind = "C" if str(d.get("type", "")).lower().startswith("c") else "P"
            q = mk_quote(kind, fnum(d.get("strike")), exp, fnum(d.get("bid")), fnum(d.get("ask")), fnum(d.get("last")),
                         fnum(d.get("implied_volatility")), fnum(d.get("delta")), fnum(d.get("gamma")),
                         fnum(d.get("theta")), fnum(d.get("vega")), fnum(d.get("open_interest")), fnum(d.get("volume")),
                         d.get("contractID"), 100, None)
            q["quote_date"] = d.get("date")
            cid = str(d.get("contractID") or "")
            if cid and not cid.upper().startswith(symbol.upper()):
                q["multiplier"] = None  # adjusted root
            quotes.append(q)
        return {"provider": NAME, "realtime": True, "delay_minutes": 0, "fetched_at": now_iso(), "quotes": quotes}
    return await CACHE.get(("av_opt", symbol), settings.realtime_ttl, fetch)


async def quote(symbol: str) -> dict:
    async def fetch():
        for ent in ("realtime", "delayed"):
            try:
                j = await _get({"function": "GLOBAL_QUOTE", "symbol": symbol, "entitlement": ent})
            except NotEntitled:
                continue
            g = j.get("Global Quote") or j.get("Global Quote - DATA DELAYED BY 15 MINUTES") or {}
            px = fnum(g.get("05. price"))
            if px:
                return {"provider": NAME, "price": px, "prev_close": fnum(g.get("08. previous close")),
                        "change_pct": g.get("10. change percent"), "as_of": g.get("07. latest trading day"),
                        "realtime": ent == "realtime", "delay_minutes": 0 if ent == "realtime" else 15, "fetched_at": now_iso()}
        j = await _get({"function": "GLOBAL_QUOTE", "symbol": symbol})
        g = j.get("Global Quote") or {}
        px = fnum(g.get("05. price"))
        if not px:
            raise ProviderError(f"No quote for {symbol}")
        return {"provider": NAME, "price": px, "prev_close": fnum(g.get("08. previous close")), "as_of": g.get("07. latest trading day"),
                "realtime": False, "delay_minutes": None, "end_of_day": True, "fetched_at": now_iso()}
    return await CACHE.get(("av_q", symbol), settings.realtime_ttl, fetch)


async def daily(symbol: str) -> list[dict]:
    async def fetch():
        j = await _get({"function": "TIME_SERIES_DAILY", "symbol": symbol, "outputsize": "compact"})
        ts = j.get("Time Series (Daily)") or {}
        bars = [{"date": d, "open": fnum(v["1. open"]), "high": fnum(v["2. high"]), "low": fnum(v["3. low"]),
                 "close": fnum(v["4. close"]), "volume": fnum(v["5. volume"])} for d, v in ts.items()]
        bars.sort(key=lambda b: b["date"])
        if not bars:
            raise ProviderError("no daily bars")
        return bars
    return await CACHE.get(("av_d", symbol), 3600, fetch)


async def _earnings_all() -> dict:
    """Every company's earnings date in the next 3 months, in ONE call (cached 12 h) — fits the free key's daily limit."""
    async def fetch():
        t = await _get({"function": "EARNINGS_CALENDAR", "horizon": "3month"}, as_text=True)
        rows = list(csv.DictReader(io.StringIO(t)))
        if not rows or "symbol" not in rows[0]:
            raise ProviderError(f"earnings calendar: unexpected reply {t[:120]!r}")
        out = {}
        for r in rows:
            if r.get("reportDate"):
                out.setdefault(r["symbol"].upper(), []).append({"type": "Earnings", "date": r["reportDate"],
                                                               "time": r.get("timeOfTheDay"), "estimate": r.get("estimate")})
        return out
    return await CACHE.get(("av_e_all",), 12 * 3600, fetch)


async def earnings(symbol: str) -> list[dict]:
    return sorted((await _earnings_all()).get(symbol.upper(), []), key=lambda e: e["date"])


async def historical_options(symbol: str, date: str) -> list[dict]:
    async def fetch():
        j = await _get({"function": "HISTORICAL_OPTIONS", "symbol": symbol, "date": date, "datatype": "json"})
        data = j.get("data") or []
        if not data:
            raise ProviderError("no historical options")
        out = []
        for d in data:
            kind = "C" if str(d.get("type", "")).lower().startswith("c") else "P"
            out.append(mk_quote(kind, fnum(d.get("strike")), d.get("expiration"), fnum(d.get("bid")), fnum(d.get("ask")),
                                fnum(d.get("last")), fnum(d.get("implied_volatility")), fnum(d.get("delta")), fnum(d.get("gamma")),
                                fnum(d.get("theta")), fnum(d.get("vega")), fnum(d.get("open_interest")), fnum(d.get("volume")),
                                d.get("contractID")))
        return out
    return await CACHE.get(("av_h", symbol, date), 24 * 3600, fetch)


async def listings() -> list[dict]:
    async def fetch():
        t = await _get({"function": "LISTING_STATUS"}, as_text=True)
        return [{"symbol": r["symbol"], "name": r["name"], "exchange": r["exchange"], "type": r["assetType"]}
                for r in csv.DictReader(io.StringIO(t)) if r.get("status", "Active") == "Active"]
    return await CACHE.get(("av_l",), 24 * 3600, fetch)
