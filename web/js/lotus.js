// Nadi: the lotus. Seen from above: one petal per CPU thread (performance threads get the big
// petals), a breathing centre whose pace follows the CPU's effort and whose warmth follows its
// temperature, and one ring of three arcs for memory, storage and battery.
//
// What moves all the time (the breathing centre) is its own small layer on top of the flower, so the
// phone's compositor scales it and the flower underneath is not painted again on every frame. The
// petals move only when a thread's load really changes, and nothing moves while the lotus is out
// of sight (scrolled away, behind a detail sheet, or in a hidden tab).

import { $, h, s, setText, setStyle, setAttr, reducedMotion } from "./dom.js";
import { isNum, clamp, num, pct, temp, bytesOf } from "./format.js";
import { icon } from "./icons.js";
import { readVitals, marks, effortWord, batteryWords } from "./vitals.js";

const R0 = 25;                     // where petals start (the centre disc covers up to here)
const RING_R = 143;
const DEFAULT_THREADS = [0, 1, 2, 3].map((id) => ({ id, kind: "P" })).concat([4, 5, 6, 7, 8, 9, 10, 11].map((id) => ({ id, kind: "E" })));

let svg, wrap, note, petalLayer, orbBreath, orbMood, bloom, orbText, aura;
let petals = [];                   // [{ id, kind, fill, group, load }]
let inView = true;                 // the lotus is on screen
let covered = false;               // a detail sheet lies over it
let held = false;                  // the stream went quiet
const PETAL_STEP = 0.025;          // a petal moves only when its thread's load changed by this much
let petalSig = "";
let rings = {};                    // memory | storage | battery -> { value, hit }
let breathAnim = null;
let noteTimer = 0;
let defaultNote = "One petal for each CPU thread.";
let lastState = null;

// A tiny repeatable random source, so the "hand-drawn" wobble is the same on every visit.
function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function petalPath(L, w, rand) {
  const j = () => (rand() - 0.5) * 2.4;
  const a = w * 0.98 + j(), b = w * 1.06 + j(), c = w * 1.06 + j(), d = w * 0.98 + j();
  const tip = -L + j();
  return `M0 0C${a.toFixed(1)} ${(-L * 0.16).toFixed(1)} ${b.toFixed(1)} ${(-L * 0.63).toFixed(1)} ${(j() * 0.4).toFixed(1)} ${tip.toFixed(1)}` +
    `C${(-c).toFixed(1)} ${(-L * 0.63).toFixed(1)} ${(-d).toFixed(1)} ${(-L * 0.16).toFixed(1)} 0 0Z`;
}

function polar(r, deg) {
  const a = ((deg - 90) * Math.PI) / 180;
  return [r * Math.cos(a), r * Math.sin(a)];
}

function arcPath(r, a0, a1) {
  const [x0, y0] = polar(r, a0), [x1, y1] = polar(r, a1);
  return `M${x0.toFixed(2)} ${y0.toFixed(2)}A${r} ${r} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
}

/** Spread the performance threads evenly around the flower; the rest fill the gaps in order. */
function seating(threads) {
  const n = threads.length;
  const big = threads.filter((t) => t.kind === "P");
  const small = threads.filter((t) => t.kind !== "P");
  if (!big.length || !small.length) return threads.slice();
  const seats = new Array(n).fill(null);
  big.forEach((t, i) => {
    let at = Math.round((i * n) / big.length) % n;
    while (seats[at]) at = (at + 1) % n;
    seats[at] = t;
  });
  let k = 0;
  for (let i = 0; i < n; i++) if (!seats[i]) seats[i] = small[k++];
  return seats;
}

function buildPetals(threads) {
  const sig = threads.map((t) => t.id + ":" + (t.kind || "")).join(",");
  if (sig === petalSig) return;
  petalSig = sig;
  while (petalLayer.firstChild) petalLayer.removeChild(petalLayer.firstChild);
  petals = [];
  const n = threads.length;
  if (!n) return;
  const seats = seating(threads);
  const mixed = threads.some((t) => t.kind === "P") && threads.some((t) => t.kind !== "P");
  const squeeze = clamp(12 / n, 0.34, 1.25);
  const rand = rng(108);
  const make = (t, i) => {
    const big = mixed ? t.kind === "P" : true;
    const L = (big ? (mixed ? 93 : 84) : 72) + (rand() - 0.5) * 3;
    const w = (big ? (mixed ? 30 : 25) : 20.5) * squeeze;
    const d = petalPath(L, w, rand);
    const fill = s("path", { class: "petal-fill", d });
    const group = s("g", { class: "petal petal-" + (big && mixed ? "p" : "e"), transform: `rotate(${((i * 360) / n).toFixed(2)}) translate(0 ${-R0})`, "data-thread": t.id },
      s("path", { class: "petal-bg", d }),
      fill,
      s("path", { class: "petal-vein", d: `M0 ${(-L * 0.2).toFixed(1)}L0 ${(-L * 0.72).toFixed(1)}` }),
      s("path", { class: "petal-line", d }));
    return { id: t.id, kind: t.kind, fill, group, big: big && mixed, load: null };
  };
  const made = seats.map(make);
  // small petals sit behind, the big ones in front, like the layers of a real lotus
  for (const p of made) if (!p.big) petalLayer.append(p.group);
  for (const p of made) if (p.big) petalLayer.append(p.group);
  petals = made;
}

function buildRings() {
  const layer = s("g", { class: "rings" });
  const names = ["memory", "storage", "battery"];
  names.forEach((name, k) => {
    const at = k * 120;                         // where this arc's little icon sits (0 = top)
    const a0 = at + 8.5, a1 = at + 120 - 13;     // the arc starts right after its icon and runs clockwise
    const d = arcPath(RING_R, a0, a1);
    const value = s("path", { class: "ring-value", d, pathLength: 100, "stroke-dasharray": "0 100" });
    const [ix, iy] = polar(RING_R, at);
    const glyph = icon(name, "ring-glyph");
    glyph.setAttribute("x", (ix - 8).toFixed(1));
    glyph.setAttribute("y", (iy - 8).toFixed(1));
    glyph.setAttribute("width", 16);
    glyph.setAttribute("height", 16);
    const g = s("g", { class: "ring is-empty", "data-ring": name, "data-level": "ok" },
      s("path", { class: "ring-track", d }),
      value,
      glyph,
      s("path", { class: "ring-hit", d: arcPath(RING_R, at - 6, a1) }));
    rings[name] = { g, value };
    layer.append(g);
  });
  return layer;
}

export function initLotus() {
  svg = $("#lotus");
  wrap = $("#lotus-wrap");
  note = $("#lotus-note");
  if (!svg || !wrap) return;

  const defs = s("defs", null,
    s("radialGradient", { id: "lotus-aura", cx: "50%", cy: "50%", r: "50%" },
      s("stop", { offset: "0%", class: "aura-stop-0" }),
      s("stop", { offset: "55%", class: "aura-stop-1" }),
      s("stop", { offset: "100%", class: "aura-stop-2" })));

  aura = s("circle", { class: "lotus-aura", r: 158, fill: "url(#lotus-aura)" });
  petalLayer = s("g", { class: "petals" });
  bloom = s("g", { class: "lotus-bloom" }, petalLayer);
  svg.append(defs, aura, buildRings(), bloom);

  // The centre: two small drawings stacked over the middle of the flower, in the flower's own units
  // (it is 320 across, the centre with its halo 90). The lower one breathes, the upper one is the number.
  const orbDefs = s("defs", null,
    s("radialGradient", { id: "lotus-orb", cx: "38%", cy: "32%", r: "75%" },
      s("stop", { offset: "0%", class: "orb-stop-0" }),
      s("stop", { offset: "70%", class: "orb-stop-1" }),
      s("stop", { offset: "100%", class: "orb-stop-2" })),
    s("radialGradient", { id: "lotus-halo", cx: "50%", cy: "50%", r: "50%" },
      s("stop", { offset: "45%", class: "halo-stop-0" }),
      s("stop", { offset: "100%", class: "halo-stop-1" })));
  orbBreath = s("svg", { class: "orb-breath", viewBox: "-45 -45 90 90", "aria-hidden": "true", focusable: "false" },
    orbDefs,
    s("circle", { class: "orb-halo", r: 45, fill: "url(#lotus-halo)" }),
    s("circle", { class: "orb-core", r: 25.5, fill: "url(#lotus-orb)" }),
    s("circle", { class: "orb-rim", r: 25.5 }));
  orbText = s("text", { class: "orb-text", y: 6, "text-anchor": "middle" });
  const orbFace = s("svg", { class: "orb-face", viewBox: "-45 -45 90 90", "aria-hidden": "true", focusable: "false" }, orbText);
  orbMood = h("div", { class: "orb-mood" }, orbBreath, orbFace);
  const orbHit = h("div", { class: "orb-hit" });
  wrap.append(h("div", { class: "orb", "aria-hidden": "true" }, orbMood, orbHit));

  buildPetals(DEFAULT_THREADS);
  wrap.classList.add("is-waiting");

  if (!reducedMotion() && orbBreath.animate) {
    try {
      breathAnim = orbBreath.animate(
        [{ transform: "scale(0.93)" }, { transform: "scale(1.075)" }],
        { duration: 3000, direction: "alternate", iterations: Infinity, easing: "ease-in-out" });
    } catch { breathAnim = null; }
  }

  svg.addEventListener("click", onTap);
  orbHit.addEventListener("click", onTap);

  if (typeof IntersectionObserver === "function") {
    new IntersectionObserver((entries) => {
      inView = entries[entries.length - 1].isIntersecting;
      wake();
    }).observe(wrap);
  }
}

const resting = () => !inView || covered;

/** Start or stop everything that moves, and catch up on the readings missed while resting. */
function wake() {
  if (breathAnim) {
    try { if (held || resting()) breathAnim.pause(); else breathAnim.play(); } catch { /* ignore */ }
  }
  if (!resting() && lastState) renderLotus(lastState);
}

/** A detail sheet covers the lotus (phones) or not: no point in moving behind it. */
export function coverLotus(on) {
  if (covered === on) return;
  covered = on;
  wake();
}

function say(text, hold = 5200) {
  setText(note, text);
  note.classList.add("is-said");
  clearTimeout(noteTimer);
  noteTimer = setTimeout(() => { note.classList.remove("is-said"); setText(note, defaultNote); }, hold);
}

/** One slow, deep breath: when the centre is tapped, and when the page comes back to life. */
export function deepBreath() {
  if (reducedMotion() || !bloom?.animate || resting()) return;
  const t = { duration: 4200, easing: "cubic-bezier(.37,0,.2,1)" };
  bloom.animate([{ transform: "scale(1)" }, { transform: "scale(1.07) rotate(3deg)", offset: 0.42 }, { transform: "scale(1)" }], t);
  orbMood.animate([{ transform: "scale(1)" }, { transform: "scale(1.32)", offset: 0.42 }, { transform: "scale(1)" }], t);
  aura.animate([{ opacity: 1 }, { opacity: 2.2, offset: 0.42 }, { opacity: 1 }], t);
}

function onTap(e) {
  const st = lastState;
  const target = e.target;
  const petal = target.closest?.(".petal");
  const ring = target.closest?.(".ring");
  if (target.classList?.contains("orb-hit")) {
    deepBreath();
    if (!st) return;
    const c = st.temps?.cpu_c;
    say(isNum(c)
      ? `The centre is its warmth: ${temp(c)} now. It breathes faster when the CPU works harder.`
      : "The centre breathes faster when the CPU works harder.", 6500);
    return;
  }
  if (!st) return;
  if (petal) {
    const id = Number(petal.dataset.thread);
    const th = (st.cpu?.per_thread || []).find((t) => t && t.id === id);
    const kind = th?.kind === "P" ? "a performance thread, built for speed" : th?.kind === "E" ? "an efficiency thread, built to sip power" : "one CPU thread";
    say(th && isNum(th.pct) ? `Thread ${id}, ${kind}: ${pct(th.pct)} busy.` : `Thread ${id}: no reading.`);
    petal.classList.remove("is-poked");
    void petal.getBoundingClientRect();
    petal.classList.add("is-poked");
    return;
  }
  if (ring) {
    const name = ring.dataset.ring;
    const v = readVitals(st);
    if (name === "memory") say(isNum(v.memory.pct) ? `Memory: ${pct(v.memory.pct)} in use (${bytesOf(st.mem?.used, st.mem?.total) || "no size"}).` : "Memory: no reading.");
    else if (name === "storage") say(isNum(v.storage.pct) ? `Storage: the main disk is ${pct(v.storage.pct)} full.` : "Storage: no reading.");
    else say(v.battery.present ? `Battery: ${isNum(v.battery.pct) ? pct(v.battery.pct) + ". " : ""}${batteryWords(st.battery)}.` : "Battery: none found.");
  }
}

// ---------------------------------------------------------------- warmth

const HEAT = {
  light: [[50, [10, 138, 163]], [66, [86, 150, 104]], [78, [199, 144, 31]], [88, [212, 106, 30]], [97, [200, 64, 44]]],
  dark: [[50, [47, 176, 198]], [66, [121, 190, 140]], [78, [229, 180, 84]], [88, [240, 140, 74]], [97, [240, 100, 90]]],
};

/** The colour of a temperature: cool teal, through gold, to red. Returns [r, g, b]. */
export function heatColor(c, theme = document.documentElement.dataset.theme) {
  const stops = HEAT[theme === "dark" ? "dark" : "light"];
  // gold just under "watch", orange just under "warn", red at "critical": the marks this server uses
  const [watch, warn, crit] = marks().cpu_temp;
  const at = [50, 50 + (watch - 52) * 4 / 7, watch - 2, warn - 2, crit];
  if (!isNum(c)) return stops[0][1];
  if (c <= at[0]) return stops[0][1];
  for (let i = 1; i < stops.length; i++) {
    if (c <= at[i]) {
      const a = stops[i - 1][1], b = stops[i][1];
      const f = (c - at[i - 1]) / (at[i] - at[i - 1] || 1);
      return a.map((v, k) => Math.round(v + (b[k] - v) * Math.min(1, Math.max(0, f))));
    }
  }
  return stops[stops.length - 1][1];
}

function luminance([r, g, b]) {
  const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

// ---------------------------------------------------------------- render

export function renderLotus(st) {
  if (!svg) return;
  lastState = st;
  wrap.classList.remove("is-waiting");
  if (resting()) return;                 // out of sight: wake() draws the latest reading when it is back

  const cpu = st.cpu || {};
  const threads = (Array.isArray(cpu.per_thread) ? cpu.per_thread : []).filter((t) => t && isNum(t.id));
  if (threads.length) buildPetals(threads.slice().sort((a, b) => a.id - b.id));
  else if (isNum(cpu.pct) && !petals.length) buildPetals(DEFAULT_THREADS);

  const byId = new Map(threads.map((t) => [t.id, t]));
  for (const p of petals) {
    const t = byId.get(p.id);
    const load = clamp((isNum(t?.pct) ? t.pct : isNum(cpu.pct) ? cpu.pct : 0) / 100, 0, 1);
    // small flutters at rest are not worth a repaint of the whole flower
    if (p.load !== null && Math.abs(load - p.load) < PETAL_STEP && !(load === 0 && p.load !== 0)) continue;
    p.load = load;
    setStyle(p.fill, "transform", `scale(${(0.2 + 0.8 * load).toFixed(3)})`);
    setStyle(p.fill, "opacity", (0.38 + 0.62 * Math.sqrt(load)).toFixed(3));
  }

  // breath: one slow breath about every 6 s at rest, about 1.2 s flat out
  const effort = clamp((isNum(cpu.pct) ? cpu.pct : 0) / 100, 0, 1);
  const period = 6 - 4.8 * effort;
  if (breathAnim) {
    const rate = 6 / period;
    try { breathAnim.updatePlaybackRate(rate); } catch { breathAnim.playbackRate = rate; }
  }

  // warmth
  const c = st.temps?.cpu_c;
  const rgb = heatColor(c);
  setStyle(wrap, "--orb", `rgb(${rgb.join(" ")})`);
  setStyle(wrap, "--orb-ink", luminance(rgb) > 0.26 ? "#16130f" : "#ffffff");
  setText(orbText, isNum(c) ? num(c) + "°" : "");

  // rings
  const v = readVitals(st);
  for (const name of ["memory", "storage", "battery"]) {
    const ring = rings[name];
    const p = v[name].pct;
    setAttr(ring.value, "stroke-dasharray", `${isNum(p) ? clamp(p, 0, 100).toFixed(1) : 0} 100`);
    setAttr(ring.g, "data-level", v[name].meterLevel || "ok");
    ring.g.classList.toggle("is-empty", !isNum(p) || p <= 0);
  }

  const bits = [effortWord(cpu.pct), isNum(cpu.pct) ? "CPU " + pct(cpu.pct) : null, isNum(c) ? temp(c) : null].filter(Boolean);
  defaultNote = bits.join(" · ");
  if (!note.classList.contains("is-said")) setText(note, defaultNote);

  const desc = $("#lotus-desc");
  setText(desc, `${petals.length} petals, one for each CPU thread. ${defaultNote}. ` +
    `Memory ${pct(v.memory.pct) || "no reading"}, storage ${pct(v.storage.pct) || "no reading"}, battery ${v.battery.present ? pct(v.battery.pct) || "no reading" : "none"}.`);
}

/** The stream went quiet: the lotus holds its breath. */
export function holdBreath(hold) {
  held = !!hold;
  if (!breathAnim) return;
  try { if (held || resting()) breathAnim.pause(); else breathAnim.play(); } catch { /* ignore */ }
}
