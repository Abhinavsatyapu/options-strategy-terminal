"""Yahoo option chains: crumb flow, expiries, per-expiry chain, always labelled delayed."""
import asyncio
import httpx
from app.providers import yahoo_options as yo
from app.providers.base import CACHE

T1, T2 = 1797984000, 1798588800  # 2026-12-23, 2026-12-30 (UTC dates)


def _payload(ts):
    return {"optionChain": {"result": [{"expirationDates": [T1, T2],
        "quote": {"regularMarketPrice": 120.5, "regularMarketTime": 1797800000},
        "options": [{"expirationDate": ts,
                     "calls": [{"contractSymbol": "HOOD261223C00120000", "strike": 120, "bid": 3.1, "ask": 3.3, "lastPrice": 3.2,
                                "impliedVolatility": 0.62, "openInterest": 900, "volume": 50, "lastTradeDate": 1797799000, "contractSize": "REGULAR"}],
                     "puts": [{"contractSymbol": "HOOD261223P00120000", "strike": 120, "bid": 2.8, "ask": 3.0, "lastPrice": 2.9,
                               "impliedVolatility": 0.6, "openInterest": 700, "volume": 40, "lastTradeDate": 1797799000, "contractSize": "REGULAR"}]}]}]}}


def test_crumb_then_chain(monkeypatch, tmp_path):
    monkeypatch.setattr(yo, "_DIR", str(tmp_path))
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if req.url.host == "fc.yahoo.com":
            return httpx.Response(404, headers={"set-cookie": "A3=x; Domain=.yahoo.com; Path=/"})
        if req.url.path.endswith("/getcrumb"):
            return httpx.Response(200, text="abcCRUMB")
        if "crumb" not in req.url.params:
            return httpx.Response(401, json={"finance": {"error": {"description": "Invalid Crumb"}}})
        d = req.url.params.get("date")
        return httpx.Response(200, json=_payload(int(d) if d else T1))
    cl = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(yo, "client", lambda: cl)
    yo._crumb["v"] = None
    CACHE.clear() if hasattr(CACHE, "clear") else None

    async def run():
        exps = await yo.expirations("HOOD")
        c = await yo.chain("HOOD", "2026-12-30")
        return exps, c
    exps, c = asyncio.run(run())
    assert exps == ["2026-12-23", "2026-12-30"]
    assert c["realtime"] is False and c["delay_minutes"] == 15 and "delayed" in c["provider"]
    assert {q["kind"] for q in c["quotes"]} == {"C", "P"}
    call = next(q for q in c["quotes"] if q["kind"] == "C")
    assert call["mid"] == 3.2 and call["iv"] == 0.62 and call["multiplier"] == 100 and call["expiry"] == "2026-12-30"
    assert any("getcrumb" in u for u in seen) and any(f"date={T2}" in u for u in seen)


def _closed_payload(ts):
    p = _payload(ts)
    for side in ("calls", "puts"):
        for o in p["optionChain"]["result"][0]["options"][0][side]:
            o.update(bid=0, ask=0, impliedVolatility=0.03125)
    return p


def test_market_closed_uses_saved_session_or_explains(monkeypatch, tmp_path):
    import pytest
    from app.providers.base import ProviderError
    monkeypatch.setattr(yo, "_DIR", str(tmp_path))
    state = {"closed": False}

    def handler(req):
        d = int(req.url.params.get("date") or T1)
        return httpx.Response(200, json=_closed_payload(d) if state["closed"] else _payload(d))
    cl = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(yo, "client", lambda: cl)
    CACHE._d.clear()
    state["closed"] = True
    with pytest.raises(ProviderError, match="market is closed"):  # nothing saved yet: honest error, no fake prices
        asyncio.run(yo.chain("MU", "2026-12-23"))
    CACHE._d.clear(); state["closed"] = False
    asyncio.run(yo.chain("MU", "2026-12-23"))          # open market: two-sided quotes saved
    CACHE._d.clear(); state["closed"] = True
    c = asyncio.run(yo.chain("MU", "2026-12-23"))      # closed again: last session's real quotes, labelled
    assert c["saved_session"] and "last session quotes" in c["provider"]
    assert all(q["bid"] and q["ask"] for q in c["quotes"])
