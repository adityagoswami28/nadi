// The demo's stage: 1920 x 1080, 38 s at 60 frames a second. A calm walk through the page, for the
// top of the README.
//
// The real Nadi page runs inside two iframes (a desktop window and a phone), fed with demo data and
// moved by a virtual clock (../trailer/shim.js), exactly as in the trailer. Everything on the stage
// itself (camera, pointer, words) depends only on the frame's time, so each run gives the same film.
//
// The recorder (../trailer/record.mjs --film demo) calls window.__frame(i) for i = 0, 1, 2 ... in
// order and takes a picture after each.

import { fast, snapshot } from "/trailer/story.js";

const Q = new URLSearchParams(location.search);
const FPS = Number(Q.get("fps") || 60);
const DURATION = 38;
const PRE_S = 2.5;                       // the pages run this long before the first frame
const W = 1920, H = 1080;
const Z = Number(Q.get("z") || 2);       // how much larger the pages are laid out than they are shown
const APP_W = 1280, APP_H = 800, BAR = 34;

const $ = (sel) => document.querySelector(sel);
const clamp = (v, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, v));
const lerp = (a, b, f) => a + (b - a) * f;
const mix = (a, b, f) => (Array.isArray(a) ? a.map((v, i) => lerp(v, b[i], f)) : lerp(a, b, f));
let NOW = 0;                                                  // the time of the frame being drawn
const val = (v) => (typeof v === "function" ? v(NOW) : v);

// ------------------------------------------------------------------ easing

function bezier(x1, y1, x2, y2) {
  const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
  const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
  const sx = (t) => ((ax * t + bx) * t + cx) * t, sy = (t) => ((ay * t + by) * t + cy) * t;
  const dx = (t) => (3 * ax * t + 2 * bx) * t + cx;
  return (x) => {
    if (x <= 0) return 0;
    if (x >= 1) return 1;
    let t = x;
    for (let i = 0; i < 8; i++) { const d = dx(t); if (Math.abs(d) < 1e-6) break; t -= (sx(t) - x) / d; }
    return sy(clamp(t));
  };
}
const EASE = {
  lin: (x) => x,
  io: bezier(0.6, 0, 0.3, 1),              // a calm move with a soft start and stop
  out: bezier(0.16, 1, 0.3, 1),            // a long settle
  app: bezier(0.4, 0, 0.2, 1),             // the page's own theme reveal
  soft: bezier(0.4, 0, 0.6, 1),            // a slow drift between two holds
  hand: bezier(0.35, 0, 0.15, 1),          // a hand on a mouse: off quickly, careful at the end
  wheel: bezier(0.3, 0, 0.25, 1),          // a scroll
};
const ease = (name, x) => (EASE[name] || EASE.io)(clamp(x));

/** keys: [{ t, v, e }], sorted by t. `e` is the easing of the move that ends at that key. */
function track(keys) {
  return (t) => {
    if (t <= keys[0].t) return val(keys[0].v);
    for (let i = 1; i < keys.length; i++) {
      const k0 = keys[i - 1], k1 = keys[i];
      if (t <= k1.t) return mix(val(k0.v), val(k1.v), ease(k1.e, (t - k0.t) / (k1.t - k0.t)));
    }
    return val(keys[keys.length - 1].v);
  };
}

/** Camera keys: [{ t, f:[x,y] in the page's own pixels, at:[x,y] on the stage, s, e }]. No tilt: this is a screen. */
function camera(keys) {
  return (t) => {
    let k0 = keys[0], k1 = keys[0], f = 0;
    if (t >= keys[keys.length - 1].t) { k0 = k1 = keys[keys.length - 1]; }
    else if (t > keys[0].t) {
      for (let i = 1; i < keys.length; i++) {
        if (t <= keys[i].t) { k0 = keys[i - 1]; k1 = keys[i]; f = ease(k1.e, (t - k0.t) / (k1.t - k0.t)); break; }
      }
    }
    return {
      f: mix(val(k0.f), val(k1.f), f), at: mix(val(k0.at), val(k1.at), f),
      s: Math.exp(lerp(Math.log(k0.s), Math.log(k1.s), f)),   // even on a log scale, so a zoom does not rush
    };
  };
}

// ------------------------------------------------------------------ the made-up server

const DATA = await (await fetch("/trailer/demo-data.json")).json();
const EPOCH = DATA.epoch_ms;
const feeds = new Map();                                    // EventSource -> { win, first }
window.__TRAILER = {                                        // the name shim.js looks for
  epochMs: EPOCH,
  startMs: -PRE_S * 1000,
  register(win, es) { feeds.set(es, { win, first: true }); },
  unregister(es) { feeds.delete(es); },
  history(range) { return DATA.history[range] || { range, step_s: 2, t: [], series: {} }; },
};

function emit(s, kind) {
  for (const [es, info] of feeds) {
    const full = kind === "snapshot" || info.first;
    info.first = false;
    es.deliver(full ? "snapshot" : "tick", full ? snapshot(s, DATA.snapshot, EPOCH) : fast(s, EPOCH));
  }
}

// ------------------------------------------------------------------ the two pages

function makeApp(holder, w, h, theme) {
  return new Promise((resolve) => {
    const frame = document.createElement("iframe");
    frame.width = w; frame.height = h;
    frame.setAttribute("scrolling", "no");
    frame.src = `/app/index.html?theme=${theme}`;
    frame.addEventListener("load", async () => {
      const win = frame.contentWindow, doc = frame.contentDocument;
      await doc.fonts.ready;
      const st = doc.createElement("style");                 // no scrollbars in the picture
      st.textContent = "html{scrollbar-width:none}::-webkit-scrollbar{display:none}";
      doc.head.append(st);
      resolve({ frame, win, doc, q: (sel) => doc.querySelector(sel), rect: (sel) => doc.querySelector(sel)?.getBoundingClientRect() || null });
    });
    holder.append(frame);
  });
}

const deskEl = $("#desk"), phoneEl = $("#phone"), pointerEl = $("#pointer"), pointerArt = $("#pointer svg"), rippleEl = $("#ripple");
deskEl.style.setProperty("--z", Z);
phoneEl.style.setProperty("--z", Z);
$("#address").textContent = `${DATA.snapshot.net.tailscale.name}:10800`;
const [desk, phone] = await Promise.all([
  makeApp($("#desk .screen"), APP_W, APP_H, "dark"),
  makeApp($("#phone .screen"), 390, 844, "dark"),
]);
const apps = [desk, phone];
await document.fonts.ready;
await Promise.all(["470 35px Fraunces", "680 19px Figtree", "500 24px Figtree", "620 15px Figtree"].map((f) => document.fonts.load(f)));

const realTick = () => new Promise((r) => setTimeout(r, 0));
const realFrame = () => new Promise((r) => requestAnimationFrame(r));

// ------------------------------------------------------------------ geometry (desktop page pixels)

const at = (sel, ax = 0.5, ay = 0.5, dx = 0, dy = 0) => () => {
  const r = desk.rect(sel);
  return r ? [r.left + r.width * ax + dx, r.top + r.height * ay + dy] : [APP_W / 2, APP_H / 2];
};
const docTop = (app, sel, off = 0) => () => {
  const r = app.rect(sel);
  const max = app.doc.documentElement.scrollHeight - app.win.innerHeight;
  return r ? clamp(r.top + app.win.scrollY + off, 0, max) : 0;
};
const sheetTop = (sel, off = 0) => () => {
  const body = desk.q("#sheet-body"), r = desk.rect(sel);
  if (!body || !r) return 0;
  const max = body.scrollHeight - body.clientHeight;
  return clamp(r.top - body.getBoundingClientRect().top + body.scrollTop + off, 0, max);
};

/** A close view that never shows past the window's edges: the focus is pulled in as far as needed. */
const CENTRE = [W / 2, H / 2];
const fit = (s, want) => () => {
  const [x, y] = val(want);
  const hw = W / 2 / s, hh = H / 2 / s;
  return [
    APP_W * s <= W ? APP_W / 2 : clamp(x, hw, APP_W - hw),
    (APP_H + BAR) * s <= H ? (APP_H - BAR) / 2 : clamp(y, hh - BAR, APP_H - hh),
  ];
};
const FULL = { f: [APP_W / 2, (APP_H - BAR) / 2], at: CENTRE, s: 1.245 };

// ------------------------------------------------------------------ the script

// The made-up server: a full snapshot as the page connects, then a reading every 2 s like the real one.
// The story (../trailer/story.js): calm, a big job from 7 s to 15 s that heats the CPU, then a cool-down.
const EMITS = [[-0.5, "snapshot"]];
for (let s = 0.5; s < DURATION; s += 2) EMITS.push([s, s === 10.5 || s === 16.5 || s === 26.5 ? "snapshot" : "tick"]);

const T_TILE = 14.0, T_30D = 15.7, T_LIVE = 17.3, T_TABLE = 18.9, T_CLOSE = 22.0, T_BUSY = 25.7, T_THEME = 30.8;
const SEL = {
  tile: 'a.tile[data-vital="temperature"]',
  r30d: '#detail .seg-range .seg-btn[data-value="30d"]',
  live: '#detail .seg-range .seg-btn[data-value="live"]',
  table: "#detail .chip-btn",
  close: "#sheet-close",
  busy: '#busy-seg [data-busy="mem"]',
  door: "#doors-list > :first-child",
  theme: "#theme-toggle",
};

// what the pointer clicks, and when
const CLICKS = [
  { t: T_TILE, sel: SEL.tile },
  { t: T_30D, sel: SEL.r30d },
  { t: T_LIVE, sel: SEL.live },
  { t: T_TABLE, sel: SEL.table },
  { t: T_CLOSE, sel: SEL.close },
  { t: T_BUSY, sel: SEL.busy },
  { t: T_THEME, sel: SEL.theme },
];

// Where the pointer goes. It leaves at t0, arrives at t1, follows its target until `hold` (so a click
// lands even if the page shifted a little), then stays where it is on the screen.
const lotus = () => { const r = desk.rect("#lotus"); return { x: r.left + r.width / 2, y: r.top + r.height / 2, R: r.width / 2 }; };
const LP = (dx, dy) => () => { const l = lotus(); return [l.x + dx * l.R, l.y + dy * l.R]; };
const REST = [461, 338];                                     // the empty strip between the flower and the tiles
const OVER_PAGE = [872, 372];                             // the gutter between the two columns of sections
const POINTER_START = REST;
const MOVES = [
  { t0: 2.5, t1: 3.7, to: LP(0.7, 0.6) },                                     // to the flower
  { t0: 5.6, t1: 6.5, to: at("#ring-legend", 0.6, 0.92) },                    // the three numbers under it
  { t0: 10.1, t1: 11.1, to: at(".verdict-block", 1, 0.5, 12, 16) },           // beside the verdict
  { t0: 12.8, t1: 13.7, to: at(SEL.tile, 0.6, 0.56), hold: T_TILE },
  { t0: 14.9, t1: 15.45, to: at(SEL.r30d, 0.55, 0.6), hold: T_30D },
  { t0: 16.5, t1: 17.05, to: at(SEL.live, 0.55, 0.6), hold: T_LIVE },
  { t0: 18.1, t1: 18.65, to: at(SEL.table, 0.6, 0.6), hold: T_TABLE },
  { t0: 19.7, t1: 20.3, to: at("#sheet-body", 0.56, 0.42) },                  // over the panel, to scroll it
  { t0: 21.2, t1: 21.75, to: at(SEL.close, 0.5, 0.55), hold: T_CLOSE },
  { t0: 22.25, t1: 23.0, to: OVER_PAGE },                                     // over the page, to scroll it
  { t0: 24.95, t1: 25.45, to: at(SEL.busy, 0.55, 0.6), hold: T_BUSY },
  { t0: 26.25, t1: 26.85, to: at(SEL.door, 0.78, 0.3) },                      // the first of the ways in
  { t0: 27.55, t1: 27.95, to: OVER_PAGE },
  { t0: 29.7, t1: 30.55, to: at(SEL.theme, 0.5, 0.55), hold: T_THEME },
  { t0: 31.4, t1: 32.3, to: REST },
];

// The page's own scroll. Each stop puts a heading near the top of what the camera sees. The second
// stop shows two things at once: the programs (right) and, a little lower, the ways in (left).
const HEAD_AT = -138;
const pageScroll = track([
  { t: 22.5, v: 0 },
  { t: 23.3, v: docTop(desk, "#sec-services", HEAD_AT), e: "wheel" },
  { t: 24.3, v: docTop(desk, "#sec-services", HEAD_AT) },
  { t: 24.9, v: docTop(desk, "#sec-busy", HEAD_AT), e: "wheel" },
  { t: 27.9, v: docTop(desk, "#sec-busy", HEAD_AT) },
  { t: 28.6, v: docTop(desk, "#sec-journal", HEAD_AT), e: "wheel" },
  { t: 29.5, v: docTop(desk, "#sec-journal", HEAD_AT) },
  { t: 30.25, v: 0, e: "wheel" },
]);
const PAGE_SCROLLS = [22.5, 30.3];
const sheetScroll = track([
  { t: 20.3, v: 0 },
  { t: 21.15, v: sheetTop(".plain", -40), e: "wheel" },
]);
const SHEET_SCROLLS = [20.3, 22.2];
const PHONE_IN = 31.9;
const PHONE_SCROLL = 34.2;
const phoneScroll = track([
  { t: PHONE_SCROLL, v: 0 },
  { t: PHONE_SCROLL + 2.8, v: docTop(phone, "#vitals", -96), e: "soft" },
]);

// The camera. Close views are flush with an edge of the window, so the backdrop never shows inside them.
const FLOWER = 1.85, VERDICT = 2.0, CLOSE = 2.15;
const RIGHT = APP_W;                                         // "as far right as the window goes"
const deskCam = camera([
  { t: 0, ...FULL },
  { t: 3.0, ...FULL },
  // the flower, with the window's top edge in view
  { t: 4.1, f: fit(FLOWER, [0, 0]), at: CENTRE, s: FLOWER, e: "io" },
  { t: 10.1, f: fit(FLOWER + 0.05, [0, 0]), at: CENTRE, s: FLOWER + 0.05, e: "soft" },
  // the verdict, at the foot of the same column
  { t: 11.1, f: fit(VERDICT, [0, APP_H]), at: CENTRE, s: VERDICT, e: "io" },
  { t: 12.7, f: fit(VERDICT, [0, APP_H]), at: CENTRE, s: VERDICT },
  // a vital and its history, in the panel on the right
  { t: 13.6, f: fit(CLOSE, [RIGHT, 255]), at: CENTRE, s: CLOSE, e: "io" },
  { t: 14.95, f: fit(CLOSE, [RIGHT, 255]), at: CENTRE, s: CLOSE },
  { t: 15.5, f: fit(CLOSE, [RIGHT, 335]), at: CENTRE, s: CLOSE, e: "soft" },
  { t: 21.15, f: fit(CLOSE, [RIGHT, 335]), at: CENTRE, s: CLOSE },
  { t: 21.8, f: fit(CLOSE, [RIGHT, 255]), at: CENTRE, s: CLOSE, e: "io" },
  { t: 22.2, f: fit(CLOSE, [RIGHT, 255]), at: CENTRE, s: CLOSE },
  // the rest of the page
  { t: 23.0, f: fit(CLOSE, [RIGHT, 366]), at: CENTRE, s: CLOSE, e: "io" },
  { t: 29.5, f: fit(CLOSE, [RIGHT, 366]), at: CENTRE, s: CLOSE },
  // light and dark
  { t: 30.3, ...FULL, e: "io" },
  { t: PHONE_IN, ...FULL },
  // and on a phone
  { t: PHONE_IN + 1.2, f: FULL.f, at: [690, 506], s: 1.0, e: "io" },
]);
const phoneCam = camera([
  { t: PHONE_IN, f: [195, 422], at: [2260, 560], s: 1.0 },
  { t: PHONE_IN + 1.3, f: [195, 422], at: [1630, 510], s: 1.0, e: "out" },
]);

// side: where the block sits ("centre" by default). It goes where the picture has room for it.
const CAPS = [
  { t0: 0.6, t1: 3.3, kicker: "Nadi", text: "A health page for a home server" },
  { t0: 4.2, t1: 7.0, side: "right", kicker: "The flower", text: "One petal for each CPU thread. Three arcs: memory, storage, battery" },
  { t0: 7.6, t1: 10.3, side: "right", kicker: "Under load", text: "A big job starts: the petals fill and the centre warms" },
  { t0: 11.0, t1: 13.2, side: "right", kicker: "The verdict", text: "One sentence says how the server is" },
  { t0: 14.5, t1: 18.5, side: "left", kicker: "History", text: "Every vital keeps its history, from 5 minutes to 30 days" },
  { t0: 18.9, t1: 20.2, side: "left", kicker: "History", text: "As a chart or as a table" },
  { t0: 20.6, t1: 22.1, side: "left", kicker: "Explained", text: "Each reading comes with a note in plain words" },
  { t0: 23.0, t1: 24.5, kicker: "Services and jobs", text: "What is running, and what ran overnight" },
  { t0: 24.9, t1: 26.4, side: "right", kicker: "Programs", text: "What is busy right now, by CPU or by memory" },
  { t0: 26.8, t1: 28.0, side: "right", kicker: "Ways in", text: "Every door into the server, checked" },
  { t0: 28.5, t1: 29.7, side: "right", kicker: "Journal", text: "What happened, and when" },
  { t0: 31.1, t1: 32.5, kicker: "Light and dark", text: "Follows the system, or one click" },
  { t0: 33.0, t1: 35.1, kicker: "Phone", text: "The same page, laid out for a phone" },
  { t0: 35.5, t1: DURATION + 1, kicker: "Under the hood", text: "Read-only. Python standard library, no build step" },
];
// the standing "demo data" note sits bottom left, and moves to the top while the words are down there
const NOTE_HIGH = [14.0, 22.4];

// ------------------------------------------------------------------ words

function words(el, text) {
  return text.split(" ").map((w, i, all) => {
    const s = document.createElement("span");
    s.className = "w";
    s.textContent = w + (i < all.length - 1 ? " " : "");
    el.append(s);
    return s;
  });
}
const capsBox = $("#caps");
for (const c of CAPS) {
  const el = document.createElement("div");
  el.className = "cap " + (c.side || "centre");
  const k = document.createElement("span"); k.className = "kicker"; k.textContent = c.kicker;
  const line = document.createElement("span"); line.className = "line";
  el.append(k, line);
  c.ws = words(line, c.text);
  c.el = el;
  capsBox.append(el);
}

function renderCaps(t) {
  for (const c of CAPS) {
    if (t < c.t0 || t > c.t1) { if (c.shown) { c.el.style.visibility = "hidden"; c.shown = false; } continue; }
    c.shown = true;
    const inn = ease("out", (t - c.t0) / 0.5), out = ease("io", (t - (c.t1 - 0.3)) / 0.3);
    c.el.style.visibility = "visible";
    c.el.style.opacity = (clamp(inn * 1.4) * (1 - out)).toFixed(3);
    c.el.style.transform = `${c.side ? "" : "translateX(-50%) "}translateY(${(14 * (1 - inn) + 8 * out).toFixed(2)}px)`;
    c.ws.forEach((w, i) => {
      const f = ease("out", (t - c.t0 - 0.08 - i * 0.035) / 0.5);
      w.style.opacity = clamp(f * 1.6).toFixed(3);
      w.style.transform = `translateY(${(10 * (1 - f)).toFixed(2)}px)`;
    });
  }
}

// ------------------------------------------------------------------ the pointer

let pointerAt = POINTER_START.slice();
function pointer(t) {
  let cur = POINTER_START;
  for (const m of MOVES) {
    if (t < m.t0) break;
    if (!m.from) m.from = cur.slice();
    const hold = m.hold ?? m.t1;
    if (t >= hold) { if (!m.end) m.end = val(m.to).slice(); cur = m.end; continue; }
    const to = val(m.to);
    if (t >= m.t1) { cur = to; continue; }
    const f = ease("hand", (t - m.t0) / (m.t1 - m.t0));
    // a hand does not draw a ruler line: bow the path a little, across its direction
    const dx = to[0] - m.from[0], dy = to[1] - m.from[1];
    const bow = 0.07 * Math.sin(Math.PI * f);
    cur = [lerp(m.from[0], to[0], f) - dy * bow, lerp(m.from[1], to[1], f) + dx * bow];
  }
  return cur;
}

function renderPointer(t, light) {
  pointerAt = pointer(t);
  let press = 1, ring = 0, ringOp = 0;
  for (const c of CLICKS) {
    const d = t - c.t;
    if (d < -0.1 || d > 0.5) continue;
    if (d < 0) press = lerp(1, 0.86, ease("io", (d + 0.1) / 0.1));
    else press = lerp(0.86, 1, ease("out", d / 0.22));
    if (d >= 0) { const f = ease("out", d / 0.45); ring = lerp(0.35, 1.25, f); ringOp = 1 - f; }
  }
  const x = pointerAt[0] * Z, y = (pointerAt[1] + BAR) * Z;
  pointerEl.style.transform = `translate(${x.toFixed(2)}px,${y.toFixed(2)}px)`;
  pointerArt.style.transform = `scale(${press.toFixed(3)})`;
  rippleEl.style.transform = `translate(${x.toFixed(2)}px,${y.toFixed(2)}px) scale(${ring.toFixed(3)})`;
  rippleEl.style.opacity = ringOp.toFixed(3);
  rippleEl.style.setProperty("--ring", light ? "rgba(30, 24, 18, .7)" : "rgba(255, 255, 255, .85)");
  rippleEl.style.setProperty("--ring-fill", light ? "rgba(30, 24, 18, .12)" : "rgba(255, 255, 255, .16)");
}

// ------------------------------------------------------------------ one frame

const bgLight = $("#bg-light"), hud = $("#hud"), noteLow = $("#note-low"), noteHigh = $("#note-high");
if (Q.has("hud")) hud.style.display = "block";
const rgba = (a, b, f) => { const c = mix(a, b, f); return `rgba(${c.slice(0, 3).map((v) => Math.round(v)).join(",")},${c[3].toFixed(3)})`; };
const SKIN = {                                               // the window's frame: night, paper
  "--bar": [[21, 23, 45, 1], [236, 228, 212, 1]],
  "--bar-line": [[255, 255, 255, 0.07], [60, 45, 20, 0.12]],
  "--dot": [[58, 61, 99, 1], [205, 195, 172, 1]],
  "--field": [[255, 255, 255, 0.07], [60, 45, 20, 0.08]],
  "--field-ink": [[226, 226, 244, 0.72], [60, 50, 36, 0.78]],
  "--edge": [[255, 255, 255, 0.14], [60, 45, 20, 0.2]],
  "--sh1": [[0, 0, 0, 0.7], [40, 28, 10, 0.34]],
  "--sh2": [[0, 0, 0, 0.5], [40, 28, 10, 0.22]],
};

function place(el, cam, bar) {
  el.style.transform = `translate(${cam.at[0].toFixed(2)}px,${cam.at[1].toFixed(2)}px) scale(${(cam.s / Z).toFixed(5)}) translate(${(-cam.f[0] * Z).toFixed(2)}px,${(-(cam.f[1] + bar) * Z).toFixed(2)}px)`;
}
const project = (cam, p) => [cam.at[0] + (p[0] - cam.f[0]) * cam.s, cam.at[1] + (p[1] - cam.f[1]) * cam.s];

let revealAt = [1700, 80], revealFar = 1500;
const trace = window.__trace = [];                          // where the pointer was on the stage, frame by frame (for checks)
function render(t) {
  NOW = t;
  const dc = deskCam(t);
  // The theme switch. The page reveals its new theme in a circle from the button; the stage carries the
  // same circle (same centre, same size on screen) across the backdrop behind the window.
  const u = (t - T_THEME - 2 / FPS) / 0.62;
  const reveal = ease("app", u);
  if (t < T_THEME + 0.05) {
    const r = desk.rect(SEL.theme);
    if (r) {
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      revealAt = project(dc, [x, y]);
      revealFar = Math.hypot(Math.max(x, APP_W - x), Math.max(y, APP_H - y)) * dc.s;
    }
  }
  const more = clamp((u - 0.5) / 0.8);
  const radius = u <= 0 ? 0 : revealFar * reveal + 500 * more * more * (3 - 2 * more);
  bgLight.style.clipPath = `circle(${radius.toFixed(1)}px at ${revealAt[0].toFixed(1)}px ${revealAt[1].toFixed(1)}px)`;
  const skin = ease("io", u / 0.4);                           // the button sits in the top corner: the frame turns first
  for (const [name, [a, b]] of Object.entries(SKIN)) { deskEl.style.setProperty(name, rgba(a, b, skin)); if (name.startsWith("--sh")) phoneEl.style.setProperty(name, rgba(a, b, skin)); }

  place(deskEl, dc, BAR);
  if (t < PHONE_IN) phoneEl.style.visibility = "hidden";
  else { phoneEl.style.visibility = "visible"; place(phoneEl, phoneCam(t), 0); }

  renderPointer(t, reveal > 0.5);
  const seen = project(dc, pointerAt);
  trace[Math.round(t * FPS)] = [Math.round(seen[0]), Math.round(seen[1])];
  renderCaps(t);
  const high = clamp((t - NOTE_HIGH[0]) / 0.4) * (1 - clamp((t - NOTE_HIGH[1]) / 0.4));
  noteHigh.style.opacity = high.toFixed(3);
  noteLow.style.opacity = (1 - high).toFixed(3);
  if (hud.style.display === "block") hud.textContent = t.toFixed(2) + " s";
}

const actions = [
  ...EMITS.map(([t, kind]) => ({ t, run: () => emit(t, kind) })),
  ...CLICKS.map((c) => ({ t: c.t, run: () => desk.q(c.sel)?.click() })),
  // the phone is off stage at the switch: it changes theme with the desktop, unseen
  { t: T_THEME, run: () => phone.q(SEL.theme)?.click() },
].sort((a, b) => a.t - b.t);

function scrolls(t) {
  NOW = t;
  if (t >= PAGE_SCROLLS[0] && t <= PAGE_SCROLLS[1]) { const y = pageScroll(t); if (Math.abs(desk.win.scrollY - y) > 0.01) desk.win.scrollTo(0, y); }
  const body = desk.q("#sheet-body");
  if (body && t >= SHEET_SCROLLS[0] && t <= SHEET_SCROLLS[1]) body.scrollTop = sheetScroll(t);
  if (t >= PHONE_SCROLL) { const y = phoneScroll(t); if (Math.abs(phone.win.scrollY - y) > 0.01) phone.win.scrollTo(0, y); }
}

async function settle() {
  await realTick();
  await realFrame();
  await realTick();
  for (const app of apps) app.win.__vt.sweep();
  await realFrame();
  await realFrame();
}

let expected = 0;
window.__frame = async (i) => {
  if (i !== expected) throw new Error(`frames must come in order: wanted ${expected}, got ${i}`);
  expected = i + 1;
  const t = i / FPS;
  for (const a of actions) if (!a.done && a.t <= t + 1e-9) { a.done = true; a.run(); }
  scrolls(t);
  for (const app of apps) app.win.__vt.step(1000 / FPS);
  render(t);
  await settle();
  render(t);                                   // geometry may have moved while the page settled
  return t;
};

// run the pages up to the first frame
const PRE_FPS = 60;
for (let i = 0; i < PRE_S * PRE_FPS; i++) {
  const t = -PRE_S + i / PRE_FPS;
  for (const a of actions) if (!a.done && a.t <= t + 1e-9) { a.done = true; a.run(); }
  for (const app of apps) app.win.__vt.step(1000 / PRE_FPS);
  if (i % 6 === 0 || t > -0.6) await settle();
}
render(0);
await settle();

window.__info = { fps: FPS, frames: Math.round(FPS * DURATION), width: W, height: H };
window.__ready = true;

// Open the stage in a browser with ?play to watch it run (slower than real time, but in order).
if (Q.has("play")) {
  for (let i = 0; i < FPS * DURATION; i++) await window.__frame(i);
}
