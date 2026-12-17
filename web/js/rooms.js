// Nadi: rooms. On a phone the page is not one long scroll but four short screens side by side:
// Pulse (the lotus, the verdict, the vitals), Running (services, demos, busy programs), Journal
// (the night shift, what happened) and Doors (shared folders, the machine, ways in, the footer).
// A swipe sideways or a tab at the thumb moves between them; each room scrolls on its own.
//
// The page itself is written once, in the order a wide screen shows it (index.html). Below 768 px
// the sections are carried into the rooms, and carried back when the window grows: a comment is
// left where each one stood. Nothing here runs on a wide screen.
//
// The pager is the browser's own: a row that snaps (css/rooms.css). This file only keeps the tab
// bar, the top bar and the keyboard in step with it.

import { $, setText, reducedMotion } from "./dom.js";
import { levelIcon, LEVEL_WORD } from "./icons.js";
import { conn } from "./store.js";
import { vitalOfIssue, sectionOfIssue, worse } from "./vitals.js";

const phone = matchMedia("(max-width: 767px)");
const KEY = "nadi-room";
const ROOMS = ["pulse", "running", "journal", "doors"];
// what lives where, in the order it is shown
const PLAN = {
  pulse: [".hero", "#vitals"],
  running: ["#sec-services", "#sec-demos", "#sec-busy"],
  journal: ["#sec-night", "#sec-journal"],
  doors: ["#sec-shares", "#sec-machine", "#sec-doors", ".foot"],
};
const ROOM_OF_SECTION = { "sec-services": "running", "sec-night": "journal", "sec-doors": "doors", "sec-shares": "doors" };
const LEVELS = ["ok", "watch", "warn", "crit"];
const SETTLE_MS = 140;            // no scroll for this long: the pager has come to rest (where "scrollend" is not told)
const MOVED_PX = 6;               // further than this from its place, the pager is on its way

const root = document.documentElement;
let pager, bar, mark, chip, chipIcon, chipWord;
let rooms = [], tabs = [];
let on = false;                   // the page is arranged as rooms right now
let opened = false;               // the page has had its chance to open with a reading (see openRooms)
let at = 0;                       // the room that is showing
let moving = false;
let trackRaf = 0, settleTimer = 0;
let hooks = {};
const marks = new Map();          // a section -> the comment that keeps its place in the long page

const clampAt = (i) => Math.max(0, Math.min(ROOMS.length - 1, i));

/** The mark behind the current tab's icon stands where the pager stands: between two tabs while a finger drags. */
function slide(pos) {
  mark.style.transform = "translateX(" + (pos * 100).toFixed(2) + "%)";
}

function stored() {
  try { return clampAt(ROOMS.indexOf(sessionStorage.getItem(KEY))); } catch { return 0; }
}
function store() {
  try { sessionStorage.setItem(KEY, ROOMS[at]); } catch { /* a browser that keeps nothing: the room is only not remembered */ }
}

// ---------------------------------------------------------------- carrying the sections

/** Move a node without restarting what moves inside it (the lotus breathes on), where the browser can. */
function put(parent, node, before = null) {
  if (typeof parent.moveBefore === "function" && node.isConnected && parent.isConnected) {
    try { parent.moveBefore(node, before); return; } catch { /* not this time: move it the old way */ }
  }
  parent.insertBefore(node, before);
}

function gather() {
  ROOMS.forEach((name, i) => {
    for (const sel of PLAN[name]) {
      const node = $(sel);
      if (!node) continue;
      if (!marks.has(node)) {
        const mark = document.createComment(" " + sel + " stands here on a wide screen ");
        node.before(mark);
        marks.set(node, mark);
      }
      put(rooms[i], node);
    }
  });
}

function scatter() {
  for (const [node, mark] of marks) {
    // only what still is where it was carried to: a section someone else has placed since stays there
    if (mark.parentNode && node.parentElement && rooms.includes(node.parentElement)) put(mark.parentNode, node, mark);
    mark.remove();
  }
  marks.clear();
}

// ---------------------------------------------------------------- which room is showing

function paintTabs() {
  tabs.forEach((tab, i) => {
    const cur = i === at;
    if (tab.__cur === cur) return;
    tab.__cur = cur;
    if (cur) tab.setAttribute("aria-current", "true"); else tab.removeAttribute("aria-current");
  });
}

/** The verdict follows into the other rooms: its icon and word in the top bar, a tap goes back to the pulse. */
function paintChip() {
  if (!chip) return;
  const show = on && at !== 0 && conn.hasData && root.dataset.ready === "1";
  if (chip.hidden === show) {
    chip.hidden = !show;
    root.classList.toggle("has-top-verdict", show);       // the name beside the glyph gives its place to the verdict
  }
  const level = LEVELS.includes(root.dataset.level) ? root.dataset.level : "ok";
  if (chip.dataset.level !== level) {
    chip.dataset.level = level;
    chipIcon.replaceChildren(levelIcon(level));
    chip.setAttribute("aria-label", `${LEVEL_WORD[level]}. Back to the pulse.`);
  }
  setText(chipWord, LEVEL_WORD[level]);
}

/** A room came to the middle of the screen: it is the one showing from now on. */
function show(i) {
  if (i === at) return;
  at = i;
  rooms[at].inert = false;
  paintTabs();
  paintChip();
  store();
}

/** The pager has come to rest: the rooms out of sight are out of reach too (focus, screen readers). */
function settle() {
  clearTimeout(settleTimer);
  if (!on) return;
  moving = false;
  rooms.forEach((room, i) => { const off = i !== at; if (room.inert !== off) room.inert = off; });
}

function track() {
  trackRaf = 0;
  if (!on) return;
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
  pager.scrollLeft = at * pager.clientWidth;
  slide(at);
  paintTabs();
  paintChip();
  settle();
}

/** Go to a room. Smooth unless asked otherwise, or the person asked for less motion. */
export function goTo(i, { smooth = true } = {}) {
  if (!on) return;
  i = clampAt(i);
  rooms[i].inert = false;
  const left = i * pager.clientWidth;
  if (Math.abs(pager.scrollLeft - left) < 1) { show(i); settle(); return; }
  const glide = smooth && !reducedMotion();
  pager.scrollTo({ left, behavior: glide ? "smooth" : "auto" });
  if (!glide) { hooks.closeNote?.(); slide(i); show(i); settle(); }
}

/**
 * Bring something that lives in a room into sight: the room first, then the place in it. For the
 * links that lead to a row ("See the service"). Returns 0 when the page is not in rooms, so the
 * caller scrolls the page as it always did; 1 when the place is in the room that shows, 2 when
 * the pager had to travel to it.
 */
export function revealInRoom(target, { calm = false, block = "center" } = {}) {
  if (!on || !target) return 0;
  const room = target.closest(".room");
  const i = rooms.indexOf(room);
  if (i < 0) return 0;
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
    badge.hidden = level === "ok";
    if (level === "ok") { badge.replaceChildren(); says.textContent = ""; return; }
    badge.replaceChildren(levelIcon(level));
    says.textContent = ", " + LEVEL_WORD[level].toLowerCase();
  });
}

// ---------------------------------------------------------------- arranging

function apply() {
  const want = phone.matches;
  if (want === on) return;
  on = want;
  hooks.closeNote?.();
  if (on) {
    gather();
    pager.hidden = false;
    bar.hidden = false;
    root.classList.add("has-rooms");
    jump(opened ? stored() : 0);
  } else {
    root.classList.remove("has-rooms");
    scatter();
    pager.hidden = true;
    bar.hidden = true;
    chip.hidden = true;
    root.classList.remove("has-top-verdict");
    for (const room of rooms) room.inert = false;
  }
  hooks.rearranged?.();
}

/** A link to a place on this page: the place may be in another room. */
function onLink(e) {
  if (!on || e.defaultPrevented || e.button) return;
  const a = e.target.closest?.("a[href]");
  if (!a) return;
  if (a.classList.contains("wordmark")) {                 // "Nadi, home": the pulse, from its top
    if (at === 0) rooms[0].scrollTo({ top: 0, behavior: reducedMotion() ? "auto" : "smooth" });
    else { rooms[0].scrollTop = 0; goTo(0); }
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

/** Once, at start. `rearranged` is called after the sections were carried; `closeNote` closes an open note. */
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
      // the tab of the room that is showing leads back to its top
      if (i === at && !moving) rooms[i].scrollTo({ top: 0, behavior: reducedMotion() ? "auto" : "smooth" });
      else goTo(i);
    });
    tab.addEventListener("keydown", (e) => {
      const to = e.key === "ArrowRight" ? i + 1 : e.key === "ArrowLeft" ? i - 1 : e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : -1;
      if (to < 0 || to >= tabs.length || to === i) return;
      e.preventDefault();
      tabs[to].focus();
    });
  });
  chip.addEventListener("click", () => goTo(0));
  pager.addEventListener("scroll", onPagerScroll, { passive: true });
  pager.addEventListener("scrollend", settle);
  document.addEventListener("click", onLink);
  // a turned or resized phone: the same room, at its new width
  let sizeRaf = 0;
  window.addEventListener("resize", () => {
    cancelAnimationFrame(sizeRaf);
    sizeRaf = requestAnimationFrame(() => { if (on && !moving) jump(at); });
  }, { passive: true });
  phone.addEventListener("change", apply);
  apply();
}

/**
 * Once, right after the stream is started. A page that opens with a reading (live, or the one kept
 * on this device) opens in the room it was left in. A page that opens with nothing opens on the
 * pulse: only the hero has something to say then, and an empty room would say nothing at all.
 */
export function openRooms() {
  opened = true;
  if (on && conn.hasData) jump(stored());
}

/** On every reading: the marks on the tabs and the verdict in the top bar. */
export function renderRooms(st) {
  if (!pager) return;
  paintBadges(st);
  paintChip();
}

/** The room an element scrolls in, when the page is arranged as rooms. */
export function roomOf(el) {
  return on && el ? el.closest(".room") : null;
}
