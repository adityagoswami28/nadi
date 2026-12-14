// Nadi: the live reading. One EventSource, the latest snapshot, a five-minute memory for
// sparklines, and an honest idea of how fresh the data is.

import { isNum } from "./format.js";

export const state = {};                 // the latest snapshot, with ticks merged on top
export const conn = {
  status: "connecting",                  // connecting | live | stale | lost
  lastEventAt: 0,                        // browser clock (ms) of the last event
  hasData: false,
  attempts: 0,
};

const STALE_MS = 8000;                   // no event for this long: "stale"
const DEAD_MS = 24000;                   // no event for this long: drop the stream and dial again
const HIDDEN_CLOSE_MS = 30000;           // tab hidden this long: hang up politely
const LIVE_POINTS = 150;                 // 5 minutes at one reading every 2 s

const listeners = { snapshot: new Set(), tick: new Set(), conn: new Set(), beat: new Set() };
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
  const r = readingFromState(state);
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
    emit("tick", state, { seeded: true });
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

// ---------------------------------------------------------------- the stream

let es = null;
let openedAt = 0;
let retryTimer = 0;
let hiddenTimer = 0;
let closedForHidden = false;

function setStatus(status) {
  if (conn.status === status) return;
  conn.status = status;
  emit("conn", conn);
}

function onSnapshot(e) {
  let data;
  try { data = JSON.parse(e.data); } catch { return; }
  if (!data || typeof data !== "object") return;
  for (const k of Object.keys(state)) if (!(k in data)) delete state[k];
  Object.assign(state, data);
  arrived();
  const first = !conn.hasData;
  conn.hasData = true;
  pushLive(state.ts);
  emit("snapshot", state, { first });
  emit("beat");
  if (first) seedLive();
}

function onTick(e) {
  if (!conn.hasData) return;                      // a tick is only a patch; wait for a full snapshot
  let data;
  try { data = JSON.parse(e.data); } catch { return; }
  if (!data || typeof data !== "object") return;
  Object.assign(state, data);
  arrived();
  pushLive(state.ts);
  emit("tick", state, {});
  emit("beat");
}

function arrived() {
  conn.lastEventAt = Date.now();
  conn.attempts = 0;
  setStatus("live");
}

function open() {
  close();
  closedForHidden = false;
  openedAt = Date.now();
  try {
    es = new EventSource("/api/stream");
  } catch (err) {
    scheduleRetry();
    return;
  }
  es.addEventListener("snapshot", onSnapshot);
  es.addEventListener("tick", onTick);
  es.onerror = () => {
    // The browser retries some failures by itself, but not all (a 503 ends it). We always take over.
    if (conn.hasData || conn.attempts > 0) setStatus("lost");
    close();
    scheduleRetry();
  };
}

function close() {
  if (es) { es.onerror = null; es.close(); es = null; }
  clearTimeout(retryTimer);
}

function scheduleRetry() {
  conn.attempts += 1;
  if (!conn.hasData && conn.attempts > 1) setStatus("lost");
  const wait = Math.min(15000, 1500 * Math.pow(1.6, Math.min(conn.attempts - 1, 6)));
  clearTimeout(retryTimer);
  retryTimer = setTimeout(() => { if (!document.hidden) open(); else closedForHidden = true; }, wait);
}

function watchdog() {
  if (document.hidden || !es) return;
  const now = Date.now();
  const quiet = now - (conn.lastEventAt || openedAt);
  if (conn.hasData && conn.status === "live" && quiet > STALE_MS) setStatus("stale");
  if (quiet > DEAD_MS && now - openedAt > DEAD_MS) {   // the line went silent without an error: redial
    setStatus("lost");
    conn.attempts += 1;
    open();
  }
}

function onVisibility() {
  clearTimeout(hiddenTimer);
  if (document.hidden) {
    hiddenTimer = setTimeout(() => { closedForHidden = true; close(); }, HIDDEN_CLOSE_MS);
  } else if (closedForHidden || !es) {
    if (conn.hasData) setStatus("stale");
    open();
  }
}

export function start() {
  open();
  setInterval(watchdog, 1000);
  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("pageshow", (e) => { if (e.persisted) open(); });
  window.addEventListener("online", () => { if (!es || conn.status !== "live") open(); });
}

/** Seconds since the last reading arrived (for "last reading 2 min ago"). */
export function quietSeconds() {
  return conn.lastEventAt ? (Date.now() - conn.lastEventAt) / 1000 : null;
}
