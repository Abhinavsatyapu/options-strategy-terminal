"""MarketData.app options chains (REST, Bearer token). Real-time on the Trader plan for non-professionals;
free/Starter plans are delayed. Live vs delayed is decided from each quote's own 'updated' timestamp, never assumed."""
from __future__ import annotations
from datetime import datetime, timezone
from .base import client, CACHE, ProviderError, NotEntitled, fnum, mk_quote, now_iso, parse_occ
from ..config import settings

NAME = "MarketData.app"
BASE = "https://api.marketdata.app/v1"


def enabled():
    return bool(settings.marketdata_token)


async def _get(path, params=None):
    if not enabled():
        raise ProviderError("no API key")
    r = await client().get(BASE + path, params=params or {},
                           headers={"Authorization": f"Bearer {settings.marketdata_token}", "Accept": "application/json"})
    if r.status_code in (401, 402, 403):
        raise NotEntitled(f"MarketData HTTP {r.status_code}: {r.text[:120]}")
    if r.status_code not in (200, 203):
        raise ProviderError(f"MarketData HTTP {r.status_code}: {r.text[:120]}")
    j = r.json()
    if j.get("s") not in ("ok", None):
        raise ProviderError(f"MarketData: {j.get('errmsg') or j.get('s')}")
    return j


async def expirations(symbol):
    async def fetch():
        j = await _get(f"/options/expirations/{symbol}/")
        exps = sorted(str(e)[:10] for e in (j.get("expirations") or []))
        if not exps:
            raise ProviderError("has no options for this ticker")
        return exps
    return await CACHE.get(("md_exp", symbol), 900, fetch)


def _col(j, k, i):
    v = j.get(k)
    return v[i] if isinstance(v, list) and i < len(v) else None


def parse_chain(j, expiry):
    syms = j.get("optionSymbol") or []
    out, newest = [], 0
    for i, occ in enumerate(syms):
        p = parse_occ(occ)
        side = (_col(j, "side", i) or "").lower()
        kind = "C" if side.startswith("c") else "P" if side.startswith("p") else (p[3] if p else None)
        strike = fnum(_col(j, "strike", i)) or (p[4] if p else None)
        if not kind or not strike:
            continue
        upd = _col(j, "updated", i)
        qt = datetime.fromtimestamp(upd, tz=timezone.utc).isoformat() if isinstance(upd, (int, float)) and upd > 0 else None
        newest = max(newest, upd or 0) if isinstance(upd, (int, float)) else newest
        out.append(mk_quote(kind, strike, expiry, fnum(_col(j, "bid", i)), fnum(_col(j, "ask", i)), fnum(_col(j, "last", i)),
                            fnum(_col(j, "iv", i)), fnum(_col(j, "delta", i)), fnum(_col(j, "gamma", i)), fnum(_col(j, "theta", i)),
                            fnum(_col(j, "vega", i)), fnum(_col(j, "openInterest", i)), fnum(_col(j, "volume", i)), occ,
                            None if (p and p[1]) else 100, qt))
    return out, newest


async def chain(symbol, expiry):
    async def fetch():
        j = await _get(f"/options/chain/{symbol}/", {"expiration": expiry})
        quotes, newest = parse_chain(j, expiry)
        if not quotes:
            raise ProviderError("empty MarketData chain")
        age = datetime.now(timezone.utc).timestamp() - newest if newest else None
        live = age is not None and age < 300
        return {"provider": NAME + (" (real-time)" if live else " (delayed or market closed)"), "realtime": live,
                "delay_minutes": 0 if live else (round(age / 60) if age and age < 7200 else None),
                "fetched_at": now_iso(), "quotes": quotes}
    # each chain call costs credits per contract; refresh at most every MARKETDATA_TTL seconds
    return await CACHE.get(("md_chain", symbol, expiry), settings.marketdata_ttl, fetch)
