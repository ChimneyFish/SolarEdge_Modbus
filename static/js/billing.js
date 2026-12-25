// Settings: when each utility bill starts, and the kWh bank printed on a bill.
import { $, $$, addDays, dayLabel, esc, getJSON, iso, parseISO, postJSON } from "./util.js";

let B = null; // {billing, bills, periods}
const long = (s) => dayLabel(s, { month: "short", day: "numeric", year: "numeric" });
const status = (msg, bad = false) => { const el = $("#bl-status"); el.textContent = msg; el.className = "small " + (bad ? "bad" : "muted"); };

export async function loadBilling() {
  if ($("#billing-card").contains(document.activeElement)) return; // don't clobber an edit in progress
  try { B = await getJSON("/api/billing"); } catch (e) { return status("Could not load bill dates: " + e.message, true); }
  $("#bl-start").value = B.billing.start || "";
  $("#bl-months").value = String(B.billing.start ? B.billing.months : 2);
  if (![...$("#bl-months").options].some((o) => o.selected)) $("#bl-months").add(new Option(`${B.billing.months} months`, B.billing.months, true, true));
  render();
}

function render() {
  const has = B.bills.length > 0, op = B.billing.opening;
  $("#bl-more").classList.toggle("hidden", !has);
  if (!has) return;
  $("#bl-list").innerHTML = `<table class="tbl"><thead><tr><th>Bill starts</th><th>Last day</th><th>Usual date</th></tr></thead><tbody>${
    B.bills.map((b, i) => `<tr><td><input type="date" data-i="${i}" value="${b.start}" aria-label="Start of bill ${i + 1}"></td>
      <td data-end="${i}"></td><td class="muted">${long(b.expected)}</td></tr>`).join("")}</tbody></table>`;
  $$("#bl-list input").forEach((inp) => (inp.onchange = () => {
    if (inp.value) B.bills[+inp.dataset.i].start = inp.value; else inp.value = B.bills[+inp.dataset.i].start;
    ends(); status("unsaved changes");
  }));
  ends();
  $("#bl-bank").classList.toggle("hidden", !(B.bank && B.tou_match));
  const at = op && B.bills.findIndex((b, i) => b.start <= op.date && (!B.bills[i + 1] || op.date < B.bills[i + 1].start));
  $("#bl-op-date").innerHTML = `<option value="">Not entered: calculate from history</option>` +
    B.bills.map((b, i) => `<option value="${i}" ${op && at === i ? "selected" : ""}>${long(b.start)}</option>`).join("");
  $("#bl-op-kwh").innerHTML = B.periods.map((p) => `<label>${esc(p)}<span class="num"><input type="number" min="0" step="0.1" data-p="${esc(p)}"
    value="${op?.kwh[p] ?? ""}" placeholder="0"><span>kWh</span></span></label>`).join("");
  showOpening();
}
function ends() {
  B.bills.forEach((b, i) => {
    const next = B.bills[i + 1];
    $(`[data-end="${i}"]`, $("#bl-list")).textContent = long(next ? iso(addDays(parseISO(next.start), -1)) : b.end);
  });
}
const showOpening = () => $("#bl-op-kwh").classList.toggle("hidden", $("#bl-op-date").value === "");

async function preview() {
  const start = $("#bl-start").value;
  if (!start) return;
  try {
    const d = await getJSON(`/api/billing?start=${start}&months=${$("#bl-months").value}`);
    B = { ...d, billing: { ...d.billing, opening: B?.billing.opening || null } };
    render(); status("unsaved changes");
  } catch (e) { status(e.message, true); }
}

$("#bl-start").onchange = preview;
$("#bl-months").onchange = preview;
$("#bl-op-date").onchange = () => { showOpening(); status("unsaved changes"); };
$("#bl-save").onclick = async () => {
  const start = $("#bl-start").value;
  let body = {};
  if (start && B) {
    const shown = new Set(B.bills.map((b) => b.expected)), first = B.bills[0]?.expected || start, last = B.bills.at(-1)?.expected || start;
    // corrections for bills outside the list stay as they are
    const outside = (B.billing.dates || []).filter((d) => !shown.has(d) && (parseISO(d) < addDays(parseISO(first), -14) || parseISO(d) > addDays(parseISO(last), 14)));
    const i = $("#bl-op-date").value;
    body = { start, months: +$("#bl-months").value,
      dates: [...outside, ...B.bills.filter((b) => b.start !== b.expected).map((b) => b.start)],
      opening: i === "" ? null : { date: B.bills[+i].start,
        kwh: Object.fromEntries($$("#bl-op-kwh input").filter((x) => x.value !== "").map((x) => [x.dataset.p, +x.value])) } };
  }
  status("Saving…");
  const j = await postJSON("/api/billing", body);
  if (!j.ok) return status("Not saved: " + j.error, true);
  B = j; render();
  status(start ? "Saved. Bills and the bank now follow these dates." : "Saved. Bills are calendar months.");
};
