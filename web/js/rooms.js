// Nadi: rooms. The page is four rooms at every width, so it never grows into one long scroll:
// Pulse (the vitals; on a phone the lotus and the verdict too), Running (services, containers, demos,
// busy programs), Journal (the night shift, what happened) and Doors (ways in, shared folders, the
// server card; on a phone the machine and the foot too).
//
// The rooms are written in index.html, each section in its room. PLAN below is the one map of what
// lives where, for every width: the tabs' issue marks follow it, and on a phone it carries the three
// things that stand beside the rooms on a wider screen (the hero, the machine, the foot) into their
// room, and carries them back when the window grows. A comment is left where each one stood.
//
// Two ways to show them:
// - a phone (under 768 px): the rooms side by side, a pager that snaps (css/rooms.css), the tabs at
//   the thumb. A swipe or a tab moves between them; each room scrolls on its own.
// - a tablet and a desktop: the tabs are a strip that sticks under the top bar, and only the chosen
//   room shows under it. The page itself scrolls; each room keeps where it was scrolled to.
//
// The tabs are a real tablist at every width. The room never goes into the address (the detail
// sheet owns the hash). The chosen room is kept on this device ("nadi-room"), one value for all widths.

import { $, setText, reducedMotion } from "./dom.js";
import { icon, levelIcon, LEVEL_WORD } from "./icons.js";
import { conn, past, state, on } from "./store.js";
import { knownWord } from "./offline.js";
import { atWords } from "./rewind.js";
import { vitalOfIssue, sectionOfIssue, worse } from "./vitals.js";

const phone = matchMedia("(max-width: 767px)");
const KEY = "nadi-room";
const ROOMS = ["pulse", "running", "journal", "doors"];
// what lives where, in the order a room shows it on one column
const PLAN = {
  pulse: [".hero", "#vitals"],
  running: ["#sec-services", "#sec-containers", "#sec-demos", "#sec-busy"],
  journal: ["#sec-night", "#sec-journal"],
  doors: ["#sec-doors", "#sec-shares", "#sec-machine-card", "#sec-machine", ".foot"],
};
// Three of these stand beside the rooms from a tablet up: the hero (on the left, or on top), the
// machine (under the lotus: main.js puts it there) and the foot (under the room). On a phone they
// come into their room.
// which tab shows the mark of an issue: the room of the section the issue belongs to (sectionOfIssue)
const ROOM_OF_SECTION = Object.fromEntries(Object.entries(PLAN).flatMap(([room, sels]) =>
  sels.filter((s) => s.startsWith("#")).map((s) => [s.slice(1), room])));
const LEVELS = ["ok", "watch", "warn", "crit"];
const SETTLE_MS = 140;            // no scroll for this long: the pager has come to rest (where "scrollend" is not told)
const MOVED_PX = 6;               // further than this from its place, the pager is on its way

const root = document.documentElement;
let pager, bar, mark, chip, chipIcon, chipWord;
let rooms = [], tabs = [];
let ready = false;                // the rooms are set up
let paged = false;                // the rooms stand side by side (a phone)
let at = 0;                       // the room that is showing
let moving = false;
let trackRaf = 0, settleTimer = 0;
let hooks = {};
const marks = new Map();          // a node carried into a room -> the comment that keeps its place beside the rooms
const kept = [0, 0, 0, 0];        // from a tablet up: how far down each room was scrolled when it was left

const clampAt = (i) => Math.max(0, Math.min(ROOMS.length - 1, i));

/** The mark behind the current tab stands where the pager stands: between two tabs while a finger drags. */
function slide(pos) {
  mark.style.transform = "translateX(" + (pos * 100).toFixed(2) + "%)";
}

function stored() {
  try { return clampAt(ROOMS.indexOf(localStorage.getItem(KEY))); } catch { return 0; }
}
function store() {
  try { localStorage.setItem(KEY, ROOMS[at]); } catch { /* a browser that keeps nothing: the room is only not remembered */ }
}

// ---------------------------------------------------------------- carrying (a phone)

/** Move a node without restarting what moves inside it (the lotus breathes on), where the browser can. */
function put(parent, node, before = null) {
  if (typeof parent.moveBefore === "function" && node.isConnected && parent.isConnected) {
    try { parent.moveBefore(node, before); return; } catch { /* not this time: move it the old way */ }
  }
  parent.insertBefore(node, before);
}

/** On a phone: what stands beside the rooms comes in, before or after what is there already, as PLAN says. */
function gather() {
  ROOMS.forEach((name, i) => {
    const room = rooms[i];
    const here = PLAN[name].findIndex((sel) => { const n = $(sel); return n && room.contains(n); });
    PLAN[name].forEach((sel, k) => {
      const node = $(sel);
      if (!node || room.contains(node)) return;
      if (!marks.has(node)) {
        const keep = document.createComment(" " + sel + " stands here from a tablet up ");
        node.before(keep);
        marks.set(node, keep);
      }
      put(room, node, here >= 0 && k < here ? room.firstChild : null);
    });
  });
}

function scatter() {
  for (const [node, keep] of marks) {
    // only what still is where it was carried to: a section someone else has placed since stays there
    if (keep.parentNode && node.parentElement && rooms.includes(node.parentElement)) put(keep.parentNode, node, keep);
    keep.remove();
  }
  marks.clear();
}

// ---------------------------------------------------------------- which room is showing

function paintTabs() {
  tabs.forEach((tab, i) => {
    const cur = i === at;
    if (tab.__cur === cur) return;
    tab.__cur = cur;
    tab.setAttribute("aria-selected", String(cur));
    tab.tabIndex = cur ? 0 : -1;
  });
}

/** On a phone the verdict follows into the other rooms: its icon and word in the top bar, a tap goes back to the pulse. */
function paintChip() {
  if (!chip) return;
  const show = paged && at !== 0 && conn.hasData && root.dataset.ready === "1";
  if (chip.hidden === show) {
    chip.hidden = !show;
    root.classList.toggle("has-top-verdict", show);       // the name beside the glyph gives its place to the verdict
  }
  // while a restart from here is under way the server is not well or unwell: it is restarting
  const restarting = !past.on ? knownWord(conn) : null;
  const unkept = past.on && state.kept === "vitals";
  const level = restarting ? "restart" : unkept ? "unknown" : LEVELS.includes(root.dataset.level) ? root.dataset.level : "ok";
  const word = restarting ? restarting[0].toUpperCase() + restarting.slice(1) : unkept ? "Vitals only" : LEVEL_WORD[level];
  if (chip.dataset.level !== level) {
    chip.dataset.level = level;
    chipIcon.replaceChildren(restarting ? icon("restart", "lvl lvl-unknown") : levelIcon(level));
  }
  setText(chipWord, word);
  // a minute of the past says which minute it is about (the Rewind clock before it says so to the eye)
  const label = (past.on && past.at ? `At ${atWords(past.at)}: ${word.toLowerCase()}` : word) + ". Back to the pulse.";
  if (chip.getAttribute("aria-label") !== label) chip.setAttribute("aria-label", label);
}

/** A room is the one showing from now on. */
function show(i) {
  if (i === at) return;
  at = i;
  rooms[at].inert = false;
  paintTabs();
  paintChip();
  store();
}

/** From a tablet up: the page's scroll at which the strip sticks, so the room starts right under it. */
function stuckAt() {
  return Math.max(0, Math.round(pager.getBoundingClientRect().top + window.scrollY - bar.offsetHeight - stuckTop()));
}
function stuckTop() {
  return parseFloat(getComputedStyle(bar).top) || 0;
}

/** From a tablet up: only the chosen room shows. One that was scrolled into opens where it was left. */
function showAlone(i) {
  const from = at, top = stuckAt(), y = window.scrollY;
  const deep = y > top + 1;                               // the strip is stuck: the page is inside a room
  kept[from] = deep ? y - top : 0;
  rooms.forEach((room, k) => { room.hidden = k !== i; });
  show(i);
  slide(i);
  if (deep) window.scrollTo(0, top + kept[i]);
}

/** The pager has come to rest: the rooms out of sight are out of reach too (focus, screen readers). */
function settle() {
  clearTimeout(settleTimer);
  if (!paged) return;
  moving = false;
  rooms.forEach((room, i) => { const off = i !== at; if (room.inert !== off) room.inert = off; });
}

function track() {
  trackRaf = 0;
  if (!paged) return;
  const w = pager.clientWidth || 1;
  const pos = pager.scrollLeft / w;
  slide(pos);
  if (!moving && Math.abs(pager.scrollLeft - at * w) > MOVED_PX) {
    moving = true;
    hooks.closeNote?.();                                   // a note belongs to a row of the room that is leaving
  }
  show(clampAt(Math.round(pos)));
}

function onPagerScroll() {
  if (!trackRaf) trackRaf = requestAnimationFrame(track);
  clearTimeout(settleTimer);
  settleTimer = setTimeout(settle, SETTLE_MS);
}

/** Put the pager on a room at once, with no travel (the first paint, a turned screen). */
function jump(i) {
  at = clampAt(i);
  if (paged) {
    pager.scrollLeft = at * pager.clientWidth;
    settle();
  } else {
    rooms.forEach((room, k) => { room.hidden = k !== at; });
  }
  slide(at);
  paintTabs();
  paintChip();
}

/** Go to a room. On a phone smooth unless asked otherwise, or the person asked for less motion. */
export function goTo(i, { smooth = true } = {}) {
  if (!ready) return;
  i = clampAt(i);
  if (!paged) {
    if (i !== at) { hooks.closeNote?.(); showAlone(i); }
    return;
  }
  rooms[i].inert = false;
  const left = i * pager.clientWidth;
  if (Math.abs(pager.scrollLeft - left) < 1) { show(i); settle(); return; }
  const glide = smooth && !reducedMotion();
  pager.scrollTo({ left, behavior: glide ? "smooth" : "auto" });
  if (!glide) { hooks.closeNote?.(); slide(i); show(i); settle(); }
}

/** The tab of the room that is showing leads back to the top of that room. */
function toRoomTop() {
  const calm = reducedMotion();
  if (paged) { rooms[at].scrollTo({ top: 0, behavior: calm ? "auto" : "smooth" }); return; }
  const top = stuckAt();
  if (window.scrollY > top + 1) window.scrollTo({ top, behavior: calm ? "auto" : "smooth" });
}

/**
 * Bring something that lives in a room into sight: the room first, then the place in it. For the
 * links that lead to a row ("See the service"). Returns 0 when the target is in no room, so the
 * caller scrolls the page as it always did; 1 when the place is in the room that shows, 2 when
 * the room had to change for it.
 */
export function revealInRoom(target, { calm = false, block = "center" } = {}) {
  if (!ready || !target) return 0;
  const room = target.closest(".room");
  const i = rooms.indexOf(room);
  if (i < 0) return 0;
  if (!paged) {
    const went = i !== at;
    goTo(i);
    // html's scroll-padding keeps the place clear of the top bar, the strip and the time bar
    target.scrollIntoView({ block, behavior: calm || went || reducedMotion() ? "auto" : "smooth" });
    return went ? 2 : 1;
  }
  const r = room.getBoundingClientRect(), t = target.getBoundingClientRect();
  const want = room.scrollTop + (t.top - r.top) - (block === "start" ? 12 : Math.max(12, (r.height - t.height) / 2));
  const top = Math.max(0, Math.min(room.scrollHeight - room.clientHeight, want));
  if (i === at) { room.scrollTo({ top, behavior: calm || reducedMotion() ? "auto" : "smooth" }); return 1; }
  room.scrollTop = top;                                            // it arrives already at the right place
  goTo(i, { smooth: !calm });
  return 2;
}

// ---------------------------------------------------------------- the issues, as marks on the tabs

function roomOfIssue(key) {
  if (vitalOfIssue(key)) return "pulse";
  return ROOM_OF_SECTION[sectionOfIssue(key)] || "pulse";
}

function paintBadges(st) {
  const issues = Array.isArray(st?.verdict?.issues) ? st.verdict.issues : [];
  const worst = {};
  for (const it of issues) {
    if (!it || typeof it.key !== "string") continue;
    const room = roomOfIssue(it.key);
    worst[room] = worse(worst[room] || "ok", LEVELS.includes(it.level) ? it.level : "watch");
  }
  tabs.forEach((tab, i) => {
    const level = worst[ROOMS[i]] || "ok";
    if (tab.__level === level) return;
    tab.__level = level;
    const badge = $(".tab-badge", tab), says = $(".tab-says", tab);
    // the name a screen reader hears is set whole ("Running, needs a look"): built from the parts,
    // a browser puts a space before the comma, where the hidden words stand apart from the name
    const name = $(".tab-name", tab).textContent.trim();
    badge.hidden = level === "ok";
    if (level === "ok") { badge.replaceChildren(); says.textContent = ""; tab.setAttribute("aria-label", name); return; }
    badge.replaceChildren(levelIcon(level));
    says.textContent = ", " + LEVEL_WORD[level].toLowerCase();
    tab.setAttribute("aria-label", name + says.textContent);
  });
}

/** A room with nothing showing in it says so in one plain sentence. */
function paintEmpty() {
  ROOMS.forEach((name, i) => {
    const note = $(":scope > .room-empty", rooms[i]);
    if (!note) return;
    const some = PLAN[name].some((sel) => { const n = $(sel); return n && !n.hidden && rooms[i].contains(n); });
    if (note.hidden !== some) note.hidden = some;
  });
}

// ---------------------------------------------------------------- arranging

function apply() {
  const want = phone.matches;
  if (ready && want === paged) return;
  ready = true;
  paged = want;
  hooks.closeNote?.();
  root.classList.toggle("is-paged", paged);
  if (paged) {
    rooms.forEach((room) => { room.hidden = false; });
    gather();
    jump(at);
  } else {
    scatter();
    for (const room of rooms) room.inert = false;
    chip.hidden = true;
    root.classList.remove("has-top-verdict");
    jump(at);
  }
  paintEmpty();
  hooks.rearranged?.();
}

/** A link to a place on this page: the place may be in another room. */
function onLink(e) {
  if (!ready || e.defaultPrevented || e.button) return;
  const a = e.target.closest?.("a[href]");
  if (!a) return;
  if (a.classList.contains("wordmark")) {                 // "Nadi, home": the pulse, from its top
    const calm = reducedMotion();
    if (paged) {
      if (at === 0) rooms[0].scrollTo({ top: 0, behavior: calm ? "auto" : "smooth" });
      else { rooms[0].scrollTop = 0; goTo(0); }
    } else {
      goTo(0);
      window.scrollTo({ top: 0, behavior: calm ? "auto" : "smooth" });
    }
    return;
  }
  const href = a.getAttribute("href") || "";
  const target = /^#[A-Za-z][\w-]*$/.test(href) ? document.getElementById(href.slice(1)) : null;
  if (!target || !target.closest(".room")) return;
  e.preventDefault();
  revealInRoom(target, { calm: reducedMotion(), block: "start" });
  if (!target.matches("a[href], button, [tabindex]")) target.tabIndex = -1;
  target.focus({ preventScroll: true });
}

/** Arrow keys, Home and End move along the tabs and choose the room at once (a tablist's own keys). */
function onTabKey(e, i) {
  const to = e.key === "ArrowRight" ? (i + 1) % tabs.length : e.key === "ArrowLeft" ? (i - 1 + tabs.length) % tabs.length
    : e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : -1;
  if (to < 0 || to === i) return;
  e.preventDefault();
  tabs[to].focus();
  goTo(to);
}

/**
 * Once, at start. `rearranged` is called after the sections were carried; `closeNote` closes an
 * open note.
 */
export function initRooms(given = {}) {
  hooks = given;
  pager = $("#rooms");
  bar = $("#tabbar");
  chip = $("#top-verdict");
  mark = bar && $(".tab-mark", bar);
  if (!pager || !bar || !chip || !mark) return;
  chipIcon = $(".status-icon", chip);
  chipWord = $(".top-verdict-word", chip);
  rooms = ROOMS.map((name) => $(`.room[data-room="${name}"]`, pager));
  tabs = ROOMS.map((name) => $(`.tab[data-room="${name}"]`, bar));
  if (rooms.includes(null) || tabs.includes(null)) return;

  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => {
      if (i === at && !moving) toRoomTop();
      else goTo(i);
    });
    tab.addEventListener("keydown", (e) => onTabKey(e, i));
  });
  chip.addEventListener("click", () => goTo(0));
  on("conn", paintChip);              // the line went down for a restart from here, or came back
  pager.addEventListener("scroll", onPagerScroll, { passive: true });
  pager.addEventListener("scrollend", settle);
  document.addEventListener("click", onLink);
  // whether a finger or a mouse came last, or a key: rooms.css draws a room's outline only for keys
  document.addEventListener("pointerdown", () => root.classList.add("by-pointer"), { capture: true, passive: true });
  document.addEventListener("keydown", () => root.classList.remove("by-pointer"), true);
  // a turned or resized phone: the same room, at its new width
  let sizeRaf = 0;
  window.addEventListener("resize", () => {
    cancelAnimationFrame(sizeRaf);
    sizeRaf = requestAnimationFrame(() => { if (paged && !moving) jump(at); });
  }, { passive: true });
  phone.addEventListener("change", apply);
  bar.hidden = false;
  root.classList.add("has-rooms");
  apply();
}

/**
 * Once, right after the stream is started. A page that opens with a reading (live, or the one kept
 * on this device) opens in the room it was left in. A page that opens with nothing opens on the
 * pulse: only the hero has something to say then, and an empty room would say nothing at all.
 */
export function openRooms() {
  if (ready && conn.hasData) jump(stored());
}

/** On every reading: the marks on the tabs, the verdict in the top bar, the sentence of an empty room. */
export function renderRooms(st) {
  if (!ready) return;
  paintBadges(st);
  paintChip();
  paintEmpty();
}

/** The room an element scrolls in: only on a phone, where each room scrolls on its own. */
export function roomOf(el) {
  return paged && el ? el.closest(".room") : null;
}

/**
 * From a tablet up: how tall a room can be and still be seen whole once the strip has stuck: the
 * window, less the top bar and the strip above and the time bar below. 0 on a phone.
 */
export function roomView() {
  if (!ready || paged) return 0;
  const dock = $("#timebar");
  return window.innerHeight - stuckTop() - bar.offsetHeight - (dock && !dock.hidden ? dock.offsetHeight : 0);
}

