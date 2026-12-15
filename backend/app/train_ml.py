"""Train + benchmark the strategy ML on the liquid US universe, then save the live models and the report.

    cd backend && python -m app.train_ml --out ../snapshots/ml          # full run (bars, backtests, benchmark, models)

Steps: daily bars (Yahoo, 2y) -> model-priced 52-week backtest of the PDF strategy per ticker (same engine and rules as the
live app: bull form, hedge variants, unwind at short-strike touch) -> v1 vs v2 walk-forward benchmark on identical rows +
an unseen-ticker holdout -> final v1 and v2 models fitted on all training rows -> report.json + models.pkl.
No option or stock price is predicted: every label is a strategy outcome (win, big loss, upside target touched).
IV/RV is set to 1.15 for every ticker (no historical option quotes) — the same fallback the live backtest uses.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import os
import pickle
import sys
import time

from . import ml, ml_v2, pdf_profile, synth_backtest as SB
from .ml_universe import split
from .providers import yahoo

IVRV = 1.15


async def fetch_bars(tickers, log=print):
    bars, failed = {}, {}
    for s in tickers:
        for attempt in range(4):
            try:
                bars[s] = await asyncio.wait_for(yahoo.daily(s, "2y"), 40)
                break
            except Exception as e:  # noqa: BLE001
                failed[s] = str(e)[:80]
                await asyncio.sleep(3 * (attempt + 1))
        else:
            continue
        failed.pop(s, None)
        await asyncio.sleep(0.25)
    log(f"bars: {len(bars)} tickers, failed: {failed}")
    return bars, failed


def backtests(tickers, bars, weeks=52, log=print):
    out = {}
    for s in tickers:
        b = bars.get(s)
        if not b or len(b) < 120:
            continue
        try:
            out[s] = SB.run_ticker(s, b, IVRV, weeks, None, "bull", "pdf", 3.0)
        except Exception as e:  # noqa: BLE001
            log(f"backtest {s} failed: {e}")
    log(f"backtests: {len(out)} tickers")
    return out


def run(out_dir, n_holdout=20, log=print):
    t0 = time.time()
    train, hold = split(n_holdout)
    bars, failed = asyncio.run(fetch_bars(sorted(set(train) | set(hold) | {ml_v2.REGIME_SYMBOL})))
    tr = backtests(train, bars, log=log)
    ho = backtests(hold, bars, log=log)
    user = ml.user_rows(pdf_profile.RECS, bars, {s: IVRV for s in bars})[:3]
    rep = ml_v2.benchmark(tr, bars, user, ho, log=log)
    rep.update(universe={"train": sorted(tr), "holdout": sorted(ho), "bars_failed": failed}, ivrv_assumed=IVRV,
               weeks_per_ticker=52, method=__doc__.strip())
    # final models on all training rows (v1 exactly as ml.train_and_evaluate builds it, v2 ensemble + risk model)
    v1rep = ml.train_and_evaluate(tr, None, user, "A@0.96")
    ml_v2.train_live(tr, bars, user)
    checks = rep["promotion"]["checks"]
    seg = rep["promotion"].get("user_tickers") or {}
    if all(checks.values()):                       # beats v1 everywhere, incl. tickers it never saw
        enabled, scope = True, "all"
    elif seg.get("v2_wins"):                        # beats v1 on the user's own tickers only
        enabled, scope = True, "user_tickers"
    else:                                           # previous model stays
        enabled, scope = False, "none"
    models = {"v1": {"model": ml.STATE["model"], "champion": ml.STATE["champion"], "enabled": ml.STATE["enabled"],
                     "report": v1rep},
              "v2": {"model": ml_v2.STATE["model"], "risk": ml_v2.STATE["risk"], "enabled": enabled,
                     "tickers": sorted(seg.get("tickers") or []) if scope == "user_tickers" else sorted(tr), "scope": scope, "trained_at": ml_v2.STATE["trained_at"]}}
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "models.pkl"), "wb") as f:
        pickle.dump(models, f)
    rep["v2_enabled"], rep["v2_scope"] = enabled, scope
    rep["total_secs"] = round(time.time() - t0, 1)
    with open(os.path.join(out_dir, "report.json"), "w") as f:
        json.dump(rep, f, indent=1, default=str)
    log(f"done in {rep['total_secs']}s; v2 enabled={enabled}")
    return rep


def load(path):
    """Load saved models into ml.STATE / ml_v2.STATE (used by the API at boot and by the snapshot job)."""
    with open(os.path.join(path, "models.pkl"), "rb") as f:
        m = pickle.load(f)
    rep = json.load(open(os.path.join(path, "report.json")))
    ml.STATE.update(model=m["v1"]["model"], champion=m["v1"]["champion"], report=m["v1"]["report"], enabled=m["v1"]["enabled"])
    ml_v2.STATE.update(model=m["v2"]["model"], risk=m["v2"]["risk"], enabled=m["v2"]["enabled"], tickers=m["v2"]["tickers"], scope=m["v2"].get("scope"),
                       trained_at=m["v2"]["trained_at"], report=rep)
    return m


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "..", "..", "snapshots", "ml"))
    ap.add_argument("--holdout", type=int, default=20)
    a = ap.parse_args()
    run(a.out, a.holdout, log=lambda *x: print(*x, flush=True, file=sys.stderr))
