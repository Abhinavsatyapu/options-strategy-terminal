"""ML layer: learns, from the backtest, which setups tend to win — evaluated like any model before it is allowed live.

Evaluation framework (mirrors standard LLM/ML eval practice):
  1. Dataset: one row per (ticker, week, variant) from the 52-week backtest. Features are known AT ENTRY only (no look-ahead):
     realised vol (5/20d), IV/RV, 5/20-day return, SMA20/50 gap, ATR %, gap frequency, days to expiry, short-strike
     distances, futures size per call lot, variant. Label: the trade made money (P&L > 0 after costs).
  2. Offline eval: walk-forward by entry date (expanding window, 5 folds over the last half of the year). The model never
     sees a week it is scored on. Metrics: AUC, Brier vs base rate, accuracy, and trading metrics against baselines
     (always trade M / always trade BEST): P&L, trades, win rate, max drawdown.
  3. Release gate: the model is used live only if, out of sample, AUC >= 0.55 AND its trade filter beats the
     best baseline on P&L. Otherwise it is reported but switched off.
  4. Online: live predictions are shown on the recommendations and logged (MLPRED) for monitoring.
Caveat carried everywhere: labels come from model-priced options on real price paths, so the model learns within that model.
"""
from __future__ import annotations
import math
import statistics as st
from collections import defaultdict, deque
from datetime import datetime, timezone

VARIANTS = {"M": "v_M", "BEST": "v_BEST", "A@0.96": "v_A", "D2": "v_D2"}
FEATURES = ["rv20", "rv5", "ivrv", "ret5", "ret20", "sma_gap", "atr_pct", "gap_freq", "dte",
            "up_pct", "dn_pct", "asym", "fut_per_lot", "v_M", "v_BEST", "v_A", "v_D2"]
GATE = {"min_auc": 0.55}
STATE: dict = {"model": None, "report": None, "enabled": False, "recent": deque(maxlen=200)}


def _rv(closes, n):
    if len(closes) < n + 1:
        return None
    r = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - n, len(closes)) if closes[i - 1] > 0]
    return st.pstdev(r) * math.sqrt(252) if len(r) > 2 else None


def market_features(bars, ivrv, dte):
    """Features from daily bars up to and including the entry bar (dicts with open/high/low/close)."""
    c = [b["close"] for b in bars]
    if len(c) < 51:
        return None
    S = c[-1]
    atr = st.mean((b["high"] - b["low"]) / b["close"] for b in bars[-14:] if b.get("high") and b.get("low"))
    gaps = [abs(bars[i]["open"] / bars[i - 1]["close"] - 1) > 0.02 for i in range(len(bars) - 20, len(bars)) if bars[i].get("open")]
    return {"rv20": _rv(c, 20), "rv5": _rv(c, 5), "ivrv": ivrv, "ret5": S / c[-6] - 1, "ret20": S / c[-21] - 1,
            "sma_gap": (st.mean(c[-20:]) / st.mean(c[-50:]) - 1), "atr_pct": atr,
            "gap_freq": sum(gaps) / len(gaps) if gaps else 0.0, "dte": dte}


def row_features(mf, variant, up_pct, dn_pct, fut, lots=3):
    if not mf or up_pct is None or dn_pct is None:
        return None
    f = dict(mf, up_pct=up_pct, dn_pct=dn_pct, asym=dn_pct - up_pct, fut_per_lot=(fut or 0) / max(lots, 1) / 100)
    for k, col in VARIANTS.items():
        f[col] = 1.0 if k == variant else 0.0
    return [float(f[k]) if f.get(k) is not None else float("nan") for k in FEATURES]


def build_dataset(trades_by_ticker):
    X, y, meta = [], [], []
    for sym, rows in trades_by_ticker.items():
        for r in rows:
            if "res" not in r or not r.get("feat"):
                continue
            for v in VARIANTS:
                x = r["res"].get(v)
                if not x:
                    continue
                fx = row_features(r["feat"], v, x.get("up_pct"), x.get("dn_pct"), x.get("fut"))
                if fx is None:
                    continue
                X.append(fx)
                y.append(1 if x["pnl"] > 0 else 0)
                meta.append({"t": sym, "date": r["date"], "v": v, "pnl": x["pnl"], "margin": x.get("margin")})
    return X, y, meta


def _models():
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.impute import SimpleImputer
    gbm = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0,
                                         min_samples_leaf=40, random_state=7)
    lr = make_pipeline(SimpleImputer(), StandardScaler(), LogisticRegression(C=0.5, max_iter=500))
    return {"gbm": gbm, "logreg": lr}


def _dd(pnls):
    eq = peak = dd = 0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return dd


def _book(items):
    items = sorted(items, key=lambda m: m["date"])
    p = [m["pnl"] for m in items]
    return {"trades": len(p), "total": round(sum(p)), "win_rate": round(sum(1 for x in p if x > 0) / len(p), 3) if p else None,
            "max_drawdown": round(_dd(p))}


def walk_forward(X, y, meta, folds=5, start=0.5):
    from sklearn.metrics import roc_auc_score, brier_score_loss, accuracy_score
    dates = sorted({m["date"] for m in meta})
    cuts = [dates[int(len(dates) * (start + (1 - start) * k / folds))] for k in range(folds)] + ["9999"]
    oos = {name: [None] * len(y) for name in ("gbm", "logreg")}
    fold_rep = []
    for k in range(folds):
        tr = [i for i, m in enumerate(meta) if m["date"] < cuts[k]]
        te = [i for i, m in enumerate(meta) if cuts[k] <= m["date"] < cuts[k + 1]]
        if len(set(y[i] for i in tr)) < 2 or not te:
            continue
        rep = {"fold": k + 1, "train_until": cuts[k], "test_to": cuts[k + 1] if cuts[k + 1] != "9999" else "end", "n_test": len(te)}
        for name, mdl in _models().items():
            mdl.fit([X[i] for i in tr], [y[i] for i in tr])
            pr = mdl.predict_proba([X[i] for i in te])[:, 1]
            for i, p in zip(te, pr):
                oos[name][i] = float(p)
            if len(set(y[i] for i in te)) > 1:
                rep[f"auc_{name}"] = round(roc_auc_score([y[i] for i in te], pr), 3)
        fold_rep.append(rep)
    idx = [i for i in range(len(y)) if oos["gbm"][i] is not None]
    yt = [y[i] for i in idx]
    base = sum(yt) / len(yt)
    metrics = {}
    for name in oos:
        pr = [oos[name][i] for i in idx]
        metrics[name] = {"auc": round(roc_auc_score(yt, pr), 3), "brier": round(brier_score_loss(yt, pr), 4),
                         "accuracy": round(accuracy_score(yt, [p > 0.5 for p in pr]), 3)}
    metrics["base_rate"] = {"win_rate": round(base, 3), "brier_if_always_base_rate": round(base * (1 - base), 4),
                            "accuracy_if_always_majority": round(max(base, 1 - base), 3)}
    # trading evaluation on the out-of-sample weeks
    om = [dict(meta[i], p=oos["gbm"][i]) for i in idx]
    by_week = defaultdict(list)
    for m in om:
        by_week[(m["t"], m["date"])].append(m)
    books = {"baseline_always_M": _book([m for m in om if m["v"] == "M"]),
             "baseline_always_BEST": _book([m for m in om if m["v"] == "BEST"]),
             "ml_filter_M_p>0.5": _book([m for m in om if m["v"] == "M" and m["p"] > 0.5]),
             "ml_pick_best_variant_p>0.5": _book([max(g, key=lambda m: m["p"]) for g in by_week.values() if max(m["p"] for m in g) > 0.5]),
             "ml_pick_best_variant_p>0.55": _book([max(g, key=lambda m: m["p"]) for g in by_week.values() if max(m["p"] for m in g) > 0.55])}
    best_base = max(books["baseline_always_M"]["total"], books["baseline_always_BEST"]["total"])
    best_ml_key = max((k for k in books if k.startswith("ml_")), key=lambda k: books[k]["total"])
    passed = bool(metrics["gbm"]["auc"] >= GATE["min_auc"] and books[best_ml_key]["total"] > best_base)
    gate = {"passed": passed, "rule": f"out-of-sample AUC >= {GATE['min_auc']} and ML trading P&L > best baseline",
            "auc": metrics["gbm"]["auc"], "best_ml_policy": best_ml_key, "best_ml_total": books[best_ml_key]["total"],
            "best_baseline_total": best_base}
    imp = None
    try:  # permutation importance of the GBM on the pooled OOS rows (fit on train part of the last fold)
        from sklearn.inspection import permutation_importance
        mdl = _models()["gbm"].fit([X[i] for i in range(len(y)) if meta[i]["date"] < cuts[folds - 1]],
                                   [y[i] for i in range(len(y)) if meta[i]["date"] < cuts[folds - 1]])
        te = [i for i in range(len(y)) if meta[i]["date"] >= cuts[folds - 1]]
        pi = permutation_importance(mdl, [X[i] for i in te], [y[i] for i in te], scoring="roc_auc", n_repeats=5, random_state=7)
        imp = sorted(((FEATURES[j], round(float(pi.importances_mean[j]), 4)) for j in range(len(FEATURES))), key=lambda t: -t[1])[:8]
    except Exception:  # noqa: BLE001
        pass
    return {"n_rows": len(y), "n_oos": len(idx), "folds": fold_rep, "metrics": metrics, "trading_oos": books,
            "gate": gate, "feature_importance": imp}


def train_and_evaluate(trades_by_ticker):
    X, y, meta = build_dataset(trades_by_ticker)
    if len(y) < 200:
        STATE.update(report={"error": f"only {len(y)} rows"}, enabled=False)
        return STATE["report"]
    rep = walk_forward(X, y, meta)
    rep["trained_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rep["caveat"] = "Labels come from model-priced options on real price paths; validate on real fills before trusting."
    model = _models()["gbm"].fit(X, y)  # final model on all data (used live only if the gate passed)
    STATE.update(model=model, report=rep, enabled=rep["gate"]["passed"])
    return rep


def predict(mf, variant, up_pct, dn_pct, fut, lots):
    if STATE["model"] is None:
        return None
    x = row_features(mf, variant, up_pct, dn_pct, fut, lots)
    if x is None:
        return None
    p = float(STATE["model"].predict_proba([x])[0, 1])
    STATE["recent"].append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "variant": variant, "p": round(p, 3)})
    return p


def summary():
    r = STATE.get("report") or {}
    if not r or "gate" not in r:
        return {"available": False, "note": (r or {}).get("error") or "model trains after the backtest finishes (~5 min after a restart)"}
    return {"available": True, "enabled": STATE["enabled"], "gate": r["gate"], "metrics": r["metrics"],
            "trading_oos": r["trading_oos"], "folds": r["folds"], "feature_importance": r["feature_importance"],
            "n_rows": r["n_rows"], "n_oos": r["n_oos"], "trained_at": r.get("trained_at"), "caveat": r.get("caveat")}
