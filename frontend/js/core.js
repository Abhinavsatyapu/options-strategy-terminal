/* Shared state, API client and formatting helpers. */
const OSIT = window.OSIT = {
  state: {
    symbol: localStorage.getItem("osit.symbol") || "",
    expiry: localStorage.getItem("osit.expiry") || "",
    expirations: [], expMeta: null, report: null, chain: null, analysis: null,
    refreshSec: Number(localStorage.getItem("osit.refresh") || 15),
    opts: JSON.parse(localStorage.getItem("osit.opts") || '{"capital":null,"direction":"auto"}'),
  },
  timers: [],
};

function apiBase() { return (localStorage.getItem("osit.api") || window.OSIT_API || "").replace(/\/$/, ""); }

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json" };
  const tok = localStorage.getItem("osit.token");
  if (tok) headers["x-app-token"] = tok;
  let r;
  try {
    const { _tries, ...fo } = opts;
    r = await fetch(apiBase() + path, { ...fo, headers: { ...headers, ...(opts.headers || {}) },
      body: opts.body && typeof opts.body !== "string" ? JSON.stringify(opts.body) : opts.body });
  } catch (e) {
    throw new Error("Cannot reach the backend at " + (apiBase() || location.origin) + ". Check Settings → API address.");
  }
  let j = null;
  try { j = await r.json(); } catch { /* non-json */ }
  if (r.status === 202 && j && j.pending) {  // Cloudflare: result is being computed by the background job
    const n = (opts._tries || 0) + 1;
    if (n > 16) throw new Error("Still computing after ~6 minutes. Try again shortly.");
    if (typeof toast === "function") toast(j.message || "Computing…", (j.retry_after || 20) * 1000);
    if (typeof setStatus === "function") setStatus("delayed", esc(j.message || "Computing…"));
    await new Promise(res => setTimeout(res, (j.retry_after || 20) * 1000));
    return api(path, { ...opts, _tries: n });
  }
  if (r.status === 401) { OSIT.needLogin = true; throw new Error("Log in on the Settings page to use the terminal."); }
  if (!r.ok) throw new Error((j && (j.error || j.detail)) || `Request failed (${r.status})`);
  // Cloudflare: a failed background computation is stored as {error, status} and served with HTTP 200
  if (j && typeof j === "object" && j.error && Number(j.status) >= 400) throw new Error(j.error);
  return j;
}

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const isNum = v => typeof v === "number" && isFinite(v);
const fmt = (v, d = 2) => isNum(v) ? v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }) : "—";
const money = (v, d = 0) => { if (!isNum(v)) return "—"; const r = +v.toFixed(d); return (r < 0 ? "−$" : "$") + Math.abs(r).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }); };
const signed = (v, d = 0) => { if (!isNum(v)) return "—"; const r = +v.toFixed(d); return `<span class="${r > 0 ? "pos" : r < 0 ? "neg" : ""}">${money(v, d)}</span>`; };
const pct = (v, d = 1) => isNum(v) ? (v * 100).toFixed(d) + "%" : "—";
const qtyS = v => isNum(v) ? (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toLocaleString("en-US", { maximumFractionDigits: 4 }) : "—";
const time = iso => { if (!iso) return "—"; const d = new Date(iso); return isNaN(d) ? esc(iso) : d.toLocaleString(); };
const legName = l => `${l.qty > 0 ? "Buy" : "Sell"} ${Math.abs(l.contracts ?? l.qty / 100)} × ${l.strike} ${l.kind === "C" ? "call" : "put"}`;

function tagFor(status) {
  if (!status) return "";
  if (status.startsWith("CONFIRMED")) return `<span class="tag conf" title="Reproduced from the PDF's own numbers">PDF confirmed</span>`;
  if (status.startsWith("INFERRED")) return `<span class="tag inf" title="Consistent with the PDF but not provable from it">Inferred</span>`;
  return `<span class="tag">${esc(status)}</span>`;
}
function feedTag(realtime, delay, provider) {
  if (realtime) return `<span class="tag live">Live</span>`;
  if (!delay && /end-of-day|end of day|eulerpool/i.test(provider || "")) return `<span class="tag delay">End of day</span>`;
  return `<span class="tag delay">Delayed${delay ? " " + delay + " min" : ""}</span>`;
}

function toast(msg, ms = 4000) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), ms);
}

function setStatus(kind, text) {
  const el = document.getElementById("dataStatus");
  el.innerHTML = `<span class="dot ${kind}"></span><span>${text}</span>`;
}

function errorBox(e, hint) {
  return `<div class="err-box"><strong>${esc(e.message || e)}</strong>${hint ? `<p class="mut">${hint}</p>` : ""}</div>`;
}

function needSelection() {
  return `<div class="empty"><strong>Pick a ticker and an expiry above, then choose Analyse &amp; generate strategy.</strong>
  <p>The engine fetches the live chain, applies the rules reconstructed from your PDF and builds the four legs and the futures hedge.</p></div>`;
}

function every(fn, sec) {
  const h = setInterval(() => { if (!document.hidden) fn(); }, Math.max(5, sec) * 1000);
  OSIT.timers.push(h);
}
function clearTimers() { OSIT.timers.forEach(clearInterval); OSIT.timers = []; }

function table(cols, rows, cls = "", rowCls = null) {
  return `<div class="tablewrap"><table class="${cls}"><thead><tr>${cols.map(c => `<th class="${c.left ? "left" : ""}">${c.h}</th>`).join("")}</tr></thead>
  <tbody>${rows.map(r => `<tr class="${rowCls ? rowCls(r) : ""}">${cols.map(c => `<td class="${c.left ? "left" : ""}">${c.f ? c.f(r) : esc(r[c.k])}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function saveOpts() { localStorage.setItem("osit.opts", JSON.stringify(OSIT.state.opts)); }
