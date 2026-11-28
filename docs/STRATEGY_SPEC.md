# Options Strategy Intelligence Terminal — Strategy Specification

Source: `Options_strategy.pdf` (78 pages, image-only scans). Every page was rasterised and read
visually (no text layer exists). 79 rows were transcribed (page 47 holds two trades) into
`backend/app/data/pdf_records.json`. Many pages are open/closed/re-marked copies of the same trade:
there are **32 unique closed trades** across 10 tickers (AMD, BE, CRCL, CRWV, HOOD, INTC, MSTR, NBIS,
PLTR, SPCX), dated 2026-09-03 → 2026-10-06, with 2–9 days to expiry.

Each rule below is tagged:

* **[CONFIRMED]** — reproduced from the sheet's own numbers, with the match rate.
* **[INFERRED]** — consistent with the data but not provable from it; implemented as a default that the user can change.
* **[NOT IN PDF]** — needed for a live engine, added by me.

---

## 1. Columns in the sheet

| Column | Meaning (as reconstructed) |
|---|---|
| DATE / TOKEN / INVESTMENT | Entry date, ticker, capital allocated to the trade |
| OPTIONS STRIKE PUT / CALL | Two call strikes and two put strikes (4 legs) |
| EXPIRY | Option expiry (weekly, 2–9 DTE) |
| OPT ENTRY QTY | Signed share quantity per leg (+ buy, − sell). 100 = 1 contract |
| OPT ENTRY PRICE/SPREAD | Per-share premium of each leg (sometimes the net spread price) |
| FUT QTY / ENTRY / EXIT | Signed quantity of the stock perpetual/future used as hedge, entry & exit price |
| UPSIDE / DOWN DISTANCE | $ distance from entry price to the short call / short put strike |
| BASKET DISTANCE / TOTAL BASKETS / BASKET LOSS / TOTAL MM LOSS | Futures market-making (grid) parameters and the loss reserve |
| UPSIDE/DOWNSIDE OPTION PL TODAY | Option-position MTM if the price moved to the target **today** |
| UPSIDE/DOWNSIDE OPTION PL EXPIRY | Option-position P&L at expiry at the target |
| UPSIDE/DOWNSIDE FUT PNL | Futures P&L at each target |
| ESTIMATED UPSIDE/DOWNSIDE NET PNL (TODAY / EXPIRY) | Options + futures + MM reserve |
| NET BOOKED PNL / MARKET MAKING PL / TOTAL_PNL | Realised option+futures P&L, realised grid P&L, their sum |
| APY / END DATE / STATUS / DIRECTION | Annualised return, close date, OPEN/CLOSED, side the price went |

## 2. Structure — [CONFIRMED]

Every trade is the same 4-leg + futures construction, in one of two mirror images:

| | Bull form | Bear form |
|---|---|---|
| Debit spread | Buy call ≈ ATM, sell call at **S + up** | Buy put ≈ ATM, sell put at **S − dn** |
| Credit spread | Sell put at **S − dn**, buy put further OTM | Sell call at **S + up**, buy call further OTM |
| Futures | **Short** | **Long** |

* Futures are always opposite to the debit spread: **78/78** rows.
* The short call sits exactly at S + up and the short put at S − dn (median error 0.00).
* Credit-spread quantity = **2 × debit-spread quantity**: **70/78** rows (the 8 exceptions are visible typos — their P&L cells use the 2:1 ratio).
* Debit long strike is the listed strike nearest spot: median +0.32% OTM (range −2.8% … +2.2%).
* Credit wing width / debit width: median 0.60 (0.33 … 1.00) — so 2 × credit max-loss ≈ debit max-value.
* Net premium is close to zero: the credit spread pays for a median **82%** of the debit spread (IQR 0.68–0.98, 75 rows); median net −$160.

## 3. Formulas — [CONFIRMED]

```
UpFutPnL   = FutQty × UpDistance                 154/156 cells
DownFutPnL = −FutQty × DownDistance
Est.Net(X) = OptionPnL(X) + FutPnL(X) + TotalMMLoss   (X ∈ up-today, dn-today, up-expiry, dn-expiry)   308/312 cells
OptionPnL_expiry(target) = Σ qty × (intrinsic(target) − entry premium)   at target = short call (up) / short put (down)
                                                                         up 55/74, dn 59/74 within $60
TOTAL_PNL  = NetBookedPnL + MarketMakingPL
APY        = TOTAL_PNL / Investment × 365 / max(days held, 1) × 100      33/38
```
The expiry mismatches are rows whose premiums are blurry or were edited after the P&L cells were filled.

## 4. Futures hedge sizing — [CONFIRMED, approximate]

```
F_balance = (DownOptionPnL_today − UpOptionPnL_today) / (UpDistance + DownDistance)
FutQty    ≈ 0.95 × F_balance   (actual/F_balance: median 0.947, range 0.87–1.15)
```
This makes today's net P&L roughly equal at both targets (≈ flat), so the position earns from time decay
toward the expiry values. Balancing on expiry values instead fits worse (median 0.86, range 0.67–1.17).
Implemented as: `FutQty = trunc_to_lot(0.95 × F_balance)`; sign is automatically opposite to the debit spread.

"Option P&L today" requires re-pricing the options at the target **now**. The sheet's numbers came from a
broker analyser; the engine uses Black-Scholes with each leg's own live implied volatility (sticky strike).

## 5. Market-making grid — partially confirmed

* Basket distance ≈ 1.2% of price (median 1.24%, 0.4–3.7%), rounded to a round number ($1 under $100, $2 for $100–200, $3–4 above $200 in the sheet). [INFERRED]
* Total baskets 1–12; basket loss and total MM loss are **inputs**, not derived (Σ basket loss ≠ total MM loss). The engine treats Total MM Loss as a user reserve (defaults: −$50 to −$150 by price, from the sheet).
* Grid P&L is realised separately and is **not** forecast by the engine.

## 6. Sizing — [INFERRED]

Investment ≈ 0.88 × futures notional (0.72–1.20). Debit-spread size in the sheet: 1–10 contracts.
Engine: choose debit contracts n so that |FutQty| × S ≈ Capital / 0.88, n ≥ 1.

## 7. Target distances — [INFERRED]

Up/down distances were 3.6–14% of price (median 6.8% / 6.3%) for 2–9 DTE on high-IV names. The sheet
does not record IV, so the rule linking distance to volatility cannot be verified. Engine default: search
short strikes between 0.6σ and 1.4σ of the expiry expected move (σ = ATM IV × S × √T), pick the
configuration that maximises the *smaller* of the two expiry net P&Ls while keeping today's net P&L near flat.

## 8. Direction choice — [NOT IN PDF]

22 unique closed trades are bull form and 10 bear form; the sheet doesn't say why. The engine builds both
and picks by score; a trend indicator (20-day vs 50-day mean, price vs ATR band) is shown as context and
can be forced via the Direction setting.

## 9. Historical record — what it does and doesn't show

* 32 unique closed trades, total P&L $9,700, all positive; 76% from options+futures, 24% from market making.
* Median hold 3 days; booked P&L was a median 18% of the estimated expiry P&L — trades are closed early.
* Only closed trades appear and there are no open-loss closes, so **this is not evidence of profitability**.
  Structural risk: beyond the debit spread's short strike the futures leg loses without limit, and the sheet
  never shows a trade that ran through a target.

## 10. Added by the engine — [NOT IN PDF]

Black-Scholes pricing/Greeks/IV solver; delta-neutral hedge comparison; quote validation (stale, crossed,
zero-bid, wide spread, OI); contract-multiplier check; Reg-T-style margin estimate; fees and slippage;
mid (theoretical) vs natural (executable) P&L; earnings-in-window warning; perp venue discovery
(Hyperliquid HIP-3, Binance USDⓈ-M TradFi) with a price-sanity check against spot.

## Short-strike distance (revised 2026-11-24)

The PDF places the short strikes by % of price, and its distance grows with days to expiry (79 rows; corr 0.55 with √DTE):
0–3 DTE median 4.7% up / 5.1% down, 4–5 DTE 6.8% / 5.8%, 6–9 DTE 7.1% / 7.1%.
Fitted rule: **up = 3.26% + 1.65%·√DTE, down = 3.84% + 1.23%·√DTE**, times the ticker's own factor where the PDF traded it ≥3 times
(BE 1.11/1.08, CRCL 1.04/1.15, CRWV 0.86/1.19, HOOD 0.97/0.79, MSTR 0.65/0.71, NBIS 1.30/1.08, PLTR 0.75/0.97, SPCX 0.81/0.79).
Search band 0.85–1.25 × target; distance-to-target is the primary ranking term. Replaces the earlier 0.5–1.25σ window,
which for low-IV tickers or short expiries put strikes 1.4–3% away (AAPL) — far closer than the sheet ever traded.

Model backtest (14 tickers × 52 weeks, entered 2026-11-24, A @ 96%): PDF rule −$57.0k; PDF band without distance ranking −$53.3k;
old σ window −$38.1k. The same σ rule made +$29.3k on 2026-11-22. The swing comes from the IV/RV input taken from the live chain
(e.g. HOOD 1.40 → 1.13, NVDA 1.06 → 0.80), not from the strike rule: the model backtest cannot rank strike rules reliably.
Real historical option quotes are needed for that.

## Credit-side (downside in the bull form) distance — option added 2026-11-25

PDF: the credit side sat closer than the debit side — bull form down/up median 0.80 (middle half 0.70–0.85, 49 trades;
all 8 HOOD trades 0.69–0.89); bear form up/down median 0.80. A wider credit side earned more at that target (corr 0.49).
Setting `credit_distance`: `match` (default, user's choice) = same % as the debit side; `wide` = 90% of it; `pdf` = the fitted
PDF distance. Model check (HOOD-like, 9 DTE): pdf 7.9%/6.3% → +$881/+$566, worst ±2σ −$1,554; match 7.9%/7.9% → +$809/+$709,
worst ±2σ −$1,799, more capital. Wider downside = more profit at the down target, more loss in the middle.

## ML layer and evaluation (added 2026-11-28) — backend/app/ml.py

Dataset: one row per (ticker, week, variant M / BEST / A@0.96 / D2) from the 52-week backtest; label = P&L > 0 after costs.
Features known at entry only (tested: changing future bars does not change features): realised vol 5/20d, IV/RV, 5/20-day
return, SMA20/50 gap, ATR %, share of >2% gaps in 20 days, DTE, short-strike distances, downside−upside asymmetry,
futures per lot, variant. Models: gradient-boosted trees (used) and logistic regression (reference).
Offline eval: walk-forward, expanding window, 5 folds over the second half of the year; AUC, Brier vs base rate, accuracy
vs majority, and out-of-sample trading P&L vs baselines (always M, always best-score).
Release gate: AUC ≥ 0.55 and the best ML policy beats the best baseline on P&L — otherwise the model is shown as "off".
Online: probabilities shown on the two recommendations; every prediction logged (MLPRED) and kept at /api/ml/report.
CI: GitHub Actions runs the test suite (incl. the no-look-ahead test) on every push.
