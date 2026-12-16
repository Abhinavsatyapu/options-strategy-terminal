// Options Strategy Intelligence Terminal — Cloudflare Worker (free plan).
// Serves the dashboard + /api/*. Heavy work (option chains, the strategy engine, ML) runs in GitHub Actions with the
// unchanged Python app; results arrive as static snapshot files (hourly) or Workers KV entries (on demand).
// The Worker never parses large JSON, so it stays inside the free plan's CPU limit. Analysis only: no orders.

const JSON_H = { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" };
const json = (o, status = 200, extra = {}) => new Response(JSON.stringify(o), { status, headers: { ...JSON_H, ...extra } });
const enc = new TextEncoder();

async function hmacHex(key, msg) {
  const k = await crypto.subtle.importKey("raw", enc.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", k, enc.encode(msg)));
  return [...sig].map(b => b.toString(16).padStart(2, "0")).join("");
}
async function sha256Hex(s) {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(s)));
  return [...d].map(b => b.toString(16).padStart(2, "0")).join("");
}
function safeEqual(a, b) {
  const x = enc.encode(String(a)), y = enc.encode(String(b));
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] || 0) ^ (y[i] || 0);
  return diff === 0;
}
// Same token as the Python API: HMAC-SHA256(key=SESSION_SECRET, msg=APP_PASSWORD), hex.
const token = env => hmacHex(env.SESSION_SECRET || "change-me", env.APP_PASSWORD);

const SYM = /^[A-Z0-9.\-^]{1,12}$/, DATE = /^\d{4}-\d{2}-\d{2}$/;
const snapPath = (method, path) => `snap/${method.toLowerCase()}/${path.replace(/^\/+|\/+$/g, "")}.json`;

async function fromStore(env, rel) {
  const kv = await env.KV.get("r:" + rel, { type: "stream" });  // fresher on-demand result first
  if (kv) return new Response(kv, { headers: { ...JSON_H, "x-osit-source": "on-demand" } });
  const a = await env.ASSETS.fetch(new Request("https://assets.local/" + rel));
  if (a.ok) return new Response(a.body, { headers: { ...JSON_H, "x-osit-source": "snapshot" } });
  return null;
}

// Queue a compute run in GitHub Actions (deduplicated for 10 minutes per key) and tell the page to retry.
async function queue(env, key, job, what) {
  const now = Date.now();
  const row = await env.DB.prepare("SELECT status, created_at, error FROM jobs WHERE key = ?").bind(key).first();
  if (row && row.status === "pending" && now - row.created_at < 10 * 60 * 1000)
    return json({ pending: true, retry_after: 20, message: `Computing ${what} — usually 1–2 minutes.` }, 202);
  if (row && row.status === "failed") {  // report once; the next request retries
    await env.DB.prepare("DELETE FROM jobs WHERE key = ?").bind(key).run();
    return json({ error: `Compute job failed: ${row.error || "see GitHub Actions"}. Try again to retry.` }, 502);
  }
  if (!env.GH_DISPATCH_TOKEN) return json({ error: `${what} is not in the latest snapshot and on-demand compute is not configured (GH_DISPATCH_TOKEN).` }, 503);
  const r = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW}/dispatches`, {
    method: "POST",
    headers: { authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`, accept: "application/vnd.github+json", "user-agent": "osit-worker",
               "x-github-api-version": "2022-11-28" },
    body: JSON.stringify({ ref: env.GITHUB_REF || "main", inputs: { mode: "ondemand", job: JSON.stringify({ ...job, job_key: key }) } }),
  });
  if (!r.ok) {
    let msg = ""; try { msg = String((await r.json()).message || "").slice(0, 200); } catch (_) {}
    console.log(`DISPATCH_FAILED ${r.status} ${msg}`);
    const tokenProblem = r.status === 401 || r.status === 403 || r.status === 404;
    return json({ error: tokenProblem
      ? `${what} is not in the latest snapshot, and GitHub refused to start the on-demand job (HTTP ${r.status}${msg ? ": " + msg : ""}). ` +
        `The GH_DISPATCH_TOKEN secret needs "Actions: Read and write" on ${env.GITHUB_REPO}${r.status === 401 ? " and may have expired" : ""} — ` +
        `create a new token, update the repository secret, then run the cloudflare workflow once to push it to the site.`
      : `Could not start the compute job (GitHub ${r.status}${msg ? ": " + msg : ""}). Try again in a minute.`,
      kind: tokenProblem ? "dispatch_token" : "dispatch" }, 502);
  }
  await env.DB.prepare("INSERT OR REPLACE INTO jobs (key, kind, body, status, created_at) VALUES (?, ?, ?, 'pending', ?)")
    .bind(key, job.kind, JSON.stringify(job).slice(0, 4000), now).run();
  return json({ pending: true, retry_after: 25, message: `Computing ${what} — usually 1–2 minutes.` }, 202);
}

// GET routes served from snapshots; ticker-scoped misses queue that ticker's bundle.
async function serveGet(env, path) {
  const res = await fromStore(env, snapPath("GET", path));
  if (res) return res;
  const m = path.match(/^\/api\/(expirations|hedges|chain|analysis)\/([^/]+)(?:\/([^/]+))?$/);
  if (m) {
    const sym = decodeURIComponent(m[2]).toUpperCase(), exp = m[3] && decodeURIComponent(m[3]);
    if (!SYM.test(sym) || (exp && !DATE.test(exp))) return json({ error: "bad symbol or expiry" }, 400);
    return queue(env, `t:${sym}:${exp || ""}`, { kind: "ticker", symbol: sym, expiry: exp || null }, `${sym} market data`);
  }
  return json({ error: "Not computed yet — the next scheduled snapshot will include it (hourly in US market hours)." }, 404);
}

async function requestJob(env, method, path, body, what) {
  const key = "q:" + (await sha256Hex(method + " " + path + " " + JSON.stringify(body || null)));
  const kv = await env.KV.get(key, { type: "stream" });
  if (kv) return new Response(kv, { headers: { ...JSON_H, "x-osit-source": "on-demand" } });
  return queue(env, key, { kind: "request", key, method, path, body }, what);
}

// Default request = the dashboard's default options (no custom capital/direction/etc.).
function isDefault(body) {
  return Object.entries(body).every(([k, v]) => ["symbol", "expiry"].includes(k) || v === null || v === "" || v === "auto" ||
    (typeof v === "object" && v !== null && !Object.keys(v).length));
}

async function scanner(env, kind, path, body) {
  const syms = [...new Set((body.symbols || []).map(s => String(s).trim().toUpperCase()).filter(Boolean))].slice(0, 25);
  if (!syms.every(s => SYM.test(s))) return json({ error: "bad symbol" }, 400);
  const rows = [];
  let missing = false, at = null;
  for (const s of syms) {
    const r = await fromStore(env, `snap/${kind}/${s}.json`);
    if (!r) { missing = true; break; }
    const row = await r.json();  // one small row per ticker
    at = at || row._snapshot_at;
    rows.push(row);
  }
  if (!missing) return json({ rows, at });
  return requestJob(env, "POST", path, { symbols: syms }, `the scanner for ${syms.length} tickers`);
}

async function symbolSearch(env, q) {
  q = (q || "").trim().toUpperCase();
  if (!q) return json({ results: [] });
  const a = await env.ASSETS.fetch(new Request("https://assets.local/snap/symbols/" + encodeURIComponent(q[0]) + ".json"));
  if (!a.ok) return json({ results: [] });
  const list = await a.json();  // one first-letter shard
  const row = s => ({ symbol: s[0], name: s[1], etf: !!s[2], exchange: s[3] });
  const exact = list.filter(s => s[0] === q), pre = list.filter(s => s[0].startsWith(q) && s[0] !== q).sort((x, y) => x[0].length - y[0].length);
  const name = list.filter(s => s[1].toUpperCase().includes(q) && !s[0].startsWith(q));
  return json({ results: [...exact, ...pre, ...name].slice(0, 25).map(row) });
}

// ---------------- D1: monitor + journal (same fields as the Python API) ----------------
const JCOLS = ["date", "symbol", "expiry", "investment", "legs", "futures_qty", "futures_entry", "futures_exit", "booked_pnl", "mm_pnl",
               "end_date", "status", "direction", "notes", "strategy_id"];
const parse = (r, ks) => { for (const k of ks) if (typeof r[k] === "string") { try { r[k] = JSON.parse(r[k]); } catch { /* keep */ } } return r; };
const enc1 = v => (v !== null && typeof v === "object") ? JSON.stringify(v) : (v ?? null);

async function monitor(env, req, parts) {
  const id = parts[0] ? Number(parts[0]) : null;
  if (parts[1] === "mark") {
    if (!Number.isInteger(id)) return json({ error: "bad id" }, 400);
    const r = await fromStore(env, `snap/mark/${id}.json`);
    if (r) return r;
    return requestJob(env, "GET", `/api/monitor/${id}/mark`, null, "the live mark");
  }
  if (req.method === "GET") {
    const { results } = await env.DB.prepare("SELECT * FROM strategies ORDER BY id DESC").all();
    return json({ strategies: results.map(r => parse(r, ["legs", "futures", "params", "snapshot"])) });
  }
  if (req.method === "DELETE" && Number.isInteger(id)) {
    await env.DB.prepare("DELETE FROM strategies WHERE id = ?").bind(id).run();
    return json({ ok: true });
  }
  const b = await req.json().catch(() => ({}));
  if (req.method === "POST") {
    if (!SYM.test(String(b.symbol || "").toUpperCase()) || !DATE.test(b.expiry || "")) return json({ error: "bad symbol or expiry" }, 400);
    const r = await env.DB.prepare("INSERT INTO strategies (created_at, symbol, expiry, label, status, legs, futures, params, snapshot) VALUES (?, ?, ?, ?, 'OPEN', ?, ?, ?, ?)")
      .bind(new Date().toISOString(), b.symbol.toUpperCase(), b.expiry, b.label || "", enc1(b.legs), enc1(b.futures), enc1(b.params), enc1(b.snapshot)).run();
    return json({ id: r.meta.last_row_id });
  }
  if (req.method === "PUT" && Number.isInteger(id)) {
    const ks = ["legs", "futures", "label", "status"].filter(k => k in b);
    if (ks.length) await env.DB.prepare(`UPDATE strategies SET ${ks.map(k => k + " = ?").join(", ")} WHERE id = ?`).bind(...ks.map(k => enc1(b[k])), id).run();
    return json({ ok: true });
  }
  return json({ error: "method not allowed" }, 405);
}

async function journal(env, req, parts) {
  if (req.method === "DELETE") {
    await env.DB.prepare("DELETE FROM journal WHERE id = ?").bind(Number(parts[0])).run();
    return json({ ok: true });
  }
  if (req.method === "GET") {
    const { results } = await env.DB.prepare("SELECT * FROM journal ORDER BY id DESC").all();
    return json({ entries: results.map(r => {
      parse(r, ["legs"]);
      r.total_pnl = (r.booked_pnl || 0) + (r.mm_pnl || 0);
      if (r.end_date && r.date && r.investment) {
        const days = Math.round((Date.parse(r.end_date) - Date.parse(r.date)) / 86400000);
        r.apy = r.total_pnl / r.investment * 365 / Math.max(days, 1) * 100;
      }
      return r;
    }) });
  }
  const b = await req.json();
  const ks = JCOLS.filter(k => k in b);
  if (b.id) {
    if (ks.length) await env.DB.prepare(`UPDATE journal SET ${ks.map(k => k + " = ?").join(", ")} WHERE id = ?`).bind(...ks.map(k => enc1(b[k])), Number(b.id)).run();
    return json({ id: Number(b.id) });
  }
  const r = await env.DB.prepare(`INSERT INTO journal (created_at${ks.map(k => ", " + k).join("")}) VALUES (?${ks.map(() => ", ?").join("")})`)
    .bind(new Date().toISOString(), ...ks.map(k => enc1(b[k]))).run();
  return json({ id: r.meta.last_row_id });
}

async function api(req, env, url) {
  const path = url.pathname;
  if (path === "/api/health") {
    const meta = await env.ASSETS.fetch(new Request("https://assets.local/snap/meta.json"));
    return json({ ok: true, time: new Date().toISOString(), auth_required: true, hosting: "cloudflare-workers",
                  snapshot: meta.ok ? await meta.json() : null });
  }
  if (!env.APP_PASSWORD) return json({ error: "APP_PASSWORD is not set on the Worker; the API stays closed until it is." }, 503);
  if (path === "/api/auth/login" && req.method === "POST") {
    const b = await req.json().catch(() => ({}));
    if (!safeEqual(b.password || "", env.APP_PASSWORD)) return json({ detail: "Wrong password" }, 401);
    return json({ token: await token(env), auth: true });
  }
  if (!safeEqual(req.headers.get("x-app-token") || "", await token(env))) return json({ detail: "Login required" }, 401);

  const parts = path.split("/").slice(2);  // after /api
  if (parts[0] === "monitor") return monitor(env, req, parts.slice(1));
  if (parts[0] === "journal") return journal(env, req, parts.slice(1));
  if (path === "/api/symbols/search") return symbolSearch(env, url.searchParams.get("q"));
  if (req.method === "GET") {
    if (path === "/api/backtest/model" && url.search) return requestJob(env, "GET", path + url.search, null, "the model backtest");
    return serveGet(env, path);
  }
  if (req.method !== "POST") return json({ error: "method not allowed" }, 405);
  const body = await req.json().catch(() => ({}));
  if (path === "/api/strategy/generate") {
    const sym = String(body.symbol || "").toUpperCase(), exp = String(body.expiry || "");
    if (!SYM.test(sym) || !DATE.test(exp)) return json({ error: "bad symbol or expiry" }, 400);
    if (isDefault(body)) {
      const r = await fromStore(env, `snap/gen/${sym}/${exp}.json`);
      if (r) return r;
      return queue(env, `t:${sym}:${exp}`, { kind: "ticker", symbol: sym, expiry: exp }, `the ${sym} strategy`);
    }
    return requestJob(env, "POST", path, body, `the ${sym} strategy with your settings`);
  }
  if (path === "/api/scanner") return scanner(env, "scan", path, body);
  if (path === "/api/scanner/strategies") return scanner(env, "strat", path, body);
  if (path === "/api/strategy/evaluate") return requestJob(env, "POST", path, body, "your custom legs");
  if (path === "/api/backtest") return requestJob(env, "POST", path, body, "the backtest");
  return json({ error: "not found" }, 404);
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname.startsWith("/snap/")) return new Response("Not found", { status: 404 });  // only via the authenticated API
    if (url.pathname.startsWith("/api/")) {
      try { return await api(req, env, url); }
      catch (e) { return json({ error: "Worker error: " + (e && e.message || e) }, 500); }
    }
    return env.ASSETS.fetch(req);
  },
  // Cloudflare cron (wrangler.jsonc) starts the GitHub job on time: GitHub's own schedule fires late or not at all.
  // 14:17-20:17 UTC Mon-Fri = hourly snapshot in the US session; 21:17 UTC = after the close: retrain + model adoption.
  async scheduled(event, env, ctx) {
    const hour = new Date(event.scheduledTime).getUTCHours();
    const mode = hour === 21 ? "train" : "snapshot";
    if (!env.GH_DISPATCH_TOKEN) { console.log("CRON_SKIPPED no GH_DISPATCH_TOKEN"); return; }
    let r;
    try { r = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW}/dispatches`, {
      method: "POST",
      headers: { authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`, accept: "application/vnd.github+json", "user-agent": "osit-worker",
                 "x-github-api-version": "2022-11-28" },
      body: JSON.stringify({ ref: env.GITHUB_REF || "main", inputs: { mode, job: "{}" } }),
    }); } catch (e) { console.log(`CRON_DISPATCH ${mode} network error ${e && e.message || e}`); return; }
    console.log(`CRON_DISPATCH ${mode} ${r.status}${r.ok ? "" : " " + (await r.text()).slice(0, 200)}`);
  },
};
