// Nadi: the six vital tiles and the hero's ring legend. Built once from the static HTML,
// then only text nodes and a few attributes change on each reading.

import { $, $$, h, setText, setAttr, reducedMotion } from "./dom.js";
import { isNum, num, pct, rateParts, BLANK, niceCeil } from "./format.js";
import { icon, levelIcon } from "./icons.js";
import { createMeter, createSparkline } from "./charts.js";
import { readVitals, VITAL_NAME } from "./vitals.js";
import { diskOutlook } from "./outlook.js";
import { live, past } from "./store.js";

const tiles = {};
const FLAG_WORD = { watch: "Keep an eye", warn: "Needs a look", crit: "Act now" };

// ---------------------------------------------------------------- numbers that tick over

const tweens = new Map();
let tilesInView = true;            // numbers glide only while someone can see them

/** Glide a number to its new value (about half a second). Falls back to a plain set. */
export function tween(el, to, render) {
  if (!el) return;
  let tw = tweens.get(el);
  if (!tw) { tw = { cur: null, raf: 0 }; tweens.set(el, tw); }
  cancelAnimationFrame(tw.raf);
  if (!isNum(to)) { tw.cur = null; render(null); return; }
  // a moment of the past (Rewind) is shown as it was: its figures change in place, they never count
  if (tw.cur === null || !tilesInView || reducedMotion() || document.hidden || past.on || past.turning || Math.abs(to - tw.cur) < 1e-9) { tw.cur = to; render(to); return; }
  const from = tw.cur, t0 = performance.now(), dur = 520;
  const step = (now) => {
    const f = Math.min(1, (now - t0) / dur);
    const e = 1 - Math.pow(1 - f, 3);
    tw.cur = from + (to - from) * e;
    render(tw.cur);
    if (f < 1) tw.raf = requestAnimationFrame(step);     // rAF stops by itself while the tab is hidden
    else tw.cur = to;
  };
  tw.raf = requestAnimationFrame(step);
}

// ---------------------------------------------------------------- build

const SPARK_DOMAIN = {
  cpu: (all) => [0, Math.max(25, niceCeil(Math.max(...all, 0) * 1.15))],
  temperature: (all) => {
    if (!all.length) return [40, 70];
    const lo = Math.min(...all), hi = Math.max(...all);
    const mid = (lo + hi) / 2, half = Math.max(7, (hi - lo) / 2 + 2);
    return [mid - half, mid + half];
  },
  network: (all) => [0, Math.max(24000, Math.max(...all, 0) * 1.15)],
};

export function initTiles() {
  const grid = $(".tiles");
  if (grid && typeof IntersectionObserver === "function") {
    new IntersectionObserver((entries) => { tilesInView = entries[entries.length - 1].isIntersecting; }).observe(grid);
  }
  for (const el of $$(".tile[data-vital]")) {
    const name = el.dataset.vital;
    const slot = (n) => $(`[data-slot="${n}"]`, el);
    const t = { el, name, value: slot("value"), unit: slot("unit"), sub: slot("sub"), viz: slot("viz"), flag: slot("flag") };
    if (name === "cpu" || name === "temperature" || name === "network") {
      t.spark = createSparkline(t.viz, { domain: SPARK_DOMAIN[name] });
      t.viz.classList.add("is-spark");
    } else {
      t.meter = createMeter("meter-tile");
      t.viz.append(t.meter.el);
    }
    if (name === "network") {
      // the hero value is the download speed; a small arrow says so
      t.value.before(h("span", { class: "tile-arrow", "aria-hidden": "true" }, icon("down")));
    }
    t.el.append(h("span", { class: "tile-go", "aria-hidden": "true" }, icon("chevron")));
    tiles[name] = t;
  }
}

function setFlag(t, level) {
  if (t.level === level) return;
  t.level = level;
  t.el.dataset.level = level;
  if (level === "ok") { t.flag.hidden = true; return; }
  t.flag.hidden = false;
  t.flag.replaceChildren(levelIcon(level), h("span", { class: "sr-only", text: FLAG_WORD[level] || "" }));
}

export function renderTiles(st) {
  const v = readVitals(st);
  // when the outlook says the disk is full soon, that is the line worth the tile's few words
  const soon = diskOutlook(st);
  if (soon?.near && soon.short) v.storage.sub = soon.short;

  for (const name of ["cpu", "memory", "storage", "battery", "temperature"]) {
    const t = tiles[name];
    if (!t) continue;
    const d = v[name];
    tween(t.value, d.raw, (x) => setText(t.value, x === null ? BLANK : num(x)));
    setText(t.unit, isNum(d.raw) ? d.unit : "");
    setText(t.sub, d.sub);
    setFlag(t, d.level);
    if (t.meter) t.meter.set(d.pct, d.meterLevel || "ok");
    setAttr(t.el, "aria-label", `${VITAL_NAME[name]}: ${isNum(d.raw) ? num(d.raw) + " " + (d.unit === "%" ? "percent" : "degrees Celsius") : "no reading"}. ${d.sub}. Open details.`);
  }

  const net = tiles.network;
  if (net) {
    const d = v.network;
    tween(net.value, d.raw, (x) => {
      const p = rateParts(x);
      setText(net.value, p ? p.value : BLANK);
      setText(net.unit, p ? p.unit : "");
    });
    setText(net.sub, d.sub);
    setFlag(net, d.level);
    const p = rateParts(d.raw);
    setAttr(net.el, "aria-label", `Network: ${p ? "download " + p.value + " " + p.unit : "no reading"}. ${d.sub}. Open details.`);
  }

  // ring legend under the lotus
  for (const key of $$(".ring-key")) {
    const name = key.dataset.ring;
    const d = v[name];
    const val = $('[data-slot="val"]', key);
    setText(val, name === "battery" && !d.present ? "none" : pct(d.pct) || BLANK);
    setAttr(key, "data-level", d.meterLevel || "ok");
  }
}

export function renderSparks() {
  tiles.cpu?.spark?.set(live.series.cpu_pct);
  tiles.temperature?.spark?.set(live.series.temp_c);
  tiles.network?.spark?.set(live.series.rx_bps, live.series.tx_bps);
}
