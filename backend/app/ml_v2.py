"""ML v2 (shadow engine): multi-model, regime-aware, stacked + calibrated — predicts STRATEGY OUTCOMES, not prices.

It learns from the same model-priced 52-week backtest as ml.py (v1) and is scored on exactly the same out-of-sample rows
(same walk-forward cut dates), so v1 and v2 scores are like-for-like. v1 (ml.py) is untouched and stays the live model
until v2 passes the promotion rule in compare().

Tasks (all labels are outcomes of the PDF four-leg + futures structure, current rules):
  win        candidate's P&L after costs > 0                                    (same label as v1)
  big_loss   candidate loses >= 8% of its margin                                (downside-risk engine)
  up_touch   the short call is touched / gapped through (upside unwind target hit)
  pick       which of the week's 12 candidates to trade (learning-to-rank)

Features (all known at the entry close, no look-ahead):
  v1 market + structure features
  + cross-sectional: each candidate's edge / score / premium / worst case as a z-score and rank within its week's pool
  + short-strike distances in 1-sigma units (20-day realised vol scaled to DTE), 5d/20d vol ratio
Tested and REJECTED by ablation (lower out-of-sample AUC and P&L, kept in REGIME for reporting only): QQQ trend/vol,
3-state Gaussian HMM regime (fitted before each cut, forward-filtered), relative strength, lagged strategy results.
With ~26-52 training weeks, week-level features let the models memorise periods instead of learning the structure.

Models: heavily regularised ExtraTrees, LightGBM, XGBoost, CatBoost + logistic regression; the v2 score is their
EQUAL-WEIGHT average (fixed in advance, not tuned on the test weeks). A stacked meta-model and learning-to-rank were
also benchmarked; they did worse and are reported, not used.
Validation: same walk-forward folds as v1, plus a holdout of 10 tickers never used in training or model selection.
"""
from __future__ import annotations
import math
import statistics as st
import time
from collections import defaultdict

import numpy as np

from . import ml as v1

BIG_LOSS = -0.08
REGIME_SYMBOL = "QQQ"
XSEC = ["edge_z", "score_z", "prem_z", "worst_z", "edge_rank"]   # candidate vs the other candidates of its week
SIGMA = ["up_sig", "dn_sig", "asym_sig", "rv_ratio"]              # short strikes in 1-sigma units, vol term ratio
REGIME = ["mkt_ret20", "mkt_rv20", "mkt_sma_gap", "rs20", "lag_win", "lag_ret", "hmm_bear", "hmm_side", "hmm_bull"]
FEATURES = list(v1.POOL_FEATURES) + XSEC + SIGMA    # chosen by ablation; REGIME features lowered out-of-sample AUC
BASE = ["extra_trees", "lightgbm", "xgboost", "catboost", "logreg"]
PICK_THRESHOLD = 0.55   # trade the week's best candidate only if its ensemble probability is above this


# ---------------------------------------------------------------- features
def _closes_upto(bars, d):
    return [b["close"] for b in bars if b["date"] <= d]


def _mkt(bars, d):
    c = _closes_upto(bars, d)
    if len(c) < 51:
        return {}
    r = [math.log(c[i] / c[i - 1]) for i in range(len(c) - 20, len(c))]
    return {"mkt_ret20": c[-1] / c[-21] - 1, "mkt_rv20": st.pstdev(r) * math.sqrt(252),
            "mkt_sma_gap": st.mean(c[-20:]) / st.mean(c[-50:]) - 1}


def _hmm_obs(bars):
    c = np.array([b["close"] for b in bars], float)
    lr = np.diff(np.log(c))
    rv = np.array([lr[max(0, i - 9):i + 1].std() for i in range(len(lr))]) * math.sqrt(252)
    return np.column_stack([lr * 100, rv]), [b["date"] for b in bars[1:]]


def fit_regime(bars, cut):
    """3-state Gaussian HMM on QQQ (daily return, 10-day vol) fitted on days before `cut`; returns date -> filtered
    (bear, sideways, bull) probabilities for every date, computed with the forward pass only."""
    from hmmlearn.hmm import GaussianHMM
    X, dates = _hmm_obs(bars)
    X, dates = X[10:], dates[10:]
    tr = np.array([d < cut for d in dates])
    if tr.sum() < 120:
        return {}
    m = GaussianHMM(n_components=3, covariance_type="full", n_iter=200, random_state=7).fit(X[tr])
    order = np.argsort(m.means_[:, 0])  # bear (lowest mean return) .. bull
    ll = m._compute_log_likelihood(X)
    out, alpha = {}, None
    for t in range(len(X)):
        e = np.exp(ll[t] - ll[t].max())
        alpha = (m.startprob_ if alpha is None else alpha @ m.transmat_) * e
        alpha = alpha / alpha.sum()
        out[dates[t]] = alpha[order]
    return out


def build(trades_by_ticker, bars_by_ticker, user=None):
    """Rows = (ticker, week, candidate) like v1's pool dataset, with v2 features and all task labels."""
    mbars = bars_by_ticker.get(REGIME_SYMBOL) or []
    mcache = {}
    rows = []
    for sym, wk in trades_by_ticker.items():
        settled = []  # (expiry, pnl/margin of the adopted-style M variant)
        for r in wk:
            pool = r.get("pool") or []
            if not pool or not r.get("feat"):
                continue
            d = r["date"]
            mk = mcache.setdefault(d, _mkt(mbars, d))
            past = [x for e, x in settled if e < d][-4:]
            lag = {"lag_win": st.mean(1.0 if x > 0 else 0.0 for x in past) if past else float("nan"),
                   "lag_ret": st.mean(past) if past else float("nan")}
            cs = {k: [c["cf"].get(k) or 0.0 for c in pool] for k in ("c_edge", "c_score", "c_prem", "c_worst")}
            z = {k: (np.array(v) - np.mean(v)) / (np.std(v) + 1e-9) for k, v in cs.items()}
            er = np.argsort(np.argsort(-np.array(cs["c_edge"]))) / max(len(pool) - 1, 1)
            f0 = r["feat"]
            sig = (f0.get("rv20") or float("nan")) * math.sqrt(max(f0.get("dte") or 1, 1) / 252)
            for j, c in enumerate(pool):
                f = dict(f0, **c["cf"], bear_form=0.0, **mk, **lag)
                f.update(rs20=(f0.get("ret20") or 0) - mk.get("mkt_ret20", 0), up_sig=c["cf"]["up_pct"] / sig,
                         dn_sig=c["cf"]["dn_pct"] / sig, asym_sig=c["cf"]["asym"] / sig,
                         rv_ratio=(f0.get("rv5") or 0) / (f0.get("rv20") or 1), edge_z=z["c_edge"][j], score_z=z["c_score"][j],
                         prem_z=z["c_prem"][j], worst_z=z["c_worst"][j], edge_rank=er[j])
                mg = max(c.get("margin") or 1, 1)
                rows.append({"f": f, "t": sym, "date": d, "rank": c["rank"], "pnl": c["pnl"], "w": 1.0, "src": "backtest",
                             "win": int(c["pnl"] > 0), "big_loss": int(c["pnl"] / mg <= BIG_LOSS),
                             "up_touch": int(c["exit"] in ("short call touched", "gap above short call"))})
            m = (r.get("res") or {}).get("M")
            if m:
                settled.append((r["expiry"], m["pnl"] / max(m.get("margin") or 1, 1)))
    if user:
        Xu, yu, mu = user
        for x, yy, m in zip(Xu, yu, mu):
            f = dict(zip(v1.POOL_FEATURES, x))
            mk = mcache.setdefault(m["date"], _mkt(mbars, m["date"]))
            f.update(mk)
            sig = (f.get("rv20") or float("nan")) * math.sqrt(max(f.get("dte") or 1, 1) / 252)
            f.update(rs20=(f.get("ret20") or 0) - mk.get("mkt_ret20", 0), up_sig=f["up_pct"] / sig, dn_sig=f["dn_pct"] / sig,
                     asym_sig=f["asym"] / sig, rv_ratio=(f.get("rv5") or 0) / (f.get("rv20") or 1))
            rows.append({"f": f, "t": m["t"], "date": m["date"], "rank": -1, "pnl": m["pnl"], "w": m["w"], "src": "user",
                         "win": yy, "big_loss": 0, "up_touch": -1})
    return rows


def matrix(rows, feats, regime=None):
    X = np.full((len(rows), len(feats)), np.nan)
    for i, r in enumerate(rows):
        f = r["f"]
        if regime is not None:
            p = regime.get(r["date"])
            if p is None:  # entry on a day the regime series lacks: use the latest earlier day
                ks = [d for d in regime if d <= r["date"]]
                p = regime[max(ks)] if ks else (np.nan, np.nan, np.nan)
            f = dict(f, hmm_bear=p[0], hmm_side=p[1], hmm_bull=p[2])
        for j, k in enumerate(feats):
            v = f.get(k)
            X[i, j] = float(v) if v is not None else np.nan
    return X


# ---------------------------------------------------------------- models
def models():
    from xgboost import XGBClassifier
    from lightgbm import LGBMClassifier
    from catboost import CatBoostClassifier
    from sklearn.ensemble import ExtraTreesClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.impute import SimpleImputer
    from sklearn.preprocessing import StandardScaler
    imp = lambda: SimpleImputer(strategy="median")
    return {
        "extra_trees": make_pipeline(imp(), ExtraTreesClassifier(n_estimators=400, max_depth=5, min_samples_leaf=60,
                                                                 max_features=0.5, n_jobs=2, random_state=7)),
        "lightgbm": LGBMClassifier(n_estimators=150, num_leaves=4, max_depth=2, learning_rate=0.03, min_child_samples=150,
                                   subsample=0.7, subsample_freq=1, colsample_bytree=0.6, reg_lambda=20, n_jobs=2,
                                   random_state=7, verbose=-1),
        "xgboost": XGBClassifier(n_estimators=150, max_depth=2, learning_rate=0.03, subsample=0.7, colsample_bytree=0.6,
                                 min_child_weight=80, reg_lambda=20, n_jobs=2, random_state=7, verbosity=0),
        "catboost": CatBoostClassifier(iterations=200, depth=3, learning_rate=0.03, l2_leaf_reg=30, random_seed=7,
                                       verbose=0, thread_count=2, allow_writing_files=False),
        "logreg": make_pipeline(imp(), StandardScaler(), LogisticRegression(C=0.5, max_iter=500)),
    }


def _fit(m, X, y, w):
    return v1._fit(m, X, y, w)


class Ensemble:
    """Equal-weight average of the five regularised models (the v2 'win' model)."""

    def fit(self, X, y, w):
        self.ms = [_fit(m, X, y, w) for m in models().values()]
        return self

    def members(self, X):
        return np.column_stack([m.predict_proba(X)[:, 1] for m in self.ms])

    def predict_proba(self, X):
        return self.members(X).mean(1)


def _logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def stacked(Xtr, ytr, wtr, dtr, Xte, inner=3):
    """Benchmark only: logistic meta-model on inner chronological out-of-fold predictions."""
    from sklearn.linear_model import LogisticRegression
    ud = sorted(set(dtr))
    cuts = [ud[int(len(ud) * (0.4 + 0.6 * k / inner))] for k in range(inner)] + ["9999"]
    oof = np.full((len(ytr), len(BASE)), np.nan)
    for k in range(inner):
        tr = np.array([d < cuts[k] for d in dtr]); te = np.array([cuts[k] <= d < cuts[k + 1] for d in dtr])
        if len(set(ytr[tr])) > 1 and te.any():
            oof[te] = Ensemble().fit(Xtr[tr], ytr[tr], wtr[tr]).members(Xtr[te])
    ok = ~np.isnan(oof).any(1)
    meta = LogisticRegression(C=1.0, max_iter=1000).fit(_logit(oof[ok]), ytr[ok], sample_weight=wtr[ok])
    return meta, Ensemble().fit(Xtr, ytr, wtr)


def ranker():
    from lightgbm import LGBMRanker
    return LGBMRanker(n_estimators=150, num_leaves=4, max_depth=2, learning_rate=0.03, min_child_samples=100,
                      subsample=0.7, subsample_freq=1, colsample_bytree=0.6, reg_lambda=20, n_jobs=2, random_state=7, verbose=-1)


def _grades(rows, idx):
    """Within each (ticker, week) pool, relevance 0..4 = P&L quintile."""
    g = defaultdict(list)
    for i in idx:
        g[(rows[i]["t"], rows[i]["date"])].append(i)
    rel = {}
    for k, ii in g.items():
        p = np.array([rows[i]["pnl"] for i in ii], float)
        q = np.argsort(np.argsort(p)) / max(len(p) - 1, 1)
        for i, v in zip(ii, q):
            rel[i] = int(min(4, v * 5))
    keys = sorted(g, key=lambda k: (k[1], k[0]))
    order = [i for k in keys for i in g[k]]
    return order, [len(g[k]) for k in keys], rel


# ---------------------------------------------------------------- metrics
def ece(y, p, bins=10):
    y, p = np.asarray(y), np.asarray(p)
    e = 0.0
    for b in range(bins):
        m = (p >= b / bins) & ((p < (b + 1) / bins) if b < bins - 1 else (p <= 1))
        if m.any():
            e += m.mean() * abs(y[m].mean() - p[m].mean())
    return e


def scores(y, p):
    from sklearn.metrics import roc_auc_score, brier_score_loss, log_loss, average_precision_score, accuracy_score
    y, p = np.asarray(y), np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    top = np.argsort(-p)[: max(1, len(p) // 10)]
    return {"auc": round(float(roc_auc_score(y, p)), 4), "pr_auc": round(float(average_precision_score(y, p)), 4),
            "brier": round(float(brier_score_loss(y, p)), 4), "log_loss": round(float(log_loss(y, p)), 4),
            "ece": round(float(ece(y, p)), 4), "accuracy": round(float(accuracy_score(y, p > 0.5)), 4),
            "precision_top10": round(float(y[top].mean()), 4), "base_rate": round(float(y.mean()), 4), "n": int(len(y))}


def _picks(rows, idx, score, gate=None, thr=None):
    wk = defaultdict(list)
    for i in idx:
        wk[(rows[i]["t"], rows[i]["date"])].append(i)
    out = []
    for ii in wk.values():
        if any(np.isnan(score[i]) for i in ii):
            continue
        b = max(ii, key=lambda i: score[i])
        if thr is not None and (score if gate is None else gate)[b] <= thr:
            continue
        out.append({"date": rows[b]["date"], "pnl": rows[b]["pnl"], "i": b, "t": rows[b]["t"]})
    return out


def book(items):
    b = v1._book(items)
    if b["trades"]:
        b["avg"] = round(b["total"] / b["trades"])
    return b


# ---------------------------------------------------------------- benchmark: v1 vs v2 on identical out-of-sample rows
def benchmark(trades_by_ticker, bars_by_ticker, user=None, holdout=None, folds=5, start=0.5, n_boot=500, log=print):
    from sklearn.metrics import roc_auc_score
    T0 = time.time()
    rows = build(trades_by_ticker, bars_by_ticker, user)
    hrows = build(holdout, bars_by_ticker) if holdout else []
    n, nh = len(rows), len(hrows)
    bt = [i for i, r in enumerate(rows) if r["src"] == "backtest"]
    us = [i for i, r in enumerate(rows) if r["src"] == "user"]
    dates = sorted({rows[i]["date"] for i in bt})
    cuts = [dates[int(len(dates) * (start + (1 - start) * k / folds))] for k in range(folds)] + ["9999"]
    lab = lambda rr, t: np.array([r[t] for r in rr])
    y, yh = {t: lab(rows, t) for t in ("win", "big_loss", "up_touch")}, {t: lab(hrows, t) for t in ("win", "big_loss", "up_touch")}
    w = np.array([r["w"] for r in rows]); rd = [r["date"] for r in rows]; hd = [r["date"] for r in hrows]
    X1, X2 = matrix(rows, v1.POOL_FEATURES), matrix(rows, FEATURES)
    H1, H2 = (matrix(hrows, v1.POOL_FEATURES), matrix(hrows, FEATURES)) if hrows else (None, None)
    P = defaultdict(lambda: np.full(n, np.nan)); PH = defaultdict(lambda: np.full(nh, np.nan))
    fold_rep, secs = [], defaultdict(float)
    for k in range(folds):
        tr = np.array([i for i in bt + us if rd[i] < cuts[k]]); te = np.array([i for i in bt if cuts[k] <= rd[i] < cuts[k + 1]])
        th = np.array([i for i in range(nh) if cuts[k] <= hd[i] < cuts[k + 1]], int)
        if len(te) == 0 or len(set(y["win"][tr])) < 2:
            continue
        rep = {"fold": k + 1, "train_until": cuts[k], "n_train": int(len(tr)), "n_test": int(len(te)), "n_holdout_test": int(len(th))}
        from .ml_universe import USER_TICKERS
        old = np.array([i for i in tr if rows[i]["t"] in USER_TICKERS])
        if len(old) and len(set(y["win"][old])) > 1:  # the model as it ran on Render: v1 extra trees on the 15 tickers only
            m0 = _fit(v1._models()["extra_trees"], X1[old], y["win"][old], w[old])
            P["v0:render_extra_trees_15_tickers"][te] = m0.predict_proba(X1[te])[:, 1]
            if len(th):
                PH["v0:render_extra_trees_15_tickers"][th] = m0.predict_proba(H1[th])[:, 1]
        for name, m in v1._models().items():  # v1, fitted exactly as ml.walk_forward does
            t0 = time.time()
            _fit(m, X1[tr], y["win"][tr], w[tr])
            P[f"v1:{name}"][te] = m.predict_proba(X1[te])[:, 1]
            if len(th):
                PH[f"v1:{name}"][th] = m.predict_proba(H1[th])[:, 1]
            secs[f"v1:{name}"] += time.time() - t0
        t0 = time.time()
        ens = Ensemble().fit(X2[tr], y["win"][tr], w[tr])
        secs["v2:ensemble (5 models)"] += time.time() - t0
        Pm = ens.members(X2[te])
        for j, nm in enumerate(BASE):
            P[f"v2:{nm}"][te] = Pm[:, j]
        P["v2:ensemble"][te] = Pm.mean(1)
        if len(th):
            Hm = ens.members(H2[th])
            for j, nm in enumerate(BASE):
                PH[f"v2:{nm}"][th] = Hm[:, j]
            PH["v2:ensemble"][th] = Hm.mean(1)
        t0 = time.time()
        meta, e2 = stacked(X2[tr], y["win"][tr], w[tr], [rd[i] for i in tr], X2[te])
        P["v2(rejected):stacked_meta"][te] = meta.predict_proba(_logit(e2.members(X2[te])))[:, 1]
        secs["v2(rejected):stacked_meta"] += time.time() - t0
        reg = fit_regime(bars_by_ticker[REGIME_SYMBOL], cuts[k])  # rejected feature set, scored for the record
        Xr = matrix(rows, FEATURES + REGIME, reg)
        P["v2(rejected):ensemble+regime_feats"][te] = Ensemble().fit(Xr[tr], y["win"][tr], w[tr]).predict_proba(Xr[te])
        trb = np.array([i for i in tr if rows[i]["src"] == "backtest"])
        order, grp, rel = _grades(rows, trb)
        rk = ranker().fit(X2[order], [rel[i] for i in order], group=grp)
        P["rank(rejected):lgbm_lambdarank"][te] = rk.predict(X2[te])
        for task in ("big_loss", "up_touch"):  # downside-risk and target-touch engines (backtest rows only)
            m1 = _fit(v1._models()["extra_trees"], X1[trb], y[task][trb], w[trb])
            P[f"{task}:v1_features_extra_trees"][te] = m1.predict_proba(X1[te])[:, 1]
            e = Ensemble().fit(X2[trb], y[task][trb], w[trb])
            P[f"{task}:v2_ensemble"][te] = e.predict_proba(X2[te])
            if len(th):
                PH[f"{task}:v1_features_extra_trees"][th] = m1.predict_proba(H1[th])[:, 1]
                PH[f"{task}:v2_ensemble"][th] = e.predict_proba(H2[th])
        for name in list(P):
            if name.startswith(("v0:", "v1:", "v2")) and len(set(y["win"][te])) > 1:
                rep[f"auc_{name}"] = round(float(roc_auc_score(y["win"][te], P[name][te])), 4)
        fold_rep.append(rep)
        log(f"fold {k + 1}/{folds} done ({time.time() - T0:.0f}s)")
    oos = np.array([i for i in bt if not np.isnan(P["v1:gbm"][i])])
    hos = np.array([i for i in range(nh) if not np.isnan(PH["v1:gbm"][i])], int)
    v1n = list(v1._models())
    mf = {nm: st.mean(f[f"auc_v1:{nm}"] for f in fold_rep) for nm in v1n}
    top3 = sorted(v1n, key=lambda x: -mf[x])[:3]
    for PP in (P, PH):
        PP["v1:ensemble_top3"] = np.mean([PP[f"v1:{x}"] for x in top3], axis=0)
    for f in fold_rep:
        te = np.array([i for i in oos if f["train_until"] <= rd[i] < cuts[cuts.index(f["train_until"]) + 1]])
        f["auc_v1:ensemble_top3"] = round(float(roc_auc_score(y["win"][te], P["v1:ensemble_top3"][te])), 4)
    mf["ensemble_top3"] = st.mean(f["auc_v1:ensemble_top3"] for f in fold_rep)
    v1c = "v1:" + max(mf, key=lambda x: mf[x])
    metrics = {}
    for nm in [x for x in P if x.startswith(("v0:", "v1:", "v2", "rank"))]:
        metrics[nm] = scores(y["win"][oos], P[nm][oos])
        fa = [f[f"auc_{nm}"] for f in fold_rep if f"auc_{nm}" in f]
        if fa:
            metrics[nm].update(mean_fold_auc=round(st.mean(fa), 4), worst_fold_auc=round(min(fa), 4), last_fold_auc=fa[-1])
    hmetrics = {nm: scores(yh["win"][hos], PH[nm][hos]) for nm in PH if nm.startswith(("v0:", "v1:", "v2:")) and not np.isnan(PH[nm][hos]).any()} if len(hos) else {}
    tasks = {t: {nm.split(":", 1)[1]: scores(y[t][oos], P[nm][oos]) for nm in P if nm.startswith(t + ":")} for t in ("big_loss", "up_touch")}
    htasks = {t: {nm.split(":", 1)[1]: scores(yh[t][hos], PH[nm][hos]) for nm in PH if nm.startswith(t + ":")} for t in ("big_loss", "up_touch")} if len(hos) else {}
    # trading: one structure (4 legs + futures) per ticker-week, out of sample
    def books_for(rr, idx, PP):
        b, pk = {}, {}
        wk = defaultdict(list)
        for i in idx:
            wk[(rr[i]["t"], rr[i]["date"])].append(i)
        pk["baseline: always the top-ranked structure"] = [{"date": rr[min(ii, key=lambda i: rr[i]["rank"])]["date"],
                                                            "pnl": rr[min(ii, key=lambda i: rr[i]["rank"])]["pnl"],
                                                            "i": min(ii, key=lambda i: rr[i]["rank"]), "t": k_[0]} for k_, ii in wk.items()]
        for nm in [x for x in PP if x.startswith("v0:")] + [v1c, "v1:ensemble_top3", "v2:ensemble"] + [x for x in PP if x.startswith(("v2(rejected)", "rank"))]:
            if nm.startswith("rank"):
                pk[f"{nm} pick"] = _picks(rr, idx, PP[nm])
                continue
            pk[f"{nm} pick"] = _picks(rr, idx, PP[nm])
            for thr in (0.5, 0.55):
                pk[f"{nm} pick p>{thr}"] = _picks(rr, idx, PP[nm], thr=thr)
        for k_, items in pk.items():
            if items:
                b[k_] = book(items)
        return b, pk
    books, picks = books_for(rows, oos, P)
    hbooks, hpicks = books_for(hrows, hos, PH) if len(hos) else ({}, {})
    v1_pol, v2_pol = f"{v1c} pick p>{PICK_THRESHOLD}", f"v2:ensemble pick p>{PICK_THRESHOLD}"
    # week-block bootstrap: v2 ensemble vs v1 champion (same rows), AUC and P&L of the live policies
    rng = np.random.default_rng(7)
    wk = defaultdict(list)
    for i in oos:
        wk[(rows[i]["t"], rd[i])].append(i)
    keys = list(wk)
    pv1 = {(x["t"], x["date"]): x["pnl"] for x in picks[v1_pol]}; pv2 = {(x["t"], x["date"]): x["pnl"] for x in picks[v2_pol]}
    dauc, dpnl = [], []
    for _ in range(n_boot):
        s = [keys[j] for j in rng.integers(0, len(keys), len(keys))]
        ii = np.array([i for k_ in s for i in wk[k_]])
        if len(set(y["win"][ii])) < 2:
            continue
        dauc.append(roc_auc_score(y["win"][ii], P["v2:ensemble"][ii]) - roc_auc_score(y["win"][ii], P[v1c][ii]))
        dpnl.append(sum(pv2.get(k_, 0) for k_ in s) - sum(pv1.get(k_, 0) for k_ in s))
    ci = lambda a: [round(float(np.percentile(a, 5)), 4), round(float(np.percentile(a, 95)), 4)]
    m1, m2 = metrics[v1c], metrics["v2:ensemble"]
    b1, b2 = books[v1_pol], books[v2_pol]
    checks = {"auc_higher": m2["auc"] > m1["auc"], "brier_lower": m2["brier"] < m1["brier"],
              "worst_fold_auc_not_lower": m2["worst_fold_auc"] >= m1["worst_fold_auc"],
              "policy_pnl_higher": b2["total"] > b1["total"], "policy_drawdown_not_worse": b2["max_drawdown"] >= b1["max_drawdown"]}
    # segment: the user's own tickers (where the PDF trades are) — adopted separately if v2 wins there
    from .ml_universe import USER_TICKERS
    seg = np.array([i for i in oos if rows[i]["t"] in USER_TICKERS])
    seg_checks, seg_rep = {}, None
    if len(seg) and len(set(y["win"][seg])) > 1:
        s1, s2 = scores(y["win"][seg], P[v1c][seg]), scores(y["win"][seg], P["v2:ensemble"][seg])
        k1, k2 = book(_picks(rows, seg, P[v1c], thr=PICK_THRESHOLD)), book(_picks(rows, seg, P["v2:ensemble"], thr=PICK_THRESHOLD))
        seg_checks = {"auc_higher": s2["auc"] > s1["auc"], "brier_lower": s2["brier"] < s1["brier"],
                      "policy_pnl_higher": k2.get("total", 0) > k1.get("total", 0),
                      "policy_drawdown_not_worse": k2.get("max_drawdown", 0) >= k1.get("max_drawdown", 0)}
        seg_rep = {"tickers": sorted({rows[i]["t"] for i in seg}), "n_rows": int(len(seg)), "v1": s1, "v2": s2,
                   "v1_policy": k1, "v2_policy": k2, "checks": seg_checks, "v2_wins": all(seg_checks.values())}
    if hmetrics:
        checks["holdout_auc_higher"] = hmetrics["v2:ensemble"]["auc"] > hmetrics[v1c]["auc"]
        checks["holdout_pnl_higher"] = hbooks[v2_pol]["total"] > hbooks[v1_pol]["total"]
    return {
        "generated_in_secs": round(time.time() - T0, 1), "n_rows": n, "n_backtest_rows": len(bt), "n_user_rows": len(us),
        "n_oos_rows": int(len(oos)), "n_oos_weeks": len(keys), "n_holdout_rows": int(len(hos)),
        "holdout_tickers": sorted(holdout) if holdout else [], "train_tickers": sorted(trades_by_ticker),
        "folds": fold_rep, "cuts": cuts[:-1], "label": "win = candidate P&L after costs > 0 (same label as v1)",
        "features_v1": list(v1.POOL_FEATURES), "features_v2": FEATURES, "features_rejected": REGIME,
        "v1_champion": v1c, "v1_ensemble_members": top3, "metrics_win": metrics, "holdout_metrics_win": hmetrics,
        "other_tasks": tasks, "holdout_other_tasks": htasks, "trading_oos": books, "holdout_trading": hbooks,
        "v1_policy": v1_pol, "v2_policy": v2_pol,
        "bootstrap": {"n": len(dauc), "auc_diff_v2_minus_v1": {"mean": round(float(np.mean(dauc)), 4), "ci90": ci(dauc)},
                      "policy_pnl_diff_v2_minus_v1": {"mean": round(float(np.mean(dpnl))), "ci90": [round(x) for x in ci(dpnl)]}},
        "promotion": {"checks": checks, "recommend_promote": all(checks.values()), "user_tickers": seg_rep,
                      "rule": "v2 drives the live pick only where it passes every check (whole universe incl. unseen tickers, "
                              "or your own tickers); everywhere else the previous model (v1) stays live"},
        "train_secs": {k: round(v, 2) for k, v in secs.items()},
    }


# ---------------------------------------------------------------- live use: suggest the 4 legs + futures
STATE: dict = {"model": None, "risk": None, "report": None, "enabled": False, "trained_at": None}


def train_live(trades_by_ticker, bars_by_ticker, user=None):
    """Final v2 models on all rows (after the benchmark): win ensemble + big-loss risk ensemble."""
    rows = build(trades_by_ticker, bars_by_ticker, user)
    X = matrix(rows, FEATURES)
    y = np.array([r["win"] for r in rows]); w = np.array([r["w"] for r in rows])
    bt = np.array([i for i, r in enumerate(rows) if r["src"] == "backtest"])
    STATE["model"] = Ensemble().fit(X, y, w)
    STATE["risk"] = Ensemble().fit(X[bt], np.array([rows[i]["big_loss"] for i in bt]), w[bt])
    from datetime import datetime, timezone
    STATE["trained_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return STATE


def live_features(mf, cands):
    """cands: list of dicts with v1 candidate features (ml.cand_features output). Adds the v2 cross-sectional and
    sigma features exactly as build() does for backtest rows."""
    cs = {k: [c.get(k) or 0.0 for c in cands] for k in ("c_edge", "c_score", "c_prem", "c_worst")}
    z = {k: (np.array(v) - np.mean(v)) / (np.std(v) + 1e-9) for k, v in cs.items()}
    er = np.argsort(np.argsort(-np.array(cs["c_edge"]))) / max(len(cands) - 1, 1)
    sig = (mf.get("rv20") or float("nan")) * math.sqrt(max(mf.get("dte") or 1, 1) / 252)
    out = []
    for j, c in enumerate(cands):
        f = dict(mf, **c, bear_form=0.0)
        f.update(up_sig=c["up_pct"] / sig, dn_sig=c["dn_pct"] / sig, asym_sig=c["asym"] / sig,
                 rv_ratio=(mf.get("rv5") or 0) / (mf.get("rv20") or 1), edge_z=z["c_edge"][j], score_z=z["c_score"][j],
                 prem_z=z["c_prem"][j], worst_z=z["c_worst"][j], edge_rank=er[j])
        out.append({"f": f})
    return matrix(out, FEATURES)


def rank_candidates(mf, cands):
    """Returns [(index, p_win, p_big_loss)] best first, or None when the model is not trained."""
    if STATE["model"] is None or not cands:
        return None
    X = live_features(mf, cands)
    pw = STATE["model"].predict_proba(X)
    pr = STATE["risk"].predict_proba(X) if STATE["risk"] is not None else np.zeros(len(pw))
    return sorted(((i, float(pw[i]), float(pr[i])) for i in range(len(pw))), key=lambda t: -t[1])


def summary():
    """Compact v1-vs-v2 scoreboard for the API / dashboard."""
    r = STATE.get("report") or {}
    if not r.get("metrics_win"):
        return {"available": False, "note": "v2 trains after the daily ML job (or ~5 min after a restart)"}
    mw, hw = r["metrics_win"], r.get("holdout_metrics_win") or {}
    v1c = r["v1_champion"]
    keep = ("auc", "brier", "log_loss", "ece", "accuracy", "precision_top10", "mean_fold_auc", "worst_fold_auc", "last_fold_auc", "base_rate", "n")
    return {"available": True, "enabled": bool(STATE.get("enabled")), "scope": STATE.get("scope") or "trained_tickers",
            "adopted": {"all": "v2", "user_tickers": "v2 for your tickers, v1 elsewhere"}.get(STATE.get("scope"), "v1") if STATE.get("enabled") else "v1", "trained_at": STATE.get("trained_at"),
            "v1_champion": v1c, "v1_policy": r.get("v1_policy"), "v2_policy": r.get("v2_policy"), "threshold": PICK_THRESHOLD,
            "models": {k: {x: v.get(x) for x in keep} for k, v in mw.items()},
            "holdout_models": {k: {x: v.get(x) for x in keep} for k, v in hw.items()},
            "trading": r.get("trading_oos"), "holdout_trading": r.get("holdout_trading"), "other_tasks": r.get("other_tasks"),
            "holdout_other_tasks": r.get("holdout_other_tasks"), "bootstrap": r.get("bootstrap"), "promotion": r.get("promotion"),
            "n_rows": r.get("n_rows"), "n_oos_rows": r.get("n_oos_rows"), "n_oos_weeks": r.get("n_oos_weeks"),
            "n_holdout_rows": r.get("n_holdout_rows"), "train_tickers": r.get("train_tickers"), "holdout_tickers": r.get("holdout_tickers"),
            "features_v2": r.get("features_v2"), "features_rejected": r.get("features_rejected"), "train_secs": r.get("train_secs"),
            "recent": (STATE.get("recent") or [])[-30:],
            "caveat": "Labels come from the model-priced backtest of this strategy (real price paths, Black-Scholes option prices, "
                      "IV/RV assumed 1.15). Scores are out of sample; several designs were tried on the same weeks, so the "
                      "unseen-ticker holdout is the fairest check."}
