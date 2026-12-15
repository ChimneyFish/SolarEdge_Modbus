// Garage tab: the Sumry inverter read through its Wi-Fi dongle (display only).
import { flowAnimator, flowSvg } from "./flow.js";
import { $, esc, fmtKWh, fmtW, getJSON, isNum } from "./util.js";

const v = (x, unit, d = 1) => (isNum(x) ? `${x.toFixed(d)} ${unit}` : "—");
const kv = (rows) => rows.map(([k, val]) => `<dt>${esc(k)}</dt><dd>${val}</dd>`).join("");
let lastDays = 0;
let setFlow = null;

// Diagram and tiles. Grid isn't measured: values_from estimates it from the power balance.
function renderFlow(x, live) {
  if (!setFlow) { $("#g-flow").innerHTML = flowSvg("g-", "Garage"); setFlow = flowAnimator("g-", "#page-garage"); }
  const w = (k) => (live && isNum(x[k]) ? x[k] : 0);
  const bw = w("batt_w"), grid = w("grid_w_est");
  setFlow("pv", w("pv_w"), true);
  setFlow("grid", grid, true);
  setFlow("load", w("load_w"), false);
  setFlow("batt", bw, bw < 0); // + charging: away from the inverter
  const txt = (k, s = "") => (live && isNum(x[k]) ? fmtW(Math.abs(x[k])) + s : "");
  $("#g-fv-pv").textContent = txt("pv_w");
  $("#g-fv-grid").textContent = txt("grid_w_est", "*");
  $("#g-fv-load").textContent = txt("load_w");
  $("#g-fv-batt").textContent = txt("batt_w");
  $("#g-batt-soc-lbl").textContent = isNum(x.batt_soc) ? `${x.batt_soc}%` : "Battery";

  $("#gk-pv").textContent = fmtW(x.pv_w);
  $("#gk-pv-sub").textContent = isNum(x.pv_v) ? `panels at ${x.pv_v.toFixed(1)} V` : "";
  $("#gk-load").textContent = fmtW(x.load_w);
  $("#gk-load-sub").textContent = isNum(x.load_pct) ? `${x.load_pct}% of the inverter's rating` : "";
  $("#gk-grid").textContent = isNum(x.grid_w_est) ? fmtW(x.grid_w_est) : "—";
  $("#gk-grid-sub").textContent = !isNum(x.grid_v) ? "" : x.grid_v < 90 ? "no grid power at the inverter"
    : x.grid_w_est > 0 ? `▼ drawing from grid · ${x.grid_v.toFixed(0)} V` : `not drawing · grid ${x.grid_v.toFixed(0)} V available`;
  $("#gk-batt").textContent = isNum(x.batt_w) ? fmtW(Math.abs(x.batt_w)) : "—";
  $("#gk-soc-fill").style.width = Math.max(0, Math.min(100, x.batt_soc || 0)) + "%";
  $("#gk-batt-sub").textContent = [isNum(x.batt_w) ? (x.batt_w > 5 ? "▲ charging" : x.batt_w < -5 ? "▼ discharging" : "idle") : "",
    isNum(x.batt_v) ? `${x.batt_v.toFixed(1)} V` : "", isNum(x.batt_soc) ? `${x.batt_soc}%` : ""].filter(Boolean).join(" · ");
}

export async function loadGarage(full = false) {
  let g;
  try { g = await getJSON("/api/garage"); } catch (e) { $("#g-status").textContent = "Could not load: " + e.message; return; }
  if (!g.enabled) {
    $("#g-status").innerHTML = "The garage receiver is off. Start the dashboard with <code>--garage-host &lt;this machine's IP&gt;</code> " +
      "(Docker: <code>SE_GARAGE_HOST</code>) and point the dongle at it. See the README, section <i>Garage inverter</i>.";
    $("#g-body").classList.add("hidden");
    return;
  }
  const d = g.dongle || {};
  const seen = g.age_s == null ? "no reading yet" : g.age_s < 90 ? `last reading ${Math.round(g.age_s)} s ago` : `last reading ${Math.round(g.age_s / 60)} min ago`;
  $("#g-status").innerHTML = `<span class="pill ${g.connected ? "ok" : "bad"}">${g.connected ? "Connected" : "Not reporting"}</span> · ${seen}` +
    (d.md || d.model ? ` · dongle ${esc(d.md || d.model)} ${esc(d.sv || d.firmwareVerText || "")}` : "") +
    (d.ip ? ` at ${esc(d.ip)}` : "") + ` · readings every ${g.period_s} s`;
  $("#g-body").classList.toggle("hidden", !g.age_s && g.age_s !== 0);
  const x = g.values || {};
  renderFlow(x, g.connected);
  $("#g-now").innerHTML = kv([
    ["Grid (AC input)", v(x.grid_v, "V") + (isNum(x.grid_hz) ? ` · ${x.grid_hz.toFixed(1)} Hz` : "")],
    ["Output", v(x.out_v, "V") + (isNum(x.out_hz) ? ` · ${x.out_hz.toFixed(1)} Hz` : "")],
    ["Apparent power", v(x.load_va, "VA", 0)],
    ["Temperature", v(x.temp_c, "°C", 0)],
  ]);
  const t = g.today || {};
  $("#g-today").innerHTML = kv([
    ["Solar", fmtKWh(t.pv_wh, 2)], ["Garage use", fmtKWh(t.load_wh, 2)],
    ["Battery charged", fmtKWh(t.batt_chg_wh, 2)], ["Battery discharged", fmtKWh(t.batt_dis_wh, 2)],
  ]);
  $("#g-rows").innerHTML = `<table class="tbl"><thead><tr><th>Reading</th><th>Value</th><th>Register</th></tr></thead><tbody>${
    g.rows.map((r) => `<tr><td>${esc(r.label)}${r.confirmed ? "" : ' <span class="unconf">unconfirmed</span>'}</td>
      <td>${r.value == null ? "—" : esc(r.value) + (r.unit ? " " + esc(r.unit) : "")}</td><td class="mono">${r.reg}</td></tr>`).join("")}</tbody></table>`;
  $("#g-raw").innerHTML = `<table class="tbl mono"><thead><tr><th>Register</th><th>Value</th></tr></thead><tbody>${
    Object.entries(g.registers).map(([k, val]) => `<tr><td>${k}</td><td>${val}</td></tr>`).join("")}</tbody></table>`;
  if (full || Date.now() - lastDays > 300000) {
    lastDays = Date.now();
    try {
      const h = await getJSON("/api/garage/days");
      $("#g-days").innerHTML = h.days.length ? `<table class="tbl bill"><thead><tr><th>Day</th><th>Solar</th><th>Garage use</th><th>Battery in</th><th>Battery out</th></tr></thead><tbody>${
        h.days.slice().reverse().map((r) => `<tr><td>${esc(r.day)}</td><td>${fmtKWh(r.pv_wh, 2)}</td><td>${fmtKWh(r.load_wh, 2)}</td><td>${fmtKWh(r.batt_chg_wh, 2)}</td><td>${fmtKWh(r.batt_dis_wh, 2)}</td></tr>`).join("")}</tbody>
        <tfoot><tr class="sum"><td>Total</td><td>${fmtKWh(h.total.pv_wh, 2)}</td><td>${fmtKWh(h.total.load_wh, 2)}</td><td>${fmtKWh(h.total.batt_chg_wh, 2)}</td><td>${fmtKWh(h.total.batt_dis_wh, 2)}</td></tr></tfoot></table>`
        : '<p class="muted small">No full 5 minutes recorded yet.</p>';
    } catch { /* optional */ }
  }
}
