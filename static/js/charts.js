// SVG charts: line (with optional min/max band), grouped bars (negatives allowed), calendar heatmap.
// One y-axis per chart, hairline grid, 2px lines, 4px rounded bar ends, crosshair / per-mark tooltips.
import { $, $$, cssVar, esc, fmtDay, fmtDayTime, fmtTime, isNum } from "./util.js";

export function niceTicks(lo, hi, n = 5) {
  if (lo === hi) { hi = lo + 1; }
  const span = hi - lo, step0 = span / n, mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || 10 * mag;
  const t = [];
  for (let v = Math.floor(lo / step) * step; v <= hi + step * 0.001; v += step) t.push(+v.toFixed(10));
  if (t[t.length - 1] < hi) t.push(+(t[t.length - 1] + step).toFixed(10));
  return t;
}

// ------------------------------------------------------------------ tooltip
export function showTip(ev, html) {
  const tip = $("#tip");
  tip.innerHTML = html;
  tip.classList.remove("hidden");
  const tw = tip.offsetWidth, th = tip.offsetHeight;
  tip.style.left = (ev.clientX + 16 + tw > innerWidth ? ev.clientX - tw - 16 : ev.clientX + 16) + "px";
  tip.style.top = Math.max(8, Math.min(ev.clientY - 20, innerHeight - th - 8)) + "px";
}
export const hideTip = () => $("#tip").classList.add("hidden");
export const tipRow = (label, value, color) =>
  `<div class="tr"><span>${color ? `<i class="sw" style="background:${color}"></i> ` : ""}${label}</span><b>${value}</b></div>`;

// ------------------------------------------------------------------ legend (click to show/hide)
export function legend(el, series, hidden, onToggle, kind = "line") {
  el.innerHTML = series.map((s) => `<span data-k="${s.key}" class="${hidden?.has(s.key) ? "off" : ""}" ${hidden ? 'title="click to show/hide" role="button" tabindex="0"' : ""}>${
    kind === "box" ? `<svg width="12" height="12"><rect width="12" height="12" rx="3" fill="${cssVar(s.color)}"/></svg>`
      : `<svg width="22" height="8"><line x1="1" x2="21" y1="4" y2="4" stroke="${cssVar(s.color)}" stroke-width="2.5" stroke-dasharray="${s.dash || ""}" stroke-linecap="round"/></svg>`}${esc(s.label)}</span>`).join("");
  if (!hidden) return;
  $$("span", el).forEach((sp) => {
    const toggle = () => { const k = sp.dataset.k; hidden.has(k) ? hidden.delete(k) : hidden.add(k); hidden.save?.(); onToggle(); };
    sp.onclick = toggle;
    sp.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } };
  });
}

const XSTEPS = [60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 345600, 604800, 1209600, 2592000];

// ------------------------------------------------------------------ line chart
// series: [{key, label, color (css var), dash, get?(row), band?: [minKey, maxKey]}]
// opt: t0, t1, zero, min, max, ticks, yfmt, tipfmt, endLabels, gap, xticks, xfmt, tipTitle(row), empty
export function lineChart(el, rows, series, opt = {}) {
  const W = el.clientWidth, H = el.clientHeight;
  if (!W) return;
  const val = (s, r) => (s.get ? s.get(r) : r[s.key]);
  const vis = series.filter((s) => !opt.hidden?.has(s.key) && rows.some((r) => isNum(val(s, r))));
  if (!rows.length || !vis.length) { el.innerHTML = `<div class="empty">${esc(opt.empty || "No data for this period")}</div>`; return; }
  const m = { l: 56, r: opt.endLabels ? 100 : 14, t: 10, b: 24 };
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  const t0 = opt.t0 ?? rows[0].t, t1 = opt.t1 ?? rows[rows.length - 1].t;
  let lo = opt.min ?? Infinity, hi = opt.max ?? -Infinity;
  if (opt.min === undefined || opt.max === undefined)
    for (const r of rows) for (const s of vis) {
      for (const v of [val(s, r), s.band && r[s.band[0]], s.band && r[s.band[1]]])
        if (isNum(v)) { if (opt.min === undefined) lo = Math.min(lo, v); if (opt.max === undefined) hi = Math.max(hi, v); }
    }
  if (opt.zero) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
  if (!isFinite(lo) || !isFinite(hi)) { lo = 0; hi = 1; }
  const ticks = opt.ticks || niceTicks(lo, hi);
  lo = ticks[0]; hi = ticks[ticks.length - 1];
  const X = (t) => m.l + ((t - t0) / (t1 - t0 || 1)) * iw;
  const Y = (v) => m.t + ih - ((v - lo) / (hi - lo || 1)) * ih;
  const yfmt = opt.yfmt || ((v) => (Math.abs(hi) >= 2000 || Math.abs(lo) >= 2000 ? `${+(v / 1000).toFixed(1)}k` : `${+v.toFixed(2)}`));
  let s = `<svg viewBox="0 0 ${W} ${H}" role="img">`;
  for (const v of ticks) s += `<line class="${v === 0 && lo < 0 ? "zero" : "gridline"}" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/>
    <text class="axis" x="${m.l - 8}" y="${Y(v) + 4}" text-anchor="end">${yfmt(v)}</text>`;
  // x ticks: explicit, or aligned to local hours/midnights
  const span = t1 - t0, multiDay = span > 1.5 * 86400;
  if (opt.xticks) {
    for (const t of opt.xticks) s += `<text class="axis" x="${X(t)}" y="${H - 6}" text-anchor="middle">${opt.xfmt(t)}</text>`;
  } else {
    const xstep = XSTEPS.find((st) => span / st <= Math.max(3, Math.floor(iw / 80))) || 2592000;
    const tzo = new Date().getTimezoneOffset() * 60;
    for (let t = Math.ceil((t0 - tzo) / xstep) * xstep + tzo; t <= t1; t += xstep)
      s += `<text class="axis" x="${X(t)}" y="${H - 6}" text-anchor="middle">${xstep >= 86400 ? fmtDay(t) : multiDay ? fmtDayTime(t) : fmtTime(t)}</text>`;
  }
  const gap = opt.gap ?? Infinity; // break lines across data gaps
  const ends = [];
  for (const se of vis) {
    const col = cssVar(se.color);
    if (se.band) { // min/max envelope behind the average line
      const pts = rows.filter((r) => isNum(r[se.band[0]]) && isNum(r[se.band[1]]));
      let d = "", seg = [];
      const flush = () => {
        if (seg.length > 1) d += "M" + seg.map((r) => `${X(r.t).toFixed(1)},${Y(r[se.band[1]]).toFixed(1)}`).join("L") +
          "L" + seg.slice().reverse().map((r) => `${X(r.t).toFixed(1)},${Y(r[se.band[0]]).toFixed(1)}`).join("L") + "Z";
        seg = [];
      };
      for (const r of pts) { if (seg.length && r.t - seg[seg.length - 1].t >= gap) flush(); seg.push(r); }
      flush();
      s += `<path class="band" d="${d}" fill="${col}"/>`;
    }
    let d = "", prev = null, last = null;
    for (const r of rows) {
      const v = val(se, r);
      if (!isNum(v)) { prev = null; continue; }
      d += `${prev && r.t - prev.t < gap ? "L" : "M"}${X(r.t).toFixed(1)},${Y(v).toFixed(1)}`;
      prev = r; last = r;
    }
    s += `<path class="series" d="${d}" stroke="${col}" stroke-dasharray="${se.dash || ""}" ${se.opacity ? `opacity="${se.opacity}"` : ""}/>`;
    if (last && opt.endLabels) ends.push({ y: Y(val(se, last)), x: X(last.t), label: se.short || se.label.split(" ")[0], v: val(se, last) });
  }
  ends.sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 13) ends[i].y = ends[i - 1].y + 13;
  for (const e of ends) s += `<text class="endlbl" x="${e.x + 6}" y="${e.y + 4}">${esc(e.label)} ${opt.tipfmt(e.v)}</text>`;
  s += `<g class="hover"></g><rect x="${m.l}" y="${m.t}" width="${Math.max(iw, 0)}" height="${Math.max(ih, 0)}" fill="transparent" class="hit"/></svg>`;
  el.innerHTML = s;

  const hit = $(".hit", el), hg = $(".hover", el);
  hit.onmousemove = (ev) => {
    const box = el.getBoundingClientRect(), mx = ev.clientX - box.left;
    const tt = t0 + ((mx - m.l) / iw) * (t1 - t0);
    let best = rows[0];
    for (const r of rows) if (Math.abs(r.t - tt) < Math.abs(best.t - tt)) best = r;
    const x = X(best.t);
    hg.innerHTML = `<line class="xhair" x1="${x}" x2="${x}" y1="${m.t}" y2="${m.t + ih}"/>` +
      vis.filter((se) => isNum(val(se, best))).map((se) =>
        `<circle class="hoverdot" cx="${x}" cy="${Y(val(se, best))}" r="4.5" fill="${cssVar(se.color)}"/>`).join("");
    const title = opt.tipTitle ? opt.tipTitle(best) : (multiDay ? fmtDayTime(best.t) : fmtTime(best.t));
    showTip(ev, `<div class="tt">${title}</div>` + vis.map((se) => tipRow(esc(se.label), opt.tipfmt(val(se, best)) +
      (se.band && isNum(best[se.band[0]]) ? ` <span class="muted">(${opt.tipfmt(best[se.band[0]])} – ${opt.tipfmt(best[se.band[1]])})</span>` : ""),
    cssVar(se.color))).join("") + (opt.tipExtra ? opt.tipExtra(best) : ""));
  };
  hit.onmouseleave = () => { hg.innerHTML = ""; hideTip(); };
}

// ------------------------------------------------------------------ grouped bar chart
// slots: [{key, label, row|null, partial}] - one per calendar unit, so missing data shows as a gap
// series: [{key, label, color, get?(row)}]; opt: scale, yfmt, tip(slot) -> html, onClick(slot)
export function barChart(el, slots, series, opt = {}) {
  const W = el.clientWidth, H = el.clientHeight;
  if (!W) return;
  const vis = series.filter((s) => !opt.hidden?.has(s.key));
  const val = (s, r) => { const v = s.get ? s.get(r) : r[s.key]; return isNum(v) ? v / (opt.scale || 1) : null; };
  if (!slots.some((sl) => sl.row) || !vis.length) {
    el.innerHTML = `<div class="empty">${slots.some((sl) => sl.row) ? "All series hidden" : esc(opt.empty || "No data for this period")}</div>`; return;
  }
  const m = { l: 56, r: 14, t: 10, b: 24 }, iw = W - m.l - m.r, ih = H - m.t - m.b;
  let lo = 0, hi = 0;
  for (const { row } of slots) if (row) {
    if (opt.stacked) hi = Math.max(hi, vis.reduce((t, s) => t + Math.max(0, val(s, row) || 0), 0)); // stacks hold positive values only
    else for (const s of vis) { const v = val(s, row); if (v !== null) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }
  }
  if (hi === lo) hi = lo + 1;
  const ticks = niceTicks(lo, hi);
  const tlo = ticks[0], thi = ticks[ticks.length - 1];
  const Y = (v) => m.t + ih - ((v - tlo) / (thi - tlo)) * ih;
  const yfmt = opt.yfmt || ((v) => `${+v.toFixed(2)}`);
  const slotW = iw / slots.length, gapW = vis.length > 1 && !opt.stacked ? 2 : 0;
  const groupW = Math.max(slotW * 0.74, vis.length);
  const barW = Math.max(1, opt.stacked ? Math.min(groupW, 28) : (groupW - gapW * (vis.length - 1)) / vis.length);
  let s = `<svg viewBox="0 0 ${W} ${H}" role="img">`;
  for (const v of ticks) s += `<line class="${v === 0 ? "zero" : "gridline"}" x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}"/>
    <text class="axis" x="${m.l - 8}" y="${Y(v) + 4}" text-anchor="end">${yfmt(v)}</text>`;
  const every = Math.ceil(slots.length / Math.max(2, Math.floor(iw / 52)));
  slots.forEach((sl, i) => {
    const cx = m.l + slotW * (i + 0.5);
    if ((slots.length - 1 - i) % every === 0 || slots.length <= 14)
      s += `<text class="axis" x="${cx}" y="${H - 6}" text-anchor="middle">${esc(sl.label)}</text>`;
    if (!sl.row) return;
    if (opt.stacked) {
      const parts = vis.map((se) => [se, val(se, sl.row) || 0]).filter(([, v]) => v > 0);
      let base = 0;
      parts.forEach(([se, v], j) => {
        const top = j === parts.length - 1, x = cx - barW / 2, y0 = Y(base) - (j ? 2 : 0), y1 = Math.min(y0 - 0.5, Y(base + v));
        const r = top ? Math.min(4, barW / 2, y0 - y1) : 0;  // only the end of the stack is rounded; 2px between segments
        base += v;
        s += `<path class="bar${sl.partial ? " partial" : ""}" fill="${cssVar(se.color)}" d="M${x},${y0}V${y1 + r}Q${x},${y1} ${x + r},${y1}H${x + barW - r}Q${x + barW},${y1} ${x + barW},${y1 + r}V${y0}Z"/>`;
      });
      return;
    }
    vis.forEach((se, j) => {
      const v = val(se, sl.row);
      if (v === null) return;
      const x = cx - groupW / 2 + j * (barW + gapW), y0 = Y(0), y1 = Y(v), h = Math.abs(y0 - y1);
      if (h < 0.5) return;
      const r = Math.min(4, barW / 2, h);  // rounded data end, square at the baseline
      const d = v >= 0
        ? `M${x},${y0}V${y1 + r}Q${x},${y1} ${x + r},${y1}H${x + barW - r}Q${x + barW},${y1} ${x + barW},${y1 + r}V${y0}Z`
        : `M${x},${y0}V${y1 - r}Q${x},${y1} ${x + r},${y1}H${x + barW - r}Q${x + barW},${y1} ${x + barW},${y1 - r}V${y0}Z`;
      s += `<path class="bar${sl.partial ? " partial" : ""}" fill="${cssVar(se.color)}" d="${d}"/>`;
    });
  });
  s += `<g class="hover"></g>` + slots.map((sl, i) =>
    `<rect class="hitcol${opt.onClick && sl.row ? " clickable" : ""}" data-i="${i}" x="${m.l + slotW * i}" y="${m.t}" width="${slotW}" height="${ih}" fill="transparent"/>`).join("") + `</svg>`;
  el.innerHTML = s;
  const hg = $(".hover", el);
  $$(".hitcol", el).forEach((r) => {
    const sl = slots[+r.dataset.i];
    r.onmousemove = (ev) => {
      hg.innerHTML = `<rect class="colhl" x="${r.getAttribute("x")}" y="${m.t}" width="${slotW}" height="${ih}"/>`;
      showTip(ev, opt.tip ? opt.tip(sl) : `<div class="tt">${esc(sl.label)}</div>`);
    };
    r.onmouseleave = () => { hg.innerHTML = ""; hideTip(); };
    if (opt.onClick && sl.row) r.onclick = () => { hideTip(); opt.onClick(sl); };
  });
}

// ------------------------------------------------------------------ calendar heatmap (one year, Monday rows first)
// values: {"YYYY-MM-DD": number}; opt: year, color (css var), fmt(v), tip(iso, v) -> html, onClick(iso)
export function heatmap(el, values, opt) {
  const year = opt.year, first = new Date(year, 0, 1, 12), last = new Date(year, 11, 31, 12);
  const lead = (first.getDay() + 6) % 7; // Monday = 0
  const weeks = Math.ceil((lead + Math.round((last - first) / 864e5) + 1) / 7);
  const W = el.clientWidth;
  if (!W) return;
  const lbl = 30, gap = 2, cell = Math.max(6, Math.min(16, Math.floor((W - lbl) / weeks) - gap));
  const H = 7 * (cell + gap) + 22;
  const vals = Object.values(values).filter(isNum);
  const max = vals.length ? Math.max(...vals) : 0;
  const steps = [0.18, 0.36, 0.56, 0.78, 1]; // share of the hue mixed into the empty-cell surface
  const col = cssVar(opt.color), base = cssVar("--surface-2");
  const fill = (v) => {
    if (!isNum(v)) return base;
    const k = max > 0 ? Math.min(steps.length - 1, Math.floor((v / max) * steps.length * 0.9999)) : 0;
    return `color-mix(in srgb, ${col} ${Math.round(steps[k] * 100)}%, ${base})`;
  };
  let s = `<svg viewBox="0 0 ${lbl + weeks * (cell + gap)} ${H}" width="${lbl + weeks * (cell + gap)}" height="${H}" role="img">`;
  ["Mon", "", "Wed", "", "Fri", "", "Sun"].forEach((d, i) => { if (d) s += `<text class="axis" x="0" y="${18 + i * (cell + gap) + cell * 0.8}">${d}</text>`; });
  const today = new Date(); today.setHours(12, 0, 0, 0);
  for (let d = new Date(first), i = lead; d <= last; d.setDate(d.getDate() + 1), i++) {
    const w = Math.floor(i / 7), r = i % 7, k = `${year}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    const x = lbl + w * (cell + gap), y = 16 + r * (cell + gap);
    if (d.getDate() === 1) s += `<text class="axis" x="${x}" y="10">${d.toLocaleDateString([], { month: "short" })}</text>`;
    const future = d > today;
    s += `<rect class="hcell${future ? " future" : ""}" data-k="${k}" x="${x}" y="${y}" width="${cell}" height="${cell}" rx="2" fill="${future ? "transparent" : fill(values[k])}"/>`;
  }
  s += `</svg>`;
  el.innerHTML = s;
  $$(".hcell:not(.future)", el).forEach((c) => {
    c.onmousemove = (ev) => showTip(ev, opt.tip(c.dataset.k, values[c.dataset.k]));
    c.onmouseleave = hideTip;
    if (opt.onClick && isNum(values[c.dataset.k])) { c.classList.add("clickable"); c.onclick = () => { hideTip(); opt.onClick(c.dataset.k); }; }
  });
  // scale legend: the bin edges in data units
  if (opt.scaleEl) opt.scaleEl.innerHTML = max > 0 ? `<span>${opt.fmt(0)}</span>` + steps.map((p, i) =>
    `<i style="background:color-mix(in srgb, ${col} ${Math.round(p * 100)}%, ${base})" title="${opt.fmt((max * i) / steps.length)} – ${opt.fmt((max * (i + 1)) / steps.length)}"></i>`).join("") +
    `<span>${opt.fmt(max)}</span>` : "";
}
