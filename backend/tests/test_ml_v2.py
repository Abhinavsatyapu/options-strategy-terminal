"""ML v2: live features must equal training features; the regime filter must not look ahead."""
import math, random
import numpy as np
from app import synth_backtest as SB, ml, ml_v2


def _bars(n=330, seed=3, start=100.0):
    rnd = random.Random(seed)
    out, px = [], start
    from datetime import date, timedelta
    d = date(2025, 1, 6)
    while len(out) < n:
        if d.weekday() < 5:
            o = px * math.exp(rnd.gauss(0, 0.01))
            c = o * math.exp(rnd.gauss(0.0005, 0.025))
            out.append({"date": d.isoformat(), "open": o, "high": max(o, c) * 1.01, "low": min(o, c) * 0.99, "close": c, "volume": 1e6})
            px = c
        d += timedelta(days=1)
    return out


def test_live_features_match_training_rows():
    bars = _bars()
    trades = {"TST": SB.run_ticker("TST", bars, 1.15, 20, None, "bull", "pdf", 3.0)}
    rows = ml_v2.build(trades, {"TST": bars, ml_v2.REGIME_SYMBOL: _bars(seed=9)})
    wk = next(r for r in trades["TST"] if r.get("pool"))
    train = np.array([ml_v2.matrix([x], ml_v2.FEATURES)[0] for x in rows if x["date"] == wk["date"]])
    live = ml_v2.live_features(wk["feat"], [c["cf"] for c in wk["pool"]])
    assert train.shape == live.shape
    assert np.allclose(train, live, equal_nan=True)


def test_regime_filter_has_no_look_ahead():
    q = _bars(400, seed=5)
    cut = q[250]["date"]
    a = ml_v2.fit_regime(q, cut)
    q2 = q[:300] + [dict(b, close=b["close"] * 3) for b in q[300:]]  # change only the future
    b = ml_v2.fit_regime(q2, cut)
    d = q[280]["date"]
    assert np.allclose(a[d], b[d])
