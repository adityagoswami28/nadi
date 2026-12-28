// Nadi: the note. A small card that opens on anything that has failed: how serious it is,
// what failed, what happens next, and (when this visitor may) a button to ask an agent.
// One card for the whole page; it opens on hover and focus with a mouse or keyboard, and on
// tap on a touch screen. See docs/design.md.
//
// How it holds together:
//   - bindNote(el, getModel) makes an element a trigger. The card itself is built once and only
//     its words change, so a reading that arrives while it is open never makes it flicker.
//   - A preview (hover, or arriving by Tab) closes by itself when the pointer or the focus leaves.
//     A press (tap, click, Enter) pins it: it stays until a tap elsewhere, Escape or its close
//     button, and the focus moves into it so a screen reader reads it and its button is one Tab away.
//   - It lives in the document, not on the screen: it scrolls with the page like the row it
//     belongs to, so a thumb scrolling a phone never sees it lag behind.
//   - It never hides part of itself. It opens on the side that has room for all of it; when a
//     press finds no such side, the page glides just far enough to make the room; and on a screen
//     shorter than the note its words scroll inside while its first line and close button stay put.

import { h, setText, reducedMotion } from "./dom.js";
import { isNum, when, ago } from "./format.js";
import { icon, levelIcon, LEVEL_WORD } from "./icons.js";
import { state, past, liveState } from "./store.js";
import { vitalOfIssue, sectionOfIssue } from "./vitals.js";
import { me, askAgent, askState, forgetAsks, onActions, threadOf, actOnService, serviceState, forgetServiceFailure } from "./actions.js";
import { revealInRoom, roomOf } from "./rooms.js";
// Run now: the part of a job's note (runnow.js)
import { fillJobPart, onRun, forgetRun } from "./runnow.js";
import { mayReadLogs, openLogs } from "./logs.js";
import { rewindOn, rewindTo, atWords } from "./rewind.js";

const LEVELS = ["ok", "watch", "warn", "crit", "info", "good"];
const WORD = { ...LEVEL_WORD, info: "Good to know", good: "Good news" };
// the small mark beside "What happens next": an icon and a word, never colour alone
const HEALS = { yes: ["mend", "Mends itself"], no: ["person", "Needs someone"], unknown: ["unknown", "Hard to say"] };
const ASK = { idle: "Ask an agent", calling: "Calling an agent", again: "Ask again" };
const EXPLAIN = "It looks, reports back and proposes a fix. It changes nothing until you answer in the thread.";
const CALLING = "It opens a thread in T3 Code. This takes a few seconds.";
const LOOKING = "An agent is looking. Open T3 Code to see the thread.";

// the buttons of a watched service. Start is one press; what interrupts something asks first.
const DO = {
  start: { word: "Start", busy: "Starting…" },
  restart: { word: "Restart", busy: "Restarting…", go: "Restart it",
    says: "It is gone for a moment and comes back. What it is doing now is cut off." },
  stop: { word: "Stop", busy: "Stopping…", go: "Stop it",
    says: "It stops now and stays off until you start it again here, or the server restarts." },
};
const ARM_MS = 250;              // "Stop it" does nothing for this long after it appears: a double tap is not a yes

const HOVER_OPEN_MS = 320;       // the short pause before a hover opens the note
const HOVER_NEXT_MS = 90;        // moving on to the next row while one is open: no need to wait again
const HOVER_CLOSE_MS = 180;      // time to cross the gap between the row and the note
const WARM_MS = 500;
const EDGE = 12;                 // the note never comes closer than this to the edge of the screen
const GAP = 7;                   // between the element and the note; the pointer bridges it
const TIP_MIN = 30;              // the pointer stays clear of the rounded corners
const PEEK = 44;                 // how much of its row stays in sight when the page moves to make room
const MIN_BODY = 96;             // the scrolling part is never squeezed below this

const canPop = typeof HTMLElement !== "undefined" && typeof HTMLElement.prototype.showPopover === "function";
const finePointer = typeof matchMedia === "function" ? matchMedia("(hover: hover) and (pointer: fine)") : { matches: false };
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const cssMs = (name, fallback) => {
  const v = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(name));
  return Number.isFinite(v) ? v : fallback;
};

let card = null;                 // the one card
const p = {};                    // its parts
let sayEl = null;                // where a keyboard preview is spoken
const bound = new WeakMap();     // trigger element -> { el, getModel, key }
let cur = null;                  // the open note: { el, getModel, key, pinned, how, side, dy, roomy, vw }
let turned = false;              // the action area has just changed shape under the reader's eyes
let shown = { key: null, phase: null };      // what the action area last showed, to animate only real changes
let asking = null;               // the question that is open: { key, verb, at }
let openTimer = 0, closeTimer = 0, hideTimer = 0, pointTimer = 0;
let closedAt = -1e9, lastTabAt = -1e9;
let scrollRaf = 0, sizeRaf = 0;
let watcher = null;              // ResizeObserver while a note is open
let down = null;                 // a press that began outside the note

// ---------------------------------------------------------------- issues as notes

/**
 * The id a row carries so the note's quiet link can lead to it. Two keys never share one: every
 * character other than a letter, a digit or "-" is written as "_<its code in hex>_", so a found
 * service's "auto.x" and a watched "auto-x" are two rows ("_" itself is written out too).
 */
export function rowId(issueKey) {
  return "at-" + String(issueKey).replace(/\.stale$/, "").replace(/[^A-Za-z0-9-]/g, (c) => "_" + c.codePointAt(0).toString(16) + "_");
}

/** Where an issue lives on the page: its vital's chart, or its row further down. */
function moreOfIssue(key) {
  const vital = vitalOfIssue(key);
  if (vital) return { href: "#/" + vital, label: "See the chart" };
  const kind = String(key).split(".")[0];
  const label = { service: "See the service", door: "See the way in", share: "See the folder", job: "See the job", update: "See the updates", unit: "See the services",
    container: "See the container" }[kind];
  const id = kind === "update" ? "updates" : rowId(key);
  const target = document.getElementById(id) ? id : sectionOfIssue(key);
  return target && label ? { href: "#" + target, label } : null;
}

/**
 * The note of one issue of the current verdict, found by its key; null when it is not showing.
 * more: false leaves out the quiet link (for a row that already is where the link would lead).
 */
export function issueModel(key, { more = true } = {}) {
  const issues = state.verdict?.issues;
  const it = Array.isArray(issues) ? issues.find((x) => x && x.key === key) : null;
  if (!it) return null;
  // Rewind: when the issue began, if that minute is kept
  const kept = liveState().rewind?.since;
  const began = !past.on && isNum(it.since) && isNum(kept) && it.since >= kept - 60 ? it.since : null;
  return {
    level: ["watch", "warn", "crit"].includes(it.level) ? it.level : "watch",
    title: it.title || "Something needs a look",
    detail: it.detail || null,
    since: isNum(it.since) ? it.since : null,
    next: it.next || null,
    selfHeals: it.self_heals === true ? true : it.self_heals === false ? false : null,
    issueKey: key,
    thread: it.thread || null,
    more: more ? moreOfIssue(key) : null,
    // the first minute kept after it began: the page shows it already wrong (the lamp out, the door shut)
    moment: began === null ? null : { ts: Math.floor(began / 60) * 60 + 60, label: "See when it started" },
  };
}

/** The log a note can lead to, from what it is about: { kind: "service" | "job" | "upgrade", key }, or null. */
function logOf(m) {
  if (m.logs && typeof m.logs === "object") return m.logs;
  if (m.service?.key) return { kind: "service", key: m.service.key, name: m.service.name };
  const k = typeof m.issueKey === "string" ? m.issueKey : "";
  const svc = /^service\.(.+)$/.exec(k), job = /^job\.(.+?)(\.stale)?$/.exec(k);
  return svc ? { kind: "service", key: svc[1] } : job ? { kind: "job", key: job[1] } : null;
}

// ---------------------------------------------------------------- the card

function build() {
  p.levelIcon = h("span", { class: "note-level-icon" });
  p.levelWord = h("span");
  p.close = h("button", { type: "button", class: "note-close", "aria-label": "Close this note" }, icon("close"));
  p.title = h("h2", { class: "note-title", id: "note-title" });
  p.detail = h("p", { class: "note-detail", id: "note-detail" });
  p.since = h("p", { class: "note-since" });

  p.markIcon = h("span", { class: "note-mark-icon" });
  p.markWord = h("span");
  p.mark = h("p", { class: "note-mark" }, p.markIcon, p.markWord);
  p.nextText = h("p", { class: "note-next-text", id: "note-next-text" });
  p.next = h("div", { class: "note-next" },
    h("div", { class: "note-next-head" }, h("p", { class: "kicker", text: "What happens next" }), p.mark),
    p.nextText);

  // "Ask an agent": one button for asking, calling and asking again, so the focus never falls out of it
  // Its three faces lie on top of each other, so the button keeps one width whatever it says.
  const face = (k, mark) => h("span", { class: "ask-face", "aria-hidden": "true", dataset: { for: k } }, mark, h("span", { text: ASK[k] }));
  p.ask = h("button", { type: "button", class: "ask", dataset: { phase: "idle", act: "agent" } },
    face("idle", icon("agent")), face("calling", h("i", { class: "ask-dot" })), face("again", icon("agent")));
  p.lineIcon = h("span", { class: "act-line-icon", "aria-hidden": "true" }, icon("warn"));
  p.lineText = h("span");
  p.line = h("p", { class: "act-line" }, p.lineIcon, p.lineText);
  p.threadLink = h("a", { class: "thread-link", target: "_blank", rel: "noopener noreferrer" }, icon("out"), h("span", { text: "Open the thread" }));
  p.looking = h("span", { class: "act-looking" }, icon("agent"), h("span", { text: LOOKING }));
  p.asked = h("span", { class: "act-asked" });
  p.thread = h("p", { class: "act-thread" }, p.threadLink, p.looking, p.asked);
  p.act = h("div", { class: "note-act", "aria-live": "polite" }, p.ask, p.thread, p.line);

  p.svc = h("div", { class: "note-svc", hidden: true, "aria-live": "polite" });
  p.extra = h("div", { class: "note-extra", hidden: true, "aria-live": "polite" });      // Running room (running.js)
  // Run now: a job's button, its press under way, and how its run went (runnow.js)
  p.job = h("div", { class: "note-svc note-job", hidden: true, "aria-live": "polite" });

  // ---- the quiet row: Open (from the extra part) and "See the logs" (logs.js opens the panel) side
  // by side, under the one thing to do (Start, Run now, Restart), with Open's own words under them
  p.logsBtn = h("button", { type: "button", class: "svc-btn note-logs-btn", dataset: { act: "logs" } }, icon("terminal"), h("span", { text: "See the logs" }));
  p.openSlot = h("span", { class: "note-open-slot" });
  p.quietSay = h("div", { class: "note-quiet-say" });
  p.logs = h("div", { class: "note-logs", hidden: true }, h("div", { class: "svc-btns note-quiet" }, p.openSlot, p.logsBtn), p.quietSay);
  // ---- end of the logs part

  p.moreLabel = h("span");
  p.more = h("a", { class: "note-more" }, p.moreLabel, icon("chevron"));
  // Rewind: the page at the minute this is about ("See this moment", "See when it started")
  p.momentLabel = h("span");
  p.moment = h("button", { type: "button", class: "note-more note-moment" }, p.momentLabel, icon("rewind"));
  p.links = h("div", { class: "note-links" }, p.more, p.moment);

  // the first line (how serious, and the close button) stays put; everything under it may scroll
  p.head = h("div", { class: "note-head" }, h("p", { class: "note-level" }, p.levelIcon, p.levelWord), p.close);
  p.body = h("div", { class: "note-in" }, p.title, p.detail, p.since, p.next, p.extra, p.svc, p.job, p.logs, p.act, p.links);
  p.logsOk = false;
  card = h("div", {
    class: "note", id: "note", role: "dialog", tabindex: "-1", hidden: true,
    "aria-labelledby": "note-title", "aria-describedby": "note-detail note-next-text",
  }, h("i", { class: "note-tip", "aria-hidden": "true" }), p.head, p.body);
  if (canPop) card.setAttribute("popover", "manual");
  card.inert = true;                         // closed: out of reach of Tab (open() lifts it)
  sayEl = h("p", { class: "sr-only", id: "note-say", "aria-live": "polite" });
  document.body.append(card, sayEl);

  p.close.addEventListener("click", () => closeAndReturn());
  // ---- the logs part: the note gives way to the panel; the panel gives the focus back to the row
  p.logsBtn.addEventListener("click", () => {
    const t = p.logs.__target, back = cur?.el || null;
    if (!t) return;
    close();
    openLogs({ ...t, from: back });
  });
  // ---- end of the logs part
  p.ask.addEventListener("click", () => {
    if (p.ask.dataset.phase === "calling" || !shown.key) return;      // one press, one request
    askAgent(shown.key);
  });
  p.more.addEventListener("click", follow);
  p.moment.addEventListener("click", () => {
    const ts = Number(p.moment.dataset.ts);
    close();
    rewindTo(ts, { focus: true });
  });
  card.addEventListener("pointerenter", (e) => { if (e.pointerType !== "touch") clearTimeout(closeTimer); });
  card.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") leaveSoon(); });
  card.addEventListener("focusout", focusCheckSoon);
  p.body.addEventListener("scroll", markEnds, { passive: true });
}

/** A note too tall for the screen fades at the edge where more words wait, until that end is reached. */
function markEnds() {
  card.classList.toggle("is-scrolled", p.body.scrollTop > 2);
  card.classList.toggle("is-end", p.body.scrollTop + p.body.clientHeight >= p.body.scrollHeight - 2);
}

function read(b) {
  try { return b.getModel() || null; }
  catch (err) { console.error("[nadi] a note could not be read", err); return null; }
}

/** Put a model's words into the card. Called on every reading while it is open: only changes touch the page. */
function fill(m) {
  const level = LEVELS.includes(m.level) ? m.level : "info";
  if (card.dataset.level !== level) {
    card.dataset.level = level;
    p.levelIcon.replaceChildren(levelIcon(level));
  }
  setText(p.levelWord, m.kicker || WORD[level]);
  setText(p.title, m.title || "Something needs a look");
  setText(p.detail, m.detail || "");
  p.detail.hidden = !m.detail;
  // a note of the past is read-only and says which minute it is about
  setText(p.since, past.on && isNum(past.at) ? "At " + atWords(past.at) : isNum(m.since) ? "Since " + when(m.since) : "");
  p.since.hidden = !(past.on && isNum(past.at)) && !isNum(m.since);

  const heals = m.selfHeals === true ? "yes" : m.selfHeals === false ? "no" : "unknown";
  p.next.hidden = !m.next && heals === "unknown";
  if (p.mark.dataset.heals !== heals) {
    p.mark.dataset.heals = heals;
    p.markIcon.replaceChildren(icon(HEALS[heals][0]));
  }
  setText(p.markWord, HEALS[heals][1]);
  setText(p.nextText, m.next || "");
  p.nextText.hidden = !m.next;

  fillExtra(m);
  fillService(m);
  if (fillJobPart(p.job, m, JOB_CTX)) turned = true;         // Run now (runnow.js)
  fillLogs(m);
  fillAct(m);

  const more = m.more && m.more.href && m.more.label ? m.more : null;
  p.more.hidden = !more;
  if (more) {
    if (p.more.getAttribute("href") !== more.href) p.more.setAttribute("href", more.href);
    setText(p.moreLabel, more.label);
  }
  const moment = m.moment && isNum(m.moment.ts) && rewindOn() ? m.moment : null;
  p.moment.hidden = !moment;
  if (moment) {
    p.moment.dataset.ts = String(moment.ts);
    setText(p.momentLabel, moment.label || "See this moment");
  }
  p.links.hidden = p.more.hidden && p.moment.hidden;
}

/** What can be done to a watched service: its buttons, the question one of them asks, or the press under way. */
function fillService(m) {
  const svc = past.on ? null : m.service || null;         // the past cannot be pressed
  const act = svc ? serviceState(svc.key) : null;
  const working = act?.phase === "working";
  const may = !!svc && state.actions?.services === true && me.can_act === true;
  const can = may ? svc.can.filter((verb) => Object.hasOwn(DO, verb)) : [];
  if (asking && (working || asking.key !== svc?.key || !can.includes(asking.verb))) asking = null;   // it stopped by itself, say
  const line = !working && act?.phase === "failed" ? act.say : "";
  const sig = svc && (working || can.length || line)
    ? JSON.stringify([svc.key, svc.name, working && act.verb, asking?.verb, can, line, !!m.issueKey]) : "";
  if (p.svc.dataset.sig === sig) return;
  const fresh = !!p.svc.dataset.sig && !!sig;          // it changed under the reader's eyes
  const hadFocus = p.svc.contains(document.activeElement);
  p.svc.dataset.sig = sig;
  p.svc.hidden = !sig;

  const button = (cls, children, onclick) => {
    const el = h("button", { type: "button", class: "svc-btn" + cls, dataset: { act: "service" } }, children);
    el.addEventListener("click", () => { pin(); onclick(); });
    return el;
  };
  const parts = [];
  if (working) {
    parts.push(h("p", { class: "svc-busy" }, h("i", { class: "ask-dot", "aria-hidden": "true" }), h("span", { text: DO[act.verb].busy })));
  } else if (asking) {
    const { key, verb } = asking;
    parts.push(
      h("p", { class: "svc-ask-title", text: `${DO[verb].word} ${svc.name}?` }),
      h("p", { class: "svc-ask-text", text: DO[verb].says }),
      h("div", { class: "svc-btns is-even" },
        button("", "Keep it running", () => { asking = null; turn(); }),
        button(" is-main", DO[verb].go, () => {
          if (!asking || performance.now() - asking.at < ARM_MS) return;
          actOnService(key, verb);
        })));
  } else if (sig) {
    if (can.length) parts.push(h("div", { class: "svc-btns" }, can.map((verb) =>
      button(verb === "start" && !m.issueKey ? " is-main" : "", [icon(verb), h("span", { text: DO[verb].word })], () => {
        forgetServiceFailure(svc.key);
        if (!DO[verb].go) { actOnService(svc.key, verb); return; }
        asking = { key: svc.key, verb, at: performance.now() };
        turn();
      }))));
    if (line) parts.push(h("p", { class: "act-line", dataset: { kind: "fail" } }, h("span", { class: "act-line-icon", "aria-hidden": "true" }, icon("warn")), h("span", { text: line })));
  }
  p.svc.replaceChildren(...parts);
  p.svc.classList.toggle("is-asking", !!asking);
  p.svc.classList.remove("is-arriving");
  if (!fresh) return;
  turned = true;
  if (!reducedMotion()) {
    void p.svc.offsetWidth;
    p.svc.classList.add("is-arriving");
  }
  // The pressed button is gone. The focus goes to the note, never to "Stop it": a held Enter key must not answer it.
  if (hadFocus) card.focus({ preventScroll: true });
}

// ---- the logs part
/** "See the logs": what m.logs names, a service (m.service) or the service or job an issue is about, only for who may read it. */
function fillLogs(m) {
  // In the past this same button opens the lines up to the minute the page shows (Rewind sets
  // logsMoment), and `state` is that moment, which says which logs it may lead to.
  const t = logOf(m);
  const ok = !!t && mayReadLogs(t, state);
  p.logs.__target = ok ? t : null;
  p.logsOk = ok;
  paintQuiet();
}

/** The quiet row shows when it holds Open or "See the logs". */
function paintQuiet() {
  p.logsBtn.hidden = !p.logsOk;
  p.logs.hidden = !p.logsOk && !p.openSlot.firstChild;
}
// ---- end of the logs part

/** Only the note's own state changed: show it, and bring what is new into sight. */
function turn() { turned = true; refresh(); }

// ---------------------------------------------------------------- the Running room's part (running.js)
// A model may carry `extra: { sig, build(api) }`: the Open link, the lines to paste for a service Nadi
// found by itself, a container's Restart and its question. build() is called only when sig changes,
// so a reading never rebuilds a button under a finger. api.pin() keeps the note; noteTurn() shows a
// change of the note's own state (a question opened, a press came back).

function fillExtra(m) {
  // Rewind: every extra part is about now (Open, the lines to paste with Copy, Restart and its
  // question, a press under way), so a note of the past has none
  const x = !past.on && m.extra && typeof m.extra.build === "function" ? m.extra : null;
  const sig = x ? String(x.sig) : "";
  if (p.extra.dataset.sig === sig) return;
  const fresh = !!p.extra.dataset.sig && !!sig;
  const hadFocus = p.extra.contains(document.activeElement);
  p.extra.dataset.sig = sig;
  let parts = [];
  if (x) {
    try { parts = x.build({ pin }) || []; }
    catch (err) { console.error("[nadi] a note's part could not be built", err); }
  }
  // Open and its words go to the quiet row, beside "See the logs"; the rest stands here
  const place = (el) => (el instanceof HTMLElement ? el.dataset.place : null);
  p.openSlot.replaceChildren(...parts.filter((el) => place(el) === "quiet"));
  p.quietSay.replaceChildren(...parts.filter((el) => place(el) === "quiet-say"));
  parts = parts.filter((el) => !place(el));
  paintQuiet();
  p.extra.hidden = !parts.length;
  p.extra.replaceChildren(...parts);
  p.extra.classList.remove("is-arriving");
  if (!fresh) return;
  turned = true;
  if (!reducedMotion()) {
    void p.extra.offsetWidth;
    p.extra.classList.add("is-arriving");
  }
  // the pressed button is gone: the focus waits on the note, never on the button that answers a question
  if (hadFocus) card.focus({ preventScroll: true });
}

/** The note's own state changed (running.js): show it now. */
export function noteTurn() { if (cur) turn(); }

// Run now (runnow.js) fills its part of the note with these
const JOB_CTX = { pin: () => pin(), turn: () => turn(), focusCard: () => card.focus({ preventScroll: true }) };

/** The action area: the button, its "calling", the thread it turned into, or the server's sentence. */
function fillAct(m) {
  if (past.on) {                                          // the past cannot be pressed
    p.act.hidden = true;
    shown = { key: null, phase: null };
    return;
  }
  const key = typeof m.issueKey === "string" && m.issueKey ? m.issueKey : null;
  const local = key ? askState(key) : null;
  const thread = threadOf(m.thread) || local?.thread || null;       // what the server says wins; ours bridges the first seconds
  const phase = thread ? "done" : local?.phase === "calling" ? "calling" : local?.phase === "failed" ? "failed" : "idle";
  const may = !!key && state.actions?.agent === true && me.can_act === true;
  const button = phase === "calling" || (phase !== "done" && may);
  const line = phase === "failed" ? local.say : !button ? "" : phase === "calling" ? CALLING : EXPLAIN;

  const changed = key !== null && shown.key === key && shown.phase !== phase;
  const hadFocus = document.activeElement === p.ask;
  shown = { key, phase };

  p.act.hidden = !(thread || button || line);
  p.ask.hidden = !button;
  if (button) {
    const face = phase === "calling" ? "calling" : phase === "failed" ? "again" : "idle";
    if (p.ask.dataset.phase !== face) p.ask.dataset.phase = face;
    p.ask.setAttribute("aria-label", ASK[face]);
    p.ask.setAttribute("aria-disabled", String(face === "calling"));
  }

  p.line.hidden = !line;
  setText(p.lineText, line || "");
  const kind = phase === "failed" ? "fail" : "plain";
  if (p.line.dataset.kind !== kind) p.line.dataset.kind = kind;

  p.thread.hidden = !thread;
  if (thread) {
    p.threadLink.hidden = !thread.link;
    p.looking.hidden = !!thread.link;
    if (thread.link && p.threadLink.getAttribute("href") !== thread.link) p.threadLink.setAttribute("href", thread.link);
    setText(p.asked, isNum(thread.ts) ? "Asked " + ago(thread.ts) : "");
  }

  if (changed && cur) {
    turned = true;
    // the button became a link (or a sentence) under the reader's eyes: let the new thing settle in once
    const fresh = phase === "done" ? p.thread : phase === "failed" ? p.line : null;
    if (fresh && !reducedMotion()) {
      fresh.classList.remove("is-arriving");
      void fresh.offsetWidth;
      fresh.classList.add("is-arriving");
    }
    if (hadFocus && phase === "done") (thread.link ? p.threadLink : card).focus({ preventScroll: true });
  }
}

/** Say the part of a note the row itself does not already say (for someone arriving by keyboard). */
function announce(m) {
  const heals = m.selfHeals === true ? "yes" : m.selfHeals === false ? "no" : null;
  const parts = [];
  if (m.next) parts.push("What happens next: " + m.next);
  if (heals) parts.push(HEALS[heals][1] + ".");
  parts.push("Press Enter to open the note.");
  sayEl.textContent = parts.join(" ");
}

// ---------------------------------------------------------------- where it goes

function insets() {
  const cs = getComputedStyle(document.documentElement);
  const px = (name) => parseFloat(cs.getPropertyValue(name)) || 0;
  return { t: px("--safe-t"), b: px("--safe-b"), l: px("--safe-l"), r: px("--safe-r") };
}

/** How tall the card wants to be with nothing scrolling inside it. */
function fullHeight() {
  return card.offsetHeight - p.body.offsetHeight + p.body.scrollHeight;
}

/** Keep the card within this much height: past it, the words scroll inside. Returns the card's height. */
function limit(room) {
  const tall = fullHeight() > room + 0.5;
  const chrome = card.offsetHeight - p.body.offsetHeight;
  const max = tall ? Math.max(MIN_BODY, Math.floor(room) - chrome) + "px" : "";
  if (p.body.style.maxHeight !== max) p.body.style.maxHeight = max;
  card.classList.toggle("is-tall", tall);
  if (tall) markEnds();
  return card.offsetHeight;
}

/**
 * Whether a card put there would lie over the lotus and its legend: the one picture on the page
 * a note keeps clear of. Beside the verdict (a tablet) the whole column under the picture counts,
 * so the notes of all the issues open the same way.
 */
function overLotus(x, y, w, hgt) {
  const stage = document.querySelector(".lotus-stage");
  if (!stage || stage.contains(cur.el)) return false;
  const r = stage.getBoundingClientRect();
  if (!r.width || x >= r.right - 8 || x + w <= r.left + 8) return false;
  return !!cur.el.closest(".hero") || (y < r.bottom && y + hgt > r.top);
}

/**
 * Place the card by its element.
 *   false   only follow the element, on the side the card already has, so a note someone is
 *           reading never jumps to the other side;
 *   "open"  choose the side and the height (a preview: the page is never moved under a pointer);
 *   "move"  the same for a press: when no side has room for all of it, the page moves to make room;
 *   "fit"   keep the side, look at the height again (the window, or the note's own words, changed);
 *   "grow"  the same, and bring into sight what has just grown under the reader's eyes (on the other
 *           side when it could never be scrolled into sight on this one).
 */
function place(mode) {
  if (!cur || !cur.el.isConnected) return;
  const a = cur.el.getBoundingClientRect();
  if (!a.width && !a.height) return;
  const w = card.offsetWidth;
  let hgt = card.offsetHeight;
  const aimEl = cur.el.querySelector("[data-note-aim]");
  const aimBox = aimEl ? aimEl.getBoundingClientRect() : a;
  const aim = aimBox.left + aimBox.width / 2;
  let top0 = 0, bottom0 = 0;

  if (mode) {
    const vw = document.documentElement.clientWidth, vh = window.innerHeight;
    const safe = insets();
    const inDialog = !!cur.el.closest("dialog");
    const bar = inDialog ? null : document.querySelector(".topbar");
    top0 = (bar ? Math.max(0, bar.getBoundingClientRect().bottom) : safe.t) + 8;
    bottom0 = vh - EDGE - safe.b;
    // On a phone the tabs (and Rewind's time bar, when it is out) stand at the bottom of the screen:
    // a note ends above them. From a tablet up the tabs are a strip that sticks under the top bar, and
    // the time bar is docked at the bottom: a note keeps clear of the strip once it has stuck.
    if (!inDialog) {
      for (const el of document.querySelectorAll(".tabbar:not([hidden]), .timebar:not([hidden])")) {
        const r = el.getBoundingClientRect();
        if (r.top > vh / 2) bottom0 = Math.min(bottom0, r.top - 8);
        else if (r.top <= top0 - 8 + 1 && r.bottom > top0 - 8) top0 = r.bottom + 8;
      }
    }
    cur.vw = vw;
    cur.left0 = EDGE + safe.l;
    cur.right0 = vw - EDGE - safe.r;
    const screen = bottom0 - top0;                       // the most of the screen a note may take
    const below = bottom0 - (a.bottom + GAP), above = a.top - GAP - top0;
    // with its row still in sight above or below it
    const withRow = screen - GAP - Math.min(PEEK, a.height);

    // Grown upwards, further than the page can still be scrolled: its first line and the close button
    // would be out of reach for good. So this one time an open note may change its side.
    if (mode === "grow" && cur.side === "top" && cur.roomy) {
      const room = roomOf(cur.el);
      if (Math.min(fullHeight(), withRow) - above > (room ? room.scrollTop : window.scrollY)) mode = "move";
    }

    if (mode === "open" || mode === "move") {
      const full = fullHeight();
      const roomR = cur.right0 - (a.right + GAP), roomL = a.left - GAP - cur.left0;
      let flank = null;
      if (finePointer.matches && vw >= 720 && a.width >= 200) {
        // a row in a list, and a mouse: beside it, so the rows below stay free for the pointer
        const sideH = Math.min(full, screen);
        const y = clamp(a.top - 12, top0, Math.max(top0, bottom0 - sideH));
        const free = (side) => (side === "right" ? roomR : roomL) >= w &&
          !overLotus(side === "right" ? a.right + GAP : a.left - GAP - w, y, w, sideH);
        flank = free("right") ? "right" : free("left") ? "left" : null;
      }
      // a note that was pressed open may ask the page to move for it, now and when its words change
      cur.roomy = mode === "move" && !inDialog;
      if (flank) cur.side = flank;
      else if (full <= below) cur.side = "bottom";
      else if (full <= above) cur.side = "top";
      else if (cur.roomy) {
        // Neither side has room for all of it. The note lives in the page, so the page can make the
        // room: it goes to the side that asks for the shorter move, if the page can move that far.
        const tall = Math.min(full, Math.max(withRow, 0));
        const down = tall - below, up = tall - above;
        // what scrolls is the page, or on a phone the room the element stands in
        const room = roomOf(cur.el), page = document.scrollingElement || document.documentElement;
        const at = room ? room.scrollTop : window.scrollY;
        const most = room ? room.scrollHeight - room.clientHeight : page.scrollHeight - vh;
        const canDown = at + down <= most + 1, canUp = at - up >= 0;
        if (canDown && (down <= up || !canUp)) cur.side = "bottom";
        else if (canUp) cur.side = "top";
        else { cur.side = below >= above ? "bottom" : "top"; cur.roomy = false; }
      } else cur.side = below >= above ? "bottom" : "top";
    }

    const sideways = cur.side === "left" || cur.side === "right";
    const there = cur.side === "bottom" ? below : above;
    hgt = limit(sideways ? screen : cur.roomy ? Math.max(withRow, there) : there);
    if (sideways) cur.dy = clamp(a.top - 12, top0, Math.max(top0, bottom0 - hgt)) - a.top;
  }

  let x, y, tip, ox, oy;
  if (cur.side === "left" || cur.side === "right") {
    x = cur.side === "right" ? a.right + GAP : a.left - GAP - w;
    y = a.top + cur.dy;
    tip = clamp(a.top + a.height / 2 - y, Math.min(TIP_MIN, hgt / 2), Math.max(hgt / 2, hgt - TIP_MIN));
    ox = cur.side === "right" ? 0 : w;
    oy = tip;
  } else {
    // line up with the nearer edge of the element, or sit centred on a small one
    const rel = (aim - a.left) / Math.max(1, a.width);
    x = rel < 1 / 3 ? Math.min(a.left, aim - TIP_MIN) : rel > 2 / 3 ? Math.max(a.right, aim + TIP_MIN) - w : aim - w / 2;
    x = clamp(x, cur.left0, Math.max(cur.left0, cur.right0 - w));
    y = cur.side === "bottom" ? a.bottom + GAP : a.top - GAP - hgt;
    tip = clamp(aim - x, Math.min(TIP_MIN, w / 2), Math.max(w / 2, w - TIP_MIN));
    ox = tip;
    oy = cur.side === "bottom" ? 0 : hgt;
  }

  // The card is placed in the document (it scrolls with the page). Where there is no top layer and
  // it sits inside a dialog, that dialog is what it is measured from.
  let fromX = -window.scrollX, fromY = -window.scrollY;
  if (!canPop && card.parentNode !== document.body) {
    const host = card.parentNode.getBoundingClientRect();
    fromX = host.left; fromY = host.top;
  }
  const sig = [cur.side, Math.round(x - fromX), Math.round(y - fromY), Math.round(tip), Math.round(ox), Math.round(oy)].join(" ");
  if (card.__place !== sig) {
    card.__place = sig;
    card.dataset.side = cur.side;
    card.style.left = Math.round(x - fromX) + "px";
    card.style.top = Math.round(y - fromY) + "px";
    card.style.setProperty("--tip", Math.round(tip) + "px");
    card.style.setProperty("--ox", Math.round(ox) + "px");
    card.style.setProperty("--oy", Math.round(oy) + "px");
  }

  // The page makes room: just far enough for the whole note to be seen, and no further.
  if ((mode === "move" || mode === "grow") && cur.roomy) {
    const over = y + hgt - bottom0, under = top0 - y;
    const by = over > 1 ? Math.min(over, Math.max(0, y - top0)) : under > 1 ? -Math.min(under, Math.max(0, bottom0 - y - hgt)) : 0;
    if (Math.abs(by) > 1) (roomOf(cur.el) || window).scrollBy({ top: Math.round(by), behavior: reducedMotion() ? "auto" : "smooth" });
  }
}

function onScroll() {
  if (scrollRaf) return;
  scrollRaf = requestAnimationFrame(() => {
    scrollRaf = 0;
    // in a room on a phone: a row that has scrolled out of its room takes its note with it
    const room = cur && roomOf(cur.el);
    if (room) {
      const r = room.getBoundingClientRect(), a = cur.el.getBoundingClientRect();
      if (a.bottom < r.top || a.top > r.bottom) { close(); return; }
    }
    place(false);
  });
}
// A phone's bars sliding in and out change only the height: the note keeps its side. A screen
// turned on its side is a new screen: choose again.
const onResize = () => {
  if (!cur) return;
  place(document.documentElement.clientWidth === cur.vw ? "fit" : cur.pinned ? "move" : "open");
};

function watch() {
  window.addEventListener("scroll", onScroll, { capture: true, passive: true });
  window.addEventListener("resize", onResize, { passive: true });
  if (typeof ResizeObserver !== "function") return;
  // the element or the page changing size means the layout moved; an element that was taken away reports it too
  // (looked at on the next frame: the look may change the card's own height, which an observer
  // must not do while it is being told about sizes)
  watcher = watcher || new ResizeObserver(() => {
    cancelAnimationFrame(sizeRaf);
    sizeRaf = requestAnimationFrame(() => {
      if (!cur) return;
      if (!cur.el.isConnected) close(); else place("fit");
    });
  });
  watcher.observe(cur.el);
  watcher.observe(card);
  watcher.observe(document.body);
}

function unwatch() {
  window.removeEventListener("scroll", onScroll, { capture: true });
  window.removeEventListener("resize", onResize);
  watcher?.disconnect();
}

// ---------------------------------------------------------------- opening and closing

function mount(el) {
  // inside an open dialog everything outside it is out of reach, so the card moves in with its element
  const host = el.closest("dialog[open]") || document.body;
  if (card.parentNode !== host) {
    if (canPop && isPopped()) card.hidePopover();
    host.append(card);
  }
  card.hidden = false;
  if (canPop && !isPopped()) card.showPopover();
}

function isPopped() {
  try { return card.matches(":popover-open"); } catch { return false; }
}

function open(b, how) {
  const model = read(b);
  if (!model) return;
  if (!card) build();
  clearTimeout(openTimer); clearTimeout(closeTimer); clearTimeout(hideTimer);
  if (cur) { cur.el.setAttribute("aria-expanded", "false"); unwatch(); }
  cur = { el: b.el, getModel: b.getModel, key: b.key, pinned: how === "press", how, side: "bottom", dy: 0, left0: EDGE, right0: 0, roomy: false, vw: 0 };
  mount(b.el);
  card.inert = false;
  shown = { key: null, phase: null };
  asking = null;
  delete p.svc.dataset.sig;                  // what is in there belongs to the note before
  delete p.extra.dataset.sig;
  p.body.style.maxHeight = "";
  p.body.scrollTop = 0;
  card.classList.remove("is-tall", "is-scrolled", "is-end");
  fill(model);
  turned = false;
  card.classList.toggle("is-pinned", cur.pinned);
  // start from the closed shape with no transition, so it always grows out of this element
  card.style.transition = "none";
  card.classList.remove("is-open");
  card.__place = null;
  // a press may move the page to make room; a preview never moves anything under the pointer
  place(how === "press" ? "move" : "open");
  void card.offsetWidth;
  card.style.transition = "";
  card.classList.add("is-open");
  b.el.setAttribute("aria-expanded", "true");
  watch();
  if (how === "press") card.focus({ preventScroll: true });
  else if (how === "focus") announce(model);
}

function close() {
  clearTimeout(openTimer); clearTimeout(closeTimer);
  if (!cur) return;
  cur.el.setAttribute("aria-expanded", "false");
  const last = read(cur);
  const key = last?.service?.key;
  if (key) forgetServiceFailure(key);
  if (typeof last?.extra?.closed === "function") last.extra.closed();      // running.js forgets a failed try
  if (last?.job?.key) forgetRun(last.job.key);           // Run now: a failed try is forgotten with its note
  asking = null;
  cur = null;
  closedAt = performance.now();
  unwatch();
  if (sayEl) sayEl.textContent = "";
  card.classList.remove("is-open");
  // A closed note is out of reach at once, not only once it has faded: Tab past the end of the page
  // must never land in it (it is the last thing in the document) and loop back to its row.
  card.inert = true;
  clearTimeout(hideTimer);
  hideTimer = setTimeout(() => {
    if (cur) return;
    card.hidden = true;
    if (canPop && isPopped()) card.hidePopover();
  }, reducedMotion() ? 0 : cssMs("--t-quick", 120) + 40);
}

/** Close, and give the focus back to the element the note belongs to when the focus was in the note. */
function closeAndReturn() {
  if (!cur) return;
  const el = cur.el;
  const back = card.contains(document.activeElement) || document.activeElement === el;
  close();
  if (back && el.isConnected) el.focus({ preventScroll: true });
}

function pin() {
  if (!cur || cur.pinned) return;
  cur.pinned = true;
  card.classList.add("is-pinned");
  // A preview takes only the room its side has. Kept, it may have all of itself seen: it stays on
  // its side, and the page moves for it like for any note that was pressed open.
  if (card.classList.contains("is-tall") && (cur.side === "top" || cur.side === "bottom") && !cur.el.closest("dialog")) {
    cur.roomy = true;
    place("grow");
  }
}

function refresh() {
  if (!cur) return;
  if (!cur.el.isConnected) { close(); return; }
  const model = read(cur);
  if (!model) { close(); return; }
  fill(model);
  // what the reader has just asked for (the thread, or the reason it failed) is brought into sight
  place(turned && cur.pinned ? "grow" : false);
  turned = false;
}

/** The pointer left the element or the card: a preview closes unless the pointer comes back or the keyboard holds it. */
function leaveSoon() {
  clearTimeout(closeTimer);
  if (!cur || cur.pinned) return;
  closeTimer = setTimeout(() => {
    if (!cur || cur.pinned) return;
    const a = document.activeElement;
    if (a === cur.el || card.contains(a)) return;
    close();
  }, HOVER_CLOSE_MS);
}

/** The focus moved: when it went somewhere that is neither the element nor the note, the note closes. */
function focusCheckSoon() {
  setTimeout(() => {
    if (!cur || !cur.el.isConnected) return;
    const a = document.activeElement;
    if (a === cur.el || card.contains(a)) return;
    if (!a || a === document.body) { if (cur.how === "focus" && !cur.pinned && !cur.el.matches(":hover")) close(); return; }
    close();
  }, 0);
}

/** The note's quiet link. A link to a place on this page scrolls there and shows which row was meant. */
function follow(e) {
  const href = p.more.getAttribute("href") || "";
  const target = /^#[A-Za-z][\w-]*$/.test(href) ? document.getElementById(href.slice(1)) : null;
  close();
  if (!target) return;                       // a detail view ("#/storage") or another page: the link does it
  e.preventDefault();
  const calm = reducedMotion();
  const block = target.classList.contains("sec") ? "start" : "center";
  // on a phone the place may be in another room: the room comes first, then the place in it
  const went = revealInRoom(target, { calm, block });
  if (!went) target.scrollIntoView({ behavior: calm ? "auto" : "smooth", block });
  (target.matches("button, a[href]") ? target : target.querySelector("button, a[href]"))?.focus({ preventScroll: true });
  if (calm || target.classList.contains("sec")) return;
  clearTimeout(pointTimer);
  target.classList.remove("is-pointed");
  pointTimer = setTimeout(() => {
    target.classList.add("is-pointed");
    pointTimer = setTimeout(() => target.classList.remove("is-pointed"), cssMs("--t-breath", 900) + 100);
  }, cssMs(went === 2 ? "--t-slow" : "--t-base", 220));       // a row in another room shows itself once the room is there
}

// ---------------------------------------------------------------- triggers

function onEnter(e) {
  if (e.pointerType === "touch") return;                 // a finger taps; it does not hover
  const b = bound.get(e.currentTarget);
  if (!b) return;
  clearTimeout(closeTimer);
  if (cur && cur.el === b.el) return;
  if (cur && cur.pinned) return;                         // a pinned note stays until it is dismissed
  clearTimeout(openTimer);
  const warm = cur || performance.now() - closedAt < WARM_MS;
  openTimer = setTimeout(() => open(b, "hover"), warm ? HOVER_NEXT_MS : HOVER_OPEN_MS);
}

function onLeave(e) {
  if (e.pointerType === "touch") return;
  clearTimeout(openTimer);
  if (cur && cur.el === e.currentTarget) leaveSoon();
}

function press(b) {
  clearTimeout(openTimer);
  if (cur && cur.el === b.el) {
    if (cur.pinned) closeAndReturn();                    // the second tap closes
    else { pin(); card.focus({ preventScroll: true }); } // a preview that is pressed stays, and takes the focus
    return;
  }
  open(b, "press");
}

function onClick(e) {
  const b = bound.get(e.currentTarget);
  if (!b || b.el.matches("a[href]")) return;             // a link keeps going where it goes
  press(b);
}

function onKey(e) {
  // an element that is not a button by birth still answers Enter and Space
  if (e.key !== "Enter" && e.key !== " ") return;
  const b = bound.get(e.currentTarget);
  if (!b || b.native || e.target !== b.el) return;
  e.preventDefault();
  press(b);
}

function onFocus(e) {
  // only a focus that arrived by Tab opens a preview: not one we gave back ourselves, not a click
  if (performance.now() - lastTabAt > 400) return;
  const b = bound.get(e.currentTarget);
  if (!b || (cur && cur.el === b.el)) return;
  open(b, "focus");
}

/**
 * Make an element open a note. Hover, focus, tap, Escape and "tap elsewhere" are handled here.
 * getModel() is called each time the note opens (and on every reading while it is open) and
 * returns the note's content, or null for "no note right now". The content:
 *   { level, kicker, title, detail, since, next, selfHeals, issueKey, thread, more, service }
 *   (a job's note also has job, jobsOn and logsOn: Run now, see runnow.js)
 * as described in docs/design.md ("The note"). Returns a function that unbinds.
 *
 * An element that is not a button or a link is made reachable by keyboard. When a list is rebuilt
 * while its note is open, give the new element the same data-note-key (or id) as the old one and
 * bind it: the open note moves over to it.
 */
export function bindNote(el, getModel) {
  if (!el || typeof getModel !== "function") return () => {};
  const native = el.matches("button, a[href], summary, input, select, textarea");
  const b = { el, getModel, key: el.dataset.noteKey || el.id || null, native };
  bound.set(el, b);
  if (!native) {
    if (!el.hasAttribute("tabindex")) el.tabIndex = 0;
    if (!el.hasAttribute("role")) el.setAttribute("role", "button");
  }
  el.setAttribute("aria-haspopup", "dialog");
  el.setAttribute("aria-expanded", "false");
  el.addEventListener("pointerenter", onEnter);
  el.addEventListener("pointerleave", onLeave);
  el.addEventListener("click", onClick);
  el.addEventListener("keydown", onKey);
  el.addEventListener("focus", onFocus);
  el.addEventListener("blur", focusCheckSoon);

  if (cur && b.key && cur.key === b.key && cur.el !== el) {
    // the list was rebuilt under an open note: this is the same thing in a new element
    watcher?.unobserve(cur.el);
    cur.el = el;
    cur.getModel = getModel;
    el.setAttribute("aria-expanded", "true");
    watcher?.observe(el);
    queueMicrotask(refresh);                 // once the new element is on the page
  }

  return () => {
    bound.delete(el);
    el.removeEventListener("pointerenter", onEnter);
    el.removeEventListener("pointerleave", onLeave);
    el.removeEventListener("click", onClick);
    el.removeEventListener("keydown", onKey);
    el.removeEventListener("focus", onFocus);
    el.removeEventListener("blur", focusCheckSoon);
    el.removeAttribute("aria-haspopup");
    el.removeAttribute("aria-expanded");
    if (cur && cur.el === el) close();
  };
}

/**
 * The page is gliding things to a new place for this long (main.js, when the issues change): an
 * open note stays with its element on every frame, so it glides too. One absolutely placed card
 * is moved; nothing else is laid out again.
 */
export function followNote(ms) {
  if (!cur) return;
  const until = performance.now() + ms + 34;
  const step = () => {
    if (!cur) return;
    place(false);
    if (performance.now() < until) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

/** A row goes by another name from now on: the note that is open on it stays, on the row's new element. */
export function renameNote(from, to) { if (cur && cur.key === from) cur.key = to; }

/** Close the note if one is open. */
export function closeNote() { close(); }

// ---------------------------------------------------------------- the page around it

function focusables() {
  return Array.from(card.querySelectorAll("button, a[href]")).filter((x) => x.offsetParent !== null);
}

function onDocKey(e) {
  if (e.key === "Tab") {
    lastTabAt = performance.now();
    if (!cur) return;
    if (!card.contains(document.activeElement)) {
      // The focus leaves for somewhere else, and the note would close on blur, a moment later. It
      // closes now: the card is the last thing in the document, and a note that lingers open (its
      // blur check waits behind a busy page) would catch a Tab past the end of the page and send it
      // back to its row, round and round. Closed, it is inert and Tab passes it by.
      close();
      return;
    }
    // The card sits at the end of the page, but in the reading order it belongs right after its
    // element: Tab past its last control carries on from the element, Shift+Tab goes back to it.
    const items = focusables(), a = document.activeElement;
    if (e.shiftKey && (a === card || a === items[0])) {
      e.preventDefault();
      cur.el.focus({ preventScroll: true });
    } else if (!e.shiftKey && (a === items[items.length - 1] || (a === card && !items.length))) {
      cur.el.focus({ preventScroll: true });
    }
    return;
  }
  if (e.key === "Escape" && cur) {
    if (cur.el.closest("dialog")) e.preventDefault();    // close the note first, not the sheet it is in
    closeAndReturn();
  }
}

function onDocDown(e) {
  down = null;
  if (!cur) return;
  if (card.contains(e.target)) { pin(); return; }          // touching the note keeps it
  if (cur.el.contains(e.target)) return;
  down = { id: e.pointerId, x: e.clientX, y: e.clientY };
}

function onDocUp(e) {
  // a tap elsewhere closes the note; a finger that scrolled the page is not a tap (it ends in pointercancel)
  const d = down;
  down = null;
  if (!d || !cur || d.id !== e.pointerId) return;
  if (Math.hypot(e.clientX - d.x, e.clientY - d.y) > 10) return;
  close();
}

/** Once, at start: make the card and listen for hover, focus and taps. */
export function initNotes() {
  if (card) return;
  build();
  document.addEventListener("keydown", onDocKey, true);
  document.addEventListener("pointerdown", onDocDown, true);
  document.addEventListener("pointerup", onDocUp, true);
  document.addEventListener("pointercancel", () => { down = null; }, true);
  window.addEventListener("hashchange", close);            // a detail view opens over the page
  onActions(refresh);                                      // who may act, or how an asking went, has changed
  onRun(refresh);                                          // a Run now press started or got its answer
}

/** On every reading: the issues may have changed; an open note shows the latest. */
export function renderNotes(st) {
  const issues = Array.isArray(st?.verdict?.issues) ? st.verdict.issues : [];
  forgetAsks(issues.map((x) => x?.key).filter(Boolean));
  refresh();
}
