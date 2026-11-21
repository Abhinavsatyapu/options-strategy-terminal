"""Eulerpool options chain (free tier: 100k requests/month). Field names from the public docs example:
{ticker, expiration, calls:[{strike,bid,ask,iv,delta,gamma,theta,volume,...}], puts:[...]}.
The docs do not state the free-plan delay, so data is labelled DELAYED unless a timestamp proves otherwise."""
from __future__ import annotations
from datetime import datetime, timezone
from .base import client, CACHE, ProviderError, fnum, mk_quote, now_iso
from ..config import settings

NAME = "Eulerpool"
BASE = "https://api.eulerpool.com/v1/options"


def enabled():
    return bool(settings.eulerpool_key)


async def _get(path, params=None):
    if not enabled():
        raise ProviderError("EULERPOOL_API_KEY not set")
    r = await client().get(BASE + path, params=params or {}, headers={"Authorization": f"Bearer {settings.eulerpool_key}"})
    if r.status_code in (401, 403):
        raise ProviderError(f"Eulerpool rejected the key (HTTP {r.status_code})")
    if r.status_code == 429:
        raise ProviderError("Eulerpool rate limit reached (HTTP 429)")
    if r.status_code != 200:
        raise ProviderError(f"Eulerpool HTTP {r.status_code}")
    return r.json()


def _ts(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(v / 1000 if v > 1e12 else v, tz=timezone.utc).isoformat()
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).isoformat()
    except Exception:
        return None


def _parse_chain(j: dict, symbol: str) -> list[dict]:
    exp = j.get("expiration") or j.get("expiry")
    out = []
    for side, kind in (("calls", "C"), ("puts", "P")):
        for o in j.get(side) or []:
            e = o.get("expiration") or exp
            q = mk_quote(kind, fnum(o.get("strike")), e, fnum(o.get("bid")), fnum(o.get("ask")),
                         fnum(o.get("last") or o.get("last_price") or o.get("lastPrice")),
                         fnum(o.get("iv") or o.get("implied_volatility") or o.get("impliedVolatility")),
                         fnum(o.get("delta")), fnum(o.get("gamma")), fnum(o.get("theta")), fnum(o.get("vega")),
                         fnum(o.get("open_interest") or o.get("openInterest") or o.get("oi")), fnum(o.get("volume")),
                         o.get("contract") or o.get("symbol") or o.get("contractSymbol"), 100,
                         _ts(o.get("timestamp") or o.get("updated") or o.get("quote_time") or j.get("timestamp")))
            if q["strike"] is not None and q["expiry"]:
                out.append(q)
    return out


async def expirations(symbol: str) -> list[str]:
    async def fetch():
        j = await _get(f"/{symbol.upper()}/chain")
        exps = j.get("expirations") or j.get("expiration_dates") or []
        if not exps:
            exps = sorted({q["expiry"] for q in _parse_chain(j, symbol)})
        if not exps:
            raise ProviderError(f"Eulerpool returned no expirations for {symbol}")
        return [str(e)[:10] for e in exps]
    return await CACHE.get(("ep_exp", symbol), 600, fetch)


async def chain(symbol: str, expiry: str) -> dict:
    async def fetch():
        j = await _get(f"/{symbol.upper()}/chain", {"expiration": expiry})
        quotes = [q for q in _parse_chain(j, symbol) if q["expiry"] == expiry]
        if not quotes:
            raise ProviderError(f"Eulerpool returned an empty chain for {symbol} {expiry}")
        return {"provider": NAME, "realtime": False, "delay_minutes": None, "fetched_at": now_iso(), "quotes": quotes,
                "spot": fnum(j.get("underlying_price") or j.get("underlyingPrice") or j.get("spot"))}
    return await CACHE.get(("ep_chain", symbol, expiry), settings.delayed_ttl, fetch)
