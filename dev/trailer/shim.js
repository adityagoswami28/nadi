// Trailer shim: loaded into the real Nadi page (inside the stage's iframes) before any of its own
// scripts. It does two things, and changes nothing in the app's code:
//
//   1. A virtual clock. Date, performance.now, timers, requestAnimationFrame, and every CSS
//      transition, CSS animation and Web Animation move only when the stage says so
//      (window.__vt.step(ms)). That makes the recording exact: one step per video frame.
//   2. A made-up server. EventSource and fetch("/api/...") are answered by the stage with demo
//      data, so no real server and no real names are involved.
(() => {
  if (window === window.top || !window.top.__TRAILER) return;
  const T = window.top.__TRAILER;
  const EPOCH = T.epochMs;
  let now = T.startMs || 0;                    // virtual milliseconds; 0 is the first video frame

  const real = {
    setTimeout: window.setTimeout.bind(window),
    raf: window.requestAnimationFrame.bind(window),
    fetch: window.fetch.bind(window),
  };

  // ------------------------------------------------------------------ clock
  const RealDate = Date;
  class VDate extends RealDate {
    constructor(...a) { if (a.length === 0) super(EPOCH + now); else super(...a); }
    static now() { return EPOCH + now; }
  }
  window.Date = VDate;
  performance.now = () => now;

  let seq = 1;
  const timers = new Map();
  window.setTimeout = (fn, d = 0, ...args) => { const id = seq++; timers.set(id, { id, at: now + Math.max(0, +d || 0), fn, args, every: 0 }); return id; };
  window.setInterval = (fn, d = 0, ...args) => { const id = seq++; const every = Math.max(1, +d || 0); timers.set(id, { id, at: now + every, fn, args, every }); return id; };
  window.clearTimeout = window.clearInterval = (id) => { timers.delete(id); };
  const rafs = new Map();
  window.requestAnimationFrame = (fn) => { const id = seq++; rafs.set(id, fn); return id; };
  window.cancelAnimationFrame = (id) => { rafs.delete(id); };

  const call = (fn, ...args) => { try { if (typeof fn === "function") fn(...args); } catch (err) { console.error("[shim]", err); } };

  // ------------------------------------------------------------------ animations
  // Every animation is kept paused for real and moved by hand. `run` remembers what the page wants.
  const seen = new WeakMap();
  const AP = Animation.prototype;
  const oPlay = AP.play, oPause = AP.pause, oFinish = AP.finish;
  void oPlay;
  const endOf = (a) => { try { return a.effect ? a.effect.getComputedTiming().endTime : Infinity; } catch { return Infinity; } };
  AP.play = function () {
    let s = seen.get(this);
    if (!s) { s = { run: true }; seen.set(this, s); }
    s.run = true;
    try {
      oPause.call(this);
      const end = Number(endOf(this));
      if (this.currentTime === null || (Number.isFinite(end) && this.currentTime >= end)) this.currentTime = 0;
    } catch { /* an animation that is already gone */ }
  };
  AP.pause = function () {
    let s = seen.get(this);
    if (!s) { s = { run: false }; seen.set(this, s); }
    s.run = false;
    try { oPause.call(this); } catch { /* ignore */ }
  };

  /** Catch animations that started since the last look and hold them at their first instant. */
  function sweep() {
    for (const a of document.getAnimations()) {
      if (seen.has(a)) continue;
      seen.set(a, { run: a.playState !== "paused" });
      try { oPause.call(a); a.currentTime = 0; } catch { /* ignore */ }
    }
  }

  function moveAnimations(dt) {
    for (const a of document.getAnimations()) {
      const s = seen.get(a);
      if (!s) { seen.set(a, { run: a.playState !== "paused" }); try { oPause.call(a); a.currentTime = 0; } catch { /* ignore */ } continue; }
      if (!s.run) continue;
      try {
        const rate = a.playbackRate;
        const t = Number(a.currentTime || 0) + dt * rate;
        const end = Number(endOf(a));
        if (rate > 0 && Number.isFinite(end) && t >= end) oFinish.call(a);
        else a.currentTime = t;
      } catch { /* ignore */ }
    }
  }

  function step(dt) {
    const target = now + dt;
    for (let guard = 0; guard < 5000; guard++) {
      let next = null;
      for (const t of timers.values()) if (t.at <= target && (!next || t.at < next.at || (t.at === next.at && t.id < next.id))) next = t;
      if (!next) break;
      now = Math.max(now, next.at);
      if (next.every) next.at += next.every; else timers.delete(next.id);
      call(next.fn, ...next.args);
    }
    now = target;
    const batch = [...rafs.values()];
    rafs.clear();
    for (const fn of batch) call(fn, now);
    moveAnimations(dt);
  }

  window.__vt = { step, sweep, now: () => now, real };

  // ------------------------------------------------------------------ the made-up server
  class FakeEventSource {
    constructor(url) {
      this.url = String(url);
      this.readyState = 1;
      this.onerror = null;
      this.listeners = { snapshot: [], tick: [] };
      T.register(window, this);
    }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
    close() { this.readyState = 2; T.unregister(this); }
    /** Called by the stage. */
    deliver(type, obj) {
      if (this.readyState !== 1) return;
      const data = JSON.stringify(obj);
      for (const fn of this.listeners[type] || []) call(fn, { type, data });
    }
  }
  window.EventSource = FakeEventSource;

  window.fetch = (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    const m = /\/api\/history\?range=([a-z0-9]+)/.exec(url);
    if (m) {
      const body = JSON.stringify(T.history(m[1], now));
      return Promise.resolve(new Response(body, { status: 200, headers: { "Content-Type": "application/json" } }));
    }
    if (url.includes("/api/")) return Promise.resolve(new Response("{}", { status: 404 }));
    return real.fetch(input, init);
  };
})();
