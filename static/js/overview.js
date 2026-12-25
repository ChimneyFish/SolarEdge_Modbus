// Overview cards fed from history: the bill that is running now, and solar from both systems.
import { billNotes, billTable } from "./bill.js";
import { barChart, legend, tipRow } from "./charts.js";
import { $, cssVar, dayLabel, fmtKWh, fmtPct, getJSON, iso, isNum, parseISO } from "./util.js";

const active = () => $("#page-overview").classList.contains("active");
let prod = null;

const usedTotal = (b) => `<div class="bill-used"><span>Total used</span> <b>${fmtKWh(b.home_wh)}</b>
  <span class="muted small">${fmtKWh(Math.max(0, b.home_wh - b.import_wh))} self-generated + ${fmtKWh(b.import_wh)} imported</span>
  ${b.solar_missing_pct >= 1 ? `<span class="bad small">Solar readings are missing for ${fmtPct(b.solar_missing_pct)} of this time, so this is too low.</span>` : ""}</div>`;

async function loadBillCard() {
  const today = iso(new Date()), card = $("#ov-bill-card");
  let d;
  try { d = await getJSON(`/api/bills?start=${today}&end=${today}`); } catch { return; }
  const b = d.buckets[0];
  card.classList.toggle("hidden", !b || !d.tariff_configured);
  if (!b || !d.tariff_configured) return;
  const f = (s) => dayLabel(s, { month: "short", day: "numeric" });
  $("#ov-bill-title").innerHTML = `This bill so far <span class="muted small">${f(b.key)} – today · closes ${f(b.closes)}</span>`;
  $("#ov-bill").innerHTML = usedTotal(b) + billTable(b, d) + billNotes(b, d) + (d.bill_dates ? ""
    : `<p class="small">Using calendar months. <a href="#settings" class="h-link" data-goto="billing">Enter your bill dates</a> so the bank matches your real bills.</p>`);
}

const SERIES = [
  { key: "solaredge_wh", label: "SolarEdge", color: "--solar" },
  { key: "garage_wh", label: "Garage", color: "--garage" },
];
const total = (r) => (r.solaredge_wh || 0) + (r.garage_wh || 0);

export function redrawOverview() {
  if (!active() || !prod) return;
  $("#prod-card").classList.toggle("hidden", !prod.garage);
  if (!prod.garage) return;
  const sum = (k) => prod.days.reduce((s, r) => s + (r[k] || 0), 0);
  $("#prod-total").textContent = `SolarEdge ${fmtKWh(sum("solaredge_wh"))} + garage ${fmtKWh(sum("garage_wh"))} = ${fmtKWh(sum("solaredge_wh") + sum("garage_wh"))}`;
  legend($("#prod-legend"), SERIES, null, null, "box");
  const today = iso(new Date());
  const slots = prod.days.map((r) => ({ key: r.day, label: String(parseISO(r.day).getDate()), partial: r.day === today,
    title: dayLabel(r.day, { weekday: "short", month: "short", day: "numeric" }), row: total(r) || isNum(r.solaredge_wh) || isNum(r.garage_wh) ? r : null }));
  barChart($("#prod-chart"), slots, SERIES, { stacked: true, scale: 1000, yfmt: (v) => `${v}`,
    tip: (sl) => `<div class="tt">${sl.title}${sl.partial ? " (so far)" : ""}</div>` + (sl.row
      ? SERIES.map((s) => tipRow(s.label, fmtKWh(sl.row[s.key]), cssVar(s.color))).join("") + tipRow("Together", fmtKWh(total(sl.row)))
      : `<div class="tr muted"><span>no data logged</span></div>`) });
}

export async function loadOverview() {
  if (!active()) return;
  loadBillCard();
  try { prod = await getJSON("/api/production?days=30"); } catch { return; }
  redrawOverview();
}
addEventListener("resize", () => { clearTimeout(window._rzo); window._rzo = setTimeout(redrawOverview, 150); });
