// The time-of-use table of one bill, shared by Overview, the Bill view and the bill check.
import { esc, fmtMoney, fmtPct, isNum } from "./util.js";

export const kwh = (v) => (isNum(v) ? `${v.toLocaleString([], { minimumFractionDigits: 1, maximumFractionDigits: 1 })} kWh` : "—");
const some = (v) => (v > 0.0499 ? kwh(v) : "—");

export const bankText = (bank) => {
  const e = Object.entries(bank || {});
  return e.length ? e.map(([k, v]) => `${esc(k)} ${kwh(v)}`).join(" · ") : "empty";
};

/** b: a bill from /api/bill or a bucket of /api/bills. cfg: {currency, per_period, bank}. */
export function billTable(b, cfg = b) {
  const cur = cfg.currency, used = cfg.bank && b.rows.some((r) => r.bank_used_kwh > 0);
  const head = cfg.per_period
    ? ["Imported", "Exported", ...(used ? ["From bank"] : []), "Billed", cfg.bank ? "Banked" : "Unused export", "Rate", "Cost"]
    : ["Imported", "Exported", "Net", "Rate", "Cost"];
  const cells = (r) => (cfg.per_period
    ? [kwh(r.import_kwh), kwh(r.export_kwh), ...(used ? [some(r.bank_used_kwh)] : []), kwh(r.billed_kwh), some(r.banked_kwh)]
    : [kwh(r.import_kwh), kwh(r.export_kwh), kwh(r.net_kwh)]).concat(`${esc(cur)}${(+r.rate).toFixed(5)}`, fmtMoney(r.cost, cur));
  const sum = (k) => kwh(b.rows.reduce((s, r) => s + (r[k] || 0), 0));
  const totals = cfg.per_period
    ? [sum("import_kwh"), sum("export_kwh"), ...(used ? [sum("bank_used_kwh")] : []), sum("billed_kwh"), sum("banked_kwh"), ""]
    : [sum("import_kwh"), sum("export_kwh"), sum("net_kwh"), ""];
  const total = isNum(b.total_cost) ? b.total_cost : b.bill;
  return `<div class="tbl-scroll"><table class="tbl bill"><thead><tr><th>Time of use</th>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>
    ${b.rows.map((r) => `<tr><td>${esc(r.name)}</td>${cells(r).map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}
    ${b.fixed_cost ? `<tr class="fixed"><td>Service charge</td>${"<td></td>".repeat(head.length - 1)}<td>${fmtMoney(b.fixed_cost, cur)}</td></tr>` : ""}
    <tr class="sum"><td>Total</td>${totals.map((c) => `<td>${c}</td>`).join("")}<td>${fmtMoney(total, cur)}</td></tr></tbody></table></div>`;
}

/** Notes under the table: how it is netted, the bank, and anything that makes the figures too low. */
export function billNotes(b, cfg = b) {
  return `<p class="muted small">${cfg.per_period
    ? `Billed = imported − exported${cfg.bank ? " − from bank" : ""}, within the same time of use. ${cfg.bank ? "Extra export is banked for that time of use only." : ""}`
    : "Cost = import cost − export credit for each period."}
    ${cfg.bank ? `<br><b>Bank before:</b> ${bankText(b.bank_in_kwh)}. <b>Bank after:</b> ${bankText(b.bank_out_kwh)}.` : ""}
    <br>Taxes and city fees are not included. If a rate changed during the bill, its average is shown.</p>`;
}

export const coverageNote = (b) => (b.coverage_pct < 99 && b.days_with_data < b.days
  ? `<p class="bad small">Only ${b.days_with_data} of ${b.days} days have readings (${fmtPct(b.coverage_pct)} of the time), so these totals are lower than the real bill.</p>` : "");
