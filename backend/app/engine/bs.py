"""Black-Scholes-Merton pricing, Greeks and implied volatility (European, continuous dividend yield)."""
from __future__ import annotations
import math

SQRT2PI = math.sqrt(2 * math.pi)


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _npdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / SQRT2PI


def intrinsic(kind: str, S: float, K: float) -> float:
    return max(S - K, 0.0) if kind == "C" else max(K - S, 0.0)


def price(kind: str, S: float, K: float, T: float, sigma: float, r: float = 0.04, q: float = 0.0) -> float:
    if T <= 0 or sigma <= 0:
        return intrinsic(kind, S, K)
    sq = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / sq
    d2 = d1 - sq
    if kind == "C":
        return S * math.exp(-q * T) * _ncdf(d1) - K * math.exp(-r * T) * _ncdf(d2)
    return K * math.exp(-r * T) * _ncdf(-d2) - S * math.exp(-q * T) * _ncdf(-d1)


def greeks(kind: str, S: float, K: float, T: float, sigma: float, r: float = 0.04, q: float = 0.0) -> dict:
    """Per-share Greeks. theta = per calendar day, vega = per 1 vol point (0.01)."""
    if T <= 0 or sigma <= 0:
        itm = (S > K) if kind == "C" else (S < K)
        d = (1.0 if kind == "C" else -1.0) if itm else 0.0
        return {"delta": d, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    sq = sigma * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / sq
    d2 = d1 - sq
    eq, er = math.exp(-q * T), math.exp(-r * T)
    gamma = eq * _npdf(d1) / (S * sq)
    vega = S * eq * _npdf(d1) * math.sqrt(T) / 100.0
    if kind == "C":
        delta = eq * _ncdf(d1)
        theta = (-S * eq * _npdf(d1) * sigma / (2 * math.sqrt(T)) - r * K * er * _ncdf(d2) + q * S * eq * _ncdf(d1)) / 365.0
    else:
        delta = -eq * _ncdf(-d1)
        theta = (-S * eq * _npdf(d1) * sigma / (2 * math.sqrt(T)) + r * K * er * _ncdf(-d2) - q * S * eq * _ncdf(-d1)) / 365.0
    return {"delta": delta, "gamma": gamma, "theta": theta, "vega": vega}


def implied_vol(kind: str, mkt: float, S: float, K: float, T: float, r: float = 0.04, q: float = 0.0) -> float | None:
    """Bisection IV solver. Returns None when the price is outside no-arbitrage bounds."""
    if mkt is None or mkt <= 0 or T <= 0:
        return None
    lo_bound = intrinsic(kind, S * math.exp(-q * T), K * math.exp(-r * T))
    if mkt < lo_bound - 1e-6:
        return None
    lo, hi = 1e-4, 6.0
    if price(kind, S, K, T, hi, r, q) < mkt:
        return None
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if price(kind, S, K, T, mid, r, q) > mkt:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-6:
            break
    return 0.5 * (lo + hi)
