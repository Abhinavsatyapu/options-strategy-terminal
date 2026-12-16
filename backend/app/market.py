"""Provider orchestration: tries providers in order, records which one served each dataset and why others failed."""
from __future__ import annotations
import math
from datetime import date, datetime, timezone, timedelta
from .config import settings
from .providers import alphavantage as av, finnhub, alpaca, marketdata, cboe, tradier, yahoo, perps, eulerpool, yahoo_options
from .providers.base import ProviderError, NotEntitled, now_iso
from .engine.risk import quote_issues
from .engine import bs

STATUS: dict = {}  # dataset -> provider status, surfaced on Settings & Data page


def _note(dataset, provider, ok, msg=None, realtime=None):
    STATUS.setdefault(dataset, {})[provider] = {"ok": ok, "message": msg, "realtime": realtime, "at": now_iso()}


async def options_all(symbol: str, skip: tuple = ()) -> dict:
    """Full chain from the first provider that returns real data."""
    errors = {}
    for name in settings.options_providers:
        if name in skip:
            continue
        try:
            if name == "alphavantage":
                if not av.enabled():
                    raise ProviderError("no API key")
                if not settings.alphavantage_premium:
                    raise ProviderError("free Alpha Vantage key kept for the earnings calendar (options need a premium key); not needed")
                c = await av.options_all(symbol)
            elif name == "marketdata":
                if not marketdata.enabled():
                    raise ProviderError("no API key")
                exps = await marketdata.expirations(symbol)
                c = {"provider": marketdata.NAME, "realtime": True, "expirations": exps, "lazy": "marketdata",
                     "delay_minutes": None, "fetched_at": now_iso(), "quotes": []}
            elif name == "alpaca":
                if not alpaca.enabled():
                    raise ProviderError("no API key")
                exps = await alpaca.expirations(symbol)
                c = {"provider": alpaca.label(), "realtime": True, "expirations": exps, "lazy": "alpaca",
                     "delay_minutes": 0, "fetched_at": now_iso(), "quotes": []}
            elif name == "cboe":
                c = await cboe.options_all(symbol)
            elif name == "finnhub":
                if not finnhub.enabled():
                    raise ProviderError("no API key")
                c = await finnhub.options_all(symbol)
            elif name == "tradier":
                if not tradier.enabled():
                    raise ProviderError("no token")
                exps = await tradier.expirations(symbol)
                c = {"provider": tradier.NAME + (" sandbox" if settings.tradier_sandbox else ""), "realtime": not settings.tradier_sandbox,
                     "expirations": exps, "lazy": "tradier", "delay_minutes": 0 if not settings.tradier_sandbox else 15, "fetched_at": now_iso(), "quotes": []}
            elif name == "yahoo":
                exps = await yahoo_options.expirations(symbol)
                c = {"provider": yahoo_options.NAME, "realtime": False, "expirations": exps, "lazy": "yahoo",
                     "delay_minutes": 15, "fetched_at": now_iso(), "quotes": []}
            elif name == "eulerpool":
                if not eulerpool.enabled():
                    raise ProviderError("no API key")
                c = await eulerpool.options_all(symbol)
            else:
                continue
            _note("options", name, True, c.get("provider"), c.get("realtime"))
            STATUS["options"][name]["delay_minutes"] = c.get("delay_minutes")
            c["fallback_errors"] = errors
            return c
        except NotEntitled as e:
            errors[name] = f"not entitled: {e}"
            _note("options", name, False, str(e))
        except Exception as e:  # noqa: BLE001
            errors[name] = str(e)
            _note("options", name, False, str(e))
    why = "; ".join(f"{k}: {_short(v)}" for k, v in errors.items())
    raise ProviderError(f"No options chain available for {symbol}. {why}.")


def _short(msg: str) -> str:
    m = str(msg)
    if "no API key" in m or "no token" in m:
        return "not connected"
    if "No options data" in m or "HTTP 404" in m:
        return "has no options for this ticker"
    if "HTTP 403" in m:
        return "refuses cloud servers"
    return m[:80]


def weekly_default(exps: list[str], today: date | None = None) -> str | None:
    """Your rule: Mon/Tue (and Sat/Sun) -> this week's Friday; Wed/Thu/Fri -> next week's Friday.
    'Today' is the US Eastern date. If that Friday is not listed (market holiday), use the listed day just before it
    in the same week, else the next listed Friday."""
    from zoneinfo import ZoneInfo
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    wd = today.weekday()
    to_fri = (4 - wd) % 7
    target = today + timedelta(days=to_fri + (7 if wd in (2, 3, 4) else 0))
    if target.isoformat() in exps:
        return target.isoformat()
    same_week = [e for e in exps if target - timedelta(days=4) <= date.fromisoformat(e) < target and date.fromisoformat(e) > today]
    if same_week:
        return max(same_week)
    later = [e for e in exps if date.fromisoformat(e) > target and date.fromisoformat(e).weekday() == 4]
    return min(later) if later else (exps[0] if exps else None)


async def expirations(symbol: str) -> dict:
    c = await options_all(symbol)
    exps = c.get("expirations") or sorted({q["expiry"] for q in c["quotes"] if q.get("expiry")})
    today = date.today().isoformat()
    exps = [e for e in exps if e >= today]
    wk = {e: date.fromisoformat(e).weekday() == 4 for e in exps}
    return {"symbol": symbol.upper(), "expirations": exps, "weekly": wk, "default": weekly_default(exps),
            "default_rule": "Mon/Tue: this Friday; Wed/Thu/Fri: next week's Friday (weekly expiry, as in the PDF)", "provider": c["provider"], "realtime": c["realtime"],
            "delay_minutes": c.get("delay_minutes"), "fetched_at": c["fetched_at"], "fallback_errors": c.get("fallback_errors")}


async def chain(symbol: str, expiry: str, spot: float, T: float) -> dict:
    c = await options_all(symbol)
    tried = ()
    while c.get("lazy"):
        try:
            cc = await {"alpaca": alpaca, "marketdata": marketdata, "yahoo": yahoo_options}.get(c["lazy"], tradier).chain(symbol, expiry)
        except ProviderError as e:  # e.g. Yahoo with the market closed and no saved session: try the next source
            _note("options", c["lazy"], False, str(e))
            tried += (c["lazy"],)
            try:
                c = await options_all(symbol, skip=tried)
            except ProviderError:
                raise e
            continue
        quotes = [dict(q) for q in cc["quotes"]]
        c = {**c, **{k: cc[k] for k in ("provider", "realtime", "delay_minutes", "fetched_at", "as_of", "saved_session") if k in cc}}
        break
    else:  # non-lazy source (whole chain already in hand)
        quotes = [dict(q) for q in c["quotes"] if q.get("expiry") == expiry]
    exps = c.get("expirations") or sorted({q["expiry"] for q in c["quotes"]})
    if expiry not in exps:
        raise ProviderError(f"Expiry {expiry} is not listed for {symbol}. Listed: {', '.join(exps[:12])}")
    delayed = not c["realtime"]
    now = datetime.now(timezone.utc)
    r = settings.risk_free
    for q in quotes:
        iss = quote_issues(q, delayed, now)
        if q.get("multiplier") is None:
            iss.append("adjusted/non-standard contract")
        # IV: provider IV if sane, else solve from mid
        if (not q.get("iv") or q["iv"] <= 0 or q["iv"] > 5) and q.get("mid") and T > 0:
            q["iv"] = bs.implied_vol(q["kind"], q["mid"], spot, q["strike"], T, r)
            q["iv_source"] = "solved from mid"
        elif q.get("iv"):
            q["iv_source"] = c["provider"]
        if not q.get("iv"):
            iss.append("no implied volatility")
        q["issues"] = iss
        q["stale"] = any(i.startswith("stale") for i in iss)
        q["usable"] = all(i.startswith(("stale", "warn")) for i in iss)  # stale and wide-but-cheap are flagged, not dropped
    repriced = _reprice_stale(quotes, spot, T, r) if delayed and quotes and all(q.get("stale") for q in quotes) else None
    strikes = sorted({q["strike"] for q in quotes})
    missing = [k for k in strikes if not any(q["strike"] == k and q["kind"] == "C" for q in quotes)
               or not any(q["strike"] == k and q["kind"] == "P" for q in quotes)]
    return {"symbol": symbol.upper(), "expiry": expiry, "provider": c["provider"], "realtime": c["realtime"],
            "delay_minutes": c.get("delay_minutes"), "fetched_at": c["fetched_at"], "as_of": c.get("as_of"),
            "quotes": sorted(quotes, key=lambda q: (q["strike"], q["kind"])), "strikes": strikes,
            "strikes_missing_a_side": missing, "fallback_errors": c.get("fallback_errors"), "repriced": repriced}


def _reprice_stale(quotes, spot, T, r):
    """A stale (last-close) chain belongs to the stock price at that close. If the stock has moved since, prices at the
    old level make strike/P&L maths meaningless. Infer the snapshot's underlying from put-call parity; if it differs
    from the live price by >0.75%, re-price every contract with ITS OWN quoted IV at the live price, keeping its quoted
    bid/ask width. Marked `repriced` (model estimate, not a quote); the quotes stay stale, so the decision stays NO TRADE."""
    import statistics
    by = {}
    for q in quotes:
        if q.get("mid") and q["mid"] > 0:
            by.setdefault(q["strike"], {})[q["kind"]] = q["mid"]
    ks = sorted([k for k, v in by.items() if "C" in v and "P" in v], key=lambda k: abs(k - spot))[:6]
    if len(ks) < 2 or T <= 0:
        return None
    s_chain = statistics.median(by[k]["C"] - by[k]["P"] + k * math.exp(-r * T) for k in ks)
    if s_chain <= 0 or abs(spot / s_chain - 1) <= 0.0075:
        return {"chain_underlying": round(s_chain, 2), "applied": False}
    n = 0
    for q in quotes:
        if not q.get("iv"):
            continue
        half = max(0.0, ((q.get("ask") or 0) - (q.get("bid") or 0)) / 2)
        m = bs.price(q["kind"], spot, q["strike"], T, q["iv"], r)
        q["quoted_bid"], q["quoted_ask"] = q.get("bid"), q.get("ask")
        q["bid"], q["ask"], q["mid"] = round(max(0.0, m - half), 4), round(m + half, 4), round(m, 4)
        q["repriced"] = True
        n += 1
    return {"chain_underlying": round(s_chain, 2), "live": round(spot, 2), "move_pct": round(spot / s_chain - 1, 4),
            "applied": True, "contracts": n,
            "note": f"Last-close quotes belonged to an underlying of ~{s_chain:.2f}; the price is now {spot:.2f} "
                    f"({spot / s_chain - 1:+.1%}). Prices re-modelled from each contract's own quoted IV at the live price — "
                    "estimates for planning only, not tradeable quotes."}


async def spot(symbol: str) -> dict:
    """Reference price: Hyperliquid perp live mid when the ticker is listed there (sanity-checked against the
    stock's last price), otherwise the best stock quote."""
    stock = await stock_quote(symbol)
    try:
        insts = await perps.hyperliquid(symbol)
    except Exception as e:  # noqa: BLE001
        insts = []
        _note("quote", "hyperliquid", False, repr(e))
        import logging
        logging.getLogger("uvicorn.error").warning("HL spot lookup failed for %s: %r", symbol, e)
    ref = stock.get("price")
    good = [i for i in insts if i.get("price") and (not ref or abs(i["price"] / ref - 1) <= perps.MAX_DEVIATION)]
    good.sort(key=lambda x: -(x.get("day_volume_usd") or 0))
    if good:
        i = good[0]
        _note("quote", "hyperliquid", True, None, True)
        return {"provider": f"Hyperliquid {i['symbol']} live perp mid", "price": i["price"], "bid": i.get("bid"), "ask": i.get("ask"),
                "realtime": True, "delay_minutes": 0, "as_of": now_iso(), "fetched_at": now_iso(), "source": "hyperliquid_perp",
                "perp_symbol": i["symbol"], "stock_price": ref, "stock_provider": stock.get("provider"),
                "stock_realtime": stock.get("realtime"), "basis_vs_stock": (i["price"] - ref) if ref else None,
                "note": "Perp price, not the stock's own quote. It trades 24/7; the stock and its options do not.",
                "fallback_errors": stock.get("fallback_errors")}
    if insts:
        import logging
        logging.getLogger("uvicorn.error").warning("HL spot rejected for %s: ref=%s insts=%s", symbol, ref,
                                                   [(i.get("symbol"), i.get("price"), i.get("price_source")) for i in insts])
    stock["source"] = "stock"
    return stock


async def stock_quote(symbol: str) -> dict:
    errors = {}
    order = []
    if tradier.enabled():
        order.append(("tradier", tradier.quote))
    if finnhub.enabled():
        order.append(("finnhub", finnhub.quote))
    if av.enabled() and settings.alphavantage_premium:  # free keys are kept for the earnings calendar
        order.append(("alphavantage", av.quote))
    order += [("cboe", cboe.quote), ("yahoo", yahoo.quote)]
    best = None
    for name, fn in order:
        try:
            q = await fn(symbol)
            _note("quote", name, True, None, q.get("realtime"))
            if q.get("realtime"):
                q["fallback_errors"] = errors
                return q
            best = best or q
        except Exception as e:  # noqa: BLE001
            errors[name] = str(e)
            _note("quote", name, False, str(e))
    if best:
        best["fallback_errors"] = errors
        return best
    raise ProviderError(f"No price for {symbol}: {errors}")


async def daily(symbol: str) -> dict:
    errors = {}
    order = []
    if tradier.enabled():
        order.append(("tradier", tradier.daily))
    order.append(("yahoo", yahoo.daily))
    if av.enabled():
        order.append(("alphavantage", av.daily))  # fallback only (free key: ~25 calls/day)
    for name, fn in order:
        try:
            b = await fn(symbol)
            _note("daily", name, True)
            return {"provider": name, "bars": b, "errors": errors}
        except Exception as e:  # noqa: BLE001
            errors[name] = str(e)
            _note("daily", name, False, str(e))
    return {"provider": None, "bars": [], "errors": errors}


async def events(symbol: str, expiry: str) -> dict:
    if finnhub.enabled() and not av.enabled():
        try:
            today = date.today().isoformat()
            ev = await finnhub.earnings(symbol, today, (date.today() + timedelta(days=90)).isoformat())
            return {"available": True, "events": [e for e in ev if today <= e["date"] <= expiry], "next": ev[0] if ev else None}
        except Exception:  # noqa: BLE001
            pass
    if not av.enabled():
        return {"available": False, "events": [], "message": "Earnings calendar needs ALPHAVANTAGE_API_KEY — event risk UNKNOWN"}
    try:
        ev = await av.earnings(symbol)
        today = date.today().isoformat()
        hits = [e for e in ev if today <= e["date"] <= expiry]
        return {"available": True, "events": hits, "next": ev[0] if ev else None}
    except Exception as e:  # noqa: BLE001
        return {"available": False, "events": [], "message": f"Earnings lookup failed: {e} — event risk UNKNOWN"}


async def hedges(symbol: str, spot_px: float | None) -> dict:
    d = await perps.discover(symbol, spot_px)
    for k, v in d["errors"].items():
        _note("perps", k, False, v)
    if d["instruments"]:
        _note("perps", "discovery", True)
    return d
