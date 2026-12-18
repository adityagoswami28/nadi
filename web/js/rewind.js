// Nadi: Rewind. Drag the whole page back in time (API.md "Rewind"; docs/design.md).
//
// How it holds together:
//   - The button in the top bar opens the time bar. The bar holds the strip (GET /api/rewind: the
//     worst level of each stretch, gaps shown as gaps), the handle, the time it stands at, steps of
//     one and fifteen minutes, the range (1 h, 24 h, 7 d) and "Back to now". The strip is a real
//     slider: the arrow keys move a minute, Page Up and Page Down fifteen.
//   - Moving the handle asks GET /api/moment for that minute, at most once every 150 ms, and keeps
//     the last 120 moments. The nearest one kept here is drawn at once while the exact one comes.
//   - A moment is drawn by the page's own renderers: store.js puts it in `state` and keeps the
//     live readings in a copy of their own, which go on arriving and are not drawn. Every room
//     shows the same minute, and switching rooms does not leave it.
//   - While the page shows the past, `html[data-rewound]` quiets it, the ribbon under the top bar
//     says which minute it is, and nothing can be pressed: every action carries `data-act`, is
//     hidden by CSS, and a press on one is stopped here; postAction (actions.js) sends nothing.
//     "See the logs" (data-act="logs") reads and stays: logsMoment (logs.js) makes it open the
//     lines up to the end of the minute shown. The logs panel's Copy (data-act="copy-logs") copies
//     those lines and stays too.
//   - One way of saying a time everywhere in Rewind: atWords ("3:12 AM yesterday"). The time bar
//     says it; on a phone the ribbon gives its room to the chip and says no time.
//   - The way back: "Back to now" (in the bar), Escape, the Rewind button, the chip that says how
//     the server is now when that is worse than well, or the page put away for more than five
//     minutes.

import { $, h, setText, changed } from "./dom.js";
import { isNum, clock, dayDiff, weekday, dateShort } from "./format.js";
import { icon, levelIcon, LEVEL_WORD } from "./icons.js";
import { state, conn, past, on, liveState, showMoment, showNow } from "./store.js";
import { logsMoment } from "./logs.js";

const RANGES = [["1h", "1 h", "The last hour"], ["24h", "24 h", "The last day"], ["7d", "7 d", "The last week"]];
const SPAN = { "1h": 3600, "24h": 86400, "7d": 7 * 86400 };
const ASK_EVERY_MS = 150;            // dragging asks the server at most this often
const KEEP_MOMENTS = 120;            // moments kept in memory (about 4 KB each)
const LEAVE_HIDDEN_MS = 5 * 60000;   // put away this long: back to now
const STRIP_FRESH_MS = 60000;        // the server builds each strip at most once a minute
const LEVELS = ["ok", "watch", "warn", "crit"];
const GAP_WORD = { off: "The server was off", blind: "Nadi was not running", unkept: "Only the vitals were kept" };
/** What a press stays usable on in the past: reading (See the logs) and copying what was read. */
export const READS = new Set(["logs", "copy-logs"]);
const wide = matchMedia("(min-width: 768px)");      // a tablet up: the ribbon says the time; on a phone only the bar does

const root = document.documentElement;
const minuteOf = (ts) => Math.floor(ts / 60) * 60;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

let btn, ribbon, ribbonIn, bar, barIn;
const el = {};                      // the parts of the bar and the ribbon
let isOpen = false;                 // the bar is out
let range = "24h";
const strips = new Map();           // range -> { at: Date.now(), data } or { at, failed: "…" }
let want = null;                    // the minute the handle stands at (Unix seconds), or null: now
let dragging = false;
const moments = new Map();          // minute -> moment, the oldest first
let lastAskAt = -1e9, askTimer = 0, seq = 0, stripTimer = 0;
let sayText = "";
let hiddenAt = 0;
let started = false;

// ---------------------------------------------------------------- words

/** "3:12 AM yesterday", "3:12 AM today", "3:12 AM on Monday", "3:12 AM on 2 Dec". */
export function atWords(ts) {
  if (!isNum(ts)) return "";
  const dd = dayDiff(ts);
  const day = dd === 0 ? "today" : dd === -1 ? "yesterday" : dd > -7 ? "on " + weekday(ts, "long") : "on " + dateShort(ts);
  return `${clock(ts)} ${day}`;
}

/** The time the handle stands at, said as everywhere in Rewind: "3:12 AM yesterday". */
const handleWords = (ts) => (ts === null ? "Now" : atWords(ts));

// ---------------------------------------------------------------- what is offered

const live = () => liveState();
const serverNow = () => (isNum(live().ts) ? live().ts : Date.now() / 1000);
/** The newest minute that can be kept: the one before the minute running now. */
const latest = () => minuteOf(serverNow()) - 60;

/** Rewind is switched on, and the server can be asked. */
export function rewindOn() {
  return live().rewind?.on === true && conn.hasData && !conn.kept && !conn.offline;
}

// ---------------------------------------------------------------- the strip

function stripOf(r = range) { return strips.get(r)?.data || null; }

async function loadStrip(r = range, fresh = false) {
  const had = strips.get(r);
  if (!fresh && had && Date.now() - had.at < STRIP_FRESH_MS) { paint(); return; }
  try {
    const res = await fetch("/api/rewind?range=" + encodeURIComponent(r), { cache: "no-store" });
    if (res.status === 404) { strips.set(r, { at: Date.now(), failed: "off" }); offered(); paint(); return; }
    if (!res.ok) { strips.set(r, { at: Date.now(), failed: "unavailable", data: had?.data }); paint(); return; }
    const data = await res.json();
    if (data && Array.isArray(data.t) && Array.isArray(data.level)) strips.set(r, { at: Date.now(), data });
  } catch {
    strips.set(r, { at: Date.now(), failed: "network", data: had?.data });
  }
  paint();
}

/** Where the strip begins, and the right edge (now), in Unix seconds. */
function bounds() {
  const st = stripOf();
  const end = Math.max(serverNow(), st && st.t.length ? st.t[st.t.length - 1] + 1 : 0);
  const start = st && st.t.length ? st.t[0] : end - SPAN[range];
  return { start, end };
}

/** The stretch with no moment that holds this minute, or null. */
function gapAt(ts) {
  const st = stripOf();
  if (!st || !isNum(ts)) return null;
  return (Array.isArray(st.gaps) ? st.gaps : []).find((g) => g && ts >= g.start && ts < g.end) || null;
}
/** A stretch the handle never stops in: the server was off, or Nadi was not running. */
const hole = (g) => !!g && (g.kind === "off" || g.kind === "blind");

/** The worst level the strip has for this minute's stretch, or null. */
function levelAt(ts) {
  const st = stripOf();
  if (!st || !isNum(ts) || !st.t.length) return null;
  const step = st.step_s || 60;
  const i = Math.floor((ts - st.t[0]) / step);
  const lvl = st.level[i];
  return LEVELS.includes(lvl) ? lvl : null;
}

function drawStrip() {
  const st = stripOf();
  const { start, end } = bounds();
  const span = Math.max(60, end - start);
  if (!changed(el.marks, [st?.t?.[0], st?.level, st?.gaps, range])) return;
  el.marks.replaceChildren();
  el.gaps.replaceChildren();
  if (!st) return;
  const step = st.step_s || 60;
  const ns = "http://www.w3.org/2000/svg";
  const frag = document.createDocumentFragment();
  const height = { ok: 7, watch: 13, warn: 19, crit: 26 };
  st.t.forEach((t, i) => {
    const lvl = st.level[i];
    if (!LEVELS.includes(lvl)) return;
    const r = document.createElementNS(ns, "rect");
    const x = ((t - start) / span) * 1000;
    const w = Math.max(0.6, (Math.min(step, end - t) / span) * 1000 * 0.72);
    r.setAttribute("x", x.toFixed(2));
    r.setAttribute("width", w.toFixed(2));
    r.setAttribute("y", String(28 - height[lvl]));
    r.setAttribute("height", String(height[lvl]));
    r.setAttribute("class", "tb-mark");
    r.setAttribute("data-level", lvl);
    frag.append(r);
  });
  el.marks.append(frag);
  for (const g of Array.isArray(st.gaps) ? st.gaps : []) {
    if (!g || !isNum(g.start) || !isNum(g.end)) continue;
    const a = clamp((g.start - start) / span, 0, 1), b = clamp((g.end - start) / span, 0, 1);
    if (b - a <= 0) continue;
    el.gaps.append(h("i", { class: "tb-gap", dataset: { kind: g.kind }, style: { left: (a * 100).toFixed(2) + "%", width: (Math.max(b - a, 0.004) * 100).toFixed(2) + "%" } }));
  }
}

// ---------------------------------------------------------------- moments

function remember(m) {
  if (!m || !isNum(m.at)) return;
  moments.delete(m.at);
  moments.set(m.at, m);
  while (moments.size > KEEP_MOMENTS) moments.delete(moments.keys().next().value);
}

/** The moment kept here nearest to this minute, within `within` seconds, or null. */
function nearestKept(ts, within) {
  let best = null;
  for (const [at, m] of moments) {
    const d = Math.abs(at - ts);
    if (d <= within && (!best || d < best.d)) best = { d, m };
  }
  return best?.m || null;
}

/** Put a moment on the page. */
function draw(m) {
  if (!m || !conn.hasData) return;
  root.setAttribute("data-rewound", m.kept === "vitals" ? "vitals" : "full");
  showMoment(m);
  paint();
}

/** Ask for the minute the handle stands at, now or as soon as the last asking is 150 ms old. */
function ask(now = false) {
  clearTimeout(askTimer);
  if (want === null) return;
  const wait = now ? 0 : Math.max(0, lastAskAt + ASK_EVERY_MS - performance.now());
  askTimer = setTimeout(fire, wait);
}

async function fire() {
  if (want === null) return;
  const ts = want;
  const kept = moments.get(ts);
  if (kept) { moments.delete(ts); moments.set(ts, kept); draw(kept); return; }
  lastAskAt = performance.now();
  const my = ++seq;
  let res, body = null;
  try {
    res = await fetch("/api/moment?ts=" + (ts + 30), { cache: "no-store" });
    try { body = await res.json(); } catch { /* not JSON */ }
  } catch {
    if (my === seq) say("The server did not answer. Rewind needs it to show the past.");
    return;
  }
  if (res.status === 200 && body && isNum(body.at)) {
    remember(body);
    // a later answer is drawn when it is nearer to where the handle stands than what shows
    if (want === null) return;
    const showing = past.on ? past.at : null;
    if (showing === null || Math.abs(body.at - want) <= Math.abs(showing - want)) draw(body);
    if (my === seq && !dragging && body.at !== want && Math.abs(body.at - want) <= 180) { want = body.at; paint(); }
    return;
  }
  if (my !== seq) return;
  if (res.status === 404 && body?.error === "no-moment") {
    const sides = [body.before, body.after].filter(isNum);
    const near = sides.sort((a, b) => Math.abs(a - ts) - Math.abs(b - ts))[0];
    if (dragging) { say(gapSay(ts)); return; }
    if (!isNum(near)) { say(`Nothing was kept near ${clock(ts)}.`); return; }
    want = minuteOf(near);
    say(() => `Nothing was kept at ${clock(ts)}. This is ${clock(want)}, the nearest minute kept.`);
    paint();
    ask(true);
    return;
  }
  if (res.status === 404) { strips.clear(); backToNow(); offered(); return; }       // Rewind was switched off
  if (res.status === 503 && body?.error === "busy") {                               // many asked at once: stay
    say("Nadi is busy showing other minutes. Try again in a moment.");
    return;
  }
  if (res.status === 503) {
    backToNow({ close: false });
    say("Rewind is not available right now. The page shows now.");
    return;
  }
  say("That minute could not be read. Try again in a moment.");
}

function gapSay(ts) {
  const g = gapAt(ts);
  return g ? GAP_WORD[g.kind] + " then." : "";
}

// ---------------------------------------------------------------- moving the handle

/** Stand the handle at a minute (null: now) and draw it. */
function goTo(ts, { now = false } = {}) {
  if (ts !== null && ts >= latest() + 60) ts = null;
  if (ts === null) {
    want = null;
    seq++;
    clearTimeout(askTimer);
    if (past.on) { root.removeAttribute("data-rewound"); showNow(); }
    say("");
    paint();
    return;
  }
  want = minuteOf(ts);
  const kept = moments.get(want) || nearestKept(want, Math.max(120, (stripOf()?.step_s || 60) * 2));
  if (kept) draw(kept);
  say(hole(gapAt(want)) ? gapSay(want) : "");
  paint();
  if (!moments.has(want)) ask(now);
}

/** One step of n minutes from where the handle stands. A stretch with no moment is stepped over. */
function step(n) {
  if (!rewindOn() && !past.on) return;
  const top = latest();
  let ts = (want === null ? top + 60 : want) + n * 60;
  if (ts > top) { goTo(null); return; }
  const g = gapAt(ts);
  if (hole(g)) ts = n < 0 ? minuteOf(g.start) - 60 : Math.ceil(g.end / 60) * 60;
  if (ts > top) { goTo(null); return; }
  const { start } = bounds();
  goTo(Math.max(ts, minuteOf(start)), { now: true });
}

/** The minute under a point of the strip. */
function minuteAt(clientX) {
  const r = el.strip.getBoundingClientRect();
  const f = clamp((clientX - r.left) / Math.max(1, r.width), 0, 1);
  if (f >= 0.997) return null;
  const { start, end } = bounds();
  return minuteOf(start + f * (end - start));
}

/** The handle is let go: it never stays in a stretch with no moment. */
function letGo() {
  dragging = false;
  el.strip.classList.remove("is-dragging");
  if (want === null) return;
  const g = gapAt(want);
  if (hole(g)) {
    const before = minuteOf(g.start) - 60, after = Math.ceil(g.end / 60) * 60;
    const to = want - before <= after - want || after > latest() ? before : after;
    const from = want;
    want = to;
    // said from where the handle stands when the words are drawn: the server may answer with a
    // minute next to this one, and the handle and the sentence always say the same minute
    say(() => `${GAP_WORD[g.kind]} at ${clock(from)}. This is ${clock(want ?? to)}, the nearest minute kept.`);
    paint();
  }
  ask(true);
}

// ---------------------------------------------------------------- open, close, leave

function openBar() {
  if (isOpen) return;
  isOpen = true;
  bar.hidden = false;
  btn.setAttribute("aria-pressed", "true");
  const st = live().rewind;
  if (!isNum(st?.since)) say("");
  loadStrip(range);
  clearInterval(stripTimer);
  stripTimer = setInterval(() => { if (!document.hidden && isOpen) loadStrip(range, true); else paint(); }, STRIP_FRESH_MS);
  paint();
}

function closeBar() {
  if (!isOpen) return;
  isOpen = false;
  bar.hidden = true;
  btn.setAttribute("aria-pressed", "false");
  clearInterval(stripTimer);
}

/** Back to the present. close: the time bar goes too. */
export function backToNow({ close = true, focus = false } = {}) {
  want = null;
  dragging = false;
  seq++;
  clearTimeout(askTimer);
  root.removeAttribute("data-rewound");
  showNow();
  say("");
  if (close) closeBar();
  paint();
  if (focus && btn && !btn.hidden) btn.focus({ preventScroll: true });
}

/**
 * Rewind the page to this moment (a note's "See this moment", a tap on a chart). focus: the strip
 * takes the focus, so the arrow keys go on from there (from a note; a chart's sheet keeps its own).
 */
export function rewindTo(ts, { focus = false } = {}) {
  if (!isNum(ts) || !rewindOn()) return;
  const ago = serverNow() - ts;
  const fit = RANGES.find(([r]) => SPAN[r] >= ago + 120)?.[0] || "7d";
  if (fit !== range) { range = fit; loadStrip(range); }
  openBar();
  say("");
  goTo(ts, { now: true });
  if (focus) el.strip.focus({ preventScroll: true });
}

// ---------------------------------------------------------------- painting

/** What the bar has to say: a sentence, or a function that says it from where the handle stands. */
function say(text) {
  sayText = text || "";
  if (el.say) paint();
}

/** The sentence the bar says when nothing else needs saying. */
function standingWords() {
  const got = strips.get(range);
  if (conn.offline) return "Rewind needs the server. It comes back when this device is online.";
  if (got?.failed === "unavailable" && !got.data) return "Rewind is not available right now.";
  if (got?.failed === "network" && !got.data) return "The server did not answer. Rewind needs it to show the past.";
  const since = stripOf()?.since ?? live().rewind?.since;
  if (!isNum(since) || serverNow() - since < 120) return "Nadi starts remembering now. The first minutes show here as they come.";
  const { start } = bounds();
  if (since > start + (stripOf()?.step_s || 60)) return `Nadi remembers from ${atWords(since)}. Before that only the vitals are kept.`;
  if (want === null && !past.on) return "Move the handle back to see the server as it was.";
  return "";
}

function paint() {
  if (!started) return;
  offered();
  paintRibbon();
  if (!isOpen) return;
  drawStrip();
  const { start, end } = bounds();
  const at = want === null ? end : want;
  const f = clamp((at - start) / Math.max(60, end - start), 0, 1);
  el.handle.style.left = (f * 100).toFixed(3) + "%";
  el.handle.classList.toggle("is-now", want === null);
  el.handle.classList.toggle("is-off", want !== null && want < start);

  // the time, and how the server was then
  setText(el.whenTime, handleWords(want));
  const g = want === null ? null : gapAt(want);
  const lvl = want === null ? null : past.on && past.at === want && LEVELS.includes(state.verdict?.level)
    ? state.verdict.level : levelAt(want);
  const word = want === null ? "" : hole(g) || g?.kind === "unkept" ? GAP_WORD[g.kind]
    : lvl ? LEVEL_WORD[lvl] : past.on && state.kept === "vitals" ? GAP_WORD.unkept : "";
  const look = want === null ? "" : hole(g) || g?.kind === "unkept" || !lvl ? "unknown" : lvl;
  if (el.whenLevel.dataset.level !== look) {
    el.whenLevel.dataset.level = look;
    el.whenIcon.replaceChildren(look ? levelIcon(look) : "");
  }
  setText(el.whenWord, word);
  el.whenLevel.hidden = !word;

  const valueText = want === null ? "Now" : `${handleWords(want)}, ${word ? word.toLowerCase() : "nothing kept"}`;
  el.strip.setAttribute("aria-valuemin", String(Math.round(start)));
  el.strip.setAttribute("aria-valuemax", String(Math.round(end)));
  el.strip.setAttribute("aria-valuenow", String(Math.round(at)));
  if (el.strip.getAttribute("aria-valuetext") !== valueText) el.strip.setAttribute("aria-valuetext", valueText);

  for (const b of el.rangeBtns) b.setAttribute("aria-pressed", String(b.dataset.range === range));
  const atNow = want === null;
  el.fwd1.disabled = el.fwd15.disabled = atNow;
  setText(el.back.firstChild, atNow ? "Close" : "Back to now");     // at now there is no way back to take, only the bar to put away

  const words = (typeof sayText === "function" ? sayText() : sayText) || standingWords();
  setText(el.say, words);
  el.say.hidden = !words;
}

function paintRibbon() {
  // the present is not hidden: when it is worse than well, a chip says so and leads back
  const lvl = live().verdict?.level;
  const worse = ["watch", "warn", "crit"].includes(lvl) ? lvl : null;
  // on a phone the time bar right under the room says the time: the ribbon is only the chip
  const show = past.on && isNum(past.at) && (wide.matches || !!worse);
  if (ribbon.hidden === show) ribbon.hidden = !show;
  if (!show) return;
  setText(el.ribbonTime, atWords(past.at));
  el.ribbonKept.hidden = state.kept !== "vitals";
  el.chip.hidden = !worse;
  if (worse && el.chip.dataset.level !== worse) {
    el.chip.dataset.level = worse;
    el.chipIcon.replaceChildren(levelIcon(worse));
  }
  if (worse) {
    setText(el.chipWord, LEVEL_WORD[worse]);
    el.chip.setAttribute("aria-label", `Now: ${LEVEL_WORD[worse].toLowerCase()}. Back to now.`);
  }
}

/** The button is there where Rewind is on and the server can be asked, and while the page shows the past. */
function offered() {
  const off = strips.get(range)?.failed === "off";
  const show = (rewindOn() && !off) || isOpen || past.on;
  if (btn.hidden === show) btn.hidden = !show;
  if (!rewindOn() && !past.on && isOpen && (off || live().rewind?.on !== true)) closeBar();
}

// ---------------------------------------------------------------- building

function stepBtn(n) {
  const minutes = Math.abs(n);
  const label = `${minutes} minute${minutes === 1 ? "" : "s"} ${n < 0 ? "earlier" : "later"}`;
  const b = h("button", { type: "button", class: "tb-step", "aria-label": label, title: label },
    h("span", { "aria-hidden": "true", text: (n < 0 ? "\u2212" : "+") + minutes }));
  b.addEventListener("click", () => step(n));
  return b;
}

function build() {
  // the button: a clock turning back
  btn.replaceChildren(icon("rewind"));

  // the ribbon
  el.ribbonTime = h("b", { class: "rr-time" });
  el.ribbonKept = h("span", { class: "rr-kept", hidden: true, text: "Only the vitals were kept." });
  el.chipIcon = h("span", { class: "rr-chip-icon", "aria-hidden": "true" });
  el.chipWord = h("span");
  el.chip = h("button", { type: "button", class: "rr-chip", hidden: true },
    el.chipIcon, h("span", { "aria-hidden": "true" }, h("span", { class: "rr-chip-now", text: "Now: " }), el.chipWord));
  el.chip.addEventListener("click", () => backToNow({ focus: true }));
  // the one "Back to now" is the time bar's; the ribbon says which minute it is and how now is
  ribbonIn.replaceChildren(
    h("p", { class: "rr-say" }, h("span", { class: "rr-icon", "aria-hidden": "true" }, icon("rewind")),
      h("span", { class: "rr-words" }, h("span", { text: "The server at " }), el.ribbonTime, " ", el.ribbonKept)),
    el.chip);

  // the time bar
  el.whenTime = h("b", { class: "tb-time" });
  el.whenIcon = h("span", { class: "tb-level-icon", "aria-hidden": "true" });
  el.whenWord = h("span");
  el.whenLevel = h("span", { class: "tb-level", hidden: true }, el.whenIcon, el.whenWord);
  const whenBox = h("p", { class: "tb-when", "aria-hidden": "true" }, el.whenTime, el.whenLevel);

  el.marks = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  el.marks.setAttribute("class", "tb-marks");
  el.marks.setAttribute("viewBox", "0 0 1000 28");
  el.marks.setAttribute("preserveAspectRatio", "none");
  el.marks.setAttribute("aria-hidden", "true");
  el.gaps = h("span", { class: "tb-gaps", "aria-hidden": "true" });
  el.handle = h("span", { class: "tb-handle", "aria-hidden": "true" }, h("i", { class: "tb-knob" }));
  el.strip = h("div", {
    class: "tb-strip", role: "slider", tabindex: "0", "aria-label": "Time on the page",
    "aria-orientation": "horizontal",
  }, h("span", { class: "tb-track", "aria-hidden": "true" }), el.gaps, el.marks, el.handle);

  el.back15 = stepBtn(-15); el.back1 = stepBtn(-1); el.fwd1 = stepBtn(1); el.fwd15 = stepBtn(15);
  el.back15.classList.add("tb-b15"); el.back1.classList.add("tb-b1"); el.fwd1.classList.add("tb-f1"); el.fwd15.classList.add("tb-f15");

  el.rangeBtns = RANGES.map(([r, label, long]) => {
    const b = h("button", { type: "button", class: "seg-btn", dataset: { range: r }, "aria-pressed": String(r === range), "aria-label": long }, label);
    b.addEventListener("click", () => {
      if (range === r) return;
      range = r;
      // the handle stays where it is when the new range holds it, else it goes to the start of it
      const { start } = bounds();
      if (want !== null && want < start) goTo(minuteOf(start) + 60, { now: true });
      loadStrip(r);
    });
    return b;
  });
  const rangeSeg = h("div", { class: "seg seg-small tb-range", role: "group", "aria-label": "How far back the strip reaches" }, el.rangeBtns);

  el.back = h("button", { type: "button", class: "tb-back" }, h("span", { text: "Back to now" }));
  el.back.addEventListener("click", () => backToNow({ focus: true }));
  el.say = h("p", { class: "tb-say", "aria-live": "polite", hidden: true });

  // in the order a laptop shows them, so Tab goes along the bar as the eye does
  barIn.replaceChildren(whenBox, el.back15, el.back1, el.strip, el.fwd1, el.fwd15, rangeSeg, el.back, el.say);

  // the strip: drag, tap, keys
  el.strip.addEventListener("pointerdown", (e) => {
    if (e.button > 0 || !rewindOn()) return;
    e.preventDefault();
    dragging = true;
    el.strip.classList.add("is-dragging");
    el.strip.focus({ preventScroll: true });
    try { el.strip.setPointerCapture(e.pointerId); } catch { /* an old browser: the move still follows */ }
    goTo(minuteAt(e.clientX));
  });
  el.strip.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const ts = minuteAt(e.clientX);
    if (ts !== want) goTo(ts);
  });
  el.strip.addEventListener("pointerup", () => { if (dragging) letGo(); });
  el.strip.addEventListener("pointercancel", () => { if (dragging) letGo(); });
  el.strip.addEventListener("lostpointercapture", () => { if (dragging) letGo(); });
  el.strip.addEventListener("keydown", (e) => {
    const keys = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -15, PageUp: 15 };
    if (keys[e.key]) { e.preventDefault(); step(keys[e.key]); return; }
    if (e.key === "Home") { e.preventDefault(); const { start } = bounds(); goTo(minuteOf(start) + 60, { now: true }); }
    else if (e.key === "End") { e.preventDefault(); goTo(null); }
  });
}

// ---------------------------------------------------------------- start

export function initRewind() {
  btn = $("#rewind-btn");
  ribbon = $("#rewind-ribbon");
  ribbonIn = $("#rewind-ribbon-in");
  bar = $("#timebar");
  barIn = $("#timebar-in");
  if (!btn || !ribbon || !ribbonIn || !bar || !barIn) return;
  build();
  started = true;

  btn.addEventListener("click", () => {
    if (isOpen || past.on) backToNow();
    else { openBar(); el.strip.focus({ preventScroll: true }); }
  });

  // the past cannot be pressed: a press on any action is stopped before it reaches its handler.
  // "See the logs" reads, so it stays, and shows the lines up to the minute the page shows.
  document.addEventListener("click", (e) => {
    if (!past.on) return;
    const act = e.target instanceof Element ? e.target.closest("[data-act]") : null;
    if (!act || READS.has(act.dataset.act)) return;
    e.preventDefault();
    e.stopImmediatePropagation();
  }, true);

  // Escape leads back to now, unless a note or a sheet is open: Escape closes that first. Listened
  // to on the window, before the note hears it and closes itself.
  window.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || (!isOpen && !past.on)) return;
    if (document.querySelector("dialog[open], #note.is-open")) return;
    if (e.target instanceof Element && e.target.closest(".chart-plot")) return;    // a chart's own Escape
    backToNow({ focus: true });
  }, true);

  // put away for more than five minutes: the page comes back to now
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { hiddenAt = Date.now(); return; }
    if ((isOpen || past.on) && hiddenAt && Date.now() - hiddenAt > LEAVE_HIDDEN_MS) backToNow();
  });

  on("conn", () => paint());
  wide.addEventListener("change", () => paint());
  on("behind", () => paint());             // the live reading changed while the page shows the past
  on("snapshot", (st, info) => {
    // every way into the past and out of it turns the page (store.js): the logs follow the time shown,
    // so any "See the logs" opens the lines up to the end of the minute the page shows
    if (info?.turned) logsMoment(past.on && isNum(past.at) ? past.at + 60 : null);
    if (!past.on) paint();
  });
}
