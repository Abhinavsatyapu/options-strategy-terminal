# Strategy ML: previous vs new models (2026-12-15)

**What the models predict:** strategy outcomes, never prices. Each week, for each ticker, the engine builds the top 12
PDF-valid structures (4 legs + futures hedge, current rules: bull form, 96% hedge, unwind at short-strike touch). The model
scores each structure's chance of making money after costs. The live pick is the highest-scoring structure, and it is
traded only if p > 55%. Labels come from the model-priced 52-week backtest: real daily price paths, Black-Scholes option
prices, and IV/RV assumed at 1.15 because there are no historical option quotes.

**Validation:** walk-forward on time, with 5 expanding folds over the second half of the year. A model never sees a week it is
scored on. On top of that, 19 liquid tickers are never used for training or model selection (the unseen holdout).

## Same test rows, three systems

The "previous" model is the one that ran on Render: ExtraTrees trained on your 15 tickers. The new systems are trained on
90 liquid US tickers (`backend/app/ml_universe.py`). All three are scored on the identical walk-forward rows.

| Scored on | Metric | Previous (Render, 15 tickers) | v1 retrained, 90 tickers | **v2 ensemble**, 90 tickers |
|---|---|---|---|---|
| All 90 tickers, 15,080 structures | AUC | 0.582 | 0.592 | **0.593** |
| | Brier | 0.2507 | **0.2417** | 0.2423 |
| | Accuracy | 55.8% | 56.9% | **58.2%** |
| | Policy P&L (trades, win rate) | $61.4k (710, 53.2%) | $62.4k (596, 56.5%) | **$73.8k** (589, 56.4%) |
| | Max drawdown | −$40.6k | −$40.7k | **−$33.9k** |
| Your 15 tickers, 3,973 structures | AUC | 0.578 | 0.576 | **0.583** |
| | Brier | 0.2491 | 0.2472 | **0.2455** |
| | Policy P&L (trades, win rate) | $20.7k (209, 56.0%) | $19.2k (231, 55.0%) | **$31.2k** (208, 56.2%) |
| | Max drawdown | −$13.0k | −$16.7k | **−$12.2k** |
| 19 unseen tickers, 3,265 structures | AUC | 0.571 | **0.591** | 0.584 |
| | Brier | 0.2548 | **0.2419** | 0.2440 |
| | Policy P&L (trades, win rate) | **$13.7k** (160, 48.7%) | $13.6k (120, **55.8%**) | $9.3k (120, 52.5%) |

## Adopted (automatic, re-decided after every daily retrain)

* **Your 15 tickers → v2 ensemble.** It beats the previous model there on AUC, Brier, policy P&L and drawdown.
* **Every other ticker → v1 retrained on the 90-ticker universe** (logistic-regression champion). v2 did not beat it on
  the unseen tickers, so v2 is not used there.

Rule: v2 is used only where it passes every check against the live previous model. Otherwise the previous model stays.

## What v2 is

* **Features:** the v1 features, plus cross-sectional features (each structure's edge, score, premium and worst case
  ranked against the other 11 that week) and the short-strike distances in 1-sigma units.
* **Models:** regularised ExtraTrees, LightGBM, XGBoost, CatBoost and logistic regression, averaged with equal weights.
  The design was fixed before the unseen-ticker test.
* **Extra engines:**
  * big loss (≥8% of margin): AUC 0.84, also on unseen tickers
  * upside short-strike touch: AUC 0.68
  * the big-loss risk is shown on the v2 card.

**Tested and rejected,** because each was worse out of sample:
* market-regime features (QQQ trend/vol, a 3-state hidden Markov model filtered forward only)
* a stacked meta-model
* LightGBM learning-to-rank

**Not built:** TFT / LSTM / GRU. With about 52 weekly decisions per ticker, gradient boosting and linear models already
sit near the data's limit. Deep sequence models would need far more history.

## Caveats

* The AUC gains are small. A bootstrap over weeks puts v2 − v1 AUC at +0.001 (90% range −0.009 to +0.010).
* Several designs were tried on the same weeks. The unseen-ticker holdout is the fairest check.
* Labels are model-priced. Confirm on real fills before sizing up.

Reproduce: `cd backend && python -m app.train_ml --out ../state/ml` (≈10 min). It writes `report.json` and `models.pkl`.
