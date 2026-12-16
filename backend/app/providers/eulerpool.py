"""Eulerpool options chain (free key). Endpoint: GET https://api.eulerpool.com/api/1/market/options/{ticker}?expiration=all
Response: {ticker, asOf, totalExpirations, returnedExpirations, expirations: {expiration_date, calls, puts} | [..]}.
Per-contract field names are not documented, so several common spellings are accepted and the first contract's keys are
recorded for verification. Data is labelled DELAYED unless timestamps prove otherwise."""
from __future__ import annotations
import time
from datetime import datetime, timezone
from .base import client, CACHE, ProviderError, fnum, mk_quote, now_iso, parse_occ
from ..config import settings

NAME = "Eulerpool (Cboe source)"
QUOTA_RESET = 0.0  # epoch seconds when the exhausted quota renews
QUOTA_OUT = ""  # set once the plan's monthly/daily quota is exhausted: later calls in this process fail without a request
BASE = "https://api.eulerpool.com/api/1/market/options"
SAMPLE_KEYS: dict = {}


def enabled():
    return bool(settings.eulerpool_key)


def _quota_check(r):
    """Monthly/daily quota exhausted -> remember it until the reset and stop (waiting cannot help; every call counts)."""
    global QUOTA_OUT, QUOTA_RESET
    if r.status_code != 429 or not (r.headers.get("x-ratelimit-window") in ("month", "day") or "quota" in r.text.lower()):
        return
    reset = r.headers.get("x-ratelimit-reset")
    try:
        QUOTA_RESET = float(reset) if reset else time.time() + 3600
        when = datetime.fromtimestamp(QUOTA_RESET, tz=timezone.utc).strftime("%d %b %Y")
    except ValueError:
        QUOTA_RESET, when = time.time() + 3600, "next period"
    QUOTA_OUT = (f"Eulerpool {r.headers.get('x-ratelimit-window') or 'plan'} quota used up "
                 f"({r.headers.get('x-ratelimit-limit') or '?'} requests); resets {when}")
    raise ProviderError(QUOTA_OUT)


async def _get(path, params=None):
    global QUOTA_OUT
    if not enabled():
        raise ProviderError("EULERPOOL_API_KEY not set")
    if QUOTA_OUT and time.time() < QUOTA_RESET:
        raise ProviderError(QUOTA_OUT)
    QUOTA_OUT = ""
    params = dict(params or {})
    r = await client().get(BASE + path, params=params, headers={"Authorization": f"Bearer {settings.eulerpool_key}", "Accept": "application/json"})
    if r.status_code in (401, 403):  # older Eulerpool API versions take the key as ?token=
        r = await client().get(BASE + path, params=dict(params, token=settings.eulerpool_key), headers={"Accept": "application/json"})
    if r.status_code in (401, 403):
        raise ProviderError(f"Eulerpool rejected the key (HTTP {r.status_code})")
    _quota_check(r)
    if r.status_code == 429:  # short burst limit: wait as told (capped), then try twice more
        import asyncio
        for attempt in range(2):
            try:
                wait = min(float(r.headers.get("retry-after") or 0) or (5.0 * (attempt + 1)), 30.0)
            except ValueError:
                wait = 5.0 * (attempt + 1)
            await asyncio.sleep(wait)
            r = await client().get(BASE + path, params=params, headers={"Authorization": f"Bearer {settings.eulerpool_key}", "Accept": "application/json"})
            _quota_check(r)
            if r.status_code != 429:
                break
    if r.status_code == 429:
        hints = {k: v for k, v in r.headers.items() if k.lower().startswith(("x-ratelimit", "ratelimit", "retry-after"))}
        raise ProviderError(f"Eulerpool rate limit reached (HTTP 429){' ' + str(hints) if hints else ''}: {r.text[:200]}")
    if r.status_code >= 500:  # Cloudflare 52x = Eulerpool's servers unreachable: two short retries
        import asyncio
        for wait in (1.5, 4.0):
            await asyncio.sleep(wait)
            r = await client().get(BASE + path, params=params, headers={"Authorization": f"Bearer {settings.eulerpool_key}", "Accept": "application/json"})
            if r.status_code < 500:
                break
    if r.status_code >= 520:
        raise ProviderError(f"Eulerpool's servers are down (Cloudflare HTTP {r.status_code}) — their outage, not ours")
    if r.status_code != 200:
        raise ProviderError(f"Eulerpool HTTP {r.status_code}: {r.text[:160]}")
    return r.json()


# Last good chain per symbol: memory + disk (survives until the server instance is replaced)
import gzip, json as _json, os as _os
LAST_GOOD: dict = {}
_DIR = "/tmp/osit_eulerpool"


def _save(symbol, c):
    LAST_GOOD[symbol] = c
    try:
        _os.makedirs(_DIR, exist_ok=True)
        with gzip.open(f"{_DIR}/{symbol}.json.gz", "wt") as f:
            _json.dump(c, f)
    except Exception:  # noqa: BLE001
        pass


def _load(symbol):
    if symbol in LAST_GOOD:
        return LAST_GOOD[symbol]
    try:
        with gzip.open(f"{_DIR}/{symbol}.json.gz", "rt") as f:
            return _json.load(f)
    except Exception:  # noqa: BLE001
        return None


from zoneinfo import ZoneInfo
ET = ZoneInfo("America/New_York")
_DIR = _os.environ.get("EULERPOOL_CACHE_DIR", _DIR)
INTRADAY_REUSE_H = float(_os.environ.get("EULERPOOL_INTRADAY_REUSE_HOURS", "3"))


def _last_close_ready(now=None):
    """Most recent weekday 17:00 ET (an hour after the close, when end-of-day data should be published)."""
    from datetime import timedelta
    t = (now or datetime.now(timezone.utc)).astimezone(ET)
    c = t.replace(hour=17, minute=0, second=0, microsecond=0)
    if t < c:
        c -= timedelta(days=1)
    while c.weekday() >= 5:
        c -= timedelta(days=1)
    return c


def _still_current(c, now=None):
    """True when a saved chain is as new as anything Eulerpool could return now."""
    try:
        fetched = datetime.fromisoformat(str(c.get("fetched_at")).replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001
        return False
    now = now or datetime.now(timezone.utc)
    if c.get("snapshot") == "end-of-day":
        ready = _last_close_ready(now)
        if fetched < ready:
            return False
        as_of = str(c.get("as_of") or "")[:10]
        if as_of and as_of < ready.date().isoformat():  # Eulerpool hadn't published that close yet: one retry after 3 h
            return (now - fetched).total_seconds() < 3 * 3600
        return True
    return (now - fetched).total_seconds() < INTRADAY_REUSE_H * 3600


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
    async def fetch_or_saved():
        old = _load(symbol.upper())
        if old and _still_current(old):  # free plan = end-of-day data and ~1,000 calls/month: reuse until a newer close exists
            return dict(old, reused=True)
        try:
            c = await fetch()
            _save(symbol.upper(), c)
            return c
        except ProviderError as e:
            if not old:
                raise
            return dict(old, provider=f"{NAME} — saved snapshot from {str(old.get('as_of') or '')[:10]} (Eulerpool unavailable)",
                        outage=str(e), fetched_at=now_iso())
    return await CACHE.get(("ep_all", symbol), max(settings.delayed_ttl, 60), fetch_or_saved)


async def probe_v1(symbol: str, expiry: str) -> list[dict]:
    """Diagnostic: Eulerpool documents a newer chain route (/v1/options/{T}/chain). Record what it returns on this key —
    status, top-level keys, first contract and every time-like field — to learn whether it is intraday (delayed) or EOD."""
    out = []
    hdr = {"Authorization": f"Bearer {settings.eulerpool_key}", "Accept": "application/json"}
    import re as _re
    def walk_times(o, acc, depth=0):
        if depth > 4 or len(acc) > 12:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                if isinstance(v, (str, int, float)) and _re.search(r"time|asof|date|updated|timestamp|delay", k, _re.I):
                    acc[k] = v
                elif isinstance(v, (dict, list)):
                    walk_times(v, acc, depth + 1)
        elif isinstance(o, list) and o:
            walk_times(o[0], acc, depth + 1)
    def first_leaf(o, depth=0):
        while depth < 5:
            if isinstance(o, dict):
                lst = next((v for v in o.values() if isinstance(v, list) and v), None)
                if lst is None:
                    return {k: v for k, v in list(o.items())[:25] if not isinstance(v, (dict, list))}
                o = lst
            elif isinstance(o, list) and o:
                o = o[len(o) // 2]
            else:
                return o
            depth += 1
        return str(o)[:400]
    base = "https://api.eulerpool.com/api/1"
    for path, params in ((f"/equity-extended/options-chain/{symbol}", {"expiration": expiry}),
                         (f"/derivatives/options/greeks/{symbol}", {"expiration": expiry}),
                         (f"/market/options-flow/{symbol}", {}),
                         (f"/derivatives/options/flow/{symbol}", {})):
        rec = {"path": path}
        try:
            r = await client().get(base + path, params=params, headers=hdr)
            rec["status"] = r.status_code
            if r.status_code == 200:
                j = r.json()
                rec["top"] = list(j.keys())[:15] if isinstance(j, dict) else f"list[{len(j)}]"
                t = {}
                walk_times(j, t)
                rec["times"] = t
                rec["sample"] = first_leaf(j)
            else:
                rec["body"] = r.text[:160]
        except Exception as e:  # noqa: BLE001
            rec["error"] = repr(e)[:160]
        out.append(rec)
    return out
