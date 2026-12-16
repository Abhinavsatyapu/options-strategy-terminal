# Running the terminal on Cloudflare (free plan)

Render suspended `osit-api` for billing on 2026-12-07. This setup runs everything on free tiers:

| Piece | Where | What it does |
|---|---|---|
| Dashboard + `/api/*` | Cloudflare Worker `osit-terminal` (free) | Login (same token as the Python API), serves results, Monitor + Journal in D1. Never parses big JSON, so it stays inside the free 10 ms CPU limit. |
| Monitor, Journal, job queue | Cloudflare D1 `osit-terminal` (`11f9acb3-…`) | Same columns as the Python tables. Schema: `cloudflare/schema.sql` (already applied). |
| On-demand results | Workers KV `osit-terminal-results` (`405a9a3c…`) | Results for tickers/settings not in the hourly snapshot; expire after 30 min. |
| Strategy engine, option chains, ML | GitHub Actions (`.github/workflows/cloudflare.yml`) | Runs the **unchanged** FastAPI app in-process (`backend/app/cfjob.py`). |

Schedules (UTC, weekdays; started by the Worker's Cloudflare cron trigger, because GitHub's own schedule skipped or delayed runs by hours — GitHub keeps only a Saturday backup retrain): `snapshot` hourly at :47 from 14:47 to 20:47 (US session) → deploys the Worker with fresh
results; `train` at 21:17 (02:47 IST) → strategy backtest + adoption, ML previous-vs-new benchmark on the liquid US
universe, better model adopted. State (trained models, adopted variant) lives on the `cf-state` branch.

A ticker or setting that is not in the snapshot: the Worker starts an `ondemand` run and the page waits (~1–2 min).

## One-time setup (needs you)

1. **Cloudflare API token** — dash.cloudflare.com → My Profile → API Tokens → Create Token → "Edit Cloudflare Workers"
   template, and add *Account · D1 · Edit* and *Account · Workers KV Storage · Edit*. Copy your **Account ID** from the
   Workers overview page.
2. **GitHub token for on-demand runs** — github.com/settings/personal-access-tokens → fine-grained → only this repository
   → Permissions: *Actions: Read and write*. (The Worker uses it only to start the `cloudflare` workflow.)
3. **Repository secrets** — repo → Settings → Secrets and variables → Actions → New repository secret:
   `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `APP_PASSWORD` (your login password), `SESSION_SECRET` (any long
   random string), `GH_DISPATCH_TOKEN` (step 2), and the data keys you had on Render: `MARKETDATA_TOKEN`,
   `ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY`, `ALPHAVANTAGE_API_KEY`, `TRADIER_TOKEN`, `EULERPOOL_API_KEY`,
   `FINNHUB_API_KEY` (any you have). Optional variable `OSIT_WATCHLIST` (comma-separated tickers; default = your 15).
4. **First run** — repo → Actions → *cloudflare* → Run workflow (mode `snapshot`). The first run also trains (~20 min).
   The site is then at `https://osit-terminal.<your-subdomain>.workers.dev`.

The API stays closed (HTTP 503) until `APP_PASSWORD` is set — it is never left open.

## Limits to know

* GitHub Actions on a private repo: 2,000 free minutes/month. Hourly snapshots + daily training ≈ 1,000–1,300 min;
  each on-demand run ≈ 2 min. Shrink `OSIT_WATCHLIST` or the schedule if you approach the limit.
* Hourly snapshots: prices on the dashboard are as of the last run (each response carries `_snapshot_at`); on-demand
  runs are fresh. Decide only on live quotes.
* Binance blocks US servers (GitHub runners are in the US); Hyperliquid is the primary hedge venue and is unaffected.
* Analysis only — nothing here places or connects real orders.

## Local test

    cd backend && OSIT_WATCHLIST=HOOD python -m app.cfjob snapshot --state ../state --out ../dist
    cp -r ../frontend/. ../dist/ && cd ../cloudflare && npx wrangler@4 d1 execute osit-terminal --local --file schema.sql
    printf 'APP_PASSWORD=test\nSESSION_SECRET=x\n' > .dev.vars && npx wrangler@4 dev

## Troubleshooting

* **"GitHub refused to start the on-demand job (HTTP 403)"** for a ticker outside the watchlist (e.g. MU): the
  `GH_DISPATCH_TOKEN` secret is set but lacks permission. Make a new fine-grained token (only this repository,
  *Actions: Read and write*), replace the repository secret, then run the *cloudflare* workflow once (mode `snapshot`)
  so the new token reaches the Worker. HTTP 401 = the token expired. Watchlist tickers keep working meanwhile.
* **"Eulerpool month quota used up … resets 01 Jan"**: the free Eulerpool plan allows about 1,000 calls a month. Its data is
  an end-of-day snapshot, so each ticker's chain is fetched once per trading day (after 17:00 ET) and reused from the
  Actions cache until then; once the quota is gone, runs stop calling it until the reset. For live or unlimited chains add
  `MARKETDATA_TOKEN` (paid Trader plan = real-time), a premium `ALPHAVANTAGE_API_KEY`, or `TRADIER_TOKEN`.
