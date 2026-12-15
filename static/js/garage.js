// Garage tab: the Sumry inverter read through its Wi-Fi dongle (display only).
import { $, esc, fmtKWh, fmtW, getJSON, isNum } from "./util.js";

const v = (x, unit, d = 1) => (isNum(x) ? `${x.toFixed(d)} ${unit}` : "—");
const kv = (rows) => rows.map(([k, val]) => `<dt>${esc(k)}</dt><dd>${val}</dd>`).join("");
let lastDays = 0;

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
  const bw = x.batt_w;
  $("#g-now").innerHTML = kv([
    ["Solar", fmtW(x.pv_w) + (isNum(x.pv_v) ? ` <span class="muted">at ${x.pv_v.toFixed(1)} V</span>` : "")],
    ["Garage use", fmtW(x.load_w) + (isNum(x.load_pct) ? ` <span class="muted">(${x.load_pct}% of rating)</span>` : "")],
    ["Battery", (isNum(x.batt_soc) ? `${x.batt_soc}% · ` : "") + v(x.batt_v, "V") +
      (isNum(bw) ? ` · ${bw > 0 ? "charging" : bw < 0 ? "discharging" : "idle"} ${fmtW(Math.abs(bw))}` : "")],
    ["Grid (AC input)", v(x.grid_v, "V") + (isNum(x.grid_hz) ? ` · ${x.grid_hz.toFixed(1)} Hz` : "")],
    ["Output", v(x.out_v, "V") + (isNum(x.out_hz) ? ` · ${x.out_hz.toFixed(1)} Hz` : "")],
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
