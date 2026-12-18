// Nadi: the server card, in the Doors room. What the server's own state is (up since when,
// updates waiting, a restart waiting), and its two buttons: "Install updates" and "Restart the
// server" (POST /api/act/machine, API.md "The server card").
//
// A restart takes the page's server away. From the press until the stream returns, the page
// says the server is restarting (not "lost touch"), asks again every few seconds, and then says
// how long it was away. After 5 minutes without an answer it says so, and what to look at.
//
// The card is drawn from the `st` it is given (a page that shows the past draws the past). Only
// the presses and the restart's progress live here. Every button carries data-act (Rewind hides them).

import { $, h, setText, reducedMotion } from "./dom.js";
import { isNum, num, clock, when, duration } from "./format.js";
import { icon, levelIcon, LEVEL_WORD } from "./icons.js";
import { me, postAction, askWho, onActions } from "./actions.js";
import { state, conn, on, hurry, past, liveState, sinceHeard } from "./store.js";
import { speakForLine } from "./offline.js";
import { seeLogs } from "./runnow.js";
import { backToNow } from "./rewind.js";
import { quietWords, checkedWords } from "./quiet.js";

const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);
const nowS = () => Date.now() / 1000;

const ARM_MS = 250;                 // "Restart now" does nothing for this long after it appears: a double tap is not a yes
const LATE_MS = 5 * 60000;          // no answer this long after the press: say so, and what to look at
const BACK_SHOWN_MS = 10 * 60000;   // "Back after …" stays on the card this long
const BACK_SAID_MS = 15000;         // and under the top bar this long
const FAIL_SHOWN_MS = 120000;       // a try that failed is told this long
const HOLD_MS = 40000;              // the server's answer outweighs an older reading this long
const TICK_MS = 15000;              // the card's words that age by the minute, and how long things are shown
const HEARD_MS = 10000;             // while the line has only just gone quiet, the last reading still counts as now
const KEEP_KEY = "nadi-restart";    // the restart under way, kept for a reload of this tab

// ---------------------------------------------------------------- words

/** "40 s", "1 min 40 s", "12 min", then the usual "1 h 5 min". */
export function awayFor(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), r = s % 60;
  if (m < 60) return r ? `${m} min ${r} s` : `${m} min`;
  return duration(s);
}

const ROOT_SETUP = "Run ./deploy.sh root-setup to allow it.";
const REWOUND_SAY = "This is the server at a minute of the past. Installing updates and restarting are for now: go back to now to use them.";

// The sentences that speak to someone who can press the buttons: when one comes back, when to try
// again. A visitor who may not press (can_act false) is told the fact and not these.
const FOR_PRESSERS = /(^|\s)[^.]*(the button comes back|try again later|restart once they are done|restart it where someone)[^.]*\./gi;

/** Words for a visitor: without the sentences about pressing when this visitor may not press. */
export function forVisitor(words, may) {
  return may || !words ? words : words.replace(FOR_PRESSERS, "").trim() || null;
}

/** Why a button is not offered, as a sentence that says what to do. Null when there is nothing to say. */
export function whyWords(which, code, say, part) {
  const said = text(say);
  if (code === "rewound") return null;
  if (which === "upgrade") {
    switch (code) {
      case "off": return "Installing updates from here is switched off in the settings file.";
      case "no-helper": return "The updates service is not installed on the server yet. Run ./deploy.sh root-setup to install it.";
      case "no-permission": return "The server does not let Nadi install updates yet. " + ROOT_SETUP;
      default: return said || "Updates cannot be installed from here right now.";
    }
  }
  switch (code) {
    case "off": return "Restarting from here is switched off in the settings file.";
    case "encrypted": return (said || "A disk is encrypted and may ask for its passphrase at boot.") +
      " Restart it where someone can type the passphrase.";
    case "mount": return (said || "A drive in /etc/fstab has no nofail, so the server might not finish starting.") +
      " Add nofail to its line, and the button comes back within 5 minutes.";
    case "cannot-check": return (said || "Nadi could not tell whether the server would come back by itself.") +
      " It looks again every 5 minutes.";
    case "upgrading": return "Updates are being installed. Restart once they are done.";
    case "too-soon": {
      const last = isNum(part?.last_ts) ? part.last_ts : null;
      return last ? `The server was restarted from here ${when(last)}. The button comes back at ${clock(last + 600)}.`
        : "The server was restarted from here a few minutes ago. Wait 10 minutes between restarts.";
    }
    case "no-helper": return "The server is not set up for this yet. Run ./deploy.sh root-setup.";
    case "no-permission": return "The server does not let Nadi restart it yet. " + ROOT_SETUP;
    default: return said || "The server cannot be restarted from here right now.";
  }
}

const SAY = {
  403: "This device is not allowed to do that here.",
  405: "This Nadi is not set up for that.",
  429: "Another press is still under way. Try again in a moment.",
  503: "This Nadi has no server buttons. They are switched on in the settings file.",
  other: "That did not work. Nadi's log on the server says why.",
};

function sayOf(res, which) {
  if (res.failed) {
    if (which === "restart") return "The server did not answer. If it is restarting, this page comes back by itself.";
    return res.failed === "slow" ? "This is taking long. This card shows whether the updates started."
      : "The server did not answer. This card shows whether the updates started.";
  }
  const body = res.body;
  if (body?.error === "no-permission" || body?.error === "not-offered") return whyWords(which, body.error === "not-offered" ? body.why_not : "no-permission", body.say, null);
  return (text(body?.say) || SAY[res.status] || SAY.other).slice(0, 300);
}

// ---------------------------------------------------------------- what was pressed here

let lastSt = null;
let up = null;            // Install updates: { phase: "working" | "failed", say, at }
let upHold = null;        // { upgrade, at }: the server's answer, until a reading shows it
let asking = null;        // the question "Restart the server?" is open: { at }
// Restart the server: { phase: "sending" | "failed" | "going" | "away" | "back" | "refused", at, serverAt, backAt, say }
// going: the server said yes and the line is still live; away: the line is gone; back: it returned.
let restart = null;

function save() {
  try {
    if (restart && ["going", "away", "back"].includes(restart.phase)) sessionStorage.setItem(KEEP_KEY, JSON.stringify(restart));
    else sessionStorage.removeItem(KEEP_KEY);
  } catch { /* private mode: a reload simply forgets */ }
}

function load() {
  try {
    const r = JSON.parse(sessionStorage.getItem(KEEP_KEY) || "null");
    if (r && ["going", "away", "back"].includes(r.phase) && isNum(r.at) && Date.now() - r.at < 30 * 60000) return r;
  } catch { /* unreadable: forget it */ }
  return null;
}

const underWay = () => !!restart && (restart.phase === "going" || restart.phase === "away");
const isLate = () => underWay() && Date.now() - restart.at > LATE_MS;

/**
 * Rewind: while a restart from here is under way the page shows now, so its words ("Restarting ·
 * away for 40 s", "Back after …") are never hidden behind a minute of the past. Not at once: the
 * page may be in the middle of turning.
 */
function leaveThePast() {
  if (underWay() && past.on) queueMicrotask(() => { if (underWay() && past.on) backToNow({ close: true }); });
}

function setRestart(next) {
  restart = next;
  quick(underWay());
  leaveThePast();
  hurry(underWay());
  save();
  speak();
  render();
}

/** One sentence for a screen reader when the restart moves on (the card's own words change quietly). */
function speak() {
  const el = $("#machine-card-say");
  if (!el) return;
  const p = restart?.phase;
  const words = p === "going" ? "The server is restarting. This page comes back by itself."
    : p === "back" ? `The server is back after ${awayFor((restart.backAt - restart.at) / 1000)}.`
    : p === "refused" ? "The server did not restart."
    : null;
  if (words) el.textContent = words;
}

function toBack() {
  if (!underWay()) return;
  setRestart({ ...restart, phase: "back", backAt: Date.now() });
}

/** The reading that came: is it the server after its restart? Its boot time says so. */
function restartedIn(st) {
  const boot = st?.host?.boot_ts;
  return isNum(boot) && isNum(restart?.serverAt) ? boot > restart.serverAt - 5 : null;
}

/** "The server did not restart", written by Nadi after the press: the reboot was refused. */
function refusalIn(st) {
  const list = Array.isArray(st?.events) ? st.events : [];
  return list.find((e) => e && e.title === "The server did not restart" && isNum(e.ts) && e.ts >= restart.serverAt - 2) || null;
}

function onConn() {
  if (!restart) { if (advises(lastSt)) render(); return; }     // "Good time … now" is only said while the server answers
  const live = conn.status === "live" && !conn.kept;
  if (restart.phase === "going" && conn.status !== "live") setRestart({ ...restart, phase: "away" });
  else if (restart.phase === "away" && live) {
    // the line is back: a new boot time says the server restarted; without one, coming back is enough
    const did = restartedIn(state);
    if (did === false) setRestart({ ...restart, phase: "going" });
    else toBack();
  }
}

function onSnapshot(st, info) {
  if (info?.turned) {                                 // a moment of the past says nothing about this restart
    if (past.on) asking = null;                       // and "Restart the server?" is not left waiting for when it ends
    leaveThePast();
    return;
  }
  if (!underWay() || info?.kept || conn.kept) return;
  if (restartedIn(st) === true) { toBack(); return; }
  const refused = restart.phase === "going" ? refusalIn(st) : null;
  if (refused) setRestart({ phase: "refused", at: restart.at, say: text(refused.detail) || null });
}

async function pressRestart() {
  if (restart?.phase === "sending") return;
  asking = null;
  setRestart({ phase: "sending", at: Date.now() });
  const res = await postAction("/api/act/machine", { do: "restart" }, 40000);
  if (res.ok && res.body?.ok === true) {
    setRestart({ phase: conn.status === "live" ? "going" : "away", at: Date.now(),
      serverAt: isNum(state.ts) ? state.ts : nowS(), backAt: null, say: null });
  } else {
    if (res.body?.error === "not-allowed") askWho();
    setRestart({ phase: "failed", at: Date.now(), say: sayOf(res, "restart") });
  }
}

async function pressUpgrade() {
  if (up?.phase === "working") return;
  up = { phase: "working", say: null, at: Date.now() };
  render();
  const res = await postAction("/api/act/machine", { do: "upgrade" }, 40000);
  if (res.ok && res.body?.ok === true) {
    up = null;
    const part = res.body.machine?.upgrade;
    if (part && typeof part === "object") upHold = { upgrade: part, at: Date.now() };
  } else {
    if (res.body?.error === "not-allowed") askWho();
    up = { phase: "failed", say: sayOf(res, "upgrade"), at: Date.now() };
  }
  render();
}

/** The upgrade part of a reading, with the server's answer laid over one that does not show it yet. */
function upgradeOf(st) {
  const part = st.machine?.upgrade || {};
  if (!upHold || st.at != null) return part;
  if (part.running === true || Date.now() - upHold.at > HOLD_MS) { upHold = null; return part; }
  return upHold.upgrade;
}

// ---------------------------------------------------------------- drawing

let els = null;

function build() {
  const card = $("#machine-card");
  if (!card) return null;
  els = {
    sec: $("#sec-machine-card"),
    card,
    state: h("ul", { class: "mc-state" }),
    upgrade: h("div", { class: "mc-part", tabindex: "-1", dataset: { part: "upgrade" } }),
    restart: h("div", { class: "mc-part", tabindex: "-1", dataset: { part: "restart" } }),
    who: h("p", { class: "mc-who", hidden: true }),
    say: h("p", { class: "sr-only", id: "machine-card-say", "aria-live": "polite" }),
    away: null,                       // the "away for 40 s" words, set every second without a rebuild
    cost: null,                       // what a restart would interrupt, in the question
    upFor: null,                      // the "· 4 min" of an install under way, the same way
  };
  card.replaceChildren(els.state, els.upgrade, els.restart, els.who, els.say);
  // Escape is the way out of the question, like "Keep it running"
  els.restart.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && asking) { e.preventDefault(); e.stopPropagation(); asking = null; render(); focusIn(els.restart, "restart"); }
  });
  return els;
}

/** Give the keyboard to what stands in a part now: the button it was on, else the part's first word. */
function focusIn(el, hold) {
  const back = (hold && el.querySelector(`[data-hold="${hold}"]`)) || el.querySelector("[data-focus]") || el;
  back.focus({ preventScroll: true });
}

/**
 * Rebuild one part when its words change. The keyboard stays in it. It settles in once when its
 * phase changes (a press, an answer), never when only its words age. True when it changed.
 */
function put(el, sig, make, phase = "") {
  if (el.dataset.sig === sig) return false;
  const inside = el.contains(document.activeElement);
  const hold = inside ? document.activeElement.dataset?.hold || null : null;
  const turned = !!el.dataset.sig && el.dataset.phase !== phase;
  el.dataset.sig = sig;
  el.dataset.phase = phase;
  el.replaceChildren(...make().filter(Boolean));
  el.hidden = !el.firstChild;
  if (turned && !reducedMotion()) {
    el.classList.remove("is-arriving");
    void el.offsetWidth;
    el.classList.add("is-arriving");
  }
  if (inside) focusIn(el, hold);
  return true;
}

const line = (mark, words, cls = "mc-line") => h("p", { class: cls }, mark, h("span", {}, ...[].concat(words)));
const levelMark = (level) => h("span", { class: "mc-mark" }, levelIcon(level), h("span", { class: "sr-only", text: (level === "good" ? "Good news" : LEVEL_WORD[level] || "") + ": " }));
const busy = (words, extra) => h("p", { class: "svc-busy mc-busy", tabindex: "-1", dataset: { focus: "" } },
  h("i", { class: "ask-dot", "aria-hidden": "true" }), h("span", { text: words }), extra || null);
const failLine = (say) => h("p", { class: "act-line", dataset: { kind: "fail" } },
  h("span", { class: "act-line-icon", "aria-hidden": "true" }, icon("warn")), h("span", { text: say }));

function button(label, iconName, act, onclick, main = false) {
  const el = h("button", { type: "button", class: "svc-btn" + (main ? " is-main" : ""), dataset: { act, hold: act } },
    iconName ? icon(iconName) : null, h("span", { text: label }));
  el.addEventListener("click", onclick);
  return el;
}

/** Up since when, updates waiting, a restart waiting: the server's state, before any button. */
function drawState(st) {
  const host = st.host || {};
  const boot = isNum(host.boot_ts) ? host.boot_ts : isNum(host.uptime_s) && isNum(st.ts) ? st.ts - host.uptime_s : null;
  const u = st.updates || {};
  const pending = isNum(u.pending) ? u.pending : null, sec = isNum(u.security) ? u.security : 0;
  const reboot = u.reboot_required === true;
  const now = isNum(st.ts) && st.at != null ? st.ts : nowS();
  const minute = Math.floor(now / 60);
  put(els.state, JSON.stringify([boot, pending, sec, reboot, minute]), () => [
    boot === null ? null : h("li", { class: "mc-fact" }, icon("boot"),
      h("span", { text: now - boot < 60 ? `Up since ${when(boot, now)}, less than a minute.`
        : `Up for ${duration(now - boot)}, since ${when(boot, now)}.` })),
    pending === null ? null : h("li", { class: "mc-fact" }, icon("update"),
      h("span", { text: pending === 0 ? "No updates waiting."
        : `${num(pending)} update${pending === 1 ? "" : "s"} waiting` + (sec > 0 ? `, ${num(sec)} for security.` : ".") })),
    !reboot ? null : h("li", { class: "mc-fact is-strong", dataset: { level: "watch" } }, levelMark("watch"),
      h("span", { text: "A restart is waiting. Some updates only take effect after one." })),
  ]);
}

function drawUpgrade(st, may) {
  const part = upgradeOf(st);
  const rewound = part.why_not === "rewound";
  const running = part.running === true;
  const working = up?.phase === "working";
  const failed = up?.phase === "failed" && Date.now() - up.at < FAIL_SHOWN_MS ? up.say : null;
  const last = part.last && typeof part.last === "object" ? part.last : null;
  const logs = !!last && st.actions?.logs === true && me.can_act === true && !rewound;
  const offer = part.offered === true && may && !running && !working;
  const why = part.offered === true ? null : forVisitor(whyWords("upgrade", part.why_not, part.say, part), may);
  const since = isNum(part.since) ? part.since : null;
  const phase = rewound ? "rewound" : working ? "working" : running ? "running" : failed ? "failed" : "idle";
  put(els.upgrade, JSON.stringify([rewound, running, since, working, failed, last, logs, offer, why]), () => {
    els.upFor = null;
    // a minute of the past: the card says so, and has nothing to press (the restart part stays empty)
    if (rewound) return [line(icon("info", "mc-info"), REWOUND_SAY, "mc-line mc-why")];
    const out = [h("p", { class: "kicker", text: "Install updates" })];
    if (working) out.push(busy("Asking the server to install updates…"));
    else if (running) {
      els.upFor = since ? h("span", { class: "mc-for" }) : null;
      out.push(busy(since ? `Installing updates since ${clock(since)}` : "Installing updates now", els.upFor));
      out.push(h("p", { class: "mc-meta", text: "This card says when they are done. If they restart Tailscale or Docker, the page loses touch for a moment and comes back." }));
    } else if (last) {
      const level = last.result === "done" ? "ok" : "watch";
      const say = forVisitor(text(last.say), may) || (last.result === "done" ? "Updates were installed." : last.result === "busy"
        ? "Another program was installing updates, so nothing was installed." : "The updates did not install.");
      out.push(line(levelMark(level), say));
      if (isNum(last.ts)) out.push(h("p", { class: "mc-meta", text: `Last run ${when(last.ts)}.` }));
    } else if (part.offered === true) {
      out.push(h("p", { class: "mc-meta", text: "Not installed from here yet." }));
    }
    if (why && !running) out.push(line(icon("info", "mc-info"), why, "mc-line mc-why"));
    const btns = [];
    if (offer) btns.push(button("Install updates", "update", "upgrade", pressUpgrade, (st.updates?.pending || 0) > 0));
    if (logs && !working) {
      const see = button("See the logs", "terminal", "logs", async () => {
        const say = await seeLogs({ kind: "upgrade" });
        if (say) { up = { phase: "failed", say, at: Date.now() }; render(); }
      });
      see.dataset.hold = "upgrade-logs";
      btns.push(see);                                 // data-act="logs": reading, not acting
    }
    if (btns.length) out.push(h("div", { class: "svc-btns mc-btns" }, btns));
    if (failed) out.push(failLine(failed));
    return out;
  }, phase);
  if (els.upFor && since) setText(els.upFor, nowS() - since >= 60 ? ` · for ${duration(nowS() - since)}` : "");
}

// ---------------------------------------------------------------- the next quiet time

let checkedOpen = false;          // "What was checked" is open: it stays open when the part is rebuilt

const advises = (st) => !!st?.machine?.restart_window && !past.on;

/** The server's clock: the last reading's own, and the time since it came. A device's clock may be wrong. */
const serverNow = (st) => (isNum(st.ts) && conn.lastEventAt ? st.ts + sinceHeard().s : nowS());

/** Is the last reading still about now? Not a kept one, not an old one, and not once the wait has lasted. */
const heard = () => !conn.kept && (conn.status === "live" || !conn.settled) && sinceHeard().s * 1000 < HEARD_MS;

/** What the window says now, and what was checked; null where the server sends none or the page shows the past. */
function quietOf(st) {
  if (!advises(st) || st.at != null) return null;
  const win = st.machine.restart_window;
  const now = serverNow(st);
  const words = quietWords(win, now, heard(), isNum(st.ts) && sinceHeard().sure);
  return words && { ...words, notes: words.notes.filter(Boolean), checked: checkedWords(win, now) };
}

function quietLines(q) {
  // a full stop, and no line break inside "10:50 AM"
  const dot = (words) => (words.endsWith(".") ? words : words + ".").replace(/(\d)\s([AP]M)\b/g, "$1\u00a0$2");
  return [
    h("p", { class: "mc-line is-strong", dataset: q.mark === "ok" ? { level: "ok" } : {} },
      h("span", { class: "mc-mark" + (q.mark === "ok" ? "" : " is-quiet"), "aria-hidden": "true" }, q.mark === "ok" ? levelIcon("ok") : icon(q.mark)),
      h("span", { text: dot(q.head) })),
    ...q.notes.map((words) => h("p", { class: "mc-meta", text: dot(words) })),
  ];
}

/** "What was checked", closed until it is asked for (the disclosure of the shared folders). */
function checkedFold(c) {
  const body = h("div", { class: "share-steps" },
    h("ul", { class: "mc-checked" }, c.rows.map((r) => h("li", null, r.label ? [h("b", { text: r.label }), " "] : null, h("span", { text: r.say })))),
    c.absent.length ? h("p", { text: `Not on this server: ${c.absent.join(", ")}.` }) : null,
    h("p", { text: c.frequent }));
  const fold = h("details", { class: "share-help", open: checkedOpen },
    h("summary", { dataset: { hold: "checked" } }, h("span", { text: "What was checked" }), icon("chevron")), body);
  fold.addEventListener("toggle", () => {
    if (fold.open === checkedOpen) return;         // rebuilt with the list already open
    checkedOpen = fold.open;
    body.classList.toggle("is-arriving", checkedOpen);
  });
  return fold;
}

const QUESTION = "Everything on it stops for a minute or two, then it starts again by itself. " +
  "This page loses touch meanwhile and comes back by itself.";
const LATE_SAY = "Look at the server itself: is it on? Its screen may be asking for a disk's passphrase, or " +
  "waiting for a drive that is missing. Nadi keeps trying.";

function drawRestart(st, may) {
  const part = st.machine?.restart || {};
  const rewound = part.why_not === "rewound";
  const r = restart;
  const ph = r?.phase || null;
  const late = isLate();
  const live = conn.status === "live";
  const failed = (ph === "failed" || ph === "refused") && Date.now() - r.at < FAIL_SHOWN_MS ? r : null;
  const back = ph === "back" && Date.now() - r.backAt < BACK_SHOWN_MS ? r : null;
  if (asking && (!may || part.offered !== true || underWay() || ph === "sending")) asking = null;
  const offer = part.offered === true && may && !underWay() && ph !== "sending" && !asking;
  let why = part.offered === true ? null : forVisitor(whyWords("restart", part.why_not, part.say, part), may);
  // just back: the card has said when it restarted, so only when the button returns is left to say
  if (back && part.why_not === "too-soon" && isNum(part.last_ts)) why = may ? `The button comes back at ${clock(part.last_ts + 600)}.` : null;
  const lastTs = isNum(part.last_ts) ? part.last_ts : null;
  // "Last restarted from here 5 min ago" ages by the minute; nothing else here does
  const aging = lastTs && !why && !back && !underWay() && !asking ? Math.floor(Date.now() / 60000) : 0;
  const quiet = (offer && !back) || asking ? quietOf(st) : null;      // just back: there is nothing to advise
  const phase = rewound ? "rewound" : ph === "sending" ? "sending" : underWay() ? (late ? "late" : "away") : asking ? "asking"
    : back ? "back" : failed ? "failed" : "idle";
  const sig = JSON.stringify([rewound, ph, late, late && live, failed?.say, back?.backAt, !!asking, offer, why, lastTs, aging, offer && quiet]);
  const changedNow = put(els.restart, sig, () => {
    els.away = els.cost = null;
    if (rewound) return [];
    const out = [h("p", { class: "kicker", text: "Restart the server" })];
    if (ph === "sending") out.push(busy("Asking the server to restart…"));
    else if (underWay() && late) {
      out.push(line(levelMark("warn"), live ? "The server has not restarted after 5 minutes." : "The server has not come back after 5 minutes.", "mc-line is-strong"));
      out.push(h("p", { class: "mc-meta", text: live ? "It still answers, so the restart did not happen. Nadi's journal may say why." : LATE_SAY }));
    } else if (underWay()) {
      els.away = h("span", { class: "mc-for" });
      out.push(busy("Restarting", els.away));
      out.push(h("p", { class: "mc-meta", text: "It takes a minute or two. This page comes back by itself." }));
    } else if (asking) {
      out.push(h("p", { class: "svc-ask-title", tabindex: "-1", dataset: { focus: "" }, text: "Restart the server?" }));
      els.cost = h("p", { class: "svc-ask-text mc-cost", id: "restart-cost" });
      const go = button("Restart now", null, "restart-now", () => {
        if (!asking || performance.now() - asking.at < ARM_MS) return;
        pressRestart();
      }, true);
      go.setAttribute("aria-describedby", "restart-cost");      // heard with the button that does it
      out.push(els.cost);
      out.push(h("p", { class: "svc-ask-text", text: QUESTION }));
      out.push(h("div", { class: "svc-btns is-even mc-btns" },
        button("Keep it running", null, "restart-keep", () => { asking = null; render(); focusIn(els.restart, "restart"); }),
        go));
    } else {
      if (offer && quiet) out.push(...quietLines(quiet));
      if (back) {
        out.push(line(levelMark("good"), `Back after ${awayFor((back.backAt - back.at) / 1000)}.`, "mc-line is-strong"));
        out.push(h("p", { class: "mc-meta", text: `Restarted from here at ${clock(back.at / 1000)}.` }));
      } else if (lastTs && !why) {
        out.push(h("p", { class: "mc-meta", text: `Last restarted from here ${when(lastTs)}.` }));
      } else if (!why && offer && !quiet) {
        out.push(h("p", { class: "mc-meta", text: "It takes a minute or two, and this page comes back by itself." }));
      }
      if (why) out.push(line(icon("info", "mc-info"), why, "mc-line mc-why"));
      if (offer) out.push(h("div", { class: "svc-btns mc-btns" }, button("Restart the server", "restart", "restart", () => {
        asking = { at: performance.now() };
        render();
      })));
      if (offer && quiet?.checked) out.push(checkedFold(quiet.checked));
      if (failed) out.push(failLine(failed.phase === "refused"
        ? "The server did not restart." + (failed.say ? " " + failed.say : "") : failed.say));
    }
    return out.length > 1 ? out : [];          // a heading with nothing under it is left out
  }, phase);
  // set in place: the words may change while a finger is on "Restart now"
  if (els.cost) { setText(els.cost, asking && quiet?.ask); els.cost.hidden = !(asking && quiet?.ask); }
  if (els.away && underWay() && !late) setText(els.away, ` · away for ${awayFor((Date.now() - r.at) / 1000)}`);
  return changedNow;
}

function render() {
  if (lastSt) renderMachineCard(lastSt);
}

/** The server card, from one reading. Shown only where this Nadi has the server buttons. */
export function renderMachineCard(st) {
  if (!st) return;
  lastSt = st;
  if (!els && !build()) return;
  // A minute of the past has every action off (only logs ride along): whether this Nadi has the
  // card at all is the live reading's to say. The card then draws that minute, with no buttons.
  const has = (st.rewound === true ? liveState() : st).actions?.machine === true;
  const on = has && !!st.machine && typeof st.machine === "object";
  if (els.sec.hidden === on) els.sec.hidden = !on;
  if (!on) return;
  const may = me.can_act === true;
  drawState(st);
  drawUpgrade(st, may);
  drawRestart(st, may);
  // a visitor who may not press is told once why there are no buttons
  const offered = st.machine.upgrade?.offered === true || st.machine.restart?.offered === true;
  const nobody = !may && !!me.why && offered;
  els.who.hidden = !nobody;
  if (nobody) setText(els.who, "Only the people named in the settings file can press these buttons.");
}

// ---------------------------------------------------------------- the line, while the server restarts

/** What the top bar says while a restart from here is under way, or just after it. */
function lineReason(c, now) {
  if (!restart || c.offline) return null;           // a device with no network at all: that comes first
  if (restart.phase === "back") {
    return c.status === "live" && now - restart.backAt < BACK_SAID_MS
      ? { fact: `The server is back after ${awayFor((restart.backAt - restart.at) / 1000)}.`, advice: [] } : null;
  }
  if (!underWay() || c.status === "live") return null;
  if (now - restart.at > LATE_MS) {
    return { fact: "The server has not come back after 5 minutes.", advice: [LATE_SAY], word: "not back yet" };
  }
  return { fact: "The server is restarting.",
    advice: [`Away for ${awayFor((now - restart.at) / 1000)}.`, "It takes a minute or two, and this page comes back by itself."],
    word: "restarting" };
}

// ---------------------------------------------------------------- go

/** Once, at start. Before main.js listens to the line, so the restart's phase is known when it speaks. */
export function initMachine() {
  restart = load();
  hurry(underWay());
  speakForLine(lineReason);
  on("conn", onConn);
  on("snapshot", onSnapshot);
  onActions(render);
  // the words that age by the minute, and how long "Back after …" and a failure stay
  setInterval(tick, TICK_MS);
  document.addEventListener("visibilitychange", tick);      // a window may have opened or ended meanwhile
  quick(underWay());
}

function tick() {
  if (document.hidden || !lastSt) return;
  if (restart?.phase === "back" && Date.now() - restart.backAt > BACK_SHOWN_MS) { setRestart(null); return; }
  if ((restart?.phase === "failed" || restart?.phase === "refused") && Date.now() - restart.at > FAIL_SHOWN_MS) { setRestart(null); return; }
  if (up?.phase === "failed" && Date.now() - up.at > FAIL_SHOWN_MS) { up = null; render(); return; }
  if (underWay() || up || upgradeOf(lastSt).running === true || restart || advises(lastSt)) render();
}

/** Every second, only while a restart is under way: "away for 40 s" and the 5 minutes. */
let quickTimer = 0;
function quick(on) {
  if (on && !quickTimer) quickTimer = setInterval(tick, 1000);
  else if (!on && quickTimer) { clearInterval(quickTimer); quickTimer = 0; }
}
