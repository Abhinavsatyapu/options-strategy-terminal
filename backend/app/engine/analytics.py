"""Market analytics from daily bars and the option chain."""
from __future__ import annotations
import math
import statistics as st


def hist_vol(closes: list[float], n: int = 20) -> float | None:
    if len(closes) < n + 1:
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - n, len(closes))]
    return st.pstdev(rets) * math.sqrt(252)


def atr(bars: list[dict], n: int = 14) -> float | None:
    if len(bars) < n + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n  # Wilder smoothing
    return a


def sma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def support_resistance(bars: list[dict], spot: float, lookback: int = 90, width: int = 3, k: int = 3):
    """Swing-pivot levels clustered within 0.75%; nearest k below / above spot."""
    b = bars[-lookback:]
    piv = []
    for i in range(width, len(b) - width):
        win = b[i - width:i + width + 1]
        if b[i]["high"] == max(x["high"] for x in win):
            piv.append(b[i]["high"])
        if b[i]["low"] == min(x["low"] for x in win):
            piv.append(b[i]["low"])
    piv.sort()
    clusters = []
    for v in piv:
        if clusters and abs(v - clusters[-1][-1]) / v < 0.0075:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    lv = [{"level": round(sum(c) / len(c), 2), "touches": len(c)} for c in clusters]
    sup = sorted([x for x in lv if x["level"] < spot], key=lambda x: -x["level"])[:k]
    res = sorted([x for x in lv if x["level"] > spot], key=lambda x: x["level"])[:k]
    return {"support": sup, "resistance": res}


def trend(closes: list[float]) -> dict:
    s20, s50 = sma(closes, 20), sma(closes, 50)
    last = closes[-1] if closes else None
    if None in (s20, s50, last):
        return {"label": "UNKNOWN", "sma20": s20, "sma50": s50}
    if last > s20 > s50:
        lab = "UPTREND"
    elif last < s20 < s50:
        lab = "DOWNTREND"
    else:
        lab = "RANGE"
    ret5 = (closes[-1] / closes[-6] - 1) if len(closes) > 6 else None
    return {"label": lab, "sma20": s20, "sma50": s50, "ret_5d": ret5}


def atm_iv(quotes: list[dict], spot: float) -> float | None:
    """Average of call+put IV at the strike nearest spot (falls back to whichever exists)."""
    if not quotes:
        return None
    ks = sorted({q["strike"] for q in quotes}, key=lambda k: abs(k - spot))
    for k in ks[:3]:
        ivs = [q["iv"] for q in quotes if q["strike"] == k and q.get("iv")]
        if ivs:
            return sum(ivs) / len(ivs)
    return None


def straddle_move(quotes: list[dict], spot: float) -> float | None:
    ks = sorted({q["strike"] for q in quotes}, key=lambda k: abs(k - spot))
    for k in ks[:2]:
        c = next((q for q in quotes if q["strike"] == k and q["kind"] == "C" and q.get("mid")), None)
        p = next((q for q in quotes if q["strike"] == k and q["kind"] == "P" and q.get("mid")), None)
        if c and p:
            return c["mid"] + p["mid"]
    return None


def oi_walls(quotes: list[dict]) -> dict:
    calls = [q for q in quotes if q["kind"] == "C" and q.get("oi")]
    puts = [q for q in quotes if q["kind"] == "P" and q.get("oi")]
    cw = max(calls, key=lambda q: q["oi"], default=None)
    pw = max(puts, key=lambda q: q["oi"], default=None)
    # max pain
    ks = sorted({q["strike"] for q in quotes})
    pain = None
    if ks and (calls or puts):
        best = None
        for s in ks:
            v = sum(q["oi"] * max(s - q["strike"], 0) for q in calls) + sum(q["oi"] * max(q["strike"] - s, 0) for q in puts)
            if best is None or v < best[1]:
                best = (s, v)
        pain = best[0]
    pc = None
    co, po = sum(q["oi"] for q in calls), sum(q["oi"] for q in puts)
    if co:
        pc = po / co
    return {"call_wall": cw and cw["strike"], "put_wall": pw and pw["strike"], "max_pain": pain, "put_call_oi": pc}


def market_analysis(bars: list[dict], quotes: list[dict], spot: float, T: float) -> dict:
    closes = [b["close"] for b in bars]
    iv = atm_iv(quotes, spot)
    a = atr(bars)
    em_iv = iv * spot * math.sqrt(T) if iv and T > 0 else None
    em_straddle = straddle_move(quotes, spot)
    days = T * 365
    em_atr = a * math.sqrt(max(days * 252 / 365, 1)) if a else None
    return {
        "spot": spot, "atm_iv": iv, "hv20": hist_vol(closes, 20), "hv60": hist_vol(closes, 60),
        "atr14": a, "atr_pct": (a / spot) if a else None, "trend": trend(closes),
        "expected_move": {"iv_1sigma": em_iv, "straddle": em_straddle, "atr_scaled": em_atr,
                          "up_1sigma": spot + em_iv if em_iv else None, "down_1sigma": spot - em_iv if em_iv else None},
        "levels": support_resistance(bars, spot) if bars else {"support": [], "resistance": []},
        "oi": oi_walls(quotes),
        "iv_hv_ratio": (iv / hist_vol(closes, 20)) if iv and hist_vol(closes, 20) else None,
        "bars_used": len(bars),
    }
