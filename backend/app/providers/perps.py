"""Hedge-instrument discovery: Hyperliquid (incl. HIP-3 builder dexes such as trade.xyz) and Binance USDⓈ-M TradFi perps.
Public endpoints, no keys. Every match is sanity-checked against the stock price to reject name collisions."""
from __future__ import annotations
import asyncio
from .base import client, CACHE, ProviderError, fnum, now_iso

HL = "https://api.hyperliquid.xyz/info"
BN = "https://fapi.binance.com"
MAX_DEVIATION = 0.15  # name-collision guard only; weekend/overnight moves of 5-10% are real (HOOD +5.6% Fri close -> Mon pre-market)


_LISTINGS: dict = {}  # ticker -> last good listing rows (venue/symbol metadata), used when Hyperliquid rate-limits us


async def _hl(body):
    for wait in (0, 0.7, 2.0):  # Hyperliquid limits by IP (Render IPs are shared): back off on 429
        if wait:
            await asyncio.sleep(wait)
        r = await client().post(HL, json=body)
        if r.status_code != 429:
            break
    if r.status_code != 200:
        raise ProviderError(f"Hyperliquid HTTP {r.status_code}")
    return r.json()


async def hl_dexes():
    async def fetch():
        j = await _hl({"type": "perpDexs"})
        return [""] + [d["name"] for d in j if d and d.get("name")]
    return await CACHE.get(("hl_dexes",), 6 * 3600, fetch)


async def hl_dex_ctx(dex):
    async def fetch():
        body = {"type": "metaAndAssetCtxs"}
        if dex:
            body["dex"] = dex
        meta, ctxs = await _hl(body)
        return list(zip(meta.get("universe", []), ctxs))
    return await CACHE.get(("hl_ctx", dex), 30, fetch)  # metadata/funding/OI only; the live price comes from l2Book


async def hl_book(coin: str) -> dict:
    """Live top of book from Hyperliquid (levels[0] = bids, levels[1] = asks)."""
    async def fetch():
        j = await _hl({"type": "l2Book", "coin": coin})
        lv = (j or {}).get("levels") or [[], []]
        bids, asks = (lv + [[], []])[:2]
        bid = fnum(bids[0]["px"]) if bids else None
        ask = fnum(asks[0]["px"]) if asks else None
        if bid is None or ask is None:
            raise ProviderError(f"empty Hyperliquid book for {coin}")
        return {"bid": bid, "ask": ask, "mid": (bid + ask) / 2, "bid_size": fnum(bids[0]["sz"]), "ask_size": fnum(asks[0]["sz"]),
                "book_time_ms": j.get("time"), "depth_bid_usd": sum(fnum(x["px"]) * fnum(x["sz"]) for x in bids[:10]),
                "depth_ask_usd": sum(fnum(x["px"]) * fnum(x["sz"]) for x in asks[:10])}
    return await CACHE.get(("hl_book", coin), 2, fetch)


async def hyperliquid(ticker: str) -> list[dict]:
    t = ticker.upper()
    out = []
    try:
        try:
            dexes = await hl_dexes()
        except Exception:  # noqa: BLE001
            dexes = ["", "xyz"]  # cold start under rate limit: trade.xyz lists the US stock perps
        res = await asyncio.gather(*[hl_dex_ctx(d) for d in dexes], return_exceptions=True)
    except Exception:  # noqa: BLE001
        dexes, res = [], []
    meta_failed = not dexes or all(isinstance(x, Exception) for x in res)
    if dexes and meta_failed:
        dexes, res = [], []
    for dex, rows in zip(dexes, res):
        if isinstance(rows, Exception):
            continue
        for u, c in rows:
            name = u.get("name", "")
            base = name.split(":")[-1].upper()
            if base != t or u.get("isDelisted"):
                continue
            szd = int(u.get("szDecimals", 0))
            out.append({"venue": "Hyperliquid" + (f" ({dex})" if dex else ""), "symbol": name, "type": "perpetual",
                        "mark": fnum(c.get("markPx")), "oracle": fnum(c.get("oraclePx")), "mid": fnum(c.get("midPx")),
                        "funding_rate": fnum(c.get("funding")), "funding_interval_h": 1,
                        "open_interest": fnum(c.get("openInterest")), "day_volume_usd": fnum(c.get("dayNtlVlm")),
                        "max_leverage": u.get("maxLeverage"), "lot_step": 10 ** (-szd), "unit_shares": 1.0,
                        "contract_multiplier": 1, "fetched_at": now_iso()})
    if out:
        _LISTINGS[t] = [{k: v for k, v in i.items()} for i in out]
    elif t in _LISTINGS:  # metadata rate-limited: reuse the last known listing, price still comes live from the book
        out = [dict(i, metadata_stale=True) for i in _LISTINGS[t]]
    elif meta_failed:
        # Cold start (fresh instance, no remembered listing) while the metadata calls are rate-limited: the l2Book
        # endpoint is a separate, lighter call, so ask trade.xyz's book for the ticker directly. A real live book
        # only; the caller still sanity-checks the price against the stock quote.
        coin = f"xyz:{t}"
        try:
            b = await hl_book(coin)
            out = [{"venue": "Hyperliquid (xyz)", "symbol": coin, "type": "perpetual", "metadata_stale": True,
                    "contract_multiplier": 1, "unit_shares": 1.0, "funding_interval_h": 1, "fetched_at": now_iso(),
                    **b, "price": b["mid"], "price_source": "Hyperliquid live order book (mid of best bid/ask)"}]
        except Exception:  # noqa: BLE001
            out = []
        return out
    for i in out:  # live order-book price is the hedge price
        try:
            b = await hl_book(i["symbol"])
            i.update(b, price=b["mid"], price_source="Hyperliquid live order book (mid of best bid/ask)")
        except Exception as e:  # noqa: BLE001
            i["price"] = i.get("mid") or i.get("mark")
            i["price_source"] = "Hyperliquid " + ("mid" if i.get("mid") else "mark") + f" (order book unavailable: {e})"
    return out


async def _bn_info():
    async def fetch():
        r = await client().get(BN + "/fapi/v1/exchangeInfo")
        if r.status_code in (403, 418, 451):
            raise ProviderError(f"Binance blocks this server's region (HTTP {r.status_code}); not needed: Hyperliquid and OKX cover the hedge")
        if r.status_code != 200:
            raise ProviderError(f"Binance HTTP {r.status_code}")
        return r.json()
    return await CACHE.get(("bn_info",), 6 * 3600, fetch)


OKX = "https://www.okx.com"


async def _okx_insts():
    async def fetch():
        r = await client().get(OKX + "/api/v5/public/instruments", params={"instType": "SWAP"})
        if r.status_code != 200 or (r.json() or {}).get("code") not in ("0", 0):
            raise ProviderError(f"OKX HTTP {r.status_code}")
        return r.json()["data"]
    return await CACHE.get(("okx_insts",), 6 * 3600, fetch)


async def okx(ticker: str) -> list[dict]:
    """OKX USDT/USDC perpetual swaps (public market data, no key)."""
    out = []
    for s in await _okx_insts():
        if s.get("state") != "live" or s.get("instId") not in (f"{ticker.upper()}-USDT-SWAP", f"{ticker.upper()}-USDC-SWAP"):
            continue
        iid = s["instId"]
        mk = await client().get(OKX + "/api/v5/public/mark-price", params={"instType": "SWAP", "instId": iid})
        fr = await client().get(OKX + "/api/v5/public/funding-rate", params={"instId": iid})
        m = ((mk.json() or {}).get("data") or [{}])[0] if mk.status_code == 200 else {}
        f = ((fr.json() or {}).get("data") or [{}])[0] if fr.status_code == 200 else {}
        unit = (fnum(s.get("ctVal")) or 1) * (fnum(s.get("ctMult")) or 1)
        px = fnum(m.get("markPx"))
        out.append({"venue": "OKX swap", "symbol": iid, "type": "perpetual", "mark": px, "index": None,
                    "funding_rate": fnum(f.get("fundingRate")), "funding_interval_h": 8, "lot_step": fnum(s.get("lotSz")) or 1,
                    "unit_shares": unit, "min_qty": fnum(s.get("minSz")), "max_leverage": fnum(s.get("lever")),
                    "contract_multiplier": unit, "fetched_at": now_iso(), "price": px, "price_source": "OKX mark price",
                    "error": None if px else f"mark HTTP {mk.status_code}"})
    return out


async def binance(ticker: str) -> list[dict]:
    info = await _bn_info()
    want = {f"{ticker.upper()}USDT", f"{ticker.upper()}USDC"}
    out = []
    for s in info.get("symbols", []):
        if s.get("symbol") not in want or s.get("status") != "TRADING" or "PERPETUAL" not in str(s.get("contractType", "")):
            continue
        f = {x["filterType"]: x for x in s.get("filters", [])}
        lot = fnum((f.get("LOT_SIZE") or {}).get("stepSize")) or 1
        r = await client().get(BN + "/fapi/v1/premiumIndex", params={"symbol": s["symbol"]})
        pi = r.json() if r.status_code == 200 else {}
        if isinstance(pi, list):
            pi = pi[0] if pi else {}
        if not fnum(pi.get("markPrice")):
            t = await client().get(BN + "/fapi/v1/ticker/price", params={"symbol": s["symbol"]})
            if t.status_code == 200:
                pi = dict(pi, markPrice=(t.json() or {}).get("price"), mark_source="last trade (premiumIndex had no mark)")
            else:
                pi = dict(pi, error=f"premiumIndex HTTP {r.status_code}, ticker HTTP {t.status_code}")
        out.append({"venue": "Binance USDⓈ-M", "symbol": s["symbol"], "type": "perpetual",
                    "underlying_type": s.get("underlyingType"), "underlying_subtype": s.get("underlyingSubType"),
                    "mark": fnum(pi.get("markPrice")), "index": fnum(pi.get("indexPrice")),
                    "funding_rate": fnum(pi.get("lastFundingRate")), "funding_interval_h": 8,
                    "next_funding_ms": pi.get("nextFundingTime"), "lot_step": lot, "unit_shares": 1.0,
                    "min_qty": fnum((f.get("LOT_SIZE") or {}).get("minQty")),
                    "min_notional": fnum((f.get("MIN_NOTIONAL") or {}).get("notional")),
                    "max_leverage": None, "contract_multiplier": 1, "fetched_at": now_iso(),
                    "mark_source": pi.get("mark_source"), "error": pi.get("error"),
                    "price": fnum(pi.get("markPrice")), "price_source": "Binance " + (pi.get("mark_source") or "mark price")})
    return out


async def discover(ticker: str, spot: float | None) -> dict:
    found, errors = [], {}
    for name, fn in (("Hyperliquid", hyperliquid), ("OKX", okx), ("Binance", binance)):
        try:
            found += await fn(ticker)
        except Exception as e:  # noqa: BLE001
            errors[name] = str(e)
    usable, rejected = [], []
    for i in found:
        px = i.get("price") or i.get("mark") or i.get("oracle")
        if not px:
            i["reject_reason"] = "no mark price" + (f" ({i['error']})" if i.get("error") else "")
            rejected.append(i)
        elif spot and abs(px / spot - 1) > MAX_DEVIATION:
            i["reject_reason"] = f"price {px:.2f} is {abs(px / spot - 1):.0%} from stock {spot:.2f} — likely a different asset"
            rejected.append(i)
        else:
            i["basis"] = (px - spot) if spot else None
            if i.get("funding_rate") is not None:
                i["funding_apr"] = i["funding_rate"] * (24 / i["funding_interval_h"]) * 365
            usable.append(i)
    # Hyperliquid is the preferred hedge venue; within a venue, the most traded market first
    usable.sort(key=lambda x: (not x["venue"].startswith("Hyperliquid"), -(x.get("day_volume_usd") or x.get("open_interest") or 0)))
    return {"ticker": ticker.upper(), "instruments": usable, "rejected": rejected, "errors": errors,
            "available": bool(usable), "preferred_venue": "Hyperliquid",
            "hyperliquid_listed": any(i["venue"].startswith("Hyperliquid") for i in usable),
            "checked": ["Hyperliquid (all perp dexes)", "Binance USDⓈ-M"]}
