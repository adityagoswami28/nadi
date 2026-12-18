// Nadi: the outlook and the record. Where the disk and the battery are heading (snapshot.forecast)
// and when the server was awake (snapshot.uptime): the "Uptime" tile among the vitals, and the record
// with its 30 day strip, which the tile opens as a detail view (detail.js mounts it with mountRecord).
// See API.md "forecast" and "uptime".
//
// The outlook is words first: diskOutlook() and batteryOutlook() turn the forecast into the sentences
// the detail views and the storage tile show, so they all say the same thing. The record is a strip of
// days, one mark a day, with the same reading as a sentence above it and as a list under it.

import { $, h, clear, setText, changed, reducedMotion } from "./dom.js";
import { isNum, num, bytes, duration } from "./format.js";
import { icon } from "./icons.js";
import { state } from "./store.js";
import { marks } from "./vitals.js";
import { bindNote } from "./note.js";

const DAY = 86400;
const LOCALE = (typeof navigator !== "undefined" && navigator.language) || undefined;

// ---------------------------------------------------------------- words for time ahead

/** A stretch of time ahead as people say it: "about 6 days", "about 6 weeks", "about 14 months", "about 4 years". */
export function spanWords(days) {
  if (!isNum(days) || days < 0) return null;
  if (days < 1) return "less than a day";
  if (days < 1.5) return "about a day";
  if (days < 13.5) return `about ${Math.round(days)} days`;
  if (days < 59) return `about ${Math.round(days / 7)} weeks`;
  const months = days / 30.44;
  if (months < 23.5) return `about ${Math.round(months)} months`;
  if (days > 3653) return "more than ten years";
  return `about ${Math.round(days / 365.25)} years`;
}

const fmtCache = new Map();
/** A date formatter, in the given time zone when the browser knows it. */
function fmt(opts, tz) {
  const key = JSON.stringify(opts) + (tz || "");
  let f = fmtCache.get(key);
  if (!f) {
    try { f = new Intl.DateTimeFormat(LOCALE, tz ? { ...opts, timeZone: tz } : opts); }
    catch { f = new Intl.DateTimeFormat(LOCALE, opts); }       // a zone name this browser does not know
    fmtCache.set(key, f);
  }
  return f;
}

/** A day far ahead: "21 December" this year, "January 2028" when it is too far off for a day to mean anything. */
function aroundDate(ts, now) {
  if (!isNum(ts)) return null;
  const far = ts - now > 300 * DAY;
  return fmt(far ? { month: "long", year: "numeric" } : { day: "numeric", month: "long" }).format(new Date(ts * 1000));
}

/** "30 days", "1 day", "1.6 days": how much history an answer rests on. */
function daysOf(n, digits = 0) {
  const text = num(n, digits);
  return `${text} ${text === "1" ? "day" : "days"}`;
}

/** "and there are 1.6 so far", for a forecast that is still learning. */
function soFar(basis) {
  if (!isNum(basis) || basis < 0.05) return "and the history has only just begun";
  const text = num(basis, 1);
  return `and there ${text === "1" ? "is" : "are"} ${text} so far`;
}

// ---------------------------------------------------------------- the outlook, in words

/**
 * Where the main disk is heading. null when the server sends no forecast (an older backend).
 *   { state, near, level, lead, more, short, perDayPct }
 * lead is the sentence that carries the meaning; more is what it rests on; short is a few words
 * for the tile, set only when the day is near (within thresholds.disk_days); perDayPct is the
 * slope for the chart's dashed line, in percent of the disk a day, or null for no line.
 */
export function diskOutlook(st = state) {
  const f = st?.forecast?.disk;
  if (!f || typeof f !== "object") return null;
  const now = isNum(st.ts) ? st.ts : Date.now() / 1000;
  const basis = isNum(f.basis_days) && f.basis_days >= 1 ? daysOf(Math.round(f.basis_days)) : null;
  const out = { state: f.state, near: false, level: "ok", lead: "", more: "", short: "", perDayPct: null };

  if (f.state === "learning") {
    out.lead = `Still learning: an outlook needs about 3 days of history, ${soFar(f.basis_days)}.`;
    return out;
  }
  if (f.state === "steady") {
    out.lead = basis ? `Not filling up: it has held steady for ${basis}.` : "Not filling up: it is holding steady.";
    out.perDayPct = 0;
    return out;
  }
  if (f.state === "shrinking") {
    out.lead = basis ? `Not filling up: it has been getting emptier for ${basis}.` : "Not filling up: it is getting emptier.";
    if (isNum(f.per_day) && f.per_day !== 0) out.more = `About ${bytes(Math.abs(f.per_day))} are freed a day.`;
    if (isNum(f.pct_per_day)) out.perDayPct = -Math.abs(f.pct_per_day);
    return out;
  }
  if (f.state !== "ok" || !isNum(f.days_to_full)) return null;

  const days = f.days_to_full;
  const date = isNum(f.full_ts) && days >= 1.5 && days <= 3653 ? aroundDate(f.full_ts, now) : null;
  out.lead = days > 3653
    ? "At this rate the main disk has room for more than ten years."
    : `At this rate the main disk is full in ${spanWords(days)}${date ? `, around ${date}` : ""}.`;
  const grows = isNum(f.per_day) && f.per_day > 0 ? `It grows by about ${bytes(f.per_day)} a day.` : "";
  out.more = [grows, basis ? `Worked out from the last ${basis}.` : ""].filter(Boolean).join(" ");
  if (isNum(f.pct_per_day)) out.perDayPct = Math.abs(f.pct_per_day);
  if (days <= marks(st).disk_days) {
    out.near = true;
    out.level = "watch";
    out.short = `Full in ${spanWords(days)}`;
  }
  return out;
}

/**
 * How the battery wears. null when there is no forecast or no battery (the view says so itself).
 *   { state, lead, more }
 */
export function batteryOutlook(st = state) {
  const f = st?.forecast?.battery;
  if (!f || typeof f !== "object" || f.state === "none") return null;
  const basis = isNum(f.basis_days) && f.basis_days >= 1 ? daysOf(Math.round(f.basis_days)) : null;
  const out = { state: f.state, lead: "", more: "" };

  if (f.state === "learning") {
    out.lead = `Still learning: an outlook needs about 14 days of history, ${soFar(f.basis_days)}.`;
    return out;
  }
  const loses = isNum(f.per_year_pct) ? -f.per_year_pct : null;
  if (f.state === "steady" || (f.state === "ok" && loses !== null && loses < 0.05)) {
    out.lead = basis ? `Not wearing: its capacity has held steady for ${basis}.` : "Not wearing: its capacity is holding steady.";
    return out;
  }
  if (f.state !== "ok" || loses === null) return null;

  const limit = num(marks(st).battery_health, 1) + "%";
  const health = st.battery?.health_pct;
  const then = isNum(health) && health < marks(st).battery_health ? `It is already under ${limit}, where a new one is worth thinking about.`
    : isNum(f.months_to_limit) ? `At this rate it reaches ${limit} in ${spanWords(f.months_to_limit * 30.44)}.`
    : `At this rate it stays above ${limit} for more than ten years.`;
  out.lead = `It loses about ${num(loses, loses < 2 ? 1 : 0)}% of its capacity a year. ${then}`;
  out.more = basis ? `Worked out from ${basis} of readings.` : "";
  return out;
}

// ---------------------------------------------------------------- the record

const SLOTS = 30;                 // the strip always spans 30 days, so a mark means the same on every server
const SHORT_LIST = 3;             // gaps listed before "Show all"
const NOTE_ROOM = 10;             // empty slots needed before the strip says when the record began

let card, countEl, figEl, numEl, sayEl, saySr, sinceEl, strip, begin, axis, summary, outBox;
let tile, tileNum, tileUnit, tileSay, mini;
let listOpen = false;
let unbind = [];                  // undo the notes of the days that were replaced

// The days arrive one after another the first time the strip is seen, and never again. Until then
// they may wait unseen, but only where nobody can tell: below the fold, once someone has begun to
// scroll. A page that is never scrolled (a print, a picture of the whole page) shows them as they are.
const SEEN = 0.6;                 // this much of the strip in view counts as seen
let seen = false, armed = false, firstLook = true, inView = 0;
let io = null;

const capital = (text) => (text ? text[0].toUpperCase() + text.slice(1) : text);

// The record is kept in the server's days, so every time in it is said on the server's clock too.
// At home that is the clock on the wall; from another time zone it keeps a day and its hours together
// ("Monday: off from 9:10 PM"), where the browser's clock would put some of them on another day.

const wallCache = new Map();
/** The calendar day, hour and minute of a moment on the server's clock (the browser's when tz is null). */
function wall(ts, tz) {
  let f = wallCache.get(tz || "");
  if (!f) {
    const opts = { year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", hourCycle: "h23" };
    try { f = new Intl.DateTimeFormat("en-US", tz ? { ...opts, timeZone: tz } : opts); }
    catch { f = new Intl.DateTimeFormat("en-US", opts); }
    wallCache.set(tz || "", f);
  }
  const p = {};
  for (const { type, value } of f.formatToParts(new Date(ts * 1000))) p[type] = Number(value);
  return { day: Math.round(Date.UTC(p.year, p.month - 1, p.day) / 86400000), hour: p.hour % 24, minute: p.minute };
}

const clockIn = (ts, tz) => fmt({ hour: "numeric", minute: "2-digit" }, tz).format(new Date(ts * 1000));

/** A moment as people say it, in the words of when() in format.js: "today 2:10 PM", "Sat 3:00 AM", "2 Dec, 9:04 PM". */
function whenIn(ts, now, tz) {
  const a = wall(ts, tz), b = wall(now, tz);
  const dd = a.day - b.day, c = clockIn(ts, tz), date = new Date(ts * 1000);
  if (dd === 0) return (a.hour < 5 && b.hour >= 5 ? "last night " : "today ") + c;
  if (dd === -1) return "yesterday " + c;
  if (dd > -7 && dd < 0) return fmt({ weekday: "short" }, tz).format(date) + " " + c;
  return fmt({ day: "numeric", month: "short" }, tz).format(date) + ", " + c;
}

/** Whether the server's clock and this browser's show a different time right now. */
function otherClock(tz, now) {
  if (!tz) return false;
  const a = wall(now, tz), b = wall(now, null);
  return a.day !== b.day || a.hour !== b.hour || a.minute !== b.minute;
}

/** A day of the record as a date. The day is the server's, so it is said in the server's time zone. */
function dayDate(d, opts, tz) {
  // noon of that day: the same date in any time zone within half a day of the server's
  return fmt(opts, tz).format(new Date((d.day + DAY / 2) * 1000));
}

function readDays(up, now) {
  const all = (Array.isArray(up?.days) ? up.days : []).filter((d) => d && isNum(d.day)).sort((a, b) => a.day - b.day);
  if (!all.length) return [];
  const last = all[all.length - 1];
  const out = [];
  for (const d of all) {
    const back = Math.round((last.day - d.day) / DAY);
    if (back >= SLOTS) continue;
    // a day that is still running can only have lost what has passed of it
    const length = d === last && now > d.day && now < d.day + DAY ? Math.max(60, now - d.day) : DAY;
    const down = isNum(d.down_s) ? Math.min(Math.max(0, d.down_s), length) : 0;
    const blind = isNum(d.blind_s) ? Math.min(Math.max(0, d.blind_s), length - down) : 0;
    out.push({ day: d.day, slot: SLOTS - back, down, blind, length, running: length < DAY, allOff: down >= length - 60 });
  }
  return out;
}

/** What happened on one day, in a few words. */
function dayWords(d) {
  if (d.allOff) return d.running ? "Off all day so far" : "Off all day";
  if (d.down >= 1) return `Off for ${duration(d.down)}`;
  if (d.blind >= 1) return `Nadi was not watching for ${duration(d.blind)}`;
  return d.running ? "Awake all day so far" : "Awake all day";
}

function dayName(d, i, days, tz) {
  const fromEnd = days.length - 1 - i;
  if (fromEnd === 0 && d.running) return "Today";
  if (fromEnd === 1 && days[days.length - 1].running) return "Yesterday";
  return dayDate(d, { weekday: "long", day: "numeric", month: "long" }, tz);
}

/** "Sat 3:10 AM to 4:45 AM", or with both days when the gap ran past midnight. */
function gapWhen(o, now, tz) {
  const from = whenIn(o.start, now, tz);
  if (!isNum(o.end)) return from;
  return `${from} to ${wall(o.end, tz).day === wall(o.start, tz).day ? clockIn(o.end, tz) : whenIn(o.end, now, tz)}`;
}

/** The note a day opens: its date, what happened, and when. */
function dayNote(d, name, outages, now, tz) {
  const mine = outages.filter((o) => o.kind === "off" && o.start < d.day + d.length && (isNum(o.end) ? o.end : now) > d.day);
  let detail = null;
  if (d.down >= 1) {
    const whole = mine.length === 1 && mine[0].start >= d.day && isNum(mine[0].end) && mine[0].end <= d.day + DAY;
    if (whole) detail = `From ${clockIn(mine[0].start, tz)} to ${clockIn(mine[0].end, tz)}.`;
    else if (mine.length === 1) detail = `Part of an outage that ran past midnight: ${gapWhen(mine[0], now, tz)}.`;
    else if (mine.length > 1) detail = `In ${mine.length} outages.`;
    if (d.blind >= 1) detail = [detail, `Nadi was also not watching for ${duration(d.blind)}.`].filter(Boolean).join(" ");
  } else if (d.blind >= 1) {
    detail = "The server itself kept running. Nadi was being restarted, so this does not count as an outage.";
  }
  return {
    level: d.down >= 1 ? "watch" : d.blind >= 1 ? "info" : "ok",
    kicker: name, title: dayWords(d), detail,
    since: null, next: null, selfHeals: null, issueKey: null, thread: null, more: null,
  };
}

function buildStrip(days, outages, tz, now) {
  // The new days are made before the old ones are let go: a note that is open on a day finds the
  // same day among the new ones (by its key) and stays open.
  const old = { unbind, days: Array.from(strip.querySelectorAll(".rec-day")) };
  unbind = [];

  days.forEach((d, i) => {
    const name = dayName(d, i, days, tz);
    // how much of the day was lost, as a share of the mark; anything lost shows at least a sliver
    const off = d.down >= 1 ? Math.max(10, (d.down / DAY) * 100) : 0;
    const blind = d.blind >= 1 ? Math.max(8, (d.blind / DAY) * 100) : 0;
    const mark = h("i", { class: "rec-mark" },
      off ? h("i", { class: "rec-off", style: { height: Math.min(100, off).toFixed(1) + "%" } }) : null,
      blind ? h("i", { class: "rec-blind", style: { bottom: Math.min(100, off).toFixed(1) + "%", height: Math.min(100 - Math.min(100, off), blind).toFixed(1) + "%" } }) : null);
    const btn = h("button", {
      type: "button", class: "rec-day", tabindex: i === days.length - 1 ? "0" : "-1",
      "aria-label": `${name}: ${dayWords(d)}${d.down >= 1 && d.blind >= 1 ? `, and Nadi was not watching for ${duration(d.blind)}` : ""}.`,
      dataset: { state: d.down >= 1 ? "off" : d.blind >= 1 ? "blind" : "awake", noteKey: "day:" + d.day },
      style: { gridColumn: String(d.slot) },
    }, mark);
    btn.style.setProperty("--i", String(i));          // its turn when the days arrive
    unbind.push(bindNote(btn, () => dayNote(d, name, outages, now, tz)));
    strip.append(btn);
  });
  for (const off of old.unbind) off();
  for (const el of old.days) el.remove();

  // the empty left part of a young record says when it began, the way a young chart does
  const first = days[0];
  const room = first.slot - 1;
  begin.hidden = room < NOTE_ROOM;
  if (!begin.hidden) {
    begin.style.gridColumn = `1 / ${first.slot}`;
    setText(begin.firstChild, `The record began ${dayDate(first, { day: "numeric", month: "long" }, tz)}.`);
  }

  // under the strip: the first day at its place, and today at the right end
  clear(axis);
  const last = days[days.length - 1];
  if (room < NOTE_ROOM && days.length > 6) {
    axis.append(h("span", { class: "rec-axis-from", style: { gridColumn: `${first.slot} / span 8` }, text: dayDate(first, { day: "numeric", month: "short" }, tz) }));
  }
  axis.append(h("span", { class: "rec-axis-to", text: last.running ? "Today" : dayDate(last, { day: "numeric", month: "short" }, tz) }));

  // the same reading for a screen reader, without thirty stops
  const lost = days.map((d, i) => ({ d, i })).filter(({ d }) => d.down >= 1 || d.blind >= 1);
  const whole = days.length - lost.length;
  const said = lost.map(({ d, i }) => {
    const bits = [d.down >= 1 ? (d.allOff ? "off all day" : `off for ${duration(d.down)}`) : null, d.blind >= 1 ? `Nadi not watching for ${duration(d.blind)}` : null];
    return `${dayName(d, i, days, tz)}: ${bits.filter(Boolean).join(", ")}.`;
  });
  setText(summary, `${whole} of ${daysOf(days.length)} awake all day. ${said.join(" ")}`.trim());
}

function buildOutages(outages, now, tz) {
  clear(outBox);
  if (!outages.length) {
    outBox.append(h("p", { class: "rec-none", text: "No gaps on record. It has not missed a beat." }));
    return;
  }
  const shown = listOpen ? outages : outages.slice(0, SHORT_LIST);
  const list = h("ul", { class: "rec-list" });
  for (const o of shown) {
    const off = o.kind !== "blind";
    const long = isNum(o.end) ? duration(o.end - o.start) : null;
    list.append(h("li", { class: "rec-out", dataset: { kind: off ? "off" : "blind" } },
      h("span", { class: "rec-out-dot" }, icon(off ? "power" : "nadi")),
      h("p", { class: "rec-out-title", text: off ? "The server was off" : "Nadi was not watching" }),
      long ? h("p", { class: "rec-out-long", text: long }) : null,
      h("p", { class: "rec-out-when", text: capital(gapWhen(o, now, tz)) + (off ? "" : ". The server kept running.") })));
  }
  // "gaps", because the list holds both kinds: the server off, and Nadi itself not watching
  outBox.append(h("h3", { class: "kicker rec-h", text: outages.length > 1 ? "Latest gaps" : "The one gap" }), list);
  if (outages.length > SHORT_LIST) {
    outBox.append(h("button", {
      type: "button", class: "text-btn rec-more", "aria-expanded": String(listOpen),
      text: listOpen ? "Show fewer gaps" : `Show all ${outages.length} gaps`,
      onclick: () => { listOpen = !listOpen; renderOutlook(state); },
    }));
  }
  // read from another time zone, the hours above would not match the phone's clock: say whose they are
  if (otherClock(tz, now)) outBox.append(h("p", { class: "rec-zone", text: `Times here are on the server's clock (${tz.replace(/_/g, " ")}).` }));
}

/** The strip has been seen: its days arrive (when they were waiting for this), once. */
function arrive(animate) {
  if (seen) return;
  seen = true;
  io?.disconnect();
  io = null;
  strip.classList.remove("is-waiting");
  if (!animate || reducedMotion()) return;
  strip.classList.add("is-arriving");
  const done = () => strip.classList.remove("is-arriving");
  const all = strip.querySelectorAll(".rec-mark");
  all[all.length - 1]?.addEventListener("animationend", done, { once: true });
  setTimeout(done, 2400);          // in case the last mark never tells us
}

/** Someone began to scroll: if the strip is still out of sight, its days step back and wait. */
function arm() {
  if (seen || inView > 0) return;
  armed = true;
  strip.classList.add("is-waiting");
}

/** Start watching for the first sight of the strip. Called once, when it first has days to show. */
function watch() {
  if (seen || io) return;
  if (typeof IntersectionObserver !== "function" || reducedMotion()) { seen = true; return; }
  strip.classList.add("is-waiting");                       // for the frame or two until we know where it is
  io = new IntersectionObserver((entries) => {
    inView = entries[entries.length - 1].intersectionRatio;
    if (firstLook) {
      firstLook = false;
      if (inView >= SEEN) arrive(true);                    // on screen as the page opens: this is the first sight
      else if (inView > 0) arrive(false);                  // half on screen already: there, as it is
      else {
        strip.classList.remove("is-waiting");
        window.addEventListener("scroll", arm, { passive: true, once: true });
      }
    } else if (inView >= SEEN) arrive(armed);
  }, { threshold: [0, SEEN] });
  io.observe(strip);
  window.addEventListener("beforeprint", () => arrive(false));
}

/** Left and right walk the days; the strip is one stop for the Tab key. */
function onStripKey(e) {
  const days = Array.from(strip.querySelectorAll(".rec-day"));
  const at = days.indexOf(document.activeElement);
  if (at < 0) return;
  const to = e.key === "ArrowLeft" ? at - 1 : e.key === "ArrowRight" ? at + 1 : e.key === "Home" ? 0 : e.key === "End" ? days.length - 1 : -1;
  if (to < 0 || to >= days.length) return;
  e.preventDefault();
  for (const d of days) d.tabIndex = -1;
  days[to].tabIndex = 0;
  days[to].focus();
}

/** Once, at start. */
export function initOutlook() {
  tile = $("#record-tile");
  if (!tile) return;
  tileNum = $("#record-num");
  tileUnit = $("#record-unit");
  tileSay = $("#record-say");
  mini = $("#record-mini");
  tile.append(h("span", { class: "tile-go", "aria-hidden": "true" }, icon("chevron")));

  buildRecord();
}

/**
 * The record itself: built once and kept. The tile's detail view shows it (mountRecord), and it goes
 * on following the readings while nobody looks. Asked for early (a page that opens on #/uptime), it
 * is built then.
 */
function buildRecord() {
  if (card) return;
  card = h("div", { class: "record" });
  countEl = h("p", { class: "rec-count" });
  numEl = h("span", { class: "rec-num" });
  figEl = h("p", { class: "rec-fig" }, numEl, h("span", { class: "rec-unit", text: "%" }));
  // the figure and the words beside it are one sentence; a screen reader gets it as one
  figEl.setAttribute("aria-hidden", "true");
  sayEl = h("p", { class: "rec-say", "aria-hidden": "true" });
  saySr = h("p", { class: "sr-only" });
  sinceEl = h("p", { class: "rec-since" });
  const top = h("div", { class: "rec-top" }, figEl, sayEl, saySr, sinceEl, countEl);

  begin = h("p", { class: "rec-begin", hidden: true }, h("span"));
  strip = h("div", {
    class: "rec-strip", role: "group",
    "aria-label": "The last 30 days, one mark a day, today at the right. Use the left and right arrow keys to walk the days.",
  }, begin);
  strip.addEventListener("keydown", onStripKey);
  axis = h("div", { class: "rec-axis", "aria-hidden": "true" });
  summary = h("p", { class: "sr-only" });
  outBox = h("div", { class: "rec-outages" });
  card.append(top, h("div", { class: "rec-days" }, strip, axis, summary), outBox);
}

/** The record, for the detail view of the Uptime tile. Returns how to take it out again. */
export function mountRecord(root) {
  buildRecord();
  root.append(card);
  return () => card.remove();
}

/** The tile's small picture of the strip: the same thirty places, without the notes. */
function buildMini(days) {
  clear(mini);
  for (const d of days) {
    const off = d.down >= 1 ? Math.max(14, (d.down / DAY) * 100) : 0;
    mini.append(h("i", { class: "rec-mini-day", style: { gridColumn: String(d.slot) } },
      off ? h("i", { class: "rec-off", style: { height: Math.min(100, off).toFixed(1) + "%" } }) : null));
  }
}

/** On every full snapshot. */
export function renderOutlook(st) {
  if (!tile || !card) return;
  const up = st?.uptime;
  if (st?.rewound === true && !up) {
    // a moment of the past keeps no record: the tile says so where it stands; the record behind it stays as it was
    // in words, never "··", which reads as a reading still on its way
    tile.hidden = false;
    tile.classList.add("is-unkept");
    setText(tileNum, "Not kept");
    setText(tileUnit, "");
    setText(tileSay, "Rewind does not keep it.");
    tile.setAttribute("aria-label", "Uptime: not kept for a past minute. Open the record.");
    return;
  }
  tile.classList.remove("is-unkept");
  const now = isNum(st?.ts) ? st.ts : Date.now() / 1000;
  const days = readDays(up, now);
  tile.hidden = !days.length;                // no record yet: the tile is not there at all
  if (!days.length) return;

  const tz = typeof st.host?.tz === "string" && st.host.tz ? st.host.tz : null;
  const outages = (Array.isArray(up.outages) ? up.outages : [])
    .filter((o) => o && isNum(o.start)).sort((a, b) => b.start - a.start);
  const full = days.length >= SLOTS;

  // ---- the sentence that carries the meaning
  const share = isNum(up.pct_30d) ? Math.min(100, Math.max(0, up.pct_30d)) : null;
  figEl.hidden = share === null;
  setText(numEl, share === null ? "" : num(share, 2));
  const over = full ? "the last 30 days" : days.length === 1 ? "the first day on record" : `the ${daysOf(days.length)} on record`;
  setText(sayEl, share === null ? "The record has just begun." : `Awake over ${over}.`);
  setText(saySr, share === null ? "The record has just begun." : `Awake ${num(share, 2)} percent of ${over}.`);
  const room = days[0].slot - 1;
  const since = isNum(up.since_ts) ? fmt({ day: "numeric", month: "long" }, tz).format(new Date(up.since_ts * 1000)) : null;
  // a young record says when it began inside the strip; an older one says it here
  setText(sinceEl, since && room < NOTE_ROOM ? `On record since ${since}.` : "");
  sinceEl.hidden = !(since && room < NOTE_ROOM);

  // ---- the count beside the heading: outages inside the days shown
  const inStrip = outages.filter((o) => o.kind !== "blind" && (isNum(o.end) ? o.end : now) > days[0].day).length;
  const count = inStrip === 0 ? "No outages" : inStrip === 1 ? "1 outage" : `${inStrip} outages`;
  setText(countEl, count + ".");

  // ---- the tile: the same figure and sentence, and the strip in small
  setText(tileNum, share === null ? "··" : num(share, share >= 100 ? 0 : 2));
  setText(tileUnit, share === null ? "" : "%");
  const said = share === null ? "The record has just begun." : `Awake over ${over}.`;
  setText(tileSay, `${said} ${count}.`);
  tile.setAttribute("aria-label", `Uptime: ${share === null ? "the record has just begun" : `awake ${num(share, 2)} percent of ${over}`}. ${count}. Open the record.`);
  if (changed(mini, up.days)) buildMini(days);

  // ---- the strip and the list, each rebuilt only when its own data changed
  // (the signature is the server's own data: a day that is still running must not rebuild the strip
  // on every reading, or a note open on a day would lose its day)
  if (changed(strip, [up.days, outages, tz])) buildStrip(days, outages, tz, now);
  if (changed(outBox, [outages, listOpen, tz, wall(now, tz).day, otherClock(tz, now)])) buildOutages(outages, now, tz);
  watch();
}
