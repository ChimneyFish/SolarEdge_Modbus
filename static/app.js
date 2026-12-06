"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ------------------------------------------------------------------ formatting
const isNum = (v) => typeof v === "number" && isFinite(v);
function fmtW(w, signed = false) {
  if (!isNum(w)) return "—";
  const a = Math.abs(w), s = signed && w > 0 ? "+" : (w < 0 ? "−" : "");
  return a >= 1000 ? `${s}${(a / 1000).toFixed(2)} kW` : `${s}${Math.round(a)} W`;
}
function fmtWh(wh) {
  if (!isNum(wh)) return "—";
  const a = Math.abs(wh);
  if (a >= 1e6) return `${(wh / 1e6).toFixed(2)} MWh`;
  if (a >= 1e3) return `${(wh / 1e3).toFixed(2)} kWh`;
  return `${Math.round(wh)} Wh`;
}
const fmt = (v, unit = "", d = 1) => (isNum(v) ? `${v.toFixed(d)}${unit ? " " + unit : ""}` : "—");
const fmtTime = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const fmtTimeS = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const fmtDay = (t) => new Date(t * 1000).toLocaleDateString([], { month: "short", day: "numeric" });
const fmtDayTime = (t) => `${fmtDay(t)} ${fmtTime(t)}`;
const fmtKWh = (wh, d = 1) => (isNum(wh) ? `${(wh / 1000).toFixed(d)} kWh` : "—");

// ------------------------------------------------------------------ theme
const themeBtn = $("#theme-btn");
function applyTheme(t) { document.documentElement.dataset.theme = t; localStorage.setItem("theme", t); redrawCharts(); drawDaily(); }
themeBtn.onclick = () => applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
document.documentElement.dataset.theme = localStorage.getItem("theme") ||
  (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

// ------------------------------------------------------------------ tabs
function showTab(name) {
  const b = $(`.tab[data-tab="${name}"]`) || $(".tab");
  $$(".tab").forEach((x) => x.classList.toggle("active", x === b));
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === "page-" + b.dataset.tab));
  if (b.dataset.tab === "settings") { loadSettings(); loadConnection(); loadMeterRoles(); }
  if (b.dataset.tab === "current") loadCurrent();
  if (b.dataset.tab === "overview") { redrawCharts(); drawDaily(); }
  history.replaceState(null, "", "#" + b.dataset.tab);
}
$$(".tab").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));

// ------------------------------------------------------------------ live data
let snap = null;
async function pollData() {
  try {
    const r = await fetch("/api/data");
    snap = await r.json();
    render(snap);
  } catch (e) {
    setConn(false, "dashboard server unreachable");
  }
}
function setConn(ok, err) {
  $("#conn-dot").className = "dot " + (ok ? "ok" : "bad");
  const b = $("#err-banner");
  if (ok) b.classList.add("hidden");
  else {
    b.textContent = "Lost contact with the inverter: " + (err || "unknown error") +
      " — retrying every few seconds. Values shown are the last good reading." +
      (/route to host|timed out|did not respond|cannot connect/i.test(err || "")
        ? " (This is a network problem: check the Wi-Fi signal between this computer and the inverter.)" : "");
    b.classList.remove("hidden");
  }
}

function render(s) {
  setConn(s.connected, s.error);
  const ago = s.last_ok ? Math.round(Date.now() / 1000 - s.last_ok) : null;
  const link = isNum(s.link_ok_pct) ? ` · link ${s.link_ok_pct}%` : "";
  if (s.last_ok) $("#updated").textContent = (s.connected ? "updated " + fmtTimeS(s.last_ok)
    : `data ${ago}s old`) + link;
  $("#updated").title = "link = share of successful polls over the last 5 minutes";
  $("#updated").style.color = isNum(s.link_ok_pct) && s.link_ok_pct < 90 ? "var(--warn)" : "";
  if (!s.inverter) return;
  const inv = s.inverter, f = s.flow, hasBatt = s.batteries.length > 0, hasMeter = s.meters.length > 0;
  $("#devline").textContent = `${inv.model} · S/N ${inv.serial} · FW ${inv.version}`;
  const pill = $("#status-pill");
  pill.textContent = inv.status;
  pill.className = "pill " + ({ 4: "ok", 5: "warn", 7: "bad", 2: "idle", 1: "idle" }[inv.status_code] || "warn");

  // KPIs
  $("#k-pv").textContent = fmtW(f.pv);
  $("#k-pv-sub").textContent = isNum(f.production_meter)
    ? `Production meter ${f.production_meter < -1 ? "drawing " + fmtW(-f.production_meter) : fmtW(f.production_meter)}${s.production_separate ? " (incl.)" : ""} · inverter AC ${fmtW(inv.ac_power)}`
    : `Inverter AC ${fmtW(inv.ac_power)} · DC ${fmt(inv.dc_voltage, "V", 0)}`;
  $("#k-load").textContent = hasMeter ? fmtW(f.load) : "—";
  $("#k-load-sub").textContent = hasMeter ? "" : "needs a grid meter";
  if (isNum(f.grid)) {
    $("#k-grid").textContent = fmtW(Math.abs(f.grid));
    $("#k-grid-sub").textContent = f.grid > 5 ? "▲ exporting to grid" : f.grid < -5 ? "▼ importing from grid" : "balanced";
  } else { $("#k-grid").textContent = "—"; $("#k-grid-sub").textContent = "no meter detected"; }
  if (hasBatt) {
    $("#k-batt").textContent = fmt(f.soe, "%", 0);
    $("#k-soc-fill").style.width = Math.max(0, Math.min(100, f.soe || 0)) + "%";
    const est = s.battery_estimated ? " (est.)" : "";
    $("#k-batt-sub").textContent = !isNum(f.battery) ? "estimating power…"
      : (f.battery > 5 ? "charging " : f.battery < -5 ? "discharging " : "idle ") +
        (Math.abs(f.battery) > 5 ? fmtW(Math.abs(f.battery)) : "") + est +
        (s.battery_estimated ? "" : " · " + s.batteries[0].status);
  } else { $("#k-batt").textContent = "—"; $("#k-batt-sub").textContent = "no battery detected"; }
  $("#soc-card").classList.toggle("hidden", !hasBatt);
  $("#node-batt").style.opacity = hasBatt ? 1 : 0.3;

  // today
  const t = s.today || {};
  const items = [
    ["Produced", fmtWh(t.produced_wh)],
    ...(isNum(t.produced_meter_wh) ? [["Produced (prod. meter)", fmtWh(t.produced_meter_wh)]] : []),
    ["Consumed", fmtWh(t.consumed_wh)],
    ["Exported", fmtWh(t.exported_wh)], ["Imported", fmtWh(t.imported_wh)],
  ];
  const be = t.battery_estimated ? " (est.)" : "";
  if (hasBatt) items.push(["Charged" + be, fmtWh(t.charged_wh)], ["Discharged" + be, fmtWh(t.discharged_wh)]);
  items.push(["Self-consumption", fmt(t.self_consumption_pct, "%", 0)], ["Self-sufficiency", fmt(t.self_sufficiency_pct, "%", 0)]);
  const since = t.since && new Date(t.since * 1000);
  const partial = since && (since.getHours() * 60 + since.getMinutes() > 5);
  const lbl = document.getElementById("today-since");
  if (lbl) lbl.textContent = partial ? `since ${since.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} (dashboard start)` : "";
  $("#today").innerHTML = items.map(([l, v]) => `<div><div class="t-val">${v}</div><div class="t-lbl">${l}</div></div>`).join("");

  updateFlow(f, hasBatt);
  renderInverter(inv);
  renderMeters(s.meters);
  renderBatteries(s.batteries);

  // live-append to chart
  if (rangeMin <= 1440 && hist.length && s.time > hist[hist.length - 1].t + 1) {
    hist.push({ t: s.time, ...f });
    const cut = Date.now() / 1000 - rangeMin * 60;
    while (hist.length && hist[0].t < cut) hist.shift();
    redrawCharts();
  }
}

// ------------------------------------------------------------------ power flow
const flowState = {};
function updateFlow(f, hasBatt) {
  const set = (id, val, dirFromNode) => { flowState[id] = { w: Math.abs(val || 0), fwd: dirFromNode }; };
  // fwd=true: dot travels from the outer node toward the inverter
  set("pv", f.pv, true);
  set("grid", f.grid, (f.grid || 0) < 0);
  set("load", f.load, false);
  set("batt", hasBatt ? f.battery : 0, (f.battery || 0) < 0);
  $("#fv-pv").textContent = fmtW(f.pv);
  $("#fv-grid").textContent = isNum(f.grid) ? fmtW(Math.abs(f.grid)) : "";
  $("#fv-load").textContent = isNum(f.load) ? fmtW(f.load) : "";
  $("#fv-batt").textContent = hasBatt && isNum(f.battery) ? fmtW(Math.abs(f.battery)) + (snap?.battery_estimated ? "*" : "") : "";
  $("#batt-soc-lbl").textContent = hasBatt && isNum(f.soe) ? `${Math.round(f.soe)}%` : "Battery";
}
const LINES = { pv: [[210, 88], [210, 160]], grid: [[88, 190], [178, 190]], load: [[332, 190], [242, 190]], batt: [[210, 292], [210, 220]] };
const LINE_COLOR = { pv: "--solar", grid: "--grid-c", load: "--load", batt: "--batt" };
let flowPhase = 0, lastFrame = performance.now();
function animateFlow(now) {
  const dt = Math.min(0.1, (now - lastFrame) / 1000); lastFrame = now;
  flowPhase += dt;
  const g = $("#flow-dots");
  let html = "";
  for (const [k, [a, b]] of Object.entries(LINES)) {
    const st = flowState[k];
    const path = $("#ln-" + k);
    if (!st || st.w < 15) { path.style.stroke = ""; continue; }
    const col = cssVar(LINE_COLOR[k]);
    path.style.stroke = col;
    const speed = 0.25 + Math.min(1.2, Math.sqrt(st.w) / 80); // segments per second
    const n = 3;
    for (let i = 0; i < n; i++) {
      let p = (flowPhase * speed + i / n) % 1;
      if (!st.fwd) p = 1 - p;
      const x = a[0] + (b[0] - a[0]) * p, y = a[1] + (b[1] - a[1]) * p;
      html += `<circle class="flowdot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="${col}" stroke="${cssVar("--surface")}" stroke-width="2"/>`;
    }
  }
  g.innerHTML = html;
  requestAnimationFrame(animateFlow);
}
requestAnimationFrame(animateFlow);

// ------------------------------------------------------------------ detail pages
const kv = (rows) => rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
function renderInverter(i) {
  $("#inv-id").innerHTML = kv([
    ["Manufacturer", i.manufacturer], ["Model", i.model], ["Serial", i.serial], ["Firmware", i.version],
    ["Type", i.type], ["Status", `${i.status} (${i.status_code})`], ["Vendor status", i.vendor_status],
    ["Heat-sink temp", fmt(i.heatsink_temp, "°C", 1)], ["Lifetime energy", fmtWh(i.lifetime_wh)],
  ]);
  $("#inv-ac").innerHTML = kv([
    ["Active power", fmtW(i.ac_power)], ["Apparent power", fmt(i.ac_va, "VA", 0)],
    ["Reactive power", fmt(i.ac_var, "var", 0)], ["Power factor", isNum(i.ac_pf) ? fmt(i.ac_pf / 100, "", 2) : "—"],
    ["Frequency", fmt(i.ac_frequency, "Hz", 2)], ["Total current", fmt(i.ac_current, "A", 2)],
  ]);
  $("#inv-dc").innerHTML = kv([
    ["DC power", fmtW(i.dc_power)], ["DC voltage", fmt(i.dc_voltage, "V", 1)], ["DC current", fmt(i.dc_current, "A", 2)],
    ["Conversion efficiency", isNum(i.dc_power) && i.dc_power > 50 && isNum(i.ac_power) ? fmt(100 * i.ac_power / i.dc_power, "%", 1) : "—"],
  ]);
  const ph = i.phases === 1 ? ["A"] : ["A", "B", "C"];
  const ll = { A: i.ac_voltage_ab, B: i.ac_voltage_bc, C: i.ac_voltage_ca };
  $("#inv-phase").innerHTML = `<thead><tr><th></th>${ph.map((p) => `<th>Phase ${p}</th>`).join("")}</tr></thead><tbody>
    <tr><td>Voltage L‑N</td>${ph.map((p) => `<td>${fmt(i["ac_voltage_" + p.toLowerCase() + "n"], "V", 1)}</td>`).join("")}</tr>
    <tr><td>Voltage L‑L (${ph.length > 1 ? "AB / BC / CA" : "AB"})</td>${ph.map((p) => `<td>${fmt(ll[p], "V", 1)}</td>`).join("")}</tr>
    <tr><td>Current</td>${ph.map((p) => `<td>${fmt(i["ac_current_" + p.toLowerCase()], "A", 2)}</td>`).join("")}</tr></tbody>`;
}

const ROLE_LABEL = { grid: "Grid import/export", production: "Production", consumption: "Consumption", ignore: "Ignored" };
function renderMeters(ms) {
  if (!ms.length) { $("#meters").innerHTML = `<div class="card muted">No SunSpec meter found at 40121 / 40295 / 40469.</div>`; return; }
  $("#meters").innerHTML = ms.map((m) => {
    const nph = m.type.startsWith("Three") ? 3 : m.type.startsWith("Split") ? 2 : 1;
    const P = m.phases.slice(0, nph);
    const row = (lbl, key, f) => `<tr><td>${lbl}</td>${P.map((p) => `<td>${f(p[key])}</td>`).join("")}<td>${f(m[key] ?? null)}</td></tr>`;
    const sign = m.role === "grid" ? (w) => (isNum(w) ? `${fmtW(Math.abs(w))} ${w > 0 ? "export" : w < 0 ? "import" : ""}` : "—")
      : (w) => fmtW(w);
    return `<div class="cols">
      <div class="card"><h2>Meter ${m.index} <span class="role-tag">${ROLE_LABEL[m.role] || m.role}</span></h2><dl class="kv">${kv([
        ["Manufacturer", m.manufacturer], ["Model", m.model], ["Function", m.option], ["Serial", m.serial],
        ["Firmware", m.version], ["Type", m.type]])}</dl></div>
      <div class="card"><h2>Totals</h2><dl class="kv">${kv([
        ["Power", sign(m.power)], ["Apparent / reactive", `${fmt(m.va, "VA", 0)} / ${fmt(m.var, "var", 0)}`],
        ["Power factor", isNum(m.pf) ? fmt(m.pf / 100, "", 2) : "—"], ["Frequency", fmt(m.frequency, "Hz", 2)],
        ["Lifetime exported", fmtWh(m.export_wh)], ["Lifetime imported", fmtWh(m.import_wh)]])}</dl></div>
    </div>
    <div class="card"><h2>Meter ${m.index} · S/N ${esc(m.serial)} · per phase</h2><table class="tbl">
      <thead><tr><th></th>${P.map((_, i) => `<th>Phase ${"ABC"[i]}</th>`).join("")}<th>Total / avg</th></tr></thead><tbody>
      ${row("Power", "power", sign)}
      ${row("Voltage L‑N", "voltage_ln", (v) => fmt(v, "V", 1))}
      ${nph > 1 ? row("Voltage L‑L", "voltage_ll", (v) => fmt(v, "V", 1)) : ""}
      ${row("Current", "current", (v) => fmt(v, "A", 2))}
      ${row("Apparent power", "va", (v) => fmt(v, "VA", 0))}
      ${row("Reactive power", "var", (v) => fmt(v, "var", 0))}
      ${row("Power factor", "pf", (v) => fmt(v, "", 2))}
      ${row("Exported", "export_wh", fmtWh)}
      ${row("Imported", "import_wh", fmtWh)}
      </tbody></table></div>`;
  }).join("");
}

function ring(pct) {
  const r = 40, c = 2 * Math.PI * r, p = Math.max(0, Math.min(100, pct || 0));
  return `<svg class="ring" viewBox="0 0 96 96"><circle cx="48" cy="48" r="${r}" fill="none" stroke="var(--surface-2)" stroke-width="10"/>
    <circle cx="48" cy="48" r="${r}" fill="none" stroke="var(--batt)" stroke-width="10" stroke-linecap="round"
    stroke-dasharray="${(c * p) / 100} ${c}" transform="rotate(-90 48 48)"/></svg>`;
}
function renderBatteries(bs) {
  if (!bs.length) { $("#batteries").innerHTML = `<div class="card muted">No battery found at 0xE100 / 0xE200.</div>`; return; }
  $("#batteries").innerHTML = bs.map((b) => `<div class="cols">
    <div class="card"><h2>Battery ${b.index}</h2>
      <div class="big-soc">${ring(b.soe)}<div><div class="pct">${fmt(b.soe, "%", 1)}</div>
        <div class="muted">${b.power_estimated ? "" : esc(b.status) + " · "}${!isNum(b.power) ? "estimating…" : (b.power > 5 ? "charging" : b.power < -5 ? "discharging" : "idle") + " " + fmtW(Math.abs(b.power))}${b.power_estimated ? " (estimated)" : ""}</div></div></div>
      ${b.source === "sunspec713" ? `<p class="muted small">This inverter only reports the battery's state of charge (SunSpec model 713); the detailed SolarEdge battery registers (0xE100) don't respond. Power is estimated from how fast the state of charge changes × usable capacity (${fmtWh(snap?.battery_capacity_wh)}${snap?.battery_capacity_learned ? ", learned overnight" : ", set in Settings"}).</p>` : ""}
      <dl class="kv">${kv([["Available energy", fmtWh(b.available_wh)], ["Max energy (now)", fmtWh(b.max_energy_wh)],
        ["Rated energy", fmtWh(b.rated_wh)], ["State of health", fmt(b.soh, "%", 0)]])}</dl></div>
    <div class="card"><h2>Electrical</h2><dl class="kv">${kv([
      ["Power", fmtW(b.power, true)], ["Voltage", fmt(b.voltage, "V", 1)], ["Current", fmt(b.current, "A", 2)],
      ["Avg temperature", fmt(b.temp_avg, "°C", 1)], ["Max temperature", fmt(b.temp_max, "°C", 1)],
      ["Max charge (cont.)", fmtW(b.max_charge_w)], ["Max discharge (cont.)", fmtW(b.max_discharge_w)],
      ["Lifetime charged", fmtWh(b.lifetime_charged_wh)], ["Lifetime discharged", fmtWh(b.lifetime_discharged_wh)],
      ["Round-trip (lifetime)", b.lifetime_charged_wh > 0 ? fmt(100 * b.lifetime_discharged_wh / b.lifetime_charged_wh, "%", 1) : "—"]])}</dl></div>
    <div class="card"><h2>Identity</h2><dl class="kv">${kv([["Manufacturer", b.manufacturer], ["Model", b.model],
      ["Firmware", b.firmware], ["Serial", b.serial], ["Status code", b.status_code]])}</dl></div></div>`).join("");
}

// ------------------------------------------------------------------ charts
let hist = [], rangeMin = 60;
const hidden = new Set(JSON.parse(localStorage.getItem("hiddenSeries") || "[]"));
const POWER_SERIES = [  // fixed categorical order (validated): blue, orange, aqua, yellow
  { key: "load", label: "Home", color: "--load", dash: "" },
  { key: "pv", label: "Solar", color: "--solar", dash: "" },
  { key: "grid", label: "Grid (+export)", color: "--grid-c", dash: "6 4" },
  { key: "battery", label: "Battery (+charge)", color: "--batt", dash: "1.5 4" },
];
const SOC_SERIES = [{ key: "soe", label: "SoE", color: "--batt", dash: "" }];

async function loadHistory() {
  try {
    const r = await fetch(`/api/history?minutes=${rangeMin}&points=700`);
    hist = await r.json();
  } catch { hist = []; }
  redrawCharts();
}
$$("#range button").forEach((b) => (b.onclick = () => {
  $$("#range button").forEach((x) => x.classList.toggle("on", x === b));
  rangeMin = +b.dataset.min; loadHistory();
}));

function niceTicks(lo, hi, n = 5) {
  if (lo === hi) { hi = lo + 1; }
  const span = hi - lo, step0 = span / n, mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || 10 * mag;
  const t = [];
  for (let v = Math.floor(lo / step) * step; v <= hi + step * 0.001; v += step) t.push(+v.toFixed(10));
  if (t[t.length - 1] < hi) t.push(t[t.length - 1] + step);
  return t;
}

function lineChart(el, rows, series, opt = {}) {
  const W = el.clientWidth, H = el.clientHeight;
  if (!W) return;
  const vis = series.filter((s) => !hidden.has(s.key) && rows.some((r) => isNum(r[s.key])));
  if (!rows.length || !vis.length) { el.innerHTML = `<div class="empty">Collecting data…</div>`; return; }
  const m = { l: 52, r: opt.endLabels ? 96 : 14, t: 8, b: 24 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  const t0 = Date.now() / 1000 - rangeMin * 60, t1 = Math.max(Date.now() / 1000, rows[rows.length - 1].t);
  let lo = opt.min ?? Infinity, hi = opt.max ?? -Infinity;
  if (opt.min === undefined || opt.max === undefined)
    for (const r of rows) for (const s of vis) if (isNum(r[s.key])) { lo = Math.min(lo, r[s.key]); hi = Math.max(hi, r[s.key]); }
  if (opt.zero) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
  const ticks = opt.ticks || niceTicks(lo, hi);
  lo = ticks[0]; hi = ticks[ticks.length - 1];
  const X = (t) => m.l + ((t - t0) / (t1 - t0)) * iw;
  const Y = (v) => m.t + ih - ((v - lo) / (hi - lo || 1)) * ih;
  const yfmt = opt.yfmt || ((v) => (Math.abs(hi) >= 2000 || Math.abs(lo) >= 2000 ? `${(v / 1000).toFixed(1)}k` : `${v}`));
  let s = `<svg viewBox="0 0 ${W} ${H}">`;
  for (const v of ticks) s += `<line class="${v === 0 && lo < 0 ? "zero" : "gridline"}" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/>
    <text class="axis" x="${m.l - 8}" y="${Y(v) + 4}" text-anchor="end">${yfmt(v)}</text>`;
  const span = t1 - t0, multiDay = span > 1.5 * 86400;
  const xstep = [60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 345600, 604800]
    .find((st) => span / st <= 7) || 604800;
  const tzo = new Date().getTimezoneOffset() * 60; // align ticks to local hours/midnights
  for (let t = Math.ceil((t0 - tzo) / xstep) * xstep + tzo; t <= t1; t += xstep)
    s += `<text class="axis" x="${X(t)}" y="${H - 6}" text-anchor="middle">${xstep >= 86400 ? fmtDay(t) : multiDay ? fmtDayTime(t) : fmtTime(t)}</text>`;
  const gap = Math.max(60, (rangeMin * 60) / 700 * 4); // break line across data gaps
  const ends = [];
  for (const se of vis) {
    let d = "", prev = null, last = null;
    for (const r of rows) {
      const v = r[se.key];
      if (!isNum(v)) { prev = null; continue; }
      d += `${prev && r.t - prev.t < gap ? "L" : "M"}${X(r.t).toFixed(1)},${Y(v).toFixed(1)}`;
      prev = r; last = r;
    }
    s += `<path class="series" d="${d}" stroke="${cssVar(se.color)}" stroke-dasharray="${se.dash}"/>`;
    if (last && opt.endLabels) ends.push({ y: Y(last[se.key]), x: X(last.t), label: se.label.split(" ")[0], v: last[se.key] });
  }
  // direct end labels with simple collision avoidance
  ends.sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 13) ends[i].y = ends[i - 1].y + 13;
  for (const e of ends) s += `<text class="endlbl" x="${e.x + 6}" y="${e.y + 4}">${e.label} ${opt.tipfmt(e.v)}</text>`;
  s += `<g class="hover"></g><rect x="${m.l}" y="${m.t}" width="${iw}" height="${ih}" fill="transparent" class="hit"/></svg>`;
  el.innerHTML = s;

  const hit = $(".hit", el), hg = $(".hover", el), tip = $("#tip");
  hit.onmousemove = (ev) => {
    const box = el.getBoundingClientRect(), mx = ev.clientX - box.left;
    const tt = t0 + ((mx - m.l) / iw) * (t1 - t0);
    let best = rows[0];
    for (const r of rows) if (Math.abs(r.t - tt) < Math.abs(best.t - tt)) best = r;
    const x = X(best.t);
    hg.innerHTML = `<line class="xhair" x1="${x}" x2="${x}" y1="${m.t}" y2="${m.t + ih}"/>` +
      vis.filter((se) => isNum(best[se.key])).map((se) =>
        `<circle class="hoverdot" cx="${x}" cy="${Y(best[se.key])}" r="4.5" fill="${cssVar(se.color)}"/>`).join("");
    const avgNote = rangeMin > 1440 ? ` <span class="muted">· avg</span>` : "";
    tip.innerHTML = `<div class="tt">${multiDay ? fmtDayTime(best.t) : fmtTimeS(best.t)}${avgNote}</div>` + vis.map((se) =>
      `<div class="tr"><span><i class="sw" style="background:${cssVar(se.color)}"></i> ${se.label}</span><b>${opt.tipfmt(best[se.key])}</b></div>`).join("");
    tip.classList.remove("hidden");
    const tw = tip.offsetWidth;
    tip.style.left = (ev.clientX + 16 + tw > innerWidth ? ev.clientX - tw - 16 : ev.clientX + 16) + "px";
    tip.style.top = ev.clientY - 20 + "px";
  };
  hit.onmouseleave = () => { hg.innerHTML = ""; tip.classList.add("hidden"); };
}

function legend(el, series) {
  el.innerHTML = series.map((s) => `<span data-k="${s.key}" class="${hidden.has(s.key) ? "off" : ""}" title="click to show/hide">
    <svg width="22" height="8"><line x1="1" x2="21" y1="4" y2="4" stroke="${cssVar(s.color)}" stroke-width="2.5" stroke-dasharray="${s.dash}" stroke-linecap="round"/></svg>${s.label}</span>`).join("");
  $$("span", el).forEach((sp) => (sp.onclick = () => {
    const k = sp.dataset.k;
    hidden.has(k) ? hidden.delete(k) : hidden.add(k);
    localStorage.setItem("hiddenSeries", JSON.stringify([...hidden]));
    redrawCharts();
  }));
}

function redrawCharts() {
  if (!$("#page-overview").classList.contains("active")) return;
  const hasBatt = snap && snap.batteries && snap.batteries.length;
  const hasMeter = snap && snap.meters && snap.meters.length;
  const ser = POWER_SERIES.filter((s) => (s.key !== "battery" || hasBatt) && ((s.key !== "grid" && s.key !== "load") || hasMeter));
  legend($("#legend-power"), ser);
  lineChart($("#chart-power"), hist, ser, { zero: true, endLabels: true, tipfmt: (v) => fmtW(v) });
  if (hasBatt) lineChart($("#chart-soc"), hist, SOC_SERIES, { min: 0, max: 100, ticks: [0, 25, 50, 75, 100],
    yfmt: (v) => v + "%", tipfmt: (v) => fmt(v, "%", 1) });
}
addEventListener("resize", () => { clearTimeout(window._rz); window._rz = setTimeout(redrawCharts, 120); });

// ------------------------------------------------------------------ daily energy (bars)
let daily = null, dailyDays = 30;
const DAILY_SERIES = [  // same entities, same colors as the power chart
  { key: "home_wh", label: "Home use", color: "--load" },
  { key: "solar_wh", label: "Solar", color: "--solar" },
  { key: "import_wh", label: "Grid import", color: "--grid-c" },
];
const dailyHidden = new Set(JSON.parse(localStorage.getItem("hiddenDaily") || "[]"));

async function loadDaily() {
  try { daily = await (await fetch(`/api/daily?days=${dailyDays}`)).json(); } catch { daily = null; }
  drawDaily();
}
$$("#daily-range button").forEach((b) => (b.onclick = () => {
  $$("#daily-range button").forEach((x) => x.classList.toggle("on", x === b));
  dailyDays = +b.dataset.days; loadDaily();
}));
$("#daily-table-btn").onclick = () => {
  const t = $("#daily-tbl");
  t.classList.toggle("hidden");
  $("#daily-table-btn").textContent = t.classList.contains("hidden") ? "Show table" : "Hide table";
};

const selfSuff = (d) => (d.home_wh > 0 ? Math.max(0, Math.min(1, 1 - d.import_wh / d.home_wh)) : null);
const dayLabel = (iso, opt = { month: "short", day: "numeric" }) => new Date(iso + "T12:00:00").toLocaleDateString([], opt);
function dayNote(d) {
  if (d.partial) return "today so far";
  if (!d.metered && d.hours < 23) return `logged ${Math.round(d.hours)} h of 24 — totals are low`;
  return d.metered ? "grid & home from meter counters" : "";
}

function drawDaily() {
  if (!$("#page-overview").classList.contains("active")) return;
  const el = $("#chart-daily"), days = (daily && daily.days) || [];
  // legend (toggle like the power chart)
  $("#legend-daily").innerHTML = DAILY_SERIES.map((s) => `<span data-k="${s.key}" class="${dailyHidden.has(s.key) ? "off" : ""}" title="click to show/hide">
    <svg width="12" height="12"><rect width="12" height="12" rx="3" fill="${cssVar(s.color)}"/></svg>${s.label}</span>`).join("");
  $$("#legend-daily span").forEach((sp) => (sp.onclick = () => {
    const k = sp.dataset.k;
    dailyHidden.has(k) ? dailyHidden.delete(k) : dailyHidden.add(k);
    localStorage.setItem("hiddenDaily", JSON.stringify([...dailyHidden]));
    drawDaily();
  }));

  // summary tiles over the selected range (whole days + today so far)
  const sum = (k) => days.reduce((a, d) => a + (d[k] || 0), 0);
  const home = sum("home_wh"), imp = sum("import_wh");
  $("#daily-sum").innerHTML = days.length ? [
    ["Solar", fmtKWh(sum("solar_wh"), 0)], ["Home use", fmtKWh(home, 0)], ["Grid import", fmtKWh(imp, 0)],
    ["Grid export", fmtKWh(sum("export_wh"), 0)],
    ["Self-sufficiency", home > 0 ? `${Math.round(Math.max(0, 1 - imp / home) * 100)}%` : "—"],
    ["Avg home / day", fmtKWh(home / Math.max(1, days.filter((d) => !d.partial).length || 1), 1)],
  ].map(([l, v]) => `<div><div class="t-val">${v}</div><div class="t-lbl">${l}</div></div>`).join("") : "";

  const ret = daily ? daily.retention_days : null;
  $("#daily-note").textContent = days.length
    ? `${days.length} day${days.length > 1 ? "s" : ""} logged in this range${daily.first_day ? ` · history since ${dayLabel(daily.first_day)}` : ""}` +
      (ret ? ` · logs older than ${ret} days are deleted automatically` : "") +
      " · today is shown faded until it is complete"
    : "";

  // table view
  $("#daily-tbl").innerHTML = `<table class="tbl"><thead><tr><th>Day</th><th>Solar</th><th>Home</th><th>Import</th><th>Export</th>
    <th>Batt in</th><th>Batt out</th><th>Self-suff.</th><th>Peak PV</th><th>Note</th></tr></thead><tbody>` +
    days.slice().reverse().map((d) => `<tr><td>${dayLabel(d.day, { weekday: "short", month: "short", day: "numeric" })}</td>
      <td>${fmtKWh(d.solar_wh)}</td><td>${fmtKWh(d.home_wh)}</td><td>${fmtKWh(d.import_wh)}</td><td>${fmtKWh(d.export_wh)}</td>
      <td>${fmtKWh(d.charge_wh)}</td><td>${fmtKWh(d.discharge_wh)}</td>
      <td>${selfSuff(d) === null ? "—" : Math.round(selfSuff(d) * 100) + "%"}</td><td>${fmtW(d.pv_peak_w)}</td>
      <td class="muted">${esc(dayNote(d))}</td></tr>`).join("") + "</tbody></table>";

  const W = el.clientWidth, H = el.clientHeight;
  if (!W) return;
  const vis = DAILY_SERIES.filter((s) => !dailyHidden.has(s.key));
  if (!days.length || !vis.length) { el.innerHTML = `<div class="empty">${days.length ? "All series hidden" : "No daily history yet"}</div>`; return; }

  // a slot for every calendar day in the range, so missing days show as gaps
  const slots = [], byDay = Object.fromEntries(days.map((d) => [d.day, d]));
  const today = new Date(); today.setHours(12, 0, 0, 0);
  for (let i = dailyDays - 1; i >= 0; i--) {
    const d = new Date(today); d.setDate(d.getDate() - i);
    const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    slots.push({ iso, d: byDay[iso] });
  }
  const m = { l: 52, r: 14, t: 8, b: 24 }, iw = W - m.l - m.r, ih = H - m.t - m.b;
  let hi = 0;
  for (const { d } of slots) if (d) for (const s of vis) hi = Math.max(hi, d[s.key] || 0);
  const ticks = niceTicks(0, Math.max(hi / 1000, 1));
  const top = ticks[ticks.length - 1];
  const Y = (kwh) => m.t + ih - (kwh / top) * ih;
  const slotW = iw / slots.length, gapW = 2;
  const groupW = Math.max(slotW * 0.72, vis.length);
  const barW = Math.max(1, (groupW - gapW * (vis.length - 1)) / vis.length);
  let s = `<svg viewBox="0 0 ${W} ${H}">`;
  for (const v of ticks) s += `<line class="${v === 0 ? "zero" : "gridline"}" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/>
    <text class="axis" x="${m.l - 8}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`;
  const every = Math.ceil(slots.length / Math.max(2, Math.floor(iw / 56)));
  slots.forEach((sl, i) => {
    const cx = m.l + slotW * (i + 0.5);
    if ((slots.length - 1 - i) % every === 0)
      s += `<text class="axis" x="${cx}" y="${H - 6}" text-anchor="middle">${dayLabel(sl.iso)}</text>`;
    if (!sl.d) return;
    vis.forEach((se, j) => {
      const v = (sl.d[se.key] || 0) / 1000, x = cx - groupW / 2 + j * (barW + gapW), y = Y(v), h = Y(0) - y;
      if (h < 0.5) return;
      const r = Math.min(4, barW / 2, h);  // rounded data-end, square at the baseline
      s += `<path class="bar${sl.d.partial ? " partial" : ""}" fill="${cssVar(se.color)}" d="M${x},${Y(0)}V${y + r}Q${x},${y} ${x + r},${y}H${x + barW - r}Q${x + barW},${y} ${x + barW},${y + r}V${Y(0)}Z"/>`;
    });
  });
  s += `<g class="hover"></g>` + slots.map((sl, i) =>
    `<rect class="hitcol" data-i="${i}" x="${m.l + slotW * i}" y="${m.t}" width="${slotW}" height="${ih}" fill="transparent"/>`).join("") + `</svg>`;
  el.innerHTML = s;

  const hg = $(".hover", el), tip = $("#tip");
  $$(".hitcol", el).forEach((r) => {
    r.onmousemove = (ev) => {
      const sl = slots[+r.dataset.i], d = sl.d;
      hg.innerHTML = `<rect class="colhl" x="${r.getAttribute("x")}" y="${m.t}" width="${slotW}" height="${ih}"/>`;
      const row = (l, v, c) => `<div class="tr"><span>${c ? `<i class="sw" style="background:${cssVar(c)}"></i> ` : ""}${l}</span><b>${v}</b></div>`;
      tip.innerHTML = `<div class="tt">${dayLabel(sl.iso, { weekday: "short", month: "short", day: "numeric" })}</div>` + (d
        ? DAILY_SERIES.map((se) => row(se.label, fmtKWh(d[se.key]), se.color)).join("") +
          row("Grid export", fmtKWh(d.export_wh)) +
          (d.charge_wh || d.discharge_wh ? row("Battery in / out", `${fmtKWh(d.charge_wh)} / ${fmtKWh(d.discharge_wh)}`) : "") +
          row("Self-sufficiency", selfSuff(d) === null ? "—" : Math.round(selfSuff(d) * 100) + "%") +
          row("Peak solar", fmtW(d.pv_peak_w)) +
          (dayNote(d) ? `<div class="tr muted"><span>${esc(dayNote(d))}</span></div>` : "")
        : `<div class="tr muted"><span>no data logged</span></div>`);
      tip.classList.remove("hidden");
      const tw = tip.offsetWidth;
      tip.style.left = (ev.clientX + 16 + tw > innerWidth ? ev.clientX - tw - 16 : ev.clientX + 16) + "px";
      tip.style.top = ev.clientY - 20 + "px";
    };
    r.onmouseleave = () => { hg.innerHTML = ""; tip.classList.add("hidden"); };
  });
}
addEventListener("resize", () => { clearTimeout(window._rzd); window._rzd = setTimeout(drawDaily, 120); });

// ------------------------------------------------------------------ inverter controls (Settings tab)
// Friendly presentation for known groups; anything else (e.g. SolarEdge proprietary settings on other
// firmware) falls back to a generic card. Keys are matched on the point name after "ss:<model>:".
const CTRL_GROUPS = [
  { match: /^Active power setpoint/, title: "Output power limit", icon: "⚡",
    desc: "Cap how much power the inverter delivers, as a percentage of its rating or in watts.",
    mode: { key: "WSetMod", show: (m) => (+m === 1 ? ["WSet"] : ["WSetPct"]) } },
  { match: /^Power factor/, title: "Fixed power factor", icon: "∿",
    desc: "Hold a fixed power factor while exporting. Usually set by the utility's grid profile." },
  { match: /^Reactive power/, title: "Reactive power setpoint", icon: "↯",
    desc: "Supply or absorb a fixed amount of reactive power (vars).",
    mode: { key: "VarSetMod", show: (m) => (+m === 4 ? ["VarSet"] : ["VarSetPct"]) } },
  { match: /^Enter service/, title: "Grid connection", icon: "⏻", danger: true,
    desc: "Turning this off disconnects the inverter from the grid: no solar and no battery output until it is turned back on." },
];
const CTRL_LABELS = {
  WSetMod: "Limit expressed as", WSetPct: "Output limit", WSet: "Output limit",
  "PFWInj.PF": "Power factor", "PFWInj.Ext": "Excitation",
  VarSetMod: "Setpoint expressed as", VarSetPct: "Reactive power", VarSet: "Reactive power", ES: "Allow grid connection",
};
const CTRL_HELP = {
  WSetPct: "Percentage of the inverter's rated output.", WSet: "Maximum output in watts.",
  WSetMod: "", VarSetMod: "", "PFWInj.Ext": "Over-excited supplies vars to the grid; under-excited absorbs them.",
  ES: "",
};
const CTRL_OPTS = { WSetMod: { 0: "% of rating", 1: "Watts" }, "PFWInj.Ext": { 0: "Over-excited", 1: "Under-excited" } };
const ENABLE_OPTS = (o) => o && Object.keys(o).length === 2 && /disabled/i.test(o[0]) && /enabled/i.test(o[1]);
const pname = (k) => k.split(":").pop();
const byId = (id) => document.getElementById(id);
let settingsMeta = null, settingsPending = {};

function curText(d, cur) {
  if (d.options) return d.options[cur] ?? (isNum(cur) ? `? (${cur})` : "—");
  if (!isNum(cur) || (isNum(d.min) && cur < d.min)) return "not set";
  return `${+(+cur).toFixed(2)}${d.unit ? " " + d.unit : ""}`;
}

function ctlRow(k, d0, cur, ro) {
  const pn = pname(k);
  const d = { ...d0, help: pn in CTRL_HELP ? CTRL_HELP[pn] : d0.help, options: d0.options && (CTRL_OPTS[pn] ? { ...d0.options, ...CTRL_OPTS[pn] } : d0.options) };
  const pend = k in settingsPending ? settingsPending[k] : cur;
  const unset = !d.options && (!isNum(cur) || (isNum(d.min) && cur < d.min));
  let ctl;
  if (d.options && Object.keys(d.options).length <= 3) {
    ctl = `<div class="seg" role="radiogroup">${Object.entries(d.options).map(([v, l]) =>
      `<button type="button" role="radio" aria-checked="${+v === +pend}" class="${+v === +pend ? "on" : ""}" data-k="${k}" data-v="${v}" ${ro ? "disabled" : ""}>${esc(l)}</button>`).join("")}</div>`;
  } else if (d.options) {
    ctl = `<select id="in-${k}" data-k="${k}" ${ro ? "disabled" : ""}>${Object.entries(d.options).map(([v, l]) =>
      `<option value="${v}" ${+v === +pend ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  } else {
    const val = k in settingsPending ? settingsPending[k] : unset ? "" : +(+cur).toFixed(2);
    ctl = `<div class="num"><input id="in-${k}" data-k="${k}" type="number" step="any" min="${d.min}" max="${d.max}" value="${val}"
      placeholder="${d.min} – ${d.max}" ${ro ? "disabled" : ""}>${d.unit ? `<span>${esc(d.unit)}</span>` : ""}</div>`;
  }
  const dirty = k in settingsPending && String(settingsPending[k]) !== String(cur);
  return `<div class="ctl-row${dirty ? " dirty" : ""}" id="row-${k}">
    <div class="ctl-text"><div class="ctl-lbl">${esc(CTRL_LABELS[pname(k)] || d.label)}</div>
      ${d.help ? `<div class="ctl-help">${esc(d.help)}</div>` : ""}</div>
    <div class="ctl-input">${ctl}
      <button class="btn sm" data-apply="${k}" ${dirty && !ro ? "" : "disabled"}>Apply</button></div>
    <div class="ctl-now">Now: <b>${esc(curText(d, cur))}</b>${dirty ? ' <span class="chg">· unsaved change</span>' : ""}</div>
  </div>`;
}

function regInfo(items) {
  const ss = items.filter(([, d]) => d.sunspec).map(([, d]) => d.addr);
  if (ss.length) return `SunSpec model ${items[0][1].sunspec} · register${ss.length > 1 ? "s" : ""} ${[...new Set(ss)].sort((a, b) => a - b).join(", ")}`;
  return "Registers " + items.map(([, d]) => "0x" + d.addr.toString(16).toUpperCase()).join(", ");
}

async function loadSettings(keepPending = false) {
  if (!keepPending) settingsPending = {};
  let meta;
  try { meta = await (await fetch("/api/settings")).json(); } catch (e) { return toast("Could not load settings: " + e, true); }
  settingsMeta = meta;
  const { definitions: defs, values: vals, read_only: ro, token_required: tok } = meta;
  $("#token-row").classList.toggle("hidden", !tok);
  $("#ro-note").classList.toggle("hidden", !ro);
  if (tok && !$("#token").value) $("#token").value = localStorage.getItem("writeToken") || "";

  const groups = {};
  for (const [k, d] of Object.entries(defs)) (groups[d.group] ||= []).push([k, d]);
  const hidden = [];
  const cards = [];
  for (const [g, items] of Object.entries(groups)) {
    const spec = CTRL_GROUPS.find((s) => s.match.test(g)) || {};
    let ena = items.find(([, d]) => ENABLE_OPTS(d.options) && /enable/i.test(d.label + d.help));
    let rest = items.filter((it) => it !== ena);
    if (ena && !rest.length && !spec.title) { hidden.push(g.replace(/\s*\(.*\)$/, "")); continue; } // a switch with nothing to switch
    if (ena && !rest.length) { rest = [ena]; ena = undefined; } // a known single on/off control (e.g. grid connection)
    let modeOff = [];
    if (spec.mode) {
      const mk = rest.find(([k]) => pname(k) === spec.mode.key);
      if (mk) {
        const m = mk[0] in settingsPending ? settingsPending[mk[0]] : vals[mk[0]];
        const keep = spec.mode.show(m);
        const modeTargets = rest.filter(([k]) => /^(WSet|WSetPct|VarSet|VarSetPct)$/.test(pname(k)));
        modeOff = modeTargets.filter(([k]) => !keep.includes(pname(k)));
      }
    }
    rest = rest.filter((it) => !modeOff.includes(it));
    // a single on/off group (e.g. Enter service) gets its switch in the header and no rows
    const solo = !ena && rest.length === 1 && ENABLE_OPTS(rest[0][1].options) ? rest[0] : null;
    const sw = ena || solo;
    const on = sw ? +vals[sw[0]] === 1 : null;
    const order = CTRL_GROUPS.indexOf(spec);
    cards.push([order < 0 ? 99 : order, `<div class="card ctl-card${spec.danger ? " danger" : ""}${sw && !on && !spec.danger ? " off" : ""}">
      <div class="ctl-head">
        <div class="ctl-ico" aria-hidden="true">${spec.icon || "⚙"}</div>
        <div class="ctl-title"><h3>${esc(spec.title || g.replace(/\s*\(.*\)$/, ""))}</h3>
          ${sw ? `<span class="state ${on ? "on" : "off"}">${on ? (spec.danger ? "Connected" : "Active") : (spec.danger ? "Disconnected" : "Off")}</span>` : ""}</div>
        ${sw ? `<label class="switch" title="${on ? "Turn off" : "Turn on"}"><input type="checkbox" data-toggle="${sw[0]}" ${on ? "checked" : ""} ${ro ? "disabled" : ""}><span></span></label>` : ""}
      </div>
      ${spec.desc ? `<p class="ctl-desc">${esc(spec.desc)}</p>` : ""}
      ${solo ? "" : `<div class="ctl-rows">${rest.map(([k, d]) => ctlRow(k, d, vals[k], ro)).join("")}</div>`}
      ${sw && !on && !spec.danger && rest.length && !solo ? `<div class="ctl-note">Switched off — values below are stored but not in effect.</div>` : ""}
      <div class="ctl-foot">${esc(regInfo(items))}</div>
    </div>`]);
  }
  cards.sort((a, b) => a[0] - b[0]);
  $("#ctl-count").textContent = cards.length ? `${cards.length} control${cards.length > 1 ? "s" : ""} available` : "";
  $("#settings-groups").innerHTML = cards.length ? cards.map((c) => c[1]).join("")
    : `<div class="card muted">No writable controls are available yet. If you just connected, wait a few seconds and press <b>Reload</b>.
       The <b>Current settings</b> tab shows exactly which register blocks the inverter answered.</div>`;
  $("#ctl-hidden").innerHTML = hidden.length
    ? `Not shown: ${hidden.map(esc).join(", ")} — the inverter exposes the on/off switch but not the value it controls.` : "";

  // wire up
  $$("#settings-groups .seg button").forEach((b) => (b.onclick = () => { settingsPending[b.dataset.k] = +b.dataset.v; loadSettings(true); }));
  $$("#settings-groups select, #settings-groups input[type=number]").forEach((el) => {
    el.oninput = () => {
      const k = el.dataset.k, cur = settingsMeta.values[k];
      if (el.value === "" || String(+el.value) === String(cur)) delete settingsPending[k]; else settingsPending[k] = +el.value;
      const row = byId("row-" + k), dirty = k in settingsPending;
      row.classList.toggle("dirty", dirty);
      row.querySelector("[data-apply]").disabled = !dirty || ro;
      if (el.tagName === "SELECT") loadSettings(true);
    };
    el.onkeydown = (e) => { if (e.key === "Enter" && el.dataset.k in settingsPending) askWrite(el.dataset.k, settingsPending[el.dataset.k]); };
  });
  $$("#settings-groups [data-apply]").forEach((b) => (b.onclick = () => askWrite(b.dataset.apply, settingsPending[b.dataset.apply])));
  $$("#settings-groups [data-toggle]").forEach((c) => (c.onchange = () => askWrite(c.dataset.toggle, c.checked ? 1 : 0)));
}

let modalCancel = null;
function closeModal(cancelled) {
  $("#modal").classList.add("hidden");
  if (cancelled && modalCancel) modalCancel();
  modalCancel = null;
}
function askWrite(k, v) {
  const d = settingsMeta.definitions[k], cur = settingsMeta.values[k];
  if (v === undefined || v === null || Number.isNaN(v)) return toast("Enter a value first", true);
  if (!d.options && (v < d.min || v > d.max)) return toast(`${d.label} must be between ${d.min} and ${d.max}`, true);
  const show = (x) => (d.options ? `${d.options[x] ?? x}` : `${isNum(x) ? +(+x).toFixed(2) : "—"} ${d.unit || ""}`);
  const danger = pname(k) === "ES" && +v === 0;
  $("#modal-title").textContent = (danger ? "Disconnect the inverter from the grid?" : "Change " + (CTRL_LABELS[pname(k)] || d.label) + "?");
  $("#modal-body").innerHTML = `<span class="mchg"><span>${esc(curText(d, cur))}</span> → <b>${esc(show(v))}</b></span>
    ${danger ? `<span class="mwarn">The inverter will stop exporting solar and battery power until you turn this back on.</span>` : ""}
    <span class="muted small">Written immediately to ${d.sunspec ? `register ${d.addr} (SunSpec model ${d.sunspec})` : "register 0x" + d.addr.toString(16).toUpperCase()}, then read back to confirm.</span>`;
  $("#modal").classList.remove("hidden");
  modalCancel = () => loadSettings(true); // put a flipped switch back
  $("#modal-ok").onclick = async () => {
    modalCancel = null;
    closeModal(false);
    const tok = $("#token").value;
    if (tok) localStorage.setItem("writeToken", tok);
    try {
      const r = await fetch("/api/settings/" + encodeURIComponent(k), { method: "POST", headers: { "Content-Type": "application/json", "X-Write-Token": tok },
        body: JSON.stringify({ value: v }) });
      const txt = await r.text();
      let j; try { j = JSON.parse(txt); } catch { j = { ok: false, error: txt.replace(/<[^>]+>/g, " ").trim().slice(0, 200) }; }
      if (j.ok) {
        const okMatch = d.options ? +j.value === +v : Math.abs(j.value - v) < 0.01;
        toast(`${CTRL_LABELS[pname(k)] || d.label}: inverter now reports ${show(j.value)}` + (okMatch ? " ✓" : " — differs from requested value!"), !okMatch);
        delete settingsPending[k];
      } else toast(`Write failed: ${j.error}`, true);
    } catch (e) { toast("Write failed: " + e, true); }
    loadSettings(true);
  };
}
$("#modal-cancel").onclick = () => closeModal(true);
$("#modal").onclick = (e) => { if (e.target.id === "modal") closeModal(true); };
addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal").classList.contains("hidden")) closeModal(true); });
$("#ctl-reload").onclick = () => loadSettings();
$("#rediscover").onclick = async () => { await fetch("/api/rediscover", { method: "POST" }); toast("Re-scanning…"); setTimeout(loadSettings, 3000); };

function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), 6000);
}

// ------------------------------------------------------------------ current settings
let currentData = null, currentRetry = null;
const hex = (a) => "0x" + a.toString(16).toUpperCase();
const CS_CATS = [
  { id: "devices", title: "Devices", models: [null, 713] },
  { id: "status", title: "Status & ratings", models: [701, 702] },
  { id: "controls", title: "Power controls", models: [703, 704] },
  { id: "support", title: "Grid support", models: [705, 706, 711, 712] },
  { id: "trip", title: "Trip limits", models: [707, 708, 709, 710] },
];
const CS_DESC = {
  701: "Live operating state reported by the inverter.",
  702: "Nameplate ratings, fixed by the hardware.",
  703: "Grid conditions required before the inverter reconnects after a trip or outage.",
  704: "Direct power controls. Change these on the Settings tab.",
  705: "Adjusts reactive power as grid voltage moves, to help hold voltage steady.",
  706: "Reduces output when grid voltage runs high.",
  707: "How long the inverter rides through low grid voltage before disconnecting.",
  708: "How long the inverter rides through high grid voltage before disconnecting.",
  709: "How long the inverter rides through low grid frequency before disconnecting.",
  710: "How long the inverter rides through high grid frequency before disconnecting.",
  711: "Reduces output when grid frequency rises (frequency droop).",
  712: "Sets reactive power according to how much real power is being produced.",
  713: "Battery state reported through SunSpec.",
};
const CS_COLS = { V: "Voltage", Var: "Reactive power", W: "Active power", Hz: "Frequency", Time: "Trip after" };
const EMPTY_VAL = /^(|None|null|—|not set \/ not supported|not implemented)$/;
let csShowAll = localStorage.getItem("csShowAll") === "1", csFilter = "";

function csVisible(r) {
  if (csShowAll) return true;
  if (r.housekeeping || r.unused) return false;
  if (r.implemented === false) return false;
  return !EMPTY_VAL.test(String(r.value ?? "").trim());
}

function csCurve(c) {
  const pts = [];
  for (const p of c.points) if (!pts.length || p.some((v, i) => v !== pts[pts.length - 1][i])) pts.push(p); // drop repeated filler points
  const cell = (v) => (v === null || v === undefined ? "—" : +(+v).toFixed(3));
  return `<div class="cs-curve"><table>${c.cols.map((col, ci) => `<tr><th>${esc(CS_COLS[col.label] || col.label)}<span>${esc(col.unit)}</span></th>${
    pts.map((p) => `<td>${cell(p[ci])}</td>`).join("")}</tr>`).join("")}</table></div>`;
}

function csCard(sec) {
  const did = sec.sunspec || null;
  const title = sec.title.replace(/\s*\(SunSpec \d+\)$/, "");
  if (sec.error) {
    return `<div class="card cs-card cs-na"><div class="cs-ch"><h3>${esc(title)}</h3>${did ? `<span class="cs-tag">SunSpec ${did}</span>` : ""}</div>
      <div class="muted small">Not available: ${esc(sec.error)}</div></div>`;
  }
  const rows = sec.rows || [];
  const ena = did && rows.find((r) => (r.path === "Ena" || (did === 703 && r.path === "ES")));
  let shown = rows.filter((r) => r !== ena || csShowAll).filter(csVisible);
  if (csFilter) {
    const q = csFilter.toLowerCase();
    if (!(title.toLowerCase().includes(q))) shown = shown.filter((r) => `${r.label} ${r.value}`.toLowerCase().includes(q));
    if (!shown.length && !title.toLowerCase().includes(q)) return "";
  }
  const hiddenN = rows.length - shown.length - (ena && !csShowAll ? 1 : 0);
  // sub-groups: drop "Curve 1" when only one curve/control is in view
  const tops = new Set(shown.filter((r) => r.group).map((r) => r.group.split(" · ")[0]));
  const gname = (g) => (tops.size <= 1 && /^(Curve|Control) \d+/.test(g) ? g.split(" · ").slice(1).join(" · ") : g);
  let html = "", lastG = null;
  for (const r of shown) {
    const g = r.group ? gname(r.group) : "";
    if (g !== lastG && g) html += `<div class="cs-sub">${esc(g)}</div>`;
    lastG = g;
    const label = r.field || r.label;
    const dim = csShowAll && (r.housekeeping || r.unused || r.implemented === false || EMPTY_VAL.test(String(r.value ?? "").trim()));
    const reg = csShowAll && r.addr != null ? `<span class="cs-reg">${r.addr} · ${hex(r.addr)}${r.raw ? " · " + r.raw.map((v) => v.toString(16).padStart(4, "0").toUpperCase()).join(" ") : ""}</span>` : "";
    if (r.curve && !csShowAll) {
      html += `<div class="cs-row cs-row-curve">${csCurve(r.curve)}</div>`;
    } else {
      html += `<div class="cs-row${dim ? " dim" : ""}" title="${r.addr != null ? "Register " + r.addr : ""}"><div class="cs-k">${esc(label)}</div>
        <div class="cs-v">${esc(r.value ?? "—")}${r.key ? `<a class="edit-tag" data-k="${esc(r.key)}" title="Change on the Settings tab">edit</a>` : ""}${reg}</div></div>`;
    }
  }
  const on = ena ? /^enabled$/i.test(ena.value) : null;
  return `<div class="card cs-card${on === false ? " off" : ""}">
    <div class="cs-ch"><h3>${esc(title)}</h3>
      ${ena ? `<span class="state ${on ? "on" : "off"}">${on ? (did === 703 ? "Allowed" : "On") : (did === 703 ? "Blocked" : "Off")}</span>` : ""}
      ${did ? `<span class="cs-tag">SunSpec ${did}</span>` : ""}</div>
    ${did && CS_DESC[did] ? `<p class="cs-desc">${esc(CS_DESC[did])}</p>` : ""}
    <div class="cs-list">${html || `<div class="muted small">Nothing to show.</div>`}</div>
    ${hiddenN > 0 && !csShowAll ? `<div class="cs-hidden">${hiddenN} unsupported or unused field${hiddenN > 1 ? "s" : ""} hidden</div>` : ""}
  </div>`;
}

function renderCurrent(d) {
  currentData = d;
  $("#cs-export").disabled = !d.sections;
  $("#cs-showall").checked = csShowAll;
  if (!d.sections) {
    $("#cs-meta").textContent = d.connected ? "Reading settings from the inverter…"
      : `Not connected${d.error ? " — " + d.error : ""}. Set the inverter IP and port in Settings → Connection.`;
    $("#cs-body").innerHTML = ""; $("#cs-nav").innerHTML = ""; $("#cs-note").innerHTML = "";
    return;
  }
  $("#cs-meta").textContent = `Read from ${d.target} at ${new Date(d.time * 1000).toLocaleString()}`;
  const notes = d.sections.filter((s) => s.note);
  $("#cs-note").innerHTML = notes.map((s) => `<div class="cs-notebar"><b>${esc(s.title)}:</b> ${esc(s.error)}</div>`).join("");
  const secs = d.sections.filter((s) => !s.note);
  const out = [], nav = [];
  for (const cat of CS_CATS) {
    const inCat = secs.filter((s) => cat.models.includes(s.sunspec ?? null));
    const cards = inCat.map(csCard).filter(Boolean);
    if (!cards.length) continue;
    nav.push(`<a href="#cs-${cat.id}" data-cat="${cat.id}">${esc(cat.title)}<span>${cards.length}</span></a>`);
    out.push(`<section class="cs-cat" id="cs-${cat.id}"><h2 class="sec-title">${esc(cat.title)}</h2><div class="cs-grid">${cards.join("")}</div></section>`);
  }
  const rest = secs.filter((s) => !CS_CATS.some((c) => c.models.includes(s.sunspec ?? null))).map(csCard).filter(Boolean);
  if (rest.length) out.push(`<section class="cs-cat"><h2 class="sec-title">Other</h2><div class="cs-grid">${rest.join("")}</div></section>`);
  $("#cs-nav").innerHTML = nav.join("");
  $("#cs-body").innerHTML = out.join("") || `<div class="card muted">No settings match “${esc(csFilter)}”.</div>`;
  $$("#cs-nav a").forEach((a) => (a.onclick = (e) => {
    e.preventDefault(); document.getElementById("cs-" + a.dataset.cat).scrollIntoView({ behavior: "smooth", block: "start" });
  }));
  $$("#cs-body .edit-tag").forEach((t) => (t.onclick = () => {
    showTab("settings");
    setTimeout(() => { const row = document.getElementById("row-" + t.dataset.k);
      if (row) { row.scrollIntoView({ block: "center" }); row.classList.add("flash"); setTimeout(() => row.classList.remove("flash"), 1600);
        const el = document.getElementById("in-" + t.dataset.k); if (el) el.focus(); } }, 400);
  }));
}
$("#cs-showall").onchange = (e) => { csShowAll = e.target.checked; localStorage.setItem("csShowAll", csShowAll ? "1" : "0"); if (currentData) renderCurrent(currentData); };
$("#cs-search").oninput = (e) => { csFilter = e.target.value.trim(); if (currentData) renderCurrent(currentData); };
async function loadCurrent() {
  clearTimeout(currentRetry);
  let d;
  try { d = await (await fetch("/api/current-settings")).json(); } catch (e) { d = { sections: null, error: String(e) }; }
  renderCurrent(d);
  // first read after connecting is still in progress - check again shortly
  if (!d.sections && d.connected && $("#page-current").classList.contains("active")) currentRetry = setTimeout(loadCurrent, 2000);
}
$("#cs-refresh").onclick = async () => {
  const b = $("#cs-refresh");
  b.disabled = true; b.textContent = "Reading…";
  try {
    const r = await fetch("/api/current-settings/refresh", { method: "POST" });
    const d = await r.json();
    if (d.sections) { renderCurrent(d); toast("Settings re-read from inverter"); }
    else toast("Read failed: " + (d.error || r.status), true);
  } catch (e) { toast("Read failed: " + e, true); }
  b.disabled = false; b.textContent = "Refresh from inverter";
};
$("#cs-export").onclick = () => {
  if (!currentData?.sections) return;
  const blob = new Blob([JSON.stringify(currentData, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `solaredge-settings-${new Date(currentData.time * 1000).toISOString().slice(0, 19).replace(/[:T]/g, "-")}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};

// ------------------------------------------------------------------ meter roles
let meterCfg = null;
async function loadMeterRoles() {
  meterCfg = await (await fetch("/api/meter-config")).json();
  const { meters, roles } = meterCfg;
  $("#prod-separate").checked = meterCfg.production_separate;
  const showCap = !!snap?.battery_estimated;
  $("#batt-cap-row").classList.toggle("hidden", !showCap);
  if (showCap) {
    $("#batt-cap").value = (meterCfg.battery_capacity_wh / 1000).toFixed(1);
    $("#batt-cap-note").textContent = (meterCfg.battery_capacity_learned
      ? "Learned automatically from overnight discharge (10 PM–4 AM). "
      : "Default for a SolarEdge Home Battery — it will be learned automatically overnight (10 PM–4 AM). ") +
      "Only the state of charge is readable over Modbus, so battery power = SoC change × this capacity.";
  }
  $("#meter-roles").innerHTML = meters.length
    ? `<thead><tr><th>Meter</th><th>Serial</th><th>Model</th><th>Detected as</th><th>Now</th><th>Role</th></tr></thead><tbody>${meters.map((m) => `
      <tr><td>${m.index}</td><td class="mono">${esc(m.serial)}</td><td>${esc(m.model)}</td><td>${esc(m.option || "—")}</td><td>${fmtW(m.power)}</td>
      <td><select data-sn="${esc(m.serial)}">${Object.entries(roles).map(([r, l]) => `<option value="${r}" ${r === m.role ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></td></tr>`).join("")}</tbody>`
    : `<tbody><tr><td class="muted">No meters detected yet (inverter not connected?)</td></tr></tbody>`;
}
$("#mr-save").onclick = async () => {
  const assigned = { ...(meterCfg?.assigned || {}) };
  $$("#meter-roles select").forEach((sel) => (assigned[sel.dataset.sn] = sel.value));
  const tok = $("#token").value || localStorage.getItem("writeToken") || "";
  const r = await fetch("/api/meter-config", { method: "POST", headers: { "Content-Type": "application/json", "X-Write-Token": tok },
    body: JSON.stringify({ assigned, production_separate: $("#prod-separate").checked,
      battery_capacity_wh: $("#batt-cap-row").classList.contains("hidden") ? null : Math.round(+$("#batt-cap").value * 1000) }) });
  const txt = await r.text();
  let j; try { j = JSON.parse(txt); } catch { j = { ok: false, error: txt.replace(/<[^>]+>/g, " ").trim().slice(0, 200) }; }
  toast(j.ok ? "Saved" : "Not saved: " + j.error, !j.ok);
  if (j.ok) setTimeout(() => { pollData(); loadMeterRoles(); }, 1500);
};

// ------------------------------------------------------------------ connection
const cStatus = (html) => ($("#c-status").innerHTML = html);
async function loadConnection() {
  const c = await (await fetch("/api/connection")).json();
  if (document.activeElement?.closest?.("#conn-form")) return; // don't clobber what the user is typing
  $("#c-host").value = c.host; $("#c-port").value = c.port; $("#c-unit").value = c.unit;
  $("#c-note").textContent = `Saved to ${c.config_file}. If app.py is started with --inverter/--port/--unit, those flags take priority on the next restart.`;
  if (!c.host) cStatus(`<span class="bad">Not configured</span> — enter your inverter's IP address and press Save &amp; connect.`);
  else cStatus(c.connected ? `<span class="ok">● Connected</span> to ${esc(c.host)}:${c.port} (unit ${c.unit})`
    : `<span class="bad">✖ Not connected</span> to ${esc(c.host)}:${c.port} — ${esc(c.error || "")}`);
}
async function connAction(action, force = false) {
  const body = { host: $("#c-host").value.trim(), port: +$("#c-port").value, unit: +$("#c-unit").value, action, force };
  if (!body.host) return cStatus(`<span class="bad">Enter an IP address or hostname.</span>`);
  const tok = $("#token").value || localStorage.getItem("writeToken") || "";
  $("#c-test").disabled = $("#c-save").disabled = true;
  cStatus(`<span class="muted">${action === "test" ? "Testing" : "Connecting to"} ${esc(body.host)}:${body.port}…</span>`);
  let j;
  try {
    const r = await fetch("/api/connection", { method: "POST", headers: { "Content-Type": "application/json", "X-Write-Token": tok }, body: JSON.stringify(body) });
    const txt = await r.text();
    try { j = JSON.parse(txt); } catch { j = { ok: false, error: txt.replace(/<[^>]+>/g, " ").trim().slice(0, 200) }; }
  } catch (e) { j = { ok: false, error: String(e) }; }
  $("#c-test").disabled = $("#c-save").disabled = false;
  const dev = j.model ? ` — found <b>${esc(j.model)}</b> S/N ${esc(j.serial)}, FW ${esc(j.version)}` : "";
  if (!j.ok) {
    cStatus(`<span class="bad">✖ ${esc(j.error)}</span>` + (j.can_force ? `<button class="btn ghost" id="c-force">Save anyway</button>` : ""));
    if (j.can_force) $("#c-force").onclick = () => connAction("save", true);
  } else if (!j.saved) {
    cStatus(`<span class="ok">✓ Inverter responded</span>${dev}. Press Save &amp; connect to use it.`);
  } else {
    cStatus(j.error ? `<span class="bad">Saved, but not reachable yet:</span> ${esc(j.error)} — the dashboard will keep retrying.`
      : `<span class="ok">✓ Saved and connected</span>${dev}. Opening Current settings…`);
    if (!j.error) setTimeout(() => showTab("current"), 1800);
    hist = []; snap = null;
    setTimeout(() => { pollData().then(() => {
  loadHistory();
  if (snap && !snap.inverter && /No inverter configured/.test(snap.error || "")) $('.tab[data-tab="settings"]').click();
}); loadSettings(); }, 1500);
  }
}
$("#c-test").onclick = () => connAction("test");
$("#conn-form").onsubmit = (e) => { e.preventDefault(); connAction("save"); };

// ------------------------------------------------------------------ raw registers
$("#raw-form").onsubmit = async (e) => {
  e.preventDefault();
  const a = $("#raw-addr").value.trim(), c = $("#raw-count").value;
  const r = await fetch(`/api/raw?addr=${encodeURIComponent(a)}&count=${c}`);
  const j = await r.json();
  if (!j.ok) { $("#raw-out").innerHTML = `<div class="muted">${esc(j.error)}</div>`; return; }
  const asc = (v) => [v >> 8, v & 255].map((b) => (b >= 32 && b < 127 ? String.fromCharCode(b) : "·")).join("");
  $("#raw-out").innerHTML = `<table class="tbl mono"><thead><tr><th>Address</th><th>Hex</th><th>uint16</th><th>int16</th><th>ASCII</th></tr></thead><tbody>${
    j.registers.map((v, i) => `<tr><td>${j.addr + i} (0x${(j.addr + i).toString(16).toUpperCase()})</td><td>0x${v.toString(16).padStart(4, "0").toUpperCase()}</td><td>${v}</td><td>${v > 32767 ? v - 65536 : v}</td><td>${esc(asc(v))}</td></tr>`).join("")}</tbody></table>`;
};
$$("#raw-form a").forEach((a) => (a.onclick = (e) => {
  e.preventDefault(); $("#raw-addr").value = a.dataset.a; $("#raw-count").value = a.dataset.c; $("#raw-form").requestSubmit();
}));

// ------------------------------------------------------------------ boot
if (location.hash.length > 1) showTab(location.hash.slice(1));
pollData().then(() => {
  loadHistory();
  loadDaily();
  if (snap && !snap.inverter && /No inverter configured/.test(snap.error || "")) $('.tab[data-tab="settings"]').click();
});
setInterval(pollData, 2000);
setInterval(loadHistory, 60000);
setInterval(loadDaily, 300000);
