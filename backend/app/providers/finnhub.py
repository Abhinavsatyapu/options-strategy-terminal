"""Finnhub (API key). Option chain (/stock/option-chain) where the plan allows it, US stock quote and earnings calendar.
Freshness is judged from each contract's own update time; nothing is labelled live unless it is under 5 minutes old."""
from __future__ import annotations
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from .base import client, CACHE, ProviderError, NotEntitled, fnum, mk_quote, now_iso
from ..config import settings

NAME = "Finnhub"
BASE = "https://finnhub.io/api/v1"
ET = ZoneInfo("America/New_York")
PROBE: dict = {}  # what this key is entitled to, recorded on first use


def enabled():
    return bool(settings.finnhub_key)


async def _get(path, params):
    if not enabled():
        raise ProviderError("no API key")
    r = await client().get(BASE + path, params=params, headers={"X-Finnhub-Token": settings.finnhub_key})
    if r.status_code in (401, 403):
        msg = r.text[:160]
        PROBE[path] = f"HTTP {r.status_code}: {msg}"
        raise NotEntitled(f"Finnhub {path}: plan does not include this ({msg})")
    if r.status_code == 429:
        raise ProviderError("Finnhub rate limit (free plan: 60 calls/min)")
    if r.status_code != 200:
        raise ProviderError(f"Finnhub HTTP {r.status_code}")
    j = r.json()
    if isinstance(j, dict) and j.get("error"):
        PROBE[path] = j["error"][:160]
        raise NotEntitled(f"Finnhub {path}: {j['error'][:160]}")
    PROBE[path] = "ok"
    return j


def _ts(s):
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).replace(" ", "T"))
        return (t if t.tzinfo else t.replace(tzinfo=ET)).isoformat()
    except Exception:  # noqa: BLE001
        return None


def _iv(v):
    v = fnum(v)
    return None if v is None else (v / 100 if v > 3 else v)


async def options_all(symbol: str) -> dict:
    async def fetch():
        j = await _get("/stock/option-chain", {"symbol": symbol.upper()})
        quotes, newest = [], None
        for blk in j.get("data") or []:
            exp = str(blk.get("expirationDate") or "")[:10]
            for side, kind in (("CALL", "C"), ("PUT", "P")):
                for o in (blk.get("options") or {}).get(side) or []:
                    t = _ts(o.get("updatedAt") or o.get("lastTradeDateTime"))
                    newest = max(newest or "", t or "") or newest
                    q = mk_quote(kind, fnum(o.get("strike")), exp, fnum(o.get("bid")), fnum(o.get("ask")), fnum(o.get("lastPrice")),
                                 _iv(o.get("impliedVolatility")), fnum(o.get("delta")), fnum(o.get("gamma")), fnum(o.get("theta")),
                                 fnum(o.get("vega")), fnum(o.get("openInterest")), fnum(o.get("volume")), o.get("contractName"),
                                 100 if str(o.get("contractSize") or "REGULAR").upper() == "REGULAR" else None, t)
                    if q["strike"] is not None and exp:
                        quotes.append(q)
        if not quotes:
            raise ProviderError(f"Finnhub returned no option contracts for {symbol}")
        age = None
        if newest:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(newest)).total_seconds() / 60
        realtime = age is not None and age < 5
        return {"provider": NAME + ("" if realtime else f" (newest quote {age:.0f} min old)" if age is not None else ""),
                "realtime": realtime, "delay_minutes": None if realtime or age is None else round(age),
                "fetched_at": now_iso(), "as_of": newest, "quotes": quotes, "spot": fnum(j.get("lastTradePrice"))}
    return await CACHE.get(("fh_chain", symbol), 20, fetch)


async def quote(symbol: str) -> dict:
    async def fetch():
        j = await _get("/quote", {"symbol": symbol.upper()})
        if not fnum(j.get("c")):
            raise ProviderError("Finnhub quote empty")
        t = j.get("t")
        as_of = datetime.fromtimestamp(t, timezone.utc).isoformat() if t else None
        age = (datetime.now(timezone.utc).timestamp() - t) / 60 if t else None
        return {"provider": NAME, "price": fnum(j["c"]), "prev_close": fnum(j.get("pc")), "as_of": as_of,
                "realtime": age is not None and age < 5, "delay_minutes": None, "fetched_at": now_iso()}
    return await CACHE.get(("fh_q", symbol), 10, fetch)


async def earnings(symbol: str, frm: str, to: str) -> list[dict]:
    async def fetch():
        j = await _get("/calendar/earnings", {"symbol": symbol.upper(), "from": frm, "to": to})
        return [{"type": "Earnings", "date": e.get("date"), "time": e.get("hour"), "estimate": e.get("epsEstimate")}
                for e in j.get("earningsCalendar") or [] if e.get("date")]
    return await CACHE.get(("fh_e", symbol, frm, to), 6 * 3600, fetch)
