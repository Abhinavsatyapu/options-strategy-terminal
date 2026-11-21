"""Every listed US stock/ETF symbol, from the Nasdaq Trader symbol directory (public); Alpha Vantage listings as fallback."""
from __future__ import annotations
from .base import client, CACHE, ProviderError
from . import alphavantage

URLS = ["https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
        "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"]


async def _nasdaq():
    rows = []
    for u in URLS:
        r = await client().get(u)
        if r.status_code != 200:
            raise ProviderError(f"nasdaqtrader HTTP {r.status_code}")
        lines = r.text.strip().splitlines()
        hdr = lines[0].split("|")
        for ln in lines[1:]:
            if ln.startswith("File Creation Time"):
                continue
            d = dict(zip(hdr, ln.split("|")))
            sym = d.get("Symbol") or d.get("ACT Symbol")
            if not sym or d.get("Test Issue") == "Y":
                continue
            rows.append({"symbol": sym.replace("$", "-"), "name": d.get("Security Name", ""),
                         "etf": d.get("ETF") == "Y", "exchange": "NASDAQ" if "nasdaqlisted" in u else d.get("Exchange", "")})
    return rows


async def all_symbols():
    async def fetch():
        try:
            return {"source": "Nasdaq Trader symbol directory", "symbols": await _nasdaq()}
        except Exception as e:  # noqa: BLE001
            if alphavantage.enabled():
                ls = await alphavantage.listings()
                return {"source": "Alpha Vantage LISTING_STATUS", "symbols": ls, "note": str(e)}
            raise
    return await CACHE.get(("universe",), 24 * 3600, fetch)


async def search(q: str, limit=25):
    u = await all_symbols()
    q = q.upper().strip()
    if not q:
        return []
    exact = [s for s in u["symbols"] if s["symbol"] == q]
    pre = [s for s in u["symbols"] if s["symbol"].startswith(q) and s["symbol"] != q]
    name = [s for s in u["symbols"] if q in s["name"].upper() and not s["symbol"].startswith(q)]
    return (exact + sorted(pre, key=lambda s: len(s["symbol"])) + name)[:limit]
