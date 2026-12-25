// History tab: day / week / month / year / lifetime views of energy, cost and performance,
// with period navigation, comparison, calendar heatmap, electrical detail and CSV export.
import { billNotes, billTable, coverageNote } from "./bill.js";
import { barChart, heatmap, hideTip, legend, lineChart, tipRow } from "./charts.js";
import { availableSeries, POWER_SERIES } from "./live.js";
import {
  $, $$, addDays, cssVar, dayLabel, esc, fmt, fmtKWh, fmtMoney, fmtPct, fmtRate, fmtW, getJSON, iso, isNum,
  monthLabel, parseISO, state, storedSet,
} from "./util.js";

const PERIODS = ["day", "week", "month", "bill", "year", "lifetime"];
const H = {
  period: PERIODS.includes(localStorage.getItem("hPeriod")) ? localStorage.getItem("hPeriod") : "day",
  anchor: new Date(),
  compare: localStorage.getItem("hCompare") || "",
  metric: localStorage.getItem("hMetric") || "energy",
  cumMetric: localStorage.getItem("hCum") || "solar_wh",
  detail: localStorage.getItem("hDetail") || "ac_voltage",
  table: false,
  token: 0,
  firstDay: null,
  bills: [],   // [{start, end}] from the bill dates in Settings; empty = calendar months
};
H.anchor.setHours(12, 0, 0, 0);
const hiddenPower = storedSet("hiddenSeries");
const hiddenBars = storedSet("hiddenDaily");

const ENERGY_SERIES = [  // same entities, same colours as the power chart
  { key: "home_wh", label: "Total used", color: "--load" },
  { key: "solar_wh", label: "Produced", color: "--solar" },
  { key: "import_wh", label: "Imported", color: "--grid-c" },
];
const METRICS = {
  energy: { label: "Energy", series: ENERGY_SERIES, scale: 1000, unit: "kWh", yfmt: (v) => `${v}` },
  savings: { label: "Savings", series: [{ key: "savings", label: "Savings", color: "--accent" }], money: true },
  bill: { label: "Net bill", series: [{ key: "bill", label: "Net bill", color: "--accent" }], money: true },
  yield: { label: "Yield", series: [{ key: "specific_yield", label: "Specific yield", color: "--solar" }], unit: "kWh/kWp", needsKwp: true },
};
const CUM = {
  solar_wh: { label: "Produced", color: "--solar" }, home_wh: { label: "Total used", color: "--load" },
  import_wh: { label: "Imported", color: "--grid-c" }, export_wh: { label: "Exported", color: "--grid-c" },
  savings: { label: "Savings", color: "--accent", money: true },
};
const DETAIL = [
  { key: "ac_voltage", label: "AC voltage (inverter)", unit: "V", d: 1, band: ["ac_voltage_min", "ac_voltage_max"] },
  { key: "grid_voltage", label: "Grid voltage (meter)", unit: "V", d: 1, band: ["grid_voltage_min", "grid_voltage_max"] },
  { key: "ac_freq", label: "Frequency", unit: "Hz", d: 2, band: ["ac_freq_min", "ac_freq_max"] },
  { key: "ac_pf", label: "Power factor", unit: "", d: 3, get: (r) => (isNum(r.ac_pf) && r.ac_power > 20 ? r.ac_pf / 100 : null) },
  { key: "ac_var", label: "Reactive power", unit: "var", d: 0 },
  { key: "ac_va", label: "Apparent power", unit: "VA", d: 0 },
  { key: "dc_voltage", label: "DC voltage", unit: "V", d: 0 },
  { key: "temp", label: "Inverter temperature", unit: "°C", d: 1 },
  { key: "eff", label: "Inverter efficiency", unit: "%", d: 1,
    get: (r) => (r.dc_power > 100 && isNum(r.ac_power) ? Math.min(100, (100 * r.ac_power) / r.dc_power) : null) },
];

// ------------------------------------------------------------------ periods
function monthEnd(d) { return new Date(d.getFullYear(), d.getMonth() + 1, 0, 12); }
/** The bill containing date a (the nearest one if a is outside the list). */
function billAt(a) {
  const k = iso(a), hit = H.bills.find((b) => b.start <= k && k <= b.end);
  return hit || (H.bills.length && k < H.bills[0].start ? H.bills[0] : H.bills[H.bills.length - 1]);
}
function range(period, a) {
  if (period === "bill" && H.bills.length) {
    const b = billAt(a), y = { month: "short", day: "numeric", year: "numeric" };
    const y0 = b.start.slice(0, 4) === b.end.slice(0, 4) ? { month: "short", day: "numeric" } : y;
    return { start: b.start, end: b.end, group: "day", label: `${dayLabel(b.start, y0)} – ${dayLabel(b.end, y)}` };
  }
  if (period === "bill") period = "month";
  const today = iso(new Date());
  switch (period) {
    case "day": return { start: iso(a), end: iso(a), group: "day", label: a.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric", year: "numeric" }) };
    case "week": {
      const mon = addDays(a, -((a.getDay() + 6) % 7)), sun = addDays(mon, 6);
      const same = mon.getMonth() === sun.getMonth();
      return { start: iso(mon), end: iso(sun), group: "day",
        label: `${mon.toLocaleDateString([], { month: "short", day: "numeric" })} – ${sun.toLocaleDateString([], same ? { day: "numeric", year: "numeric" } : { month: "short", day: "numeric", year: "numeric" })}` };
    }
    case "month": return { start: iso(new Date(a.getFullYear(), a.getMonth(), 1, 12)), end: iso(monthEnd(a)), group: "day",
      label: a.toLocaleDateString([], { month: "long", year: "numeric" }) };
    case "year": return { start: `${a.getFullYear()}-01-01`, end: `${a.getFullYear()}-12-31`, group: "month", label: String(a.getFullYear()) };
    default: {
      const first = H.firstDay || today;
      const months = (+today.slice(0, 4) - +first.slice(0, 4)) * 12 + (+today.slice(5, 7) - +first.slice(5, 7)) + 1;
      return { start: first, end: today, group: months <= 36 ? "month" : "year",
        label: `All time${H.firstDay ? " · since " + dayLabel(first, { month: "short", day: "numeric", year: "numeric" }) : ""}` };
    }
  }
}
function shift(period, a, n) {
  if (period === "bill" && H.bills.length) {
    const b = billAt(a);
    return n < 0 ? addDays(parseISO(b.start), -1) : addDays(parseISO(b.end), 1);
  }
  if (period === "bill") period = "month";
  const d = new Date(a);
  if (period === "day") d.setDate(d.getDate() + n);
  else if (period === "week") d.setDate(d.getDate() + 7 * n);
  else if (period === "month") { d.setDate(1); d.setMonth(d.getMonth() + n); }
  else if (period === "year") d.setFullYear(d.getFullYear() + n);
  return d;
}
function compareAnchor() {
  if (!H.compare || H.period === "lifetime") return null;
  if (H.period === "bill" && H.bills.length) {
    let d = shift("bill", H.anchor, -1);
    if (H.compare === "year") { d = parseISO(billAt(H.anchor).start); d.setFullYear(d.getFullYear() - 1); }
    return iso(d) < H.bills[0].start ? null : d;
  }
  if (H.compare === "prev" || H.period === "year") return shift(H.period, H.anchor, -1);
  if (H.period === "week") return addDays(H.anchor, -364); // same weekday, a year earlier
  const d = new Date(H.anchor); d.setFullYear(d.getFullYear() - 1); return d;
}
const NOUN = { day: "day", week: "week", month: "month", bill: "bill", year: "year" };
function compareName(short = false) {
  if (!H.compare) return "";
  const prev = H.compare === "prev" || H.period === "year";
  if (short) return prev ? `prev. ${NOUN[H.period]}` : "last year";
  return prev ? { day: "Previous day", week: "Previous week", month: "Previous month", bill: "Previous bill", year: "Previous year" }[H.period]
    : `Same ${NOUN[H.period]} last year`;
}

// ------------------------------------------------------------------ loading
export async function loadHistoryTab() {
  const tok = ++H.token;
  if (!H.firstDay) { try { H.firstDay = (await getJSON("/api/storage")).first_day; } catch { /* keep going */ } }
  try { H.bills = (await getJSON("/api/billing")).bills; } catch { /* keep the last list */ }
  if (tok !== H.token) return;
  const closed = H.bills.filter((b) => b.end < iso(new Date())).pop();
  if (closed && !localStorage.getItem("hBillStart")) { $("#h-bill-start").value = closed.start; $("#h-bill-end").value = closed.end; }
  const r = range(H.period, H.anchor);
  renderBar(r);
  $("#h-body").classList.add("loading");
  const tz = (s) => parseISO(s).setHours(0, 0, 0, 0) / 1000;
  const seriesRange = (rr) => (H.period === "day" ? `/api/series?day=${rr.start}&points=288`
    : `/api/series?start=${tz(rr.start)}&end=${tz(iso(addDays(parseISO(rr.end), 1)))}&points=700`);
  const jobs = {
    main: getJSON(`/api/energy?start=${r.start}&end=${r.end}&group=${r.group}`),
    days: r.group === "day" ? null : getJSON(`/api/energy?start=${r.start}&end=${r.end}&group=day`),
    series: ["day", "week", "month"].includes(H.period) ? getJSON(seriesRange(r)) : null,
    bill: H.period === "bill" ? getJSON(`/api/bill?start=${r.start}&end=${r.end < iso(new Date()) ? r.end : iso(new Date())}`) : null,
    bills: ["year", "lifetime"].includes(H.period) ? getJSON(`/api/bills?start=${r.start}&end=${r.end}`) : null,
  };
  const ca = compareAnchor();
  if (ca) {
    const cr = range(H.period, ca);
    jobs.cmp = getJSON(`/api/energy?start=${cr.start}&end=${cr.end}&group=day`);
    if (H.period === "day") jobs.cmpSeries = getJSON(seriesRange(cr));
    H.cmpRange = cr;
  }
  const out = {};
  try {
    await Promise.all(Object.entries(jobs).map(async ([k, p]) => { out[k] = p ? await p : null; }));
  } catch (e) {
    if (tok !== H.token) return;
    $("#h-body").classList.remove("loading");
    $("#h-kpis").innerHTML = `<div class="card muted">Could not load history: ${esc(e.message)}</div>`;
    return;
  }
  if (tok !== H.token) return; // a newer request is in flight
  out.days = out.days || out.main;
  Object.assign(H, { r, data: out });
  if (out.main.first_day) H.firstDay = out.main.first_day;
  $("#h-body").classList.remove("loading");
  renderHistory();
}

function renderBar(r) {
  $$("#h-period button").forEach((b) => b.classList.toggle("on", b.dataset.p === H.period));
  $("#h-label").textContent = r.label;
  $("#h-date").value = iso(H.anchor);
  const today = iso(new Date()), life = H.period === "lifetime";
  $("#h-prev").disabled = life || (H.firstDay && r.start <= H.firstDay);
  $("#h-next").disabled = life || r.end >= today;
  $("#h-today").disabled = life || (r.start <= today && today <= r.end);
  $("#h-compare").disabled = life;
  $("#h-compare").value = H.compare;
  $$("#h-compare option[value]").forEach((o) => {
    if (o.value === "prev") o.textContent = `vs previous ${NOUN[H.period] || "period"}`;
    if (o.value === "year") o.textContent = H.period === "year" ? "vs previous year" : `vs same ${NOUN[H.period] || "period"} last year`;
  });
  const defRes = { day: "5m", week: "5m", month: "day", bill: "bill", year: "month", lifetime: "month" }[H.period];
  if (!$("#h-res").dataset.touched) $("#h-res").value = defRes;
}

// ------------------------------------------------------------------ rendering
function renderHistory() {
  hideTip();
  if (!H.data || !$("#page-history").classList.contains("active")) return;
  const { main, cmp } = H.data;
  renderWarnings(main.total);
  const t = main.total, c = cmp?.total;
  const cur = main.currency, tariff = main.tariff_configured;
  $("#h-empty").classList.toggle("hidden", !!t);
  $$(".h-needs-data").forEach((el) => el.classList.toggle("hidden", !t));
  if (!t) {
    $("#h-kpis").innerHTML = "";
    $("#h-empty").innerHTML = `No data was logged ${H.period === "day" ? "on this day" : "in this period"}.` +
      (H.firstDay ? ` History starts ${dayLabel(H.firstDay, { month: "long", day: "numeric", year: "numeric" })}.` : "");
    return;
  }
  renderKpis(t, c, cur, tariff, main);
  renderMain();
  renderCompare();
  renderCost(t, cur, tariff, main);
  renderPerf(t, main);
  renderHeat();
  renderDetail();
  renderTable();
}

function renderWarnings(t) {
  const miss = t?.solar_missing_pct > 1;
  $("#h-warn").innerHTML = miss ? `<div class="warn-note"><b>Solar readings are missing for ${fmtPct(t.solar_missing_pct)} of this time</b>, so produced, total used and savings are too low.
    Imported, exported and the bill are not affected. <a href="#settings" class="h-link" data-goto="tariff">Import your production meter history</a> in Settings to fill it in.</div>` : "";
}

function delta(a, b, unit = "%") {
  if (!isNum(a) || !isNum(b) || !H.compare) return "";
  if (unit === "pt") { const d = a - b; return `<span class="delta">${d >= 0 ? "▲" : "▼"} ${Math.abs(d).toFixed(0)} pt vs ${compareName(true)}</span>`; }
  if (b === 0) return "";
  const d = (100 * (a - b)) / Math.abs(b);
  return `<span class="delta">${d >= 0 ? "▲" : "▼"} ${Math.abs(d).toFixed(0)}% vs ${compareName(true)}</span>`;
}
function renderKpis(t, c, cur, tariff, main) {
  const multi = H.period !== "day";
  const days = t.days || 1;
  const tiles = [
    ["Total used", fmtKWh(t.home_wh), `${fmtKWh(Math.max(0, t.home_wh - t.import_wh))} self-generated + ${fmtKWh(t.import_wh)} imported` + delta(t.home_wh, c?.home_wh), "sw-load"],
    ["Produced", fmtKWh(t.solar_wh), (main.kwp ? `${fmt(t.specific_yield, "kWh/kWp", 2)}` : multi ? `${fmtKWh(t.solar_wh / days)} / day` : `peak ${fmtW(t.pv_peak_w)}`) + delta(t.solar_wh, c?.solar_wh), "sw-pv"],
    ["Imported", fmtKWh(t.import_wh), (tariff ? `costs ${fmtMoney(t.import_cost, cur)} before export` : multi ? `${fmtKWh(t.import_wh / days)} / day` : `peak ${fmtW(t.import_peak_w)}`) + delta(t.import_wh, c?.import_wh), "sw-grid"],
    ["Exported", fmtKWh(t.export_wh), (multi ? `${fmtKWh(t.export_wh / days)} / day` : "to the grid") + delta(t.export_wh, c?.export_wh), "sw-grid"],
    ["Self-sufficiency", fmtPct(t.self_sufficiency_pct), `self-consumption ${fmtPct(t.self_consumption_pct)}` + delta(t.self_sufficiency_pct, c?.self_sufficiency_pct, "pt"), ""],
  ];
  const bill = H.data.bill;
  if (tariff && bill) tiles.push([bill.end < H.r.end ? "Bill so far" : "Bill", fmtMoney(bill.total_cost, cur), `saved ${fmtMoney(t.savings, cur)}` + delta(t.savings, c?.savings), ""]);
  else if (tariff && !isNum(t.bill)) tiles.push(["Savings", fmtMoney(t.savings, cur), `before banking · <a href="#history" class="h-link" data-bill-view>see the bill</a>`, ""]);
  else if (tariff) tiles.push(["Savings", fmtMoney(t.savings, cur), `net bill ${fmtMoney(t.bill, cur)}` + delta(t.savings, c?.savings), ""]);
  else tiles.push(["Savings", "—", `<a href="#settings" class="h-link" data-goto="tariff">Set your electricity rates</a>`, ""]);
  $("#h-kpis").innerHTML = tiles.map(([l, v, sub, sw]) => `<div class="kpi"><div class="k-lbl">${sw ? `<i class="sw ${sw}"></i>` : ""}${l}</div>
    <div class="k-val">${v}</div><div class="k-sub">${sub}</div></div>`).join("");
}

// slots for bar charts: one per calendar unit in the range, so gaps stay visible
function slotsFor(data, group, r) {
  const by = Object.fromEntries((data.buckets || []).map((b) => [b.key, b]));
  const slots = [];
  if (group === "day") {
    for (let d = parseISO(r.start); iso(d) <= r.end; d = addDays(d, 1)) {
      const k = iso(d);
      slots.push({ key: k, label: H.period === "week" ? d.toLocaleDateString([], { weekday: "short", day: "numeric" }) : H.period === "bill" ? `${d.getMonth() + 1}/${d.getDate()}` : String(d.getDate()),
        row: by[k] || null, partial: by[k]?.partial, title: dayLabel(k, { weekday: "short", month: "short", day: "numeric", year: "numeric" }) });
    }
  } else if (group === "month") {
    const [y0, m0] = r.start.split("-").map(Number), [y1, m1] = r.end.split("-").map(Number);
    for (let y = y0, m = m0; y < y1 || (y === y1 && m <= m1); m === 12 ? (y++, m = 1) : m++) {
      const k = `${y}-${String(m).padStart(2, "0")}`;
      slots.push({ key: k, label: monthLabel(k, y0 === y1 ? { month: "short" } : { month: "short", year: "2-digit" }), row: by[k] || null,
        partial: by[k]?.partial, title: monthLabel(k, { month: "long", year: "numeric" }) });
    }
  } else {
    for (let y = +r.start.slice(0, 4); y <= +r.end.slice(0, 4); y++)
      slots.push({ key: String(y), label: String(y), row: by[String(y)] || null, partial: by[String(y)]?.partial, title: String(y) });
  }
  return slots;
}

function bucketTip(sl, cur, tariff) {
  const d = sl.row;
  if (!d) return `<div class="tt">${esc(sl.title)}</div><div class="tr muted"><span>no data logged</span></div>`;
  const notes = [];
  if (sl.partial) notes.push("so far");
  if (d.coverage_pct !== null && d.coverage_pct < 95) notes.push(`${Math.round(d.coverage_pct)}% of the time logged`);
  if (d.filled_pct > 1) notes.push(`${Math.round(d.filled_pct)}% filled from meter counters`);
  return `<div class="tt">${esc(sl.title)}</div>` +
    ENERGY_SERIES.map((s) => tipRow(s.label, fmtKWh(d[s.key]), cssVar(s.color))).join("") +
    tipRow("Exported", fmtKWh(d.export_wh)) +
    (d.charge_wh || d.discharge_wh ? tipRow("Battery in / out", `${fmtKWh(d.charge_wh)} / ${fmtKWh(d.discharge_wh)}`) : "") +
    tipRow("Self-sufficiency", fmtPct(d.self_sufficiency_pct)) +
    (tariff ? tipRow("Savings", fmtMoney(d.savings, cur)) + (isNum(d.bill) ? tipRow("Net bill", fmtMoney(d.bill, cur)) : "") : "") +
    (isNum(d.specific_yield) ? tipRow("Yield", fmt(d.specific_yield, "kWh/kWp", 2)) : "") +
    tipRow("Peak solar", fmtW(d.pv_peak_w)) +
    (notes.length ? `<div class="tr muted"><span>${esc(notes.join(" · "))}</span></div>` : "") +
    (H.period !== "day" ? `<div class="tr muted"><span>click to open</span></div>` : "");
}

function drill(sl) {
  if (sl.bill) { H.period = "bill"; H.anchor = parseISO(sl.key); }
  else if (sl.key.length === 10) { H.period = "day"; H.anchor = parseISO(sl.key); }
  else if (sl.key.length === 7) { H.period = "month"; H.anchor = parseISO(sl.key + "-01"); }
  else { H.period = "year"; H.anchor = parseISO(sl.key + "-01-01"); }
  localStorage.setItem("hPeriod", H.period);
  loadHistoryTab();
}

function renderMain() {
  const { main, series } = H.data, cur = main.currency;
  const isDay = H.period === "day";
  $("#h-metric").classList.toggle("hidden", isDay);
  $("#h-soc-wrap").classList.add("hidden");
  if (isDay) {
    $("#h-main-title").innerHTML = `Power <span class="muted small">5-minute averages · W</span>`;
    const rows = series.rows;
    const ser = availableSeries(state.snap).length ? availableSeries(state.snap)
      : POWER_SERIES.filter((s) => rows.some((r) => isNum(r[s.key])));
    legend($("#h-legend"), ser, hiddenPower, renderMain);
    const t0 = series.start, t1 = series.end;
    const xticks = []; for (let h = 0; h <= 24; h += 3) xticks.push(t0 + h * 3600);
    const xfmt = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    lineChart($("#h-chart"), rows, ser, { t0, t1, hidden: hiddenPower, zero: true, gap: 901, xticks, xfmt, tipfmt: (v) => fmtW(v),
      tipTitle: (r) => `${xfmt(r.t - 150)}–${xfmt(r.t + 150)}`,
      tipExtra: (r) => (r.n === 0 && r.fill_secs ? `<div class="tr muted"><span>no readings (gap)</span></div>` : "") });
    if (rows.some((r) => isNum(r.soe))) {
      $("#h-soc-wrap").classList.remove("hidden");
      lineChart($("#h-soc"), rows, [{ key: "soe", label: "State of energy", color: "--batt", band: ["soe_min", "soe_max"] }],
        { t0, t1, gap: 901, xticks, xfmt, min: 0, max: 100, ticks: [0, 25, 50, 75, 100], yfmt: (v) => v + "%", tipfmt: (v) => fmt(v, "%", 1),
          tipTitle: (r) => `${xfmt(r.t - 150)}–${xfmt(r.t + 150)}` });
    }
    return;
  }
  // bars
  if (!main.kwp && H.metric === "yield") H.metric = "energy";
  if (!main.tariff_configured && METRICS[H.metric].money) H.metric = "energy";
  $$("#h-metric button").forEach((b) => {
    const m = METRICS[b.dataset.m];
    b.classList.toggle("on", b.dataset.m === H.metric);
    b.disabled = (m.money && !main.tariff_configured) || (m.needsKwp && !main.kwp);
    b.title = b.disabled ? (m.money ? "Set your electricity rates in Settings → Site & tariff" : "Set the system size in Settings → Site & tariff") : "";
  });
  // with bill dates the net bill exists per bill only: whole bills in the year views, none in the others
  const perBill = main.bill_dates && main.buckets.every((b) => b.bill === null), bills = perBill ? H.data.bills : null;
  const billBtn = $('#h-metric button[data-m="bill"]');
  if (perBill && !bills) { billBtn.disabled = true; billBtn.title = "Costs are settled per bill: see the Bill, Year or Lifetime view"; if (H.metric === "bill") H.metric = "energy"; }
  $$("#h-metric button").forEach((b) => b.classList.toggle("on", b.dataset.m === H.metric));
  const M = METRICS[H.metric];
  const unitName = { day: "Daily", month: "Monthly", year: "Yearly" }[main.group];
  $("#h-main-title").innerHTML = `${unitName} ${M.label.toLowerCase()} <span class="muted small">${M.money ? esc(cur) : M.unit}</span>`;
  let slots = slotsFor(main, main.group, H.r);
  if (bills && H.metric === "bill") {
    $("#h-main-title").innerHTML = `Net bill per bill <span class="muted small">${esc(cur)} · by start date</span>`;
    slots = bills.buckets.map((b) => ({ key: b.key, bill: true, row: b, partial: b.partial, label: dayLabel(b.key, { month: "short", day: "numeric" }),
      title: `${dayLabel(b.key, { month: "short", day: "numeric", year: "numeric" })} – ${dayLabel(b.closes, { month: "short", day: "numeric", year: "numeric" })}` }));
  }
  if (M.series.length > 1) legend($("#h-legend"), M.series, hiddenBars, renderMain, "box");
  else $("#h-legend").innerHTML = "";
  barChart($("#h-chart"), slots, M.series, {
    hidden: M.series.length > 1 ? hiddenBars : null, scale: M.scale,
    yfmt: M.money ? (v) => fmtMoney(v, cur, Math.abs(v) < 10 ? 2 : 0) : M.yfmt,
    tip: (sl) => bucketTip(sl, cur, main.tariff_configured), onClick: drill,
  });
}

// ------------------------------------------------------------------ comparison (cumulative)
const hhmm = (secs) => { const m = Math.round(secs / 60); return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`; };
function cumulative(data, r, key) {
  if (H.period === "day") {
    let acc = 0;
    return data.rows.map((row) => { acc += row[key] || 0; return { t: row.t + 150 - data.start, v: acc }; });
  }
  const by = Object.fromEntries((data.buckets || []).map((b) => [b.key, b]));
  const out = [];
  let acc = 0, i = 0;
  for (let d = parseISO(r.start); iso(d) <= r.end; d = addDays(d, 1), i++) {
    const b = by[iso(d)];
    if (!b) { if (iso(d) > iso(new Date())) break; continue; }
    acc += b[key] || 0;
    out.push({ t: i + 1, v: acc, day: iso(d) });
  }
  return out;
}
function renderCompare() {
  const card = $("#h-cmp-card");
  const on = !!(H.compare && H.data.cmp && H.period !== "lifetime");
  card.classList.toggle("hidden", !on);
  if (!on) return;
  const { main } = H.data, cur = main.currency, isDay = H.period === "day";
  if ((isDay || !main.tariff_configured) && H.cumMetric === "savings") H.cumMetric = "solar_wh";
  $$("#h-cum button").forEach((b) => {
    b.classList.toggle("on", b.dataset.k === H.cumMetric);
    b.classList.toggle("hidden", b.dataset.k === "savings" && (isDay || !main.tariff_configured));
  });
  const meta = CUM[H.cumMetric];
  const curRows = cumulative(isDay ? H.data.series : H.data.days, H.r, H.cumMetric);
  const cmpRows = cumulative(isDay ? H.data.cmpSeries : H.data.cmp, H.cmpRange, H.cumMetric);
  const thisName = { day: "This day", week: "This week", month: "This month", bill: "This bill", year: "This year" }[H.period];
  const ser = [{ key: "cur", label: thisName, short: thisName.split(" ")[1], color: meta.color },
    { key: "cmp", label: compareName() + (cmpRows.length ? "" : " (no data)"), short: H.compare === "prev" && H.period !== "year" ? "previous" : "last yr", color: meta.color, dash: "6 4", opacity: 0.75 }];
  // merge onto one x axis
  const xs = new Map();
  for (const r of curRows) xs.set(r.t, { t: r.t, cur: r.v, day: r.day });
  for (const r of cmpRows) xs.set(r.t, { ...(xs.get(r.t) || { t: r.t }), cmp: r.v, cday: r.day });
  const rows = [...xs.values()].sort((a, b) => a.t - b.t);
  const fmtV = meta.money ? (v) => fmtMoney(v, cur) : (v) => fmtKWh(v);
  $("#h-cmp-title").innerHTML = `Cumulative ${meta.label.toLowerCase()}: ${esc(thisName.toLowerCase())} vs ${esc(compareName().toLowerCase())} <span class="muted small">${meta.money ? esc(cur) : "kWh"}</span>`;
  legend($("#h-cmp-legend"), ser, null);
  const len = isDay ? 86400 : Math.round((parseISO(H.r.end) - parseISO(H.r.start)) / 864e5) + 1;
  const xticks = [];
  if (isDay) for (let h = 0; h <= 24; h += 3) xticks.push(h * 3600);
  else { const st = len <= 7 ? 1 : len <= 31 ? 5 : 30; for (let i = 1; i <= len; i += st) xticks.push(i); }
  const xfmt = isDay ? (t) => `${String(Math.floor(t / 3600)).padStart(2, "0")}:00`
    : H.period === "week" ? (i) => ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][i - 1] || ""
      : (i) => (H.period === "year" ? `day ${i}` : String(i));
  lineChart($("#h-cmp-chart"), rows, ser, { t0: isDay ? 0 : 1, t1: isDay ? 86400 : len, zero: true, xticks, xfmt, endLabels: true,
    yfmt: meta.money ? (v) => fmtMoney(v, cur, 0) : (v) => `${+(v / 1000).toFixed(1)}`, tipfmt: fmtV,
    tipTitle: (r) => (isDay ? `by ${hhmm(r.t)}`
      : r.day ? `through ${dayLabel(r.day, { weekday: "short", month: "short", day: "numeric" })}` : `day ${r.t}`),
    tipExtra: (r) => (isNum(r.cur) && isNum(r.cmp) && r.cmp ? `<div class="tr muted"><span>difference</span><b>${r.cur >= r.cmp ? "+" : "−"}${fmtV(Math.abs(r.cur - r.cmp))} (${r.cur >= r.cmp ? "+" : "−"}${Math.abs((100 * (r.cur - r.cmp)) / r.cmp).toFixed(0)}%)</b></div>` : "") });
}

// ------------------------------------------------------------------ cost & performance cards
function renderCost(t, cur, tariff, main) {
  const el = $("#h-cost");
  if (!tariff) {
    el.innerHTML = `<p class="muted">Enter what your utility charges (flat or time-of-use) and how it credits exports
      (net metering or net billing) to see the bill and savings for every day, month and year.</p>
      <button class="btn ghost" data-goto="tariff">Set up electricity rates</button>`;
    return;
  }
  const saved = `<dt class="sum">Saved by solar${state.snap?.batteries?.length ? " + battery" : ""}</dt><dd class="sum">${fmtMoney(t.savings, cur)}</dd>`;
  $("#h-cost-card").classList.toggle("wide", !!H.data.bill);
  if (H.data.bill) {
    const b = H.data.bill;
    el.innerHTML = billTable(b) + billNotes(b) + coverageNote(b) + `<dl class="kv cost-kv"><dt>Without solar or battery<span>total used at your import rates</span></dt><dd>${fmtMoney(t.baseline_cost, cur)}</dd>${saved}</dl>` +
      (main.bill_dates ? "" : `<p class="small">This is a calendar month. <a href="#settings" class="h-link" data-goto="billing">Enter your bill dates</a> to see your real bills.</p>`);
    return;
  }
  if (!isNum(t.bill)) { // only part of a bill: energy and import cost, no net figure
    el.innerHTML = `<dl class="kv cost-kv"><dt>Without solar or battery<span>total used at your import rates</span></dt><dd>${fmtMoney(t.baseline_cost, cur)}</dd>
      <dt>Import cost<span>${fmtKWh(t.import_wh)}, before any export is counted</span></dt><dd>${fmtMoney(t.import_cost, cur)}</dd></dl>
      <div class="tbl-scroll"><table class="tbl tou"><thead><tr><th>Time of use</th><th>Rate</th><th>Imported</th><th>Import cost</th><th>Exported</th></tr></thead><tbody>${
        t.tou.map((p) => `<tr><td>${esc(p.name)}</td><td>${fmtRate(p.rate ?? p.export_rate, cur)}</td><td>${fmtKWh(p.import_wh)}</td><td>${fmtMoney(p.import_cost, cur)}</td><td>${fmtKWh(p.export_wh || 0)}</td></tr>`).join("")}</tbody></table></div>
      <p class="muted small">Export is netted and banked once per bill, not per ${NOUN[H.period] || "period"}. <a href="#history" class="h-link" data-bill-view>Open the bill</a> for what you pay.</p>`;
    return;
  }
  const match = main.export_mode === "net_metering" && main.tou_match;
  const mode = { net_metering: (match ? "Net metering, 1:1 kWh per rate period (export only cancels import in the same period)" : "Net metering (exports credited at retail)") + (main.netting === "bank" ? `, excess kWh banked for later ${main.bill_dates ? "bills" : "months"}` : ""), net_billing: "Net billing (exports at the export rate)", none: "No credit for exports" }[main.export_mode];
  const lines = [
    ["Without solar or battery", fmtMoney(t.baseline_cost, cur), "total used at your import rates"],
    ["Grid import", fmtMoney(t.import_cost, cur), fmtKWh(t.import_wh)],
    ["Export credit", fmtMoney(-t.export_credit, cur), fmtKWh(t.export_wh)],
  ];
  const bank = main.export_mode === "net_metering" && main.netting === "bank";
  if (t.surplus_adjustment) lines.push(bank
    ? ["Banked kWh", fmtMoney(t.surplus_adjustment, cur), `export credit moved to the bank${match ? " of its own rate period" : ""}, less banked kWh used`]
    : match
    ? ["Unmatched export", fmtMoney(t.surplus_adjustment, cur), `export beyond the same period's import (${main.netting})`]
    : ["Net surplus true-up", fmtMoney(t.surplus_adjustment, cur), `excess export at the surplus rate (${main.netting})`]);
  if (bank && t.bank_wh) {
    const b = Object.entries(t.bank_wh);
    lines.push(["kWh bank now", b.length ? fmtKWh(b.reduce((s, [, v]) => s + v, 0)) : "empty",
      b.length && match ? b.map(([k, v]) => `${k} ${fmtKWh(v)}`).join(" · ") : "carried into the next billing month"]);
  }
  if (t.fixed_cost) lines.push(["Fixed charges", fmtMoney(t.fixed_cost, cur), `${t.fixed_days} day${t.fixed_days > 1 ? "s" : ""}`]);
  el.innerHTML = `<dl class="kv cost-kv">${lines.map(([k, v, n]) => `<dt>${k}<span>${esc(n)}</span></dt><dd>${v}</dd>`).join("")}
      <dt class="sum">Net bill</dt><dd class="sum">${fmtMoney(t.bill, cur)}</dd>
      <dt class="sum">Saved by solar${state.snap?.batteries?.length ? " + battery" : ""}</dt><dd class="sum">${fmtMoney(t.savings, cur)}</dd></dl>
    ${t.tou && t.tou.length > 1 ? `<table class="tbl tou"><thead><tr><th>Rate period</th><th>Rate</th><th>Import</th><th>Cost</th><th>Export</th><th>Credit</th>${match ? "<th>Netted credit</th>" : ""}${match && bank ? "<th>Bank</th>" : ""}</tr></thead><tbody>${
      t.tou.map((p) => `<tr><td>${esc(p.name)}</td><td>${isNum(p.rate) ? fmtRate(p.rate, cur) : isNum(p.export_rate) ? fmtRate(p.export_rate, cur) : "—"}</td>
        <td>${fmtKWh(p.import_wh)}</td><td>${fmtMoney(p.import_cost, cur)}</td><td>${p.export_wh ? fmtKWh(p.export_wh) : "—"}</td>
        <td>${p.export_credit ? fmtMoney(p.export_credit, cur) : "—"}</td>${match ? `<td>${p.export_credit ? fmtMoney(p.export_credit - (p.true_up || 0), cur) : p.true_up ? fmtMoney(-p.true_up, cur) : "—"}</td>` : ""}${match && bank ? `<td>${p.bank_wh ? fmtKWh(p.bank_wh) : "—"}</td>` : ""}</tr>`).join("")}</tbody></table>` : ""}
    <p class="muted small">${esc(mode)}.${H.period === "day" || H.period === "week" ? ` ${bank ? "Banking" : match ? "Per-period netting" : "Net-surplus true-up"} is applied per billing period in the month and year views.` : ""}
      Savings = cost without solar − (import − export credit); fixed charges are the same either way.</p>`;
}
function renderPerf(t, main) {
  const rows = [
    ["Specific yield", main.kwp ? fmt(t.specific_yield, "kWh/kWp", 2) + (t.days > 1 ? ` · ${fmt(t.specific_yield / t.days, "", 2)}/day` : "") : "set system size"],
    ["Capacity factor", main.kwp ? fmtPct(t.capacity_factor_pct, 1) : "set system size"],
    ["Peak solar", fmtW(t.pv_peak_w) + (main.kwp && isNum(t.pv_peak_w) ? ` · ${fmt(t.pv_peak_w / 10 / main.kwp, "% of kWp", 0)}` : "")],
    ["Peak grid import", fmtW(t.import_peak_w)],
    ["Inverter efficiency", fmtPct(t.inverter_efficiency_pct, 1)],
    ...(t.days > 1 ? [["Best day", `${fmtKWh(t.best_day.solar_wh)} · ${dayLabel(t.best_day.day, { month: "short", day: "numeric" })}`]] : []),
    ...(isNum(t.soe_min) ? [["Battery range", `${fmt(t.soe_min, "%", 0)} – ${fmt(t.soe_max, "%", 0)}`],
      ["Battery in / out", `${fmtKWh(t.charge_wh)} / ${fmtKWh(t.discharge_wh)}`]] : []),
    ...(isNum(t.temp_max) ? [["Max inverter temp", fmt(t.temp_max, "°C", 0)]] : []),
    ["Data coverage", `${fmtPct(t.coverage_pct)}${t.filled_pct > 0.5 ? ` · ${fmtPct(t.filled_pct)} filled from counters` : ""}`],
    ["From meter counters", fmtPct(t.metered_pct)],
  ];
  $("#h-perf").innerHTML = `<dl class="kv">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>` +
    (!main.kwp ? `<p class="muted small"><a href="#settings" class="h-link" data-goto="tariff">Enter the system size (kWp)</a> to compare yield across seasons and with other systems.</p>` : "");
}

// ------------------------------------------------------------------ calendar heatmap (year view)
function renderHeat() {
  const card = $("#h-heat-card");
  card.classList.toggle("hidden", H.period !== "year");
  if (H.period !== "year") return;
  const kwp = H.data.main.kwp;
  const vals = {};
  for (const b of H.data.days.buckets) vals[b.key] = b.solar_wh / 1000;
  const f = (v) => `${v.toFixed(v < 10 ? 1 : 0)}`;
  heatmap($("#h-heat"), vals, {
    year: H.anchor.getFullYear(), color: "--solar", fmt: f, scaleEl: $("#h-heat-scale"),
    tip: (k, v) => `<div class="tt">${dayLabel(k, { weekday: "short", month: "short", day: "numeric" })}</div>` +
      (isNum(v) ? tipRow("Solar", `${v.toFixed(1)} kWh`) + (kwp ? tipRow("Yield", `${(v / kwp).toFixed(2)} kWh/kWp`) : "") : `<div class="tr muted"><span>no data</span></div>`),
    onClick: (k) => drill({ key: k }),
  });
}

// ------------------------------------------------------------------ electrical detail
function renderDetail() {
  const card = $("#h-detail-card"), s = H.data.series;
  const avail = s ? DETAIL.filter((d) => s.rows.some((r) => isNum(d.get ? d.get(r) : r[d.key]))) : [];
  card.classList.toggle("hidden", !avail.length);
  if (!avail.length) return;
  if (!avail.some((d) => d.key === H.detail)) H.detail = avail[0].key;
  $("#h-detail-pick").innerHTML = avail.map((d) => `<option value="${d.key}" ${d.key === H.detail ? "selected" : ""}>${esc(d.label)}</option>`).join("");
  const d = DETAIL.find((x) => x.key === H.detail);
  $("#h-detail-title").innerHTML = `${esc(d.label)} <span class="muted small">${H.period === "day" ? "5-minute average" : "average"}${d.band ? ", band = min–max" : ""}${d.unit ? " · " + esc(d.unit) : ""}</span>`;
  const isDay = H.period === "day";
  const xticks = isDay ? [...Array(9)].map((_, i) => s.start + i * 3 * 3600) : undefined;
  const xfmt = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  lineChart($("#h-detail"), s.rows, [{ key: d.key, label: d.label, color: "--accent", get: d.get, band: d.band }], {
    t0: s.start, t1: s.end, gap: isDay ? 901 : (s.end - s.start) / 700 * 3 + 901, xticks, xfmt: isDay ? xfmt : undefined,
    yfmt: (v) => `${+v.toFixed(d.d > 1 ? 2 : d.d)}`, tipfmt: (v) => fmt(v, d.unit, d.d),
    empty: "Not reported by this inverter" });
}

// ------------------------------------------------------------------ table
function renderTable() {
  const { main, series } = H.data, cur = main.currency, tariff = main.tariff_configured;
  const btn = $("#h-table-btn");
  btn.textContent = H.table ? "Hide table" : "Show table";
  $("#h-table").classList.toggle("hidden", !H.table);
  if (!H.table) return;
  let rows, first;
  if (H.period === "day") {  // hourly totals from the 5-minute rollups
    const hours = {};
    for (const r of series.rows) {
      const h = new Date((r.t - 150) * 1000).getHours(), o = (hours[h] ||= { key: `${String(h).padStart(2, "0")}:00`, n: 0 });
      for (const k of ["solar_wh", "home_wh", "import_wh", "export_wh", "charge_wh", "discharge_wh"]) o[k] = (o[k] || 0) + (r[k] || 0);
      o.pv_peak_w = Math.max(o.pv_peak_w || 0, r.pv_max || 0);
    }
    rows = Object.values(hours);
    first = "Hour";
  } else {
    rows = main.buckets.slice().reverse();
    first = { day: "Day", month: "Month", year: "Year" }[main.group];
  }
  const label = (k) => (k.length === 10 ? dayLabel(k, { weekday: "short", month: "short", day: "numeric" }) : k.length === 7 ? monthLabel(k, { month: "long", year: "numeric" }) : k);
  $("#h-table").innerHTML = `<table class="tbl"><thead><tr><th>${first}</th><th>Produced</th><th>Total used</th><th>Imported</th><th>Exported</th>
    <th>Batt in</th><th>Batt out</th>${H.period !== "day" ? "<th>Self-suff.</th>" : ""}${tariff && H.period !== "day" ? "<th>Savings</th><th>Net bill</th>" : ""}<th>Peak PV</th></tr></thead><tbody>` +
    rows.map((d) => `<tr><td>${esc(label(d.key))}${d.partial ? ' <span class="muted">(so far)</span>' : ""}</td>
      <td>${fmtKWh(d.solar_wh, 2)}</td><td>${fmtKWh(d.home_wh, 2)}</td><td>${fmtKWh(d.import_wh, 2)}</td><td>${fmtKWh(d.export_wh, 2)}</td>
      <td>${fmtKWh(d.charge_wh, 2)}</td><td>${fmtKWh(d.discharge_wh, 2)}</td>
      ${H.period !== "day" ? `<td>${fmtPct(d.self_sufficiency_pct)}</td>` : ""}
      ${tariff && H.period !== "day" ? `<td>${fmtMoney(d.savings, cur)}</td><td>${fmtMoney(d.bill, cur)}</td>` : ""}
      <td>${fmtW(d.pv_peak_w)}</td></tr>`).join("") + "</tbody></table>";
}

// ------------------------------------------------------------------ controls
$$("#h-period button").forEach((b) => (b.onclick = () => {
  H.period = b.dataset.p; localStorage.setItem("hPeriod", H.period); loadHistoryTab();
}));
$("#h-prev").onclick = () => { H.anchor = shift(H.period, H.anchor, -1); loadHistoryTab(); };
$("#h-next").onclick = () => { H.anchor = shift(H.period, H.anchor, 1); loadHistoryTab(); };
$("#h-today").onclick = () => { H.anchor = new Date(); H.anchor.setHours(12, 0, 0, 0); loadHistoryTab(); };
$("#h-label").onclick = () => { const i = $("#h-date"); i.showPicker ? i.showPicker() : i.focus(); };
$("#h-date").onchange = (e) => { if (e.target.value) { H.anchor = parseISO(e.target.value); loadHistoryTab(); } };
$("#h-compare").onchange = (e) => { H.compare = e.target.value; localStorage.setItem("hCompare", H.compare); loadHistoryTab(); };
$$("#h-metric button").forEach((b) => (b.onclick = () => { H.metric = b.dataset.m; localStorage.setItem("hMetric", H.metric); renderMain(); }));
$$("#h-cum button").forEach((b) => (b.onclick = () => { H.cumMetric = b.dataset.k; localStorage.setItem("hCum", H.cumMetric); renderCompare(); }));
$("#h-detail-pick").onchange = (e) => { H.detail = e.target.value; localStorage.setItem("hDetail", H.detail); renderDetail(); };
$("#h-table-btn").onclick = () => { H.table = !H.table; renderTable(); };
$("#h-res").onchange = (e) => { e.target.dataset.touched = "1"; };
$("#h-export").onclick = () => {
  const r = range(H.period, H.anchor), res = $("#h-res").value;
  location.href = `/api/export.csv?start=${r.start}&end=${r.end}&res=${res}`;
};
document.addEventListener("click", (e) => {
  if (!e.target.closest("[data-bill-view]")) return;
  e.preventDefault();
  H.anchor = new Date(Math.min(parseISO(H.r.end), new Date().setHours(12, 0, 0, 0)));
  H.period = "bill"; localStorage.setItem("hPeriod", "bill"); loadHistoryTab();
});
document.addEventListener("keydown", (e) => {
  if (!$("#page-history").classList.contains("active") || e.target.closest("input, select, textarea")) return;
  if (e.key === "ArrowLeft" && !$("#h-prev").disabled) $("#h-prev").click();
  if (e.key === "ArrowRight" && !$("#h-next").disabled) $("#h-next").click();
});
// ------------------------------------------------------------------ bill check
function initBill() {
  const y = new Date(); y.setDate(y.getDate() - 1);
  const m = new Date(y); m.setMonth(m.getMonth() - 1); m.setDate(m.getDate() + 1);
  $("#h-bill-start").value = localStorage.getItem("hBillStart") || iso(m);
  $("#h-bill-end").value = localStorage.getItem("hBillEnd") || iso(y);
}
async function loadBill() {
  const start = $("#h-bill-start").value, end = $("#h-bill-end").value, el = $("#h-bill");
  if (!start || !end) return;
  if (start > end) { el.innerHTML = `<p class="bad">“From” is after “To”.</p>`; return; }
  localStorage.setItem("hBillStart", start); localStorage.setItem("hBillEnd", end);
  el.innerHTML = `<p class="muted">Calculating…</p>`;
  let b;
  try { b = await getJSON(`/api/bill?start=${start}&end=${end}`); } catch (e) { el.innerHTML = `<p class="bad">${esc(e.message)}</p>`; return; }
  const cur = b.currency;
  if (!b.tariff_configured) {
    el.innerHTML = `<p class="muted">Set up your electricity rates first.</p><button class="btn ghost" data-goto="tariff">Set up electricity rates</button>`;
    return;
  }
  if (!b.rows.length) { el.innerHTML = `<p class="muted">No data was logged between these dates.</p>`; return; }
  el.innerHTML = billTable(b) + billNotes(b) + coverageNote(b) +
    `<p class="muted small">${b.days} day${b.days > 1 ? "s" : ""}, treated as one bill.</p>`;
}
initBill();
$("#h-bill-form").onsubmit = (e) => { e.preventDefault(); loadBill(); };
$("#h-bill-go").onclick = () => {
  $("#h-bill-card").scrollIntoView({ behavior: "smooth", block: "start" });
  $("#h-bill-start").focus({ preventScroll: true });
};

addEventListener("resize", () => { clearTimeout(window._rzh); window._rzh = setTimeout(renderHistory, 150); });
export const redrawHistory = renderHistory;
