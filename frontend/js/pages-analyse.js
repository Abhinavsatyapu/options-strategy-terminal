/* Analyse group: Overview, Live Market Scanner, Strategy Generator, Options Chain, Greeks & Risk, Expiry P&L Analyzer */
OSIT.pages = OSIT.pages || {};
const S = () => OSIT.state;

/* ---------- 1. Overview ---------- */
OSIT.pages.overview = {
  title: "Overview", group: "Analyse",
  async render(v) {
    const r = S().report;
    v.innerHTML = `<h1>Overview</h1><p class="sub">Where the data is coming from, the current strategy at a glance, and what the PDF history says.</p>
      <div class="grid g2"><section class="panel" id="ovData"><h3>Data connections</h3><span class="spin"></span></section>
      <section class="panel" id="ovPdf"><h3>PDF methodology</h3><span class="spin"></span></section></div>
      <section class="panel" style="margin-top:14px"><h3>P&amp;L views</h3><div class="row">
        <a class="btnlink" href="#strategy">Strategy generator: E. P&amp;L scenarios</a>
        <a class="btnlink" href="#expiry">Expiry P&amp;L analyzer (sheet columns)</a>
        <a class="btnlink" href="#simulator">Payoff simulator (chart)</a>
        <a class="btnlink" href="#monitor">Live monitor (running P&amp;L)</a></div></section>
      <section class="panel" style="margin-top:14px" id="ovStrat"></section>`;
    document.getElementById("ovStrat").innerHTML = r && !r.error ? stratSnapshot(r) : `<h3>Current strategy</h3>${needSelection()}`;
    if (r && !r.error) drawPayoff(document.getElementById("ovChart"), r.evaluation, r.evaluation.targets, r.data.chain_spot);
    try {
      const st = await api("/api/status");
      const rows = Object.entries(st.providers || {}).flatMap(([ds, ps]) => Object.entries(ps).map(([p, x]) => ({ ds, p, ...x })));
      document.getElementById("ovData").innerHTML = `<h3>Data connections</h3>
        <dl class="kv"><dt>Options provider order</dt><dd>${esc(st.configured.options_provider_order.join(" → "))}</dd>
        <dt>Alpha Vantage key (free)</dt><dd>${st.configured.alphavantage ? "set" : '<span class="mut">not added</span>'}</dd>
        <dt>Tradier token (free sandbox)</dt><dd>${st.configured.tradier ? esc(st.configured.tradier_mode) : '<span class="mut">not added</span>'}</dd></dl>
        ${rows.length ? table([{ h: "Dataset", k: "ds", left: 1 }, { h: "Provider", k: "p", left: 1 }, { h: "State", f: provState },
          { h: "Feed", f: x => x.realtime == null ? "—" : feedTag(x.realtime, x.delay_minutes, x.message) }, { h: "Message", left: 1, f: x => `<span class="mut">${esc((x.message || "").slice(0, 120))}</span>` }],
          rows.sort((a, b) => (provRank(a) - provRank(b))))
          : `<p class="mut">No requests yet. Pick a ticker to connect.</p>`}`;
    } catch (e) { document.getElementById("ovData").innerHTML = `<h3>Data connections</h3>${errorBox(e)}`; }
    try {
      const p = await api("/api/pdf/summary");
      document.getElementById("ovPdf").innerHTML = `<h3>PDF methodology</h3>
        <div class="grid g3"><div class="metric"><span class="v">${p.records}</span><span class="k">rows transcribed from 78 pages</span></div>
        <div class="metric"><span class="v">${p.unique_closed}</span><span class="k">unique closed trades</span></div>
        <div class="metric"><span class="v">${p.bull_form} / ${p.bear_form}</span><span class="k">bull / bear form</span></div></div>
        <p>Debit spread near the money, credit spread on the other side at twice the size, futures against the debit spread sized so the P&amp;L at expiry is about equal at both targets (upside and downside).</p>
        <p class="mut">${esc(p.caveat)}</p>`;
    } catch (e) { document.getElementById("ovPdf").innerHTML = errorBox(e); }
  },
};

function stratSnapshot(r) {
  const t = r.evaluation.targets;
  return `<h3>${esc(r.symbol)} ${esc(r.expiry)}: ${r.direction === "BULL" ? "bull" : "bear"} form, ${r.debit_contracts} debit contract(s)</h3>
    <div class="grid g4">
      <div class="metric"><span class="v">${money(r.data.chain_spot, 2)}</span><span class="k">underlying (chain)</span></div>
      <div class="metric"><span class="v">${signed(t.est_up_net_expiry)}</span><span class="k">up target ${fmt(t.up_target)} at expiry</span></div>
      <div class="metric"><span class="v">${signed(t.est_down_net_expiry)}</span><span class="k">down target ${fmt(t.down_target)} at expiry</span></div>
      <div class="metric"><span class="v">${qtyS(r.hedge.qty)}</span><span class="k">futures ${esc(r.hedge_instrument ? r.hedge_instrument.symbol : "(no venue)")}</span></div>
    </div><div id="ovChart" style="margin-top:12px"></div>`;
}

function drawPayoff(el, ev, t, spot, opts = {}) {
  if (!el) return;
  const series = [
    { name: "Combined at expiry", color: "#E4E8EE", w: 2.4, fill: true, points: ev.expiry_curve.map(p => [p.S, p.total]) },
    { name: "Combined today (model)", color: "#7FB3FF", dash: "6 4", points: ev.mtm_curve.map(p => [p.S, p.total]) },
  ];
  if (opts.parts !== false) {
    series.push({ name: "Options only at expiry", color: "#38C1A3", w: 1.3, points: ev.expiry_curve.map(p => [p.S, p.options]) });
    series.push({ name: "Futures only", color: "#EE6C5C", w: 1.3, points: ev.expiry_curve.map(p => [p.S, p.futures]) });
  }
  const lo = spot * 0.8, hi = spot * 1.2;
  series.forEach(s => s.points = s.points.filter(p => p[0] >= lo && p[0] <= hi));
  lineChart(el, { series, markers: [
    { x: spot, label: "Spot " + fmt(spot), color: "#8A95A6", dash: "2 3" },
    { x: t.up_target, label: "Up target " + fmt(t.up_target), w: 2, row: 1 },
    { x: t.down_target, label: "Down target " + fmt(t.down_target), w: 2, row: 1 },
  ] });
}

/* ---------- 2. Live Market Scanner ---------- */
const DEFAULT_WATCH = "AAPL,TSLA,NVDA,MSFT,AMZN,CRCL,CRWV,HOOD,MSTR,PLTR,INTC,NBIS,SPCX,ZS";
OSIT.pages.scanner = {
  title: "Live market scanner", group: "Analyse",
  render(v) {
    const list = localStorage.getItem("osit.watch") || DEFAULT_WATCH;
    v.innerHTML = `<h1>Live market scanner</h1><p class="sub">Implied vs historical volatility, expected move, hedge-venue availability and event risk for a watchlist. Uses the nearest expiry at least two days out.</p>
      <div class="row"><input id="wl" style="flex:1;min-width:260px" value="${esc(list)}" aria-label="Watchlist, comma separated">
      <button class="primary" id="scan">Scan watchlist</button><button id="scanPdf">★★★ PDF version for every ticker</button><label class="row mut"><input type="checkbox" id="auto"> refresh every ${S().refreshSec}s</label></div>
      <div id="scanOut" style="margin-top:14px"></div>`;
    const run = async () => {
      const syms = document.getElementById("wl").value.split(/[\s,]+/).filter(Boolean);
      localStorage.setItem("osit.watch", syms.join(","));
      const out = document.getElementById("scanOut");
      if (!out.dataset.loaded) out.innerHTML = `<span class="spin"></span> Scanning ${syms.length} tickers…`;
      try {
        const j = await api("/api/scanner", { method: "POST", body: { symbols: syms } });
        out.dataset.loaded = 1;
        out.innerHTML = `<p class="mut">Updated ${time(j.at)}. Click a row to load it.</p>` + table([
          { h: "Ticker", left: 1, f: x => `<a href="#strategy" data-sym="${esc(x.symbol)}" data-exp="${esc(x.expiry || "")}">${esc(x.symbol)}</a>` },
          { h: "Spot", f: x => fmt(x.spot) }, { h: "Expiry", f: x => esc(x.expiry || "—") },
          { h: "ATM IV", f: x => pct(x.atm_iv) }, { h: "HV20", f: x => pct(x.hv20) }, { h: "IV/HV", f: x => fmt(x.iv_hv) },
          { h: "1σ move", f: x => isNum(x.em) ? fmt(x.em) + ` (${pct(x.em / x.spot)})` : "—" }, { h: "ATR %", f: x => pct(x.atr_pct) },
          { h: "Trend", f: x => esc(x.trend || "—") },
          { h: "Hedge venue", left: 1, f: x => x.hedge ? esc(x.hedge) : `<span class="neg">none found</span>` },
          { h: "Funding APR", f: x => pct(x.funding_apr) },
          { h: "Events", f: x => x.events_known ? (x.events ? `<span class="neg">${x.events} before expiry</span>` : "none") : `<span class="mut">unknown</span>` },
          { h: "Feed", f: x => x.error ? `<span class="neg" title="${esc(x.error)}">error</span>` : feedTag(x.realtime) },
        ], j.rows);
        out.querySelectorAll("a[data-sym]").forEach(a => a.onclick = () => OSIT.selectTicker(a.dataset.sym, a.dataset.exp));
      } catch (e) { out.innerHTML = errorBox(e); }
    };
    document.getElementById("scan").onclick = run;
    document.getElementById("scanPdf").onclick = async () => {
      const syms = document.getElementById("wl").value.split(/[\s,]+/).filter(Boolean);
      localStorage.setItem("osit.watch", syms.join(","));
      const out = document.getElementById("scanOut");
      out.dataset.loaded = "";
      out.innerHTML = `<span class="spin"></span> Building the PDF version for ${syms.length} tickers (about 10–20 s each)…`;
      try {
        const j = await api("/api/scanner/strategies", { method: "POST", body: { symbols: syms } });
        out.innerHTML = `<p class="mut">Updated ${time(j.at)}. The ★★★ PDF version uses only the PDF's rules: strike distances by days to expiry, PDF ranking, PDF futures hedge. Tickers in the PDF use their own distance factor; every other US ticker uses the fit from all 79 PDF trades.</p>` + j.rows.map(pdfScanCard).join("");
        out.querySelectorAll("a[data-sym]").forEach(a => a.onclick = () => OSIT.selectTicker(a.dataset.sym, a.dataset.exp));
      } catch (e) { out.innerHTML = errorBox(e); }
    };
    document.getElementById("auto").onchange = e => { clearTimers(); if (e.target.checked) every(run, S().refreshSec); };
  },
};

/* ---------- 3. Strategy Generator ---------- */
OSIT.pages.strategy = {
  title: "Strategy generator", group: "Analyse",
  render(v) {
    const o = S().opts;
    v.innerHTML = `<h1>Strategy generator</h1><p class="sub">The full report for the selected ticker and expiry. Inputs below change sizing and constraints; strike and hedge rules come from the PDF.</p>
      <div class="panel"><div class="form">
        <div class="field"><label for="o_cap">Capital ($)</label><input id="o_cap" type="number" min="1000" step="500" placeholder="auto (PDF ticker average)" value="${o.capital ?? ""}"></div>
        <div class="field"><label for="o_dir">Direction</label><select id="o_dir">${["auto", "bull", "bear"].map(d => `<option ${o.direction === d ? "selected" : ""} value="${d}">${{ auto: "Best of both", bull: "Bull form", bear: "Bear form" }[d]}</option>`).join("")}</select></div>
        <div class="field"><label for="o_n">Debit contracts</label><input id="o_n" type="number" min="1" placeholder="auto" value="${o.debit_contracts ?? ""}"></div>
        <div class="field"><label for="o_cd">Downside (credit side) distance</label><select id="o_cd">${[["match", "Same as upside"], ["wide", "Wide — 90% of upside"], ["pdf", "PDF (closer, as traded)"]].map(([v, t]) => `<option ${(o.credit_distance || "match") === v ? "selected" : ""} value="${v}">${t}</option>`).join("")}</select></div>
        <div class="field"><label for="o_hb">Balance futures so P&amp;L is equal</label><select id="o_hb">${[["expiry", "At expiry, and no loss if hit today"], ["expiry_exact", "Exactly equal at expiry"], ["today", "Today (as in the PDF)"]].map(([v, t]) => `<option ${(o.hedge_balance || "expiry") === v ? "selected" : ""} value="${v}">${t}</option>`).join("")}</select></div>
        <div class="field"><label for="o_mm">MM loss reserve ($)</label><input id="o_mm" type="number" step="10" placeholder="auto by price" value="${o.mm_reserve ?? ""}"></div>
        <div class="field"><label for="o_lev">Futures leverage</label><input id="o_lev" type="number" min="1" max="50" value="${o.futures_leverage ?? 5}"></div>
        <div class="field"><label for="o_com">Commission / contract</label><input id="o_com" type="number" step="0.05" value="${o.commission ?? 0.65}"></div>
        <div class="field"><label for="o_fee">Perp fee (per side)</label><input id="o_fee" type="number" step="0.0001" value="${o.perp_fee_rate ?? 0.00045}"></div>
        <div class="field"><label><input type="checkbox" id="o_auto" ${o.auto ? "checked" : ""}> Re-price every ${S().refreshSec}s</label></div>
      </div></div><div id="rep" style="margin-top:14px"></div>`;
    const read = () => {
      const g = id => document.getElementById(id).value;
      Object.assign(o, { capital: g("o_cap") ? +g("o_cap") : null, direction: g("o_dir"), credit_distance: g("o_cd"), hedge_balance: g("o_hb") || "expiry", debit_contracts: g("o_n") ? +g("o_n") : null,
        mm_reserve: g("o_mm") === "" ? null : +g("o_mm"), futures_leverage: +g("o_lev"), commission: +g("o_com"),
        perp_fee_rate: +g("o_fee"), auto: document.getElementById("o_auto").checked });
      saveOpts();
    };
    v.querySelectorAll(".form input,.form select").forEach(el => el.addEventListener("change", () => { read(); if (el.id === "o_auto") arm(); }));
    const arm = () => { clearTimers(); if (o.auto) every(async () => { await OSIT.generate(true); renderReport(); }, S().refreshSec); };
    arm();
    renderReport();
  },
};

function renderReport() {
  const el = document.getElementById("rep"); if (!el) return;
  const r = S().report;
  if (!r) { el.innerHTML = needSelection(); return; }
  if (r.error) {
    const noChain = /No options chain available/.test(r.error);
    if (noChain && r.symbol) pdfFutHistory(r.symbol);
    el.innerHTML = errorBox(r.error, noChain
      ? "None of the connected free sources lists options for this ticker. Check the symbol, or add a Tradier token (Settings & data connections) for wider coverage."
      : /market is closed/i.test(r.error)
      ? "The US options market is closed (Yahoo shows no bid/ask until 9:30 ET = 8:00 PM IST) and no earlier session is saved for this ticker yet. Analyse again after 8:00 PM IST; from then on the last session's quotes are kept for off-hours."
      : /on-demand job|compute job|GH_DISPATCH_TOKEN|not in the latest snapshot/i.test(r.error)
      ? "This ticker isn't in the hourly snapshot, so its data is computed on demand by GitHub Actions — and that job could not be started. Watchlist tickers (e.g. HOOD, AAPL) still work."
      : "Try another expiry, change capital, or check the Options chain page for missing quotes.") + (r.market ? marketBlock(r) : "") + `<div id="futHist"></div>`;
    return;
  }
  const ev = r.evaluation, t = ev.targets, h = r.hedge, m = ev.max;
  const hi = r.hedge_instrument;
  el.innerHTML = picksBlock(r) + decisionBlock(r) + `
  <section class="panel fut-headline" style="margin-top:14px">
    <div><span class="k">Futures hedge quantity</span>
      <span class="v ${h.qty < 0 ? "neg" : "pos"}">${h.direction} ${fmt(Math.abs(h.qty), Math.abs(h.qty) % 1 ? 3 : 0)}</span>
      <span class="mut">${hi ? esc(hi.symbol) + " on " + esc(hi.venue) + " (1 unit = 1 share)" : "no hedge venue listed"}</span></div>
    <dl class="kv"><dt>Entry (live mid)</dt><dd>${fmt(r.futures_price, 3)}</dd><dt>Notional</dt><dd>${money(Math.abs(h.qty) * r.futures_price)}</dd>
      <dt>PDF formula before rounding</dt><dd>${fmt(h.pdf_qty_raw, 1)}</dd><dt>Delta-neutral would be</dt><dd>${fmt(h.delta_neutral_qty, 1)}</dd>
      <dt>Net delta after hedge</dt><dd>${fmt(h.net_delta, 1)} sh</dd></dl>
  </section>
  <div class="grid g4" style="margin-top:14px">
    <div class="metric panel"><span class="v">${r.direction === "BULL" ? "Bull" : "Bear"} form</span><span class="k">${esc(r.recommendation.why_strategy)}</span></div>
    <div class="metric panel"><span class="v">${signed(Math.min(t.est_up_net_expiry, t.est_down_net_expiry))}</span><span class="k">worse of the two expiry targets (after MM reserve)</span></div>
    <div class="metric panel"><span class="v">${m.max_loss == null ? '<span class="neg">Unbounded</span>' : signed(m.max_loss)}</span><span class="k">maximum loss at expiry${m.max_loss == null ? " (above top strike)" : ""}</span></div>
    <div class="metric panel"><span class="v">${money(ev.margin.total)}</span><span class="k">estimated capital / margin required</span></div>
  </div>
  <section class="panel" style="margin-top:14px"><h3>Payoff</h3><div id="repChart"></div></section>
  ${marketBlock(r)}
  <section class="panel" style="margin-top:14px"><h3>B. Selected four-leg strategy</h3>${(() => { const db = r.distance_bands || {}, S = r.futures_price - r.basis, sc = (r.legs || []).find(l => l.kind === "C" && l.qty < 0), sp = (r.legs || []).find(l => l.kind === "P" && l.qty < 0); return db.up_target_pct && sc && sp ? `<p class="mut">Short strikes: call ${fmt(sc.strike)} is <strong>${pct(sc.strike / S - 1, 1)}</strong> above, put ${fmt(sp.strike)} is <strong>${pct(1 - sp.strike / S, 1)}</strong> below the price. PDF target for ${db.dte} days: ${pct(db.up_target_pct, 1)} / ${pct(db.down_target_pct, 1)} (${esc(db.source)}).</p>` : ""; })()}${legsTable(r.legs)}
    <p>Net premium at mid ${signed(ev.net_premium_mid)} (${ev.net_premium_mid >= 0 ? "credit" : "debit"}); at bid/ask ${signed(ev.net_premium_natural)}.</p>
    <ul class="why">${Object.entries(r.why).map(([k, v]) => `<li><strong>${esc(k)}</strong>: ${esc(v)}</li>`).join("")}</ul></section>
  ${sheetMatch(r)}
  <div class="grid g2" style="margin-top:14px">
    <section class="panel"><h3>C. Futures hedge</h3><dl class="kv">
      <dt>Instrument</dt><dd>${r.hedge_instrument ? esc(r.hedge_instrument.venue + " " + r.hedge_instrument.symbol) : '<span class="neg">none available</span>'}</dd>
      <dt>Direction</dt><dd>${h.direction}</dd><dt>Quantity (share-equivalent)</dt><dd>${qtyS(h.qty)}</dd>
      <dt>Entry (live price)</dt><dd>${fmt(r.futures_price, 3)}${r.hedge_instrument && r.hedge_instrument.bid ? ` <span class="mut">bid ${fmt(r.hedge_instrument.bid, 3)} / ask ${fmt(r.hedge_instrument.ask, 3)}</span>` : ""}</dd>
      <dt>Price source</dt><dd>${esc((r.hedge_instrument && r.hedge_instrument.price_source) || "—")}</dd><dt>Basis vs stock</dt><dd>${fmt(r.basis)}</dd>
      <dt>Options delta (hedged)</dt><dd>${fmt(h.options_delta, 1)}</dd><dt>PDF-rule qty before rounding</dt><dd>${fmt(h.pdf_qty_raw, 1)}</dd>
      <dt>Delta-neutral qty</dt><dd>${fmt(h.delta_neutral_qty, 1)}</dd><dt>Net delta after hedge</dt><dd>${fmt(h.net_delta, 1)}</dd>
      ${r.funding ? `<dt>Funding to expiry (est.)</dt><dd>${signed(r.funding.est_pnl_to_expiry)}</dd>` : ""}
      ${r.hedge_metrics ? `<dt>Hedge percentage</dt><dd>${pct(r.hedge_metrics.hedge_pct, 0)} of option delta</dd><dt>Futures notional</dt><dd>${money(r.hedge_metrics.notional)}</dd>
      <dt>Futures fees (round trip)</dt><dd>${money(r.hedge_metrics.execution_cost, 2)}</dd>` : ""}</dl>
      ${r.hedge_metrics ? `<p class="mut">${esc(r.hedge_metrics.tracking_note)}</p>` : ""}
      <p><a href="#hedge">Show the full hedge calculation</a></p></section>
    <section class="panel"><h3>D. Portfolio risk: Greeks</h3><dl class="kv">
      <dt>Net delta (shares)</dt><dd>${fmt(ev.greeks.net.delta, 1)}</dd><dt>Net gamma</dt><dd>${fmt(ev.greeks.net.gamma, 3)}</dd>
      <dt>Net theta ($/day)</dt><dd>${signed(ev.greeks.net.theta, 2)}</dd><dt>Net vega ($/vol pt)</dt><dd>${signed(ev.greeks.net.vega, 2)}</dd></dl></section>
  </div>
  <section class="panel" style="margin-top:14px"><h3>D. Portfolio risk: capital and P&amp;L</h3><div class="grid g2"><dl class="kv">
    <dt>Capital setting</dt><dd>${money(r.params.capital)}</dd><dt>Capital utilisation</dt><dd>${pct(r.capital_utilisation, 0)}</dd><dt>Options margin</dt><dd>${money(ev.margin.options)}</dd>
    <dt>Futures margin (${fmt(ev.margin.futures_leverage, 0)}×)</dt><dd>${money(ev.margin.futures)}</dd><dt>Total required</dt><dd>${money(ev.margin.total)}</dd>
    <dt>Max profit</dt><dd>${m.max_profit == null ? "Unbounded" : signed(m.max_profit)}</dd><dt>Max loss</dt><dd>${m.max_loss == null ? '<span class="neg">Unbounded</span>' : signed(m.max_loss)}</dd>
    <dt>Break-evens at expiry</dt><dd>${ev.breakevens_expiry.map(x => fmt(x)).join(", ") || "—"}</dd>
    <dt>Reward/risk (±50% range)</dt><dd>${fmt(ev.risk_reward_in_range)}</dd></dl>
    <dl class="kv"><dt>Current P&amp;L at mid</dt><dd>${signed(ev.current_pnl.theoretical_mid)}</dd><dt>Current P&amp;L if closed at bid/ask</dt><dd>${signed(ev.current_pnl.executable)}</dd>
    <dt>Up target expiry (net)</dt><dd>${signed(t.est_up_net_expiry)}</dd><dt>Down target expiry (net)</dt><dd>${signed(t.est_down_net_expiry)}</dd>
    <dt>Fees to open</dt><dd>${money(ev.fees.option_commissions_open + ev.fees.futures_fees_open, 2)}</dd><dt>Half-spread slippage</dt><dd>${money(ev.fees.half_spread_slippage_open, 2)}</dd>
    <dt>Round-trip costs (est.)</dt><dd>${money(ev.fees.total_roundtrip_est, 2)}</dd></dl></div></section>
  <section class="panel" style="margin-top:14px"><h3>E. P&amp;L scenarios (options + futures)</h3>${table([
    { h: "Scenario", left: 1, k: "label" }, { h: "Price", f: x => fmt(x.S) }, { h: "Options today", f: x => signed(x.options_today) }, { h: "Futures", f: x => signed(x.futures) },
    { h: "Combined today", f: x => signed(x.total_today) }, { h: "Options at expiry", f: x => signed(x.options_expiry) }, { h: "Combined at expiry", f: x => signed(x.total_expiry) }], ev.scenarios)}</section>
  ${ordersBlock(r)}
  <section class="panel" style="margin-top:14px"><h3>H. Reasoning</h3>
    <p>★ <strong>${esc(r.recommendation.suggested)}</strong> — ${esc((r.recommendation && rec_note(r)) || "")} (<a href="#compare">see configurations A–D</a>).</p>
    <div class="grid g2"><div><h3>Main risks</h3><ul class="why">${r.recommendation.risks.map(x => `<li>${esc(x)}</li>`).join("")}</ul></div>
    <div><h3>Invalidates the strategy</h3><ul class="why">${r.recommendation.invalidation.map(x => `<li>${esc(x)}</li>`).join("")}</ul></div></div>
    <h3 style="margin-top:12px">Checks</h3>${checksList(r.checks)}
    <div class="row" style="margin-top:12px"><button id="saveMon">Add to live monitor</button><button id="toSim" class="ghost">Open in payoff simulator</button></div></section>`;
  drawPayoff(document.getElementById("repChart"), ev, t, r.data.chain_spot);
  document.getElementById("saveMon").onclick = () => OSIT.saveToMonitor(r);
  document.getElementById("toSim").onclick = () => { S().sim = null; location.hash = "#simulator"; };
}

function marketBlock(r) {
  const a = r.market; if (!a) return "";
  const em = a.expected_move;
  return `<section class="panel" style="margin-top:14px"><h3>A. Market view: price, volatility and levels ${feedTag(r.data.chain_realtime, r.data.chain_delay_minutes, r.data.chain_provider)}</h3>
  <div class="grid g3"><dl class="kv"><dt>Underlying (chain)</dt><dd>${fmt(r.data.chain_spot)}</dd><dt>Reference price</dt><dd>${fmt(r.data.spot.price, 3)} <span class="mut">${esc(r.data.spot.provider)}</span></dd>
    ${r.data.spot.stock_price ? `<dt>Stock last price</dt><dd>${fmt(r.data.spot.stock_price)} <span class="mut">${esc(r.data.spot.stock_provider || "")}, perp gap ${fmt(r.data.spot.basis_vs_stock)}</span></dd>` : ""}
    <dt>Direction / trend</dt><dd>${esc(a.trend.label)}</dd><dt>5-day return</dt><dd>${pct(a.trend.ret_5d)}</dd><dt>Days to expiry</dt><dd>${fmt(r.dte_days, 1)}</dd></dl>
  <dl class="kv"><dt>ATM implied vol</dt><dd>${pct(a.atm_iv)}</dd><dt>HV20 / HV60</dt><dd>${pct(a.hv20)} / ${pct(a.hv60)}</dd><dt>ATR(14)</dt><dd>${fmt(a.atr14)} (${pct(a.atr_pct)})</dd>
    <dt>Expected move 1σ</dt><dd>±${fmt(em.iv_1sigma)}</dd><dt>Straddle-implied</dt><dd>±${fmt(em.straddle)}</dd></dl>
  <dl class="kv"><dt>Expected up / down</dt><dd>${fmt(em.up_1sigma)} / ${fmt(em.down_1sigma)}</dd>
    <dt>Resistance</dt><dd>${a.levels.resistance.map(x => fmt(x.level)).join(", ") || "—"}</dd><dt>Support</dt><dd>${a.levels.support.map(x => fmt(x.level)).join(", ") || "—"}</dd>
    <dt>Call / put OI wall</dt><dd>${fmt(a.oi.call_wall)} / ${fmt(a.oi.put_wall)}</dd><dt>Max pain</dt><dd>${fmt(a.oi.max_pain)}</dd></dl></div>
  <p class="mut">Chain: ${esc(r.data.chain_provider)}, fetched ${time(r.data.chain_fetched_at)}${r.data.chain_as_of ? ", quotes as of " + time(r.data.chain_as_of) : ""}.${r.data.chain_repriced && r.data.chain_repriced.applied ? ' <span class="neg">' + esc(r.data.chain_repriced.note) + "</span>" : ""} Daily bars: ${esc(r.data.daily_provider || "unavailable")}. ${r.data.unusable_quotes} of ${r.data.quotes} quotes rejected, ${r.data.stale_quotes} stale. Earnings: ${r.data.events.available ? (r.data.events.events.length ? '<span class="neg">' + r.data.events.events.map(e => esc(e.date)).join(", ") + "</span>" : "none before expiry") : '<span class="neg">' + esc(r.data.events.message) + "</span>"}</p></section>`;
}

function legsTable(legs) {
  return table([
    { h: "Leg", f: (l) => legs.indexOf(l) + 1 }, { h: "Instrument", left: 1, f: l => l.kind === "C" ? "Call" : "Put" }, { h: "Strike", f: l => fmt(l.strike) },
    { h: "Position", left: 1, f: l => l.qty > 0 ? '<span class="pos">Buy</span>' : '<span class="neg">Sell</span>' },
    { h: "Contracts", f: l => fmt(Math.abs(l.contracts), 0) }, { h: "Shares", f: l => qtyS(l.qty) },
    { h: "Bid", f: l => fmt(l.bid) }, { h: "Ask", f: l => fmt(l.ask) }, { h: "Entry (mid)", f: l => fmt(l.entry) },
    { h: "IV", f: l => pct(l.iv) }, { h: "Premium", f: l => signed(-l.qty * l.entry) },
    { h: "Δ", f: l => fmt(l.delta, 3) }, { h: "Γ", f: l => fmt(l.gamma, 4) }, { h: "Θ/day", f: l => fmt(l.theta, 3) }, { h: "Vega", f: l => fmt(l.vega, 3) },
    { h: "OI", f: l => fmt(l.oi, 0) }, { h: "Contract", left: 1, f: l => `<span class="mut">${esc(l.contract || "")}</span>` },
  ], legs) + (legs[0] && legs[0].greeks_source ? `<p class="mut">Greeks per share: ${esc(legs[0].greeks_source)}.</p>` : "");
}

function checksList(cs) {
  if (!cs || !cs.length) return `<ul class="checks"><li class="ok">No problems found.</li></ul>`;
  return `<ul class="checks">${cs.map(c => `<li class="${c.level}"><strong>${esc(c.code)}</strong> ${esc(c.message)}</li>`).join("")}</ul>`;
}

/* ---------- 6. Options chain ---------- */
OSIT.pages.chain = {
  title: "Options chain", group: "Analyse",
  render(v) {
    v.innerHTML = `<h1>Options chain</h1><p class="sub">Every listed strike for the selected expiry. Faded rows were rejected by the quote checks (hover for the reason). Refreshes every ${S().refreshSec}s.</p><div id="ch"></div>`;
    if (!S().symbol || !S().expiry) { document.getElementById("ch").innerHTML = needSelection(); return; }
    const load = async () => {
      const el = document.getElementById("ch"); if (!el) return;
      if (!el.innerHTML) el.innerHTML = `<span class="spin"></span>`;
      try {
        const c = S().chain = await api(`/api/chain/${S().symbol}/${S().expiry}`);
        const by = {};
        c.quotes.forEach(q => (by[q.strike] = by[q.strike] || {})[q.kind] = q);
        const ks = Object.keys(by).map(Number).sort((a, b) => a - b);
        const atm = ks.reduce((a, b) => Math.abs(b - c.spot) < Math.abs(a - c.spot) ? b : a, ks[0]);
        const cell = (q, k, f) => q ? f(q[k]) : "—";
        const side = (q, cls) => ["oi", "iv", "delta", "bid", "ask"].map(k => `<td class="${cls} ${q && !q.usable ? "bad" : ""}" title="${q && q.issues && q.issues.length ? esc(q.issues.join("; ")) : ""}">${cell(q, k, k === "iv" ? pct : k === "oi" ? x => fmt(x, 0) : k === "delta" ? x => fmt(x, 3) : x => fmt(x))}</td>`);
        el.innerHTML = `<p>${esc(c.symbol)} ${esc(c.expiry)}, underlying ${fmt(c.spot)} ${feedTag(c.realtime, c.delay_minutes, c.provider)} <span class="mut">${esc(c.provider)}, fetched ${time(c.fetched_at)}${c.strikes_missing_a_side.length ? ", " + c.strikes_missing_a_side.length + " strikes missing a call or put" : ""}</span></p>
          <div class="tablewrap"><table class="chain"><thead><tr><th>Call OI</th><th>IV</th><th>Δ</th><th>Bid</th><th>Ask</th><th class="left" style="text-align:center">Strike</th><th>Ask</th><th>Bid</th><th>Δ</th><th>IV</th><th>Put OI</th></tr></thead><tbody>
          ${ks.map(k => { const C = by[k].C, P = by[k].P; const cs = side(C, "c"), ps = side(P, "p"); return `<tr class="${k === atm ? "atm" : ""}">${cs.join("")}<td class="k">${fmt(k)}</td>${[ps[4], ps[3], ps[2], ps[1], ps[0]].join("")}</tr>`; }).join("")}
          </tbody></table></div>`;
      } catch (e) { el.innerHTML = errorBox(e); }
    };
    load(); every(load, S().refreshSec);
  },
};

/* ---------- 7. Greeks & risk ---------- */
OSIT.pages.greeks = {
  title: "Greeks & risk analysis", group: "Analyse",
  render(v) {
    const r = S().report;
    v.innerHTML = `<h1>Greeks &amp; risk analysis</h1><p class="sub">Per-leg and portfolio Greeks from Black-Scholes using each leg's implied volatility, margin, costs and every risk check.</p><div id="gk"></div>`;
    const el = document.getElementById("gk");
    if (!r || r.error) { el.innerHTML = needSelection(); return; }
    const g = r.evaluation.greeks;
    el.innerHTML = `<section class="panel"><h3>Per leg (position = per-share × signed shares)</h3>${table([
      { h: "Leg", left: 1, f: x => legName({ ...x, contracts: x.qty / 100 }) }, { h: "Δ / share", f: x => fmt(x.per_share.delta, 3) },
      { h: "Position Δ", f: x => fmt(x.position.delta, 1) }, { h: "Γ", f: x => fmt(x.position.gamma, 3) },
      { h: "Θ $/day", f: x => signed(x.position.theta, 2) }, { h: "Vega $/pt", f: x => signed(x.position.vega, 2) }], g.legs)}
      <table style="margin-top:8px"><tbody>
      <tr><td>Options total</td><td>Δ ${fmt(g.options.delta, 1)}</td><td>Γ ${fmt(g.options.gamma, 3)}</td><td>Θ ${signed(g.options.theta, 2)}</td><td>Vega ${signed(g.options.vega, 2)}</td></tr>
      <tr><td>Futures</td><td>Δ ${fmt(g.futures.delta, 1)}</td><td>—</td><td>—</td><td>—</td></tr>
      <tr><td><strong>Net portfolio</strong></td><td><strong>Δ ${fmt(g.net.delta, 1)}</strong></td><td>Γ ${fmt(g.net.gamma, 3)}</td><td>Θ ${signed(g.net.theta, 2)}</td><td>Vega ${signed(g.net.vega, 2)}</td></tr></tbody></table></section>
      <div class="grid g2" style="margin-top:14px"><section class="panel"><h3>Margin estimate</h3>${table([{ h: "Group", left: 1, f: x => x.group === "C" ? "Calls" : "Puts" }, { h: "Type", left: 1, k: "type" }, { h: "Width", f: x => fmt(x.width) }, { h: "Requirement", f: x => money(x.requirement) }], r.evaluation.margin.options_detail)}
        <dl class="kv" style="margin-top:8px"><dt>Futures notional</dt><dd>${money(r.evaluation.margin.futures_notional)}</dd><dt>Futures margin</dt><dd>${money(r.evaluation.margin.futures)}</dd><dt>Total</dt><dd>${money(r.evaluation.margin.total)}</dd></dl>
        <p class="mut">Reg-T style: credit spreads hold width × size − credit; debit spreads hold the debit; futures hold notional ÷ leverage. Your broker's figure may differ.</p></section>
      <section class="panel"><h3>Risk checks</h3>${checksList(r.checks)}</section></div>`;
  },
};

/* ---------- 8. Expiry P&L analyzer ---------- */
OSIT.pages.expiry = {
  title: "Expiry P&L analyzer", group: "Analyse",
  render(v) {
    const r = S().report;
    v.innerHTML = `<h1>Expiry P&amp;L analyzer</h1><p class="sub">The PDF's target columns plus fixed-percentage scenarios. "Today" re-prices the options now with Black-Scholes; "expiry" uses intrinsic value only. Futures P&amp;L is computed separately and added.</p><div id="ex"></div>`;
    const el = document.getElementById("ex");
    if (!r || r.error) { el.innerHTML = needSelection(); return; }
    const t = r.evaluation.targets, ev = r.evaluation;
    el.innerHTML = `<section class="panel"><h3>PDF target columns <span class="tag conf">PDF confirmed formula</span></h3>${table([
        { h: "", left: 1, k: "n" }, { h: "Target price", f: x => fmt(x.p) }, { h: "Distance", f: x => fmt(x.d) }, { h: "Option P&L today", f: x => signed(x.ot) },
        { h: "Option P&L expiry", f: x => signed(x.oe) }, { h: "Futures P&L", f: x => signed(x.f) }, { h: "MM reserve", f: () => signed(t.mm_reserve) },
        { h: "Net today", f: x => signed(x.nt) }, { h: "Net expiry", f: x => signed(x.ne) }],
        [{ n: "Upside", p: t.up_target, d: t.up_distance, ot: t.up_option_today, oe: t.up_option_expiry, f: t.up_fut, nt: t.est_up_net_today, ne: t.est_up_net_expiry },
         { n: "Downside", p: t.down_target, d: t.down_distance, ot: t.down_option_today, oe: t.down_option_expiry, f: t.down_fut, nt: t.est_down_net_today, ne: t.est_down_net_expiry }])}</section>
      <section class="panel" style="margin-top:14px"><h3>Scenarios</h3>${table([
        { h: "Scenario", left: 1, k: "label" }, { h: "Price", f: x => fmt(x.S) }, { h: "Options today", f: x => signed(x.options_today) },
        { h: "Futures", f: x => signed(x.futures) }, { h: "Total today", f: x => signed(x.total_today) }, { h: "Options at expiry", f: x => signed(x.options_expiry) }, { h: "Total at expiry", f: x => signed(x.total_expiry) }], ev.scenarios)}</section>
      <div class="grid g3" style="margin-top:14px">
        <div class="panel metric"><span class="v">${ev.breakevens_expiry.map(x => fmt(x)).join(", ") || "—"}</span><span class="k">break-evens at expiry</span></div>
        <div class="panel metric"><span class="v">${ev.max.max_profit == null ? "Unbounded" : signed(ev.max.max_profit)}</span><span class="k">maximum profit (in ±50%: ${signed(ev.max.max_profit_in_range)})</span></div>
        <div class="panel metric"><span class="v">${ev.max.max_loss == null ? '<span class="neg">Unbounded</span>' : signed(ev.max.max_loss)}</span><span class="k">${esc(ev.max.note || "maximum loss")} (in ±50%: ${money(ev.max.max_loss_in_range)})</span></div>
      </div>
      <section class="panel" style="margin-top:14px"><h3>Expiry payoff</h3><div id="exChart"></div></section>`;
    drawPayoff(document.getElementById("exChart"), ev, t, r.data.chain_spot);
  },
};

const SRC = { "PDF": '<span class="tag conf">PDF rule</span>', "PDF-OBS": '<span class="tag inf">Observed in PDF</span>', "INTERP": '<span class="tag inf">Interpretation</span>', "RISK": '<span class="tag">Risk rule (added)</span>' , "USER+BACKTEST": '<span class="tag">Your rule, backtested</span>', "BACKTEST": '<span class="tag">Backtest</span>' };

function rec_note(r) {
  const c = (r.comparison || []).find(x => x.id === r.recommended);
  return (c && c.adopted_note) || "adopted from the backtest";
}

function decisionBlock(r) {
  const d = r.decision; if (!d) return "";
  const take = d.decision === "TAKE TRADE";
  return `<section class="panel decision ${take ? "take" : "skip"}"><div class="row" style="justify-content:space-between">
    <div><h3>A. Market view and decision <span class="tag conf">Adopted (best backtest P&amp;L): ${esc(r.recommended)} · ${esc(r.adopted && r.adopted.dist === "sigma" ? "old σ rule" : "current PDF rule")} · ${pct(r.params && r.params.hedge_factor, 0)} hedge</span></h3><p class="verdict">${take ? "Take trade" : "No trade"}</p><p>${esc(d.summary)}</p></div>
    <div class="mut">${esc(r.symbol)} ${esc(r.expiry)}, underlying ${fmt(r.data && r.data.chain_spot)}, ${r.market ? esc(r.market.trend.label.toLowerCase()) + ", ATM IV " + pct(r.market.atm_iv) + ", HV20 " + pct(r.market.hv20) : ""}</div></div>
    ${r.expiry_suggestion ? `<p class="row"><span>This expiry can't collect time decay the way your sheet's trades do. <strong>${esc(r.expiry_suggestion.expiry)}</strong> can (${esc(r.expiry_suggestion.legs.join("  "))}).</span>
      <button class="primary" onclick="OSIT.useExpiry('${esc(r.expiry_suggestion.expiry)}')">Use ${esc(r.expiry_suggestion.expiry)}</button></p>` : ""}
    ${table([{ h: "Check", left: 1, k: "name" }, { h: "Result", left: 1, f: g => g.pass ? '<span class="pos">Pass</span>' : g.hard ? '<span class="neg">Fail</span>' : '<span class="mut">Caution</span>' },
      { h: "Detail", left: 1, f: g => esc(g.detail) }, { h: "Source", left: 1, f: g => SRC[g.source] || esc(g.source) }], d.gates)}</section>`;
}

function ordersBlock(r) {
  const d = r.decision; if (!d || !d.orders) return "";
  const g = d.management;
  return `<section class="panel" style="margin-top:14px"><h3>F. Execution instructions ${d.decision === "TAKE TRADE" ? "" : '<span class="tag bad">Not recommended now</span>'}</h3>
    <ol class="steps">${d.orders.map(o => `<li>${esc(o.text)}${o.legs ? `<div class="mut" style="margin-top:4px">${o.legs.map(l => `${l.side} ${l.contracts} × ${l.strike}${l.kind} limit ${fmt(l.limit)} (bid ${fmt(l.bid)} / ask ${fmt(l.ask)})`).join("; ")}</div>` : ""}</li>`).join("")}</ol>
    <p class="mut">Analysis only: nothing is sent to a broker or exchange. Enter these orders yourself.</p></section>
  ${g ? `<section class="panel" style="margin-top:14px"><h3>G. Trade management</h3><dl class="kv">
    ${g.target_exit ? `<dt>Unwind at short strike ${SRC[g.target_exit.source] || ""}</dt><dd>${fmt(g.target_exit.levels.downside)} / ${fmt(g.target_exit.levels.upside)}</dd>` : ""}
    <dt>Take profit ${SRC[g.take_profit.source]}</dt><dd>${signed(g.take_profit.value)}</dd>
    <dt>Stop loss ${SRC[g.stop_loss.source]}</dt><dd>${signed(g.stop_loss.value)}</dd>
    <dt>Invalidation ${SRC[g.invalidation.source]}</dt><dd>${fmt(g.invalidation.levels.credit_wing)} / ${fmt(g.invalidation.levels.debit_short_strike)}</dd>
    <dt>Review by ${SRC[g.time.source]}</dt><dd>${fmt(g.time.review_after_days, 1)} days</dd></dl>
    <ul class="why" style="margin-top:8px">${["target_exit", "take_profit", "stop_loss", "invalidation", "time", "hedge", "no_averaging"].filter(k => g[k]).map(k => `<li>${esc(g[k].rule)} ${SRC[g[k].source] || ""}</li>`).join("")}</ul></section>` : ""}`;
}

/* ---------- PDF knowledge base ---------- */
OSIT.pages.rules = {
  title: "PDF strategy knowledge base", group: "Analyse",
  async render(v) {
    v.innerHTML = `<h1>PDF strategy knowledge base</h1><p class="sub">The rulebook rebuilt from all 78 pages, kept in four separate tiers so you can see what came from your sheet and what was added.</p><div id="kb"><span class="spin"></span></div>`;
    try {
      const j = await api("/api/pdf/rulebook"); const rb = j.rulebook;
      const sec = (title, tag, rows, ev) => `<section class="panel" style="margin-top:14px"><h3>${title} ${tag}</h3>${table([{ h: "Rule", left: 1, f: x => `<strong>${esc(x[0])}</strong>` }, { h: "Content", left: 1, f: x => `<span style="white-space:normal">${esc(x[1])}</span>` }].concat(ev ? [{ h: "Evidence", left: 1, f: x => `<span class="mut">${esc(x[2])}</span>` }] : []), rows)}</section>`;
      document.getElementById("kb").innerHTML = sec("1. Rules extracted from the PDF", SRC.PDF, rb.extracted, 1) + sec("2. Behaviour observed across the PDF's trades", SRC["PDF-OBS"], rb.observed, 1)
        + sec("3. My quantitative interpretation", SRC.INTERP, rb.interpretation) + sec("4. Risk-management improvements I added", SRC.RISK, rb.improvements)
        + `<section class="panel" style="margin-top:14px"><h3>How each ticker was traded in the PDF ${SRC["PDF-OBS"]}</h3>${table([
            { h: "Ticker", left: 1, f: x => `<strong>${esc(x[0])}</strong>` }, { h: "Rows", f: x => x[1].rows }, { h: "Bull / bear", f: x => `${x[1].bull_rows} / ${x[1].bear_rows}` },
            { h: "Up distance", f: x => pct(x[1].up_pct) }, { h: "Down distance", f: x => pct(x[1].down_pct) }, { h: "Days to expiry", f: x => fmt(x[1].dte, 0) },
            { h: "Basket distance", f: x => fmt(x[1].basket_distance, 1) }, { h: "MM reserve", f: x => money(x[1].mm_reserve) }, { h: "Investment", f: x => money(x[1].investment) }],
            Object.entries(j.ticker_profiles).sort())}<p class="mut">For these tickers the engine uses the ticker's own MM reserve, basket distance and typical investment, and flags it when today's bull/bear choice differs from how the PDF traded the name.</p></section>`
        + `<section class="panel" style="margin-top:14px"><h3>Not in the PDF</h3><p>The sheet has no written rule for choosing bull vs bear form, for when to exit, for stop-losses or for adjustments, and it doesn't use support/resistance or ATR. Where the engine needs those, it uses tiers 2–4 above and labels them.</p></section>`;
    } catch (e) { document.getElementById("kb").innerHTML = errorBox(e); }
  },
};

async function pdfFutHistory(sym) {
  try {
    const recs = (await api("/api/pdf/records")).records.filter(x => x.tkr === sym);
    const el = document.getElementById("futHist"); if (!el) return;
    if (!recs.length) { el.innerHTML = `<p class="mut" style="margin-top:12px">${esc(sym)} is not in the PDF, so there is no historical futures quantity to show either.</p>`; return; }
    el.innerHTML = `<section class="panel" style="margin-top:14px"><h3>Futures quantities the PDF used for ${esc(sym)} <span class="tag inf">History, not a recommendation</span></h3>
      <p class="mut">A current hedge needs the options chain: the PDF sizes futures from the option P&amp;L at both targets. These are the sheet's own trades.</p>${table([
      { h: "Page", f: x => x.page }, { h: "Date", left: 1, k: "date" }, { h: "Expiry", left: 1, k: "exp" }, { h: "Futures qty", f: x => `<strong>${qtyS(x.futq)}</strong>` },
      { h: "Entry", f: x => fmt(x.fute) }, { h: "Exit", f: x => fmt(x.futx) }, { h: "Investment", f: x => money(x.inv) },
      { h: "Legs", left: 1, f: x => x.legs.map(l => `${l.qty > 0 ? "+" : "−"}${Math.abs(l.qty)} ${l.strike}${l.type}`).join("  ") }], recs)}</section>`;
  } catch (e) { /* history is optional */ }
}

function sheetMatch(r) {
  const m = r.sheet_match; if (!m) return "";
  const f = (k, v) => /pct|inv|notional/.test(k) && !/fut_notional/.test(k) ? pct(v, 2) : fmt(v, 2);
  return `<section class="panel" style="margin-top:14px"><h3>How this compares with your sheet <span class="tag conf">${m.inside_iqr} of ${m.of} inside the PDF's middle 50%</span></h3>
    <p class="mut">Reference: ${esc(m.scope)}. ${esc(m.note)}</p>${table([
      { h: "Metric", left: 1, k: "label" }, { h: "PDF median", f: x => f(x.key, x.pdf_median) }, { h: "PDF middle 50%", f: x => `${f(x.key, x.pdf_p25)} to ${f(x.key, x.pdf_p75)}` },
      { h: "This trade", f: x => `<strong>${f(x.key, x.value)}</strong>` }, { h: "", f: x => x.in_iqr ? '<span class="pos">in range</span>' : '<span class="mut">outside</span>' }], m.rows)}</section>`;
}


function twoSidedBlock(r) {
  const x = r.max_two_sided;
  if (!x) return "";
  return `<section class="panel two-sided" style="margin-top:14px">
    <h3>★ Max profit in both directions ${x.same_as_recommended ? '<span class="tag conf">same legs as the strategy below</span>' : '<span class="tag">alternative to the strategy below</span>'}</h3>
    <div class="ts-grid">
      <div><span class="k">Four legs</span>
        <ol class="ts-legs">${x.legs_text.map(t => `<li>${esc(t)}</li>`).join("")}</ol></div>
      <div><span class="k">Futures quantity</span>
        <span class="v ${x.futures_qty < 0 ? "neg" : "pos"}">${x.futures_side} ${fmt(Math.abs(x.futures_qty), 0)}</span>
        <span class="mut">${esc(x.futures_symbol || "")} at ${fmt(x.futures_price, 3)}</span></div>
      <div><span class="k">Profit at up target ${fmt(x.up_target)} (+${pct(x.up_pct, 1)})</span><span class="v">${signed(x.up_net_expiry)}</span>
        <span class="mut">today if hit now: ${signed(x.up_net_today)}</span></div>
      <div><span class="k">Profit at down target ${fmt(x.down_target)} (−${pct(x.down_pct, 1)})</span><span class="v">${signed(x.down_net_expiry)}</span>
        <span class="mut">today if hit now: ${signed(x.down_net_today)}</span></div>
    </div>
    <p class="mut">At expiry, after ${money(x.costs_roundtrip)} round-trip costs. Margin ${money(x.margin)}, theta ${signed(x.theta_day)}/day. ${esc(x.rule)}</p>
  </section>`;
}


function mlLine(r, id) {
  const ml = r.ml || {}, s = ml.summary || {}, p = (ml.predictions || {})[id];
  if (!s.available) return `<p class="mut">ML win probability: ${esc(s.note || "not available")}</p>`;
  const tested = `walk-forward AUC ${fmt(s.gate.auc, 2)} vs 0.50 random`;
  if (!s.enabled) return `<p class="mut">ML model is <strong>off</strong>: it failed its out-of-sample test (${tested}; ML P&L ${signed(s.gate.best_ml_total)} vs baseline ${signed(s.gate.best_baseline_total)}).${p != null ? ` Its estimate would be ${pct(p, 0)} — not used.` : ""}</p>`;
  return p == null ? "" : `<p><strong>ML win probability: ${pct(p, 0)}</strong> <span class="mut">(${tested}; trained on model-priced backtest)</span></p>`;
}

function pickCard(x, title, why, cls, hi, r) {
  if (!x) return "";
  return `<section class="panel pick ${cls}">
    <h3>${title} <span class="tag">${esc(x.id)} · ${esc(x.label)}</span></h3>
    <div class="ts-grid">
      <div><span class="k">Four legs</span><ol class="ts-legs">${x.legs.map(l => `<li>${esc(l.replace("+", "BUY ").replace("−", "SELL "))}</li>`).join("")}</ol></div>
      <div><span class="k">Futures quantity</span><span class="v ${x.futures_qty < 0 ? "neg" : "pos"}">${x.futures_qty < 0 ? "SHORT" : "LONG"} ${fmt(Math.abs(x.futures_qty), 0)}</span>
        <span class="mut">${hi ? esc(hi.symbol) : ""}</span></div>
      <div><span class="k">Profit at up / down target (expiry)</span><span class="v">${signed(x.up_expiry_net)} / ${signed(x.down_expiry_net)}</span>
        <span class="mut">if hit today: ${signed(x.up_today_net)} / ${signed(x.down_today_net)}</span></div>
      <div><span class="k">Worst within ±2σ · capital</span><span class="v">${signed(x.loss_within_2sigma)}</span>
        <span class="mut">${money(x.capital_required)} · θ ${signed(x.greeks.theta, 2)}/day · score ${fmt(x.score, 2)}</span></div>
    </div>
    ${r ? btLine(r, x.id) : ""}
    ${r ? mlLine(r, x.id) : ""}
    <p class="mut">${why}</p>
  </section>`;
}

function picksBlock(r) {
  const c = r.comparison || [], pk = r.picks || {}, ad = r.adopted || {};
  const z = c.find(x => x.id === r.recommended), a = c.find(x => x.id === pk.best_score), b = c.find(x => x.id === pk.max_both_directions);
  if (!z && !a && !b) return "";
  const warn = x => x && Math.min(x.up_expiry_net, x.down_expiry_net) <= 0 ? '<p class="neg">Not profitable at both targets with today\'s prices — do not trade this setup.</p>' : "";
  const rule = ad.dist === "sigma" ? "old σ distance rule" : "current PDF distance rule";
  const zWhy = `Adopted automatically: best total P&amp;L in the 52-week backtest across old and current rules on the same data (${esc(String(ad.key || r.recommended))}, ${rule}: ${signed(ad.total)}, max drawdown ${signed(ad.max_drawdown)}).${ad.total > 0 ? "" : " No variant was profitable — this is the least-bad one."}`;
  const mlc = c.find(x => x.id === pk.ml), ms = ((r.ml || {}).summary) || {};
  const mlWhy = mlc ? `The candidate model (${esc(ms.champion || "")}) scored the top ${12} PDF-valid structures on today's market and picked the one most likely to profit: ${pct(mlc.ml_p, 0)}. ` +
    (ms.enabled ? "It passed its out-of-sample gate, so this is the adopted recommendation." : `It has <strong>not</strong> passed its out-of-sample gate yet (AUC ${fmt((ms.gate || {}).auc, 2)}), so it is shown for reference only.`) : "";
  const ml2c = c.find(x => x.id === pk.ml2), m2 = r.ml2 || {};
  const ml2Why = ml2c ? `New 5-model ensemble (ExtraTrees, LightGBM, XGBoost, CatBoost, logistic) scored the top 12 PDF-valid structures: ${esc(ml2c.ml_note || "")} ` +
    (m2.enabled ? `It beat the previous model out of sample, so it is adopted${m2.scope === "all" ? "" : " for your own tickers"}.` : "It has not beaten the previous model on every check yet, so it is shown for comparison only.") +
    ` See <a href="#compare">Strategy comparison → Previous vs new ML</a>.` : "";
  const pdfc = c.find(x => x.id === "A");
  const pr = r.pdf_record || {}, inPdf = (pr.tickers || []).includes(r.symbol);
  const pdfWhy = "Built strictly from your PDF's rules: strike distances by days to expiry, the PDF ranking, and the PDF futures hedge. " +
    (inPdf ? `${esc(r.symbol)} is in your PDF, so its own distance factor is used.` : `${esc(r.symbol || "This ticker")} is not in your PDF, so the distance fit from all 79 PDF trades is used.`);
  const also = [a, b].filter((x, i, arr) => x && (!z || x.id !== z.id) && (!pdfc || x.id !== pdfc.id) && arr.findIndex(y => y && y.id === x.id) === i);
  const shown = [pdfc, z, ...also, mlc && (!z || mlc.id !== z.id) ? mlc : null, ml2c && (!z || ml2c.id !== z.id) ? ml2c : null]
    .filter((x, i, arr) => x && arr.findIndex(y => y && y.id === x.id) === i);
  const best = bestOverall(r, shown);
  const T = (x, t) => (best && x && x.id === best.id ? `<span class="gold-stars" aria-label="best">★</span> Best overall · ` : "") + t;
  const C = (x, cls) => cls + (best && x && x.id === best.id ? " pdf-gold" : "");
  const W = x => best && x && x.id === best.id ? `<strong>${esc(best.why)}</strong> ` : "";
  return `<div class="picks">
    ${best ? `<p class="mut">★ marks the best of these suggestions overall: only cards that profit at both targets qualify; they are ranked on 52-week backtest P&amp;L, score and ML win probability (same model for every card), ranks added up. Not a guarantee — prices are delayed; decide on live quotes.</p>` : ""}
    ${pdfc && z && pdfc.id === z.id
      ? warn(z) + pickCard(z, T(z, "PDF version · Adopted — best backtest P&amp;L"), W(z) + pdfWhy + " It is also the adopted pick: " + zWhy, C(z, "pick-a"), r.hedge_instrument, r)
      : warn(pdfc) + pickCard(pdfc, T(pdfc, "PDF version"), W(pdfc) + pdfWhy, C(pdfc, "pick-b"), r.hedge_instrument, r) + warn(z) + pickCard(z, T(z, "Adopted — best backtest P&amp;L"), W(z) + zWhy, C(z, "pick-a"), r.hedge_instrument, r)}
    ${also.map(x => pickCard(x, T(x, x === a ? "Also shown — Best score today" : "Also shown — Max profit in both directions today"),
      W(x) + (x === a ? "Highest score in today's comparison (weaker-target profit plus half the worst loss within ±2σ, per dollar of capital)." :
      "Largest profit at whichever target pays less (at expiry, after costs), among candidates that meet every PDF rule."), C(x, "pick-b"), r.hedge_instrument, r)).join("")}
    ${mlc && (!z || mlc.id !== z.id) ? pickCard(mlc, T(mlc, "ML pick — 4 legs + futures"), W(mlc) + mlWhy, C(mlc, "pick-b"), r.hedge_instrument, r) : ""}
    ${ml2c && (!z || ml2c.id !== z.id) ? pickCard(ml2c, T(ml2c, `ML v2 pick — 4 legs + futures ${ml2c.ml_trade ? '<span class="tag conf">trade</span>' : '<span class="tag bad">skip this week</span>'}`), W(ml2c) + ml2Why, C(ml2c, "pick-b"), r.hedge_instrument, r) : ""}
    <p class="mut">Sections A–H below analyse variant A (the PDF-ranked legs); every variant is on <a href="#compare">Strategy comparison</a>. Prices are not live: decide only on live quotes.</p>
  </div>`;
}

// Best of the shown suggestions: rank each card on backtest P&L, score and ML win probability, add the ranks.
function cardBacktest(r, x) {
  const rows = ((r.adopted || {}).candidates) || [], dist = (r.adopted || {}).dist;
  const pre = dist === "sigma" ? "old:" : "";
  const want = x.id === r.recommended ? String((r.adopted || {}).key || "") : null;
  const row = (want && rows.find(k => k.key === want)) || rows.find(k => k.key === pre + x.id) ||
    rows.find(k => k.key.startsWith(pre + x.id + "@")) || rows.find(k => k.key === x.id || k.key.startsWith(x.id + "@"));
  return row ? { total: row.total, win_rate: row.win_rate } : null;
}
function cardProb(r, x) {
  const p = (((r.ml || {}).predictions) || {})[x.id];
  return p != null ? p : (x.ml_p != null ? x.ml_p : null);
}
function bestOverall(r, cards) {
  // only cards that profit at BOTH targets (up and down, at expiry after costs) can be starred
  const both = (cards || []).filter(x => isNum(x.up_expiry_net) && isNum(x.down_expiry_net) && Math.min(x.up_expiry_net, x.down_expiry_net) > 0);
  if (!both.length || (cards || []).length < 2) return null;
  const m = both.map(x => ({ x, bt: cardBacktest(r, x), sc: isNum(x.score) ? x.score : null, p: cardProb(r, x) }));
  const rank = key => {
    const have = m.filter(o => o[key] != null).sort((u, v) => v[key] - u[key]);
    const avg = (have.length + 1 + m.length) / 2;  // missing value -> middle rank, neither rewarded nor punished hard
    m.forEach(o => { o["r_" + key] = o[key] != null ? have.indexOf(o) + 1 : avg; });
  };
  m.forEach(o => { o.btv = o.bt ? o.bt.total : null; });
  rank("btv"); rank("sc"); rank("p");
  m.forEach(o => { o.sum = o.r_btv + o.r_sc + o.r_p; });
  m.sort((u, v) => u.sum - v.sum || (v.p ?? -1) - (u.p ?? -1) || (v.sc ?? -1e9) - (u.sc ?? -1e9));
  const w = m[0];
  const bits = [w.bt ? `backtest ${signed(w.bt.total)} (#${w.r_btv})` : "no backtest for this card",
                w.sc != null ? `score ${fmt(w.sc, 2)} (#${w.r_sc})` : "", w.p != null ? `win probability ${pct(w.p, 0)} (#${w.r_p})` : ""].filter(Boolean);
  return { id: w.x.id, why: `★ Best overall of ${m.length} suggestion${m.length > 1 ? "s" : ""} that profit at both targets (of ${cards.length} shown): ${bits.join(", ")}.` };
}

function pdfStrategyPanel(r) {
  const p = r.pdf_record; if (!p) return "";
  const t = p.this_ticker, rp = p.replay || {}, all = rp.all, op = rp.open_only, cr = rp.closed_replayed;
  return `<section class="panel pdf-gold" style="margin-bottom:14px">
    <h3><span class="gold-stars" aria-label="three stars">★★★</span> PDF strategy — real booked trades</h3>
    <div class="grid g4">
      <div class="metric panel"><span class="v pos">${signed(p.booked_total)}</span><span class="k">Booked profit on ${p.closed} closed trades (${p.first} to ${p.last})</span></div>
      <div class="metric panel"><span class="v">${p.winners}/${p.closed}</span><span class="k">Closed trades in profit</span></div>
      <div class="metric panel"><span class="v">${signed(p.avg_booked)}</span><span class="k">Average per closed trade (${pct(p.return_per_trade, 1)} of investment)</span></div>
      <div class="metric panel"><span class="v">${t ? signed(t.booked_total) : "—"}</span><span class="k">${t ? `${esc(r.symbol || "")}: ${t.closed} closed, ${t.open} open` : "This ticker"}</span></div>
    </div>
    <p class="mut">Best recorded results of any approach in the terminal. ${p.open} of ${p.trades} trades have no closing result in the PDF.</p>
    ${all ? `<h3 style="margin-top:10px">All ${all.trades} PDF setups replayed on the real price path (same engine and exit rule as the backtest)</h3>
    ${table([{ h: "", left: 1, f: x => x.n }, { h: "Trades", f: x => fmt(x.s.trades, 0) }, { h: "Total P&L", f: x => signed(x.s.total) },
      { h: "Win rate", f: x => pct(x.s.win_rate, 0) }, { h: "Max drawdown", f: x => signed(x.s.max_drawdown) }],
      [{ n: "All setups, replayed", s: all }, op && { n: "Open in PDF, replayed", s: op }, cr && { n: "Closed, replayed", s: cr },
       rp.closed_pdf_recorded && { n: "Closed, booked in PDF (real)", s: rp.closed_pdf_recorded }].filter(Boolean))}
    <p class="mut">The replay uses the PDF's own legs, entry prices and futures, but models the exit at a short-strike touch or expiry. Booked trades were closed earlier at real prices, so the gap between the last two rows shows what real execution added.</p>` : ""}
  </section>`;
}

function pdfScanCard(x) {
  const head = `<a href="#strategy" data-sym="${esc(x.symbol)}" data-exp="${esc(x.expiry || "")}">${esc(x.symbol)}</a> · ${esc(x.expiry || "")}` +
    ` <span class="tag">${x.in_pdf ? "in your PDF" : "not in PDF — PDF rules applied"}</span>` +
    (x.decision ? ` <span class="tag ${x.decision === "TAKE TRADE" ? "conf" : "bad"}">${esc(x.decision)}</span>` : "") + (x.realtime === false ? ' <span class="tag">prices not live</span>' : "");
  if (!x.cards || !x.cards.length) return `<section class="panel" style="margin-bottom:10px"><h3>${head}</h3><p class="neg">${esc(x.error || "No candidate met the PDF rules with usable quotes.")}</p></section>`;
  const pdf = x.cards.find(c => c.role === "pdf"), others = x.cards.filter(c => c.role !== "pdf");
  const role = { adopted: "Adopted (best backtest P&amp;L)", best_score: "Best score", max_both: "Max profit both ways", ml: "ML pick (reference)" };
  const legs = c => (c.legs || []).map(l => esc(l.replace("+", "BUY ").replace("−", "SELL "))).join(" · ");
  const seen = new Set(pdf ? [pdf.id] : []);
  const rows = others.filter(c => !seen.has(c.id + c.role) && (seen.add(c.id + c.role), true)).map(c => ({ ...c, same: pdf && c.id === pdf.id }));
  return `<section class="panel pdf-gold" style="margin-bottom:10px">
    <h3>${head}</h3>
    ${pdf ? `<p><span class="gold-stars" aria-label="three stars">★★★</span> <strong>PDF version</strong>: ${legs(pdf)} · futures <strong>${fmt(pdf.futures_qty, 0)}</strong>
      · up ${signed(pdf.up)} / down ${signed(pdf.dn)} at expiry · capital ${signed(pdf.capital)}
      <span class="mut">(short call +${pct(pdf.short_call_pct, 1)}, short put −${pct(pdf.short_put_pct, 1)} from spot)</span></p>` : ""}
    ${rows.length ? table([{ h: "Card", left: 1, f: c => role[c.role] || c.role }, { h: "Four legs", left: 1, f: c => c.same ? '<span class="mut">same as PDF version</span>' : legs(c) },
      { h: "Futures", f: c => fmt(c.futures_qty, 0) }, { h: "Up at expiry", f: c => signed(c.up) }, { h: "Down at expiry", f: c => signed(c.dn) },
      { h: "ML p", f: c => c.ml_p != null ? pct(c.ml_p, 0) : "—" }], rows) : ""}
  </section>`;
}

function provState(x) {
  if (x.ok) return '<span class="pos">ok</span>';
  const m = (x.message || "").toLowerCase();
  if (/no api key|no token|not configured|no key/.test(m)) return '<span class="mut">not set up</span>';
  if (/not needed/.test(m)) return '<span class="mut">not needed</span>';
  if (/quota used up|monthly request limit|quota_exceeded/.test(m)) { const r = (x.message || "").match(/resets ([^;.)]+)/); return `<span class="mut">free quota used up${r ? " (resets " + esc(r[1]) + ")" : ""}</span>`; }
  if (/market is closed/.test(m)) return '<span class="mut">market closed — quotes from 8:00 PM IST</span>';
  if (/servers are down|outage/.test(m)) return '<span class="neg">provider outage</span>';
  if (/plan does not include|don't have access|not entitled|premium/.test(m)) return '<span class="mut">not on your plan</span>';
  if (/refus|blocks this server/.test(m)) return '<span class="mut">blocked for cloud servers</span>';
  return '<span class="neg">failed</span>';
}
function provRank(x) { const s = provState(x); return s.includes("ok") ? 0 : s.includes("failed") ? 1 : 2; }

function btLine(r, id) {
  const b = r.bt_per_ticker; if (!b || !["A", "M"].includes(id)) return "";
  const row = b.rows.find(x => x.ticker === r.symbol), s = row && (id === "A" ? row.pdf : row.m);
  if (!s) return `<p class="mut">52-week backtest: ${esc(r.symbol || "")} isn't in the backtest list yet.</p>`;
  return `<p><span class="k">52-week backtest on ${esc(r.symbol)}:</span> ${signed(s.total)} · win rate ${pct(s.win_rate, 0)} · ${s.trades} trades · max drawdown ${signed(s.max_drawdown)}</p>`;
}
