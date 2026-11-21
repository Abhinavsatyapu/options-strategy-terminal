/* Track + System groups: Historical PDF Analysis, Live Strategy Monitor, Trade Journal, Settings & Data Connections */

/* ---------- 11. Historical PDF analysis ---------- */
OSIT.pages.history = {
  title: "Historical PDF analysis", group: "Track",
  async render(v) {
    v.innerHTML = `<h1>Historical PDF analysis</h1><p class="sub">Every row transcribed from the 78 scanned pages, the engine's replay of each spreadsheet formula against them, and a backtest of the rules on historical chains.</p>
      <div id="hs"><span class="spin"></span></div>`;
    const el = document.getElementById("hs");
    try {
      const [sm, val, rec] = await Promise.all([api("/api/pdf/summary"), api("/api/pdf/validation"), api("/api/pdf/records")]);
      const names = { fut_up: "Up futures P&L = qty × up distance", fut_down: "Down futures P&L = −qty × down distance", net_up_today: "Net up today = option + futures + MM reserve", net_down_today: "Net down today", net_up_expiry: "Net up expiry", net_down_expiry: "Net down expiry", opt_up_expiry: "Option P&L at short call (intrinsic − premium)", opt_down_expiry: "Option P&L at short put", futures_rule: "Futures qty = 0.95 × today-balance qty (±10%)", apy: "APY = total / investment × 365 / days" };
      el.innerHTML = `<div class="grid g4">
        <div class="panel metric"><span class="v">${sm.unique_closed}</span><span class="k">unique closed trades (${sm.records} rows)</span></div>
        <div class="panel metric"><span class="v">${signed(sm.total_pnl)}</span><span class="k">recorded total P&amp;L, median ${money(sm.median_pnl)}</span></div>
        <div class="panel metric"><span class="v">${pct(sm.options_futures_share, 0)}</span><span class="k">from options + futures; rest from market making</span></div>
        <div class="panel metric"><span class="v">${fmt(sm.median_hold_days, 1)} days</span><span class="k">median holding period</span></div></div>
        <p class="err-box" style="margin-top:14px">${esc(sm.caveat)} No losing trade is recorded, so a win rate cannot be estimated from the PDF.</p>
        <section class="panel" style="margin-top:14px"><h3>Formula validation</h3>${table([{ h: "Reconstructed rule", left: 1, f: x => esc(names[x[0]] || x[0]) },
          { h: "Matched", f: x => `${x[1].matched} / ${x[1].tested}` }, { h: "Rate", f: x => `<span class="${x[1].rate > .9 ? "pos" : x[1].rate > .7 ? "" : "neg"}">${pct(x[1].rate, 0)}</span>` }], Object.entries(val.summary))}
          <p class="mut">Mismatches are rows with blurred premiums or cells edited after entry; page 71 is excluded as a broken copy.</p></section>
        <div class="grid g2" style="margin-top:14px"><section class="panel"><h3>By ticker</h3>${table([{ h: "Ticker", left: 1, k: "key" }, { h: "Trades", k: "trades" }, { h: "Total", f: x => signed(x.total_pnl) }, { h: "Average", f: x => signed(x.avg_pnl) }, { h: "Losers", k: "losers" }], sm.by_ticker)}</section>
        <section class="panel"><h3>By expiry</h3>${table([{ h: "Expiry", left: 1, k: "key" }, { h: "Trades", k: "trades" }, { h: "Total", f: x => signed(x.total_pnl) }, { h: "Average", f: x => signed(x.avg_pnl) }], sm.by_expiry)}</section></div>
        <section class="panel" style="margin-top:14px"><h3>All transcribed rows</h3>
          <div class="row" style="margin-bottom:8px"><input id="hf" placeholder="Filter by ticker, status or page" style="width:280px"></div><div id="recT"></div></section>
        <section class="panel" style="margin-top:14px"><h3>Backtest the rules</h3><p class="mut">Rebuilds the strategy on each entry date from that day's historical chain and holds to expiry. Needs an Alpha Vantage key with historical options; no funding, basis or grid P&amp;L.</p>
          <div class="form"><div class="field"><label for="bs">Ticker</label><input id="bs" value="${esc(S().symbol || "HOOD")}"></div>
          <div class="field"><label for="b0">Start</label><input id="b0" type="date" value="2026-06-01"></div><div class="field"><label for="b1">End</label><input id="b1" type="date" value="2026-10-31"></div>
          <div class="field"><label for="bc">Capital</label><input id="bc" type="number" value="15000"></div><button id="brun" class="primary">Run backtest</button></div><div id="bout" style="margin-top:10px"></div></section>`;
      const vmap = Object.fromEntries(val.rows.map(x => [x.page, x]));
      const draw = f => {
        const rows = rec.records.filter(r => !f || `${r.tkr} ${r.status} ${r.page} ${r.direction || ""}`.toLowerCase().includes(f.toLowerCase()));
        document.getElementById("recT").innerHTML = table([
          { h: "Page", f: r => r.page }, { h: "Date", left: 1, k: "date" }, { h: "Ticker", left: 1, k: "tkr" }, { h: "Expiry", left: 1, k: "exp" }, { h: "Investment", f: r => money(r.inv) },
          { h: "Legs", left: 1, f: r => r.legs.map(l => `${l.qty > 0 ? "+" : "−"}${Math.abs(l.qty)} ${l.strike}${l.type}@${l.price ?? "?"}`).join("  ") },
          { h: "Fut qty", f: r => qtyS(r.futq) }, { h: "Fut entry", f: r => fmt(r.fute) }, { h: "Fut exit", f: r => fmt(r.futx) },
          { h: "Up / down dist", f: r => `${fmt(r.up)} / ${fmt(r.dn)}` }, { h: "Basket d / n / loss", f: r => `${r.bd} / ${r.nb} / ${r.bl}` }, { h: "MM loss", f: r => money(r.mml) },
          { h: "Up opt today / exp", f: r => `${money(r.upT)} / ${money(r.upE)}` }, { h: "Dn opt today / exp", f: r => `${money(r.dnT)} / ${money(r.dnE)}` },
          { h: "Est up / dn expiry", f: r => `${signed(r.eUE)} / ${signed(r.eDE)}` }, { h: "Booked", f: r => signed(r.booked) }, { h: "MM P&L", f: r => signed(r.mmpl) },
          { h: "APY", f: r => isNum(r.apy) ? fmt(r.apy) + "%" : "—" }, { h: "Status", left: 1, f: r => esc(r.status) + (r.direction ? " " + esc(r.direction.toLowerCase()) : "") },
          { h: "Engine match", f: r => vmap[r.page] ? `${vmap[r.page].matched}/${vmap[r.page].tested}` : "—" },
          { h: "Note", left: 1, f: r => `<span class="mut">${esc(r.note || "")}</span>` }], rows);
      };
      draw(""); document.getElementById("hf").oninput = e => draw(e.target.value);
      document.getElementById("brun").onclick = async () => {
        const o = document.getElementById("bout"); o.innerHTML = `<span class="spin"></span> Running (one historical chain per entry date)…`;
        try {
          const j = await api("/api/backtest", { method: "POST", body: { symbol: document.getElementById("bs").value, start: document.getElementById("b0").value, end: document.getElementById("b1").value, capital: +document.getElementById("bc").value } });
          if (!j.available) { o.innerHTML = errorBox(j.message); return; }
          const s = j.stats;
          o.innerHTML = `<p>${s.n} trades, total ${signed(s.total)}, win rate ${pct(s.win_rate, 0)}, worst ${signed(s.worst)}, max drawdown ${signed(s.max_drawdown)}.</p>` +
            table([{ h: "Entry", left: 1, k: "entry" }, { h: "Expiry", left: 1, k: "expiry" }, { h: "Form", left: 1, f: x => x.direction.toLowerCase() }, { h: "Legs", left: 1, f: x => esc(x.legs.join("  ")) },
              { h: "Spot → exit", f: x => `${fmt(x.spot)} → ${fmt(x.exit_spot)}` }, { h: "Futures", f: x => qtyS(x.futures_qty) }, { h: "Options", f: x => signed(x.options_pnl) }, { h: "Futures P&L", f: x => signed(x.futures_pnl) },
              { h: "Costs", f: x => money(x.costs) }, { h: "Net", f: x => signed(x.net) }, { h: "Planned up / down", f: x => `${money(x.planned_up)} / ${money(x.planned_down)}` }], j.trades) +
            (j.skipped.length ? `<details><summary>${j.skipped.length} skipped dates</summary>${table([{ h: "Date", left: 1, k: "date" }, { h: "Reason", left: 1, k: "reason" }], j.skipped)}</details>` : "");
        } catch (e) { o.innerHTML = errorBox(e); }
      };
    } catch (e) { el.innerHTML = errorBox(e); }
  },
};

/* ---------- 12. Live strategy monitor ---------- */
OSIT.saveToMonitor = async r => {
  try {
    await api("/api/monitor", { method: "POST", body: { symbol: r.symbol, expiry: r.expiry, label: `${r.direction === "BULL" ? "Bull" : "Bear"} form ${r.generated_at.slice(0, 16)}`,
      legs: r.legs.map(l => ({ kind: l.kind, strike: l.strike, qty: l.qty, entry: l.entry })),
      futures: { qty: r.hedge.qty, entry: r.futures_price, symbol: r.hedge_instrument && r.hedge_instrument.symbol }, params: r.params,
      snapshot: { targets: r.evaluation.targets, spot: r.data.chain_spot, management: r.decision && r.decision.management } } });
    toast("Added to the live monitor."); location.hash = "#monitor";
  } catch (e) { toast(e.message); }
};

OSIT.pages.monitor = {
  title: "Live strategy monitor", group: "Track",
  async render(v) {
    v.innerHTML = `<h1>Live strategy monitor</h1><p class="sub">Strategies you added, marked to the current chain every ${S().refreshSec}s. Mid is theoretical; "if closed now" uses bid for longs and ask for shorts.</p><div id="mn"><span class="spin"></span></div>`;
    const el = document.getElementById("mn");
    let list;
    try { list = (await api("/api/monitor")).strategies; } catch (e) { el.innerHTML = errorBox(e); return; }
    if (!list.length) { el.innerHTML = `<div class="empty"><strong>Nothing is being monitored yet.</strong><p>Generate a strategy and choose Add to live monitor.</p></div>`; return; }
    el.innerHTML = list.map(s => `<section class="panel" style="margin-bottom:14px" id="m${s.id}"><div class="row" style="justify-content:space-between"><h3>${esc(s.symbol)} ${esc(s.expiry)}: ${esc(s.label)}</h3><button data-del="${s.id}" class="ghost">Stop monitoring</button></div><div class="body"><span class="spin"></span></div></section>`).join("");
    el.querySelectorAll("[data-del]").forEach(b => b.onclick = async () => { await api(`/api/monitor/${b.dataset.del}`, { method: "DELETE" }); OSIT.pages.monitor.render(v); });
    // record actual fills
    list.forEach(s => {
      const sec = document.getElementById("m" + s.id);
      const f = s.futures || {};
      sec.insertAdjacentHTML("beforeend", `<details style="margin-top:10px"><summary>Record your actual fills</summary><form class="form" data-fill="${s.id}" style="margin-top:8px">
        ${s.legs.map((l, i) => `<div class="field"><label>${esc(legName({ ...l, contracts: l.qty / 100 }))}: fill price</label><input name="e${i}" type="number" step="0.01" value="${(+l.entry).toFixed(2)}"></div>
          <div class="field"><label>Contracts filled</label><input name="q${i}" type="number" min="0" step="1" value="${Math.abs(l.qty) / 100}"></div>`).join("")}
        <div class="field"><label>Futures qty filled (signed)</label><input name="fq" type="number" step="0.001" value="${f.qty ?? 0}"></div>
        <div class="field"><label>Futures fill price</label><input name="fe" type="number" step="0.001" value="${f.entry ?? ""}"></div>
        <button class="primary" type="submit">Save fills</button></form></details>`);
      sec.querySelector("form[data-fill]").onsubmit = async e => {
        e.preventDefault(); const fd = new FormData(e.target);
        const legs = s.legs.map((l, i) => ({ ...l, entry: +fd.get("e" + i), qty: Math.sign(l.qty) * (+fd.get("q" + i)) * 100 }));
        try { await api(`/api/monitor/${s.id}`, { method: "PUT", body: { legs, futures: { ...f, qty: +fd.get("fq"), entry: +fd.get("fe") } } }); toast("Fills saved; P&L and the HOLD/ADJUST/EXIT call now use them."); OSIT.pages.monitor.render(v); }
        catch (err) { toast(err.message); }
      };
    });
    const mark = async () => {
      for (const s of list) {
        const box = document.querySelector(`#m${s.id} .body`); if (!box) return;
        try {
          const m = await api(`/api/monitor/${s.id}/mark`);
          const mg = m.management || {};
          box.innerHTML = `<div class="action ${esc((mg.action || "").toLowerCase())}"><strong>${esc(mg.action || "—")}</strong> ${esc((mg.reasons || []).join(" "))}${mg.adjust ? ` <strong>${esc(mg.adjust.text)}</strong>` : ""}
            <span class="mut">Take profit ${money(mg.take_profit)}, stop ${money(mg.stop_loss)}, ${fmt(mg.days_left, 1)} days left.</span></div>
            <div class="grid g4"><div class="metric"><span class="v">${signed(m.total_mid)}</span><span class="k">total P&amp;L at mid</span></div>
            <div class="metric"><span class="v">${signed(m.total_exec)}</span><span class="k">if closed now (bid/ask)</span></div>
            <div class="metric"><span class="v">${fmt(m.spot)}</span><span class="k">underlying; futures mark ${fmt(m.futures_mark)}</span></div>
            <div class="metric"><span class="v">Δ ${fmt(m.greeks.delta, 1)}</span><span class="k">net delta; θ ${money(m.greeks.theta, 2)}/day</span></div></div>
            ${table([{ h: "Leg", left: 1, f: l => legName({ ...l, contracts: l.qty / 100 }) }, { h: "Entry", f: l => fmt(l.entry) }, { h: "Mid now", f: l => fmt(l.mid_now) }, { h: "Close at", f: l => fmt(l.close_px) },
              { h: "MTM mid", f: l => signed(l.mtm_mid) }, { h: "MTM executable", f: l => signed(l.mtm_exec) }, { h: "Quote", f: l => l.stale ? '<span class="tag delay">stale</span>' : "" }], m.legs)}
            <p class="mut">Futures ${signed(m.futures_mtm)}. Targets ${fmt(m.targets.down_target)} / ${fmt(m.targets.up_target)}. ${esc(m.provider)} ${feedTag(m.realtime)} ${time(m.at)}</p>`;
        } catch (e) { box.innerHTML = errorBox(e); }
      }
    };
    mark(); every(mark, S().refreshSec);
  },
};

/* ---------- 13. Trade journal ---------- */
OSIT.pages.journal = {
  title: "Trade journal", group: "Track",
  async render(v) {
    const r = S().report;
    v.innerHTML = `<h1>Trade journal</h1><p class="sub">Your executed trades in the PDF's format. Total P&amp;L = booked + market-making; APY uses the PDF formula.</p>
      <section class="panel"><h3>Record a trade</h3><form id="jf" class="form">
        <div class="field"><label for="j_date">Entry date</label><input id="j_date" type="date" required value="${new Date().toISOString().slice(0, 10)}"></div>
        <div class="field"><label for="j_sym">Ticker</label><input id="j_sym" required value="${esc(S().symbol)}"></div>
        <div class="field"><label for="j_exp">Expiry</label><input id="j_exp" type="date" value="${esc(S().expiry)}"></div>
        <div class="field"><label for="j_inv">Investment</label><input id="j_inv" type="number" required value="${r && r.params ? r.params.capital : 15000}"></div>
        <div class="field"><label for="j_fq">Futures qty</label><input id="j_fq" type="number" value="${r && !r.error ? r.hedge.qty : ""}"></div>
        <div class="field"><label for="j_fe">Futures entry</label><input id="j_fe" type="number" step="0.01" value="${r && !r.error ? r.futures_price.toFixed(2) : ""}"></div>
        <div class="field"><label for="j_fx">Futures exit</label><input id="j_fx" type="number" step="0.01"></div>
        <div class="field"><label for="j_bk">Booked P&amp;L</label><input id="j_bk" type="number" step="0.01"></div>
        <div class="field"><label for="j_mm">Market-making P&amp;L</label><input id="j_mm" type="number" step="0.01"></div>
        <div class="field"><label for="j_end">Close date</label><input id="j_end" type="date"></div>
        <div class="field"><label for="j_dir">Direction</label><select id="j_dir"><option value="">—</option><option>UPSIDE</option><option>DOWNSIDE</option></select></div>
        <div class="field"><label for="j_st">Status</label><select id="j_st"><option>OPEN</option><option>CLOSED</option></select></div>
        <div class="field" style="grid-column:1/-1"><label for="j_n">Notes</label><input id="j_n"></div>
        <button class="primary" type="submit">Save trade</button></form>
        <p class="mut">Legs from the current generated strategy are attached automatically when one is loaded.</p></section>
      <section class="panel" style="margin-top:14px"><h3>Trades</h3><div id="jl"><span class="spin"></span></div></section>`;
    const g = id => document.getElementById(id).value, n = id => g(id) === "" ? null : +g(id);
    document.getElementById("jf").onsubmit = async e => {
      e.preventDefault();
      try {
        await api("/api/journal", { method: "POST", body: { date: g("j_date"), symbol: g("j_sym").toUpperCase(), expiry: g("j_exp"), investment: n("j_inv"),
          futures_qty: n("j_fq"), futures_entry: n("j_fe"), futures_exit: n("j_fx"), booked_pnl: n("j_bk"), mm_pnl: n("j_mm"), end_date: g("j_end") || null,
          direction: g("j_dir") || null, status: g("j_st"), notes: g("j_n"), legs: r && !r.error ? r.legs.map(l => ({ kind: l.kind, strike: l.strike, qty: l.qty, entry: l.entry })) : null } });
        toast("Trade saved."); OSIT.pages.journal.render(v);
      } catch (err) { toast(err.message); }
    };
    try {
      const j = await api("/api/journal");
      document.getElementById("jl").innerHTML = j.entries.length ? table([
        { h: "Date", left: 1, k: "date" }, { h: "Ticker", left: 1, k: "symbol" }, { h: "Expiry", left: 1, k: "expiry" }, { h: "Investment", f: x => money(x.investment) },
        { h: "Legs", left: 1, f: x => x.legs ? `<span class="mut">${x.legs.map(l => `${l.qty > 0 ? "+" : "−"}${Math.abs(l.qty)} ${l.strike}${l.kind}`).join("  ")}</span>` : "—" },
        { h: "Futures", f: x => `${qtyS(x.futures_qty)} @ ${fmt(x.futures_entry)} → ${fmt(x.futures_exit)}` }, { h: "Booked", f: x => signed(x.booked_pnl, 2) },
        { h: "MM", f: x => signed(x.mm_pnl, 2) }, { h: "Total", f: x => signed(x.total_pnl, 2) }, { h: "APY", f: x => isNum(x.apy) ? fmt(x.apy) + "%" : "—" },
        { h: "Status", left: 1, f: x => esc((x.status || "") + (x.direction ? " " + x.direction.toLowerCase() : "")) }, { h: "Notes", left: 1, f: x => `<span class="mut">${esc(x.notes || "")}</span>` },
        { h: "", f: x => `<button class="ghost" data-del="${x.id}">Delete</button>` }], j.entries) : `<div class="empty">No trades recorded yet.</div>`;
      document.querySelectorAll("#jl [data-del]").forEach(b => b.onclick = async () => { await api(`/api/journal/${b.dataset.del}`, { method: "DELETE" }); OSIT.pages.journal.render(v); });
    } catch (e) { document.getElementById("jl").innerHTML = errorBox(e); }
  },
};

/* ---------- 14. Settings & data connections ---------- */
OSIT.pages.settings = {
  title: "Settings & data connections", group: "System",
  async render(v) {
    v.innerHTML = `<h1>Settings &amp; data connections</h1><p class="sub">Provider status and what each one can and cannot supply. API keys live only in the server's environment variables.</p>
      <div class="grid g2"><section class="panel"><h3>This browser</h3><div class="form">
        <div class="field"><label for="s_api">Backend API address</label><input id="s_api" value="${esc(apiBase())}" placeholder="same origin"></div>
        <div class="field"><label for="s_ref">Refresh interval (seconds)</label><input id="s_ref" type="number" min="5" max="30" value="${S().refreshSec}"></div>
        <button id="s_save" class="primary">Save</button></div>
        <div id="loginBox" style="margin-top:14px"></div></section>
      <section class="panel"><h3>Server configuration</h3><div id="srv"><span class="spin"></span></div></section></div>
      <section class="panel" style="margin-top:14px"><h3>Provider notes</h3><div id="notes"></div></section>`;
    document.getElementById("s_save").onclick = () => {
      localStorage.setItem("osit.api", document.getElementById("s_api").value.trim());
      S().refreshSec = Math.min(30, Math.max(5, +document.getElementById("s_ref").value || 15));
      localStorage.setItem("osit.refresh", S().refreshSec); toast("Saved."); OSIT.pages.settings.render(v);
    };
    try {
      const h = await api("/api/health");
      if (h.auth_required) {
        document.getElementById("loginBox").innerHTML = `<h3>Log in</h3><div class="row"><input id="pw" type="password" placeholder="Terminal password" aria-label="Password"><button id="lg" class="primary">Log in</button></div>`;
        document.getElementById("lg").onclick = async () => {
          try { const j = await api("/api/auth/login", { method: "POST", body: { password: document.getElementById("pw").value } }); localStorage.setItem("osit.token", j.token); toast("Logged in."); OSIT.pages.settings.render(v); }
          catch (e) { toast(e.message); }
        };
      }
      const st = await api("/api/status");
      const cfg = st.configured;
      document.getElementById("srv").innerHTML = `<dl class="kv"><dt>Alpha Vantage key</dt><dd>${cfg.alphavantage ? '<span class="pos">set</span>' : '<span class="neg">not set</span>'}</dd>
        <dt>Tradier token</dt><dd>${cfg.tradier ? esc(cfg.tradier_mode) : "not set"}</dd><dt>Options provider order</dt><dd>${esc(cfg.options_provider_order.join(" → "))}</dd>
        <dt>Database</dt><dd>${esc(cfg.database)}</dd><dt>Server time</dt><dd>${time(st.time)}</dd></dl>` +
        Object.entries(st.providers).map(([ds, ps]) => `<h3 style="margin-top:12px">${esc(ds)}</h3>` + table([{ h: "Provider", left: 1, f: x => esc(x[0]) }, { h: "State", f: x => x[1].ok ? '<span class="pos">connected</span>' : '<span class="neg">failed</span>' },
          { h: "Feed", f: x => x[1].realtime == null ? "—" : feedTag(x[1].realtime) }, { h: "Last checked", f: x => time(x[1].at) }, { h: "Message", left: 1, f: x => `<span class="mut">${esc(x[1].message || "")}</span>` }], Object.entries(ps))).join("");
      document.getElementById("notes").innerHTML = `<dl class="kv">${Object.entries(st.notes).map(([k, x]) => `<dt>${esc(k)}</dt><dd style="text-align:left">${esc(x)}</dd>`).join("")}</dl>`;
    } catch (e) { document.getElementById("srv").innerHTML = errorBox(e); }
  },
};
