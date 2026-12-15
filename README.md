# Options Strategy Intelligence Terminal

A research and recommendation engine that rebuilds the four-leg options + futures-hedge methodology
from `Options_strategy.pdf` and applies it to live US option chains. **Analysis only — it never places orders.**

* `docs/STRATEGY_SPEC.md` — every rule extracted from the PDF, with match rates (confirmed vs inferred).
* `backend/` — FastAPI API, calculation engine, data providers, database (SQLite by default, Postgres via `DATABASE_URL`).
* `frontend/` — static 14-page terminal; talks to the API at `window.OSIT_API` (`js/config.js`).

## Data sources

| Data | Provider (in order) | Notes |
|---|---|---|
| Option chains, bid/ask, IV, Greeks | Alpha Vantage `REALTIME_OPTIONS` → Tradier (free sandbox: 15-min delayed) → Eulerpool (free key) → Cboe delayed | AV realtime needs the 600 or 1200 req/min plan; on other plans AV returns sample data, which the app detects and skips. Cboe is ~15 min delayed and always labelled DELAYED. |
| Underlying price | Tradier → Alpha Vantage (realtime entitlement) → Cboe → Yahoo | Status pill shows provider and live/delayed. |
| Daily bars (HV, ATR, levels) | Alpha Vantage → Tradier → Yahoo chart | |
| Earnings | Alpha Vantage `EARNINGS_CALENDAR` | Without a key, event risk is reported as UNKNOWN. |
| Hedge instruments | Hyperliquid (all perp dexes incl. HIP-3 such as trade.xyz), Binance USDⓈ-M | Public APIs. Matches more than 5% away from the stock price are rejected as name collisions. If nothing is found, the app says so. |
| Ticker universe | Nasdaq Trader symbol directory → AV `LISTING_STATUS` | Every listed US stock/ETF is searchable. |
| Backtest chains | Alpha Vantage `HISTORICAL_OPTIONS` | Premium plans only. |

No sample or synthetic prices are ever substituted when a provider fails.

## Environment variables (server only)

`ALPHAVANTAGE_API_KEY`, `TRADIER_TOKEN`, `TRADIER_SANDBOX`, `EULERPOOL_API_KEY`, `OPTIONS_PROVIDERS`, `APP_PASSWORD` (optional login),
`SESSION_SECRET`, `DATABASE_URL`, `CORS_ORIGINS`, `REALTIME_TTL`, `DELAYED_TTL`, `RISK_FREE_RATE`.

## Run locally

```bash
cd backend && pip install -r requirements.txt && uvicorn app.main:app --reload
cd frontend && python -m http.server 5173   # set js/config.js: window.OSIT_API = "http://127.0.0.1:8000";
cd backend && python -m pytest -q           # engine + PDF replay tests
```

## Deploy

**Cloudflare (free plan, current):** Worker + D1 + KV serve the dashboard; GitHub Actions runs the Python engine and ML
hourly / daily / on demand. Setup and secrets: `docs/CLOUDFLARE.md`.

`render.yaml` (legacy) defines the API (Python web service) and the terminal (static site) in Singapore.

## ML

Previous vs new strategy models, scores and the automatic adoption rule: `docs/ML_V2.md`. Retrain:
`cd backend && python -m app.train_ml --out ../state/ml`.
