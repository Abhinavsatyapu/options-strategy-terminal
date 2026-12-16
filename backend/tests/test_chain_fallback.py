"""If the chosen lazy source can't give the chain (e.g. Yahoo with the market closed), the next source is used."""
import asyncio
from app import market
from app.providers.base import ProviderError


def test_lazy_failure_falls_back(monkeypatch):
    calls = []

    async def fake_all(symbol, skip=()):
        calls.append(tuple(skip))
        if "yahoo" not in skip:
            return {"provider": "Yahoo", "realtime": False, "lazy": "yahoo", "expirations": ["2026-12-24"], "fetched_at": "x", "quotes": []}
        return {"provider": "Saved EOD", "realtime": False, "fetched_at": "x", "expirations": ["2026-12-24"],
                "quotes": [{"kind": "C", "strike": 100.0, "expiry": "2026-12-24", "bid": 1.0, "ask": 1.2, "mid": 1.1, "iv": 0.5, "multiplier": 100}]}

    async def boom(symbol, expiry):
        raise ProviderError("Yahoo shows no bid/ask while the market is closed")
    monkeypatch.setattr(market, "options_all", fake_all)
    monkeypatch.setattr(market.yahoo_options, "chain", boom)
    out = asyncio.run(market.chain("MU", "2026-12-24", 100.0, 0.02))
    assert calls == [(), ("yahoo",)]
    assert "Saved EOD" in str(out)


def test_lazy_failure_without_alternative_keeps_original_error(monkeypatch):
    async def fake_all(symbol, skip=()):
        if skip:
            raise ProviderError("No options chain available")
        return {"provider": "Yahoo", "realtime": False, "lazy": "yahoo", "expirations": ["2026-12-24"], "fetched_at": "x", "quotes": []}

    async def boom(symbol, expiry):
        raise ProviderError("market is closed")
    monkeypatch.setattr(market, "options_all", fake_all)
    monkeypatch.setattr(market.yahoo_options, "chain", boom)
    import pytest
    with pytest.raises(ProviderError, match="market is closed"):
        asyncio.run(market.chain("MU", "2026-12-24", 100.0, 0.02))


def test_recent_tickers_from_jobs(monkeypatch):
    from app import cfjob
    rows = [{"key": "t:MU:", "body": "{}"}, {"key": "t:HOOD:2026-12-24", "body": "{}"},
            {"key": "q:abc", "body": '{"kind":"request","body":{"symbol":"amd","expiry":"2026-12-24"}}'},
            {"key": "q:def", "body": '{"kind":"request","path":"/api/scanner","body":{"symbols":["X"]}}'},
            {"key": "t:MU:2026-12-31", "body": "{}"}]
    monkeypatch.setattr(cfjob, "d1", lambda sql, params=None: rows)
    assert cfjob.recent_tickers() == ["MU", "HOOD", "AMD"]
