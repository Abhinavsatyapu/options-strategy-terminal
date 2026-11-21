/* Minimal SVG line chart with markers, zero line and hover readout. */
function lineChart(el, { series, markers = [], height = 340, xfmt = v => v.toFixed(2), yfmt = v => money(v) }) {
  const W = el.clientWidth || 800, H = height, P = { l: 64, r: 16, t: 14, b: 28 };
  const pts = series.flatMap(s => s.points);
  if (!pts.length) { el.innerHTML = `<p class="mut">No data to plot.</p>`; return; }
  let x0 = Math.min(...pts.map(p => p[0])), x1 = Math.max(...pts.map(p => p[0]));
  let y0 = Math.min(0, ...pts.map(p => p[1])), y1 = Math.max(0, ...pts.map(p => p[1]));
  const pad = (y1 - y0) * 0.08 || 1; y0 -= pad; y1 += pad;
  const X = x => P.l + (x - x0) / (x1 - x0 || 1) * (W - P.l - P.r);
  const Y = y => P.t + (1 - (y - y0) / (y1 - y0 || 1)) * (H - P.t - P.b);
  const ticks = (a, b, n) => { const st = Math.pow(10, Math.floor(Math.log10((b - a) / n))); const m = [1, 2, 5, 10].find(m => (b - a) / (st * m) <= n) * st; const out = []; for (let v = Math.ceil(a / m) * m; v <= b; v += m) out.push(v); return out; };
  let s = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Payoff chart">`;
  ticks(y0, y1, 6).forEach(v => s += `<line x1="${P.l}" x2="${W - P.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="#36425A" stroke-width="${v === 0 ? 1.4 : .6}"/><text x="${P.l - 6}" y="${Y(v) + 4}" text-anchor="end">${yfmt(v)}</text>`);
  ticks(x0, x1, 8).forEach(v => s += `<text x="${X(v)}" y="${H - 8}" text-anchor="middle">${xfmt(v)}</text>`);
  // profit / loss fill under the first (primary) series
  const prim = series.find(q => q.fill);
  if (prim) {
    const d = prim.points.map((p, i) => `${i ? "L" : "M"}${X(p[0])},${Y(p[1])}`).join("");
    s += `<clipPath id="cu"><rect x="0" y="0" width="${W}" height="${Y(0)}"/></clipPath><clipPath id="cd"><rect x="0" y="${Y(0)}" width="${W}" height="${H}"/></clipPath>`;
    const area = `${d}L${X(prim.points.at(-1)[0])},${Y(0)}L${X(prim.points[0][0])},${Y(0)}Z`;
    s += `<path d="${area}" fill="rgba(56,193,163,.12)" clip-path="url(#cu)"/><path d="${area}" fill="rgba(238,108,92,.12)" clip-path="url(#cd)"/>`;
  }
  markers.forEach(m => {
    if (m.x < x0 || m.x > x1) return;
    s += `<line x1="${X(m.x)}" x2="${X(m.x)}" y1="${P.t}" y2="${H - P.b}" stroke="${m.color || "#E9B949"}" stroke-dasharray="${m.dash || "4 3"}" stroke-width="${m.w || 1.2}"/>`;
    s += `<text x="${X(m.x) + 4}" y="${P.t + 12 + (m.row || 0) * 13}" style="fill:${m.color || "#E9B949"}">${esc(m.label)}</text>`;
  });
  series.forEach(q => {
    const d = q.points.map((p, i) => `${i ? "L" : "M"}${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join("");
    s += `<path d="${d}" fill="none" stroke="${q.color}" stroke-width="${q.w || 2}" ${q.dash ? `stroke-dasharray="${q.dash}"` : ""}/>`;
  });
  s += `<line class="hx" x1="0" x2="0" y1="${P.t}" y2="${H - P.b}" stroke="#8A95A6" stroke-width=".8" visibility="hidden"/>`;
  s += `<rect x="${P.l}" y="${P.t}" width="${W - P.l - P.r}" height="${H - P.t - P.b}" fill="transparent" class="hit"/></svg>`;
  s += `<div class="legend">${series.map(q => `<span><i style="background:${q.color}"></i>${esc(q.name)}</span>`).join("")}<span class="readout"></span></div>`;
  el.innerHTML = s;
  const svg = el.querySelector("svg"), hx = svg.querySelector(".hx"), ro = el.querySelector(".readout");
  svg.querySelector(".hit").addEventListener("mousemove", ev => {
    const r = svg.getBoundingClientRect(); const px = (ev.clientX - r.left) * W / r.width;
    const x = x0 + (px - P.l) / (W - P.l - P.r) * (x1 - x0);
    hx.setAttribute("x1", px); hx.setAttribute("x2", px); hx.setAttribute("visibility", "visible");
    ro.innerHTML = `Price ${xfmt(x)}: ` + series.map(q => { const p = q.points.reduce((a, b) => Math.abs(b[0] - x) < Math.abs(a[0] - x) ? b : a); return `${esc(q.name)} ${yfmt(p[1])}`; }).join(", ");
  });
}
