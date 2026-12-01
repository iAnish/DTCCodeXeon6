/*
 * Fleet Insight dashboard (vanilla JS, no build step).
 * Talks to the Fleet Insight API (Intel Xeon 6 / Core Ultra) through nginx at /api/v1
 * and listens to Server-Sent Events at /api/v1/stream for live updates.
 */
(function () {
  "use strict";
  const CFG = Object.assign({ apiBase: "/api/v1", readApiKey: "", title: "Fleet Insight" }, window.FLEET_CONFIG || {});
  const { esc } = window.Charts;
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const VIEW = $("#view");

  const LEVEL_COLOR = { ok: "#3DDC97", watch: "#8FD3FF", warning: "#F5A623", critical: "#FF6B6B", unknown: "#7F98B2" };
  const LEVELS = ["critical", "warning", "watch", "ok", "unknown"];
  const URGENCY_TEXT = { immediate: "Immediate", within_24h: "Within 24 h", within_3_days: "Within 3 days", within_2_weeks: "Within 2 weeks", monitor: "Monitor" };

  const state = {
    filters: { levels: new Set(), type: "", q: "" },
    sort: { key: "level", dir: 1 },
    feed: [],
    sse: null,
    view: null,           // current view object: { onEvent(type, data) }
    system: null,
  };

  // ------------------------------------------------------------------ API
  async function api(path, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (CFG.readApiKey) headers["X-API-Key"] = CFG.readApiKey;
    const res = await fetch(CFG.apiBase + path, Object.assign({}, opts, { headers }));
    if (!res.ok) {
      let msg = `${res.status} ${res.statusText}`;
      try { msg = (await res.json()).error || msg; } catch (_) { /* not JSON */ }
      throw new Error(msg);
    }
    return res.json();
  }

  // ------------------------------------------------------------------ formatting
  const n = (v, d = 0) => (v == null || !isFinite(v) ? "–" : Number(v).toFixed(d));
  const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
  function ago(ms) {
    if (!ms) return "never";
    const s = Math.max(0, (Date.now() - ms) / 1000);
    if (s < 60) return `${Math.round(s)} s ago`;
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} d ago`;
  }
  const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const dateTime = (ms) => (ms ? new Date(ms).toLocaleString() : "–");
  const lvl = (l) => `<span class="lvl ${esc(l || "unknown")}">${esc(l || "unknown")}</span>`;
  const urg = (u) => (u ? `<span class="urg ${esc(u)}">${esc(URGENCY_TEXT[u] || u)}</span>` : "");
  function healthBar(h) {
    if (h == null) return '<span class="muted">–</span>';
    const c = h >= 70 ? LEVEL_COLOR.ok : h >= 45 ? LEVEL_COLOR.watch : h >= 25 ? LEVEL_COLOR.warning : LEVEL_COLOR.critical;
    return `<span class="health"><span class="track"><span class="fill" style="width:${h}%;background:${c}"></span></span><b>${h}</b></span>`;
  }
  const chips = (codes) => (codes || []).map((c) => `<span class="chip">${esc(c)}</span>`).join("") || '<span class="muted">none</span>';
  const vlink = (vin, label) => `#/vehicle/${encodeURIComponent(vin)}`;

  function toast(html, cls = "") {
    const el = document.createElement("div");
    el.className = `toast ${cls}`;
    el.innerHTML = html;
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), 6000);
  }

  function throttle(fn, ms) {
    let t = 0, timer = null;
    return function (...a) {
      const now = Date.now();
      clearTimeout(timer);
      if (now - t >= ms) { t = now; fn.apply(this, a); }
      else timer = setTimeout(() => { t = Date.now(); fn.apply(this, a); }, ms - (now - t));
    };
  }

  // ------------------------------------------------------------------ live events (SSE)
  function connectSSE() {
    if (state.sse) state.sse.close();
    const url = CFG.apiBase + "/stream" + (CFG.readApiKey ? `?token=${encodeURIComponent(CFG.readApiKey)}` : "");
    const es = new EventSource(url);
    state.sse = es;
    const live = $("#live");
    es.addEventListener("hello", () => { live.classList.remove("off"); live.querySelector("b").textContent = "Live"; });
    es.onerror = () => { live.classList.add("off"); live.querySelector("b").textContent = "Reconnecting"; };
    ["reading", "scores", "dtc", "diagnosis", "work_order"].forEach((type) =>
      es.addEventListener(type, (e) => {
        let data; try { data = JSON.parse(e.data); } catch (_) { return; }
        onGlobalEvent(type, data);
        if (state.view && state.view.onEvent) state.view.onEvent(type, data);
      }));
  }

  function pushFeed(item) {
    state.feed.unshift(item);
    state.feed.length = Math.min(state.feed.length, 80);
    const el = $("#feed");
    if (el) el.innerHTML = renderFeed();
  }

  function onGlobalEvent(type, d) {
    if (type === "dtc") {
      pushFeed({ t: d.ts, cls: "dtc", html: `<b>${esc(d.name || d.vin)}</b> new ${esc(d.kind)} code <span class="chip">${esc(d.code)}</span> ${esc(d.description || "")}`, vin: d.vin });
      if (d.severity >= 3) toast(`<b>${esc(d.name || d.vin)}</b>: ${esc(d.code)} ${esc(d.description)}`, "dtc");
    } else if (type === "diagnosis" && d.status === "done") {
      pushFeed({ t: d.ts, cls: "diag", html: `<b>AI diagnosis</b> for <a href="${vlink(d.vin)}">${esc(d.vin)}</a> ${urg(d.urgency)} ${esc(d.summary || "")} <span class="muted">(${esc(d.source)}, ${n((d.latency_ms || 0) / 1000, 1)} s)</span>`, vin: d.vin });
    } else if (type === "scores") {
      (d.vehicles || []).filter((v) => v.level === "critical").forEach((v) => {
        const key = `crit:${v.vin}`;
        if (!state[key]) {
          state[key] = true;
          pushFeed({ t: d.ts, cls: "critical", html: `<a href="${vlink(v.vin)}">${esc(v.vin)}</a> is <b>critical</b>: ${esc((v.failure_mode || "").replace(/_/g, " "))} (risk ${pct(v.risk)})`, vin: v.vin });
        }
      });
      (d.vehicles || []).filter((v) => v.level !== "critical").forEach((v) => { delete state[`crit:${v.vin}`]; });
    }
  }

  function renderFeed() {
    if (!state.feed.length) return '<div class="empty">Waiting for live events…</div>';
    return state.feed.map((e) => `<div class="ev ${e.cls}"><time>${clock(e.t)}</time><div>${e.html}</div></div>`).join("");
  }

  // ------------------------------------------------------------------ router
  const routes = [
    [/^#?\/?$/, viewFleet],
    [/^#\/vehicle\/(.+)$/, (m) => viewVehicle(decodeURIComponent(m[1]))],
    [/^#\/alerts$/, viewAlerts],
    [/^#\/diagnoses$/, viewDiagnoses],
    [/^#\/work-orders$/, viewWorkOrders],
    [/^#\/platform$/, viewPlatform],
  ];

  async function route() {
    const h = location.hash || "#/";
    if (state.view && state.view.destroy) state.view.destroy();
    state.view = null;
    const name = h.startsWith("#/vehicle") ? "fleet" : (h.replace(/^#\/?/, "") || "fleet");
    $$(".tabs a").forEach((a) => a.classList.toggle("active", a.dataset.route === name));
    for (const [re, fn] of routes) {
      const m = h.match(re);
      if (m) {
        VIEW.innerHTML = '<div class="loading">Loading…</div>';
        try { await fn(m); } catch (err) { VIEW.innerHTML = `<div class="panel"><h2>Could not load this view</h2><p class="muted">${esc(err.message)}</p><p class="muted">Check that the server is running and reachable at ${esc(CFG.apiBase)}.</p></div>`; }
        VIEW.focus({ preventScroll: true });
        return;
      }
    }
    VIEW.innerHTML = '<div class="panel">Page not found. <a href="#/">Back to fleet</a></div>';
  }

  // ================================================================== FLEET
  async function viewFleet() {
    const [summary, list, map] = await Promise.all([api("/fleet/summary"), api("/vehicles"), api("/fleet/map")]);
    let vehicles = list.vehicles;
    const lv = summary.levels;
    const total = summary.vehicles || 0;
    const batch = summary.ml_last_batch;

    VIEW.innerHTML = `
      <div class="page-head">
        <div><h1>Fleet status</h1><p>${total} vehicles · OBD-II diagnostics scored by ${batch && batch.backend === "openvino" ? `OpenVINO on the ${esc(batch.device)}` : "oneDAL"} and explained by Gemma 2 9B</p></div>
        <div class="row"><span class="muted small">${batch ? `Last ML batch: ${batch.n} vehicles in ${n(batch.ms, 1)} ms on ${batch.backend === "openvino" ? `${esc(batch.device)} (OpenVINO)` : "CPU (oneDAL)"}` : ""}</span></div>
      </div>
      <section class="grid g-kpi" aria-label="Key figures">
        ${kpi("Vehicles", total, `${summary.online} online now`)}
        ${kpi("Critical", lv.critical, "act today", "critical")}
        ${kpi("Warning", lv.warning, "schedule soon", "warning")}
        ${kpi("Watch", lv.watch, "monitor")}
        ${kpi("Fleet health", summary.avg_health ?? "–", "average score (0–100)", "accent")}
        ${kpi("Active DTCs", summary.active_dtcs, `${summary.mil_on} with check-engine lamp`)}
        ${kpi("AI diagnoses", summary.diagnoses_24h?.n ?? 0, summary.diagnoses_24h?.avg_ms ? `last 24 h · avg ${n(summary.diagnoses_24h.avg_ms / 1000, 1)} s` : "last 24 h")}
        ${kpi("Open work orders", summary.open_work_orders, `${summary.readings_24h} readings in 24 h`)}
      </section>

      <section class="grid g-3 mt">
        <div class="panel"><header><h2>Risk distribution</h2><span class="hint">click a segment to filter</span></header>
          <div class="stackbar" id="stackbar">${LEVELS.filter((l) => lv[l]).map((l) => `<div data-level="${l}" style="width:${(100 * lv[l]) / (total || 1)}%;background:${LEVEL_COLOR[l]};cursor:pointer" title="${l}: ${lv[l]}">${lv[l]}</div>`).join("")}</div>
          <div class="legend">${LEVELS.map((l) => `<span style="--c:${LEVEL_COLOR[l]}">${l} ${lv[l] || 0}</span>`).join("")}</div>
          <h3 class="mt">Vehicle types</h3>
          <div class="row mt">${Object.entries(summary.types).map(([k, v]) => `<span class="tag">${esc(k)} · ${v}</span>`).join("")}</div>
        </div>
        <div class="panel"><header><h2>Predicted failure modes</h2><span class="hint">vehicles not OK</span></header>
          ${bars(summary.failure_modes) || '<div class="empty">No developing faults detected</div>'}
        </div>
        <div class="panel"><header><h2>Most common active DTCs</h2></header>
          ${summary.top_dtcs.length ? summary.top_dtcs.map((c) => `<div class="hbar" style="grid-template-columns:70px 1fr 40px"><span class="chip">${esc(c.code)}</span><span class="small soft" title="${esc(c.description)}">${esc(c.description)}</span><span class="num">${c.vehicles}</span></div>`).join("") : '<div class="empty">No active codes</div>'}
        </div>
      </section>

      <section class="grid g-2 mt">
        <div class="panel scatter"><header><h2>Fleet signature map</h2><span class="hint">PCA of each vehicle’s sensor + DTC features (${batch && batch.backend === "openvino" ? esc(batch.device) + " · OpenVINO" : "oneDAL"}) · click a dot</span></header>
          <div id="map">${Charts.scatter(map.points.map((p) => ({ x: p.pca_x, y: p.pca_y, id: p.vin, color: LEVEL_COLOR[p.level] || LEVEL_COLOR.unknown, label: `${p.name || p.vin} · ${p.level} · ${p.failure_mode_label}`, r: p.level === "critical" ? 8 : 6 })), { label: "Fleet signature map" })}</div>
          <div class="legend">${LEVELS.slice(0, 4).map((l) => `<span style="--c:${LEVEL_COLOR[l]}">${l}</span>`).join("")}</div>
        </div>
        <div class="panel"><header><h2>Live events</h2><span class="hint">new DTCs, critical vehicles, AI diagnoses</span></header>
          <div class="feed" id="feed">${renderFeed()}</div>
        </div>
      </section>

      <section class="panel mt">
        <header><h2>Vehicles</h2>
          <div class="filters">
            ${LEVELS.slice(0, 4).map((l) => `<button class="f ${state.filters.levels.has(l) ? "on" : ""}" data-level="${l}" aria-pressed="${state.filters.levels.has(l)}">${l}</button>`).join("")}
            <select id="type-filter" aria-label="Vehicle type"><option value="">All types</option>${Object.keys(summary.types).map((t) => `<option ${state.filters.type === t ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>
            <input id="table-search" type="search" placeholder="Filter…" value="${esc(state.filters.q)}" aria-label="Filter vehicles" style="background:var(--panel-2);border:1px solid var(--line);border-radius:8px;padding:5px 9px">
          </div>
        </header>
        <div class="table-wrap"><table>
          <thead><tr>
            <th class="sort" data-k="level">Status</th><th class="sort" data-k="name">Vehicle</th><th>Type</th>
            <th class="sort" data-k="health">Health</th><th class="sort" data-k="failure_mode">Predicted issue</th><th>DTCs</th>
            <th class="sort" data-k="rul_days">RUL</th><th>RPM</th><th>Speed</th><th>Coolant</th><th>Volts</th><th class="sort" data-k="last_seen">Last seen</th><th>Latest AI summary</th>
          </tr></thead>
          <tbody id="vtbody"></tbody>
        </table></div>
      </section>`;

    const renderRows = () => {
      const f = state.filters;
      let rows = vehicles.filter((v) => (!f.levels.size || f.levels.has(v.level)) && (!f.type || v.vehicle_type === f.type) &&
        (!f.q || [v.vin, v.name, ...(v.dtc_codes || [])].some((s) => (s || "").toLowerCase().includes(f.q.toLowerCase()))));
      const { key, dir } = state.sort;
      const order = { critical: 0, warning: 1, watch: 2, ok: 3, unknown: 4 };
      rows.sort((a, b) => {
        let x = a[key], y = b[key];
        if (key === "level") { x = order[x]; y = order[y]; if (x === y) return (b.risk || 0) - (a.risk || 0); }
        if (x == null) return 1; if (y == null) return -1;
        return (x > y ? 1 : x < y ? -1 : 0) * dir;
      });
      $("#vtbody").innerHTML = rows.map((v) => `
        <tr class="click" data-vin="${esc(v.vin)}" id="row-${esc(v.vin)}">
          <td>${lvl(v.level)}${v.mil_on ? ' <span title="Check-engine lamp on" class="chip">MIL</span>' : ""}</td>
          <td><div class="vname">${esc(v.name || v.vin)}</div><div class="vin">${esc(v.vin)}</div></td>
          <td><span class="tag">${esc(v.vehicle_type || "–")}</span></td>
          <td>${healthBar(v.health)}</td>
          <td>${v.failure_mode && v.failure_mode !== "healthy" ? esc(v.failure_mode_label) : '<span class="muted">none</span>'}</td>
          <td>${chips(v.dtc_codes)}</td>
          <td class="num">${v.rul_days != null ? `${n(v.rul_days, 0)} d` : "–"}</td>
          <td class="num live-rpm">${n(v.live.rpm)}</td><td class="num live-speed">${n(v.live.speed_kmh)}</td>
          <td class="num live-coolant">${n(v.live.coolant_c)}</td><td class="num live-volt">${n(v.live.module_voltage_v, 1)}</td>
          <td class="small ${v.online ? "" : "muted"}">${v.online ? "online" : ago(v.last_seen)}</td>
          <td class="small soft" style="max-width:320px">${v.last_diagnosis ? `${urg(v.last_urgency)} ${esc(v.last_diagnosis)}` : '<span class="muted">–</span>'}</td>
        </tr>`).join("") || `<tr><td colspan="13" class="empty">No vehicles match. Start the Android app or the fleet simulator to send data.</td></tr>`;
    };
    renderRows();

    // ---- interactions
    $("#vtbody").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-vin]"); if (tr && !e.target.closest("a")) location.hash = vlink(tr.dataset.vin); });
    $$(".filters button.f").forEach((b) => b.addEventListener("click", () => {
      const l = b.dataset.level; state.filters.levels.has(l) ? state.filters.levels.delete(l) : state.filters.levels.add(l);
      b.classList.toggle("on"); b.setAttribute("aria-pressed", state.filters.levels.has(l)); renderRows();
    }));
    $("#stackbar").addEventListener("click", (e) => { const l = e.target.dataset.level; if (!l) return; state.filters.levels = new Set([l]); $$(".filters button.f").forEach((b) => b.classList.toggle("on", b.dataset.level === l)); renderRows(); $("#vtbody").scrollIntoView({ behavior: "smooth", block: "start" }); });
    $("#type-filter").addEventListener("change", (e) => { state.filters.type = e.target.value; renderRows(); });
    $("#table-search").addEventListener("input", (e) => { state.filters.q = e.target.value; renderRows(); });
    $$("th.sort").forEach((th) => th.addEventListener("click", () => { const k = th.dataset.k; state.sort = { key: k, dir: state.sort.key === k ? -state.sort.dir : (k === "health" ? 1 : -1) }; if (k === "level") state.sort.dir = 1; renderRows(); }));
    $("#map").addEventListener("click", (e) => { const id = e.target.dataset && e.target.dataset.id; if (id) location.hash = vlink(id); });

    const refresh = throttle(async () => {
      try { vehicles = (await api("/vehicles")).vehicles; renderRows(); } catch (_) { /* keep last data */ }
    }, 4000);
    const refreshAll = throttle(() => { if (location.hash === "" || location.hash === "#/") viewFleet(); }, 20000);

    state.view = {
      onEvent(type, d) {
        if (type === "reading") {
          const row = document.getElementById(`row-${d.vin}`);
          if (!row) return refresh();
          const p = d.pids || {};
          const set = (cls, v) => { const c = row.querySelector(cls); if (c) c.textContent = v; };
          set(".live-rpm", n(p.rpm)); set(".live-speed", n(p.speed_kmh)); set(".live-coolant", n(p.coolant_c)); set(".live-volt", n(p.module_voltage_v, 1));
          const v = vehicles.find((x) => x.vin === d.vin); if (v) v.live = Object.assign(v.live || {}, { rpm: p.rpm, speed_kmh: p.speed_kmh, coolant_c: p.coolant_c, module_voltage_v: p.module_voltage_v });
        } else if (type === "scores" || type === "diagnosis" || type === "dtc") {
          refresh(); refreshAll();
        }
      },
    };
  }

  function kpi(label, value, sub, cls = "") {
    return `<div class="kpi ${cls}"><div class="label">${esc(label)}</div><div class="value">${esc(value ?? 0)}</div><div class="sub">${esc(sub || "")}</div></div>`;
  }
  function bars(obj, color = "#4FB3FF") {
    const entries = Object.entries(obj || {});
    if (!entries.length) return "";
    const max = Math.max(...entries.map((e) => e[1]));
    return entries.map(([k, v]) => `<div class="hbar"><span>${esc(k)}</span><span class="track"><span class="fill" style="width:${(100 * v) / max}%;background:${color}"></span></span><span class="num">${v}</span></div>`).join("");
  }

  // ================================================================== VEHICLE
  const GAUGES = [
    ["rpm", "RPM", "", 0], ["speed_kmh", "Speed", "km/h", 0], ["coolant_c", "Coolant", "°C", 0, (v) => (v > 110 ? "bad" : v > 104 ? "alert" : "")],
    ["engine_load_pct", "Engine load", "%", 0], ["throttle_pct", "Throttle", "%", 0], ["maf_gps", "MAF", "g/s", 1],
    ["map_kpa", "MAP", "kPa", 0], ["intake_air_c", "Intake air", "°C", 0],
    ["stft_b1_pct", "STFT B1", "%", 1, (v) => (Math.abs(v) > 15 ? "alert" : "")], ["ltft_b1_pct", "LTFT B1", "%", 1, (v) => (Math.abs(v) > 20 ? "bad" : Math.abs(v) > 10 ? "alert" : "")],
    ["stft_b2_pct", "STFT B2", "%", 1, (v) => (Math.abs(v) > 15 ? "alert" : "")], ["ltft_b2_pct", "LTFT B2", "%", 1, (v) => (Math.abs(v) > 20 ? "bad" : Math.abs(v) > 10 ? "alert" : "")],
    ["module_voltage_v", "Module voltage", "V", 2, (v) => (v < 12.5 ? "bad" : v < 13.2 ? "alert" : "")], ["timing_adv_deg", "Timing adv.", "°", 1],
    ["fuel_level_pct", "Fuel level", "%", 0, (v) => (v < 12 ? "alert" : "")], ["oil_temp_c", "Oil temp", "°C", 0], ["ambient_c", "Ambient", "°C", 0],
    ["baro_kpa", "Baro", "kPa", 0], ["runtime_s", "Run time", "s", 0], ["dist_mil_km", "Dist. with MIL", "km", 0], ["dist_since_clear_km", "Since codes cleared", "km", 0],
  ];
  const CHARTS = [
    { title: "Coolant temperature (°C)", s: [["coolant_c", "#F5A623", "Coolant"], ["oil_temp_c", "#FF9F8F", "Oil"]], th: [{ y: 105, label: "105 °C" }] },
    { title: "Fuel trims (%)", s: [["ltft_b1_pct", "#4FB3FF", "LTFT B1"], ["ltft_b2_pct", "#8FD3FF", "LTFT B2"], ["stft_b1_pct", "#7F98B2", "STFT B1"]], th: [{ y: 20, label: "+20 % lean", color: "#F5A623" }, { y: -20, label: "−20 % rich", color: "#F5A623" }] },
    { title: "Control module voltage (V)", s: [["module_voltage_v", "#3DDC97", "Voltage"]], th: [{ y: 13.2, label: "13.2 V min charging", color: "#F5A623" }] },
    { title: "Engine speed (RPM)", s: [["rpm", "#4FB3FF", "RPM"]] },
    { title: "Vehicle speed (km/h) & load (%)", s: [["speed_kmh", "#B8C7D6", "Speed"], ["engine_load_pct", "#F5A623", "Load"]] },
    { title: "Mass air flow (g/s)", s: [["maf_gps", "#8FD3FF", "MAF"]] },
  ];

  async function viewVehicle(vin) {
    let minutes = 60;
    let detail = await api(`/vehicles/${encodeURIComponent(vin)}`);
    let readings = await api(`/vehicles/${encodeURIComponent(vin)}/readings?minutes=${minutes}`);
    let diags = (await api(`/vehicles/${encodeURIComponent(vin)}/diagnoses`)).diagnoses;
    let hist = (await api(`/vehicles/${encodeURIComponent(vin)}/risk-history?minutes=1440`)).history;
    let running = diags.find((d) => d.status === "queued" || d.status === "running");
    let pollTimer = null;

    const v = detail.vehicle, s = detail.score || {};
    VIEW.innerHTML = `
      <div class="page-head">
        <div class="vhead">
          <a href="#/" class="btn ghost" style="padding:6px 10px;border:1px solid var(--line);border-radius:8px">← Fleet</a>
          <div><h1>${esc(v.name || v.vin)}</h1><div class="vin">${esc(v.vin)}</div></div>
          <div class="meta">${lvl(s.level)} <span class="tag">${esc(v.vehicle_type || "vehicle")}</span>
            ${v.make ? `<span class="tag">${esc([v.make, v.model, v.year].filter(Boolean).join(" "))}</span>` : ""}
            ${v.fuel ? `<span class="tag">${esc(v.fuel)}</span>` : ""}
            ${v.mil_on ? '<span class="chip">Check-engine lamp ON</span>' : '<span class="tag">MIL off</span>'}
            <span class="tag" id="online-tag">${v.online ? "● online" : `last seen ${ago(v.last_seen)}`}</span>
            ${v.protocol ? `<span class="tag" title="OBD protocol">${esc(v.protocol)}</span>` : ""}</div>
        </div>
        <div class="row"><button class="btn" id="diag-btn">Run AI diagnosis</button></div>
      </div>

      <div class="grid g-vehicle">
        <div class="stack">
          <div class="panel"><header><h2>Health (classical ML)</h2><span class="hint">${s.ts ? `scored ${ago(s.ts)}` : ""}</span></header>
            <div class="ring">${Charts.ring(s.health, LEVEL_COLOR[s.level] || LEVEL_COLOR.unknown, "Health score")}
              <dl class="kv"><dt>Risk</dt><dd>${pct(s.risk)}</dd><dt>Predicted</dt><dd>${esc(s.failure_mode_label || "–")}</dd>
              <dt>Anomaly</dt><dd>${n(s.anomaly, 2)} <span class="muted small">(&gt;1 unusual)</span></dd>
              <dt>RUL</dt><dd>${s.rul_days != null ? `${n(s.rul_days, 1)} days · ${esc(s.rul_component)}` : '<span class="muted">not enough trend data</span>'}</dd></dl></div>
            <h3 class="mt">Failure-mode probabilities</h3>
            ${Object.entries(s.mode_probs || {}).slice(0, 5).map(([k, p]) => `<div class="hbar" style="grid-template-columns:150px 1fr 44px"><span class="small">${esc(k.replace(/_/g, " "))}</span><span class="track"><span class="fill" style="width:${p * 100}%;background:${k === "healthy" ? LEVEL_COLOR.ok : "#4FB3FF"}"></span></span><span class="num">${pct(p)}</span></div>`).join("") || '<div class="muted">Not scored yet</div>'}
            <h3 class="mt">Risk, last 24 h</h3>
            <div>${Charts.spark(hist.map((h) => h.risk), "#F5A623", 300, 40) || '<span class="muted small">no history yet</span>'}</div>
          </div>
          <div class="panel"><header><h2>Freeze frame</h2></header>${renderFreeze(detail.freeze_frame)}</div>
          <div class="panel"><header><h2>Work orders</h2></header><div id="wo-list">${renderVehicleWO(detail.work_orders)}</div></div>
        </div>

        <div class="stack">
          <div class="panel ai" id="ai-panel"></div>
          <div class="panel"><header><h2>Live readings</h2><span class="hint" id="live-ts">${detail.latest ? `updated ${clock(detail.latest.ts)}` : "no data"}</span></header>
            <div class="gauge-grid" id="gauges">${renderGauges(detail.latest)}</div></div>
          <div class="panel"><header><h2>Diagnostic trouble codes</h2><span class="hint">active first · SAE J2012 definitions</span></header>${renderDtcTable(detail.dtcs)}</div>
          <div class="panel"><header><h2>Trends</h2>
            <div class="filters">${[15, 60, 360, 1440].map((m) => `<button class="f ${m === minutes ? "on" : ""}" data-min="${m}">${m < 60 ? m + " min" : m / 60 + " h"}</button>`).join("")}</div></header>
            <div class="charts" id="charts"></div></div>
          <div class="panel"><header><h2>Diagnosis history</h2></header><div id="diag-history"></div></div>
        </div>
      </div>`;

    const drawCharts = () => {
      const cols = readings.columns, idx = Object.fromEntries(cols.map((c, i) => [c, i]));
      $("#charts").innerHTML = CHARTS.map((c) => {
        const series = c.s.map(([k, color, name]) => ({ name, color, points: readings.rows.map((r) => [r[idx.ts], r[idx[k]]]) }));
        const has = series.filter((x) => x.points.some((p) => p[1] != null));
        return `<div class="chart"><h3>${esc(c.title)}</h3><div class="lg">${has.map((x) => `<span style="--c:${x.color}">${esc(x.name)}</span>`).join("")}</div>${Charts.line(has, { thresholds: c.th, label: c.title })}</div>`;
      }).join("");
    };
    const drawHistory = () => {
      $("#diag-history").innerHTML = diags.length ? `<table><thead><tr><th>When</th><th>Trigger</th><th>Source</th><th>Urgency</th><th>Summary</th><th class="num">Latency</th></tr></thead><tbody>${diags.map((d) => `
        <tr><td class="small">${dateTime(d.ts)}</td><td><span class="tag">${esc(d.trigger)}</span></td><td>${d.source ? `<span class="src ${esc(d.source)}">${esc(d.source === "llm" ? d.model : "rules")}</span>` : esc(d.status)}</td>
        <td>${urg(d.urgency)}</td><td class="small">${esc(d.summary || d.error || "")}</td><td class="num small">${d.latency_ms ? n(d.latency_ms / 1000, 1) + " s" : "–"}</td></tr>`).join("")}</tbody></table>` : '<div class="empty">No diagnoses yet. Press “Run AI diagnosis”.</div>';
    };
    const drawAI = () => {
      const panel = $("#ai-panel");
      const last = diags.find((d) => d.status === "done");
      const btn = $("#diag-btn");
      btn.disabled = !!running;
      btn.innerHTML = running ? '<span class="spinner"></span> Diagnosing…' : "Run AI diagnosis";
      if (running) {
        panel.innerHTML = `<header><h2>AI diagnosis · Gemma 2 9B Instruct</h2></header><p><span class="spinner"></span> ${running.status === "queued" ? "Queued" : "Reasoning over DTCs, sensor trends, oneDAL results and retrieved manuals"}… <span class="muted">started ${ago(running.ts)}</span></p>${last ? `<p class="muted small">Previous result below.</p>${renderDiagnosis(last)}` : ""}`;
      } else if (last) {
        panel.innerHTML = `<header><h2>AI diagnosis · Gemma 2 9B Instruct</h2><span class="hint">${dateTime(last.ts)}</span></header>${renderDiagnosis(last)}`;
      } else {
        panel.innerHTML = `<header><h2>AI diagnosis · Gemma 2 9B Instruct</h2></header><div class="empty">No diagnosis yet. The server diagnoses automatically at warning/critical, or press “Run AI diagnosis”.</div>`;
      }
      const wo = $("#wo-btn");
      if (wo) wo.addEventListener("click", async () => {
        wo.disabled = true;
        try { const r = await api("/work-orders", { method: "POST", body: JSON.stringify({ vin, diagnosis_id: Number(wo.dataset.id) }) }); toast(`Draft work order #${r.id} created`); detail = await api(`/vehicles/${encodeURIComponent(vin)}`); $("#wo-list").innerHTML = renderVehicleWO(detail.work_orders); }
        catch (err) { toast(`Could not create work order: ${esc(err.message)}`, "critical"); wo.disabled = false; }
      });
    };
    const reloadDiags = async () => {
      diags = (await api(`/vehicles/${encodeURIComponent(vin)}/diagnoses`)).diagnoses;
      running = diags.find((d) => d.status === "queued" || d.status === "running");
      drawAI(); drawHistory();
      if (!running) clearInterval(pollTimer);
    };
    drawCharts(); drawHistory(); drawAI();
    if (running) pollTimer = setInterval(reloadDiags, 4000);

    $("#diag-btn").addEventListener("click", async () => {
      try {
        const r = await api(`/vehicles/${encodeURIComponent(vin)}/diagnose`, { method: "POST" });
        running = { id: r.id, status: "queued", ts: Date.now() };
        drawAI();
        clearInterval(pollTimer); pollTimer = setInterval(reloadDiags, 4000);  // fallback if SSE is blocked
      } catch (err) { toast(`Diagnosis failed to start: ${esc(err.message)}`, "critical"); }
    });
    $$(".filters button.f[data-min]").forEach((b) => b.addEventListener("click", async () => {
      minutes = Number(b.dataset.min);
      $$(".filters button.f[data-min]").forEach((x) => x.classList.toggle("on", x === b));
      readings = await api(`/vehicles/${encodeURIComponent(vin)}/readings?minutes=${minutes}`);
      drawCharts();
    }));

    const redrawCharts = throttle(drawCharts, 3000);
    const reloadScore = throttle(async () => {
      if (!location.hash.includes(encodeURIComponent(vin))) return;
      detail = await api(`/vehicles/${encodeURIComponent(vin)}`);
    }, 5000);
    state.view = {
      destroy() { clearInterval(pollTimer); },
      onEvent(type, d) {
        if (d.vin !== vin && type !== "scores") return;
        if (type === "reading") {
          $("#gauges").innerHTML = renderGauges(Object.assign({}, d.pids, { ts: d.t }));
          $("#live-ts").textContent = `updated ${clock(d.t)}`;
          $("#online-tag").textContent = "● online";
          const row = readings.columns.map((c) => (c === "ts" ? d.t : c === "mil_on" ? (d.mil_on ? 1 : 0) : d.pids[c] ?? null));
          readings.rows.push(row);
          const cutoff = Date.now() - minutes * 60000;
          while (readings.rows.length && readings.rows[0][0] < cutoff) readings.rows.shift();
          redrawCharts();
        } else if (type === "diagnosis") {
          reloadDiags();
          if (d.status === "done") toast(`AI diagnosis ready (${esc(d.source)}, ${n((d.latency_ms || 0) / 1000, 1)} s)`);
        } else if (type === "scores" && (d.vehicles || []).some((x) => x.vin === vin)) {
          reloadScore();
        } else if (type === "dtc") {
          toast(`New ${esc(d.kind)} code <b>${esc(d.code)}</b>: ${esc(d.description)}`, "dtc");
        }
      },
    };
  }

  function renderGauges(latest) {
    if (!latest) return '<div class="empty">No readings yet</div>';
    return GAUGES.filter(([k]) => latest[k] != null).map(([k, label, unit, d, alert]) => {
      const v = latest[k];
      return `<div class="gauge ${alert ? alert(v) : ""}"><div class="k">${esc(label)}</div><div class="v">${n(v, d)}<span class="u">${esc(unit)}</span></div></div>`;
    }).join("");
  }

  function renderDtcTable(dtcs) {
    if (!dtcs || !dtcs.length) return '<div class="empty">No trouble codes reported</div>';
    return `<div class="table-wrap"><table><thead><tr><th>Code</th><th>Type</th><th>Description</th><th>System</th><th>Severity</th><th>First seen</th><th>Last seen</th><th class="num">Count</th><th>State</th></tr></thead><tbody>${dtcs.map((d) => `
      <tr><td><span class="chip ${d.kind === "pending" ? "pending" : ""}">${esc(d.code)}</span></td><td>${esc(d.kind)}</td><td>${esc(d.description)}</td>
      <td class="small soft">${esc(d.system)}${d.generic === false ? " · OEM" : ""}</td><td>${"●".repeat(d.severity)}<span class="muted">${"●".repeat(3 - d.severity)}</span> <span class="small soft">${["", "low", "moderate", "high"][d.severity]}</span></td>
      <td class="small">${dateTime(d.first_seen)}</td><td class="small">${ago(d.last_seen)}</td><td class="num">${d.occurrences}</td><td>${d.active ? '<b style="color:var(--amber)">active</b>' : '<span class="muted">cleared</span>'}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function renderFreeze(ff) {
    if (!ff) return '<div class="empty">No freeze frame stored</div>';
    const labels = Object.fromEntries(GAUGES.map((g) => [g[0], `${g[1]}${g[2] ? " (" + g[2] + ")" : ""}`]));
    return `<p>Captured ${dateTime(ff.ts)} for <span class="chip">${esc(ff.dtc || "?")}</span></p><dl class="kv">${Object.entries(ff.data || {}).map(([k, v]) => `<dt>${esc(labels[k] || k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`;
  }

  function renderVehicleWO(list) {
    if (!list || !list.length) return '<div class="muted small">No work orders. Create one from an AI diagnosis.</div>';
    return list.map((w) => `<div class="row" style="margin:6px 0"><span class="tag">#${w.id}</span><span class="tag">${esc(w.priority)}</span><span>${esc(w.title)}</span><span class="spacer"></span><span class="tag">${esc(w.status)}</span></div>`).join("") + '<p class="small"><a href="#/work-orders">All work orders →</a></p>';
  }

  function renderDiagnosis(d) {
    const r = d.result || {};
    const safe = { yes: "Safe to drive", limited: "Drive with care", no: "Do not drive" }[r.safe_to_drive] || "";
    return `
      <div class="row">${urg(r.urgency)} <span class="tag">${esc(safe)}</span> <span class="src ${esc(d.source)}">${d.source === "llm" ? "LLM · " + esc(d.model) : "Rule-based fallback (LLM offline)"}</span>
        <span class="muted small">${d.latency_ms ? `${n(d.latency_ms / 1000, 1)} s` : ""}${r.usage ? ` · ${r.usage.prompt_tokens || "?"} → ${r.usage.completion_tokens || "?"} tokens` : ""} · ${esc(d.trigger)}</span></div>
      <p class="summary">${esc(r.summary)}</p>
      <div class="grid g-2e">
        <div><h3>Likely root causes</h3><ol>${(r.root_causes || []).map((c) => `<li><b>${esc(c.cause)}</b> <span class="tag">${esc(c.likelihood)}</span><div class="small soft">${esc(c.evidence)}</div></li>`).join("")}</ol></div>
        <div><h3>Recommended actions</h3><ol>${(r.recommended_actions || []).map((a) => `<li>${esc(a.step)}<span class="who">${esc(a.who)}</span></li>`).join("")}</ol>
          ${(r.parts_likely || []).length ? `<p class="small"><b>Parts likely:</b> ${r.parts_likely.map(esc).join(", ")}</p>` : ""}
          ${r.estimated_labor_hours != null ? `<p class="small"><b>Estimated labour:</b> ${n(r.estimated_labor_hours, 1)} h</p>` : ""}</div>
      </div>
      ${r.driver_message ? `<div class="driver"><b>Message to driver:</b> ${esc(r.driver_message)}</div>` : ""}
      <div class="mt"><span class="small soft">Evidence cited:</span> ${(r.citations || []).map((c) => `<span class="chip cite">${esc(c)}</span>`).join("") || '<span class="muted small">none</span>'}</div>
      <div class="row mt"><button class="btn ghost" id="wo-btn" data-id="${d.id}">Create work order</button>
        <a class="small" href="${CFG.apiBase}/diagnoses/${d.id}" target="_blank" rel="noopener">Full evidence & prompt inputs (JSON)</a></div>`;
  }

  // ================================================================== ALERTS
  async function viewAlerts() {
    const a = await api("/alerts");
    VIEW.innerHTML = `
      <div class="page-head"><div><h1>Alerts</h1><p>Vehicles at warning or critical, and the newest trouble codes</p></div></div>
      <div class="grid g-2">
        <div class="stack">${a.vehicles.length ? a.vehicles.map((v) => `
          <a class="panel" href="${vlink(v.vin)}" style="display:block;color:inherit;text-decoration:none">
            <div class="row">${lvl(v.level)}<b>${esc(v.name || v.vin)}</b><span class="vin">${esc(v.vin)}</span><span class="spacer"></span>${healthBar(v.health)}</div>
            <p style="margin:8px 0 4px">${esc(v.failure_mode_label || "")} ${v.rul_days != null ? `· RUL ${n(v.rul_days, 0)} d (${esc(v.rul_component)})` : ""}</p>
            <div>${chips(v.dtc_codes)}</div>
            ${v.last_diagnosis ? `<p class="small soft" style="margin:8px 0 0">${urg(v.last_urgency)} ${esc(v.last_diagnosis)}</p>` : ""}
          </a>`).join("") : '<div class="panel empty">No vehicles at warning or critical 🎉</div>'}</div>
        <div class="panel"><header><h2>Newest active codes</h2></header>${a.recent_dtcs.length ? `<table><tbody>${a.recent_dtcs.map((d) => `
          <tr class="click" onclick="location.hash='${vlink(d.vin)}'"><td><span class="chip ${d.kind === "pending" ? "pending" : ""}">${esc(d.code)}</span></td><td><b>${esc(d.name || d.vin)}</b><div class="small soft">${esc(d.description)}</div></td><td class="small muted">${ago(d.first_seen)}</td></tr>`).join("")}</tbody></table>` : '<div class="empty">No active codes</div>'}</div>
      </div>`;
    state.view = { onEvent: throttle((t) => { if (t === "scores" || t === "dtc") viewAlerts(); }, 10000) };
  }

  // ================================================================== DIAGNOSES
  async function viewDiagnoses() {
    const { diagnoses } = await api("/diagnoses?limit=200");
    const done = diagnoses.filter((d) => d.status === "done");
    const llm = done.filter((d) => d.source === "llm");
    const avg = llm.length ? llm.reduce((s, d) => s + (d.latency_ms || 0), 0) / llm.length : null;
    VIEW.innerHTML = `
      <div class="page-head"><div><h1>AI diagnoses</h1><p>Gemma 2 9B Instruct, grounded in DTCs, sensor trends, oneDAL results and retrieved manuals</p></div></div>
      <section class="grid g-kpi">${kpi("Diagnoses", done.length, "shown below")}${kpi("By LLM", llm.length, "rest: rule-based fallback", "accent")}${kpi("Avg latency", avg ? n(avg / 1000, 1) + " s" : "–", "LLM only")}${kpi("In progress", diagnoses.length - done.length, "queued or running")}</section>
      <div class="panel mt table-wrap"><table><thead><tr><th>When</th><th>Vehicle</th><th>Trigger</th><th>Source</th><th>Urgency</th><th>Summary</th><th class="num">Latency</th></tr></thead><tbody>
      ${diagnoses.map((d) => `<tr class="click" onclick="location.hash='${vlink(d.vin)}'"><td class="small">${dateTime(d.ts)}</td><td><b>${esc(d.name || d.vin)}</b><div class="vin">${esc(d.vin)}</div></td>
        <td><span class="tag">${esc(d.trigger)}</span></td><td>${d.source ? `<span class="src ${esc(d.source)}">${esc(d.source === "llm" ? d.model : "rules")}</span>` : `<span class="spinner"></span> ${esc(d.status)}`}</td>
        <td>${urg(d.urgency)}</td><td class="small" style="max-width:520px">${esc(d.summary || d.error || "")}</td><td class="num small">${d.latency_ms ? n(d.latency_ms / 1000, 1) + " s" : "–"}</td></tr>`).join("") || '<tr><td colspan="7" class="empty">No diagnoses yet</td></tr>'}
      </tbody></table></div>`;
    state.view = { onEvent: throttle((t) => { if (t === "diagnosis") viewDiagnoses(); }, 5000) };
  }

  // ================================================================== WORK ORDERS
  async function viewWorkOrders() {
    const { work_orders } = await api("/work-orders");
    const STATUSES = ["draft", "approved", "in_progress", "done", "cancelled"];
    VIEW.innerHTML = `
      <div class="page-head"><div><h1>Work orders</h1><p>Drafted from AI diagnoses; a person approves every one</p></div></div>
      <div class="panel table-wrap"><table><thead><tr><th>#</th><th>Created</th><th>Vehicle</th><th>Priority</th><th>Title</th><th>Actions / parts</th><th>Assignee</th><th>Status</th></tr></thead><tbody>
      ${work_orders.map((w) => `<tr><td>${w.id}</td><td class="small">${dateTime(w.created)}</td><td><a href="${vlink(w.vin)}"><b>${esc(w.name || w.vin)}</b></a><div class="vin">${esc(w.vin)}</div></td>
        <td><span class="tag">${esc(w.priority)}</span></td><td>${esc(w.title)}</td>
        <td class="small soft">${((w.details && w.details.actions) || []).map((a) => esc(a.step)).join("; ")}${w.details && w.details.parts && w.details.parts.length ? `<div><b>Parts:</b> ${w.details.parts.map(esc).join(", ")}</div>` : ""}</td>
        <td><input data-id="${w.id}" class="assignee" value="${esc(w.assignee || "")}" placeholder="Technician" style="width:120px;background:var(--panel-2);border:1px solid var(--line);border-radius:6px;padding:4px 7px"></td>
        <td><select data-id="${w.id}" class="wo-status" aria-label="Status">${STATUSES.map((s) => `<option ${s === w.status ? "selected" : ""}>${s}</option>`).join("")}</select></td></tr>`).join("") || '<tr><td colspan="8" class="empty">No work orders yet</td></tr>'}
      </tbody></table></div>`;
    const patch = async (id, body) => { try { await api(`/work-orders/${id}`, { method: "PATCH", body: JSON.stringify(body) }); toast(`Work order #${id} updated`); } catch (err) { toast(esc(err.message), "critical"); } };
    $$(".wo-status").forEach((s) => s.addEventListener("change", () => patch(s.dataset.id, { status: s.value })));
    $$(".assignee").forEach((s) => s.addEventListener("change", () => patch(s.dataset.id, { assignee: s.value })));
  }

  // ================================================================== PLATFORM
  async function viewPlatform() {
    const sys = await api("/system");
    state.system = sys;
    const c = sys.cpu, o = sys.onedal, l = sys.llm, ms = o.model_stats || {};
    const mb = sys.ml_backend || {}, ovs = (mb.openvino || {}), ovd = sys.openvino;
    const par = ovs.parity_vs_sklearn;
    const flag = (ok) => (ok ? '<span class="check">✓ yes</span>' : '<span class="cross">✗ no</span>');
    VIEW.innerHTML = `
      <div class="page-head"><div><h1>Platform</h1><p>${esc(sys.server.name)} · API ${esc(sys.server.version)}</p></div></div>
      <div class="grid g-2e">
        <div class="panel"><header><h2>Processor</h2><span class="badge">${esc(c.family)}</span></header>
          <dl class="kv"><dt>Model</dt><dd>${esc(c.model)}</dd><dt>Logical CPUs</dt><dd>${esc(c.logical_cpus)}</dd><dt>Sockets</dt><dd>${esc(c.sockets ?? "–")}</dd><dt>Memory</dt><dd>${esc(c.memory_gb ?? "–")} GB</dd>
          <dt>Server profile</dt><dd>${esc(sys.server.profile)}</dd></dl>
          <h3 class="mt">AI instruction sets</h3>
          <dl class="kv">${Object.entries(c.flags).map(([k, v]) => `<dt class="mono">${esc(k)}</dt><dd>${flag(v)}</dd>`).join("")}</dl></div>
        <div class="stack">
          <div class="panel"><header><h2>Classical ML ${mb.requested === "openvino" ? "training" : ""} · oneDAL</h2><span class="badge">Intel® Extension for Scikit-learn</span></header>
            <dl class="kv"><dt>Acceleration</dt><dd>${o.enabled && !o.error ? `<span class="check">✓ patch_sklearn() active</span> <span class="muted small">${esc(o.patched_estimators ?? "")} estimators on oneDAL</span>` : `<span class="cross">✗ stock scikit-learn</span> <span class="muted small">${esc(o.error || "")}</span>${o.hint ? `<br><span class="small" style="color:var(--amber)">Fix: ${esc(o.hint)}</span>` : ""}`}</dd>
            <dt>scikit-learn-intelex</dt><dd>${esc(o.version || "–")}</dd><dt>oneDAL runtime</dt><dd>${esc(o.onedal_version || "–")}</dd>
            ${Object.entries(o.estimators || {}).map(([k, v]) => `<dt>${esc(k)}</dt><dd class="mono small">${esc(v)}</dd>`).join("")}
            <dt>Training</dt><dd>${esc(ms.n_train)} samples in ${n(ms.train_ms, 0)} ms (${esc(ms.source)})</dd>
            <dt>Last fleet batch</dt><dd>${ms.last_batch ? `${ms.last_batch.n} vehicles in ${n(ms.last_batch.ms, 2)} ms on ${esc(ms.last_batch.device || "CPU")}` : "–"}</dd></dl>
            <div class="row mt"><button class="btn ghost" id="retrain">Retrain models</button><span class="muted small">uses DATA_DIR/training.csv if present</span></div></div>
          ${mb.requested === "openvino" ? `<div class="panel"><header><h2>Classical-ML inference · OpenVINO</h2><span class="badge">${esc(mb.device || "–")}</span></header>
            ${ovs.error ? `<p class="small" style="color:var(--amber)">OpenVINO unavailable, running on oneDAL (CPU): ${esc(ovs.error)}</p>` : `
            <dl class="kv"><dt>Device</dt><dd><b>${esc(ovs.device)}</b> · ${esc(ovs.device_name || "")}</dd>
            <dt>Graph</dt><dd>scaler → random forest as GEMMs (${esc(ovs.forest_as_gemm?.T)} trees) → KMeans → PCA · ${esc(ovs.graph_variant)} ops</dd>
            <dt>Compile</dt><dd>${n(ovs.compile_ms, 0)} ms · static batch ${esc(ovs.batch)}</dd>
            ${par ? `<dt>Parity vs scikit-learn</dt><dd>${(par.class_agreement * 100).toFixed(2)}% same class · max Δp ${esc(par.max_proba_diff)} (${esc(par.samples)} samples)</dd>` : ""}
            ${Object.keys(ovs.skipped || {}).length ? `<dt>Skipped</dt><dd class="small soft">${Object.entries(ovs.skipped).map(([k, v]) => `${esc(k)}: ${esc(v)}`).join("<br>")}</dd>` : ""}</dl>`}
            ${ovd ? `<h3 class="mt">OpenVINO ${esc(ovd.version || "")} devices in the API container</h3><dl class="kv">${Object.entries(ovd.devices || {}).map(([k, v]) => `<dt class="mono">${esc(k)}</dt><dd>${esc(v)}</dd>`).join("") || `<dd class="cross">none ${esc(ovd.error || "")}</dd>`}</dl>` : ""}
          </div>` : ""}
          <div class="panel"><header><h2>LLM · Gemma 2 9B Instruct</h2><span class="badge">${l.ready ? "ready" : "not ready"}</span></header>
            <dl class="kv"><dt>Runs on</dt><dd><b>${esc(l.device || "–")}</b></dd><dt>Endpoint</dt><dd class="mono small">${esc(l.base_url)}</dd><dt>Model</dt><dd>${esc(l.model)}</dd>
            <dt>Served</dt><dd>${esc((l.served_models || []).join(", ") || "–")}</dd><dt>Server version</dt><dd>${esc(l.server_version || "–")}</dd>
            ${l.error ? `<dt>Status</dt><dd class="small" style="color:var(--amber)">${esc(l.error)} – using rule-based fallback</dd>` : ""}
            <dt>Knowledge chunks</dt><dd>${esc(sys.knowledge_chunks)}</dd><dt>Auto-diagnose</dt><dd>${sys.settings.auto_diagnose ? `on (${esc(sys.settings.auto_diagnose_levels.join(", "))})` : "off"}</dd></dl></div>
        </div>
      </div>
      <div class="panel mt"><header><h2>About this demo</h2></header>
        <p><b>${esc(sys.talk.title)}</b><br>${esc(sys.talk.speaker)} · ${esc(sys.talk.event)} · ${esc(sys.talk.date)}</p>
        <p><a href="${esc(sys.talk.url)}" target="_blank" rel="noopener">Session page</a></p></div>`;
    $("#retrain").addEventListener("click", async (e) => {
      e.target.disabled = true; e.target.textContent = "Training…";
      try { const r = await api("/ml/retrain", { method: "POST" }); toast(`Retrained on ${r.trained.n_train} samples in ${n(r.trained.train_ms, 0)} ms`); viewPlatform(); }
      catch (err) { toast(esc(err.message), "critical"); e.target.disabled = false; }
    });
  }

  // ------------------------------------------------------------------ boot
  async function boot() {
    document.title = `${CFG.title} · Vehicle Health`;
    $("#brand-title").textContent = CFG.title;
    try {
      const h = await api("/health");
      $("#profile-badge").textContent = h.profile === "coreultra" ? "Intel® Core™ Ultra" : "Intel® Xeon® 6";
    } catch (_) { $("#profile-badge").textContent = "server offline"; }
    $("#global-search").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { state.filters.q = e.target.value.trim(); if (location.hash && location.hash !== "#/") location.hash = "#/"; else route(); }
    });
    window.addEventListener("hashchange", route);
    connectSSE();
    route();
  }
  boot();
})();
