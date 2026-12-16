"""Yahoo Finance option chains (no key). Public v7 options endpoint: one call lists the expiries, one call per expiry gives
calls/puts with bid/ask/last/IV/OI/volume. Yahoo's option quotes are delayed (~15 min) and not exchange-grade, so this
feed is always labelled DELAYED, never live. Greeks are computed here from the IV (labelled by the chain code).

Requests use the app's own identifying User-Agent and Yahoo's normal cookie + crumb flow; if Yahoo refuses, the
provider reports the refusal and the next source is tried (no header spoofing)."""
from __future__ import annotations
import asyncio
from datetime import datetime, timezone
from .base import client, CACHE, ProviderError, fnum, mk_quote, now_iso

NAME = "Yahoo Finance options (delayed ~15 min)"
BASE = "https://query2.finance.yahoo.com/v7/finance/options/"
_crumb = {"v": None}
_lock = asyncio.Lock()


async def _get_crumb(force=False):
    async with _lock:
        if _crumb["v"] and not force:
            return _crumb["v"]
        c = client()
        try:
            await c.get("https://fc.yahoo.com/")  # sets Yahoo's session cookie (the page itself answers 404)
        except Exception:  # noqa: BLE001
            pass
        r = await c.get("https://query2.finance.yahoo.com/v1/test/getcrumb")
        if r.status_code != 200 or not r.text or "<" in r.text or len(r.text) > 40:
            raise ProviderError(f"Yahoo refused the options session (crumb HTTP {r.status_code})")
        _crumb["v"] = r.text.strip()
        return _crumb["v"]


async def _get(symbol, date_ts=None):
    params = {}
    if date_ts:
        params["date"] = str(date_ts)
    if _crumb["v"]:  # reuse the session's crumb: one request per call instead of two
        params["crumb"] = _crumb["v"]
    r = await client().get(BASE + symbol.upper(), params=params)
    if r.status_code in (401, 403) or (r.status_code == 200 and "Invalid Crumb" in r.text[:300]):
        for force in (False, True):
            crumb = await _get_crumb(force)
            r = await client().get(BASE + symbol.upper(), params=dict(params, crumb=crumb))
            params["crumb"] = crumb
            if r.status_code == 200:
                break
    if r.status_code == 429:
        raise ProviderError("Yahoo rate limit (HTTP 429)")
    if r.status_code == 404:
        raise ProviderError(f"Yahoo has no options for {symbol} (HTTP 404)")
    if r.status_code != 200:
        raise ProviderError(f"Yahoo options HTTP {r.status_code}")
    res = ((r.json().get("optionChain") or {}).get("result") or [None])[0]
    if not res:
        raise ProviderError(f"Yahoo returned no option chain for {symbol}")
    return res


import gzip, json as _json, os as _os, re as _re
_DIR = _os.path.join(_os.environ.get("EULERPOOL_CACHE_DIR", "/tmp/osit_eulerpool"), "yahoo")  # kept between Actions runs


def _path(symbol, expiry):
    return _os.path.join(_DIR, _re.sub(r"[^A-Z0-9._-]", "_", symbol.upper()) + "_" + expiry + ".json.gz")


def _save(symbol, expiry, c):
    try:
        _os.makedirs(_DIR, exist_ok=True)
        with gzip.open(_path(symbol, expiry), "wt") as f:
            _json.dump(c, f)
    except Exception:  # noqa: BLE001
        pass


def _load(symbol, expiry):
    try:
        with gzip.open(_path(symbol, expiry), "rt") as f:
            return _json.load(f)
    except Exception:  # noqa: BLE001
        return None


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()


def _quote_time(v):
    try:
        return datetime.fromtimestamp(int(v), tz=timezone.utc).isoformat() if v else None
    except (TypeError, ValueError):
        return None


async def _first(symbol):
    async def fetch():
        res = await _get(symbol)
        dates = res.get("expirationDates") or []
        if not dates:
            raise ProviderError(f"Yahoo lists no option expiries for {symbol}")
        return res
    return await CACHE.get(("yo_first", symbol.upper()), 600, fetch)


async def expirations(symbol):
    res = await _first(symbol)
    return [_iso(t) for t in res["expirationDates"]]


def _parse(symbol, res, expiry):
    q = res.get("quote") or {}
    stamp = _quote_time(q.get("regularMarketTime"))
    quotes = []
    for block in res.get("options") or []:
        for kind, rows in (("C", block.get("calls") or []), ("P", block.get("puts") or [])):
            for o in rows:
                k = fnum(o.get("strike"))
                if k is None:
                    continue
                bid, ask = fnum(o.get("bid")), fnum(o.get("ask"))
                iv = fnum(o.get("impliedVolatility"))
                if not bid and not ask:  # market closed: Yahoo zeroes bid/ask and reports a placeholder IV
                    bid = ask = iv = None
                qq = mk_quote(kind, k, expiry, bid if bid else None, ask if ask else None, fnum(o.get("lastPrice")),
                              iv if iv and 0.01 < iv < 5 else None, None, None, None, None,
                              fnum(o.get("openInterest")), fnum(o.get("volume")), o.get("contractSymbol"),
                              100 if (o.get("contractSize") in (None, "REGULAR")) else None, _quote_time(o.get("lastTradeDate")) or stamp)
                qq["last_trade_time"] = _quote_time(o.get("lastTradeDate"))
                quotes.append(qq)
    return quotes, q


async def chain(symbol, expiry):
    async def fetch():
        res0 = await _first(symbol)
        ts = next((t for t in res0["expirationDates"] if _iso(t) == expiry), None)
        if ts is None:
            raise ProviderError(f"Yahoo does not list {expiry} for {symbol}")
        res = res0 if (res0.get("options") and res0["options"][0].get("expirationDate") == ts) else await _get(symbol, ts)
        quotes, q = _parse(symbol, res, expiry)
        if not quotes:
            raise ProviderError(f"Yahoo returned no contracts for {symbol} {expiry}")
        c = {"provider": NAME, "realtime": False, "delay_minutes": 15, "fetched_at": now_iso(),
             "as_of": _quote_time(q.get("regularMarketTime")), "quotes": quotes, "spot": fnum(q.get("regularMarketPrice"))}
        two_sided = sum(1 for x in quotes if x.get("bid") and x.get("ask"))
        if two_sided >= max(1, len(quotes) // 10):  # closed market = all zero
            _save(symbol, expiry, c)
            return c
        old = _load(symbol, expiry)  # market closed: last session's real quotes, labelled (they show as stale -> NO TRADE)
        if old:
            return dict(old, provider=f"{NAME} — last session quotes saved {str(old.get('fetched_at'))[:16].replace('T', ' ')} UTC "
                                      "(Yahoo shows no bid/ask while the market is closed)", fetched_at=now_iso(), saved_session=True)
        raise ProviderError(f"Yahoo shows no bid/ask for {symbol} {expiry} while the US options market is closed "
                            "(opens 9:30 ET = 8:00 PM IST), and no earlier session is saved yet. Quotes appear once the market opens.")
    return await CACHE.get(("yo_chain", symbol.upper(), expiry), 60, fetch)
