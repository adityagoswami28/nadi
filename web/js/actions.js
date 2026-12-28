// Nadi: what the page can start. Asks GET /api/me whether this visitor may press a button, and
// sends POST /api/act/agent when they do. See API.md "Actions". The buttons of a watched service
// send POST /api/act/service from here too. The demos (demos.js) send their own request through
// the same sender, postAction.
//
// It also remembers, for as long as the page is open, how each asking went, so the note can
// show "calling", the thread or the server's sentence even after it was closed and opened again.
//
// The past cannot be pressed. While Rewind shows a moment, every pressable action (each carries
// `data-act`) is hidden, a press on one is stopped before it reaches its handler (rewind.js), and
// postAction refuses to send anything at all: no request leaves the page. ("See the logs",
// data-act="logs", reads and stays: it opens the lines up to the minute shown.)

import { isNum } from "./format.js";
import { past } from "./store.js";

const listeners = new Set();

/** Be told when who may act, or the state of an asking, changes. Returns a function that stops it. */
export function onActions(fn) { listeners.add(fn); return () => listeners.delete(fn); }

function tell() {
  for (const fn of listeners) {
    try { fn(); } catch (err) { console.error("[nadi] actions listener failed", err); }
  }
}

const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

// ---------------------------------------------------------------- who is asking

/** What GET /api/me said: { can_act, may_read_logs, name, device, why }. Both are false until it answers. */
export const me = { can_act: false, may_read_logs: false, name: null, device: null, why: null };

const ME_FRESH_MS = 5 * 60 * 1000;      // the server gives one device the same answer for 5 minutes
let meKnown = false;                    // has the server answered at all?
let meAskedAt = 0;
let meAsking = null;

/** Ask the server again who is looking (after it refused an action, for one). */
export function askWho() {
  if (meAsking) return meAsking;
  meAskedAt = Date.now();
  meAsking = (async () => {
    try {
      const res = await fetch("/api/me", { cache: "no-store" });
      if (!res.ok) return;
      const d = await res.json();
      meKnown = true;
      const next = { can_act: d?.can_act === true, may_read_logs: d?.may_read_logs === true, name: text(d?.name), device: text(d?.device), why: text(d?.why) };
      if (JSON.stringify(next) === JSON.stringify(me)) return;
      Object.assign(me, next);
      tell();
    } catch { /* no answer: keep what we knew. Without one there is simply no button. */ }
    finally { meAsking = null; }
  })();
  return meAsking;
}

/** Once, at start: ask who is looking. Asked again only when the page comes back after a long while. */
export function initActions() {
  askWho();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && (!meKnown || Date.now() - meAskedAt > ME_FRESH_MS)) askWho();
  });
  window.addEventListener("online", () => { if (!meKnown) askWho(); });
}

// ---------------------------------------------------------------- asking an agent

/** An address is only ever used as a link when it is a plain web address. */
export function safeLink(url) {
  if (typeof url !== "string" || !url) return null;
  try {
    const u = new URL(url, location.href);
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch { return null; }
}

/** A thread as the API sends it, made safe to show: { link, ts }, or null when there is none. */
export function threadOf(t) {
  if (!t || typeof t !== "object") return null;
  return { link: safeLink(t.link), ts: isNum(t.ts) ? t.ts : null };
}

/** What a press says while the page shows the past (it is never sent). */
export const PAST_SAY = "This is the past. Go back to now to do this.";

const SAY = {
  403: "This device is not allowed to ask an agent.",
  404: "That is no longer showing. It may have mended itself.",
  405: "This Nadi has no agent to ask.",
  429: "Enough agents were asked for now. Try again in a while.",
  other: "The agent could not be asked. Nothing was changed.",
  network: "The server did not answer. Nothing was sent, so it is safe to try again.",
  slow: "The agent is taking long to answer. Look again in a moment before asking once more.",
};

const asks = new Map();        // issue key -> { phase: "calling" | "done" | "failed", thread, say }
const calls = new Map();       // issue key -> the request that is under way

/** How the asking about one issue stands on this page, or null when nobody here has asked. */
export function askState(issueKey) { return asks.get(issueKey) || null; }

/** Forget what was asked about issues that are no longer showing (they may come back as new ones). */
export function forgetAsks(liveKeys) {
  for (const key of asks.keys()) {
    if (!calls.has(key) && !liveKeys.includes(key)) asks.delete(key);
  }
}

/**
 * Send one action to the server: a POST with the two headers every action carries (the server
 * refuses one without them). Resolves to { status, ok, body }, where body is the answer's JSON or
 * null when the answer was not JSON, or to { failed: "network" | "slow" } when no answer came.
 * It never rejects. The server waits 20 seconds at most; a little longer and we stop listening.
 */
export async function postAction(path, payload, waitMs = 30000) {
  if (past.on) return { status: 0, ok: false, body: { ok: false, error: "rewound", say: PAST_SAY } };
  const ctl = typeof AbortController === "function" ? new AbortController() : null;
  const timer = setTimeout(() => ctl?.abort(), waitMs);
  try {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Nadi-Action": "1" },
      body: JSON.stringify(payload),
      signal: ctl?.signal,
    });
    let body = null;
    try { body = await res.json(); } catch { /* a plain-text answer (405) */ }
    return { status: res.status, ok: res.ok, body: body && typeof body === "object" ? body : null };
  } catch {
    return { failed: ctl?.signal.aborted ? "slow" : "network" };
  } finally {
    clearTimeout(timer);
  }
}

async function send(key) {
  const res = await postAction("/api/act/agent", { issue: key });
  if (res.failed) return { ok: false, error: "network", say: res.failed === "slow" ? SAY.slow : SAY.network };
  const body = res.body;
  if (res.ok && body?.ok === true) {
    const thread = threadOf(body.thread) || { link: null, ts: null };
    if (thread.ts === null) thread.ts = Date.now() / 1000;
    return { ok: true, thread, existing: body.existing === true };
  }
  return {
    ok: false,
    error: text(body?.error) || (res.status === 405 ? "not-enabled" : "failed"),
    say: (text(body?.say) || SAY[res.status] || SAY.other).slice(0, 300),
  };
}

/**
 * Ask an agent about one issue. Resolves to { ok, thread, existing } or { ok: false, error, say }.
 * A second call for the same issue while the first is under way gets the first one's answer:
 * one press, one request.
 */
export function askAgent(issueKey) {
  const key = text(issueKey);
  if (past.on) return Promise.resolve({ ok: false, error: "rewound", say: PAST_SAY });
  if (!key) return Promise.resolve({ ok: false, error: "bad-request", say: SAY.other });
  const running = calls.get(key);
  if (running) return running;
  asks.set(key, { phase: "calling", thread: null, say: null });
  const call = send(key).then((out) => {
    calls.delete(key);
    asks.set(key, out.ok ? { phase: "done", thread: out.thread, say: null } : { phase: "failed", thread: null, say: out.say });
    if (!out.ok && out.error === "not-allowed") askWho();      // who may act has changed since we asked
    tell();
    return out;
  });
  calls.set(key, call);
  tell();
  return call;
}

// ---------------------------------------------------------------- the buttons of a watched service

const SERVICE_SAY = {
  403: "This device is not allowed to stop or start things here.",
  404: "Nadi does not watch that service any more.",
  405: "This Nadi is not set up to stop or start things.",
  429: "Another stop or start is still under way. Try again in a moment.",
  other: "That did not work. Nadi's log on the server says why.",
  network: "The server did not answer. This card will show whether anything changed.",
  slow: "This is taking long. This card will show whether anything changed.",
};
const SERVICE_HOLD_MS = 40000;      // how long the server's answer outweighs an older reading still on its way

const svcActs = new Map();          // service key -> { phase: "working" | "failed", verb, say }
const svcHolds = new Map();         // service key -> { entry, at }: what the server answered, until a reading agrees

/** What was pressed for this service and how it goes, or null. */
export function serviceState(key) { return svcActs.get(key) || null; }

/** Forget that a try failed (its note was closed, or another try begins). */
export function forgetServiceFailure(key) {
  if (svcActs.get(key)?.phase === "failed") svcActs.delete(key);
}

/** The services of a reading, with what the server just answered laid over one that does not show it yet. */
export function withServiceHolds(list) {
  if (past.on) return list;                            // a press of now never draws over the past
  return withWatchHolds(list).map((svc) => {
    const hold = svcHolds.get(svc.key);
    if (!hold) return svc;
    if ((svc.state === hold.entry.state && svc.since === hold.entry.since) || Date.now() - hold.at > SERVICE_HOLD_MS) {
      svcHolds.delete(svc.key);
      return svc;
    }
    return hold.entry;
  });
}

/** Start, stop or restart one watched service. A press while one is under way does nothing. */
export async function actOnService(key, verb) {
  if (past.on || svcActs.get(key)?.phase === "working") return;
  svcActs.set(key, { phase: "working", verb, say: null });
  tell();
  const res = await postAction("/api/act/service", { service: key, do: verb }, 40000);
  const body = res.body;
  if (res.ok && body?.ok === true) {
    svcActs.delete(key);
    if (body.service && body.service.key === key) svcHolds.set(key, { entry: body.service, at: Date.now() });
  } else {
    const say = res.failed ? SERVICE_SAY[res.failed] : text(body?.say) || SERVICE_SAY[res.status] || SERVICE_SAY.other;
    svcActs.set(key, { phase: "failed", verb, say: say.slice(0, 300) });
    if (body?.error === "not-allowed") askWho();      // who may act has changed since we asked
  }
  tell();
}

// ---------------------------------------------------------------- "Watch it" on a service Nadi found by itself

const WATCH_SAY = {
  403: "This device is not allowed to change what Nadi watches.",
  404: "Nadi does not list that service any more.",
  405: "This Nadi can't add services from the page.",
  429: "Another change to the settings is still under way. Try again in a moment.",
  other: "That did not work, and nothing was changed. Nadi's log on the server says why.",
  network: "The server did not answer. This card will show whether anything changed.",
  slow: "This is taking long. This card will show whether anything changed.",
};

// Kept by the service's unit: its key changes when it joins the settings, and when it leaves them again.
const watchActs = new Map();        // unit -> { phase: "working" | "done" | "failed", verb, say, from }
const watchHolds = new Map();       // unit -> { entry, at }: what the server answered, until a reading agrees

/** What was pressed for this found (or added) service and how it goes, or null. */
export function watchState(unit) { return watchActs.get(unit) || null; }

/** The note was closed: "done" has been seen, and a failed try is over. */
export function forgetWatch(unit) {
  if (watchActs.get(unit)?.phase !== "working") watchActs.delete(unit);
}

function withWatchHolds(list) {
  if (!watchHolds.size && !watchActs.size) return list;
  const out = [];
  for (const svc of list) {
    const mine = svc.scope === "user";
    const act = mine ? watchActs.get(svc.unit) : null;
    // A reading may know its new name before the press has its answer. The row waits for the answer,
    // so that the note open on it goes along.
    if (act?.phase === "working" && svc.key !== act.from.key) { out.push(act.from); continue; }
    const hold = mine ? watchHolds.get(svc.unit) : null;
    if (hold && (svc.key === hold.entry?.key || Date.now() - hold.at > SERVICE_HOLD_MS)) watchHolds.delete(svc.unit);
    else if (hold) { if (hold.entry) out.push(hold.entry); continue; }
    out.push(svc);
  }
  return out;
}

/**
 * Put a found service into the settings ("add"), or take one that was added here out again
 * ("remove"). `moved(from, to)` is told its old and new key before the page is drawn again.
 */
export async function watchService(svc, verb, moved) {
  const unit = svc.unit;
  if (past.on || watchActs.get(unit)?.phase === "working") return;
  watchActs.set(unit, { phase: "working", verb, say: null, from: svc });
  tell();
  const res = await postAction("/api/act/watch", { service: svc.key, do: verb }, 40000);
  const body = res.body;
  if (res.ok && body?.ok === true) {
    const entry = body.service && body.service.unit === unit ? body.service : null;
    watchHolds.set(unit, { entry, at: Date.now() });
    if (verb === "add") watchActs.set(unit, { phase: "done", verb, say: null });
    else watchActs.delete(unit);
    if (entry && entry.key !== svc.key) moved?.(svc.key, entry.key);
  } else {
    const say = res.failed ? WATCH_SAY[res.failed] : text(body?.say) || WATCH_SAY[res.status] || WATCH_SAY.other;
    watchActs.set(unit, { phase: "failed", verb, say: say.slice(0, 300) });
    if (body?.error === "not-allowed") askWho();      // who may act has changed since we asked
  }
  tell();
}

// ---------------------------------------------------------------- the promise at the foot of the page

/** One true sentence on what this Nadi does, for what its settings have switched on (snapshot.actions). */
export function footPromise(actions) {
  const agent = actions?.agent === true;
  const things = [actions?.demos === true && "a demo", actions?.services === true && "a service"].filter(Boolean).join(" or ");
  if (agent && things) return `It looks, and only when you tell it to does it ask an agent, or stop or start ${things}.`;
  if (things) return `It looks, and stops or starts ${things} only when you tell it to.`;
  if (actions?.watch === true) {
    return agent ? "It looks, and only when you tell it to does it ask an agent, or add a service to its settings."
      : "It looks, and adds a service to its own settings only when you tell it to.";
  }
  if (agent) return "It only looks, and asks an agent to look closer when you tell it to.";
  return "It only looks, it never changes anything.";
}
