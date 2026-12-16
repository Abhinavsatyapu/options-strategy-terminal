/* Router, command bar, ticker search and strategy generation. */
const ORDER = ["overview", "rules", "scanner", "strategy", "builder", "hedge", "chain", "greeks", "expiry", "simulator", "compare", "history", "monitor", "journal", "settings"];
const GROUP_ORDER = ["Analyse", "Build", "Track", "System"];
// spec numbering kept in the order shown in the rail
OSIT.pages.builder.group = OSIT.pages.hedge.group = OSIT.pages.simulator.group = OSIT.pages.compare.group = "Build";
OSIT.pages.chain.group = OSIT.pages.greeks.group = OSIT.pages.expiry.group = "Analyse";

function buildNav() {
  const nav = document.getElementById("nav");
  nav.innerHTML = GROUP_ORDER.map(g => `<h2>${g}</h2>` + ORDER.filter(id => OSIT.pages[id].group === g)
    .map(id => `<a href="#${id}" data-id="${id}">${esc(OSIT.pages[id].title)}</a>`).join("")).join("");
}

async function route() {
  clearTimers();
  const id = (location.hash || "#overview").slice(1);
  const page = OSIT.pages[id] || OSIT.pages.overview;
  document.querySelectorAll("#nav a").forEach(a => a.toggleAttribute("aria-current", false) || (a.dataset.id === id && a.setAttribute("aria-current", "page")));
  document.title = page.title + " | OSIT";
  document.getElementById("rail").classList.remove("open");
  const v = document.getElementById("view");
  v.innerHTML = "";
  try { await page.render(v); } catch (e) { v.innerHTML = errorBox(e); }
  v.focus({ preventScroll: true });
}

/* ---- ticker search ---- */
const inp = document.getElementById("tickerInput"), list = document.getElementById("tickerResults");
let sel = -1, results = [], st;
inp.value = S().symbol;
inp.addEventListener("input", () => {
  clearTimeout(st);
  const q = inp.value.trim();
  if (!q) { list.hidden = true; return; }
  st = setTimeout(async () => {
    try { results = (await api("/api/symbols/search?q=" + encodeURIComponent(q))).results; }
    catch (e) { results = []; list.innerHTML = `<li>${esc(e.message)}</li>`; list.hidden = false; return; }
    sel = results.length ? 0 : -1;
    list.innerHTML = results.length ? results.map((r, i) => `<li role="option" data-i="${i}" aria-selected="${i === sel}"><b>${esc(r.symbol)}</b><span>${esc(r.name)}${r.etf ? " (ETF)" : ""}</span></li>`).join("")
      : `<li>No US listing matches "${esc(q)}". Press Enter to try it anyway.</li>`;
    list.hidden = false;
  }, 180);
});
inp.addEventListener("keydown", e => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault(); if (!results.length) return;
    sel = (sel + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length;
    list.querySelectorAll("li").forEach((li, i) => li.setAttribute("aria-selected", i === sel));
  } else if (e.key === "Enter") {
    e.preventDefault(); const sym = sel >= 0 && results[sel] ? results[sel].symbol : inp.value.trim().toUpperCase(); if (sym) OSIT.selectTicker(sym);
  } else if (e.key === "Escape") list.hidden = true;
});
list.addEventListener("mousedown", e => { const li = e.target.closest("li[data-i]"); if (li) OSIT.selectTicker(results[+li.dataset.i].symbol); });
inp.addEventListener("blur", () => setTimeout(() => {
  list.hidden = true;
  const typed = inp.value.trim().toUpperCase();
  if (typed && typed !== S().symbol) OSIT.selectTicker(typed);  // typing a ticker is enough
}, 200));

const expSel = document.getElementById("expirySelect"), genBtn = document.getElementById("generateBtn");

OSIT.selectTicker = async (sym, preferExp) => {
  sym = sym.toUpperCase(); list.hidden = true; inp.value = sym;
  if (sym !== S().symbol) { S().report = null; S().sim = null; S().expirations = []; S().expiry = ""; }
  S().symbol = sym; localStorage.setItem("osit.symbol", sym);
  expSel.disabled = true; genBtn.disabled = true; expSel.innerHTML = `<option>Loading expiries…</option>`;
  setStatus("", `Loading ${sym} option expiries…`);
  try {
    const j = await api(`/api/expirations/${sym}`);
    S().expirations = j.expirations; S().expMeta = j;
    if (!j.expirations.length) throw new Error(`${sym} has no listed option expiries.`);
    const today = new Date();
    expSel.innerHTML = j.expirations.map(e => { const d = Math.round((new Date(e + "T16:00:00-05:00") - today) / 864e5);
      const wk = j.weekly && j.weekly[e]; return `<option value="${e}">${e} (${d}d)${wk ? " weekly" : ""}${e === j.default ? " — PDF default" : ""}</option>`; }).join("");
    // default: Friday weekly with 2–9 days to expiry, like every PDF trade; keep a manual choice made this session
    const want = preferExp && j.expirations.includes(preferExp) ? preferExp
      : (OSIT.userExpiry && OSIT.userExpiry[sym] && j.expirations.includes(OSIT.userExpiry[sym])) ? OSIT.userExpiry[sym]
      : (j.default || j.expirations[0]);
    expSel.value = want; S().expiry = want; localStorage.setItem("osit.expiry", want);
    expSel.disabled = false; genBtn.disabled = false;
    setStatus(j.realtime ? "live" : "delayed", `${esc(j.provider)}: ${j.realtime ? "live" : j.delay_minutes ? "delayed " + j.delay_minutes + " min" : /end-of-day/.test(j.provider || "") ? "previous close" : "delayed"}, ${j.expirations.length} expiries, ${time(j.fetched_at)}`);
    if (preferExp) location.hash = "#strategy";
  } catch (e) {
    expSel.innerHTML = `<option>No expiries</option>`;
    S().report = { error: e.message, symbol: sym };
    const jobErr = /on-demand job|compute job|GH_DISPATCH_TOKEN|not in the latest snapshot/i.test(e.message);
    setStatus("err", jobErr ? `${esc(sym)}: couldn't load — on-demand data job not started (see below)` : `${esc(sym)}: no options chain available`);
    if (location.hash === "#strategy") route();
  }
};

expSel.addEventListener("change", () => { (OSIT.userExpiry = OSIT.userExpiry || {})[S().symbol] = expSel.value; S().expiry = expSel.value; localStorage.setItem("osit.expiry", S().expiry); S().report = null; S().sim = null; });

OSIT.generate = async (quiet) => {
  if (!S().symbol || !S().expiry) return;
  if (!quiet) { genBtn.disabled = true; genBtn.innerHTML = `<span class="spin"></span> Analysing…`; }
  try {
    const r = await api("/api/strategy/generate", { method: "POST", body: { symbol: S().symbol, expiry: S().expiry, ...S().opts } });
    S().report = r;
    if (!r || !r.data) throw new Error((r && (r.error || r.detail)) || "The strategy response was empty — try Analyse again.");
    const d = r.data;
    setStatus(d.chain_realtime ? "live" : "delayed", `${esc(r.symbol)} ${esc(d.chain_provider)}: ${d.chain_realtime ? "live" : d.chain_delay_minutes ? "delayed " + d.chain_delay_minutes + " min" : /end-of-day/.test(d.chain_provider || "") ? "previous close" : "delayed"}, updated ${time(d.chain_fetched_at)}${d.stale_quotes ? ", " + d.stale_quotes + " stale quotes" : ""}`);
  } catch (e) {
    S().report = { error: e.message };
    setStatus("err", esc(e.message));
  } finally {
    if (!quiet) { genBtn.disabled = false; genBtn.textContent = "Analyse & generate strategy"; }
  }
};
OSIT.useExpiry = async e => {
  if (!S().expirations.includes(e)) return;
  expSel.value = e; S().expiry = e; localStorage.setItem("osit.expiry", e); (OSIT.userExpiry = OSIT.userExpiry || {})[S().symbol] = e;
  await OSIT.generate(); route();
};
genBtn.addEventListener("click", async () => {
  const typed = inp.value.trim().toUpperCase();
  if (typed && typed !== S().symbol) { await OSIT.selectTicker(typed); if (!S().expiry) return; }
  await OSIT.generate();
  if (location.hash === "#strategy") route(); else location.hash = "#strategy";
});
document.getElementById("menuBtn").onclick = () => document.getElementById("rail").classList.toggle("open");

buildNav();
window.addEventListener("hashchange", route);
route();
if (S().symbol) OSIT.selectTicker(S().symbol);
