"""Compute jobs for the Cloudflare (free plan) deployment. Run by GitHub Actions; the Worker only serves results.

    python -m app.cfjob state     --state DIR                  # daily: strategy backtest + adoption (+ ML via train_ml)
    python -m app.cfjob snapshot  --state DIR --out DIR        # hourly: every dashboard response for the watchlist
    python -m app.cfjob ondemand  --state DIR --job JSON       # one request the Worker queued -> Workers KV

Every response is produced by the unchanged FastAPI app (in-process ASGI client), so the Cloudflare site shows exactly
what the Python API would. Nothing here places orders; no sample prices are ever substituted.
"""
from __future__ import annotations
import argparse
import asyncio
import json
import os
import pickle
import sys
import time
from pathlib import Path
from urllib.parse import quote

import httpx

WATCHLIST_DEFAULT = ("SNDK", "HOOD", "NBIS", "CRCL", "PLTR", "BE", "MSTR", "AMD", "INTC", "CRWV", "AAPL", "NVDA", "TSLA", "META", "COIN")
GLOBAL_GETS = ("/api/health", "/api/status", "/api/symbols/count", "/api/pdf/records", "/api/pdf/validation", "/api/pdf/rulebook",
               "/api/pdf/summary", "/api/ml/report", "/api/ml/v2", "/api/backtest/adoption", "/api/backtest/model")
KV_TTL = 1800  # on-demand results expire after 30 min, then the Worker recomputes


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def watchlist():
    w = os.environ.get("OSIT_WATCHLIST")
    return tuple(x.strip().upper() for x in w.split(",") if x.strip()) if w else WATCHLIST_DEFAULT


def recent_tickers(days=7, limit=20):
    """Tickers the user opened on demand in the last `days` (D1 jobs table), so the hourly snapshot refreshes and saves
    their chains during US hours and they keep working off-hours. Best effort: [] if D1 is unreachable."""
    try:
        since = int((time.time() - days * 86400) * 1000)
        rows = d1("SELECT key, body FROM jobs WHERE created_at > ? ORDER BY created_at DESC LIMIT 500", [since])
    except Exception as e:  # noqa: BLE001
        log("recent tickers unavailable", e)
        return []
    out = []
    for r in rows:
        sym = None
        k = str(r.get("key") or "")
        if k.startswith("t:"):
            sym = k.split(":")[1]
        else:
            try:
                b = json.loads(r.get("body") or "{}")
                sym = ((b.get("body") or {}).get("symbol")) if isinstance(b.get("body"), dict) else None
            except Exception:  # noqa: BLE001
                pass
        sym = (sym or "").upper()
        if sym and len(sym) <= 10 and sym.replace(".", "").replace("-", "").isalnum() and sym not in out:
            out.append(sym)
    return out[:limit]


def file_for(method, path):
    """Static snapshot file for a GET path (must match worker.js snapPath)."""
    p = path.split("?")[0].strip("/")
    return f"snap/{method.lower()}/{p}.json"


def gen_file(sym, exp):
    return f"snap/gen/{sym}/{exp}.json"


# ---------------------------------------------------------------- app + state
def _app():
    os.environ.setdefault("DATABASE_URL", "sqlite:///./osit-job.db")
    from . import main, db
    db.init()
    return main


def save_state(main, state_dir):
    from . import synth_backtest as SB, service
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    with open(Path(state_dir) / "strategy.pkl", "wb") as f:
        pickle.dump({"LAST": dict(SB.LAST), "ADOPTED": dict(service.ADOPTED), "MODEL_BT": dict(main.MODEL_BT),
                     "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, f)


def load_state(main, state_dir):
    from . import synth_backtest as SB, service, train_ml
    p = Path(state_dir)
    if (p / "strategy.pkl").exists():
        s = pickle.load(open(p / "strategy.pkl", "rb"))
        SB.LAST.clear(); SB.LAST.update(s["LAST"])
        service.ADOPTED.clear(); service.ADOPTED.update(s["ADOPTED"])
        main.MODEL_BT.clear(); main.MODEL_BT.update(s["MODEL_BT"])
        log("strategy state from", s.get("at"))
    if (p / "ml" / "models.pkl").exists():
        train_ml.load(p / "ml")
        log("ML models loaded")


async def build_state(state_dir):
    """Same steps as the API's boot task: 52-week backtest (current + old rule, same data), PDF replay, adoption."""
    main = _app()
    from . import synth_backtest as SB, service, pdf_profile
    cache = {}
    r = await main.run_model_backtest(mode="bull", cache=cache)
    trades_pdf, summ = r["trades"], r["summary"]
    try:
        await main.run_model_backtest(mode="bull", dist="sigma", cache=cache)
    except Exception as e:  # noqa: BLE001
        log("old-rule backtest failed", e)
    try:
        SB.LAST["pdf_replay"] = SB.replay_pdf(pdf_profile.RECS, {k: v[0] for k, v in cache.items()}, {k: v[1] for k, v in cache.items()})
    except Exception as e:  # noqa: BLE001
        log("pdf replay failed", e)
    service.adopt_from(SB.LAST["summary"]["configs"])
    main.MODEL_BT.update(trades=trades_pdf, summary=SB.LAST["summary"], adopted=service.ADOPTED)
    save_state(main, state_dir)
    log("state saved; adopted", service.ADOPTED.get("key"))


# ---------------------------------------------------------------- requests through the real API
async def _client(main):
    from .main import _token
    from .config import settings
    h = {"x-app-token": _token()} if settings.app_password else {}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app, raise_app_exceptions=False), base_url="http://osit", headers=h, timeout=300)


async def _call(c, method, path, body=None):
    try:
        r = await c.request(method, path, json=body)
    except Exception as e:  # noqa: BLE001  (one failing route must not stop the snapshot)
        return 500, {"error": f"{type(e).__name__}: {str(e)[:200]}"}
    try:
        j = r.json()
    except Exception:  # noqa: BLE001
        j = {"error": r.text[:300]}
    return r.status_code, j


def _write(out, rel, status, j, at):
    f = Path(out) / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    body = j if status == 200 else {"error": (j or {}).get("error") or (j or {}).get("detail") or f"HTTP {status}", "status": status}
    if isinstance(body, dict):
        body.setdefault("_snapshot_at", at)
    f.write_text(json.dumps(body, default=str, separators=(",", ":")))


async def log_providers(c):
    """One line per options provider (state + message) so failures are readable in the GitHub Actions log. No secrets."""
    try:
        st, j = await _call(c, "GET", "/api/status")
        prov = (j or {}).get("providers") or {}
        for ds, ps in (prov.items() if isinstance(prov, dict) else []):
            for name, v in (ps.items() if isinstance(ps, dict) else []):
                v = v if isinstance(v, dict) else {}
                log("PROVIDER", ds, name, "|", "ok" if v.get("ok") else "FAIL", "|", str(v.get("message") or "")[:300])
    except Exception as e:  # noqa: BLE001
        log("provider status unavailable", e)


async def ticker_bundle(c, sym, exp=None):
    """expirations, chain, analysis, hedges and the default strategy for one ticker -> {relative file: (status, json)}"""
    out = {}
    st, ex = await _call(c, "GET", f"/api/expirations/{sym}")
    out[file_for("GET", f"/api/expirations/{sym}")] = (st, ex)
    if st != 200:
        log("expirations", sym, st, str((ex or {}).get("error") or (ex or {}).get("detail") or "")[:400])
        await log_providers(c)
        return out
    exps = [exp] if exp else []
    if ex.get("default") and ex["default"] not in exps:
        exps.append(ex["default"])
    out[f"snap/default/{sym}.json"] = (200, {"symbol": sym, "expiry": ex.get("default")})
    st, hd = await _call(c, "GET", f"/api/hedges/{sym}")
    out[file_for("GET", f"/api/hedges/{sym}")] = (st, hd)
    for e in exps:
        for path in (f"/api/chain/{sym}/{e}", f"/api/analysis/{sym}/{e}"):
            out[file_for("GET", path)] = await _call(c, "GET", path)
        out[gen_file(sym, e)] = await _call(c, "POST", "/api/strategy/generate", {"symbol": sym, "expiry": e})
    return out


async def snapshot(state_dir, out):
    t0 = time.time()
    main = _app()
    load_state(main, state_dir)
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    Path(out).mkdir(parents=True, exist_ok=True)
    async with await _client(main) as c:
        syms = watchlist()
        extra = [t for t in recent_tickers() if t not in syms]
        if extra:
            log("also refreshing recently opened tickers:", ", ".join(extra))
        sem = asyncio.Semaphore(3)

        async def one(s):
            async with sem:
                try:
                    return await asyncio.wait_for(ticker_bundle(c, s), 240)
                except Exception as e:  # noqa: BLE001
                    log("bundle", s, e)
                    return {}
        for b in await asyncio.gather(*[one(s) for s in tuple(syms) + tuple(extra)]):
            for rel, (st, j) in b.items():
                _write(out, rel, st, j, at)
        for path in GLOBAL_GETS:  # after the bundles so status shows the providers just used
            st, j = await _call(c, "GET", path)
            _write(out, file_for("GET", path), st, j, at)
        for kind, path in (("scan", "/api/scanner"), ("strat", "/api/scanner/strategies")):  # one row per ticker
            rows = []
            for i in range(0, len(syms), 25):
                st, j = await _call(c, "POST", path, {"symbols": list(syms[i:i + 25])})
                rows += (j or {}).get("rows") or []
            for row in rows:
                _write(out, f"snap/{kind}/{row['symbol']}.json", 200, row, at)
        try:  # symbol directory for search (Worker filters it; small CPU)
            from .providers import universe
            u = await universe.all_symbols()
            shards = {}
            for s in u["symbols"]:  # one small file per first character, so the Worker parses little per search
                shards.setdefault(s["symbol"][0].upper(), []).append([s["symbol"], s["name"][:60], 1 if s.get("etf") else 0, s.get("exchange", "")])
            for k, v in shards.items():
                f = Path(out) / "snap" / "symbols" / f"{quote(k, safe='')}.json"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(v, separators=(",", ":")))
            _write(out, file_for("GET", "/api/symbols/count"), 200, {"source": u["source"], "count": len(u["symbols"])}, at)
        except Exception as e:  # noqa: BLE001
            log("symbols", e)
        await marks(c, out, at)
        await log_providers(c)
    (Path(out) / "snap" / "meta.json").write_text(json.dumps({"at": at, "watchlist": syms, "secs": round(time.time() - t0)}))
    log(f"snapshot done in {time.time() - t0:.0f}s")


# ---------------------------------------------------------------- Cloudflare REST (KV results, D1 monitor rows)
def _cf(method, url, **kw):
    acc, tok = os.environ["CLOUDFLARE_ACCOUNT_ID"], os.environ["CLOUDFLARE_API_TOKEN"]
    r = httpx.request(method, f"https://api.cloudflare.com/client/v4/accounts/{acc}/{url}",
                      headers={"Authorization": f"Bearer {tok}"}, timeout=60, **kw)
    r.raise_for_status()
    return r


def d1(sql, params=None):
    r = _cf("POST", f"d1/database/{os.environ['OSIT_D1_ID']}/query", json={"sql": sql, "params": params or []})
    return r.json()["result"][0]["results"]


def kv_put(key, value, ttl=KV_TTL):
    _cf("PUT", f"storage/kv/namespaces/{os.environ['OSIT_KV_ID']}/values/{quote(key, safe='')}",
        params={"expiration_ttl": ttl}, content=json.dumps(value, default=str, separators=(",", ":")).encode())


def sync_monitors():
    """Copy the monitored strategies from D1 into the job's local DB (same ids) so the API's mark route can price them."""
    if not os.environ.get("OSIT_D1_ID"):
        return []
    try:
        rows = d1("SELECT * FROM strategies WHERE status = 'OPEN'")
    except Exception as e:  # noqa: BLE001
        log("d1 read", e)
        return []
    from . import db
    from sqlalchemy import insert, delete
    from datetime import datetime
    with db.engine.begin() as cx:
        cx.execute(delete(db.strategies))
        for r in rows:
            cx.execute(insert(db.strategies).values(
                id=r["id"], created_at=datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")) if r.get("created_at") else None,
                symbol=r["symbol"], expiry=r["expiry"], label=r.get("label"), status=r.get("status"),
                **{k: json.loads(r[k]) if r.get(k) else None for k in ("legs", "futures", "params", "snapshot")}))
    return rows


async def marks(c, out, at):
    """Mark-to-market of every OPEN monitored strategy."""
    for r in sync_monitors():
        st, j = await _call(c, "GET", f"/api/monitor/{r['id']}/mark")
        _write(out, f"snap/mark/{r['id']}.json", st, j, at)


async def ondemand(state_dir, job):
    """job = {"key": KV key, "kind": "ticker"|"request", "symbol", "expiry", "method", "path", "body"}"""
    main = _app()
    load_state(main, state_dir)
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    async with await _client(main) as c:
        if job.get("kind") == "ticker":
            b = await ticker_bundle(c, job["symbol"].upper(), job.get("expiry"))
            for rel, (st, j) in b.items():
                body = j if st == 200 else {"error": (j or {}).get("error") or (j or {}).get("detail") or f"HTTP {st}", "status": st}
                if isinstance(body, dict):
                    body["_snapshot_at"] = at
                kv_put("r:" + rel, body, ttl=120 if st != 200 else KV_TTL)  # errors expire fast, so a retry recomputes
            log("ticker bundle", job["symbol"], len(b), "results")
        else:
            if job["path"].startswith("/api/monitor/"):
                sync_monitors()
            st, j = await _call(c, job["method"], job["path"], job.get("body"))
            body = j if st == 200 else {"error": (j or {}).get("error") or (j or {}).get("detail") or f"HTTP {st}", "status": st}
            if isinstance(body, dict):
                body["_snapshot_at"] = at
            kv_put(job["key"], body, ttl=120 if st != 200 else KV_TTL)
            log("request", job["path"], st)
    if job.get("job_key"):
        d1("UPDATE jobs SET status = 'done' WHERE key = ?", [job["job_key"]])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["state", "snapshot", "ondemand"])
    ap.add_argument("--state", default="state")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--job", default="{}")
    a = ap.parse_args()
    if a.cmd == "state":
        asyncio.run(build_state(a.state))
    elif a.cmd == "snapshot":
        asyncio.run(snapshot(a.state, a.out))
    else:
        asyncio.run(ondemand(a.state, json.loads(a.job)))
