/* Dependency-free SVG charts (works offline on a venue network). */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function niceTicks(min, max, n) {
    if (min === max) { min -= 1; max += 1; }
    const span = max - min, step0 = span / n, mag = Math.pow(10, Math.floor(Math.log10(step0)));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || mag * 10;
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step, out = [];
    for (let v = lo; v <= hi + step / 2; v += step) out.push(+v.toFixed(6));
    return out;
  }

  /** Multi-series time chart. series: [{name, color, points: [[tMs, value], ...]}] */
  function line(series, opts = {}) {
    const W = 560, H = 150, L = 40, R = 8, T = 8, B = 20;
    const pts = series.flatMap((s) => s.points).filter((p) => p[1] != null && isFinite(p[1]));
    if (!pts.length) return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(opts.label || "chart")}: no data"><text x="${W / 2}" y="${H / 2}" fill="#7F98B2" text-anchor="middle" font-size="12">No data in this time range</text></svg>`;
    let t0 = Math.min(...pts.map((p) => p[0])), t1 = Math.max(...pts.map((p) => p[0]));
    if (t1 === t0) t1 = t0 + 1;
    let y0 = Math.min(...pts.map((p) => p[1])), y1 = Math.max(...pts.map((p) => p[1]));
    (opts.thresholds || []).forEach((th) => { y0 = Math.min(y0, th.y); y1 = Math.max(y1, th.y); });
    if (opts.min != null) y0 = Math.min(y0, opts.min);
    if (opts.max != null) y1 = Math.max(y1, opts.max);
    const ticks = niceTicks(y0, y1, 4);
    y0 = ticks[0]; y1 = ticks[ticks.length - 1];
    const x = (t) => L + ((t - t0) / (t1 - t0)) * (W - L - R);
    const y = (v) => T + (1 - (v - y0) / (y1 - y0 || 1)) * (H - T - B);
    let g = "";
    ticks.forEach((v) => {
      g += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="#1D3854" stroke-width="1"/>`;
      g += `<text x="${L - 6}" y="${y(v) + 4}" fill="#7F98B2" font-size="10" text-anchor="end">${v}</text>`;
    });
    [t0, (t0 + t1) / 2, t1].forEach((t, i) => {
      const d = new Date(t);
      g += `<text x="${x(t)}" y="${H - 5}" fill="#7F98B2" font-size="10" text-anchor="${["start", "middle", "end"][i]}">${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</text>`;
    });
    (opts.thresholds || []).forEach((th) => {
      g += `<line x1="${L}" x2="${W - R}" y1="${y(th.y)}" y2="${y(th.y)}" stroke="${th.color || "#FF6B6B"}" stroke-dasharray="4 4" stroke-width="1"/>`;
      g += `<text x="${W - R - 2}" y="${y(th.y) - 3}" fill="${th.color || "#FF6B6B"}" font-size="10" text-anchor="end">${esc(th.label || th.y)}</text>`;
    });
    series.forEach((s) => {
      const p = s.points.filter((q) => q[1] != null && isFinite(q[1]));
      if (!p.length) return;
      const d = p.map((q, i) => `${i ? "L" : "M"}${x(q[0]).toFixed(1)},${y(q[1]).toFixed(1)}`).join("");
      g += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="1.8" stroke-linejoin="round"/>`;
    });
    return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${esc(opts.label || "chart")}">${g}</svg>`;
  }

  /** Scatter of the PCA fleet map. points: [{x, y, color, label, id}] */
  function scatter(points, opts = {}) {
    const W = 600, H = 300, P = 24;
    if (!points.length) return `<div class="empty">No scored vehicles yet</div>`;
    const xs = points.map((p) => p.x), ys = points.map((p) => p.y);
    const [x0, x1] = [Math.min(...xs), Math.max(...xs)], [y0, y1] = [Math.min(...ys), Math.max(...ys)];
    const sx = (v) => P + ((v - x0) / ((x1 - x0) || 1)) * (W - 2 * P);
    const sy = (v) => H - P - ((v - y0) / ((y1 - y0) || 1)) * (H - 2 * P);
    let g = `<line x1="${P}" x2="${W - P}" y1="${H - P}" y2="${H - P}" stroke="#2A4A6B"/><line x1="${P}" x2="${P}" y1="${P}" y2="${H - P}" stroke="#2A4A6B"/>`;
    g += `<text x="${W - P}" y="${H - 6}" fill="#7F98B2" font-size="10" text-anchor="end">PC1</text><text x="6" y="${P - 8}" fill="#7F98B2" font-size="10">PC2</text>`;
    points.forEach((p) => {
      g += `<circle cx="${sx(p.x).toFixed(1)}" cy="${sy(p.y).toFixed(1)}" r="${p.r || 6}" fill="${p.color}" data-id="${esc(p.id)}" data-label="${esc(p.label)}"><title>${esc(p.label)}</title></circle>`;
    });
    return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(opts.label || "fleet map")}">${g}</svg>`;
  }

  /** Circular health gauge (0–100). */
  function ring(value, color, label) {
    const r = 46, c = 2 * Math.PI * r, v = Math.max(0, Math.min(100, value ?? 0));
    return `<svg width="120" height="120" viewBox="0 0 120 120" role="img" aria-label="${esc(label)}">
      <circle cx="60" cy="60" r="${r}" fill="none" stroke="#1D3854" stroke-width="11"/>
      <circle cx="60" cy="60" r="${r}" fill="none" stroke="${color}" stroke-width="11" stroke-linecap="round"
        stroke-dasharray="${(c * v) / 100} ${c}" transform="rotate(-90 60 60)"/>
      <text x="60" y="58" text-anchor="middle" fill="#F4F6F8" font-size="26" font-weight="700">${value == null ? "–" : Math.round(v)}</text>
      <text x="60" y="78" text-anchor="middle" fill="#B8C7D6" font-size="11">health</text></svg>`;
  }

  /** Tiny inline sparkline. */
  function spark(values, color, w = 120, h = 28) {
    const v = values.filter((q) => q != null);
    if (v.length < 2) return "";
    const lo = Math.min(...v), hi = Math.max(...v);
    const d = v.map((q, i) => `${i ? "L" : "M"}${((i / (v.length - 1)) * w).toFixed(1)},${(h - 2 - ((q - lo) / ((hi - lo) || 1)) * (h - 4)).toFixed(1)}`).join("");
    return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><path d="${d}" fill="none" stroke="${color}" stroke-width="1.6"/></svg>`;
  }

  window.Charts = { line, scatter, ring, spark, esc };
})();
