// Boot: theme, tabs, polling. Each tab's code lives in its own module.
import { loadCurrent } from "./current.js";
import { loadGarage } from "./garage.js";
import { loadHistoryTab, redrawHistory } from "./history.js";
import { loadHistory, pollData, redrawCharts } from "./live.js";
import { loadOverview, redrawOverview } from "./overview.js";
import "./raw.js";
import { loadSettings, loadSettingsTab } from "./settings.js";
import { $, $$, state } from "./util.js";

// ------------------------------------------------------------------ theme
function applyTheme(t) {
  document.documentElement.dataset.theme = t;
  localStorage.setItem("theme", t);
  redrawCharts(); redrawHistory(); redrawOverview();
}
$("#theme-btn").onclick = () => applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");

// sticky sub-bars sit just under the header, whose height changes when the tab row wraps
new ResizeObserver(([e]) => document.documentElement.style.setProperty("--topbar-h", `${Math.ceil(e.target.offsetHeight)}px`))
  .observe($(".topbar"));

// ------------------------------------------------------------------ tabs
function showTab(name, anchor) {
  const b = $(`.tab[data-tab="${name}"]`) || $(".tab");
  $$(".tab").forEach((x) => { x.classList.toggle("active", x === b); x.setAttribute("aria-selected", x === b); });
  $$(".page").forEach((p) => p.classList.toggle("active", p.id === "page-" + b.dataset.tab));
  const tab = b.dataset.tab;
  if (tab === "settings") loadSettingsTab();
  if (tab === "current") loadCurrent();
  if (tab === "overview") { redrawCharts(); loadOverview(); }
  if (tab === "history") loadHistoryTab();
  if (tab === "garage") loadGarage(true);
  history.replaceState(null, "", "#" + tab);
  if (anchor) setTimeout(() => document.getElementById(anchor)?.scrollIntoView({ behavior: "smooth", block: "start" }), 250);
}
$$(".tab").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));
addEventListener("goto", (e) => showTab(e.detail.tab, e.detail.anchor));
document.addEventListener("click", (e) => {  // in-page links: data-goto-tab="history", data-goto="tariff" (settings anchor)
  const a = e.target.closest("[data-goto], [data-goto-tab]");
  if (!a) return;
  e.preventDefault();
  showTab(a.dataset.gotoTab || "settings", a.dataset.goto);
});
addEventListener("connection-changed", (e) => {
  if (e.detail.ok) setTimeout(() => showTab("current"), 1800);
  setTimeout(() => { pollData().then(loadHistory); loadSettings(); }, 1500);
});

// ------------------------------------------------------------------ boot
const notConfigured = () => state.snap && !state.snap.inverter && /No inverter configured/.test(state.snap.error || "");
showTab(location.hash.length > 1 ? location.hash.slice(1) : "overview");
pollData().then(() => {
  loadHistory();
  if (notConfigured()) showTab("settings");
});
setInterval(pollData, 2000);
setInterval(loadHistory, 60000);
setInterval(() => { if (!document.hidden) loadOverview(); }, 300000);
setInterval(() => { if ($("#page-garage").classList.contains("active") && !document.hidden) loadGarage(); }, 5000);
setInterval(() => {  // keep an open history view current
  if ($("#page-history").classList.contains("active") && !document.hidden) loadHistoryTab();
}, 300000);
