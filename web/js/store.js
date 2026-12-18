// Nadi: the live reading. One EventSource, the latest snapshot, a five-minute memory for
// sparklines, and an honest idea of how fresh the data is. The last full reading is also kept
// on the device, so the page can open with it before the server has said a word.
//
// Rewind (rewind.js) can put a moment of the past on the page. `state` is always what the page
// shows; while it shows the past, the live readings go on arriving into a copy of their own
// (`liveState()`), and the page is told of them with "behind", not "snapshot" or "tick".

import { isNum } from "./format.js";

export const state = {};                 // what the page shows: the latest snapshot with ticks merged on top, or a moment
const nowCopy = {};                      // the live readings while the page shows a moment

/**
 * Rewind's part of the page's time. `on`: the page shows a moment (`at`, the start of its minute).
 * `turning`: the page is being drawn at another time just now; nothing replays an arrival.
 */
export const past = { on: false, at: null, turning: false };

/** The latest live reading, whichever time the page shows. */
export function liveState() { return past.on ? nowCopy : state; }
export const conn = {
  status: "connecting",                  // connecting | live | stale | lost
  lastEventAt: 0,                        // browser clock (ms) of the last event, or of the kept reading
  heardAt: null,                         // performance.now() of the last event; null for a kept reading
  hasData: false,
  attempts: 0,
  kept: false,                           // the page shows the reading kept on this device; nothing live yet
  offline: false,                        // the device itself says it has no network at all
  settled: false,                        // the wait has lasted long enough to speak of it (PATIENCE_MS)
};

/**
 * How long ago the last event came: { s, sure }. Two clocks tell it. The device's own can be set back
 * or forward. performance.now() cannot, but in some browsers it stands still while the device sleeps.
 * So the longer of the two counts, and `sure` is false when they do not agree.
 */
export function sinceHeard() {
  const wall = (Date.now() - conn.lastEventAt) / 1000;
  const mono = conn.heardAt === null ? null : (performance.now() - conn.heardAt) / 1000;
  return { s: Math.max(0, wall, mono ?? 0), sure: mono !== null && Math.abs(wall - mono) < 5 };
}

const STALE_MS = 8000;                   // no event for this long: "stale"
const DEAD_MS = 24000;                   // no event for this long: drop the stream and dial again
const HIDDEN_CLOSE_MS = 30000;           // tab hidden this long: hang up politely
const LIVE_POINTS = 150;                 // 5 minutes at one reading every 2 s
// How long the page waits in silence before it says that something is wrong. A phone that has just
// been woken, or a tunnel that is still finding its way, often fails once and answers a second
// later; words that appear and vanish again would only be noise.
const PATIENCE_MS = 2500;

// snapshot, tick, conn and beat as before; "wake" when the page comes back to life after it showed
// a kept reading or spoke of a lost line; "behind" for a live reading that came while the page
// shows the past (it is not drawn).
const listeners = { snapshot: new Set(), tick: new Set(), conn: new Set(), beat: new Set(), wake: new Set(), behind: new Set() };
export function on(evt, fn) { listeners[evt].add(fn); return () => listeners[evt].delete(fn); }
function emit(evt, ...args) {
  for (const fn of listeners[evt]) {
    try { fn(...args); } catch (err) { console.error("[nadi] " + evt + " handler failed", err); }
  }
}

// ---------------------------------------------------------------- five-minute memory

export const LIVE_KEYS = ["cpu_pct", "mem_pct", "swap_pct", "temp_c", "load1", "rx_bps", "tx_bps",
  "read_bps", "write_bps", "disk_pct", "batt_pct", "fan_rpm", "ssd_c"];
export const live = { t: [], series: Object.fromEntries(LIVE_KEYS.map((k) => [k, []])) };

const v = (x) => (isNum(x) ? x : null);

function readingFromState(s) {
  const fans = (s.temps?.fans || []).map((f) => f?.rpm).filter(isNum);
  const ssd = (s.temps?.sensors || []).find((x) => x?.key === "ssd");
  const main = mainDisk(s);
  return {
    cpu_pct: v(s.cpu?.pct), mem_pct: v(s.mem?.pct), swap_pct: v(s.mem?.swap_pct),
    temp_c: v(s.temps?.cpu_c), load1: v(s.cpu?.load?.[0]),
    rx_bps: v(s.net_io?.rx_bps), tx_bps: v(s.net_io?.tx_bps),
    read_bps: v(s.disk_io?.read_bps), write_bps: v(s.disk_io?.write_bps),
    disk_pct: v(main?.pct), batt_pct: v(s.battery?.pct),
    fan_rpm: fans.length ? Math.max(...fans) : null,
    ssd_c: v(ssd?.c ?? s.nvme?.temp_c),
  };
}

export function mainDisk(s = state) {
  const disks = Array.isArray(s.disks) ? s.disks.filter(Boolean) : [];
  return disks.find((d) => d.mount === "/") || disks[0] || null;
}

function pushLive(ts) {
  if (!isNum(ts)) return;
  const last = live.t[live.t.length - 1];
  if (last !== undefined && ts - last < 1) return;          // a snapshot right after a tick: same moment
  if (last !== undefined && ts - last > 6) {                 // we missed readings: leave a visible gap
    live.t.push(last + 2);
    for (const k of LIVE_KEYS) live.series[k].push(null);
  }
  const r = readingFromState(liveState());
  live.t.push(ts);
  for (const k of LIVE_KEYS) live.series[k].push(r[k]);
  const extra = live.t.length - LIVE_POINTS;
  if (extra > 0) {
    live.t.splice(0, extra);
    for (const k of LIVE_KEYS) live.series[k].splice(0, extra);
  }
}

async function seedLive() {
  try {
    const hist = await fetchHistory("live", { fresh: true });
    if (!hist || !Array.isArray(hist.t) || !hist.t.length) return;
    const firstOwn = live.t.length ? live.t[0] : Infinity;
    const t = [], series = Object.fromEntries(LIVE_KEYS.map((k) => [k, []]));
    for (let i = 0; i < hist.t.length; i++) {
      if (hist.t[i] >= firstOwn - 1) break;
      t.push(hist.t[i]);
      for (const k of LIVE_KEYS) series[k].push(v(hist.series?.[k]?.[i]));
    }
    live.t = t.concat(live.t).slice(-LIVE_POINTS);
    for (const k of LIVE_KEYS) live.series[k] = series[k].concat(live.series[k]).slice(-LIVE_POINTS);
    if (!past.on) emit("tick", state, { seeded: true });
  } catch (err) { /* sparklines simply start empty */ }
}

// ---------------------------------------------------------------- history

const histCache = new Map();
const HIST_TTL = { live: 0, "1h": 15000, "24h": 120000, "7d": 600000, "30d": 600000 };

export async function fetchHistory(range, { fresh = false, signal } = {}) {
  const hit = histCache.get(range);
  if (!fresh && hit && Date.now() - hit.at < (HIST_TTL[range] ?? 0)) return hit.data;
  const res = await fetch("/api/history?range=" + encodeURIComponent(range), { signal, cache: "no-store" });
  if (!res.ok) throw new Error("history " + res.status);
  const data = await res.json();
  histCache.set(range, { at: Date.now(), data });
  return data;
}

// ---------------------------------------------------------------- the reading kept on the device

// The latest full reading (some tens of kilobytes) lives in localStorage, so the next opening can
// show it at once: with the server far away, or with no network at all. It needs no service worker,
// so it works on the plain http address too.
const KEEP_KEY = "nadi-last";
const KEEP_EVERY_MS = 30000;             // written at most this often, and when the page is put away
const KEEP_MAX_AGE_MS = 7 * 86400000;    // a reading older than a week says nothing about today
let keptAt = 0;                          // browser clock of our last write
let keptFor = 0;                         // the lastEventAt that write held

/** Write the reading down. Skipped when nothing live has come since the last write. */
export function keep(now = false) {
  if (!conn.hasData || conn.kept || keptFor === conn.lastEventAt) return;
  if (!now && Date.now() - keptAt < KEEP_EVERY_MS) return;
  keptAt = Date.now();
  try {
    localStorage.setItem(KEEP_KEY, JSON.stringify({ v: 1, at: conn.lastEventAt, state: liveState() }));
    keptFor = conn.lastEventAt;
  } catch { /* private mode or a full store: the page simply opens empty next time */ }
}

function readKept() {
  try {
    const raw = localStorage.getItem(KEEP_KEY);
    if (!raw) return null;
    const kept = JSON.parse(raw);
    const good = kept && kept.v === 1 && isNum(kept.at) && kept.state && typeof kept.state === "object" &&
      isNum(kept.state.ts) && Date.now() - kept.at <= KEEP_MAX_AGE_MS;
    if (good) return kept;
    localStorage.removeItem(KEEP_KEY);
  } catch { /* unreadable: start empty */ }
  return null;
}

/** Before the stream says anything: take up the kept reading, marked as kept. True when there is one. */
function takeKept() {
  const kept = readKept();
  if (!kept) return false;
  Object.assign(state, kept.state);
  conn.hasData = true;
  conn.kept = true;
  conn.lastEventAt = Math.min(kept.at, Date.now());      // a clock that was set back must not give a negative age
  keptFor = conn.lastEventAt;
  return true;
}

// ---------------------------------------------------------------- the stream

let es = null;
let openedAt = 0;
let answered = false;                    // the server answered this stream's request (it may still be silent)
let spoke = false;                       // this stream has brought a reading
let heardLive = false;                   // a live reading has come since the page was loaded
let retryTimer = 0;
let hiddenTimer = 0;
let hiddenAt = 0;
let patienceTimer = 0;
let closedForHidden = false;

function setStatus(status) {
  if (conn.status === status) return;
  const wasLive = conn.status === "live";
  conn.status = status;
  if (status === "live") { conn.settled = false; clearTimeout(patienceTimer); }
  else if (wasLive) wait();
  emit("conn", conn);
}

/** A wait begins. The page shows it at once (it dims), but speaks of it only after PATIENCE_MS. */
function wait() {
  conn.settled = false;
  clearTimeout(patienceTimer);
  if (conn.offline) settle();            // no network at all: there is nothing to be patient about
  else patienceTimer = setTimeout(() => { settle(); emit("conn", conn); }, PATIENCE_MS);
}

/** The wait has lasted. Say which kind it is: no answer at all, or an answer without a reading. */
function settle() {
  clearTimeout(patienceTimer);
  if (conn.status === "live" || conn.settled) return;
  conn.settled = true;
  if (!answered) conn.status = "lost";
  else if (conn.hasData) conn.status = "stale";
}

function onSnapshot(e) {
  let data;
  try { data = JSON.parse(e.data); } catch { return; }
  if (!data || typeof data !== "object") return;
  const into = liveState();
  for (const k of Object.keys(into)) if (!(k in data)) delete into[k];
  Object.assign(into, data);
  // Coming back to life: after a kept reading, after trouble the page spoke of, or after a long sleep.
  const woke = conn.kept || (conn.hasData && (conn.settled || Date.now() - conn.lastEventAt > HIDDEN_CLOSE_MS));
  const first = !conn.hasData;
  conn.hasData = true;
  conn.kept = false;
  arrived();
  pushLive(into.ts);
  if (past.on) emit("behind", into);
  else emit("snapshot", state, { first });
  emit("beat");
  if (woke && !past.on) emit("wake");
  if (!heardLive) { heardLive = true; seedLive(); }
  keep();
}

function onTick(e) {
  if (!conn.hasData || conn.kept) return;         // a tick is only a patch; wait for a full snapshot
  let data;
  try { data = JSON.parse(e.data); } catch { return; }
  if (!data || typeof data !== "object") return;
  const into = liveState();
  Object.assign(into, data);
  arrived();
  pushLive(into.ts);
  if (past.on) emit("behind", into);
  else emit("tick", state, {});
  emit("beat");
  keep();
}

function arrived() {
  conn.lastEventAt = Date.now();
  conn.heardAt = performance.now();
  conn.attempts = 0;
  answered = spoke = true;
  setStatus("live");
}

function open() {
  close();
  closedForHidden = false;
  openedAt = Date.now();
  answered = spoke = false;
  try {
    es = new EventSource("/api/stream");
  } catch (err) {
    scheduleRetry();
    return;
  }
  es.onopen = () => { answered = true; };
  es.addEventListener("snapshot", onSnapshot);
  es.addEventListener("tick", onTick);
  es.onerror = () => {
    // The browser retries some failures by itself, but not all (a 503 ends it). We always take over.
    answered = false;
    if ((conn.hasData && !conn.kept) || conn.attempts > 0) setStatus("lost");
    close();
    scheduleRetry();
  };
}

function close() {
  if (es) { es.onerror = null; es.close(); es = null; }
  clearTimeout(retryTimer);
}

// While the server restarts (the server card, machine.js) the page asks every few seconds, so it
// can say how long it was away; otherwise the waits grow to 15 seconds.
let hurried = false;
export function hurry(on) { hurried = !!on; }

function scheduleRetry() {
  conn.attempts += 1;
  if ((!conn.hasData || conn.kept) && conn.attempts > 1) setStatus("lost");
  const wait = Math.min(hurried ? 3000 : 15000, 1500 * Math.pow(1.6, Math.min(conn.attempts - 1, 6)));
  clearTimeout(retryTimer);
  retryTimer = setTimeout(() => { if (!document.hidden) open(); else closedForHidden = true; }, wait);
}

function watchdog() {
  // Looked at, but still hung up as if it were hidden (no browser should do this; some have): dial.
  if (!document.hidden && !es && closedForHidden) { redial(); return; }
  if (document.hidden || !es) return;
  const now = Date.now();
  const quiet = conn.lastEventAt ? sinceHeard().s * 1000 : now - openedAt;
  if (conn.hasData && conn.status === "live" && quiet > STALE_MS) {
    setStatus("stale");
    settle();                                           // eight silent seconds were patience enough
    emit("conn", conn);
  }
  // After trouble the server answers again, but brings no reading: it is there, with nothing to say.
  if (conn.settled && conn.status === "lost" && conn.hasData && answered && now - openedAt > PATIENCE_MS) {
    conn.status = "stale";
    emit("conn", conn);
  }
  if (quiet > DEAD_MS && now - openedAt > DEAD_MS) {   // the line went silent without an error: redial
    if (spoke || !answered) { answered = false; setStatus("lost"); }
    conn.attempts += 1;
    open();
  }
}

function onVisibility() {
  clearTimeout(hiddenTimer);
  if (document.hidden) {
    hiddenAt = Date.now();
    keep(true);
    hiddenTimer = setTimeout(() => { closedForHidden = true; close(); }, HIDDEN_CLOSE_MS);
  } else if (closedForHidden || !es || Date.now() - hiddenAt > HIDDEN_CLOSE_MS) {
    // A phone freezes a page in the background, so the timer above may never have run: go by the clock.
    redial();
  }
}

/** Back in front after a while: what is on the page is old until the server says otherwise. */
function redial() {
  if (conn.status === "live") setStatus("stale");
  else if (!conn.settled) wait();
  open();
}

function onNetwork() {
  const offline = navigator.onLine === false;
  if (offline === conn.offline) return;
  conn.offline = offline;
  if (offline) {
    // "No network at all" is the one thing a browser knows for sure: hang up and say so at once.
    answered = false;
    close();
    if (conn.status === "live") setStatus("lost"); else settle();
    scheduleRetry();
  }
  emit("conn", conn);
  if (!offline && (!es || conn.status !== "live")) open();
}

export function start() {
  conn.offline = navigator.onLine === false;
  const kept = takeKept();
  // A page that is loaded out of sight (a reload in the background) dials when it is looked at.
  if (document.hidden) closedForHidden = true;
  else { open(); wait(); }
  emit("conn", conn);
  if (kept) emit("snapshot", state, { first: true, kept: true });
  setInterval(watchdog, 1000);
  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("pagehide", () => keep(true));
  window.addEventListener("pageshow", (e) => { if (e.persisted) redial(); });
  window.addEventListener("online", onNetwork);
  window.addEventListener("offline", onNetwork);
}

// ---------------------------------------------------------------- the past (rewind.js)

/** Put everything in `from` into `to`, and nothing else. */
function swap(to, from) {
  for (const k of Object.keys(to)) delete to[k];
  Object.assign(to, from);
}

/**
 * Draw a moment of the past (GET /api/moment) with the page's own renderers. The live readings
 * go on arriving into a copy of their own. Every part is told with "snapshot", in place: nothing
 * that arrives on this turn of time is animated (past.turning).
 */
export function showMoment(moment) {
  if (!conn.hasData || !moment || typeof moment !== "object") return;
  if (!past.on) { swap(nowCopy, state); past.on = true; }
  swap(state, moment);
  past.at = isNum(moment.at) ? moment.at : null;
  turn();
}

/** Back to the present: the page shows the latest live reading again. */
export function showNow() {
  if (!past.on) return;
  swap(state, nowCopy);
  swap(nowCopy, {});
  past.on = false;
  past.at = null;
  turn();
}

function turn() {
  past.turning = true;
  try { emit("snapshot", state, { first: false, turned: true }); }
  finally { past.turning = false; }
}
