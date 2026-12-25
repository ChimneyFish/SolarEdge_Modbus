// Settings tab: connection, meter roles & battery, site & electricity rates, inverter controls.
import { loadBilling } from "./billing.js";
import { $, $$, esc, fmtRate, fmtW, getJSON, isNum, postJSON, state, toast, writeToken } from "./util.js";

export function loadSettingsTab() {
  loadSettings(); loadConnection(); loadMeterRoles(); loadSite(); loadBilling(); loadImportSummary();
}

// ================================================================== site & electricity rates
const DAYS = { all: "Every day", weekdays: "Weekdays", weekends: "Weekends" };
const MONTHS = ["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"];
const MONTH_NAMES = [...Array(12)].map((_, i) => new Date(2000, i, 1).toLocaleDateString([], { month: "short" }));
let site = null;

async function loadSite() {
  let d;
  try { d = await getJSON("/api/site"); } catch (e) { return toast("Could not load rates: " + e.message, true); }
  if ($("#site-card").contains(document.activeElement)) return; // don't clobber an edit in progress
  site = { kwp: d.system_kwp, t: structuredClone(d.tariff), now: d.now, presets: d.presets || [] };
  renderUnpriced(d.unpriced);
  renderPresets();
  renderSite();
  try {
    const s = await getJSON("/api/storage");
    $("#s-storage").textContent = `History database ${s.size_mb} MB · 5-minute history${s.first_day ? " since " + s.first_day : ""} (kept forever) · raw 3-second samples kept ${s.raw_days} days`;
  } catch { /* optional */ }
}

// hours no period covers while the base rate is empty: they'd be billed at $0
function renderUnpriced(gaps) {
  const day = (i) => new Date(2024, 0, 1 + i).toLocaleDateString([], { weekday: "long" }); // 1 Jan 2024 was a Monday
  const mon = (m) => (m.length === 12 ? "all year" : m.map((x) => MONTH_NAMES[x - 1]).join(", "));
  $("#s-unpriced").innerHTML = gaps?.length ? `<div class="warn-note"><b>Some hours have no rate, so they are billed at $0:</b><br>${
    gaps.slice(0, 8).map((g) => `${day(g.day)} ${g.start}–${g.end} (${mon(g.months)})`).join("<br>")}${gaps.length > 8 ? `<br>and ${gaps.length - 8} more` : ""}
    <br>Enter a base rate or add a period that covers them.</div>` : "";
}

function periodRows(list, which) {
  if (!list.length) return `<div class="muted small p-empty">No periods yet: the ${which === "import" ? "base" : "export"} rate applies all the time.</div>`;
  return `<div class="p-head"><span>Name</span><span>Rate / kWh</span><span>Days</span><span>From</span><span>To</span><span>Months (none = all year)</span><span></span></div>` +
    list.map((p, i) => `<div class="p-row" data-w="${which}" data-i="${i}">
      <input data-f="name" value="${esc(p.name)}" maxlength="40" aria-label="Period name">
      <input data-f="rate" type="number" step="0.001" min="0" value="${p.rate ?? ""}" aria-label="Rate per kWh">
      <select data-f="days" aria-label="Days">${Object.entries(DAYS).map(([k, l]) => `<option value="${k}" ${p.days === k ? "selected" : ""}>${l}</option>`).join("")}</select>
      <input data-f="start" type="time" value="${p.start}" aria-label="From">
      <input data-f="end" type="time" value="${p.end === "24:00" ? "00:00" : p.end}" aria-label="To">
      <div class="months" role="group" aria-label="Months">${MONTHS.map((m, k) => `<button type="button" data-m="${k + 1}" class="${p.months.includes(k + 1) ? "on" : ""}" title="${MONTH_NAMES[k]}">${m}</button>`).join("")}</div>
      <button type="button" class="icon-btn p-del" title="Remove period" aria-label="Remove period">✕</button></div>`).join("");
}

function renderPresets() {
  const sel = $("#s-preset"), keep = sel.value;
  sel.innerHTML = `<option value="">Choose a preset…</option>` +
    site.presets.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
  sel.value = site.presets.some((p) => p.id === keep) ? keep : "";
  showPreset();
}

function showPreset() {
  const p = site.presets.find((x) => x.id === $("#s-preset").value);
  $("#s-preset-apply").disabled = !p;
  $("#s-preset-info").classList.toggle("hidden", !p);
  if (p) $("#s-preset-info").innerHTML = `${esc(p.summary)} Rates as of ${esc(p.as_of)}: check them against your bill or the
    <a href="${esc(p.source)}" target="_blank" rel="noopener">utility's rate page</a>. Fill in rates, then Save.`;
}

function renderSite() {
  const t = site.t, imp = t.import, exp = t.export, cur = t.currency || "$";
  $("#s-kwp").value = site.kwp ?? "";
  $("#s-cur").value = t.currency;
  $("#s-fixed").value = t.fixed_daily || "";
  $$(".s-cur").forEach((el) => (el.textContent = cur));
  $$("#s-imp-type button").forEach((b) => b.classList.toggle("on", b.dataset.v === imp.type));
  $("#s-imp-rate-lbl").textContent = imp.type === "tou" ? "Base rate (whenever no period below applies)" : "Rate";
  $("#s-imp-rate").value = imp.rate || "";
  $("#s-imp-tou").classList.toggle("hidden", imp.type !== "tou");
  $("#s-imp-periods").innerHTML = periodRows(imp.periods, "import");
  $$("#s-exp-mode button").forEach((b) => b.classList.toggle("on", b.dataset.v === exp.mode));
  $("#s-exp-help").textContent = {
    net_metering: "Each exported kWh is credited at the import rate in effect when it was exported (1:1 retail credit, TOU-aware). If you export more than you import over the netting period, the excess can be paid at a lower net-surplus rate.",
    net_billing: "Exports earn a separate export rate (e.g. avoided-cost, NEM 3.0 or a feed-in tariff), which can also vary by time of day.",
    none: "Exported energy earns nothing; only the energy you use yourself saves money.",
  }[exp.mode];
  $("#s-nem").classList.toggle("hidden", exp.mode !== "net_metering");
  $("#s-nb").classList.toggle("hidden", exp.mode !== "net_billing");
  $("#s-surplus").value = exp.surplus_rate ?? "";
  $("#s-netting").value = exp.netting;
  $("#s-nem-match").classList.toggle("hidden", exp.mode !== "net_metering");
  $("#s-tou-match").checked = !!exp.tou_match;
  $$("#s-exp-type button").forEach((b) => b.classList.toggle("on", b.dataset.v === exp.type));
  $("#s-exp-rate-lbl").textContent = exp.type === "tou" ? "Base export rate" : "Export rate";
  $("#s-exp-rate").value = exp.rate || "";
  $("#s-exp-tou").classList.toggle("hidden", exp.type !== "tou");
  $("#s-exp-periods").innerHTML = periodRows(exp.periods, "export");
  const n = site.now;
  $("#s-now").innerHTML = n && (n.import_rate || n.export_rate) ? `Right now: <b>${esc(n.import_period)}</b> · import ${fmtRate(n.import_rate, cur)} · export ${fmtRate(n.export_rate, cur)}` : "";
  wirePeriods();
}

function wirePeriods() {
  $$("#site-card .p-row").forEach((row) => {
    const list = site.t[row.dataset.w].periods, p = list[+row.dataset.i];
    $$("[data-f]", row).forEach((inp) => (inp.oninput = () => {
      const f = inp.dataset.f;
      p[f] = f === "rate" ? (inp.value === "" ? null : +inp.value) : (f === "end" && inp.value === "00:00" ? "24:00" : inp.value);
      dirty();
    }));
    $$(".months button", row).forEach((b) => (b.onclick = () => {
      const m = +b.dataset.m;
      p.months = p.months.includes(m) ? p.months.filter((x) => x !== m) : [...p.months, m].sort((a, c) => a - c);
      b.classList.toggle("on"); dirty();
    }));
    $(".p-del", row).onclick = () => { list.splice(+row.dataset.i, 1); renderSite(); dirty(); };
  });
}
const dirty = () => { $("#s-save").disabled = false; $("#s-status").textContent = "unsaved changes"; };

function addPeriod(which) {
  const list = site.t[which].periods;
  const defs = which === "import" ? [["Peak", "16:00", "21:00", "weekdays"], ["Off-peak", "00:00", "07:00", "all"]] : [["Evening", "16:00", "21:00", "all"]];
  const [name, start, end, days] = defs[Math.min(list.length, defs.length - 1)];
  list.push({ name: list.length >= defs.length ? `Period ${list.length + 1}` : name, rate: null, days, start, end, months: [] });
  renderSite(); dirty();
}

function wireSite() {
  const num = (v) => (v === "" ? null : +v);
  $("#s-kwp").oninput = (e) => { site.kwp = num(e.target.value); dirty(); };
  $("#s-cur").oninput = (e) => { site.t.currency = e.target.value; $$(".s-cur").forEach((el) => (el.textContent = e.target.value || "$")); dirty(); };
  $("#s-fixed").oninput = (e) => { site.t.fixed_daily = num(e.target.value) || 0; dirty(); };
  $("#s-imp-rate").oninput = (e) => { site.t.import.rate = num(e.target.value) || 0; dirty(); };
  $("#s-exp-rate").oninput = (e) => { site.t.export.rate = num(e.target.value) || 0; dirty(); };
  $("#s-surplus").oninput = (e) => { site.t.export.surplus_rate = num(e.target.value); dirty(); };
  $("#s-netting").onchange = (e) => { site.t.export.netting = e.target.value; dirty(); };
  $("#s-tou-match").onchange = (e) => { site.t.export.tou_match = e.target.checked; dirty(); };
  $$("#s-imp-type button").forEach((b) => (b.onclick = () => { site.t.import.type = b.dataset.v; if (b.dataset.v === "tou" && !site.t.import.periods.length) addPeriod("import"); renderSite(); dirty(); }));
  $$("#s-exp-type button").forEach((b) => (b.onclick = () => { site.t.export.type = b.dataset.v; renderSite(); dirty(); }));
  $$("#s-exp-mode button").forEach((b) => (b.onclick = () => { site.t.export.mode = b.dataset.v; renderSite(); dirty(); }));
  $("#s-preset").onchange = showPreset;
  $("#s-preset-apply").onclick = () => {
    const p = site.presets.find((x) => x.id === $("#s-preset").value);
    if (!p) return;
    site.t = structuredClone(p.tariff);
    renderSite(); dirty();
    toast(`${p.name} filled in: press Save to use it`);
  };
  $("#s-imp-add").onclick = () => addPeriod("import");
  $("#s-exp-add").onclick = () => addPeriod("export");
  $("#s-save").onclick = async () => {
    const bad = [...site.t.import.periods, ...site.t.export.periods].find((p) => !isNum(p.rate));
    if (bad) return toast(`Enter a rate for period “${bad.name}”`, true);
    const j = await postJSON("/api/site", { system_kwp: site.kwp, tariff: site.t });
    if (!j.ok) { $("#s-status").textContent = ""; return toast("Not saved: " + j.error, true); }
    site.now = j.now;
    $("#s-save").disabled = true; $("#s-status").textContent = "saved";
    toast(j.configured ? "Rates saved: costs and savings are recalculated for all history" : "Saved");
    renderSite();
    loadBilling(); // the period names may have changed
    getJSON("/api/site").then((d) => renderUnpriced(d.unpriced)).catch(() => {});
  };
}
wireSite();

// ================================================================== history import (SolarEdge portal CSV)
let impFiles = null;
async function loadImportSummary() {
  try {
    const s = await getJSON("/api/import/portal");
    $("#imp-status").textContent = s.buckets
      ? `Imported so far: ${s.first_day} to ${s.last_day} (${s.roles.join(", ")}).` : "";
  } catch { /* optional */ }
}
$("#imp-files").onchange = (e) => {
  impFiles = [...e.target.files];
  $("#imp-check").disabled = !impFiles.length;
  $("#imp-preview").innerHTML = "";
};
async function readFiles() {
  return Promise.all(impFiles.map(async (f) => ({ name: f.name, text: await f.text() })));
}
$("#imp-check").onclick = async () => {
  if (!impFiles?.length) return;
  $("#imp-preview").innerHTML = `<p class="muted small">Reading ${impFiles.length} file(s)…</p>`;
  const j = await postJSON("/api/import/portal", { files: await readFiles(), dry_run: true });
  if (!j.ok) { $("#imp-preview").innerHTML = ""; return toast("Could not read: " + j.error, true); }
  const opts = (sel) => Object.entries(j.roles).map(([v, l]) => `<option value="${v}" ${v === sel ? "selected" : ""}>${esc(l)}</option>`).join("");
  const step = (s) => (s >= 3600 ? `${s / 3600} h` : `${Math.round(s / 60)} min`);
  $("#imp-preview").innerHTML = `<table class="tbl"><thead><tr><th>Device</th><th>Readings</th><th>From</th><th>To</th><th>Import as</th></tr></thead><tbody>
    ${j.devices.map((d) => `<tr><td class="mono">${esc(d.device)}</td><td>${d.rows} × ${step(d.step_s)}${d.too_coarse ? ' <span class="bad">too coarse for TOU</span>' : ""}</td>
      <td>${esc(d.start.replace("T", " "))}</td><td>${esc(d.end.replace("T", " "))}</td>
      <td><select data-dev="${esc(d.device)}" ${d.too_coarse ? "disabled" : ""}>${opts(d.role)}</select></td></tr>`).join("")}</tbody></table>
    <p class="muted small" id="imp-warn"></p>
    <button type="button" class="btn sm" id="imp-go">Import</button>`;
  const sels = () => [...document.querySelectorAll("#imp-preview select")];
  const warn = () => {
    const roles = sels().map((s) => s.value);
    const msgs = [];
    if (!roles.includes("grid")) msgs.push("No grid meter selected: import, export and the bill check stay empty for these dates unless it was imported before.");
    if (!roles.includes("battery")) msgs.push("No battery selected: until it is imported, solar for these dates includes what the battery gave back (house use, import and export are not affected).");
    $("#imp-warn").textContent = msgs.join(" ");
  };
  sels().forEach((s) => (s.onchange = warn));
  warn();
  $("#imp-go").onclick = async () => {
    const roles = Object.fromEntries(sels().map((s) => [s.dataset.dev, s.disabled ? "ignore" : s.value]));
    $("#imp-go").disabled = true; $("#imp-go").textContent = "Importing…";
    const r = await postJSON("/api/import/portal", { files: await readFiles(), roles });
    $("#imp-go").disabled = false; $("#imp-go").textContent = "Import";
    if (!r.ok) return toast("Not imported: " + r.error, true);
    $("#imp-preview").innerHTML = "";
    $("#imp-files").value = ""; impFiles = null; $("#imp-check").disabled = true;
    toast(`Imported ${r.written} five-minute readings on ${r.days.length} day(s)` + (r.skipped ? `; ${r.skipped} already logged by the dashboard were kept` : ""));
    loadImportSummary();
  };
};

// ================================================================== backup & restore
$("#bk-download").onclick = async () => {
  const b = $("#bk-download");
  b.disabled = true; b.textContent = "Preparing backup…";
  try {
    const r = await fetch("/api/backup", { headers: { "X-Write-Token": writeToken() } });
    if (!r.ok) throw new Error(`${r.status} ${(await r.text()).replace(/<[^>]+>/g, " ").trim().slice(0, 160)}`);
    const name = (r.headers.get("Content-Disposition") || "").match(/filename="?([^";]+)/)?.[1] || "solaredge-backup.zip";
    const url = URL.createObjectURL(await r.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (e) { toast("Backup failed: " + e.message, true); }
  b.disabled = false; b.textContent = "Download backup";
};
$("#bk-file").onchange = (e) => { $("#bk-restore").disabled = !e.target.files.length; };
$("#bk-restore").onclick = async () => {
  const f = $("#bk-file").files[0];
  if (!f) return;
  const b = $("#bk-restore");
  b.disabled = true; b.textContent = "Restoring…";
  $("#bk-status").textContent = `Uploading ${(f.size / 1e6).toFixed(1)} MB…`;
  const fd = new FormData();
  fd.append("backup", f);
  fd.append("settings", $("#bk-settings").checked ? "1" : "0");
  let j;
  try {
    const r = await fetch("/api/backup/restore", { method: "POST", headers: { "X-Write-Token": writeToken() }, body: fd });
    const txt = await r.text();
    try { j = JSON.parse(txt); } catch { j = { ok: false, error: txt.replace(/<[^>]+>/g, " ").trim().slice(0, 200) }; }
  } catch (e) { j = { ok: false, error: String(e) }; }
  b.textContent = "Restore";
  if (!j.ok) { b.disabled = false; $("#bk-status").textContent = ""; return toast("Not restored: " + j.error, true); }
  $("#bk-file").value = "";
  const parts = [`Restored ${j.buckets} five-minute readings on ${j.days} day(s)`];
  if (j.first_day) parts.push(`history now covers ${j.first_day} to ${j.last_day}`);
  if (j.settings?.length) parts.push("settings applied: " + j.settings.join(", "));
  if (j.settings_error) parts.push("settings not applied: " + j.settings_error);
  $("#bk-status").textContent = parts.join("; ") + ".";
  toast(parts[0]);
  if (j.settings?.length) loadSettingsTab();
  loadImportSummary();
};

// ================================================================== meter roles & battery
let meterCfg = null;
async function loadMeterRoles() {
  try { meterCfg = await getJSON("/api/meter-config"); } catch { return; }
  const { meters, roles } = meterCfg;
  $("#prod-separate").checked = meterCfg.production_separate;
  const showCap = !!state.snap?.battery_estimated;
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
  const j = await postJSON("/api/meter-config", { assigned, production_separate: $("#prod-separate").checked,
    battery_capacity_wh: $("#batt-cap-row").classList.contains("hidden") ? null : Math.round(+$("#batt-cap").value * 1000) });
  toast(j.ok ? "Saved" : "Not saved: " + j.error, !j.ok);
  if (j.ok) setTimeout(loadMeterRoles, 1500);
};

// ================================================================== connection
const cStatus = (html) => ($("#c-status").innerHTML = html);
async function loadConnection() {
  let c;
  try { c = await getJSON("/api/connection"); } catch { return; }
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
  $("#c-test").disabled = $("#c-save").disabled = true;
  cStatus(`<span class="muted">${action === "test" ? "Testing" : "Connecting to"} ${esc(body.host)}:${body.port}…</span>`);
  const j = await postJSON("/api/connection", body);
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
    window.dispatchEvent(new CustomEvent("connection-changed", { detail: { ok: !j.error } }));
  }
}
$("#c-test").onclick = () => connAction("test");
$("#conn-form").onsubmit = (e) => { e.preventDefault(); connAction("save"); };

// ================================================================== inverter controls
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
  WSetMod: "", VarSetMod: "", "PFWInj.Ext": "Over-excited supplies vars to the grid; under-excited absorbs them.", ES: "",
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
  const isDirty = k in settingsPending && String(settingsPending[k]) !== String(cur);
  return `<div class="ctl-row${isDirty ? " dirty" : ""}" id="row-${k}">
    <div class="ctl-text"><div class="ctl-lbl">${esc(CTRL_LABELS[pname(k)] || d.label)}</div>
      ${d.help ? `<div class="ctl-help">${esc(d.help)}</div>` : ""}</div>
    <div class="ctl-input">${ctl}
      <button class="btn sm" data-apply="${k}" ${isDirty && !ro ? "" : "disabled"}>Apply</button></div>
    <div class="ctl-now">Now: <b>${esc(curText(d, cur))}</b>${isDirty ? ' <span class="chg">· unsaved change</span>' : ""}</div>
  </div>`;
}

function regInfo(items) {
  const ss = items.filter(([, d]) => d.sunspec).map(([, d]) => d.addr);
  if (ss.length) return `SunSpec model ${items[0][1].sunspec} · register${ss.length > 1 ? "s" : ""} ${[...new Set(ss)].sort((a, b) => a - b).join(", ")}`;
  return "Registers " + items.map(([, d]) => "0x" + d.addr.toString(16).toUpperCase()).join(", ");
}

export async function loadSettings(keepPending = false) {
  if (!keepPending) settingsPending = {};
  let meta;
  try { meta = await getJSON("/api/settings"); } catch (e) { return toast("Could not load settings: " + e.message, true); }
  settingsMeta = meta;
  const { definitions: defs, values: vals, read_only: ro, token_required: tok } = meta;
  $("#token-row").classList.toggle("hidden", !tok);
  $("#ro-note").classList.toggle("hidden", !ro);
  if (tok && !$("#token").value) $("#token").value = localStorage.getItem("writeToken") || "";

  const groups = {};
  for (const [k, d] of Object.entries(defs)) (groups[d.group] ||= []).push([k, d]);
  const hiddenGroups = [], cards = [];
  for (const [g, items] of Object.entries(groups)) {
    const spec = CTRL_GROUPS.find((s) => s.match.test(g)) || {};
    let ena = items.find(([, d]) => ENABLE_OPTS(d.options) && /enable/i.test(d.label + d.help));
    let rest = items.filter((it) => it !== ena);
    if (ena && !rest.length && !spec.title) { hiddenGroups.push(g.replace(/\s*\(.*\)$/, "")); continue; } // a switch with nothing to switch
    if (ena && !rest.length) { rest = [ena]; ena = undefined; } // a known single on/off control (e.g. grid connection)
    let modeOff = [];
    if (spec.mode) {
      const mk = rest.find(([k]) => pname(k) === spec.mode.key);
      if (mk) {
        const m = mk[0] in settingsPending ? settingsPending[mk[0]] : vals[mk[0]];
        const keep = spec.mode.show(m);
        modeOff = rest.filter(([k]) => /^(WSet|WSetPct|VarSet|VarSetPct)$/.test(pname(k)) && !keep.includes(pname(k)));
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
    : `<div class="card muted">No writable controls are available yet. If you just connected, wait a few seconds and press <b>Reload values</b>.
       The <b>Current settings</b> tab shows exactly which register blocks the inverter answered.</div>`;
  $("#ctl-hidden").innerHTML = hiddenGroups.length
    ? `Not shown: ${hiddenGroups.map(esc).join(", ")} — the inverter exposes the on/off switch but not the value it controls.` : "";

  $$("#settings-groups .seg button").forEach((b) => (b.onclick = () => { settingsPending[b.dataset.k] = +b.dataset.v; loadSettings(true); }));
  $$("#settings-groups select, #settings-groups input[type=number]").forEach((el) => {
    el.oninput = () => {
      const k = el.dataset.k, cur = settingsMeta.values[k];
      if (el.value === "" || String(+el.value) === String(cur)) delete settingsPending[k]; else settingsPending[k] = +el.value;
      const row = byId("row-" + k), isDirty = k in settingsPending;
      row.classList.toggle("dirty", isDirty);
      row.querySelector("[data-apply]").disabled = !isDirty || ro;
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
  $("#modal-cancel").focus();
  modalCancel = () => loadSettings(true); // put a flipped switch back
  $("#modal-ok").onclick = async () => {
    modalCancel = null;
    closeModal(false);
    const j = await postJSON("/api/settings/" + encodeURIComponent(k), { value: v });
    if (j.ok) {
      const okMatch = d.options ? +j.value === +v : Math.abs(j.value - v) < 0.01;
      toast(`${CTRL_LABELS[pname(k)] || d.label}: inverter now reports ${show(j.value)}` + (okMatch ? " ✓" : " — differs from requested value!"), !okMatch);
      delete settingsPending[k];
    } else toast(`Write failed: ${j.error}`, true);
    loadSettings(true);
  };
}
$("#modal-cancel").onclick = () => closeModal(true);
$("#modal").onclick = (e) => { if (e.target.id === "modal") closeModal(true); };
addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal").classList.contains("hidden")) closeModal(true); });
$("#ctl-reload").onclick = () => loadSettings();
$("#rediscover").onclick = async () => { await postJSON("/api/rediscover"); toast("Re-scanning…"); setTimeout(loadSettings, 3000); };

