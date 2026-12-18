// Nadi: the conductor. Starts the stream, and on each reading tells every part of the page to
// update itself. Fast parts (lotus, tiles, open detail) update on every tick; lists on snapshots.

import { $, $$, h, setText, changed, differs, reducedMotion } from "./dom.js";
import { isNum, duration, greeting, prettyHost, when } from "./format.js";
import { hydrateIcons, icon, levelIcon, LEVEL_WORD } from "./icons.js";
import { state, conn, past, on, start } from "./store.js";
import { initLotus, renderLotus, holdBreath, deepBreath } from "./lotus.js";
import { initTiles, renderTiles, renderSparks } from "./tiles.js";
import { initSections, renderSections, fitJournal } from "./sections.js";
import { initDetail, renderDetail } from "./detail.js";
import { initTheme } from "./theme.js";
import { initNotes, renderNotes, bindNote, issueModel, followNote, closeNote } from "./note.js";
import { initActions } from "./actions.js";
import { initOutlook, renderOutlook } from "./outlook.js";
import { initDemos, renderDemos } from "./demos.js";
import { initShares, renderShares } from "./shares.js";
import { initOffline, lineWord, lineWords, noPulseWords, paintBanner, lift } from "./offline.js";
import { initRooms, openRooms, renderRooms } from "./rooms.js";
// the server card: Install updates, Restart the server, and the page while the server restarts
import { initMachine, renderMachineCard } from "./machine.js";
import { initLogs } from "./logs.js";
import { initRewind } from "./rewind.js";

const root = document.documentElement;
const LEVELS = ["ok", "watch", "warn", "crit"];

// ---------------------------------------------------------------- hero text

function renderGreeting(st) {
  const name = prettyHost(st.host?.name);
  const known = name !== "the server";
  setText($("#greeting"), `${greeting()}. Here is ${known ? name + "'s" : "the server's"} pulse.`);
  // the browser tab carries the server's own name once it has told us; until then it is plain "Nadi"
  const title = known ? `Nadi · the pulse of ${name}` : "Nadi";
  if (document.title !== title) document.title = title;
}

function sentence(text) {
  const t = String(text || "").trim();
  if (!t) return "";
  return /[.!?…]$/.test(t) ? t : t + ".";
}

/** A moment of the past (Rewind) that kept only the vitals: it has no verdict to show. */
const vitalsOnly = (st) => st.rewound === true && st.kept === "vitals";

function renderVerdict(st) {
  const v = st.verdict || {};
  const level = LEVELS.includes(v.level) ? v.level : "ok";
  if (root.dataset.level !== level) root.dataset.level = level;
  const unkept = vitalsOnly(st);

  const box = $("#verdict");
  const words = [level, v.headline, v.summary, unkept];
  const issues = (Array.isArray(v.issues) ? v.issues : []).filter(Boolean);
  const keys = issues.map((it, i) => (typeof it.key === "string" && it.key ? it.key : "issue-" + i));
  // New words or another list of issues change the height of what is said here, and everything
  // under it would jump. Where things stand is noted first, so they can glide to their new place.
  // Moving through time (Rewind) changes them in place: nothing glides.
  const glide = (differs(box, words) || differs($("#issues"), keys)) && issuesSeen && !reducedMotion() && !document.hidden &&
    !past.on && !past.turning ? standing() : null;

  if (changed(box, words)) {
    $("#verdict-icon").replaceChildren(levelIcon(unkept ? "unknown" : level));
    if (unkept) {
      const days = st.rewind?.keep_days;
      setText($("#verdict-headline"), "Only the vitals were kept.");
      setText($("#verdict-summary"), `For this minute Nadi kept the six vitals and not the rest: the verdict, what was running and the busiest programs are kept ${isNum(days) ? `for ${days} day${days === 1 ? "" : "s"}` : "for a few days"}, and only while Rewind is on.`);
    } else {
      setText($("#verdict-headline"), sentence(v.headline || { ok: "At peace", watch: "A little restless", warn: "Needs a look", crit: "In distress" }[level]));
      setText($("#verdict-summary"), v.summary || "");
    }
  }

  paintVerdictWord();

  const leaving = renderIssues(issues, keys, !!glide);
  if (glide) settle(glide, leaving);
  if (conn.hasData) issuesSeen = true;
}

// The issues under the verdict. One row for each, kept by the issue's key: a reading only changes
// the words of a row that is already there, so nothing is rebuilt when the minute turns. A new
// issue slides in, a mended one fades where it stood, and then the rows and the page under them
// glide to their new place. Only transforms move: the layout itself changes once, at the start.
const issueRows = new Map();          // issue key -> the parts of its row
let issuesSeen = false;               // the first list simply appears, with the rest of the page

function buildIssue(key) {
  const r = {
    level: null,
    icon: h("span", { class: "issue-icon", "data-note-aim": true }),
    word: h("span", { class: "sr-only" }),
    title: h("b", { class: "issue-title" }),
    detail: h("span", { class: "issue-detail" }),
    since: h("span", { class: "issue-since" }),
    asked: h("span", { class: "issue-asked", hidden: true }, icon("agent"), h("span", { text: "An agent was asked" })),
  };
  r.btn = h("button", { type: "button", class: "issue", dataset: { noteKey: "verdict:" + key } },
    r.icon, h("span", { class: "issue-text" }, r.word, r.title, r.detail, r.since, r.asked),
    h("span", { class: "more-sign", "aria-hidden": "true" }, icon("chevron")));
  r.li = h("li", { class: "issue-li" }, r.btn);
  r.unbind = bindNote(r.btn, () => issueModel(key));
  return r;
}

function fillIssue(r, it) {
  const lvl = LEVELS.includes(it.level) ? it.level : "watch";
  if (r.level !== lvl) {
    r.level = lvl;
    r.btn.dataset.level = lvl;
    r.icon.replaceChildren(levelIcon(lvl));
    setText(r.word, LEVEL_WORD[lvl] + ": ");
  }
  setText(r.title, it.title || "Something needs a look");
  setText(r.detail, it.detail || "");
  r.detail.hidden = !it.detail;
  setText(r.since, isNum(it.since) ? "Since " + when(it.since) : "");
  r.since.hidden = !isNum(it.since);
  r.asked.hidden = !it.thread;
}

/** Bring the list in line with the issues. Returns the rows that are leaving (still on the page, fading). */
function renderIssues(issues, keys, move) {
  const list = $("#issues");
  let gone = [];
  if (changed(list, keys)) {
    gone = Array.from(issueRows).filter(([k]) => !keys.includes(k)).map(([k, r]) => { issueRows.delete(k); r.unbind(); return r; });
    // Each one leaves from where it stands, out of the flow, so the layout can close over it at once.
    // Where they stand is read for all of them first: taking one out of the flow moves the rest.
    const tops = move ? gone.map((r) => r.li.getBoundingClientRect().top) : [];
    for (const r of gone) {
      if (move) { r.li.classList.add("is-leaving"); r.btn.tabIndex = -1; }
      else r.li.remove();
    }
    let prev = null;
    issues.forEach((it, i) => {
      const k = keys[i];
      let r = issueRows.get(k);
      if (!r) {
        r = buildIssue(k);
        issueRows.set(k, r);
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
    });
    // an empty list takes no room from the first moment, though its last rows are still fading in it
    list.classList.toggle("is-empty", !issues.length);
    if (move && gone.length) {
      const from = list.getBoundingClientRect().top;
      gone.forEach((r, i) => { r.li.style.top = (tops[i] - from).toFixed(1) + "px"; });
      setTimeout(() => {
        for (const r of gone) r.li.remove();
        list.hidden = !issueRows.size;
      }, cssMs("--t-quick", 120) + 40);
    }
  }
  issues.forEach((it, i) => fillIssue(issueRows.get(keys[i]), it));
  if (issues.length) list.hidden = false;
  else if (!list.querySelector(".is-leaving")) list.hidden = true;
  return gone.length > 0 && move;
}

/** What may be pushed about when the verdict's words or its issues change: the rows, and the page under them. */
function standing() {
  // under the hero stands the rest of the page; on a phone, where the hero is in the Pulse room, only the vitals
  const vitals = $("#vitals");
  const under = vitals && $(".hero").closest(".room") ? vitals : $(".content");
  const els = [$("#verdict-summary"), ...Array.from(issueRows.values(), (r) => r.li), $("#hero-extra"), under];
  return els.filter(Boolean).map((el) => [el, el.getBoundingClientRect().top]);
}

/**
 * The layout has changed in one step. Play that step back as a glide: each thing starts where it
 * stood and moves to where it now belongs. When rows are leaving, the rest waits until they have
 * faded, so nothing slides over them.
 */
function settle(stood, leaving) {
  const hold = leaving ? cssMs("--t-quick", 120) : 0;
  const duration = cssMs("--t-base", 220), easing = cssVar("--ease-out") || "ease-out";
  let moved = false;
  for (const [el, top] of stood) {
    if (!el.isConnected || !el.animate || el.classList.contains("is-leaving")) continue;
    const dy = top - el.getBoundingClientRect().top;
    if (Math.abs(dy) < 1) continue;
    moved = true;
    el.animate([{ transform: `translateY(${dy.toFixed(1)}px)` }, { transform: "none" }], { duration, delay: hold, easing, fill: "backwards" });
  }
  if (moved) followNote(hold + duration);      // a note that is open on something that glides goes with it
}

/** A timing or a curve from motion.css, so movement made here matches the rest of the page. */
function cssVar(name) { return getComputedStyle(root).getPropertyValue(name).trim(); }
function cssMs(name, fallback) {
  const v = parseFloat(cssVar(name));
  return Number.isFinite(v) ? v : fallback;
}

/** While we cannot hear the server, the verdict is only what we last heard. Say so, once the wait has lasted. */
function paintVerdictWord() {
  if (!conn.hasData) return;
  if (past.on && vitalsOnly(state)) { setText($("#verdict-word"), "Vitals only"); return; }
  const level = LEVELS.includes(root.dataset.level) ? root.dataset.level : "ok";
  // a moment of the past says how it was then; "last heard" is about the line to the present
  const old = !past.on && conn.settled && (conn.status === "lost" || conn.kept);
  setText($("#verdict-word"), (old ? "Last heard: " : "") + LEVEL_WORD[level]);
}

function renderAwake(st) {
  const host = st.host || {};
  let up = null;
  if (isNum(host.boot_ts) && isNum(st.ts)) up = st.ts - host.boot_ts;
  else if (isNum(host.uptime_s)) up = host.uptime_s;
  const el = $("#awake");
  el.hidden = up === null;
  if (up !== null) setText($("#awake-text"), "Awake " + duration(up));
}

// ---------------------------------------------------------------- connection

const liveWord = $("#live-word");
const liveDot = $(".live-dot i");
let dimmed = false;                  // the lotus and the vitals are dimmed: what they show is not live

function renderConn() {
  const s = conn.status;
  if (root.dataset.conn !== s) root.dataset.conn = s;
  // the reading on the page is the one kept on this device, and the server has not spoken yet
  root.toggleAttribute("data-kept", conn.kept);
  // a minute of the past is on the page: the pill says so, never "live" (the line itself is said once it is down)
  const pastShown = past.on && s === "live" && !conn.kept;
  root.toggleAttribute("data-shows-past", pastShown);
  setText(liveWord, pastShown ? "past" : lineWord(conn));
  const dim = s === "stale" || s === "lost" || conn.kept;
  if (dimmed && !dim) lift();
  dimmed = dim;
  holdBreath(dim || past.on);           // a moment of the past is still: the lotus does not breathe
  paintVerdictWord();
  if (conn.hasData) renderShares();        // "Ready" becomes "Last heard: ready" while the line is down
  renderBanner();
}

function renderBanner() {
  // With a reading on the page, the banner says what is wrong with the line. With none, the
  // hero has all the room and says it itself.
  if (paintBanner(conn.hasData ? lineWords(conn) : null)) {
    stickHero();
    // the page under the bar has just moved, by a glide or at once: an open note goes with its row
    followNote(reducedMotion() ? 0 : cssMs("--t-base", 220));
  }
  if (!conn.hasData) {
    const words = noPulseWords(conn);
    setText($("#verdict-word"), words.word);
    setText($("#verdict-headline"), words.headline);
    setText($("#verdict-summary"), words.summary);
  }
}

function beat() {
  if (reducedMotion() || document.hidden || past.on || !liveDot.animate) return;     // the past does not beat
  liveDot.animate([{ transform: "scale(1)", opacity: 0.55 }, { transform: "scale(2.6)", opacity: 0 }], { duration: 900, easing: "ease-out" });
}

// ---------------------------------------------------------------- layout helpers

const wideScreen = matchMedia("(min-width: 1024px)");
const midScreen = matchMedia("(min-width: 768px) and (max-width: 1023px)");      // a tablet

/** The height of Rewind's time bar where it is docked over the page (from a tablet up), else 0. */
function dockHeight() {
  const dock = $("#timebar");
  return dock && !dock.hidden && getComputedStyle(dock).position === "fixed" ? dock.offsetHeight : 0;
}

/**
 * "The machine" lives under the lotus from a tablet up, and in the Doors room on a phone, after
 * the server card. Under the lotus it shows as much as there is room for: on a desktop what the window
 * leaves, so the lotus and the verdict are never pushed out of view; on a tablet what the issues
 * leave beside the lotus. That is all of it, or its first lines (the name, the model, what it
 * runs), or only its heading. The heading opens the rest. A fold or an unfold made by hand is kept.
 */
let machineByHand = null;          // true = opened by hand, false = folded by hand, null = Nadi decides
const MACHINE_LEAST = 3;           // fewer lines than this say too little: the heading alone is better

/** all = every line, 0 = the heading alone, a number between = that many lines. */
function setMachine(lines) {
  const sec = $("#sec-machine"), rows = $$("#machine .machine-row");
  const all = lines === true || lines >= rows.length;
  const some = all || lines > 0;
  sec.classList.toggle("is-open", some);
  sec.classList.toggle("is-part", some && !all);
  rows.forEach((row, i) => { row.hidden = !all && i >= lines; });
  $("#machine-fold").setAttribute("aria-expanded", String(all));
}

/**
 * On a tablet the lotus and the verdict stand side by side, each at the middle of the other. The
 * machine opened by hand makes the lotus's cell taller, and the middle would move down with it:
 * the verdict is held where it stood (`--hold` on the block, used by app.css).
 */
function holdVerdict(opened) {
  const block = $(".verdict-block");
  let lift = 0;
  if (opened) {
    const stage = $(".lotus-stage"), open = stage.offsetHeight, own = block.offsetHeight;
    setMachine(0);
    const folded = stage.offsetHeight;
    setMachine(true);
    lift = Math.round((Math.max(open, own) - Math.max(folded, own)) / 2);
  }
  const value = lift > 0 ? `-${lift}px` : "";
  if (block.style.getPropertyValue("--hold") !== value) {
    if (value) block.style.setProperty("--hold", value); else block.style.removeProperty("--hold");
  }
}

function placeMachine() {
  const sec = $("#sec-machine"), hero = $(".hero");
  const wide = wideScreen.matches;
  // under the lotus: on a desktop below the issues, on a tablet in the lotus's own cell, beside them
  const slots = [$("#hero-extra"), $("#lotus-extra")];
  const home = wide ? slots[0] : midScreen.matches ? slots[1] : null;
  if (home) { if (sec.parentElement !== home) home.append(sec); }
  else if (slots.includes(sec.parentElement)) $("#sec-machine-card").after(sec);
  if (machineByHand !== null) {
    setMachine(machineByHand ? true : 0);
    holdVerdict(home === slots[1] && machineByHand);
    return;
  }
  holdVerdict(false);
  if (!home || !conn.hasData) { setMachine(0); return; }
  // try it whole: measured and decided in one go, so nothing is painted in between
  setMachine(true);
  // how much too tall it is whole: on a desktop for the window, on a tablet for the room the
  // verdict and its issues leave beside the lotus
  const over = wide ? hero.offsetHeight - (window.innerHeight - $(".topbar").offsetHeight - dockHeight())
    : $(".lotus-stage").offsetHeight - $(".verdict-block").offsetHeight;
  if (over <= 0) return;
  const rows = $$("#machine .machine-row");
  const keep = rows.length - Math.ceil(over / (rows[0]?.offsetHeight || 30));
  setMachine(keep >= MACHINE_LEAST ? keep : 0);
}

/** Keep the sticky column usable when it is taller than the window: it sticks at its bottom. */
function stickHero() {
  const hero = $(".hero");
  if (!wideScreen.matches) { hero.style.top = ""; return; }
  const bar = $(".topbar").offsetHeight, dock = dockHeight();
  const room = window.innerHeight - bar - dock;
  const tall = hero.offsetHeight;
  hero.style.top = (tall > room ? window.innerHeight - dock - tall - 16 : bar) + "px";
}

function arrange() {
  placeMachine();
  fitJournal();
  stickHero();
}

/**
 * The heights CSS needs to keep things clear of each other: the top bar (the conn banner and the
 * Rewind ribbon make it taller), under which the strip of rooms sticks; and the time bar, docked
 * over the bottom of the page from a tablet up, which the page leaves room for.
 */
function measureBars() {
  const top = $(".topbar").offsetHeight + "px", dock = dockHeight() + "px";
  if (root.style.getPropertyValue("--top-h") !== top) root.style.setProperty("--top-h", top);
  if (root.style.getPropertyValue("--dock-h") !== dock) root.style.setProperty("--dock-h", dock);
}

// ---------------------------------------------------------------- go

/**
 * The page turned to a minute of the past or back to now (Rewind). The words that belong to now
 * follow: the pill in the top bar says "past", the verdict is no longer read out (scrubbing would
 * read it minute by minute), and "What is running" says "What was running". The greeting is hidden
 * by rewind.css.
 */
function turnTime() {
  $("#verdict").setAttribute("aria-live", past.on ? "off" : "polite");
  setText($("#sec-services-title"), past.on ? "What was running" : "What is running");
  renderConn();
}

function renderFast(st) {
  renderLotus(st);
  renderTiles(st);
  renderVerdict(st);
  renderAwake(st);
}

function init() {
  hydrateIcons();
  initTheme();
  initLotus();
  initTiles();
  initSections();
  initDetail();
  initNotes();
  initActions();
  initOutlook();
  initDemos();
  initShares();
  initLogs();
  initOffline();
  initMachine();             // before the line is listened to below: a restart from here speaks for it
  // on a phone the sections are carried into four rooms, and carried back when the window grows
  initRooms({ rearranged: arrange, closeNote });
  // Rewind: the button in the top bar, its time bar and ribbon, the page drawn at another minute
  initRewind();
  measureBars();
  wideScreen.addEventListener("change", arrange);
  midScreen.addEventListener("change", arrange);
  let resizeRaf = 0;
  window.addEventListener("resize", () => { cancelAnimationFrame(resizeRaf); resizeRaf = requestAnimationFrame(() => { measureBars(); arrange(); }); }, { passive: true });
  if (typeof ResizeObserver === "function") {
    // the column grew or shrank (an issue came or went): the machine takes the room that is left
    let heroRaf = 0;
    new ResizeObserver(() => { cancelAnimationFrame(heroRaf); heroRaf = requestAnimationFrame(arrange); }).observe($(".hero"));
    // a stack of sections grew or shrank, or its room came into view: the journal takes its length again
    let colsRaf = 0;
    const cols = new ResizeObserver(() => { cancelAnimationFrame(colsRaf); colsRaf = requestAnimationFrame(fitJournal); });
    for (const col of $$(".sections-col")) cols.observe(col);
    // the top bar grew (a banner, the Rewind ribbon) or the time bar came or went: what sticks and what docks moves with them
    let barsRaf = 0;
    const bars = new ResizeObserver(() => { cancelAnimationFrame(barsRaf); barsRaf = requestAnimationFrame(() => { measureBars(); arrange(); }); });
    bars.observe($(".topbar"));
    if ($("#timebar")) bars.observe($("#timebar"));
  }
  $("#machine-fold").addEventListener("click", () => {
    // from the heading alone, or from its first lines, a tap shows all of it; from all of it, it folds
    machineByHand = $("#machine-fold").getAttribute("aria-expanded") !== "true";
    arrange();
  });

  on("snapshot", (st, { first, kept, turned }) => {
    if (turned) turnTime();
    renderGreeting(st);
    renderFast(st);
    renderSections(st);
    renderOutlook(st);
    renderDemos(st);
    renderShares(st);
    renderMachineCard(st);
    renderNotes(st);
    renderSparks();
    renderDetail(st, true);
    arrange();
    if (first) {
      root.dataset.ready = "1";
      // A page that opens with nothing kept waits dimmed, like a kept reading does. Its first
      // reading lifts the vitals the same way waking does, so both openings are one gesture.
      if (!kept) lift();
    }
    renderRooms(st);
    holdBreath(dimmed || past.on);
  });
  on("tick", (st) => {
    if (!conn.hasData) return;
    renderFast(st);
    renderRooms(st);
    renderNotes(st);
    renderSparks();
    renderDetail(st, false);
  });
  on("conn", renderConn);
  on("beat", beat);
  // the page had only an old reading, and now the server speaks again: the lotus takes one deep breath
  on("wake", deepBreath);

  // words like "2 h ago" and the greeting age even when no data changes
  setInterval(() => {
    if (document.hidden) return;
    if (conn.hasData) { renderSections(state); renderGreeting(state); renderVerdict(state); renderRooms(state); }
    renderBanner();
  }, 20000);
  setInterval(() => { if (!document.hidden && conn.status !== "live") renderBanner(); }, 1000);

  // iOS Safari shows :active (the small press-in of tiles and buttons) only when something listens for touches
  document.addEventListener("touchstart", () => {}, { passive: true });

  renderConn();
  start();
  openRooms();
}

init();

void $$;
