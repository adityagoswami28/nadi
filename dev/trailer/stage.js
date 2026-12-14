// The trailer's stage: 1080 x 1920, 30 s at 60 frames a second.
//
// The real Nadi page runs inside two iframes (a phone and a desktop window), fed with demo data and
// moved by a virtual clock (shim.js). Everything on the stage itself (camera, words, backdrop) is a
// pure function of the frame's time, so each frame comes out the same on every run.
//
// The recorder calls window.__frame(i) for i = 0, 1, 2 ... in order and takes a picture after each.

import { fast, snapshot } from "./story.js";

const FPS = 60;
const DURATION = 30;
const PRE_S = 2.5;                       // the page runs this long before the first frame
const W = 1080, H = 1920;
// The browser paints a 3D-tilted iframe at its layout size and stretches it, which is soft when the
// camera is close. So each device is laid out ZOOM times larger (CSS zoom) and scaled back down.
const ZOOM = { phone: Number(new URLSearchParams(location.search).get("zp") || 4), desk: 1 };
const Q = new URLSearchParams(location.search);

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
  io: bezier(0.65, 0, 0.35, 1),            // a calm move with a soft start and stop
  glide: bezier(0.45, 0.05, 0.2, 1),       // leaves quickly, lands slowly
  out: bezier(0.16, 1, 0.3, 1),            // a long settle
  whip: bezier(0.7, 0, 0.15, 1),
  inn: bezier(0.5, 0, 0.9, 0.5),
  app: bezier(0.4, 0, 0.2, 1),             // the page's own theme reveal
  soft: bezier(0.4, 0, 0.6, 1),            // a slow drift between two holds
  settle: bezier(0.25, 0.46, 0.45, 0.94),  // keeps moving almost to the end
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

/** Camera keys: [{ t, f:[x,y] in the device's own pixels, at:[x,y] on the stage, s, r:[rx,ry,rz], e }]. */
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
      // scale moves evenly on a log scale, so a long zoom does not rush at one end
      s: Math.exp(lerp(Math.log(k0.s), Math.log(k1.s), f)), r: mix(k0.r, k1.r, f),
      o: lerp(k0.o ?? 1, k1.o ?? 1, f),
    };
  };
}

// ------------------------------------------------------------------ the made-up server

const DATA = await (await fetch("demo-data.json")).json();
const EPOCH = DATA.epoch_ms;
const feeds = new Map();                                    // EventSource -> { win, first }
window.__TRAILER = {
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
      // hide the scrollbar: a phone shows none
      const st = doc.createElement("style");
      st.textContent = "html{scrollbar-width:none}::-webkit-scrollbar{display:none}";
      doc.head.append(st);
      resolve({ frame, win, doc, q: (sel) => doc.querySelector(sel), rect: (sel) => doc.querySelector(sel)?.getBoundingClientRect() || null });
    });
    holder.append(frame);
  });
}

const phoneEl = $("#phone"), deskEl = $("#desk"), tapEl = $("#tap");
phoneEl.style.setProperty("--z", ZOOM.phone);
deskEl.style.setProperty("--z", ZOOM.desk);
const [phone, desk] = await Promise.all([
  makeApp($("#phone .screen"), 390, 844, "dark"),
  makeApp($("#desk .screen"), 1280, 820, "dark"),
]);
const apps = [phone, desk];
await document.fonts.ready;
await Promise.all(["480 66px Fraunces", "520 168px Fraunces", "650 27px Figtree", "450 42px Figtree"].map((f) => document.fonts.load(f)));

const realTick = () => new Promise((r) => setTimeout(r, 0));
const realFrame = () => new Promise((r) => requestAnimationFrame(r));

// ------------------------------------------------------------------ geometry (phone pixels)

const lotus = () => { const r = phone.rect("#lotus"); return { x: r.left + r.width / 2, y: r.top + r.height / 2, R: r.width / 2 }; };
const LP = (dx, dy) => () => { const l = lotus(); return [l.x + dx * l.R, l.y + dy * l.R]; };
const at = (sel, ax = 0.5, ay = 0.5, dx = 0, dy = 0) => () => {
  const r = phone.rect(sel);
  return r ? [r.left + r.width * ax + dx, r.top + r.height * ay + dy] : [195, 422];
};
const docTop = (sel, off = 0) => () => { const r = phone.rect(sel); return r ? Math.max(0, r.top + phone.win.scrollY + off) : 0; };
const sheetTop = (sel, off = 0) => () => {
  const body = phone.q("#sheet-body"), r = phone.rect(sel);
  if (!body || !r) return 0;
  const max = body.scrollHeight - body.clientHeight;
  return clamp(r.top - body.getBoundingClientRect().top + body.scrollTop + off, 0, max);
};

// ------------------------------------------------------------------ the script
//
// Everything sits on a half-second grid, so the sound (audio.py) can land on the same beats.

// When the made-up server speaks: a full snapshot when the page connects (half a second before the
// first frame, so the flower is opening as the video starts), then a tick every 2 s like the real one.
const EMITS = [[-0.5, "snapshot"], [0.5, "tick"], [2.5, "tick"], [4.5, "tick"], [6.5, "tick"], [8.5, "tick"], [10.5, "snapshot"],
  [12.5, "tick"], [14.5, "tick"], [16.5, "snapshot"], [18.5, "tick"], [20.5, "tick"], [22.5, "tick"], [24.5, "tick"],
  [26.5, "snapshot"], [28.5, "tick"]];

const T_TILE = 14.0, T_30D = 15.5, T_LIVE = 16.5, T_CLOSE = 19.0, T_THEME = 24.5;

const TAPS = [
  { t: T_TILE, sel: 'a.tile[data-vital="temperature"]', quick: true },   // the sheet rises over the spot at once
  { t: T_30D, sel: '.seg-range .seg-btn[data-value="30d"]' },
  { t: T_LIVE, sel: '.seg-range .seg-btn[data-value="live"]' },
  { t: T_CLOSE, sel: "#sheet-close", unseen: true },        // the button is out of frame by then
  { t: T_THEME, sel: "#theme-toggle" },
];

// arrive at a section on the beat, then keep drifting a little
const stop = (sel, t) => [
  { t, v: docTop(sel, -78), e: "glide" },
  { t: t + 0.45, v: docTop(sel, -44), e: "soft" },
];
const pageKeys = [
  { t: 12.8, v: 0 },
  { t: 13.5, v: docTop("#vitals", -128), e: "io" },
  { t: 19.45, v: docTop("#vitals", -128) },
  ...stop("#sec-services", 20.0),
  ...stop("#sec-doors", 21.0),
  ...stop("#sec-night", 22.0),
  ...stop("#sec-journal", 23.0),
  { t: 23.9, v: docTop("#sec-journal", -30), e: "soft" },
  { t: 24.45, v: 0, e: "whip" },
];
const pageScroll = track(pageKeys);

const sheetScroll = track([
  { t: 17.5, v: 0 },
  { t: 18.3, v: sheetTop(".plain", -18), e: "io" },
  { t: 19.1, v: sheetTop(".plain", 8), e: "soft" },
]);

// The sweep round the flower: from the top petal clockwise to the three numbers under it.
const SWEEP = [6.3, 8.2];
const sweep = (t) => {
  const f = ease("io", (t - SWEEP[0]) / (SWEEP[1] - SWEEP[0]));
  const a = lerp(12, 180, f) * Math.PI / 180, r = lerp(0.5, 1.0, f);
  const l = lotus();
  return [l.x + Math.sin(a) * r * l.R * (1 - 0.25 * f), l.y - Math.cos(a) * r * l.R];
};

const C = [540, 640];                                        // where the eye rests on the stage
const VB = (dy) => at(".verdict-block", 0.5, 0, 0, dy);
const phoneCam = camera([
  // 1. the pulse: out of the centre of the flower as it opens
  { t: 0, f: LP(0, 0), at: [540, 900], s: 5.4, r: [15, -19, -7] },
  { t: 3.95, f: LP(0, 0.04), at: [540, 700], s: 2.72, r: [4, -6, 0], e: "settle" },
  // 2. one petal, then round the arcs to the three numbers
  { t: 4.0, f: LP(0, 0.04), at: [540, 700], s: 2.72, r: [4, -6, 0] },
  { t: 4.9, f: LP(0.1, -0.5), at: [540, 690], s: 4.4, r: [7, 8, 2.5], e: "io" },
  { t: 6.3, f: sweep, at: [540, 690], s: 4.25, r: [6, 10, 3], e: "soft" },
  { t: 8.2, f: sweep, at: [540, 800], s: 3.05, r: [9, -3, 0], e: "io" },
  // 3. a job starts: the whole reading, then the verdict
  { t: 9.0, f: VB(-150), at: [540, 640], s: 2.14, r: [3, 5, 0], e: "io" },
  { t: 10.5, f: VB(-146), at: [540, 640], s: 2.2, r: [3, 2, 0], e: "soft" },
  { t: 11.3, f: VB(70), at: [540, 760], s: 2.6, r: [5, -6, -1], e: "io" },
  { t: 12.8, f: VB(74), at: [540, 760], s: 2.68, r: [5, -8, -1], e: "soft" },
  // 4. a vital and its history
  { t: 13.6, f: [195, 400], at: C, s: 2.2, r: [4, 5, 0], e: "io" },
  { t: 14.15, f: [195, 400], at: C, s: 2.2, r: [4, 5, 0] },
  { t: 14.95, f: [195, 388], at: C, s: 2.05, r: [3, -5, 0], e: "io" },
  { t: 17.4, f: [195, 394], at: C, s: 2.12, r: [3, -7, 0], e: "soft" },
  { t: 18.3, f: [195, 420], at: [540, 650], s: 2.2, r: [4, 4, 0], e: "io" },
  { t: 19.1, f: [195, 420], at: [540, 650], s: 2.22, r: [4, 5, 0], e: "soft" },
  // 5. the rest of the page
  { t: 19.95, f: [195, 318], at: C, s: 2.2, r: [4, -5, 0], e: "io" },
  { t: 21.0, f: [195, 318], at: C, s: 2.2, r: [4, 5, 0], e: "io" },
  { t: 22.0, f: [195, 318], at: C, s: 2.2, r: [4, -5, 0], e: "io" },
  { t: 23.0, f: [195, 318], at: C, s: 2.2, r: [4, 5, 0], e: "io" },
  { t: 23.9, f: [195, 318], at: C, s: 2.2, r: [4, 4, 0], e: "soft" },
  // 6. light and dark, phone and desktop
  { t: 24.5, f: [195, 422], at: [540, 668], s: 1.46, r: [3, -9, 0], e: "io" },
  { t: 25.2, f: [195, 422], at: [540, 668], s: 1.5, r: [3, -5, 0], e: "soft" },
  { t: 26.1, f: [195, 422], at: [790, 884], s: 1.0, r: [2, -13, 0], e: "io" },
  { t: 27.2, f: [195, 422], at: [784, 876], s: 1.02, r: [2, -11, 0], e: "soft" },
  // 7. the last word: back to the flower
  { t: 28.1, f: LP(0, 0.02), at: [540, 505], s: 2.78, r: [3, -4, 0], e: "io" },
  { t: 30, f: LP(0, 0.02), at: [540, 500], s: 2.86, r: [2, 2, 0], e: "soft" },
]);

const DESK = [25.2, 27.85];                                   // the desktop window is on stage only between these
const deskCam = camera([
  { t: 25.2, f: [640, 426], at: [-600, 470], s: 0.62, r: [4, 30, -2] },
  { t: 26.1, f: [640, 426], at: [512, 592], s: 0.77, r: [3, 9, 0], e: "out" },
  { t: 27.2, f: [640, 426], at: [518, 588], s: 0.785, r: [3, 7, 0], e: "soft" },
  { t: 27.85, f: [640, 426], at: [-640, 380], s: 0.66, r: [6, 26, -3], e: "inn" },
]);

const shelfTop = track([
  { t: 0, v: 1640 }, { t: 1.15, v: 1180, e: "io" }, { t: 24.0, v: 1180 }, { t: 24.5, v: 1560, e: "io" }, { t: 27.2, v: 1560 }, { t: 28.0, v: 906, e: "io" },
]);

const CAPS = [
  { t0: 1.0, t1: 3.9, title: "Nadi", sub: "A health page for a home server" },
  { t0: 4.0, t1: 6.2, kicker: "The petals", text: "One petal for each CPU thread" },
  { t0: 6.5, t1: 8.3, kicker: "The arcs", text: "Memory, storage and battery" },
  { t0: 8.5, t1: 10.45, kicker: "Under load", text: "The centre breathes faster and glows warmer" },
  { t0: 11.0, t1: 13.1, kicker: "The verdict", text: "One sentence says how the server is" },
  { t0: 13.5, t1: 17.3, kicker: "History", text: "Every vital, from the last 5 minutes to 30 days" },
  { t0: 17.5, t1: 19.1, kicker: "Explained", text: "Each reading comes with a note in plain words" },
  { t0: 19.75, t1: 20.6, kicker: "Services", text: "What is running" },
  { t0: 20.75, t1: 21.6, kicker: "Ways in", text: "Every door, checked" },
  { t0: 21.75, t1: 22.6, kicker: "Night shift", text: "Backups and updates" },
  { t0: 22.75, t1: 23.8, kicker: "Journal", text: "What happened, and when" },
  { t0: 25.5, t1: 27.2, kicker: "Light and dark", text: "Phone first, desktop too" },
];

const END = {
  t0: 27.8,
  name: "Nadi", deva: "नाड़ी", sub: "Sanskrit for pulse. A health page for a home server.",
  facts: [
    ["Backend", "Python standard library"],
    ["Page", "No framework, no build step"],
    ["Readings", "Every 2 seconds, 90 days kept"],
    ["Footprint", "About 30 MB, under 1% CPU"],
    ["Access", "Read-only, private network"],
  ],
  foot: "SHOWN WITH DEMO DATA",
};

// ------------------------------------------------------------------ words

const INK = { dark: [240, 237, 247], light: [43, 37, 32] };
const INK2 = { dark: [176, 175, 205], light: [96, 86, 74] };
const ACCENT = { dark: [111, 211, 227], light: [8, 116, 138] };
const rgb = (c, a = 1) => `rgba(${c.map((v) => Math.round(v)).join(",")},${a})`;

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
  el.className = "cap" + (c.title ? " title" : "");
  el.style.visibility = "hidden";
  if (c.title) {
    const name = document.createElement("div"); name.className = "name";
    const sub = document.createElement("div"); sub.className = "sub";
    el.append(name, sub);
    c.parts = [{ el: name, ws: [...c.title].map((ch) => { const s = document.createElement("span"); s.className = "w"; s.textContent = ch; name.append(s); return s; }), step: 0.07, rise: 60, at: 0 },
      { el: sub, ws: words(sub, c.sub), step: 0.045, rise: 22, at: 0.5 }];
    c.subEl = sub;
  } else {
    const k = document.createElement("div"); k.className = "kicker"; k.textContent = c.kicker;
    const line = document.createElement("div"); line.className = "line";
    el.append(k, line);
    c.kEl = k;
    c.parts = [{ el: line, ws: words(line, c.text), step: 0.05, rise: 30, at: 0.1 }];
  }
  c.el = el;
  capsBox.append(el);
}

const endEl = $("#end");
{
  const name = document.createElement("div"); name.className = "name";
  const n = document.createElement("span"); n.textContent = END.name;
  const d = document.createElement("span"); d.className = "deva"; d.textContent = END.deva; d.lang = "sa";
  name.append(n, d);
  const sub = document.createElement("div"); sub.className = "sub"; sub.textContent = END.sub;
  const ul = document.createElement("ul");
  const lis = END.facts.map(([a, b]) => {
    const li = document.createElement("li");
    const x = document.createElement("span"); x.textContent = a;
    const y = document.createElement("span"); y.textContent = b;
    li.append(x, y); ul.append(li);
    return { li, x };
  });
  const foot = document.createElement("div"); foot.className = "foot"; foot.textContent = END.foot;
  endEl.append(name, sub, ul, foot);
  endEl.style.visibility = "hidden";
  END.els = { name, d, sub, ul, lis, foot };
}

function renderCaps(t, themeMix) {
  const th = themeMix > 0.5 ? "light" : "dark";
  for (const c of CAPS) {
    if (t < c.t0 || t > c.t1) { if (c.shown) { c.el.style.visibility = "hidden"; c.shown = false; } continue; }
    c.shown = true;
    const out = ease("io", (t - (c.t1 - 0.3)) / 0.3);
    c.el.style.visibility = "visible";
    c.el.style.opacity = (1 - out).toFixed(3);
    c.el.style.transform = `translate3d(0,${(-16 * out).toFixed(2)}px,0)`;
    c.el.style.color = rgb(INK[th]);
    if (c.kEl) {
      const k = ease("out", (t - c.t0) / 0.5);
      c.kEl.style.color = rgb(ACCENT[th]);
      c.kEl.style.opacity = k.toFixed(3);
      c.kEl.style.transform = `translate3d(${(-18 * (1 - k)).toFixed(2)}px,0,0)`;
    }
    if (c.subEl) c.subEl.style.color = rgb(INK2[th]);
    for (const p of c.parts) {
      p.ws.forEach((w, i) => {
        const f = ease("out", (t - c.t0 - p.at - i * p.step) / 0.62);
        w.style.opacity = clamp(f * 1.6).toFixed(3);
        w.style.transform = `translate3d(0,${(p.rise * (1 - f)).toFixed(2)}px,0)`;
      });
    }
  }
}

function renderEnd(t) {
  if (t < END.t0) return;
  const e = END.els, th = "light";
  endEl.style.visibility = "visible";
  endEl.style.color = rgb(INK[th]);
  const show = (el, t0, rise = 26, dur = 0.7) => {
    const f = ease("out", (t - t0) / dur);
    el.style.opacity = clamp(f * 1.5).toFixed(3);
    el.style.transform = `translate3d(0,${(rise * (1 - f)).toFixed(2)}px,0)`;
  };
  show(e.name, END.t0, 54, 0.8);
  e.d.style.color = rgb(ACCENT[th]);
  show(e.sub, END.t0 + 0.22);
  e.sub.style.color = rgb(INK2[th]);
  const line = ease("io", (t - END.t0 - 0.35) / 0.7);
  e.ul.style.borderTopColor = rgb(INK[th], 0.55 * line);
  e.lis.forEach(({ li, x }, i) => {
    show(li, END.t0 + 0.4 + i * 0.11, 20, 0.6);
    li.style.borderBottomColor = rgb(INK[th], 0.16);
    x.style.color = rgb(INK2[th]);
  });
  show(e.foot, END.t0 + 1.1, 10, 0.6);
  e.foot.style.color = rgb(INK2[th], 0.85);
}

// ------------------------------------------------------------------ one frame

const bgLight = $("#bg-light"), glow = $("#glow"), shelfDark = $("#shelf-dark"), shelfLight = $("#shelf-light"), topShade = $("#top-shade");
const hud = $("#hud");
if (Q.has("hud")) hud.style.display = "block";

let orb = [47, 176, 198];
let revealAt = [900, 120];

function place(el, cam, t, k = 1, z = 1) {
  // a camera that never quite stands still
  const rx = cam.r[0] + 1.1 * Math.sin(t * 0.83 + 0.4) * k;
  const ry = cam.r[1] + 2.3 * Math.sin(t * 0.61 + 1.3) * k;
  const rz = cam.r[2] + 0.45 * Math.sin(t * 0.47 + 2.1) * k;
  const x = cam.at[0] + 8 * Math.sin(t * 0.52) * k, y = cam.at[1] + 10 * Math.cos(t * 0.44) * k;
  el.style.transform = `translate3d(${x.toFixed(2)}px,${y.toFixed(2)}px,0) rotateX(${rx.toFixed(3)}deg) rotateY(${ry.toFixed(3)}deg) rotateZ(${rz.toFixed(3)}deg) scale(${(cam.s / z).toFixed(5)}) translate(${(-cam.f[0] * z).toFixed(2)}px,${(-cam.f[1] * z).toFixed(2)}px)`;
}

function renderTap(t) {
  let shown = false;
  for (const tap of TAPS) {
    const d = t - tap.t;
    const fade = tap.quick ? 0.06 : 0.21;
    if (tap.unseen || d < -0.36 || d > 0.09 + fade) continue;
    if (d <= 0 || !tap.at) {                    // follow the target until the finger lands, then stay put
      const r = phone.rect(tap.sel);
      if (r) tap.at = [r.left + r.width / 2, r.top + r.height / 2];
    }
    if (!tap.at) continue;
    shown = true;
    const [x, y] = tap.at;
    let scale, op;
    if (d < 0) { const f = ease("out", (d + 0.36) / 0.3); scale = lerp(1.7, 1, f); op = f; }
    else if (d < 0.09) { scale = lerp(1, 0.78, d / 0.09); op = 1; }
    else { const f = ease("out", (d - 0.09) / fade); scale = lerp(0.78, 1.7, f); op = 1 - f; }
    tapEl.style.transform = `translate(${(x * ZOOM.phone).toFixed(2)}px,${(y * ZOOM.phone).toFixed(2)}px) scale(${scale.toFixed(3)})`;
    tapEl.style.opacity = op.toFixed(3);
  }
  if (!shown) tapEl.style.opacity = "0";
}

function render(t) {
  NOW = t;
  // The theme switch. The page reveals its new theme in a circle from the button; the stage draws the
  // same circle behind the phone (same centre, same size on screen), then carries on to the corners.
  const u = (t - T_THEME - 2 / FPS) / 0.62;
  const reveal = ease("app", u);
  const themeMix = reveal;
  if (t >= T_THEME - 0.05 && t < T_THEME + 0.1) {
    const r = tapEl.getBoundingClientRect();
    if (r.width) revealAt = [r.left + r.width / 2, r.top + r.height / 2];
  }
  const far = Math.hypot(350, 824) * phoneCam(t).s;          // the page's own circle, in stage pixels
  const sm = clamp((u - 0.5) / 0.8); 
  const radius = u <= 0 ? 0 : far * reveal + 1100 * sm * sm * (3 - 2 * sm);
  bgLight.style.clipPath = `circle(${radius.toFixed(1)}px at ${revealAt[0].toFixed(1)}px ${revealAt[1].toFixed(1)}px)`;
  const revealDone = u > 1.35;
  tapEl.classList.toggle("on-light", themeMix > 0.5);

  // the backdrop glows in the colour of the flower's centre
  const want = /rgb\((\d+)[ ,]+(\d+)[ ,]+(\d+)\)/.exec(phone.q("#lotus-wrap")?.style.getPropertyValue("--orb") || "");
  if (want) orb = orb.map((v, i) => v + (Number(want[i + 1]) - v) * 0.045);
  glow.style.background = `radial-gradient(900px 900px at 540px 700px, ${rgb(orb, 0.42)} 0%, ${rgb(orb, 0.13)} 42%, ${rgb(orb, 0)} 72%)`;
  glow.style.opacity = revealDone ? "0" : "0.6";             // it sits under the light backdrop

  const st = shelfTop(t);
  shelfDark.style.top = shelfLight.style.top = st.toFixed(1) + "px";
  shelfDark.style.opacity = revealDone ? "0" : "1";
  // the night shelf is cut away inside the circle, or its soft edge shows through the paper one as a grey band
  const hole = u > 0 && !revealDone
    ? `radial-gradient(circle at ${revealAt[0].toFixed(1)}px ${(revealAt[1] - st).toFixed(1)}px, transparent ${radius.toFixed(1)}px, #000 ${(radius + 1).toFixed(1)}px)`
    : "none";
  shelfDark.style.maskImage = shelfDark.style.webkitMaskImage = hole;
  shelfLight.style.opacity = u > 0 ? "1" : "0";
  shelfLight.style.clipPath = revealDone ? "none" : `circle(${radius.toFixed(1)}px at ${revealAt[0].toFixed(1)}px ${(revealAt[1] - st).toFixed(1)}px)`;
  topShade.style.opacity = (1 - clamp(u / 0.3)).toFixed(3);

  // on paper a shadow is softer than at night
  phoneEl.style.setProperty("--sh1", `rgba(0,0,0,${lerp(0.7, 0.26, themeMix).toFixed(3)})`);
  phoneEl.style.setProperty("--sh2", `rgba(0,0,0,${lerp(0.5, 0.2, themeMix).toFixed(3)})`);
  place(phoneEl, phoneCam(t), t, 1, ZOOM.phone);
  if (t < DESK[0] || t > DESK[1]) deskEl.style.visibility = "hidden";
  else { deskEl.style.visibility = "visible"; place(deskEl, deskCam(t), t, 0.8, ZOOM.desk); }

  renderTap(t);
  // under the end card the row of numbers below the flower would show through as a ghost: let it go first
  const legend = phone.q("#ring-legend");
  if (legend) { legend.style.transition = "none"; legend.style.opacity = (1 - clamp((t - 27.7) / 0.4)).toFixed(3); }
  renderCaps(t, themeMix);
  renderEnd(t);
  if (hud.style.display === "block") hud.textContent = t.toFixed(2) + " s";
}

const actions = [
  ...EMITS.map(([t, kind]) => ({ t, run: () => emit(t, kind) })),
  ...TAPS.map((tap) => ({ t: tap.t, run: () => phone.q(tap.sel)?.click() })),
].sort((a, b) => a.t - b.t);

function scrolls(t) {
  NOW = t;
  const y = pageScroll(t);
  if (Math.abs(phone.win.scrollY - y) > 0.01) phone.win.scrollTo(0, y);
  const body = phone.q("#sheet-body");
  if (body && t >= 17.5 && t <= 19.3) body.scrollTop = sheetScroll(t);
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
for (let i = 0; i < PRE_S * FPS; i++) {
  const t = -PRE_S + i / FPS;
  for (const a of actions) if (!a.done && a.t <= t + 1e-9) { a.done = true; a.run(); }
  for (const app of apps) app.win.__vt.step(1000 / FPS);
  if (i % 6 === 0 || t > -0.6) await settle();
}
render(0);
await settle();

window.__info = { fps: FPS, frames: FPS * DURATION, width: W, height: H };
window.__ready = true;

// Open the stage in a browser with ?play to watch it run (slower than real time, but in order).
if (Q.has("play")) {
  for (let i = 0; i < FPS * DURATION; i++) await window.__frame(i);
}
