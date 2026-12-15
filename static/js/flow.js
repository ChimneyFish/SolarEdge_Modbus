// Animated power-flow diagram (solar, grid, load and battery around the inverter),
// shared by the Overview and Garage tabs. Each diagram uses its own id prefix.
import { $, cssVar } from "./util.js";

const LINES = { pv: [[210, 88], [210, 160]], grid: [[88, 190], [178, 190]], load: [[332, 190], [242, 190]], batt: [[210, 292], [210, 220]] };
const LINE_COLOR = { pv: "--solar", grid: "--grid-c", load: "--load", batt: "--batt" };

// The SVG for a new diagram; the Overview's is written out in index.html with the same ids (prefix "").
export function flowSvg(p, loadLabel) {
  const node = (x, y, cls, ico, lbl, extra = "") =>
    `<g class="node" transform="translate(${x},${y})"><circle r="36" class="${cls}"/><text class="n-ico" y="-4">${ico}</text><text class="n-lbl" y="14"${extra}>${lbl}</text></g>`;
  return `<svg id="${p}flow" class="flow" viewBox="0 0 420 380" role="img" aria-label="Power flow diagram">
    <g class="flow-lines">${Object.entries(LINES).map(([k, [a, b]]) => `<path id="${p}ln-${k}" d="M${a.join(" ")} L${b.join(" ")}"/>`).join("")}</g>
    <g id="${p}flow-dots"></g>
    ${node(210, 52, "n-pv", "☀", "Solar")}${node(52, 190, "n-grid", "⚡", "Grid")}${node(368, 190, "n-load", "⌂", loadLabel)}
    ${node(210, 328, "n-batt", "▮", "Battery", ` id="${p}batt-soc-lbl"`)}
    <g class="node" transform="translate(210,190)"><rect x="-30" y="-30" width="60" height="60" rx="10" class="n-inv"/><text class="n-lbl" y="4">Inverter</text></g>
    <text class="fv" id="${p}fv-pv" x="222" y="128"></text>
    <text class="fv" id="${p}fv-grid" x="133" y="178" text-anchor="middle"></text>
    <text class="fv" id="${p}fv-load" x="287" y="178" text-anchor="middle"></text>
    <text class="fv" id="${p}fv-batt" x="222" y="260"></text>
  </svg>`;
}

// Animates the diagram with id prefix `p` while `pageSel` is the active page.
// set(key, watts, towardInverter) updates one line; the dots run only above 15 W.
export function flowAnimator(p, pageSel) {
  const st = {};
  let phase = 0, last = performance.now();
  function frame(now) {
    const dt = Math.min(0.1, (now - last) / 1000); last = now;
    phase += dt;
    const dots = $(`#${p}flow-dots`);
    if (dots && $(pageSel).classList.contains("active")) {
      let html = "";
      for (const [k, [a, b]] of Object.entries(LINES)) {
        const s = st[k], path = $(`#${p}ln-${k}`);
        if (!s || s.w < 15) { path.style.stroke = ""; continue; }
        const col = cssVar(LINE_COLOR[k]);
        path.style.stroke = col;
        const speed = 0.25 + Math.min(1.2, Math.sqrt(s.w) / 80); // segments per second
        for (let i = 0; i < 3; i++) {
          let q = (phase * speed + i / 3) % 1;
          if (!s.fwd) q = 1 - q;
          const x = a[0] + (b[0] - a[0]) * q, y = a[1] + (b[1] - a[1]) * q;
          html += `<circle class="flowdot" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="${col}" stroke="${cssVar("--surface")}" stroke-width="2"/>`;
        }
      }
      dots.innerHTML = html;
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
  return (key, watts, fwd) => { st[key] = { w: Math.abs(watts || 0), fwd }; };
}
