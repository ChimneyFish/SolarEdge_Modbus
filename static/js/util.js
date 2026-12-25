// Shared helpers: DOM, formatting, dates, API calls, toast.
export const $ = (s, r = document) => r.querySelector(s);
export const $$ = (s, r = document) => [...r.querySelectorAll(s)];
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

// shared live state (latest /api/data snapshot)
export const state = { snap: null };

// ------------------------------------------------------------------ formatting
export const isNum = (v) => typeof v === "number" && isFinite(v);
export function fmtW(w, signed = false) {
  if (!isNum(w)) return "—";
  const a = Math.abs(w), s = signed && w > 0 ? "+" : (w < 0 ? "−" : "");
  return a >= 1000 ? `${s}${(a / 1000).toFixed(2)} kW` : `${s}${Math.round(a)} W`;
}
export function fmtWh(wh) {
  if (!isNum(wh)) return "—";
  const a = Math.abs(wh);
  if (a >= 1e6) return `${(wh / 1e6).toFixed(2)} MWh`;
  if (a >= 1e3) return `${(wh / 1e3).toFixed(2)} kWh`;
  return `${Math.round(wh)} Wh`;
}
export const fmt = (v, unit = "", d = 1) => (isNum(v) ? `${v.toFixed(d)}${unit ? " " + unit : ""}` : "—");
export const fmtKWh = (wh, d = 1) => (isNum(wh) ? `${(wh / 1000).toFixed(Math.abs(wh) >= 1e6 ? 0 : d)} kWh` : "—");
export const fmtPct = (v, d = 0) => (isNum(v) ? `${v.toFixed(d)}%` : "—");
export function fmtMoney(v, cur = "$", d = 2) {
  if (!isNum(v)) return "—";
  const a = Math.abs(v).toLocaleString([], { minimumFractionDigits: d, maximumFractionDigits: d });
  return `${v < 0 ? "−" : ""}${cur}${a}`;
}
export const fmtRate = (r, cur = "$") => (isNum(r) ? `${cur}${r.toFixed(r < 1 ? 3 : 2).replace(/0$/, "")}/kWh` : "—");
export const fmtTime = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
export const fmtTimeS = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
export const fmtDay = (t) => new Date(t * 1000).toLocaleDateString([], { month: "short", day: "numeric" });
export const fmtDayTime = (t) => `${fmtDay(t)} ${fmtTime(t)}`;

// ------------------------------------------------------------------ local dates (YYYY-MM-DD, no UTC surprises)
export const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
export const parseISO = (s) => { const [y, m, d] = s.split("-").map(Number); return new Date(y, (m || 1) - 1, d || 1, 12); };
export const addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
export const dayLabel = (s, opt = { month: "short", day: "numeric" }) => parseISO(s).toLocaleDateString([], opt);
export const monthLabel = (s, opt = { month: "short" }) => parseISO(s.length === 7 ? s + "-01" : s).toLocaleDateString([], opt);

// ------------------------------------------------------------------ API
export async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status} ${(await r.text()).replace(/<[^>]+>/g, " ").trim().slice(0, 160)}`);
  return r.json();
}
export const writeToken = () => $("#token")?.value || localStorage.getItem("writeToken") || "";
export async function postJSON(url, body) {
  const tok = writeToken();
  if (tok) localStorage.setItem("writeToken", tok);
  try {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-Write-Token": tok },
      body: JSON.stringify(body ?? {}) });
    if (r.status === 401) return { ok: false, error: "the write token is wrong or missing. Enter it in the “Write token” box under Settings → Inverter controls, then save again." };
    const txt = await r.text();
    try { return JSON.parse(txt); } catch { return { ok: false, error: txt.replace(/<[^>]+>/g, " ").trim().slice(0, 200) }; }
  } catch (e) { return { ok: false, error: String(e) }; }
}

// ------------------------------------------------------------------ toast
export function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), 6000);
}

// persisted set (hidden legend entries etc.)
export function storedSet(key) {
  const s = new Set(JSON.parse(localStorage.getItem(key) || "[]"));
  s.save = () => localStorage.setItem(key, JSON.stringify([...s]));
  return s;
}
