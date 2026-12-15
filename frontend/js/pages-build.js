/* Build group: Four-Leg Options Builder, Futures Hedge Calculator, Payoff Simulator, Strategy Comparison */

/* ---------- 4. Four-leg builder ---------- */
OSIT.pages.builder = {
  title: "Four-leg options builder", group: "Build",
  async render(v) {
    const r = S().report;
    v.innerHTML = `<h1>Four-leg options builder</h1><p class="sub">The four legs the engine picked, why each one was picked, and the live quote behind it. The top alternatives it ranked are listed underneath.</p><div id="bd"></div>`;
    const el = document.getElementById("bd");
    if (!r || r.error) { el.innerHTML = needSelection(); return; }
    const rules = r.recommendation.pdf_rules_applied;
    el.innerHTML = `<section class="panel"><h3>Legs</h3>${legsTable(r.legs)}
      <div class="row" style="margin-top:10px"><button id="edit" class="primary">Edit these legs in the payoff simulator</button></div></section>
      <section class="panel" style="margin-top:14px"><h3>Why these strikes and quantities</h3><ul class="why">${Object.entries(r.why).map(([k, x]) => `<li><strong>${esc(k)}</strong>: ${esc(x)}</li>`).join("")}</ul></section>
      <section class="panel" style="margin-top:14px"><h3>Rules applied</h3>${table([
        { h: "Rule", left: 1, f: x => esc(x[0].replaceAll("_", " ")) }, { h: "Value", left: 1, f: x => esc(JSON.stringify(x[1].value)) },
        { h: "Source", left: 1, f: x => tagFor(x[1].status) }, { h: "Evidence", left: 1, f: x => `<span class="mut">${esc(x[1].evidence)}</span>` }], Object.entries(rules))}</section>
      <section class="panel" style="margin-top:14px"><h3>Top ranked candidates (${r.candidates_evaluated} evaluated)</h3>${table([
        { h: "#", f: x => r.top_candidates.indexOf(x) + 1 }, { h: "Form", left: 1, f: x => x.direction === "BULL" ? "Bull" : "Bear" },
        { h: "Legs (per unit)", left: 1, f: x => esc(x.legs.join("  ")) }, { h: "Score", f: x => fmt(x.score, 2) },
        { h: "Up target net", f: x => signed(x.eUE) }, { h: "Down target net", f: x => signed(x.eDE) },
        { h: "Net premium", f: x => signed(x.net_premium) }, { h: "Futures / unit", f: x => fmt(x.F_unit, 1) }], r.top_candidates)}
        <p class="mut">Per unit = 1 debit contract and 2 credit contracts, before the hedge is rounded and the trade is sized to capital.</p></section>`;
    document.getElementById("edit").onclick = () => { S().sim = null; location.hash = "#simulator"; };
  },
};

/* ---------- 5. Futures hedge calculator ---------- */
OSIT.pages.hedge = {
  title: "Futures hedge calculator", group: "Build",
  async render(v) {
    const r = S().report;
    v.innerHTML = `<h1>Futures hedge calculator</h1><p class="sub">Every step from leg deltas to the final futures quantity, so the number can be checked by hand. Venues are looked up live for the ticker; none are invented.</p><div id="hg"></div>`;
    const el = document.getElementById("hg");
    if (!r || r.error) { el.innerHTML = needSelection(); return; }
    const h = r.hedge, hv = r.hedge_venues;
    const step = s => {
      let body = "";
      if (s.detail && Array.isArray(s.detail)) body = table([{ h: "Leg", left: 1, k: "leg" }, { h: "IV", f: x => pct(x.iv) }, { h: "Δ / share", f: x => fmt(x.delta_per_share, 4) }, { h: "Shares", f: x => qtyS(x.qty_shares) }, { h: "Position Δ", f: x => fmt(x.position_delta, 2) }], s.detail);
      else if (s.pdf_rule) body = `<p><span class="formula">${esc(s.pdf_rule.formula)}</span> ${tagFor("CONFIRMED")}</p>
        <p>= 0.95 × (${fmt(s.pdf_rule.inputs.down_option_today, 2)} − ${fmt(s.pdf_rule.inputs.up_option_today, 2)}) / (${fmt(s.pdf_rule.inputs.up_distance, 2)} + ${fmt(s.pdf_rule.inputs.down_distance, 2)}) = <strong>${fmt(s.pdf_rule.value, 2)}</strong></p>
        <p>Delta-neutral alternative: <span class="formula">${esc(s.delta_neutral.formula)}</span> = <strong>${fmt(s.delta_neutral.value, 2)}</strong></p>`;
      else body = `<p><strong>${isNum(s.value) ? fmt(s.value, 2) : esc(s.value)}</strong> ${s.formula ? `<span class="formula">${esc(s.formula)}</span>` : ""} ${s.detail ? `<span class="mut">${esc(s.detail)}</span>` : ""}</p>`;
      return `<li><h3>${esc(s.title)}</h3>${body}</li>`;
    };
    el.innerHTML = `<section class="panel"><ol class="steps">${h.steps.map(step).join("")}</ol></section>
      <section class="panel" style="margin-top:14px"><h3>Try another hedge size</h3>
        <div class="row"><label>Method <select id="hm"><option value="pdf">PDF rule (0.95 × balance)</option><option value="delta">Delta-neutral</option></select></label>
        <label>Scale <input id="hs" type="number" step="0.05" value="1" style="width:80px"></label><span id="hout"></span></div>
        <p class="mut">Net delta = options delta ${fmt(h.options_delta, 1)} + futures qty. Rounding follows the PDF (toward zero, 5-share steps) and the venue lot size.</p></section>
      <section class="panel" style="margin-top:14px"><h3>Hedge venues for ${esc(r.symbol)}</h3>
        ${hv.instruments.length ? table([{ h: "Venue", left: 1, k: "venue" }, { h: "Symbol", left: 1, k: "symbol" }, { h: "Live price", f: x => fmt(x.price, 3) }, { h: "Bid / ask", f: x => x.bid ? `${fmt(x.bid, 3)} / ${fmt(x.ask, 3)}` : "—" },
          { h: "Mark", f: x => fmt(x.mark, 3) }, { h: "Basis", f: x => fmt(x.basis) },
          { h: "Funding / interval", f: x => isNum(x.funding_rate) ? (x.funding_rate * 100).toFixed(4) + "% / " + x.funding_interval_h + "h" : "—" }, { h: "Funding APR", f: x => pct(x.funding_apr) },
          { h: "Open interest", f: x => fmt(x.open_interest, 0) }, { h: "Max leverage", f: x => fmt(x.max_leverage, 0) }, { h: "Lot", f: x => fmt(x.lot_step, 4) }, { h: "Price source", left: 1, f: x => `<span class="mut">${esc(x.price_source || "")}</span>` }], hv.instruments)
          + (hv.hyperliquid_listed ? "" : `<p class="neg">Hyperliquid has no market for ${esc(r.symbol)}; the hedge uses ${esc(hv.instruments[0].venue)} instead.</p>`)
          : `<div class="err-box"><strong>No listed perpetual or future was found for ${esc(r.symbol)}.</strong> The options legs are still valid, but the futures hedge cannot be executed. Checked: ${esc(hv.checked.join(", "))}.</div>`}
        ${hv.rejected.length ? `<details style="margin-top:8px"><summary>${hv.rejected.length} rejected match(es)</summary>${table([{ h: "Venue", left: 1, k: "venue" }, { h: "Symbol", left: 1, k: "symbol" }, { h: "Reason", left: 1, k: "reject_reason" }], hv.rejected)}</details>` : ""}
        ${Object.keys(hv.errors || {}).length ? `<p class="neg">Venue errors: ${esc(JSON.stringify(hv.errors))}</p>` : ""}</section>`;
    const lot = (r.hedge_instrument && r.hedge_instrument.lot_step) || 1;
    const upd = () => {
      const m = document.getElementById("hm").value, sc = +document.getElementById("hs").value || 1;
      let q = (m === "pdf" ? h.pdf_qty_raw : h.delta_neutral_qty) * sc;
      const st = Math.abs(q) >= 20 ? 5 : 1; q = Math.sign(q) * Math.floor(Math.abs(q) / st + 1e-9) * st; q = Math.sign(q) * Math.floor(Math.abs(q) / lot + 1e-9) * lot;
      document.getElementById("hout").innerHTML = `Futures <strong>${q > 0 ? "LONG" : "SHORT"} ${fmt(Math.abs(q), 2)}</strong>, net delta <strong>${fmt(h.options_delta + q, 1)}</strong> sh (${money((h.options_delta + q) * r.data.chain_spot * 0.01)} per 1% move)`;
    };
    document.getElementById("hm").onchange = upd; document.getElementById("hs").oninput = upd; upd();
  },
};

/* ---------- 9. Payoff simulator ---------- */
OSIT.pages.simulator = {
  title: "Payoff simulator", group: "Build",
  render(v) {
    const r = S().report;
    v.innerHTML = `<h1>Payoff simulator</h1><p class="sub">Change strikes, quantities, premiums, the futures leg or the expiry. Greeks, break-evens, risk and P&amp;L are recalculated on the server with live implied volatilities.</p><div id="sm"></div>`;
    const el = document.getElementById("sm");
    if (!S().symbol || !S().expiry) { el.innerHTML = needSelection(); return; }
    if (!S().sim) {
      S().sim = r && !r.error ? { expiry: r.expiry, legs: r.legs.map(l => ({ kind: l.kind, strike: l.strike, qty: l.qty, entry: +l.entry.toFixed(4) })), futures_qty: r.hedge.qty, futures_entry: +r.futures_price.toFixed(2), days_forward: 0 }
        : { expiry: S().expiry, legs: [], futures_qty: 0, futures_entry: "", days_forward: 0 };
    }
    const sim = S().sim;
    const rowsHtml = () => sim.legs.map((l, i) => `<tr>
      <td><select data-i="${i}" data-k="kind"><option ${l.kind === "C" ? "selected" : ""} value="C">Call</option><option ${l.kind === "P" ? "selected" : ""} value="P">Put</option></select></td>
      <td><input data-i="${i}" data-k="strike" type="number" step="0.5" value="${l.strike}" style="width:80px"></td>
      <td><select data-i="${i}" data-k="side"><option value="1" ${l.qty > 0 ? "selected" : ""}>Buy</option><option value="-1" ${l.qty < 0 ? "selected" : ""}>Sell</option></select></td>
      <td><input data-i="${i}" data-k="contracts" type="number" min="1" step="1" value="${Math.abs(l.qty) / 100}" style="width:56px"></td>
      <td><input data-i="${i}" data-k="entry" type="number" step="0.01" placeholder="live mid" value="${l.entry ?? ""}" style="width:80px"></td>
      <td><button data-del="${i}" class="ghost" aria-label="Remove leg">Remove</button></td></tr>`).join("");
    el.innerHTML = `<div class="grid sim-top"><section class="panel"><h3>Option legs</h3>
      <div class="tablewrap"><table class="sim-legs"><thead><tr><th class="left">Type</th><th>Strike</th><th class="left">Side</th><th>Contracts</th><th>Premium</th><th></th></tr></thead><tbody id="simRows">${rowsHtml()}</tbody></table></div>
      <div class="row" style="margin-top:8px"><button id="addLeg">Add leg</button><button id="reset" class="ghost">Reset to generated strategy</button></div></section>
      <section class="panel"><h3>Futures and timing</h3><div class="form">
        <div class="field"><label for="fdir">Futures direction</label><select id="fdir"><option value="1" ${sim.futures_qty >= 0 ? "selected" : ""}>Long</option><option value="-1" ${sim.futures_qty < 0 ? "selected" : ""}>Short</option></select></div>
        <div class="field"><label for="fq">Futures quantity (shares)</label><input id="fq" type="number" step="1" min="0" value="${Math.abs(sim.futures_qty)}"></div>
        <div class="field"><label for="fe">Futures entry</label><input id="fe" type="number" step="0.01" value="${sim.futures_entry}"></div>
        <div class="field"><label for="sexp">Expiry</label><select id="sexp">${S().expirations.map(e => `<option ${e === sim.expiry ? "selected" : ""}>${e}</option>`).join("")}</select></div>
        <div class="field"><label for="dfw">Days forward (today curve)</label><input id="dfw" type="number" min="0" step="1" value="${sim.days_forward}"></div>
      </div><div class="row" style="margin-top:10px"><button class="primary" id="recalc">Recalculate</button></div></section></div>
      <div id="simOut" style="margin-top:14px"></div>`;
    const tb = document.getElementById("simRows");
    tb.addEventListener("change", e => {
      const i = +e.target.dataset.i, k = e.target.dataset.k; if (isNaN(i)) return; const l = sim.legs[i];
      if (k === "kind") l.kind = e.target.value; else if (k === "strike") l.strike = +e.target.value;
      else if (k === "side") l.qty = Math.abs(l.qty) * +e.target.value; else if (k === "contracts") l.qty = Math.sign(l.qty || 1) * Math.max(1, Math.round(+e.target.value)) * 100;
      else if (k === "entry") l.entry = e.target.value === "" ? null : +e.target.value;
      calc();
    });
    tb.addEventListener("click", e => { if (e.target.dataset.del != null) { sim.legs.splice(+e.target.dataset.del, 1); tb.innerHTML = rowsHtml(); calc(); } });
    document.getElementById("addLeg").onclick = () => { sim.legs.push({ kind: "C", strike: Math.round((S().report?.data?.chain_spot) || 100), qty: 100, entry: null }); tb.innerHTML = rowsHtml(); };
    document.getElementById("reset").onclick = () => { S().sim = null; OSIT.pages.simulator.render(v); };
    const readF = () => { sim.futures_qty = (+document.getElementById("fq").value || 0) * +document.getElementById("fdir").value; sim.futures_entry = document.getElementById("fe").value; sim.expiry = document.getElementById("sexp").value; sim.days_forward = +document.getElementById("dfw").value || 0; };
    ["fdir", "fq", "fe", "sexp", "dfw"].forEach(id => document.getElementById(id).onchange = () => { readF(); calc(); });
    document.getElementById("recalc").onclick = () => { readF(); calc(); };
    let seq = 0;
    async function calc() {
      const out = document.getElementById("simOut"); const my = ++seq;
      if (!sim.legs.length) { out.innerHTML = `<div class="empty">Add at least one leg.</div>`; return; }
      out.style.opacity = .6;
      try {
        const j = await api("/api/strategy/evaluate", { method: "POST", body: { symbol: S().symbol, expiry: sim.expiry, legs: sim.legs, futures_qty: sim.futures_qty, futures_entry: sim.futures_entry || null, days_forward: sim.days_forward, ...S().opts } });
        if (my !== seq) return;
        sim.legs.forEach((l, i) => { if (l.entry == null && j.legs[i]) l.entry = +j.legs[i].entry.toFixed(4); });
        const ev = j.evaluation, t = ev.targets, g = ev.greeks.net;
        out.innerHTML = `<div class="grid g4">
          <div class="panel metric"><span class="v">${signed(ev.net_premium_mid)}</span><span class="k">net premium at mid (bid/ask ${money(ev.net_premium_natural)})</span></div>
          <div class="panel metric"><span class="v">Δ ${fmt(g.delta, 1)}  Θ ${money(g.theta, 2)}</span><span class="k">net delta (sh) and theta ($/day)</span></div>
          <div class="panel metric"><span class="v">${ev.breakevens_expiry.map(x => fmt(x)).join(", ") || "—"}</span><span class="k">break-evens at expiry</span></div>
          <div class="panel metric"><span class="v">${ev.max.max_loss == null ? '<span class="neg">Unbounded</span>' : signed(ev.max.max_loss)}</span><span class="k">max loss at expiry; margin ${money(ev.margin.total)}</span></div></div>
          <section class="panel" style="margin-top:14px"><h3>Expiry payoff and today's mark-to-model ${feedTag(j.realtime)}</h3><div id="simChart"></div></section>
          <div class="grid g2" style="margin-top:14px"><section class="panel"><h3>Scenarios</h3>${table([{ h: "Scenario", left: 1, k: "label" }, { h: "Price", f: x => fmt(x.S) }, { h: "Total today", f: x => signed(x.total_today) }, { h: "Total expiry", f: x => signed(x.total_expiry) }], ev.scenarios)}</section>
          <section class="panel"><h3>Checks</h3>${checksList(j.checks)}</section></div>`;
        drawPayoff(document.getElementById("simChart"), ev, t, j.spot);
      } catch (e) { out.innerHTML = errorBox(e); }
      out.style.opacity = 1;
    }
    calc();
  },
};

/* ---------- 10. Strategy comparison ---------- */
OSIT.pages.compare = {
  title: "Strategy comparison", group: "Build",
  render(v) {
    const r = S().report;
    v.innerHTML = `<h1>Strategy comparison</h1><p class="sub">The PDF configuration against alternative strikes, quantities and hedge ratios, scored on downside as well as profit.</p><div id="cp"></div>`;
    const el = document.getElementById("cp");
    if (!r || r.error) { el.innerHTML = needSelection(); return; }
    const c = r.comparison;
    const best = c.find(x => x.id === (r.picks || {}).best_score) || c.reduce((a, x) => (x.score > a.score ? x : a), c[0]);
    const two = c.find(x => x.id === (r.picks || {}).max_both_directions);
    el.innerHTML = `<section class="panel best-card">
      <h3>★ Best score: ${esc(best.id)} — ${esc(best.label)}</h3>
      <div class="ts-grid">
        <div><span class="k">Four legs</span><ol class="ts-legs">${best.legs.map(l => `<li>${esc(l.replace("+", "BUY ").replace("−", "SELL "))}</li>`).join("")}</ol></div>
        <div><span class="k">Futures quantity</span><span class="v ${best.futures_qty < 0 ? "neg" : "pos"}">${best.futures_qty < 0 ? "SHORT" : "LONG"} ${fmt(Math.abs(best.futures_qty), 0)}</span>
          <span class="mut">${r.hedge_instrument ? esc(r.hedge_instrument.symbol) : ""}</span></div>
        <div><span class="k">Profit at up / down target (expiry)</span><span class="v">${signed(best.up_expiry_net)} / ${signed(best.down_expiry_net)}</span>
          <span class="mut">worst within ±2σ ${signed(best.loss_within_2sigma)}</span></div>
        <div><span class="k">Capital · score</span><span class="v">${money(best.capital_required)}</span><span class="mut">score ${fmt(best.score, 2)} (highest of ${c.length})</span></div>
      </div>
      <p class="mut">Best = highest score: the smaller of the two target profits plus half the worst loss within ±2σ, per dollar of capital — profit in both directions, penalised for downside.</p>
    </section>
    ${pdfStrategyPanel(r)}
    ${perTickerPanel(r)}
    ${adoptionPanel(r)}
    ${mlReport(r)}
    ${mlV2Report(r)}
    <section class="panel" style="margin-top:14px">${table([
      { h: "", left: 1, f: x => `<strong>${x.id === best.id || (two && x.id === two.id) ? "★ " : ""}${esc(x.id)}</strong>${x.id === best.id ? ' <span class="tag conf">Best score</span>' : ""}${two && x.id === two.id ? ' <span class="tag conf">Max both ways</span>' : ""}${x.id === "A" ? ' <span class="gold-stars" title="PDF version">★★★</span> <span class="tag">PDF version</span>' : ""}${x.id === r.recommended ? ' <span class="tag conf">★ Adopted (best backtest P&amp;L)</span>' : ""}${x.backtest_note ? ' <span class="tag bad">Lost in backtest</span>' : ""}` },
      { h: "Configuration", left: 1, k: "label" }, { h: "Legs", left: 1, f: x => `<span class="mut">${esc(x.legs.join("  "))}</span>` },
      { h: "Futures", f: x => qtyS(x.futures_qty) }, { h: "Net premium", f: x => signed(x.net_premium) }, { h: "Capital", f: x => money(x.capital_required) },
      { h: "Net Δ", f: x => fmt(x.greeks.delta, 1) }, { h: "Θ/day", f: x => signed(x.greeks.theta, 2) }, { h: "Vega", f: x => signed(x.greeks.vega, 2) },
      { h: "Up expiry", f: x => signed(x.up_expiry_net) }, { h: "Down expiry", f: x => signed(x.down_expiry_net) },
      { h: "Worst within ±2σ", f: x => signed(x.loss_within_2sigma) }, { h: "Max loss", f: x => x.max_loss == null ? '<span class="neg">Unbounded</span>' : signed(x.max_loss) },
      { h: "Max profit", f: x => x.max_profit == null ? "Unbounded" : signed(x.max_profit) }, { h: "Reward/risk", f: x => fmt(x.risk_reward) },
      { h: "Hedge efficiency", f: x => pct(x.hedge_efficiency, 0) }, { h: "Score", f: x => `<strong>${fmt(x.score, 2)}</strong>` },
      { h: "Backtest P&L (14 tickers, 52 wk)", f: x => x.backtest ? signed(x.backtest.total) : '<span class="mut">running…</span>' },
      { h: "Backtest win rate", f: x => x.backtest ? pct(x.backtest.win_rate, 0) : "" },
      { h: "Worst week", f: x => x.backtest ? signed(x.backtest.worst) : "" },
      { h: "Forecast error at target", f: x => x.backtest && x.backtest.prediction_error != null ? money(x.backtest.prediction_error) : "" },
      { h: "This ticker (52 wk)", f: x => x.backtest && x.backtest.ticker_total != null ? signed(x.backtest.ticker_total) : "" }], c, "compare-table", x => x.id === best.id ? "best-row" : two && x.id === two.id ? "best-row two-row" : "")}
      <p class="mut">Score = ${esc(c[0].score_formula)}. Hedge efficiency = share of option delta removed by the futures. </p><p class="mut">"Adopted" marks the variant with the best total backtest P&amp;L (smaller max drawdown breaks ties), re-chosen after every backtest run. Backtest figures are model-priced (real stock prices, modelled option prices) and re-run at each restart; they swing with the implied-vs-realised volatility input, so treat them as a rough check, not proof.</p></section>`;
  },
};


function perTickerPanel(r) {
  const b = r.bt_per_ticker;
  if (!b) return `<section class="panel" style="margin-top:14px"><h3>Backtest by ticker: ★★★ PDF version vs ★ M</h3><p class="mut">The 52-week backtest runs after each restart (about 30 minutes). This table fills in when it finishes.</p></section>`;
  const cell = s => s ? `${signed(s.total)} <span class="mut">(${pct(s.win_rate, 0)}, ${s.trades})</span>` : "—";
  const better = x => {
    if (!x.pdf || !x.m) return "—";
    const d = x.m.total - x.pdf.total;
    if (Math.abs(d) < 150) return '<span class="mut">about the same</span>';
    return d > 0 ? '<strong>★ M</strong>' : '<strong class="gold-stars">★★★ PDF</strong>';
  };
  const rows = b.rows.slice().sort((p, q) => ((q.m || {}).total ?? -1e9) - ((p.m || {}).total ?? -1e9));
  const t = b.totals;
  return `<section class="panel" style="margin-top:14px">
    <h3>Backtest by ticker: <span class="gold-stars">★★★</span> PDF version vs ★ M</h3>
    <p class="mut">52 weekly trades per ticker, same prices, 3 call / 6 put lots, 96% hedge, unwind at a short-strike touch. Cells show P&amp;L (win rate, trades). Run ${esc((b.at || "").slice(0, 16).replace("T", " "))} UTC.</p>
    ${table([{ h: "Ticker", left: 1, f: x => x.ticker === r.symbol ? `<strong>${esc(x.ticker)} ◀</strong>` : esc(x.ticker) },
      { h: "★★★ PDF version", f: x => cell(x.pdf) }, { h: "★ M", f: x => cell(x.m) },
      { h: "Max drawdown PDF / M", f: x => `${signed((x.pdf || {}).max_drawdown)} / ${signed((x.m || {}).max_drawdown)}` },
      { h: "Better", f: better }],
      rows.concat([{ ticker: "Total", pdf: t.pdf, m: t.m }]), "", x => x.ticker === r.symbol ? "best-row" : x.ticker === "Total" ? "two-row" : "")}
    <p class="mut">"About the same" means within $150, which includes tickers where both methods pick the identical trade.</p>
  </section>`;
}

function adoptionPanel(r) {
  const a = r.adopted; if (!a) return "";
  const rule = k => k.startsWith("old:") ? "Old (σ window)" : "Current (PDF by DTE)";
  const name = k => k.replace("old:", "").replace("@", " ").replace(/ 0\.(\d\d)$/, " $1%");
  const rows = a.candidates || [];
  return `<section class="panel" style="margin-top:14px">
    <h3>★ Adopted strategy: ${esc(name(a.key))} · ${esc(rule(a.key))} <span class="tag ${a.total > 0 ? "conf" : "bad"}">${a.total > 0 ? "profitable in backtest" : "least-bad, not profitable"}</span></h3>
    <p class="mut">Chosen automatically: best total P&amp;L across old and current rules, both run on the same prices and volatility inputs (${esc(a.source)}). Changes by itself if a later run finds a better one.</p>
    ${rows.length ? table([
      { h: "", left: 1, f: x => x.key === a.key ? "<strong>★</strong>" : "" }, { h: "Variant", left: 1, f: x => esc(name(x.key)) }, { h: "Distance rule", left: 1, f: x => rule(x.key) },
      { h: "Total P&L", f: x => signed(x.total) }, { h: "Max drawdown", f: x => signed(x.max_drawdown) }, { h: "Win rate", f: x => pct(x.win_rate, 0) },
      { h: "Sharpe", f: x => fmt(x.sharpe, 2) }, { h: "Trades", f: x => fmt(x.trades, 0) }], rows, "", x => x.key === a.key ? "best-row" : "") : '<p class="mut">Backtest still running after restart (about 15–25 min).</p>'}
  </section>`;
}

function mlReport(r) {
  const s = (r.ml || {}).summary || {};
  if (!s.available) return `<section class="panel" style="margin-top:14px"><h3>ML model evaluation</h3><p class="mut">${esc(s.note || "not available")}</p></section>`;
  const m = s.metrics, ch = s.champion || "gbm", cm = m[ch], t = s.trading_oos, g = s.gate, u = s.user_trades_check;
  const label = { gbm: "Gradient boosting", gbm_shallow: "Gradient boosting (shallow)", random_forest: "Random forest", extra_trees: "Extra trees",
    logreg: "Logistic regression", ensemble_top3: "Average of the top 3" };
  const models = Object.keys(m).filter(k => k !== "base_rate").map(k => ({ k, ...m[k] })).sort((a, b) => b.mean_fold_auc - a.mean_fold_auc);
  const pol = k => k.replace("baseline_always_", "Always trade ").replace(/^ml_filter_(.+)_p>0.5$/, "ML: trade $1 only when p > 50%")
    .replace("ml_pick_best_candidate_p>0.55", "ML: trade its pick only if p > 55%").replace("ml_pick_best_candidate_p>0.5", "ML: trade its pick only if p > 50%").replace("ml_pick_best_candidate", "ML: trade its pick every week").replace("Always trade rank0", "Always trade the top-ranked candidate (A)").replace("ml_pick_best_variant_p>0.55", "ML: pick highest-p variant, only if > 55%").replace("ml_pick_best_variant_p>0.5", "ML: pick highest-p variant (> 50%)").replace("old:", "old ");
  return `<section class="panel" style="margin-top:14px">
    <h3>ML model evaluation <span class="tag ${s.enabled ? "conf" : "bad"}">${s.enabled ? "Passed gate — in use" : "Failed gate — off"}</span></h3>
    <p class="mut">${esc(s.mode || "")}. ${models.length} models competed on ${s.n_backtest_rows || s.n_rows} backtest candidate trades (current rules) plus ${s.n_user_rows || 0} of your real closed trades from the PDF (weighted ×3). Each is scored walk-forward on ${s.n_oos} later trades it never saw. Champion: <strong>${esc(label[ch] || ch)}</strong>. Gate: ${esc(g.rule)}.</p>
    <div class="grid g4">
      <div class="metric panel"><span class="v">${fmt(cm.auc, 3)}</span><span class="k">Champion AUC out of sample (0.50 = random); latest period ${fmt(g.last_fold_auc, 3)}</span></div>
      <div class="metric panel"><span class="v">${fmt(cm.brier, 3)}</span><span class="k">Brier (lower is better; always-base-rate ${fmt(m.base_rate.brier_if_always_base_rate, 3)})</span></div>
      <div class="metric panel"><span class="v">${pct(cm.accuracy, 0)}</span><span class="k">Accuracy (always-majority ${pct(m.base_rate.accuracy_if_always_majority, 0)})</span></div>
      <div class="metric panel"><span class="v">${u ? pct(u.share_above_50, 0) : "—"}</span><span class="k">${u ? `of your ${u.n} real winning trades rated > 50% (avg ${pct(u.mean_p, 0)}; base rate ${pct(u.backtest_base_rate, 0)})` : "Your trades: not available"}</span></div>
    </div>
    ${table([{ h: "Model", left: 1, f: x => `${x.k === ch ? "★ " : ""}${esc(label[x.k] || x.k)}` }, { h: "Mean fold AUC", f: x => fmt(x.mean_fold_auc, 3) },
      { h: "Pooled AUC", f: x => fmt(x.auc, 3) }, { h: "Brier", f: x => fmt(x.brier, 3) }, { h: "Accuracy", f: x => pct(x.accuracy, 0) }], models, "", x => x.k === ch ? "best-row" : "")}
    <h3 style="margin-top:12px">Trading out of sample (champion)</h3>
    ${table([{ h: "Policy", left: 1, f: x => esc(pol(x.k)) }, { h: "Trades", f: x => fmt(x.trades, 0) }, { h: "Total P&L", f: x => signed(x.total) },
      { h: "Win rate", f: x => pct(x.win_rate, 0) }, { h: "Max drawdown", f: x => signed(x.max_drawdown) }], Object.entries(t).map(([k, v]) => ({ k, ...v })))}
    <p class="mut">${esc(s.caveat || "")}</p>
  </section>`;
}


function mlV2Report(r) {
  const s = r.ml2 || {};
  if (!s.available) return `<section class="panel" style="margin-top:14px"><h3>Previous vs new ML</h3><p class="mut">${esc(s.note || "not available")}</p></section>`;
  const M = s.models || {}, H = s.holdout_models || {}, T = s.trading || {}, HT = s.holdout_trading || {}, v1 = s.v1_champion, v2 = "v2:ensemble";
  const nm = k => k.replace("v0:render_extra_trees_15_tickers", "Previous as it ran on Render · ExtraTrees, your 15 tickers only").replace("v1:", "Previous, retrained on the universe · ").replace("v2(rejected):", "Tested, rejected · ").replace("rank(rejected):", "Tested, rejected · ").replace("v2:", "New · ")
    .replace("lightgbm", "LightGBM").replace("extra_trees", "ExtraTrees").replace("random_forest", "Random forest").replace("gbm_shallow", "Gradient boosting (shallow)").replace("gbm", "Gradient boosting")
    .replace("logreg", "Logistic regression").replace("ensemble_top3", "Average of top 3").replace("lightgbm", "LightGBM").replace("xgboost", "XGBoost")
    .replace("catboost", "CatBoost").replace("ensemble+regime_feats", "Ensemble + market-regime (HMM) features").replace("stacked_meta", "Stacked meta-model")
    .replace("lgbm_lambdarank", "LightGBM learning-to-rank").replace("· ensemble", "· 5-model ensemble");
  const a = M[v1] || {}, b = M[v2] || {}, ha = H[v1] || {}, hb = H[v2] || {};
  const d = (x, y, lowGood) => (isNum(x) && isNum(y)) ? `<span class="${(lowGood ? y < x : y > x) ? "pos" : y === x ? "" : "neg"}">${fmt(y, 3)}</span>` : "—";
  const pol = k => k.replace(" pick p>0.55", ": trade the week's best structure if p > 55%").replace(" pick p>0.5", ": trade the best structure if p > 50%")
    .replace(" pick", ": trade the best structure every week").replace("v0:render_extra_trees_15_tickers", "Previous as on Render (15 tickers)").replace("v1:", "Previous ").replace("v2:", "New ").replace("v2(rejected):", "Rejected ").replace("rank(rejected):", "Rejected ");
  const tr = Object.entries(T).map(([k, v]) => ({ k, ...v })).sort((p, q) => q.total - p.total);
  const ht = Object.entries(HT).map(([k, v]) => ({ k, ...v })).sort((p, q) => q.total - p.total);
  const ck = (s.promotion || {}).checks || {};
  return `<section class="panel" style="margin-top:14px">
    <h3>Previous vs new ML (same strategy, same out-of-sample weeks) <span class="tag ${s.enabled ? "conf" : "bad"}">Adopted: ${esc(s.adopted === "v2" ? "new model (v2) everywhere" : s.adopted === "v1" ? "previous model (v1)" : s.adopted)}</span></h3>
    <p class="mut">Both predict whether each of the week's 12 PDF-valid structures (4 legs + futures) makes money after costs, and the best one is traded. Scored walk-forward on ${fmt(s.n_oos_rows, 0)} structures (${fmt(s.n_oos_weeks, 0)} ticker-weeks) neither model saw, plus a holdout of ${(s.holdout_tickers || []).length} tickers never used in training. The better-scoring model is adopted automatically after every retrain. Trained ${esc((s.trained_at || "").slice(0, 16).replace("T", " "))} UTC.</p>
    <div class="grid g4">
      <div class="metric panel"><span class="v">${fmt(a.auc, 3)} → ${d(a.auc, b.auc)}</span><span class="k">AUC, previous → new (0.50 = random)</span></div>
      <div class="metric panel"><span class="v">${fmt(a.brier, 4)} → ${d(a.brier, b.brier, 1)}</span><span class="k">Brier score (lower is better)</span></div>
      <div class="metric panel"><span class="v">${pct(a.accuracy, 1)} → ${pct(b.accuracy, 1)}</span><span class="k">Accuracy (base win rate ${pct(b.base_rate, 0)})</span></div>
      <div class="metric panel"><span class="v">${signed((T[s.v1_policy] || {}).total)} → ${signed((T[s.v2_policy] || {}).total)}</span><span class="k">P&amp;L of the live policy (trade only if p &gt; ${pct(s.threshold, 0)})</span></div>
    </div>
    ${table([{ h: "Model", left: 1, f: x => `${x.k === v2 || x.k === v1 ? "★ " : ""}${esc(nm(x.k))}` }, { h: "AUC", f: x => fmt(x.auc, 3) },
      { h: "Worst fold AUC", f: x => fmt(x.worst_fold_auc, 3) }, { h: "Brier", f: x => fmt(x.brier, 4) }, { h: "Calibration error", f: x => fmt(x.ece, 3) },
      { h: "Accuracy", f: x => pct(x.accuracy, 1) }, { h: "Top-10% precision", f: x => pct(x.precision_top10, 1) },
      { h: "Unseen tickers AUC", f: x => H[x.k] ? fmt(H[x.k].auc, 3) : "—" }],
      Object.entries(M).map(([k, v]) => ({ k, ...v })).sort((p, q) => q.auc - p.auc), "", x => x.k === v2 ? "best-row" : x.k === v1 ? "two-row" : "")}
    <h3 style="margin-top:12px">Trading out of sample — one structure per ticker-week</h3>
    ${table([{ h: "Policy", left: 1, f: x => esc(pol(x.k)) }, { h: "Trades", f: x => fmt(x.trades, 0) }, { h: "Total P&L", f: x => signed(x.total) },
      { h: "Avg / trade", f: x => signed(x.avg) }, { h: "Win rate", f: x => pct(x.win_rate, 1) }, { h: "Max drawdown", f: x => signed(x.max_drawdown) },
      { h: "Unseen tickers P&L", f: x => HT[x.k] ? signed(HT[x.k].total) : "—" }], tr, "", x => x.k === s.v2_policy ? "best-row" : x.k === s.v1_policy ? "two-row" : "")}
    ${(() => { const u = (s.promotion || {}).user_tickers; if (!u) return "";
      return `<h3 style="margin-top:12px">Your tickers (${esc((u.tickers || []).join(", "))}) <span class="tag ${u.v2_wins ? "conf" : "bad"}">${u.v2_wins ? "new model wins here — adopted" : "previous model kept"}</span></h3>` +
      table([{ h: "", left: 1, f: x => x.n }, { h: "AUC", f: x => fmt(x.s.auc, 3) }, { h: "Brier", f: x => fmt(x.s.brier, 4) }, { h: "Accuracy", f: x => pct(x.s.accuracy, 1) },
        { h: "Policy trades", f: x => fmt(x.b.trades, 0) }, { h: "Policy P&L", f: x => signed(x.b.total) }, { h: "Win rate", f: x => pct(x.b.win_rate, 1) }, { h: "Max drawdown", f: x => signed(x.b.max_drawdown) }],
        [{ n: "Previous (v1)", s: u.v1, b: u.v1_policy }, { n: "New (v2 ensemble)", s: u.v2, b: u.v2_policy }], "", x => x.n.startsWith("New") && u.v2_wins ? "best-row" : ""); })()}
    <h3 style="margin-top:12px">Adoption checks, whole universe (new must beat previous on all to be used everywhere)</h3>
    <p>${Object.entries(ck).map(([k, v]) => `<span class="tag ${v ? "conf" : "bad"}">${v ? "✓" : "✗"} ${esc(k.replace(/_/g, " "))}</span>`).join(" ")}</p>
    <p class="mut">Bootstrap over weeks: AUC difference ${fmt(((s.bootstrap || {}).auc_diff_v2_minus_v1 || {}).mean, 4)} (90% range ${esc(JSON.stringify(((s.bootstrap || {}).auc_diff_v2_minus_v1 || {}).ci90))}); policy P&amp;L difference ${signed(((s.bootstrap || {}).policy_pnl_diff_v2_minus_v1 || {}).mean)} (90% range ${esc(JSON.stringify(((s.bootstrap || {}).policy_pnl_diff_v2_minus_v1 || {}).ci90))}).
    Downside engine (loss ≥ 8% of margin): AUC ${fmt((((s.other_tasks || {}).big_loss || {}).v2_ensemble || {}).auc, 3)}; upside-target touch: AUC ${fmt((((s.other_tasks || {}).up_touch || {}).v2_ensemble || {}).auc, 3)}.</p>
    <p class="mut">${esc(s.caveat || "")}</p>
  </section>`;
}
