"""Eulerpool options chain (free key). Endpoint: GET https://api.eulerpool.com/api/1/market/options/{ticker}?expiration=all
Response: {ticker, asOf, totalExpirations, returnedExpirations, expirations: {expiration_date, calls, puts} | [..]}.
Per-contract field names are not documented, so several common spellings are accepted and the first contract's keys are
recorded for verification. Data is labelled DELAYED unless timestamps prove otherwise."""
from __future__ import annotations
from datetime import datetime, timezone
from .base import client, CACHE, ProviderError, fnum, mk_quote, now_iso, parse_occ
from ..config import settings

NAME = "Eulerpool (Cboe source)"
BASE = "https://api.eulerpool.com/api/1/market/options"
SAMPLE_KEYS: dict = {}


def enabled():
    return bool(settings.eulerpool_key)


async def _get(path, params=None):
    if not enabled():
        raise ProviderError("EULERPOOL_API_KEY not set")
    params = dict(params or {})
    r = await client().get(BASE + path, params=params, headers={"Authorization": f"Bearer {settings.eulerpool_key}", "Accept": "application/json"})
    if r.status_code in (401, 403):  # older Eulerpool API versions take the key as ?token=
        r = await client().get(BASE + path, params=dict(params, token=settings.eulerpool_key), headers={"Accept": "application/json"})
    if r.status_code in (401, 403):
        raise ProviderError(f"Eulerpool rejected the key (HTTP {r.status_code})")
    if r.status_code == 429:
        raise ProviderError("Eulerpool rate limit reached (HTTP 429)")
    if r.status_code != 200:
        raise ProviderError(f"Eulerpool HTTP {r.status_code}: {r.text[:160]}")
    return r.json()


from zoneinfo import ZoneInfo
ET = ZoneInfo("America/New_York")


def _snapshot_time(v):
    """asOf may be a bare date (end-of-day snapshot): treat it as that session's 16:00 ET close."""
    if not v:
        return None
    s = str(v)
    if len(s) == 10:
        y, m, d = map(int, s.split("-"))
        return datetime(y, m, d, 16, 0, tzinfo=ET).isoformat()
    return _ts(s)


def _ts(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e12 else v, tz=timezone.utc).isoformat()
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).isoformat()
    except Exception:
        return None


def _g(o, *keys):
    for k in keys:
        if k in o and o[k] not in (None, ""):
            return o[k]
    gk = o.get("greeks") or {}
    for k in keys:
        if k in gk:
            return gk[k]
    return None


def _contract(o: dict, kind: str, exp: str, as_of):
    sym = _g(o, "contract", "contractSymbol", "symbol", "option", "option_symbol", "optionSymbol")
    k = fnum(_g(o, "strike", "strike_price", "strikePrice"))
    if k is None and sym:
        p = parse_occ(str(sym))
        if p:
            k = p[4]
    iv = fnum(_g(o, "implied_vol", "iv", "implied_volatility", "impliedVolatility", "impliedVol"))
    if iv is not None and iv > 5:  # percent -> decimal
        iv = iv / 100
    return mk_quote(kind, k, exp, fnum(_g(o, "bid", "bid_price", "bidPrice")), fnum(_g(o, "ask", "ask_price", "askPrice")),
                    fnum(_g(o, "last", "last_price", "lastPrice", "last_trade_price")), iv,
                    fnum(_g(o, "delta")), fnum(_g(o, "gamma")), fnum(_g(o, "theta")), fnum(_g(o, "vega")),
                    fnum(_g(o, "open_interest", "openInterest", "oi")), fnum(_g(o, "volume", "vol")), sym, 100,
                    as_of) | {"last_trade_time": _g(o, "last_trade_time", "lastTradeDate"), "theo": fnum(_g(o, "theo"))}


def _blocks(j: dict) -> list[dict]:
    e = j.get("expirations")
    if isinstance(e, dict):
        return [e]
    if isinstance(e, list):
        return [x for x in e if isinstance(x, dict)]
    if "calls" in j or "puts" in j:
        return [j]
    return []


def parse(j: dict) -> list[dict]:
    as_of = _snapshot_time(j.get("asOf"))
    out = []
    for b in _blocks(j):
        exp = str(b.get("expiration_date") or b.get("expiration") or b.get("date") or "")[:10]
        for side, kind in (("calls", "C"), ("puts", "P")):
            for o in b.get(side) or []:
                if not SAMPLE_KEYS:
                    SAMPLE_KEYS.update({"keys": sorted(o.keys()), "asOf": j.get("asOf")})
                q = _contract(o, kind, exp, as_of)
                if q["strike"] is not None and q["expiry"]:
                    out.append(q)
    return out


async def options_all(symbol: str) -> dict:
    async def fetch():
        j = await _get(f"/{symbol.upper()}", {"expiration": "all"})
        quotes = parse(j)
        if not quotes:
            raise ProviderError(f"Eulerpool returned no contracts for {symbol} (asOf {j.get('asOf')}, {j.get('totalExpirations')} expirations)")
        return {"provider": NAME + (" — end-of-day snapshot" if len(str(j.get("asOf") or "")) == 10 else ""), "realtime": False, "delay_minutes": None, "fetched_at": now_iso(), "as_of": _snapshot_time(j.get("asOf")), "snapshot": "end-of-day" if len(str(j.get("asOf") or "")) == 10 else "intraday",
                "quotes": quotes, "spot": fnum(j.get("underlyingPrice") or j.get("underlying_price") or j.get("price")),
                "sample_keys": dict(SAMPLE_KEYS)}
    return await CACHE.get(("ep_all", symbol), max(settings.delayed_ttl, 60), fetch)
