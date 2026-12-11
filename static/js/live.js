// Overview (power flow, tiles, today, live chart) and the Inverter / Meter / Battery detail pages.
import { legend, lineChart } from "./charts.js";
import { $, $$, cssVar, esc, fmt, fmtMoney, fmtRate, fmtTimeS, fmtW, fmtWh, getJSON, isNum, state, storedSet } from "./util.js";

// ------------------------------------------------------------------ connection banner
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

export async function pollData() {
  try {
    state.snap = await getJSON("/api/data");
    render(state.snap);
  } catch {
    setConn(false, "dashboard server unreachable");
  }
}

function render(s) {
  setConn(s.connected, s.error);
  const ago = s.last_ok ? Math.round(Date.now() / 1000 - s.last_ok) : null;
  const link = isNum(s.link_ok_pct) ? ` · link ${s.link_ok_pct}%` : "";
  if (s.last_ok) $("#updated").textContent = (s.connected ? "updated " + fmtTimeS(s.last_ok) : `data ${ago}s old`) + link;
  $("#updated").title = "link = share of successful polls over the last 5 minutes";
  $("#updated").style.color = isNum(s.link_ok_pct) && s.link_ok_pct < 90 ? "var(--warn)" : "";
  renderToday(s);
  if (!s.inverter) return;
  const inv = s.inverter, f = s.flow, hasBatt = s.batteries.length > 0, hasMeter = s.meters.length > 0;
  $("#devline").textContent = `${inv.model} · S/N ${inv.serial} · FW ${inv.version}`;
  const pill = $("#status-pill");
  pill.textContent = inv.status;
  pill.className = "pill " + ({ 4: "ok", 5: "warn", 7: "bad", 2: "idle", 1: "idle" }[inv.status_code] || "warn");

  $("#k-pv").textContent = fmtW(f.pv);
  $("#k-pv-sub").textContent = isNum(f.production_meter)
    ? `Production meter ${f.production_meter < -1 ? "drawing " + fmtW(-f.production_meter) : fmtW(f.production_meter)}${s.production_separate ? " (incl.)" : ""} · inverter AC ${fmtW(inv.ac_power)}`
    : `Inverter AC ${fmtW(inv.ac_power)} · DC ${fmt(inv.dc_voltage, "V", 0)}`;
  $("#k-load").textContent = hasMeter ? fmtW(f.load) : "—";
  $("#k-load-sub").textContent = hasMeter ? "" : "needs a grid meter";
  if (isNum(f.grid)) {
    $("#k-grid").textContent = fmtW(Math.abs(f.grid));
    const rate = s.tariff ? ` · ${esc(s.tariff.import_period)} ${fmtRate(s.tariff.import_rate, s.tariff.currency)}` : "";
    $("#k-grid-sub").textContent = (f.grid > 5 ? "▲ exporting to grid" : f.grid < -5 ? "▼ importing from grid" : "balanced") + rate;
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

  updateFlow(f, hasBatt);
  renderInverter(inv);
  renderMeters(s.meters);
  renderBatteries(s.batteries);

  // live-append to the chart
  if (rangeMin <= 1440 && hist.length && s.time > hist[hist.length - 1].t + 1) {
    hist.push({ t: s.time, ...f });
    const cut = Date.now() / 1000 - rangeMin * 60;
    while (hist.length && hist[0].t < cut) hist.shift();
    redrawCharts();
  }
}

function renderToday(s) {
  const t = s.today || {}, hasBatt = s.batteries?.length > 0, cur = s.tariff?.currency || "$";
  const items = [
    ["Solar", fmtWh(t.solar_wh)], ["Home use", fmtWh(t.home_wh)],
    ["Grid import", fmtWh(t.import_wh)], ["Grid export", fmtWh(t.export_wh)],
  ];
  const be = s.battery_estimated ? " (est.)" : "";
  if (hasBatt) items.push(["Battery in" + be, fmtWh(t.charge_wh)], ["Battery out" + be, fmtWh(t.discharge_wh)]);
  items.push(["Self-consumption", fmt(t.self_consumption_pct, "%", 0)], ["Self-sufficiency", fmt(t.self_sufficiency_pct, "%", 0)]);
  if (s.tariff) items.push(["Saved today", fmtMoney(t.savings, cur)], ["Energy bill today", fmtMoney(isNum(t.bill) ? t.bill - (t.fixed_cost || 0) : null, cur)]);
  const since = t.since && new Date(t.since * 1000);
  const partial = since && (since.getHours() * 60 + since.getMinutes() > 5);
  $("#today-since").textContent = partial ? `since ${since.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })} (first reading today)` : "";
  $("#today").innerHTML = items.map(([l, v]) => `<div><div class="t-val">${v}</div><div class="t-lbl">${l}</div></div>`).join("");
}

// ------------------------------------------------------------------ power flow
const flowState = {};
function updateFlow(f, hasBatt) {
  const set = (id, val, fwd) => { flowState[id] = { w: Math.abs(val || 0), fwd }; }; // fwd: outer node -> inverter
  set("pv", f.pv, true);
  set("grid", f.grid, (f.grid || 0) < 0);
  set("load", f.load, false);
  set("batt", hasBatt ? f.battery : 0, (f.battery || 0) < 0);
  $("#fv-pv").textContent = fmtW(f.pv);
  $("#fv-grid").textContent = isNum(f.grid) ? fmtW(Math.abs(f.grid)) : "";
  $("#fv-load").textContent = isNum(f.load) ? fmtW(f.load) : "";
  $("#fv-batt").textContent = hasBatt && isNum(f.battery) ? fmtW(Math.abs(f.battery)) + (state.snap?.battery_estimated ? "*" : "") : "";
  $("#batt-soc-lbl").textContent = hasBatt && isNum(f.soe) ? `${Math.round(f.soe)}%` : "Battery";
}
const LINES = { pv: [[210, 88], [210, 160]], grid: [[88, 190], [178, 190]], load: [[332, 190], [242, 190]], batt: [[210, 292], [210, 220]] };
const LINE_COLOR = { pv: "--solar", grid: "--grid-c", load: "--load", batt: "--batt" };
let flowPhase = 0, lastFrame = performance.now();
function animateFlow(now) {
  const dt = Math.min(0.1, (now - lastFrame) / 1000); lastFrame = now;
  flowPhase += dt;
  if ($("#page-overview").classList.contains("active")) {
    let html = "";
    for (const [k, [a, b]] of Object.entries(LINES)) {
      const st = flowState[k], path = $("#ln-" + k);
      if (!st || st.w < 15) { path.style.stroke = ""; continue; }
      const col = cssVar(LINE_COLOR[k]);
      path.style.stroke = col;
      const speed = 0.25 + Math.min(1.2, Math.sqrt(st.w) / 80); // segments per second
      for (let i = 0; i < 3; i++) {
        let p = (flowPhase * speed + i / 3) % 1;
        if (!st.fwd) p = 1 - p;
        const x = a[0] + (b[0] - a[0]) * p, y = a[1] + (b[1] - a[1]) * p;
        html += `<circle class="flowdot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="${col}" stroke="${cssVar("--surface")}" stroke-width="2"/>`;
      }
    }
    $("#flow-dots").innerHTML = html;
  }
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
      <div class="card"><h2>Meter ${m.index} <span class="role-tag">${ROLE_LABEL[m.role] || esc(m.role)}</span></h2><dl class="kv">${kv([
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
  const snap = state.snap;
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

// ------------------------------------------------------------------ live chart
let hist = [], rangeMin = +(localStorage.getItem("liveRange") || 60);
const hidden = storedSet("hiddenSeries");
export const POWER_SERIES = [  // fixed categorical order (validated): blue, orange, aqua, yellow
  { key: "load", label: "Home", color: "--load", dash: "" },
  { key: "pv", label: "Solar", color: "--solar", dash: "" },
  { key: "grid", label: "Grid (+export)", color: "--grid-c", dash: "6 4" },
  { key: "battery", label: "Battery (+charge)", color: "--batt", dash: "1.5 4" },
];
const SOC_SERIES = [{ key: "soe", label: "State of energy", color: "--batt" }];

export async function loadHistory() {
  try { hist = await getJSON(`/api/history?minutes=${rangeMin}&points=700`); } catch { hist = []; }
  redrawCharts();
}
$$("#range button").forEach((b) => {
  b.classList.toggle("on", +b.dataset.min === rangeMin);
  b.onclick = () => {
    $$("#range button").forEach((x) => x.classList.toggle("on", x === b));
    rangeMin = +b.dataset.min; localStorage.setItem("liveRange", rangeMin); loadHistory();
  };
});

export function availableSeries(snap) {
  const hasBatt = snap?.batteries?.length, hasMeter = snap?.meters?.length;
  return POWER_SERIES.filter((s) => (s.key !== "battery" || hasBatt) && ((s.key !== "grid" && s.key !== "load") || hasMeter));
}

export function redrawCharts() {
  if (!$("#page-overview").classList.contains("active")) return;
  const ser = availableSeries(state.snap);
  legend($("#legend-power"), ser, hidden, redrawCharts);
  const now = Date.now() / 1000, t0 = now - rangeMin * 60;
  const t1 = Math.max(now, hist.length ? hist[hist.length - 1].t : now);
  const gap = Math.max(60, (rangeMin * 60) / 700 * 4, rangeMin > 1440 ? 1800 : 0);
  lineChart($("#chart-power"), hist, ser, { t0, t1, hidden, zero: true, endLabels: true, gap, tipfmt: (v) => fmtW(v),
    empty: "Collecting data…", tipExtra: () => (rangeMin > 1440 ? `<div class="tr muted"><span>5-minute averages</span></div>` : "") });
  if (state.snap?.batteries?.length) lineChart($("#chart-soc"), hist, SOC_SERIES, { t0, t1, gap, min: 0, max: 100,
    ticks: [0, 25, 50, 75, 100], yfmt: (v) => v + "%", tipfmt: (v) => fmt(v, "%", 1), empty: "Collecting data…" });
}
