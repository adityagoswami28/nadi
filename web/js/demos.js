// Nadi: demos. The servers the owner left running for a demo (snapshot.demos), and the first thing
// on this page that changes the server itself: a Stop button, and Start for a service that was
// stopped here. See API.md "Demos".
//
// How it holds together:
//   - One row for each demo, kept by its id. A reading only changes the words of a row that is
//     already there. A new demo rises in, one that is gone leaves, and the rest glide into place.
//   - Stopping takes two presses. "Stop" opens a question inside the row, and "Stop it" there sends
//     the request. The question closes on "Keep it running", on Escape, on a tap elsewhere and
//     when the page is put away, so an armed button is never left lying on the page.
//   - The question is the row's own and not the note card. The note opens on hover and on focus,
//     which would turn the first press into a pass of the pointer, and its one action belongs to an
//     issue. Here the row also has to show "Stopping" and what came of it, wherever the eye is.
//   - One request at a time. A second press while one is under way sends nothing, and a press on
//     another row waits its turn (the server refuses two at once).
//   - The answer is shown at once: the demo it returns, or its absence. It is held until a reading
//     agrees with it, so an older reading that is still on its way cannot undo it on the page.

import { $, h, setText, reducedMotion } from "./dom.js";
import { isNum, bytes, duration, ago } from "./format.js";
import { icon } from "./icons.js";
import { conn, past } from "./store.js";
import { me, onActions, postAction, askWho } from "./actions.js";

const ABOUT = "Things you started from your project folders that are still listening on a port.";
const UNIT_SAYS = "It stops now and stays off until you start it again here, or the server restarts.";
const PROCESS_SAYS = "It stops now. Nadi cannot start it again, because it does not know how it was started.";
const OTHER_SAYS = "It stops now.";

const SAID_MS = 6000;        // how long "… was stopped" stands in place of the caption
const HOLD_MS = 40000;       // how long the server's answer outweighs a reading that disagrees (it looks every 30 s)
const ARM_MS = 250;          // "Stop it" does nothing for this long after it appears: a double tap is not a yes
const MAY_KEY = "nadi-may";  // whether this device could act last time, so the rows keep room for the button

// What the page says when the server gave no sentence of its own.
const SAY = {
  400: "That request was not understood. Nothing was changed.",
  403: "This device is not allowed to stop or start things here.",
  404: "That is no longer in the list. It may have stopped by itself.",
  405: "This Nadi is not set up to stop or start things.",
  409: "Nadi cannot start that one. It does not know how it was started.",
  429: "Another stop or start is still under way. Try again in a moment.",
  503: "This Nadi is not set up to stop or start things.",
  stop: "It could not be stopped. It may still be running.",
  start: "It could not be started.",
  unread: "The server's answer could not be read. The list will show what happened.",
  network: "The server did not answer. The list will show whether anything changed.",
  slow: "This is taking long. The list will show whether anything changed.",
};

let sec = null, list = null, countEl = null, titleEl = null;
let foot = null, saidText = null, sayEl = null;
let last = null;                 // the latest reading, to draw again when only the page's own state changed
const rows = new Map();          // demo id -> the parts of its row
let order = "";                  // the ids in the order they are shown
let seen = false;                // the first list simply appears, with the rest of the page
let serial = 0;                  // for ids inside the page (a demo's own id never becomes one)

let openId = null;               // the row whose question is open
let openedAt = 0;
let down = null;                 // a press that began outside the open row
const acts = new Map();          // demo id -> { phase: "working" | "failed", verb, say }
const holds = new Map();         // demo id -> { demo, at }: what the server answered, until a reading agrees
let chain = Promise.resolve();   // the requests, one after another

let hint = false;                // this device could act last time, and the server has not said yet
let saidUntil = 0, saidTimer = 0, sayTimer = 0;
let going = false, goTimer = 0;
let refocusAt = -1;              // the keyboard was in a row that left: where that row stood

const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);
const again = () => { if (last) renderDemos(last); };
const cssMs = (name, fallback) => {
  const v = parseFloat(getComputedStyle(document.documentElement).getPropertyValue(name));
  return Number.isFinite(v) ? v : fallback;
};
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// ---------------------------------------------------------------- words

const nameOf = (it) => text(it?.name) || text(it?.project) || "This demo";
const plain = (s) => String(s).toLowerCase().replace(/[^a-z0-9]+/g, "");
const cap = (s) => s[0].toUpperCase() + s.slice(1);
const NB = " ";
/** A fact stays in one piece: a line only ever breaks between two facts. */
const whole = (s) => s.replace(/ /g, NB);

function portsOf(ports) {
  const p = (Array.isArray(ports) ? ports : []).filter((x) => Number.isInteger(x) && x > 0 && x < 65536).map(String);
  if (!p.length) return null;
  if (p.length === 1) return "port " + p[0];
  if (p.length <= 3) return "ports " + p.slice(0, -1).join(", ") + " and " + p[p.length - 1];
  return `ports ${p[0]}, ${p[1]} and ${p.length - 2} more`;
}

/** "up 3 d", "up 5 h", "up 40 min": one unit is enough to say what was left running. */
function upFor(seconds) {
  if (!isNum(seconds)) return null;
  if (seconds < 50) return "just started";
  const unit = seconds >= 86400 ? 86400 : seconds >= 3600 ? 3600 : 60;
  return "up " + duration(Math.max(unit, Math.floor(seconds / unit) * unit));
}

/** "Port 8420 · up 3 d · 212 MB", or "Stopped 5 min ago · was on port 8090". */
function factsOf(it, now) {
  const parts = [];
  const ports = portsOf(it.ports);
  if (it.state === "stopped") {
    // a clock a second ahead of the server's must not turn "just now" into "in 2 s"
    parts.push(isNum(it.since) ? "Stopped " + ago(Math.min(it.since, now), now) : "Stopped");
    if (ports) parts.push("was on " + ports);
  } else {
    if (ports) parts.push(ports);
    const up = isNum(it.since) ? upFor(now - it.since) : null;
    if (up) parts.push(up);
    if (isNum(it.mem)) parts.push(bytes(it.mem));
    if (!parts.length) parts.push("running");
  }
  return cap(parts.map(whole).join(NB + "· "));
}

/** What kind of thing it is, which programs listen, and its folder when the name does not already say it.
 *  The programs are named so that a coding agent among them can be seen before Stop is pressed. */
function kindOf(it, name) {
  const base = it.kind === "unit" ? "A service" : it.kind === "process" ? "Started in a terminal" : null;
  const programs = Array.isArray(it.programs) ? it.programs.map(text).filter(Boolean).slice(0, 4).join(", ") : "";
  const project = text(it.project);
  const folder = project && plain(project) !== plain(name) ? project : null;
  return [base, programs, folder].filter(Boolean).join(" · ");
}

function countWords(items) {
  const running = items.filter((it) => it.state === "running").length;
  const stopped = items.filter((it) => it.state === "stopped").length;
  if (running && stopped) return `${running} running, ${stopped} stopped`;
  if (running) return `${running} running`;
  if (stopped) return `${stopped} stopped`;
  return "";
}

// ---------------------------------------------------------------- the list as it stands

/** The demos of a reading, each with an id, each id once. Empty when the feature is switched off. */
function read(st) {
  if (st?.actions?.demos !== true) return [];
  const raw = Array.isArray(st.demos?.items) ? st.demos.items : [];
  const ids = new Set(), out = [];
  for (const it of raw) {
    if (!it || typeof it.id !== "string" || !it.id || it.id.length > 80 || ids.has(it.id)) continue;
    ids.add(it.id);
    out.push(it);
  }
  return out;
}

/** Lay what the server answered over a reading that does not show it yet. */
function withHolds(items) {
  if (!holds.size) return items;
  const out = items.slice();
  const now = Date.now();
  for (const [id, hold] of holds) {
    const at = out.findIndex((it) => it.id === id);
    const agrees = at < 0 || (hold.demo !== null && out[at].state === hold.demo.state);
    if (agrees || now - hold.at > HOLD_MS) { holds.delete(id); continue; }
    if (hold.demo) out[at] = hold.demo; else out.splice(at, 1);
  }
  return out;
}

// ---------------------------------------------------------------- asking the server

/** The demo in an answer: the item, null for one that is gone, undefined when it cannot be used. */
function demoOf(d, id) {
  if (d === null) return null;
  if (d && typeof d === "object" && d.id === id && typeof d.state === "string") return d;
  return undefined;
}

async function send(id, verb) {
  // the server waits 20 seconds at most for the stop; a little longer and we stop listening
  const res = await postAction("/api/act/demo", { demo: id, do: verb });
  if (res.failed) return { ok: false, error: res.failed, say: SAY[res.failed] };
  const b = res.body;
  if (res.status === 200 && b?.ok === true) return { ok: true, demo: demoOf(b.demo, id), say: text(b.say) };
  if (res.status === 200) return { ok: false, error: "unread", say: SAY.unread };
  return {
    ok: false,
    error: text(b?.error) || (res.status === 405 ? "not-enabled" : "failed"),
    say: (text(b?.say) || SAY[res.status] || SAY[verb]).slice(0, 300),
  };
}

/** Stop or start one demo. A press while its request is under way does nothing: one press, one request. */
function run(id, verb) {
  if (acts.get(id)?.phase === "working") return;
  const r = rows.get(id);
  const name = r?.item ? nameOf(r.item) : "It";
  acts.set(id, { phase: "working", verb, say: null });
  speak(verb === "stop" ? `Stopping ${name}.` : `Starting ${name}.`);
  chain = chain.then(() => send(id, verb)).then((out) => finish(id, verb, name, out))
    .catch((err) => { acts.delete(id); console.error("[nadi] a demo request went wrong", err); again(); });
  again();
}

function finish(id, verb, name, out) {
  const r = rows.get(id);
  if (out.ok) {
    acts.delete(id);
    if (out.demo !== undefined) holds.set(id, { demo: out.demo, at: Date.now() });
    const words = out.say || (verb === "stop" ? `${name} was stopped.` : `${name} is running again.`);
    speak(words);
    if (out.demo === null) said(words);         // it leaves the list: the line under the list says where it went
    if (r && openId === id) shut(r, true);
  } else {
    acts.set(id, { phase: "failed", verb, say: out.say, fresh: true });
    speak(out.say);
    if (out.error === "not-allowed") askWho();   // who may act has changed since we asked
  }
  again();
}

// ---------------------------------------------------------------- saying it

/** For a screen reader: what is under way and what came of it. */
function speak(words) {
  if (!sayEl) return;
  sayEl.textContent = "";
  clearTimeout(sayTimer);
  sayTimer = setTimeout(() => { sayEl.textContent = words || ""; }, 60);
}

/** For the eye: one line in place of the caption, for a few seconds. Nothing to dismiss. */
function said(words) {
  setText(saidText, words);
  foot.classList.add("is-said");
  saidUntil = Date.now() + SAID_MS;
  clearTimeout(saidTimer);
  saidTimer = setTimeout(() => { saidUntil = 0; foot.classList.remove("is-said"); again(); }, SAID_MS);
}

// ---------------------------------------------------------------- a row

function build(id) {
  const n = ++serial;
  const r = { id, item: null, state: null, kind: undefined, verb: null, shutTimer: 0 };
  const face = (k, ...kids) => h("span", { class: "demo-face", "aria-hidden": "true", dataset: { for: k } }, kids);

  r.icon = h("span", { class: "demo-icon", "aria-hidden": "true" });
  r.name = h("p", { class: "demo-name" });
  // one button for Stop, Start and "under way": its faces lie on top of each other, so its width never changes
  r.btn = h("button", { type: "button", class: "demo-btn", hidden: true, dataset: { face: "stop", act: "demo" } },
    face("stop", icon("stop"), h("span", { text: "Stop" })),
    face("start", icon("start"), h("span", { text: "Start" })),
    face("busy", h("i", { class: "demo-dot" })));
  r.top = h("div", { class: "demo-top" }, r.icon, r.name, r.btn);
  r.facts = h("p", { class: "demo-facts" });
  r.kindLine = h("p", { class: "demo-kind" });

  // the question: what stopping means, the way out, and the button that does it
  r.askTitle = h("p", { class: "demo-ask-title", id: `demo-ask-${n}-title` });
  r.askText = h("p", { class: "demo-ask-text", id: `demo-ask-${n}-text` });
  r.keep = h("button", { type: "button", class: "demo-keep", text: "Keep it running", dataset: { act: "demo" } });
  r.go = h("button", { type: "button", class: "demo-go", dataset: { face: "go", act: "demo" } },
    face("go", h("span", { text: "Stop it" })),
    face("busy", h("i", { class: "demo-dot" }), h("span", { text: "Stopping…" })));
  // the whole question carries data-act: a question left open is put away with its buttons in the past (Rewind)
  r.ask = h("div", {
    class: "demo-ask", id: `demo-ask-${n}`, role: "group", tabindex: "-1", hidden: true, dataset: { act: "demo" },
    "aria-labelledby": `demo-ask-${n}-title`, "aria-describedby": `demo-ask-${n}-text`,
  }, r.askTitle, r.askText, h("div", { class: "demo-ask-btns" }, r.keep, r.go));

  // the server's sentence when a try went wrong: beside the button that was pressed
  r.lineText = h("span");
  r.line = h("p", { class: "demo-line", hidden: true },
    h("span", { class: "demo-line-icon", "aria-hidden": "true" }, icon("warn")), r.lineText);

  r.li = h("li", { class: "demo" }, r.top, r.facts, r.kindLine, r.ask, r.line);

  r.btn.addEventListener("click", () => {
    if (r.btn.getAttribute("aria-disabled") === "true") return;
    if (r.verb === "stop") openAsk(r);
    else if (r.verb === "start") run(r.id, "start");
  });
  r.keep.addEventListener("click", () => {
    if (acts.get(r.id)?.phase === "working") return;
    acts.delete(r.id);
    shut(r, true);
    again();
  });
  r.go.addEventListener("click", () => {
    if (openId !== r.id || performance.now() - openedAt < ARM_MS) return;
    run(r.id, "stop");
  });
  return r;
}

/** Put a demo's words and the state of its buttons into its row. Only changes touch the page. */
function fill(r, it, may, now) {
  r.item = it;
  const name = nameOf(it);
  const running = it.state === "running", stopped = it.state === "stopped";
  const act = acts.get(r.id) || null;
  const working = act?.phase === "working";

  const stateKey = stopped ? "stopped" : "running";
  if (r.state !== null && r.state !== stateKey) settle(r);
  if (r.state !== stateKey) { r.state = stateKey; r.li.dataset.state = stateKey; }
  const kind = it.kind === "unit" ? "unit" : it.kind === "process" ? "process" : "other";
  if (r.kind !== kind) {
    r.kind = kind;
    r.icon.replaceChildren(icon(kind === "unit" ? "service" : "terminal"));
  }
  setText(r.name, name);
  // under way with no question open (a start, or a stop whose question made room for another): the row says so
  const busyWords = working && (act.verb === "start" || openId !== r.id) ? (act.verb === "start" ? "Starting…" : "Stopping…") : null;
  setText(r.facts, busyWords || factsOf(it, now));
  const kindWords = kindOf(it, name);
  setText(r.kindLine, kindWords);
  r.kindLine.hidden = !kindWords;

  // the button: only for someone who may act, and only for what can be done to this demo
  const verb = !may ? null : running ? "stop" : stopped && it.can_start === true ? "start" : null;
  r.verb = verb;
  const show = verb !== null || working;
  if (r.btn.hidden === show) r.btn.hidden = !show;
  // room for the button is kept while the server has not yet said who is looking, so the rows do not grow under a thumb
  r.li.classList.toggle("has-room", show || (hint && (running || it.can_start === true)));
  if (show) {
    const does = verb || act.verb;
    const btnFace = working ? "busy" : does;
    if (r.btn.dataset.face !== btnFace) r.btn.dataset.face = btnFace;
    r.btn.setAttribute("aria-label", working ? `${act.verb === "start" ? "Starting" : "Stopping"} ${name}`
      : `${does === "start" ? "Start" : "Stop"} ${name}`);
    r.btn.setAttribute("aria-disabled", String(working));
    if (does === "stop") {
      r.btn.setAttribute("aria-expanded", String(openId === r.id));
      r.btn.setAttribute("aria-controls", r.ask.id);
    } else {
      r.btn.removeAttribute("aria-expanded");
      r.btn.removeAttribute("aria-controls");
    }
  }

  // the question
  if (openId === r.id) {
    if (!working && verb !== "stop") shut(r);       // it stopped by itself, or this visitor may no longer act
    else {
      setText(r.askTitle, `Stop ${name}?`);
      setText(r.askText, kind === "unit" ? UNIT_SAYS : kind === "process" ? PROCESS_SAYS : OTHER_SAYS);
      const goFace = working ? "busy" : "go";
      if (r.go.dataset.face !== goFace) r.go.dataset.face = goFace;
      r.go.setAttribute("aria-label", working ? `Stopping ${name}` : "Stop it");
      r.go.setAttribute("aria-disabled", String(working));
      r.ask.classList.toggle("is-working", working);
      r.keep.tabIndex = working ? -1 : 0;
    }
  }

  // what went wrong, in the server's own words
  const failed = act?.phase === "failed";
  if (failed) {
    const home = openId === r.id ? r.ask : r.li;
    if (r.line.parentNode !== home) home.append(r.line);
    setText(r.lineText, act.say);
    if (act.fresh) {
      act.fresh = false;
      if (!reducedMotion()) {
        r.line.classList.remove("is-arriving");
        void r.line.offsetWidth;
        r.line.classList.add("is-arriving");
      }
    }
  }
  if (r.line.hidden === failed) r.line.hidden = !failed;
}

/** The row turned from running to stopped, or back: its new words settle in once. */
function settle(r) {
  if (!seen || reducedMotion() || document.hidden) return;
  r.li.classList.remove("is-settling");
  void r.li.offsetWidth;
  r.li.classList.add("is-settling");
  clearTimeout(r.settleTimer);
  r.settleTimer = setTimeout(() => r.li.classList.remove("is-settling"), cssMs("--t-base", 220) + 80);
}

// ---------------------------------------------------------------- the question

function openAsk(r) {
  if (openId === r.id) return;
  const other = openId ? rows.get(openId) : null;
  if (other) shut(other);          // one question at a time; a stop that is under way there goes on, and its row says so
  if (acts.get(r.id)?.phase === "failed") acts.delete(r.id);  // a new try starts clean
  openId = r.id;
  openedAt = performance.now();
  clearTimeout(r.shutTimer);
  r.ask.hidden = false;
  r.ask.classList.remove("is-leaving", "is-arriving");
  r.li.classList.add("is-asking");
  if (!reducedMotion()) {
    void r.ask.offsetWidth;
    r.ask.classList.add("is-arriving");
  }
  again();
  // the focus goes to the question itself, not to "Stop it": a held Enter key must not answer it
  r.ask.focus({ preventScroll: true });
  r.ask.scrollIntoView({ block: "nearest", behavior: reducedMotion() ? "auto" : "smooth" });
}

/** Close the question. back: give the keyboard to the row's own button even if it was not in the question. */
function shut(r, back = false) {
  if (openId !== r.id) return;
  const inside = r.ask.contains(document.activeElement);
  openId = null;
  r.li.classList.remove("is-asking");
  r.ask.classList.remove("is-working");
  if (r.btn.hasAttribute("aria-expanded")) r.btn.setAttribute("aria-expanded", "false");
  const done = () => {
    r.ask.hidden = true;
    r.ask.classList.remove("is-leaving", "is-arriving");
    r.go.dataset.face = "go";               // the next time it opens, it asks again
    if (r.line.parentNode === r.ask) r.li.append(r.line);
  };
  clearTimeout(r.shutTimer);
  if (reducedMotion() || document.hidden) done();
  else {
    r.ask.classList.remove("is-arriving");
    r.ask.classList.add("is-leaving");
    r.shutTimer = setTimeout(done, cssMs("--t-quick", 120) + 20);
  }
  if (inside || back) {
    if (!r.btn.hidden) r.btn.focus({ preventScroll: true });
    else titleEl?.focus({ preventScroll: true });
  }
}

function onKey(e) {
  if (e.key !== "Escape" || !openId) return;
  const r = rows.get(openId);
  if (!r || acts.get(openId)?.phase === "working") return;
  const a = document.activeElement;
  acts.delete(r.id);
  shut(r, !a || a === document.body || r.li.contains(a));
  again();
}

function onDown(e) {
  down = null;
  const r = openId ? rows.get(openId) : null;
  if (!r || r.li.contains(e.target)) return;
  down = { id: e.pointerId, x: e.clientX, y: e.clientY };
}

function onUp(e) {
  // a tap elsewhere closes the question; a finger that scrolled the page is not a tap
  const d = down;
  down = null;
  if (!d || d.id !== e.pointerId || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 10) return;
  closeAsk();
}

/** Close the question if one is open and nothing is under way in it. */
function closeAsk() {
  const r = openId ? rows.get(openId) : null;
  if (!r || acts.get(r.id)?.phase === "working") return;
  if (acts.get(r.id)?.phase === "failed") acts.delete(r.id);
  shut(r);
  again();
}

// ---------------------------------------------------------------- rows arriving and leaving

/** Bring the rows in line with the list. Returns what is needed to glide the ones that stay. */
function sync(items) {
  const ids = items.map((it) => it.id);
  const sig = ids.join("\n");
  if (sig === order) return null;
  order = sig;
  // moving through time (Rewind) changes the list in place: nothing slides in or out
  const move = seen && !sec.hidden && !reducedMotion() && !document.hidden && !past.on && !past.turning;
  const before = move ? new Map(Array.from(rows, ([id, r]) => [id, r.li.getBoundingClientRect().top])) : null;

  const old = Array.from(list.children).filter((li) => !li.classList.contains("is-leaving"));
  const gone = Array.from(rows.values()).filter((r) => !ids.includes(r.id));
  const lost = gone.find((r) => r.li.contains(document.activeElement));     // the keyboard was in a row that leaves
  if (lost) refocusAt = old.filter((li) => !gone.some((g) => g.li === li) || li === lost.li).indexOf(lost.li);
  // Each one leaves from where it stands, out of the flow, so the others can close the gap at once.
  // Where they stand is read for all of them first: taking one out of the flow moves the rest.
  const tops = move ? gone.map((r) => r.li.offsetTop) : [];
  // the card keeps its size until they are gone, so a leaving row never hangs out below it
  if (move && gone.length) list.style.minHeight = list.offsetHeight + "px";
  gone.forEach((r, i) => {
    rows.delete(r.id);
    if (openId === r.id) openId = null;
    if (acts.get(r.id)?.phase !== "working") acts.delete(r.id);
    clearTimeout(r.shutTimer);
    if (!move) { r.li.remove(); return; }
    r.li.style.top = tops[i] + "px";
    r.li.classList.add("is-leaving");
    r.li.inert = true;
    r.li.setAttribute("aria-hidden", "true");
    setTimeout(() => {
      r.li.remove();
      if (!list.querySelector(".is-leaving")) list.style.minHeight = "";
      again();
    }, cssMs("--t-quick", 120) + 40);
  });

  let prev = null;
  for (const id of ids) {
    let r = rows.get(id);
    if (!r) {
      r = build(id);
      rows.set(id, r);
      if (move) {
        // a new row waits for the ones that are leaving, so the two never show through each other
        r.li.classList.add("is-entering");
        r.li.classList.toggle("is-after", gone.length > 0);
        setTimeout(() => r.li.classList.remove("is-entering", "is-after"), cssMs("--t-base", 220) + cssMs("--t-quick", 120) + 60);
      }
    }
    // only a row that is out of place is moved: moving an element drops its focus
    let at = prev ? prev.nextSibling : list.firstChild;
    while (at && at !== r.li && at.classList.contains("is-leaving")) at = at.nextSibling;
    if (at !== r.li) list.insertBefore(r.li, at);
    prev = r.li;
  }
  return before;
}

function glide(before) {
  for (const [id, r] of rows) {
    if (!before.has(id) || !r.li.animate) continue;
    const dy = before.get(id) - r.li.getBoundingClientRect().top;
    if (Math.abs(dy) < 1) continue;
    r.li.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }],
      { duration: cssMs("--t-base", 220), easing: cssVar("--ease-out") || "ease-out" });
  }
}

/** The keyboard was in a row that left: it goes to the row that took its place, or to the heading. */
function refocus(ids) {
  const at = refocusAt;
  refocusAt = -1;
  const a = document.activeElement;
  if (a && a !== document.body && !a.closest(".demo.is-leaving")) return;      // it has found a place already
  const next = rows.get(ids[at]) || rows.get(ids[ids.length - 1]);
  if (next && !next.btn.hidden) next.btn.focus({ preventScroll: true });
  else titleEl?.focus({ preventScroll: true });
}

// ---------------------------------------------------------------- the section

function hideNow() {
  going = false;
  clearTimeout(goTimer);
  if (sec.contains(document.activeElement)) {
    // the section is going away with the keyboard in it: hand it to the heading before, "What is running"
    const before = $("#sec-services-title");
    if (before) { before.tabIndex = -1; before.focus({ preventScroll: true }); }
  }
  sec.hidden = true;
  sec.classList.remove("is-going");
}

/** On every full reading, and whenever the page's own state changes (a press, an answer, who may act). */
export function renderDemos(st) {
  if (!sec) return;
  last = st;
  const items = withHolds(read(st));
  const may = st?.actions?.demos === true && me.can_act === true;
  const now = Date.now() / 1000;

  const before = sync(items);
  for (const it of items) fill(rows.get(it.id), it, may, now);
  if (before) glide(before);
  if (refocusAt >= 0) refocus(items.map((it) => it.id));
  setText(countEl, countWords(items));

  // It is on the page only while there is something to show: a demo, one that is just leaving,
  // or the line that says where the last one went.
  const leaving = !!list.querySelector(".is-leaving");
  list.hidden = !rows.size && !leaving;
  if (rows.size || leaving || Date.now() < saidUntil) {
    going = false;
    clearTimeout(goTimer);
    sec.classList.remove("is-going");
    sec.hidden = false;
  } else if (!sec.hidden && !going) {
    if (!seen || reducedMotion() || document.hidden) hideNow();
    else {
      going = true;
      sec.classList.add("is-going");
      goTimer = setTimeout(hideNow, cssMs("--t-quick", 120) + 40);
    }
  }
  if (conn.hasData) seen = true;
}

/** Once, at start. */
export function initDemos() {
  sec = $("#sec-demos");
  list = $("#demos-list");
  countEl = $("#demos-count");
  titleEl = $("#sec-demos-title");
  if (!sec || !list) { sec = null; return; }
  if (titleEl) titleEl.tabIndex = -1;

  saidText = h("span");
  foot = h("p", { class: "demos-foot" },
    h("span", { class: "demos-about", text: ABOUT }),
    h("span", { class: "demos-said", "aria-hidden": "true" }, icon("good"), saidText));
  sayEl = h("p", { class: "sr-only", "aria-live": "polite" });
  sec.append(foot, sayEl);

  try { hint = localStorage.getItem(MAY_KEY) === "1"; } catch { /* no store: the rows simply grow when the button comes */ }
  if (hint) setTimeout(() => { if (hint) { hint = false; again(); } }, 4000);
  onActions(() => {
    hint = false;
    try { localStorage.setItem(MAY_KEY, me.can_act ? "1" : "0"); } catch { /* as above */ }
    again();
  });

  document.addEventListener("keydown", onKey);
  document.addEventListener("pointerdown", onDown, true);
  document.addEventListener("pointerup", onUp, true);
  document.addEventListener("pointercancel", () => { down = null; }, true);
  // a question nobody is looking at is closed: coming back to the page must not find "Stop it" waiting
  document.addEventListener("visibilitychange", () => { if (document.hidden) closeAsk(); });
  window.addEventListener("hashchange", closeAsk);            // a detail view opens over the page
}
