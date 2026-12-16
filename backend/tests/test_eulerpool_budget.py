"""Eulerpool free plan (~1,000 calls/month): reuse a saved end-of-day chain until a newer close exists; stop on quota."""
import asyncio
from datetime import datetime, timezone

import httpx
import pytest

from app.providers import eulerpool as ep
from app.providers.base import ProviderError


def _utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def test_eod_chain_reused_until_next_close():
    c = {"snapshot": "end-of-day", "fetched_at": "2026-12-15T23:00:00+00:00"}  # Tue 18:00 ET, after Tue's close
    assert ep._still_current(c, _utc("2026-12-16T15:00:00"))      # Wed 10:00 ET: nothing newer yet
    assert not ep._still_current(c, _utc("2026-12-16T22:30:00"))  # Wed 17:30 ET: Wednesday's close is out


def test_eod_chain_from_friday_reused_over_weekend():
    c = {"snapshot": "end-of-day", "fetched_at": "2026-12-18T22:30:00+00:00"}  # Fri 17:30 ET
    assert ep._still_current(c, _utc("2026-12-20T12:00:00"))      # Sunday


def test_intraday_chain_reuse_window():
    c = {"snapshot": "intraday", "fetched_at": "2026-12-16T15:00:00+00:00"}
    assert ep._still_current(c, _utc("2026-12-16T16:00:00"))
    assert not ep._still_current(c, _utc("2026-12-16T19:30:00"))


def test_monthly_quota_stops_further_calls(monkeypatch):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(429, headers={"x-ratelimit-window": "month", "x-ratelimit-limit": "1000",
                                            "x-ratelimit-reset": "1798761600"}, json={"code": "monthly_quota_exceeded"})
    cl = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(ep, "client", lambda: cl)
    monkeypatch.setattr(ep.settings, "eulerpool_key", "k")
    monkeypatch.setattr(ep, "QUOTA_OUT", "")
    with pytest.raises(ProviderError, match="quota used up.*01 Jan 2027"):
        asyncio.run(ep._get("/AAPL"))
    n = len(calls)
    with pytest.raises(ProviderError, match="quota used up"):
        asyncio.run(ep._get("/HOOD"))
    assert len(calls) == n  # no request once the quota is known to be gone


def test_eod_chain_with_old_as_of_retried_after_3h():
    # fetched after Wed's close-ready time but Eulerpool still served Tuesday's close
    c = {"snapshot": "end-of-day", "fetched_at": "2026-12-16T22:30:00+00:00", "as_of": "2026-12-15T16:00:00-05:00"}
    assert ep._still_current(c, _utc("2026-12-16T23:00:00"))       # within 3 h: reuse (protects the quota)
    assert not ep._still_current(c, _utc("2026-12-17T02:00:00"))   # after 3 h: fetch again
