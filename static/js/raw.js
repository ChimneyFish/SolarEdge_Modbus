// Registers tab: read any holding registers directly.
import { $, $$, esc, getJSON } from "./util.js";

$("#raw-form").onsubmit = async (e) => {
  e.preventDefault();
  const a = $("#raw-addr").value.trim(), c = $("#raw-count").value;
  let j;
  try { j = await getJSON(`/api/raw?addr=${encodeURIComponent(a)}&count=${encodeURIComponent(c)}`); } catch (err) { j = { ok: false, error: err.message }; }
  if (!j.ok) { $("#raw-out").innerHTML = `<div class="muted">${esc(j.error)}</div>`; return; }
  const asc = (v) => [v >> 8, v & 255].map((b) => (b >= 32 && b < 127 ? String.fromCharCode(b) : "·")).join("");
  $("#raw-out").innerHTML = `<table class="tbl mono"><thead><tr><th>Address</th><th>Hex</th><th>uint16</th><th>int16</th><th>ASCII</th></tr></thead><tbody>${
    j.registers.map((v, i) => `<tr><td>${j.addr + i} (0x${(j.addr + i).toString(16).toUpperCase()})</td><td>0x${v.toString(16).padStart(4, "0").toUpperCase()}</td><td>${v}</td><td>${v > 32767 ? v - 65536 : v}</td><td>${esc(asc(v))}</td></tr>`).join("")}</tbody></table>`;
};
$$("#raw-form a").forEach((a) => (a.onclick = (e) => {
  e.preventDefault(); $("#raw-addr").value = a.dataset.a; $("#raw-count").value = a.dataset.c; $("#raw-form").requestSubmit();
}));
