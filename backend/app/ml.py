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
            "up_pct", "dn_pct", "asym", "fut_per_lot", "v_M", "v_BEST", "v_A", "v_D2", "old_rule", "bear_form"]
# Candidate model: learns which of this week's PDF-valid structures (4 legs + futures, current rules) will make the most money
POOL_FEATURES = ["rv20", "rv5", "ivrv", "ret5", "ret20", "sma_gap", "atr_pct", "gap_freq", "dte",
                 "up_pct", "dn_pct", "asym", "fut_per_lot", "rank", "c_score", "c_eUE", "c_eDE", "c_worst", "c_prem", "c_edge",
                 "c_theta_pos", "c_width_call", "c_width_put", "bear_form"]
GATE = {"min_auc": 0.55, "min_last_fold_auc": 0.52}
POOL_MODE = True    # train the candidate (structure-picking) model; False = the older variant-level model
USER_WEIGHT = 3.0   # real booked trades from the user's PDF count as 3 backtest rows
STATE: dict = {"model": None, "champion": None, "report": None, "enabled": False, "recent": deque(maxlen=200)}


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


def row_features(mf, variant, up_pct, dn_pct, fut, lots=3, bear=False):
    if not mf or up_pct is None or dn_pct is None:
        return None
    old = variant.startswith("old:")
    base = variant[4:] if old else variant
    f = dict(mf, up_pct=up_pct, dn_pct=dn_pct, asym=dn_pct - up_pct, fut_per_lot=abs(fut or 0) / max(lots, 1) / 100,
             old_rule=1.0 if old else 0.0, bear_form=1.0 if bear else 0.0)
    for k, col in VARIANTS.items():
        f[col] = 1.0 if k == base else 0.0
    return [float(f[k]) if f.get(k) is not None else float("nan") for k in FEATURES]


def cand_features(mt, rank, legs, fut, S):
    """Structure features of one candidate, scale-free (per unit of notional or per price)."""
    n = mt.get("notional") or 1.0
    sc = next(l.strike for l in legs if l.kind == "C" and l.qty < 0)
    sp = next(l.strike for l in legs if l.kind == "P" and l.qty < 0)
    lc = next((l.strike for l in legs if l.kind == "C" and l.qty > 0), sc)
    lp = next((l.strike for l in legs if l.kind == "P" and l.qty > 0), sp)
    calls = max(abs(l.qty) for l in legs if l.kind == "C") / 100
    g = lambda k: (mt.get(k) or 0.0) / n
    return {"up_pct": sc / S - 1, "dn_pct": 1 - sp / S, "asym": (1 - sp / S) - (sc / S - 1), "fut_per_lot": abs(fut or 0) / max(calls, 1) / 100,
            "rank": float(rank), "c_score": float(mt.get("score") or 0.0), "c_eUE": g("eUE"), "c_eDE": g("eDE"), "c_worst": g("worst"),
            "c_prem": g("net_premium"), "c_edge": g("edge_after_costs"), "c_theta_pos": 1.0 if mt.get("theta_positive") else 0.0,
            "c_width_call": abs(sc - lc) / S, "c_width_put": abs(sp - lp) / S}


def pool_vector(mf, cf, bear=False):
    if not mf or not cf:
        return None
    f = dict(mf, **cf, bear_form=1.0 if bear else 0.0)
    return [float(f[k]) if f.get(k) is not None else float("nan") for k in POOL_FEATURES]


def build_pool_dataset(trades_by_ticker):
    X, y, meta = [], [], []
    for sym, rows in trades_by_ticker.items():
        for r in rows:
            for c in r.get("pool") or []:
                fx = pool_vector(r.get("feat"), c["cf"])
                if fx is None:
                    continue
                X.append(fx); y.append(1 if c["pnl"] > 0 else 0)
                meta.append({"t": sym, "date": r["date"], "v": f"rank{c['rank']}", "rank": c["rank"], "pnl": c["pnl"],
                             "legs": c["legs"], "fut": c["fut"], "w": 1.0, "src": "backtest"})
    return X, y, meta


def build_dataset(trades_by_ticker, prefix=""):
    X, y, meta = [], [], []
    for sym, rows in trades_by_ticker.items():
        for r in rows:
            if "res" not in r or not r.get("feat"):
                continue
            for v0 in VARIANTS:
                v = prefix + v0
                x = r["res"].get(v0)
                if not x:
                    continue
                fx = row_features(r["feat"], v, x.get("up_pct"), x.get("dn_pct"), x.get("fut"))
                if fx is None:
                    continue
                X.append(fx)
                y.append(1 if x["pnl"] > 0 else 0)
                meta.append({"t": sym, "date": r["date"], "v": v, "pnl": x["pnl"], "margin": x.get("margin"), "w": 1.0, "src": "backtest"})
    return X, y, meta


def user_rows(records, bars_by_ticker, ivrv_by_ticker):
    """The user's own closed trades from the PDF (real booked P&L), turned into the same features at their entry date."""
    X, y, meta, skipped = [], [], [], 0
    for r in records:
        if r.get("booked") is None or r.get("status") != "CLOSED":
            continue
        bars = bars_by_ticker.get(r["tkr"])
        S = r.get("fute")
        if not bars or not S or r.get("up") is None or r.get("dn") is None:
            skipped += 1
            continue
        upto = [b for b in bars if b["date"] <= r["date"]]
        from datetime import date as _d
        dte = max(1, (_d.fromisoformat(r["exp"]) - _d.fromisoformat(r["date"])).days)
        mf = market_features(upto, ivrv_by_ticker.get(r["tkr"], 1.0), dte)
        call_lots = max(1, round(max(abs(l["qty"]) for l in r["legs"] if l["type"] == "C") / 100))
        cf = {"up_pct": r["up"] / S, "dn_pct": r["dn"] / S, "asym": (r["dn"] - r["up"]) / S,
              "fut_per_lot": abs(r.get("futq") or 0) / call_lots / 100, "rank": float("nan")}
        fx = pool_vector(mf, cf, bear=r.get("direction") == "DOWNSIDE") if POOL_MODE else \
            row_features(mf, "A@0.96", r["up"] / S, r["dn"] / S, r.get("futq"), call_lots, bear=r.get("direction") == "DOWNSIDE")
        if fx is None:
            skipped += 1
            continue
        X.append(fx); y.append(1 if r["booked"] > 0 else 0)
        meta.append({"t": r["tkr"], "date": r["date"], "v": "USER", "pnl": r["booked"], "w": USER_WEIGHT, "src": "user"})
    return X, y, meta, skipped


def _models():
    """The candidate models. Each is scored walk-forward; the champion is the one with the best mean fold AUC."""
    from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier, ExtraTreesClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.impute import SimpleImputer
    imp = lambda: SimpleImputer(strategy="median")
    return {
        "gbm": HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0,
                                              min_samples_leaf=40, random_state=7),
        "gbm_shallow": HistGradientBoostingClassifier(max_depth=2, learning_rate=0.03, max_iter=300, l2_regularization=3.0,
                                                      min_samples_leaf=80, random_state=7),
        "random_forest": make_pipeline(imp(), RandomForestClassifier(n_estimators=300, max_depth=6, min_samples_leaf=25,
                                                                     max_features=0.5, n_jobs=1, random_state=7)),
        "extra_trees": make_pipeline(imp(), ExtraTreesClassifier(n_estimators=300, max_depth=6, min_samples_leaf=25,
                                                                 max_features=0.6, n_jobs=1, random_state=7)),
        "logreg": make_pipeline(imp(), StandardScaler(), LogisticRegression(C=0.5, max_iter=500)),
    }


def _fit(mdl, X, y, w):
    from sklearn.pipeline import Pipeline
    if isinstance(mdl, Pipeline):
        return mdl.fit(X, y, **{f"{mdl.steps[-1][0]}__sample_weight": w})
    return mdl.fit(X, y, sample_weight=w)


ENSEMBLE = "ensemble_top3"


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


def walk_forward(X, y, meta, folds=5, start=0.5, policy_variant="M", feats=None, ext=None, pool=False):
    """Backtest rows are scored out of sample by date; the user's real trades are always in training (they are too few
    and all winners to score on), and are checked separately with a leave-one-ticker-out test."""
    from sklearn.metrics import roc_auc_score, brier_score_loss, accuracy_score
    bt = [i for i, m in enumerate(meta) if m["src"] == "backtest"]
    us = [i for i, m in enumerate(meta) if m["src"] == "user"]
    dates = sorted({meta[i]["date"] for i in bt})
    cuts = [dates[int(len(dates) * (start + (1 - start) * k / folds))] for k in range(folds)] + ["9999"]
    names = list(_models())
    oos = {n: [None] * len(y) for n in names}
    fold_rep = []
    for k in range(folds):
        tr = [i for i in bt if meta[i]["date"] < cuts[k]] + [i for i in us if meta[i]["date"] < cuts[k]]
        te = [i for i in bt if cuts[k] <= meta[i]["date"] < cuts[k + 1]]
        if len(set(y[i] for i in tr)) < 2 or not te:
            continue
        rep = {"fold": k + 1, "train_until": cuts[k], "test_to": cuts[k + 1] if cuts[k + 1] != "9999" else "end", "n_test": len(te),
               "user_rows_in_train": sum(1 for i in tr if meta[i]["src"] == "user")}
        for name, mdl in _models().items():
            _fit(mdl, [X[i] for i in tr], [y[i] for i in tr], [meta[i]["w"] for i in tr])
            pr = mdl.predict_proba([X[i] for i in te])[:, 1]
            for i, p in zip(te, pr):
                oos[name][i] = float(p)
            if len(set(y[i] for i in te)) > 1:
                rep[f"auc_{name}"] = round(roc_auc_score([y[i] for i in te], pr), 3)
        fold_rep.append(rep)
    idx = [i for i in bt if oos[names[0]][i] is not None]
    yt = [y[i] for i in idx]
    base = sum(yt) / len(yt)
    mean_fold = {n: st.mean([f[f"auc_{n}"] for f in fold_rep if f"auc_{n}" in f]) for n in names}
    top3 = sorted(names, key=lambda n: -mean_fold[n])[:3]
    oos[ENSEMBLE] = [st.mean([oos[n][i] for n in top3]) if oos[names[0]][i] is not None else None for i in range(len(y))]
    for f in fold_rep:
        te = [i for i in idx if f["train_until"] <= meta[i]["date"] < (f["test_to"] if f["test_to"] != "end" else "9999")]
        if len(set(y[i] for i in te)) > 1:
            f[f"auc_{ENSEMBLE}"] = round(roc_auc_score([y[i] for i in te], [oos[ENSEMBLE][i] for i in te]), 3)
    mean_fold[ENSEMBLE] = st.mean([f[f"auc_{ENSEMBLE}"] for f in fold_rep if f"auc_{ENSEMBLE}" in f])
    metrics = {}
    for name in oos:
        pr = [oos[name][i] for i in idx]
        metrics[name] = {"auc": round(roc_auc_score(yt, pr), 3), "mean_fold_auc": round(mean_fold[name], 3),
                         "brier": round(brier_score_loss(yt, pr), 4), "accuracy": round(accuracy_score(yt, [p > 0.5 for p in pr]), 3)}
    champion = max(oos, key=lambda n: (mean_fold[n], metrics[n]["auc"]))
    metrics["base_rate"] = {"win_rate": round(base, 3), "brier_if_always_base_rate": round(base * (1 - base), 4),
                            "accuracy_if_always_majority": round(max(base, 1 - base), 3)}
    om = [dict(meta[i], p=oos[champion][i]) for i in idx]
    by_week = defaultdict(list)
    for m in om:
        by_week[(m["t"], m["date"])].append(m)
    variants_seen = sorted({m["v"] for m in om}) if not pool else ["rank0"]
    books = {f"baseline_always_{v}": _book([m for m in om if m["v"] == v]) for v in variants_seen}
    weeks_oos = set(by_week)
    for name, d in (ext or {}).items():  # baselines from the live variants (adopted, M, BEST, A) on the same OOS weeks
        items = [{"date": k[1], "pnl": v} for k, v in d.items() if k in weeks_oos]
        if items:
            books[f"baseline_always_{name}"] = _book(items)
    if pool:
        books.update({
            "ml_pick_best_candidate": _book([max(g, key=lambda m: m["p"]) for g in by_week.values()]),
            "ml_pick_best_candidate_p>0.5": _book([max(g, key=lambda m: m["p"]) for g in by_week.values() if max(m["p"] for m in g) > 0.5]),
            "ml_pick_best_candidate_p>0.55": _book([max(g, key=lambda m: m["p"]) for g in by_week.values() if max(m["p"] for m in g) > 0.55])})
    else:
      books.update({
        f"ml_filter_{policy_variant}_p>0.5": _book([m for m in om if m["v"] == policy_variant and m["p"] > 0.5]),
        "ml_pick_best_variant_p>0.5": _book([max(g, key=lambda m: m["p"]) for g in by_week.values() if max(m["p"] for m in g) > 0.5]),
        "ml_pick_best_variant_p>0.55": _book([max(g, key=lambda m: m["p"]) for g in by_week.values() if max(m["p"] for m in g) > 0.55])})
    books = {k: v for k, v in books.items() if v["trades"]}
    best_base_key = max((k for k in books if k.startswith("baseline_")), key=lambda k: books[k]["total"])
    best_ml_key = max((k for k in books if k.startswith("ml_")), key=lambda k: books[k]["total"])
    last_auc = (fold_rep[-1] if fold_rep else {}).get(f"auc_{champion}", 0)
    passed = bool(metrics[champion]["auc"] >= GATE["min_auc"] and last_auc >= GATE["min_last_fold_auc"]
                  and books[best_ml_key]["total"] > books[best_base_key]["total"])
    gate = {"passed": passed, "champion": champion,
            "rule": f"champion's out-of-sample AUC >= {GATE['min_auc']}, latest-period AUC >= {GATE['min_last_fold_auc']}, "
                    "and its trading P&L beats the best always-trade baseline",
            "auc": metrics[champion]["auc"], "last_fold_auc": last_auc, "best_ml_policy": best_ml_key,
            "best_ml_total": books[best_ml_key]["total"], "best_baseline": best_base_key, "best_baseline_total": books[best_base_key]["total"]}
    # user's real trades: leave-one-ticker-out — train on backtest + the user's OTHER tickers, score this ticker's trades
    user_check = None
    if us:
        ps = []
        for t in sorted({meta[i]["t"] for i in us}):
            tr = bt + [i for i in us if meta[i]["t"] != t]
            mdl = _fit(_models()[champion if champion != ENSEMBLE else top3[0]], [X[i] for i in tr], [y[i] for i in tr], [meta[i]["w"] for i in tr])
            ps += list(mdl.predict_proba([X[i] for i in us if meta[i]["t"] == t])[:, 1])
        user_check = {"n": len(us), "all_winners": all(y[i] == 1 for i in us), "mean_p": round(float(st.mean(ps)), 3),
                      "share_above_50": round(sum(1 for p in ps if p > 0.5) / len(ps), 3), "backtest_base_rate": round(base, 3),
                      "note": "Real closed trades from your PDF (all booked profits). A useful model should rate them above the base rate."}
    imp = None
    try:
        from sklearn.inspection import permutation_importance
        cm = champion if champion != ENSEMBLE else top3[0]
        tr = [i for i in range(len(y)) if meta[i]["date"] < cuts[folds - 1]]
        mdl = _fit(_models()[cm], [X[i] for i in tr], [y[i] for i in tr], [meta[i]["w"] for i in tr])
        te = [i for i in bt if meta[i]["date"] >= cuts[folds - 1]]
        pi = permutation_importance(mdl, [X[i] for i in te], [y[i] for i in te], scoring="roc_auc", n_repeats=5, random_state=7)
        fn = feats or FEATURES
        imp = sorted(((fn[j], round(float(pi.importances_mean[j]), 4)) for j in range(len(fn))), key=lambda t: -t[1])[:8]
    except Exception:  # noqa: BLE001
        pass
    return {"n_rows": len(y), "n_backtest_rows": len(bt), "n_user_rows": len(us), "n_oos": len(idx), "folds": fold_rep,
            "metrics": metrics, "champion": champion, "ensemble_members": top3, "trading_oos": books, "gate": gate,
            "user_trades_check": user_check, "feature_importance": imp}


class _Avg:
    def __init__(self, ms):
        self.ms = ms

    def predict_proba(self, X):
        import numpy as np
        return np.mean([m.predict_proba(X) for m in self.ms], axis=0)


def train_and_evaluate(trades_by_ticker, old_trades=None, user=None, policy_variant="M"):
    """trades_by_ticker: current-rule backtest; old_trades: old-rule backtest (same data); user: (X, y, meta) of real trades."""
    ext = None
    if POOL_MODE:  # current rules only: learn to pick the best of each week's candidate structures
        X, y, meta = build_pool_dataset(trades_by_ticker)
        ext = {}
        for v in dict.fromkeys([policy_variant, "M", "BEST", "A@0.96"]):
            if v.startswith("old:"):
                continue
            ext[v] = {(sym, r["date"]): r["res"][v]["pnl"] for sym, rows in trades_by_ticker.items() for r in rows
                      if "res" in r and v in r["res"]}
        old_trades = None
        policy_variant = "rank0"
    else:
        X, y, meta = build_dataset(trades_by_ticker)
    if old_trades:
        Xo, yo, mo = build_dataset(old_trades, prefix="old:")
        X, y, meta = X + Xo, y + yo, meta + mo
    if user:
        X, y, meta = X + user[0], y + user[1], meta + user[2]
    if len(y) < 200:
        STATE.update(report={"error": f"only {len(y)} rows"}, enabled=False)
        return STATE["report"]
    rep = walk_forward(X, y, meta, policy_variant=policy_variant, feats=POOL_FEATURES if POOL_MODE else FEATURES, ext=ext, pool=POOL_MODE)
    rep["mode"] = ("candidate model: picks the 4 legs + futures among each week's top PDF-valid structures (current rules)"
                   if POOL_MODE else "variant model")
    rep["trained_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rep["caveat"] = ("Backtest labels come from model-priced options on real price paths; the PDF trades are real but few and all "
                     "booked winners. Validate on real fills (live option data) before trusting.")
    w = [m["w"] for m in meta]
    ch = rep["champion"]
    if ch == ENSEMBLE:
        model = _Avg([_fit(_models()[n], X, y, w) for n in rep["ensemble_members"]])
    else:
        model = _fit(_models()[ch], X, y, w)  # final champion on all data (used live only if the gate passed)
    STATE.update(model=model, champion=ch, report=rep, enabled=rep["gate"]["passed"])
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
    return {"available": True, "enabled": STATE["enabled"], "gate": r["gate"], "metrics": r["metrics"], "champion": r.get("champion"),
            "ensemble_members": r.get("ensemble_members"), "user_trades_check": r.get("user_trades_check"),
            "n_user_rows": r.get("n_user_rows"), "n_backtest_rows": r.get("n_backtest_rows"), "mode": r.get("mode"),
            "trading_oos": r["trading_oos"], "folds": r["folds"], "feature_importance": r["feature_importance"],
            "n_rows": r["n_rows"], "n_oos": r["n_oos"], "trained_at": r.get("trained_at"), "caveat": r.get("caveat")}
