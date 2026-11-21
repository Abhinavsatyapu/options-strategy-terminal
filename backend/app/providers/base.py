from __future__ import annotations
import asyncio
import re
import time
from datetime import datetime, timezone
import httpx

UA = {"User-Agent": "Mozilla/5.0 (OptionsStrategyIntelligenceTerminal/1.0)", "Accept": "application/json,text/csv,*/*"}


class ProviderError(Exception):
    pass


class NotEntitled(ProviderError):
    """The key/plan does not include this dataset (e.g. Alpha Vantage returns sample data)."""


class TTLCache:
    def __init__(self):
        self._d: dict = {}
        self._locks: dict = {}

    async def get(self, key, ttl, fn):
        now = time.time()
        hit = self._d.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            hit = self._d.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
            val = await fn()
            self._d[key] = (time.time(), val)
            return val

    def peek(self, key):
        return self._d.get(key)


CACHE = TTLCache()
_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0), headers=UA, follow_redirects=True)
    return _client


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


OCC = re.compile(r"^([A-Z.]{1,6}?)(\d?)(\d{6})([CP])(\d{8})$")


def parse_occ(sym: str):
    """Parse an OCC option symbol. Returns (root, adjusted_flag, expiry 'YYYY-MM-DD', kind, strike) or None."""
    s = sym.replace(" ", "").upper()
    m = re.match(r"^([A-Z.]+?)(\d*)(\d{6})([CP])(\d{8})$", s)
    if not m:
        return None
    root, adj, ymd, kind, k = m.groups()
    exp = f"20{ymd[0:2]}-{ymd[2:4]}-{ymd[4:6]}"
    return root, bool(adj), exp, kind, int(k) / 1000.0


def fnum(x):
    try:
        if x is None or x == "" or x == "-":
            return None
        v = float(x)
        return v
    except (TypeError, ValueError):
        return None


def mk_quote(kind, strike, expiry, bid, ask, last=None, iv=None, delta=None, gamma=None, theta=None, vega=None,
             oi=None, volume=None, contract=None, multiplier=100, quote_time=None):
    mid = (bid + ask) / 2 if bid is not None and ask is not None and ask > 0 else None
    return {"kind": kind, "strike": strike, "expiry": expiry, "bid": bid, "ask": ask, "mid": mid, "last": last,
            "iv": iv, "delta": delta, "gamma": gamma, "theta": theta, "vega": vega, "oi": oi, "volume": volume,
            "contract": contract, "multiplier": multiplier, "quote_time": quote_time}
