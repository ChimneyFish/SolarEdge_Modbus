// Current settings tab: every configuration register, grouped and explained.
import { $, $$, esc, getJSON, toast } from "./util.js";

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
    window.dispatchEvent(new CustomEvent("goto", { detail: { tab: "settings" } }));
    setTimeout(() => { const row = document.getElementById("row-" + t.dataset.k);
      if (row) { row.scrollIntoView({ block: "center" }); row.classList.add("flash"); setTimeout(() => row.classList.remove("flash"), 1600);
        const el = document.getElementById("in-" + t.dataset.k); if (el) el.focus(); } }, 400);
  }));
}
$("#cs-showall").onchange = (e) => { csShowAll = e.target.checked; localStorage.setItem("csShowAll", csShowAll ? "1" : "0"); if (currentData) renderCurrent(currentData); };
$("#cs-search").oninput = (e) => { csFilter = e.target.value.trim(); if (currentData) renderCurrent(currentData); };
export async function loadCurrent() {
  clearTimeout(currentRetry);
  let d;
  try { d = await getJSON("/api/current-settings"); } catch (e) { d = { sections: null, error: e.message }; }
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
