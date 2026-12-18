// Nadi: the logs panel (API.md "Logs"). The newest lines of a service's or a job's log, newest at
// the bottom, live while the panel is open. On a laptop it is a panel from the right; on a phone a
// sheet the height of the screen. Same frame as the detail sheet (<dialog id="logs"> in index.html).
//
// What other parts call:
//
//   openLogs({ kind, key, until, name, from })
//     kind   "service" | "job" | "upgrade" (no key for "upgrade": the log of "Install updates")
//     key    the entry's key in the snapshot
//     until  Unix seconds, or left out. Set: the lines up to that moment, "Up to <time>", no
//            following (Rewind). Left out while logsMoment() holds a moment: that moment.
//     name   what the title says; left out, it is looked up in the snapshot
//     from   where the focus goes back to when the panel closes; left out, what has it now
//
//   mayReadLogs(target, st)   true when this visitor may read that log in reading `st`: /api/me says
//                             may_read_logs, the snapshot's actions.logs is on, and (for a service or
//                             a job) its entry has logs: true. "See the logs" shows only then.
//   logsButton(target, st)    a "See the logs" button (data-act="logs") that opens it, or null when
//                             mayReadLogs says no. For the server card: logsButton({ kind: "upgrade" }).
//   logsMoment(ts)            Rewind: the page shows this moment (Unix seconds), or null for now. A
//                             panel opened while it is set shows the lines up to it.
//   closeLogs()               close the panel if it is open.
//
// Log lines are text someone else wrote. They go onto the page as text nodes only, never as HTML
// and never as a link, and they are never kept: not in localStorage, not in the offline copy, not
// in any cache. Closing the panel forgets every line.

import { $, h, setText, reducedMotion, copyText } from "./dom.js";
import { isNum, clock, when, dayDiff, dayHeading } from "./format.js";
import { icon, levelIcon, LEVEL_WORD } from "./icons.js";
import { state } from "./store.js";
import { me, askWho } from "./actions.js";
import { coverLotus } from "./lotus.js";

const KINDS = ["service", "job", "upgrade"];
const EVERY_MS = 3000;           // a new look while the panel is open and the tab is seen
const RETRY_MS = 1000;           // after a 429, unless the answer says otherwise
const KEEP_LINES = 200;          // lines kept on the panel while it follows; the oldest go first
const WAIT_MS = 15000;           // an answer that takes longer than this is given up on
const ERROR_PRIORITY = 3;        // journald's err; 0 to 3 are marked
const COPIED_MS = 2200;
const SHEET_MS = 320;

const SAY = {
  offline: "The logs come from the server, and this device is offline. They come back when it is online.",
  lost: "The server does not answer right now. Nadi keeps trying.",
  "bad-request": "Nadi could not read that request.",
  "not-allowed": "This device may not read the logs.",
  "no-such-log": "Nadi has no log for that.",
  "too-many": "Nadi is reading other logs right now. It tries again in a second.",
  failed: "Nadi could not read the log on the server. Nadi's own log there says why.",
  "not-enabled": "This Nadi shows no logs. They are switched on in the settings file.",
  empty: "It has written nothing that is still kept.",
  "empty-until": "Nothing was kept from before that moment.",
  "no-access": "Nadi's account may not read the system's logs. Add it to the adm group, then restart Nadi.",
  slow: "The log took longer than 5 seconds to read. These are the lines that came.",
  skipped: "More lines came than fit, so some were left out here.",
};
// what the status line says (and a screen reader hears, once, when it changes)
const FOLLOW = {
  loading: "Reading the log",
  following: "Following new lines",
  hidden: "Paused while this tab is hidden",
  retrying: "Lost touch. Trying again",
  offline: "Paused while this device is offline",
  stopped: "Not following",
};

let dialog = null, titleEl = null, body = null;
const p = {};                    // the parts of the panel
let target = null;               // { kind, key, until, name } while open
let lines = [];                  // the lines shown (not the headings), in memory only while the panel is open
let cursor = null;
let lastDay = null;              // the day of the newest line shown: a new day gets a heading
let timer = 0, closeTimer = 0, copiedTimer = 0;
let asking = null;               // the AbortController of the request under way
let round = 0;                   // grows on every open and close: a late answer of an earlier round is dropped
let follow = "loading";
let lastFocus = null;
let moment = null;               // Rewind's moment, or null

// ---------------------------------------------------------------- who may read what

const nameOf = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

function entryOf(t, st) {
  const list = t.kind === "service" ? st?.services : t.kind === "job" ? st?.jobs : null;
  return Array.isArray(list) ? list.find((x) => x && x.key === t.key) || null : null;
}

function clean(t) {
  if (!t || !KINDS.includes(t.kind)) return null;
  if (t.kind === "upgrade") return { kind: "upgrade", key: null };
  const key = nameOf(t.key);
  return key ? { kind: t.kind, key } : null;
}

/** May this visitor read this log, in this reading? */
export function mayReadLogs(t, st = state) {
  const c = clean(t);
  if (!c || me.may_read_logs !== true || st?.actions?.logs !== true) return false;
  if (c.kind === "upgrade") return true;          // the server card shows it only where "Install updates" is set up
  return entryOf(c, st)?.logs === true;
}

/** A "See the logs" button that opens the panel, or null when this visitor may not read that log. */
export function logsButton(t, st = state, { cls = "svc-btn", label = "See the logs" } = {}) {
  if (!mayReadLogs(t, st)) return null;
  const btn = h("button", { type: "button", class: cls, dataset: { act: "logs" } }, icon("terminal"), h("span", { text: label }));
  btn.addEventListener("click", () => openLogs({ ...t, from: btn }));
  return btn;
}

/** Rewind: the moment the page shows (Unix seconds), or null for now. */
export function logsMoment(ts) { moment = isNum(ts) ? ts : null; }

function titleOf(t) {
  if (t.kind === "upgrade") return "Install updates";
  const e = entryOf(t, state);
  return nameOf(t.name) || nameOf(e?.label) || t.key;
}

// ---------------------------------------------------------------- the panel

const isWide = () => matchMedia("(min-width: 1024px)").matches;

function build() {
  p.kicker = h("p", { class: "kicker logs-kicker" });
  p.unit = h("span", { class: "logs-unit" });
  p.dot = h("span", { class: "logs-dot", "aria-hidden": "true" });
  p.past = h("span", { class: "logs-past", "aria-hidden": "true" }, icon("clock"));
  p.status = h("span", { class: "logs-status-text" });
  // polite, and only ever changed when following starts, stops or fails: the lines are never read out one by one
  p.statusLine = h("p", { class: "logs-status", role: "status", "aria-live": "polite" }, p.dot, p.past, p.status);
  const face = (k, mark, words) => h("span", { class: "logs-copy-face", "aria-hidden": "true", dataset: { for: k } }, icon(mark), h("span", { text: words }));
  p.copy = h("button", { type: "button", class: "logs-copy", dataset: { act: "copy-logs", face: "copy" }, "aria-label": "Copy the lines shown" },
    face("copy", "copy", "Copy"), face("copied", "good", "Copied"));
  p.copyFail = h("p", { class: "logs-copy-fail", hidden: true }, icon("warn"),
    h("span", { text: "This browser did not allow the copy. The lines are selected: copy them by hand." }));
  p.bar = h("div", { class: "logs-bar" }, p.statusLine, p.copy);
  p.sayIcon = h("span", { class: "logs-say-icon", "aria-hidden": "true" });
  p.sayText = h("span");
  p.say = h("p", { class: "logs-say", hidden: true }, p.sayIcon, p.sayText);
  // no aria-live here: new lines arrive every few seconds and must not be read out one by one
  p.list = h("ol", { class: "logs-list", "aria-label": "Lines of the log, newest last" });
  body.append(h("div", { class: "logs-top" }, h("div", { class: "logs-what" }, p.kicker, p.unit), p.bar, p.copyFail), p.say, p.list);

  p.copy.addEventListener("click", onCopy);
}

function open(t) {
  clearTimeout(closeTimer);
  stopAsking();
  round++;
  target = t;
  forget();
  const name = titleOf(t);
  // the title says whose log it is; a screen reader hears "The log of Photo library"
  titleEl.replaceChildren(h("span", { class: "sr-only", text: "The log of " }), document.createTextNode(name));
  setText(p.kicker, t.kind === "job" ? "The log of a job" : t.kind === "upgrade" ? "The log of the updates" : "The log of a service");
  setText(p.unit, "");
  dialog.dataset.until = isNum(t.until) ? "1" : "";
  body.scrollTop = 0;
  setFollow("loading");
  if (!dialog.open) {
    lastFocus = t.from && document.contains(t.from) ? t.from : document.activeElement;
    dialog.showModal();
    dialog.style.transform = "";
    // next frame: let the closed position paint once, then slide in
    requestAnimationFrame(() => requestAnimationFrame(() => dialog.classList.add("is-open")));
  } else {
    dialog.classList.add("is-open");           // opened again while it was on its way out
  }
  document.documentElement.classList.add("sheet-open");
  coverLotus(!isWide());
  titleEl.focus({ preventScroll: true });
  ask();
}

/** Every line forgotten: the panel holds nothing once it closes. */
function forget() {
  lines = [];
  cursor = null;
  lastDay = null;
  p.list.replaceChildren();
  p.say.hidden = true;
  setText(p.sayText, "");
  p.copy.dataset.face = "copy";
  p.copy.hidden = true;
  p.copyFail.hidden = true;
  clearTimeout(copiedTimer);
}

function close() {
  if (!dialog?.open) return;
  stopAsking();
  round++;
  target = null;
  dialog.classList.remove("is-open");
  dialog.style.transform = "";
  if (!$("#detail")?.open) {
    document.documentElement.classList.remove("sheet-open");
    coverLotus(false);
  }
  const finish = () => {
    if (dialog.classList.contains("is-open")) return;
    dialog.close();
    forget();
    setText(p.status, "");
    const back = returnTo(lastFocus);
    lastFocus = null;
    if (back) back.focus({ preventScroll: true });
  };
  clearTimeout(closeTimer);
  closeTimer = setTimeout(finish, reducedMotion() ? 0 : SHEET_MS);
}

/** Where the focus goes back to: the element that opened the panel, or the same row rebuilt while
 *  the panel was open (a list is drawn again when its data changes; the row keeps its data-note-key). */
function returnTo(el) {
  if (!el) return null;
  let back = el;
  if (!document.contains(back)) {
    const key = el.dataset?.noteKey || el.dataset?.hold;
    back = key ? [...document.querySelectorAll("[data-note-key], [data-hold]")].find((x) => (x.dataset.noteKey || x.dataset.hold) === key) : null;
  }
  return back && !back.closest("[inert]") ? back : null;
}

/** Open the log of a service, a job or "Install updates". See the top of this file. */
export function openLogs(t = {}) {
  if (!dialog) return;
  const c = clean(t);
  if (!c) return;
  const until = isNum(t.until) ? t.until : moment;
  open({ ...c, until: isNum(until) ? until : null, name: nameOf(t.name), from: t.from || null });
}

/** Close the panel if it is open. */
export function closeLogs() { close(); }

// ---------------------------------------------------------------- following

function setFollow(word) {
  follow = word;
  dialog.dataset.follow = word;
  // only a change is written, so the polite status speaks when following starts, stops or fails, and not otherwise
  setText(p.status, isNum(target?.until) && word === "stopped" ? `Up to ${when(target.until)}` : FOLLOW[word]);
}

function stopAsking() {
  clearTimeout(timer);
  timer = 0;
  asking?.abort();
  asking = null;
}

function later(ms) {
  clearTimeout(timer);
  timer = setTimeout(ask, ms);
}

function url(t) {
  const q = new URLSearchParams({ kind: t.kind });
  if (t.key) q.set("key", t.key);
  if (isNum(t.until)) q.set("until", String(Math.floor(t.until)));
  else if (cursor) q.set("after", cursor);
  return "/api/logs?" + q.toString();
}

async function ask() {
  timer = 0;
  if (!target || asking) return;
  // a hidden tab asks nothing while it follows; "visibilitychange" picks it up again
  if (document.hidden && !isNum(target.until)) { setFollow("hidden"); return; }
  if (navigator.onLine === false) { offline(); return; }
  const mine = round, t = target;
  const ctl = new AbortController();
  asking = ctl;
  const wait = setTimeout(() => ctl.abort(), WAIT_MS);
  let res = null, data = null;
  try {
    res = await fetch(url(t), { cache: "no-store", credentials: "same-origin", headers: { "X-Nadi-Action": "1" }, signal: ctl.signal });
    try { data = await res.json(); } catch { data = null; }
  } catch { res = null; }
  finally { clearTimeout(wait); if (asking === ctl) asking = null; }
  if (mine !== round || !target) return;                       // closed, or opened on something else, meanwhile
  if (!res) { (navigator.onLine === false ? offline : lost)(); return; }
  answer(res, data && typeof data === "object" ? data : null);
}

function offline() {
  if (!lines.length) notice("offline", SAY.offline);
  setFollow("offline");
}

function lost() {
  if (!lines.length) notice("lost", SAY.lost);
  setFollow("retrying");
  later(EVERY_MS);
}

/** A sentence for a refusal: the server's own words when it sent some, else ours. */
const refusal = (data, error) => (nameOf(data?.say) || SAY[error] || SAY.failed).slice(0, 300);

function answer(res, data) {
  const error = nameOf(data?.error);
  if (res.status === 200 && data && Array.isArray(data.lines)) { take(data); return; }
  if (res.status === 429) {
    const s = Number(res.headers.get("Retry-After"));
    if (!lines.length) notice("busy", SAY["too-many"]);
    later(Number.isFinite(s) && s > 0 ? Math.min(s, 30) * 1000 : RETRY_MS);
    return;
  }
  // a 502 or 503 without Nadi's own words came from something in between (a proxy, a restart): try again
  if ((res.status === 502 && error !== "failed") || (res.status === 503 && error !== "not-enabled") || res.status >= 504) { lost(); return; }
  const said = { 400: "bad-request", 403: "not-allowed", 404: "no-such-log", 502: "failed", 503: "not-enabled" }[res.status] || "failed";
  notice("refused", refusal(data, error || said));
  if (res.status === 403) askWho();          // who may read has changed since we asked: "See the logs" follows
  setFollow("stopped");
}

function take(data) {
  const st = nameOf(data.state) || "ok";
  const unit = nameOf(data.unit);
  setText(p.unit, unit ? unit + (data.scope === "system" ? ", a system unit" : data.scope === "user" ? ", a user unit" : "") : "");
  if (st === "no-access") {
    notice("no-access", nameOf(data.say) || SAY["no-access"]);
    setFollow("stopped");
    return;
  }
  const fresh = data.lines.filter((x) => x && isNum(x.ts) && typeof x.text === "string");
  if (data.skipped === true && lines.length) p.list.append(lineEl({ gap: true }));
  if (fresh.length) append(fresh);
  if (typeof data.cursor === "string" && data.cursor) cursor = data.cursor;

  if (st === "slow") notice("slow", nameOf(data.say) || SAY.slow);
  else if (!lines.length) notice("empty", nameOf(data.say) || (isNum(target.until) ? SAY["empty-until"] : SAY.empty));
  else clearNotice();

  if (data.follow === true && !isNum(target.until)) {
    setFollow("following");
    later(EVERY_MS);
  } else {
    setFollow("stopped");
  }
}

// ---------------------------------------------------------------- the lines

function notice(kind, words) {
  const level = kind === "empty" || kind === "slow" ? "info" : kind === "lost" || kind === "offline" || kind === "busy" ? "watch" : "warn";
  if (p.say.dataset.kind !== kind) {
    p.say.dataset.kind = kind;
    p.say.dataset.level = level;
    p.sayIcon.replaceChildren(level === "info" ? icon("info") : levelIcon(level));
  }
  setText(p.sayText, words);
  p.say.hidden = false;
}

function clearNotice() {
  p.say.hidden = true;
  delete p.say.dataset.kind;
}

const nearBottom = () => body.scrollHeight - body.scrollTop - body.clientHeight < 48;

function lineEl(x) {
  if (x.gap) return h("li", { class: "logs-gap" }, h("span", { text: SAY.skipped }));
  const bad = isNum(x.priority) && x.priority <= ERROR_PRIORITY;
  const li = h("li", { class: "logs-line", dataset: { level: bad ? "warn" : "" } });
  const t = h("time", { class: "logs-time", datetime: new Date(x.ts * 1000).toISOString() });
  t.textContent = clock(x.ts, true);
  li.append(t);
  if (bad) li.append(h("span", { class: "logs-level" }, levelIcon("warn"), h("span", { text: LEVEL_WORD.warn })));
  const text = h("span", { class: "logs-text" });
  text.append(document.createTextNode(x.text || " "));        // a text node: never HTML, never a link
  li.append(text);
  return li;
}

function append(items) {
  const stick = lines.length === 0 || nearBottom();
  const frag = document.createDocumentFragment();
  const now = Date.now() / 1000;
  for (const x of items) {
    const day = dayDiff(x.ts, now);
    if (day !== lastDay) {
      lastDay = day;
      frag.append(h("li", { class: "logs-day" }, h("span", { text: dayHeading(x.ts, now) })));
    }
    lines.push(x);
    frag.append(lineEl(x));
  }
  p.list.append(frag);
  // the oldest go once there are more than KEEP_LINES; a day's heading stays while a line of that day does
  for (let over = lines.length - KEEP_LINES; over > 0; over--) {
    lines.shift();
    p.list.querySelector(".logs-line")?.remove();
  }
  if (lines.length >= KEEP_LINES) {
    for (let el = p.list.firstElementChild; el && !el.classList.contains("logs-line");) {
      const next = el.nextElementSibling;
      // a gap before the first line, or a heading with no line of its own under it
      if (el.classList.contains("logs-gap") || !next || next.classList.contains("logs-day")) el.remove();
      el = next;
    }
  }
  p.copy.hidden = !lines.length;
  if (stick) body.scrollTop = body.scrollHeight;
}

/** What is shown, as plain text: one line each, time first, an error marked in words. */
function shownText() {
  const out = [];
  for (const el of p.list.children) {
    if (!el.classList.contains("logs-line")) { out.push("— " + el.textContent + " —"); continue; }
    const time = el.querySelector(".logs-time")?.textContent || "";
    const level = el.querySelector(".logs-level")?.textContent || "";
    const text = el.querySelector(".logs-text")?.textContent || "";
    out.push([time, level ? `[${level}]` : "", text].filter(Boolean).join("  "));
  }
  return out.join("\n");
}

async function onCopy() {
  const words = shownText();
  if (!words) return;
  const done = await copyText(words, dialog);
  clearTimeout(copiedTimer);
  p.copyFail.hidden = done;
  p.copy.dataset.face = done ? "copied" : "copy";
  if (done) {
    copiedTimer = setTimeout(() => { p.copy.dataset.face = "copy"; }, COPIED_MS);
    say("Copied");
  } else {
    getSelection()?.selectAllChildren(p.list);
    say(p.copyFail.textContent);
  }
}

/** For a screen reader, once: the copy went through or did not. */
function say(words) {
  setText(p.sayLive, "");
  setTimeout(() => setText(p.sayLive, words), 60);
}

// ---------------------------------------------------------------- the phone's drag

function initDrag() {
  const grab = $(".sheet-grab", dialog), head = $(".sheet-head", dialog);
  let startY = 0, dy = 0, dragging = false, t0 = 0;
  const onDown = (e) => {
    if (isWide() || e.target.closest("button")) return;
    dragging = true; startY = e.clientY; dy = 0; t0 = performance.now();
    dialog.classList.add("is-dragging");
    try { e.currentTarget.setPointerCapture?.(e.pointerId); } catch { /* a pointer that is already gone */ }
  };
  const onMove = (e) => {
    if (!dragging) return;
    dy = Math.max(0, e.clientY - startY);
    dialog.style.transform = `translateY(${dy}px)`;
  };
  const onUp = () => {
    if (!dragging) return;
    dragging = false;
    dialog.classList.remove("is-dragging");
    const fast = dy / Math.max(1, performance.now() - t0) > 0.55;
    if (dy > 120 || (fast && dy > 30)) close();
    else dialog.style.transform = "";
  };
  for (const el of [grab, head]) {
    if (!el) continue;
    el.addEventListener("pointerdown", onDown);
    el.addEventListener("pointermove", onMove);
    el.addEventListener("pointerup", onUp);
    el.addEventListener("pointercancel", onUp);
  }
}

/** Once, at start. */
export function initLogs() {
  dialog = $("#logs");
  titleEl = $("#logs-title");
  body = $("#logs-body");
  if (!dialog || !titleEl || !body) { dialog = null; return; }
  build();
  p.sayLive = h("p", { class: "sr-only", "aria-live": "polite" });
  dialog.append(p.sayLive);
  $("#logs-close")?.addEventListener("click", close);
  dialog.addEventListener("cancel", (e) => { e.preventDefault(); close(); });      // Escape
  dialog.addEventListener("click", (e) => { if (e.target === dialog) close(); });   // the dimmed backdrop
  initDrag();
  document.addEventListener("visibilitychange", () => {
    if (!target || isNum(target.until) || follow === "stopped") return;
    if (document.hidden) { clearTimeout(timer); timer = 0; setFollow("hidden"); }
    else if (!asking) { setFollow(lines.length ? "following" : "loading"); ask(); }
  });
  window.addEventListener("online", () => { if (target && follow === "offline") { setFollow(lines.length ? "following" : "loading"); ask(); } });
  window.addEventListener("offline", () => { if (target && follow !== "stopped" && !isNum(target.until)) { stopAsking(); offline(); } });
}
