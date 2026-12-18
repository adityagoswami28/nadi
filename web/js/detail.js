// Nadi: the detail view of each vital. A bottom sheet on phones, a side panel on wide screens.
// Deep links: #/cpu, #/memory, #/storage, #/battery, #/temperature, #/network, #/uptime. Back closes it.

import { $, $$, h, clear, setText, setStyle, changed, reducedMotion } from "./dom.js";
import {
  isNum, num, pct, temp, bytes, bytesOf, bytesPart, bytesParts, rate, rateParts, duration, ago, when, dateShort, clockSpeed, clamp, BLANK,
} from "./format.js";
import { icon, levelIcon, LEVEL_WORD } from "./icons.js";
import { createChart, createMeter, UNITS } from "./charts.js";
import { state, live, past, liveState, fetchHistory, mainDisk } from "./store.js";
import {
  VITALS, VITAL_NAME, readVitals, marks, swapLevel, diskLevel, healthLevel, batteryLevel, tempLevel, effortWord, batteryWords,
} from "./vitals.js";
import { diskOutlook, batteryOutlook, mountRecord } from "./outlook.js";
import { procList } from "./sections.js";
import { heatColor, coverLotus } from "./lotus.js";
import { rewindOn, rewindTo, atWords } from "./rewind.js";

/** What a reading a moment of the past did not keep says (Rewind): never "no battery" or "a cable". */
const NOT_KEPT = "Not kept";
const none = () => (past.on ? NOT_KEPT : "No reading");

const RANGES = [["live", "Live"], ["1h", "1h"], ["24h", "24h"], ["7d", "7d"], ["30d", "30d"]];
const REFRESH_MS = { "1h": 20000, "24h": 120000, "7d": 600000, "30d": 600000 };
const STEP_WORDS = { 2: "A reading every 2 seconds.", 10: "Each point averages 10 seconds.", 300: "Each point averages 5 minutes.", 1800: "Each point averages 30 minutes.", 7200: "Each point averages 2 hours." };

let dialog, body, titleEl, iconEl;
let current = null;            // { name, update(st, isSnapshot), destroy() }
let cameFromApp = false;
let lastFocus = null;
let userRange = null;          // the range the user picked, remembered while the page is open; null = each chart chooses
const AUTO_RANGES = ["24h", "1h", "live"];   // a chart with almost no history opens on a shorter range that has a line to show
const RANGE_S = { "1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400 };

/** Rewound and nobody picked a range: open on the shortest range that holds the minute shown. */
function pastRange() {
  if (!past.on || !isNum(past.at)) return null;
  const ago = (isNum(liveState().ts) ? liveState().ts : Date.now() / 1000) - past.at;
  return Object.keys(RANGE_S).find((r) => ago < RANGE_S[r] * 0.95) || "30d";
}
const SLOW_RANGES = ["30d", "7d", "24h", "1h", "live"];   // the same for a reading that moves over weeks, like a disk filling
const MIN_COVER = 0.12;        // "almost no history": fewer than this share of the range's points have a reading
const AHEAD_SHARE = 1 / 3;     // an outlook looks a third of the range ahead, so the readings keep three quarters of the width
let closeTimer = 0;
let openedAt = 0;              // when the sheet began to slide in: what draws itself waits until it has arrived
const SHEET_MS = 360;

// ---------------------------------------------------------------- small builders

const nowS = () => Date.now() / 1000;

function block(title, ...children) {
  return h("section", { class: "d-block" }, title ? h("h3", { class: "d-h", text: title }) : null, ...children);
}

function plainWords(...paras) {
  return h("aside", { class: "plain" },
    h("h3", { class: "plain-h" }, icon("leaf"), h("span", { text: "In plain words" })),
    paras.map((p) => (typeof p === "string" ? h("p", { text: p }) : p)));
}

/** A paragraph of plain words that depends on the readings: say(text) sets it, say("") hides it. */
function livePara(text = "") {
  const el = h("p", { text });
  el.hidden = !text;
  el.say = (t) => { setText(el, t || ""); el.hidden = !t; };
  return el;
}

/** One labelled reading: fact("Cycles").set("72", "full charges so far"). */
function fact(label) {
  const val = h("dd", { class: "fact-val", text: BLANK });
  const hint = h("p", { class: "fact-hint" });
  const el = h("div", { class: "fact" }, h("dt", { class: "fact-label", text: label }), val, hint);
  return {
    el,
    set(v, hintText) {
      setText(val, v === null || v === undefined || v === "" ? none() : v);
      val.classList.toggle("is-none", v === null || v === undefined || v === "");
      setText(hint, hintText || "");
      hint.hidden = !hintText;
    },
  };
}

const facts = (...items) => h("dl", { class: "facts" }, items.map((f) => f.el));
const facts3 = (...items) => h("dl", { class: "facts facts-3" }, items.map((f) => f.el));

/** A named meter row: name, bar, figure. The bar drops under the name on narrow screens. */
function meterRow(name, nameExtra) {
  const meter = createMeter();
  const val = h("span", { class: "mrow-val", text: BLANK });
  const sub = h("span", { class: "mrow-sub" });
  const el = h("div", { class: "mrow" },
    h("span", { class: "mrow-name" }, h("span", { text: name }), nameExtra || null),
    val, meter.el, sub);
  return {
    el,
    set(p, level, valueText, subText) {
      meter.set(p, level);
      setText(val, valueText || none());
      setText(sub, subText || "");
      el.dataset.level = level || "ok";
    },
  };
}

function heroFigure() {
  const value = h("span", { class: "hero-num", text: BLANK });
  const unit = h("span", { class: "hero-unit" });
  const sub = h("p", { class: "hero-sub" });
  const el = h("div", { class: "d-hero" }, h("p", { class: "hero-fig" }, value, unit), sub);
  return { el, value, unit, sub, set(v, u, s) { setText(value, v ?? BLANK); setText(unit, v == null ? "" : u); setText(sub, s || ""); } };
}

/**
 * The outlook: where a reading is heading, in a sentence, and what that rests on. Quiet while the
 * day is far off; it takes the level's colour, icon and word when the day is near.
 */
function outlookPanel() {
  const mark = h("span", { class: "outlook-icon" });
  const word = h("span", { class: "kicker outlook-word" });
  const lead = h("p", { class: "outlook-lead" });
  const more = h("p", { class: "outlook-more" });
  const el = h("div", { class: "outlook", hidden: true }, h("p", { class: "outlook-head" }, mark, word), lead, more);
  return {
    el,
    /** o: what diskOutlook() or batteryOutlook() gave, or null for "nothing to say". */
    set(o) {
      // a moment of the past keeps no outlook: say so, never leave a hole
      if (!o && past.on) o = { lead: "The outlook is not kept for a past minute. It is worked out from the readings of now.", near: false };
      el.hidden = !o || !o.lead;
      if (el.hidden) return;
      const level = o.near && o.level ? o.level : "ok";
      if (changed(mark, level)) {
        el.dataset.level = level;
        mark.replaceChildren(level === "ok" ? icon("chart") : levelIcon(level));
        setText(word, level === "ok" ? "The outlook" : `${LEVEL_WORD[level]} · the outlook`);
      }
      setText(lead, o.lead);
      setText(more, o.more || "");
      more.hidden = !o.more;
    },
  };
}

function seg(label, options, selected, onPick, cls = "") {
  const el = h("div", { class: ("seg " + cls).trim(), role: "group", "aria-label": label });
  const btns = options.map(([value, text]) => {
    const b = h("button", { type: "button", class: "seg-btn", "aria-pressed": String(value === selected), text });
    b.dataset.value = value;
    b.addEventListener("click", () => {
      for (const o of btns) o.setAttribute("aria-pressed", String(o === b));
      onPick(value);
    });
    return b;
  });
  el.append(...btns);
  /** Mark an option as chosen without telling anyone (the chart picked it, not the user). */
  el.select = (value) => { for (const o of btns) o.setAttribute("aria-pressed", String(o.dataset.value === value)); };
  return el;
}

/** What to write in the empty left part of a chart whose readings start late in the window. */
function startNote(ts, step = 0) {
  if (!isNum(ts)) return "";
  // "Nadi started watching" only when the journal says so for this very moment; else stay neutral
  const born = (Array.isArray(state.events) ? state.events : [])
    .find((e) => e && e.kind === "nadi" && isNum(e.ts) && e.ts >= ts - 120 && e.ts <= ts + step + 120);
  return born
    ? `Nadi started watching ${when(born.ts)}. The line grows from here.`
    : `The readings start ${when(ts)}. The line grows from here.`;
}

// ---------------------------------------------------------------- the chart card

/**
 * views: [{ id, label, name, unit, series: [{ key, label, color, kind, area, also }], thresholds, showThresholds,
 *           ranges, outlook }]
 * One row of controls above the chart scopes everything in the card.
 * ranges: where this view opens while nobody has picked a range (default: the last day first).
 * outlook(): { key, perDay, lo, hi, label, endLabel, say } to continue a line in dashes on the 30 day
 * range, or null.
 */
function chartCard(views) {
  let view = views[0];
  const autoRanges = () => view.ranges || AUTO_RANGES;
  const rewound = userRange === null ? pastRange() : null;
  let range = userRange || rewound || autoRanges()[0];
  let tableOn = false;
  let legendOn = false;          // the plot has more than one kind of line to tell apart
  let abort = null;
  let timer = 0;
  let lastHist = null;
  let dead = false;

  const host = h("div", { class: "chart-host" });
  const chart = createChart(host);
  const legend = h("ul", { class: "chart-legend", hidden: true });
  const caption = h("p", { class: "chart-caption" });
  const title = h("h3", { class: "chart-title", text: view.name });
  const tableBtn = h("button", { type: "button", class: "chip-btn", "aria-pressed": "false" }, icon("table"), h("span", { text: "Table" }));
  tableBtn.addEventListener("click", () => {
    tableOn = !tableOn;
    tableBtn.setAttribute("aria-pressed", String(tableOn));
    chart.showTable(tableOn);
    legend.hidden = tableOn || !legendOn;      // a key to the lines belongs to the drawing, not to the table
  });

  const rangeSeg = seg("Time range", RANGES, range, (r) => { range = r; userRange = r; load(); }, "seg-range");
  const controls = h("div", { class: "chart-controls" },
    views.length > 1
      ? seg("What to plot", views.map((v) => [v.id, v.label]), view.id, (id) => {
        view = views.find((v) => v.id === id);
        title.textContent = view.name;
        // nobody picked a range yet: each view opens on the one that suits it
        if (userRange === null && range !== autoRanges()[0]) { range = autoRanges()[0]; rangeSeg.select(range); lastHist = null; load(true); return; }
        apply(lastHist, false);
        load();
      }, "seg-views")
      : null,
    h("div", { class: "chart-controls-row" },
      rangeSeg,
      tableBtn));

  const el = h("figure", { class: "chart-card" }, controls, h("div", { class: "chart-headline" }, title, legend), host, h("figcaption", null, caption));

  // what the chart draws besides the history: it changes with a snapshot, not with the history
  const extras = () => [typeof view.outlook === "function" ? view.outlook() : null, typeof view.thresholds === "function" ? view.thresholds() : null,
    past.on ? past.at : null, rewindOn(),
    ...view.series.map((def) => (def.also ? def.also(100) : null))];

  function apply(hist, loading) {
    if (dead) return;
    changed(host, extras());
    const t = Array.isArray(hist?.t) ? hist.t : [];
    const series = view.series.map((def) => {
      const raw = hist?.series?.[def.key];
      const values = Array.isArray(raw) ? raw.slice(0, t.length) : [];
      while (values.length < t.length) values.push(null);
      return { ...def, values };
    });
    // the outlook belongs to the long view only: over a day or an hour its slope is too small to see
    const shownRange = hist?.range || range;
    let outlook = shownRange === "30d" && !loading && typeof view.outlook === "function" ? view.outlook() : null;
    if (outlook) {
      const span = t.length > 1 ? t[t.length - 1] - t[0] : 0;
      outlook = { ...outlook, ahead: span * AHEAD_SHARE, wait: Math.max(0, openedAt + SHEET_MS - performance.now()) };
      if (!(span > 0)) outlook = null;
    }
    // Rewind: a line at the minute the page shows, and a tap on a point shows the page at that minute
    const mark = past.on && isNum(past.at) ? past.at + 30 : null;
    const pick = rewindOn() ? (ts) => rewindTo(ts) : null;
    chart.set({
      t, step: hist?.step_s, range: shownRange, series, unit: view.unit,
      thresholds: typeof view.thresholds === "function" ? view.thresholds() : view.thresholds || [],
      showThresholds: view.showThresholds, name: view.name, loading, startNote, outlook, mark, pick,
    });
    const shown = series.filter((se) => se.values.some(isNum));
    const lookFor = outlook ? shown.find((se) => se.key === outlook.key) : null;
    clear(legend);
    legendOn = shown.length + (lookFor ? 1 : 0) >= 2;
    legend.hidden = tableOn || !legendOn;
    for (const se of shown) {
      legend.append(h("li", null, h("i", { class: "legend-key c-" + se.color + (se.kind === "peak" ? " is-peak" : "") }), h("span", { text: se.label })));
    }
    if (lookFor) legend.append(h("li", null, h("i", { class: "legend-key is-dashed c-" + lookFor.color }), h("span", { text: outlook.label || "Outlook" })));
    // a gap is a hole between two readings; an empty start is explained in the plot itself
    let hasGap = false;
    if (shown.length) {
      const vals = shown[0].values;
      const a = vals.findIndex(isNum);
      let b = vals.length - 1;
      while (b > a && !isNum(vals[b])) b--;
      for (let i = a + 1; i < b; i++) if (!isNum(vals[i])) { hasGap = true; break; }
    }
    const words = [shown.length ? STEP_WORDS[hist?.step_s] || "" : ""];
    if (shown.some((se) => se.kind === "peak") && hist?.step_s > 2) words.push("Peak is the highest moment inside each point.");
    if (hasGap) words.push("Gaps are times with no readings.");
    if (shown.length && mark !== null && isNum(t[0]) && mark >= t[0]) words.push(`The upright line is ${atWords(past.at)}, the minute the page shows.`);
    if (shown.length && pick) words.push("Tap a point to see the whole page at that minute.");
    // a part this machine does not have (an SSD sensor, a fan) will never draw a line: say so
    const absent = !shown.length && !loading && typeof view.absent === "function" ? view.absent() : "";
    caption.textContent = absent || words.join(" ").trim();
  }

  /** How much of this range has a reading for what is plotted now (0 to 1). */
  function cover(hist) {
    const t = Array.isArray(hist?.t) ? hist.t : [];
    if (!t.length) return 0;
    const lists = view.series.map((def) => hist.series?.[def.key]).filter(Array.isArray);
    let have = 0;
    for (let i = 0; i < t.length; i++) if (lists.some((l) => isNum(l[i]))) have++;
    return have / t.length;
  }

  // auto: nobody picked a range yet, so step down (24h, 1h, Live) until there is a line worth showing
  async function load(auto = false) {
    clearTimeout(timer);
    abort?.abort();
    if (dead) return;
    if (range === "live") {
      lastHist = { range: "live", step_s: 2, t: live.t, series: live.series };
      apply(lastHist, false);
      return;
    }
    abort = new AbortController();
    const wanted = range;
    if (lastHist && lastHist.range !== wanted) chart.setLoading(true);       // keep the old frame, dimmed
    else if (!lastHist) apply({ range: wanted, t: [], series: {} }, true);
    try {
      const hist = await fetchHistory(wanted, { signal: abort.signal });
      if (dead || wanted !== range) return;
      const at = autoRanges().indexOf(wanted);
      const shorter = at >= 0 ? autoRanges()[at + 1] : null;
      if (auto && userRange === null && shorter && cover(hist) < MIN_COVER) {
        range = shorter;
        rangeSeg.select(shorter);
        return load(true);
      }
      lastHist = { ...hist, range: wanted };
      apply(lastHist, false);
    } catch (err) {
      if (err?.name === "AbortError" || dead) return;
      if (lastHist && lastHist.range === wanted) chart.setLoading(false);
      else { apply({ range: wanted, t: [], series: {} }, false); caption.textContent = "Could not read the history just now. It will try again."; }
    }
    timer = setTimeout(load, REFRESH_MS[wanted] || 120000);
  }

  load(userRange === null && !rewound);

  return {
    el,
    onTick() { if (range === "live" && !dead) { lastHist = { range: "live", step_s: 2, t: live.t, series: live.series }; apply(lastHist, false); } },
    /** A new snapshot may bring a new forecast or new marks: draw again only when it did. */
    sync() { if (!dead && lastHist && changed(host, extras())) apply(lastHist, false); },
    destroy() { dead = true; clearTimeout(timer); abort?.abort(); chart.destroy(); },
  };
}

// ---------------------------------------------------------------- CPU

function buildCpu(root) {
  const hero = heroFigure();
  const card = chartCard([
    {
      id: "busy", label: "Busy", name: "How busy the CPU was", unit: UNITS.pct,
      series: [{ key: "cpu_pct", label: "Average", color: "s1", area: true }, { key: "cpu_pct_max", label: "Peak", color: "s1", kind: "peak" }],
    },
    {
      id: "load", label: "Load", name: "Tasks waiting for a turn (load)", unit: UNITS.load,
      series: [{ key: "load1", label: "Load, 1 min", color: "s1", area: true }],
      thresholds: () => (isNum(state.cpu?.threads) ? [{ v: state.cpu.threads, label: `watch above ${state.cpu.threads}` }] : []),
    },
  ]);

  const threadsBox = h("div", { class: "threads" });
  const l1 = fact("Last minute"), l5 = fact("Last 5 min"), l15 = fact("Last 15 min");
  const loadNote = h("p", { class: "d-note" });
  const clockFact = fact("Clock speed now");
  const procsBox = h("div", { class: "d-procs" });
  const threadsPara = livePara("Short jumps are normal: every scheduled job makes one.");
  let rows = new Map();

  root.append(hero.el, card.el,
    block("Each thread", threadsBox),
    block("Load", facts3(l1, l5, l15), loadNote),
    block("Speed", facts(clockFact)),
    block("Busiest programs", procsBox),
    plainWords(
      "The CPU is the server's brain. The percent is how much of its thinking time was used in the last couple of seconds.",
      threadsPara,
      "A quiet server sits at a few percent most of the time. Hours near 100% would mean a program is stuck, or has a great deal of work to do."));

  function buildThreads(threads) {
    clear(threadsBox);
    rows = new Map();
    const groups = [
      ["Performance threads", "Built for speed", threads.filter((t) => t.kind === "P")],
      ["Efficiency threads", "Built to sip power", threads.filter((t) => t.kind === "E")],
      ["Threads", "", threads.filter((t) => t.kind !== "P" && t.kind !== "E")],
    ];
    for (const [name, hint, list] of groups) {
      if (!list.length) continue;
      const grid = h("div", { class: "thread-grid" });
      for (const t of list) {
        const meter = createMeter("meter-thread");
        const val = h("span", { class: "thread-val", text: BLANK });
        grid.append(h("div", { class: "thread" }, h("span", { class: "thread-id", text: String(t.id) }), meter.el, val));
        rows.set(t.id, { meter, val });
      }
      threadsBox.append(h("div", { class: "thread-group" },
        h("p", { class: "thread-group-h" }, h("b", { text: `${name} (${list.length})` }), hint ? h("span", { text: hint }) : null), grid));
    }
    if (!threads.length) threadsBox.append(h("p", { class: "row-empty", text: "No per-thread readings." }));
  }

  return {
    update(st, isSnapshot) {
      const cpu = st.cpu || {};
      hero.set(num(cpu.pct), "%", [effortWord(cpu.pct), isNum(cpu.threads) ? `${cpu.threads} threads` + (isNum(cpu.cores) ? ` on ${cpu.cores} cores` : "") : null].filter(Boolean).join(" · "));

      const threads = (Array.isArray(cpu.per_thread) ? cpu.per_thread : []).filter((t) => t && isNum(t.id)).sort((a, b) => a.id - b.id);
      if (changed(threadsBox, threads.map((t) => [t.id, t.kind]))) buildThreads(threads);
      for (const t of threads) {
        const r = rows.get(t.id);
        if (!r) continue;
        r.meter.set(t.pct, "ok");
        setText(r.val, pct(t.pct) || "··");
      }

      const mixed = threads.some((t) => t.kind === "P") && threads.some((t) => t.kind === "E");
      threadsPara.say((mixed
        ? "It has fast performance threads for heavy work and thrifty efficiency threads for background chores. "
        : isNum(cpu.threads) && cpu.threads > 1 ? `It has ${cpu.threads} threads, so it can work on ${cpu.threads} things at the same moment. ` : "")
        + "Short jumps are normal: every scheduled job makes one.");

      const [a, b, c] = Array.isArray(cpu.load) ? cpu.load : [];
      l1.set(num(a, 2, true)); l5.set(num(b, 2, true)); l15.set(num(c, 2, true));
      setText(loadNote, isNum(cpu.threads)
        ? `Load is how many tasks are running or waiting for a turn. Under ${cpu.threads} is comfortable here, because it has ${cpu.threads} threads to share the work.`
        : "Load is how many tasks are running or waiting for a turn.");
      clockFact.set(clockSpeed(cpu.mhz_avg), isNum(cpu.mhz_max) ? `The average of all threads. It idles low to stay cool and can sprint up to ${clockSpeed(cpu.mhz_max)}.` : "");

      const list = (Array.isArray(st.procs?.by_cpu) ? st.procs.by_cpu : []).filter(Boolean).slice(0, 5);
      if (changed(procsBox, list)) {
        clear(procsBox);
        if (list.length) procsBox.append(procList(list, "cpu", st.services), h("p", { class: "d-note", text: "100% is one whole thread, so a program using several can pass it." }));
        else procsBox.append(h("p", { class: "row-empty", text: "No list of programs right now." }));
      }
      void isSnapshot;
    },
    onTick: card.onTick,
    sync: card.sync,
    destroy: card.destroy,
  };
}

// ---------------------------------------------------------------- Memory

function buildMemory(root) {
  const hero = heroFigure();
  const card = chartCard([{
    id: "mem", label: "Memory", name: "Memory in use", unit: UNITS.pct,
    series: [{ key: "mem_pct", label: "Memory", color: "s1" }, { key: "swap_pct", label: "Swap", color: "s2" }],
    // the verdict watches what is still available; on a chart of what is in use that is the other end
    thresholds: () => { const [watch, warn] = marks().mem_available; return [{ v: 100 - watch, label: `watch ${pct(100 - watch, 1)}` }, { v: 100 - warn, label: `warn ${pct(100 - warn, 1)}` }]; },
  }]);

  const segUsed = h("i", { class: "split-seg c-s1" }), segCache = h("i", { class: "split-seg c-s2" }), segFree = h("i", { class: "split-seg c-free" });
  const split = h("div", { class: "split", role: "img" }, segUsed, segCache, segFree);
  const row = (cls, name, hint) => {
    const val = h("span", { class: "split-val", text: BLANK });
    const share = h("span", { class: "split-share" });
    const el = h("li", { class: "split-row" }, h("i", { class: "swatch " + cls }), h("span", { class: "split-name" }, h("b", { text: name }), h("span", { text: hint })), val, share);
    return { el, val, share };
  };
  const rUsed = row("c-s1", "In use", "Programs are holding this.");
  const rCache = row("c-s2", "Cache", "Borrowed for speed. Given back at once when needed.");
  const rFree = row("c-free", "Free", "Nobody is using this.");
  const avail = fact("Available");
  const swap = meterRow("Swap");
  const procsBox = h("div", { class: "d-procs" });
  const availPara = livePara();

  root.append(hero.el, card.el,
    block("Where it goes", split, h("ul", { class: "split-list" }, rUsed.el, rCache.el, rFree.el), facts(avail)),
    block("Swap", swap.el, h("p", { class: "d-note", text: "Swap is overflow space on the disk for when memory runs out. It is slow, so the less used the better." })),
    block("Biggest programs", procsBox),
    plainWords(
      "Memory is the desk the server works on. Linux fills spare desk space with cache (copies of files it read lately), because empty memory is wasted memory.",
      "It hands that cache back the moment a program asks. So \"free\" looks small, and that is fine. The number that matters is \"available\": cache plus free.",
      availPara));

  return {
    update(st) {
      const m = st.mem || {};
      hero.set(num(m.pct), "%", bytesOf(m.used, m.total) ? bytesOf(m.used, m.total) + " in use" : "No reading");
      const total = m.total, used = m.used;
      const free = isNum(m.free) ? m.free : null;
      const available = isNum(m.available) ? m.available : isNum(total) && isNum(used) ? total - used : null;
      const cache = isNum(available) && isNum(free) ? Math.max(0, available - free) : null;
      const ok = isNum(total) && total > 0;
      const share = (v) => (ok && isNum(v) ? clamp((v / total) * 100, 0, 100) : 0);
      const setSeg = (el, v) => { setStyle(el, "flexGrow", share(v).toFixed(1)); el.hidden = share(v) < 0.3; };
      setSeg(segUsed, used);
      if (cache === null) { setSeg(segCache, 0); setSeg(segFree, available); } else { setSeg(segCache, cache); setSeg(segFree, free); }
      split.setAttribute("aria-label", `Memory split: in use ${pct(share(used))}, cache ${pct(share(cache))}, free ${pct(share(cache === null ? available : free))}.`);
      setText(rUsed.val, bytes(used) || "No reading"); setText(rUsed.share, ok && isNum(used) ? pct(share(used)) : "");
      setText(rCache.val, bytes(cache) || "No reading"); setText(rCache.share, cache !== null && ok ? pct(share(cache)) : "");
      setText(rFree.val, bytes(free) || "No reading"); setText(rFree.share, free !== null && ok ? pct(share(free)) : "");
      avail.set(isNum(available) ? `${bytes(available)}${ok ? " · " + pct(share(available)) : ""}` : null, "Cache plus free: what a new program could get right now.");
      const nudge = pct(marks(st).mem_available[0], 1);
      availPara.say(ok && isNum(available) ? `Right now ${pct(share(available))} is available. Nadi nudges you when less than ${nudge} is.` : `Nadi nudges you when less than ${nudge} is available.`);
      const sl = swapLevel(m.swap_pct, marks(st));
      if (m.swap_total === 0) swap.set(0, "ok", "None", "This machine has no swap space set up.");
      else swap.set(m.swap_pct, sl, isNum(m.swap_pct) ? pct(m.swap_pct, 1) : null, bytesOf(m.swap_used, m.swap_total) ? bytesOf(m.swap_used, m.swap_total) + " used" : "");

      const list = (Array.isArray(st.procs?.by_mem) ? st.procs.by_mem : []).filter(Boolean).slice(0, 5);
      if (changed(procsBox, list)) {
        clear(procsBox);
        procsBox.append(list.length ? procList(list, "mem", st.services) : h("p", { class: "row-empty", text: "No list of programs right now." }));
      }
    },
    onTick: card.onTick,
    sync: card.sync,
    destroy: card.destroy,
  };
}

// ---------------------------------------------------------------- Storage

/**
 * How much the main disk holds when it is p percent full: "57 GB", or null when its size is not known.
 * The percentage is the one `df` gives: used / (used + free), where free is what an ordinary user can
 * still write. The space kept back for root is in neither, so p percent of `total` would say too much.
 * Counted from the reading at hand, so the same percentage gives the very size the hero and "Disks" show.
 * The history keeps only the percentage: a past size is worked out from the disk's size today.
 */
function mainDiskAt(p) {
  const d = [mainDisk(), mainDisk(liveState())].find((x) => x && isNum(x.used) && isNum(x.free) && x.used + x.free > 0);
  if (!d || !isNum(p)) return null;
  const room = d.used + d.free;
  const at = isNum(d.pct) ? d.pct : (d.used / room) * 100;
  return bytesPart(clamp(d.used + ((p - at) / 100) * room, 0, room), isNum(d.total) ? d.total : room);
}

function buildStorage(root) {
  const hero = heroFigure();
  const card = chartCard([
    {
      id: "space", label: "Space", name: "How full the main disk is", unit: UNITS.pct,
      series: [{ key: "disk_pct", label: "Main disk", color: "s1", also: mainDiskAt }],
      thresholds: () => { const [watch, warn, crit] = marks().disk_used; return [{ v: watch, label: `watch ${pct(watch, 1)}` }, { v: warn, label: `warn ${pct(warn, 1)}` }, { v: crit, label: `critical ${pct(crit, 1)}` }]; },
      // a disk fills over weeks: open on the month, where the line and where it is heading can be seen
      ranges: SLOW_RANGES,
      outlook: () => {
        const o = diskOutlook();
        if (!o || !isNum(o.perDayPct)) return null;
        const full = state.forecast?.disk?.full_ts;
        return { key: "disk_pct", perDay: o.perDayPct, lo: 0, hi: 100, label: "Outlook", endLabel: isNum(full) ? "full " + dateShort(full) : "full", say: o.lead };
      },
    },
    {
      id: "io", label: "Activity", name: "Reading and writing", unit: UNITS.rate,
      series: [{ key: "read_bps", label: "Reading", color: "s1" }, { key: "write_bps", label: "Writing", color: "s2" }],
    },
  ]);
  const disksBox = h("div", { class: "mrows" });
  const foldersBox = h("div", { class: "d-folders" });
  const rd = fact("Reading now"), wr = fact("Writing now");
  const model = fact("The SSD"), ssdTemp = fact("Its temperature");
  const driveBlock = block("The drive", facts(model, ssdTemp));
  const partsPara = livePara(), roomPara = livePara();
  const outlook = outlookPanel();

  root.append(hero.el, outlook.el, card.el,
    block("Disks", disksBox),
    block("What is taking the space", foldersBox),
    block("Right now", facts(rd, wr)),
    driveBlock,
    plainWords(
      "Storage is the long-term shelf: files stay here when the power goes.",
      partsPara,
      roomPara));

  let diskRows = [];
  return {
    update(st) {
      const main = mainDisk(st);
      hero.set(num(main?.pct), "%", main ? [bytesOf(main.used, main.total) ? bytesOf(main.used, main.total) + " used" : null, isNum(main.free) ? bytes(main.free) + " free" : null].filter(Boolean).join(" · ") || "No reading" : "No disk found");
      outlook.set(main ? diskOutlook(st) : null);

      const disks = (Array.isArray(st.disks) ? st.disks : []).filter(Boolean);
      if (changed(disksBox, disks.map((d) => [d.mount, d.label]))) {
        clear(disksBox);
        diskRows = disks.map((d) => {
          // the mount point is shown beside the friendly name, unless the name is the mount point itself
          const r = meterRow(d.label || d.mount || "Disk", d.mount && d.label && d.label !== d.mount ? h("code", { class: "mount", text: d.mount }) : null);
          disksBox.append(r.el);
          return r;
        });
        if (!disks.length) disksBox.append(h("p", { class: "row-empty", text: "No disks reported." }));
      }
      const th = marks(st);
      disks.forEach((d, i) => diskRows[i]?.set(d.pct, diskLevel(d.pct, th), pct(d.pct, 1), bytesOf(d.used, d.total) ? bytesOf(d.used, d.total) + " used" : ""));

      const starters = disks.filter((d) => d.mount === "/boot" || d.mount === "/boot/efi").map((d) => `"${d.label || d.mount}"`);
      partsPara.say(starters.length === 2 ? `The small ${starters[0]} and ${starters[1]} parts only hold what the machine needs to start. They barely change.`
        : starters.length === 1 ? `The small ${starters[0]} part only holds what the machine needs to start. It barely changes.`
        : disks.length > 1 ? "Each row under \"Disks\" is one disk, or one part of a disk, that holds files." : "");
      const watchAt = th.disk_used[0];
      roomPara.say((!isNum(main?.pct) ? "" : main.pct < watchAt * 0.75 ? "There is plenty of room now. " : main.pct < watchAt ? "There is still room. " : "The main disk is filling up. ")
        + `Nadi nudges you at ${pct(watchAt, 1)} full, because a full disk stops backups and updates from working.`);

      const f = st.folders || {};
      const items = (Array.isArray(f.items) ? f.items : []).filter((x) => x && isNum(x.bytes)).sort((a, b) => b.bytes - a.bytes).slice(0, 8);
      if (changed(foldersBox, [items, f.base, Math.floor(Date.now() / 60000)])) {
        clear(foldersBox);
        if (!items.length) foldersBox.append(h("p", { class: "row-empty", text: "The folders have not been measured yet." }));
        else {
          const top = items[0].bytes || 1;
          const ol = h("ol", { class: "procs folders" });
          for (const it of items) {
            ol.append(h("li", { class: "proc" },
              h("span", { class: "proc-name" }, h("code", { class: "proc-cmd", text: it.path || "?" })),
              h("span", { class: "proc-val", text: bytes(it.bytes) }),
              h("span", { class: "proc-bar", "aria-hidden": "true" }, h("i", { style: { width: Math.max(0.5, (it.bytes / top) * 100).toFixed(1) + "%" } }))));
          }
          foldersBox.append(ol);
          const bits = [];
          if (f.base) bits.push(`The biggest folders in ${f.base}.`);
          if (isNum(f.ts)) bits.push(`Measured ${ago(f.ts)}.`);
          if (bits.length) foldersBox.append(h("p", { class: "d-note", text: bits.join(" ") }));
        }
      }

      rd.set(rate(st.disk_io?.read_bps)); wr.set(rate(st.disk_io?.write_bps));
      const nv = st.nvme || {};
      driveBlock.hidden = !nv.model && !isNum(nv.temp_c);       // no NVMe drive to tell about
      model.set(nv.model || null);
      ssdTemp.set(temp(nv.temp_c, 1), isNum(nv.warn_c) ? `It slows itself down at ${temp(nv.warn_c, 1)} to stay safe.` : "");
    },
    onTick: card.onTick,
    sync: card.sync,
    destroy: card.destroy,
  };
}

// ---------------------------------------------------------------- Battery

function buildBattery(root) {
  const hero = heroFigure();
  const banner = h("div", { class: "d-banner", hidden: true });
  const card = chartCard([{
    id: "batt", label: "Charge", name: "Battery charge", unit: UNITS.pct,
    series: [{ key: "batt_pct", label: "Charge", color: "s1" }],
    thresholds: () => { const low = marks().battery_low; return [{ v: low, label: `critical below ${pct(low, 1)} on battery` }]; },
  }]);
  const source = fact("Power source"), draw = fact("Power flow"), cycles = fact("Charge cycles"), volts = fact("Voltage");
  const health = meterRow("Health against new");
  const none = h("p", { class: "d-empty", hidden: true, text: "No battery was found. Without one, a power cut would switch the server off at once." });

  const upsBlock = block("The built-in UPS", facts(source, draw));
  const wear = outlookPanel();
  const wearBlock = block("Wear", health.el, wear.el, facts(cycles, volts));
  const ownPara = livePara(), morePara = livePara();

  root.append(hero.el, banner, none, card.el, upsBlock, wearBlock,
    plainWords("A UPS is backup power: a battery that keeps a machine running when the house loses power, instead of letting it die in the middle of writing a file.", ownPara, morePara));

  return {
    update(st) {
      const b = st.battery || null;
      const present = !!b && b.present !== false;
      none.hidden = present;
      card.el.hidden = upsBlock.hidden = wearBlock.hidden = !present;      // nothing to chart or measure without a battery
      ownPara.say(present
        ? "This server has one built in: its own battery. Sitting at 100% all day wears a battery slowly, so the health number drifts down over the years. That is normal and expected."
        : "Nadi found no battery in this machine. Whether it starts again by itself when the power returns is a setting in the machine's firmware, often called \"restore on AC power loss\".");
      morePara.say(present
        ? `Under ${pct(marks(st).battery_health, 1)} health it is worth thinking about a new one. Running on battery always raises a warning, so you know the charger needs a look.`
        : "A separate UPS box between the wall socket and the server would cover short power cuts. Nadi cannot read one, so this view stays empty even if you have one.");
      const onBattery = present && (b.on_ac === false || b.status === "Discharging");
      hero.set(present ? num(b.pct) : null, "%", onBattery ? "Running on battery" : past.on ? "Only the charge was kept for this minute" : batteryWords(b));
      banner.hidden = !onBattery;
      if (onBattery) {
        const left = duration(b.time_left_s);
        const lvl = batteryLevel(b);
        if (changed(banner, [left, lvl])) {
          clear(banner);
          banner.dataset.level = lvl;
          banner.append(levelIcon(lvl), h("div", null,
            h("p", { class: "d-banner-big", text: left ? `About ${left} left` : "Running on battery" }),
            h("p", { class: "d-banner-sub", text: "The charger is not giving power. Check the plug and the cable." })));
        }
      }
      const ch = b?.charger || null;
      const chBits = [ch?.kind, isNum(ch?.max_w) ? `up to ${num(ch.max_w)}\u00a0W` : null].filter(Boolean).join(", ");
      source.set(!present || past.on ? null : onBattery ? "The battery" : "Wall power", !present ? "" : onBattery ? (ch && ch.online === false ? "The charger is not connected or not giving power." : "") : chBits ? `Charger: ${chBits}.` : "");
      draw.set(isNum(b?.power_w) ? num(b.power_w, 1) + " W" : null,
        isNum(b?.power_w) ? (onBattery ? "Flowing out of the battery." : "Flowing into the battery.") : present && !onBattery && !past.on ? "Many batteries report no flow while they are full and plugged in." : "");
      const hl = healthLevel(b?.health_pct, marks(st));
      wear.set(present ? batteryOutlook(st) : null);
      health.set(b?.health_pct, hl, isNum(b?.health_pct) ? pct(b.health_pct, 1) : null,
        isNum(b?.energy_full_wh) && isNum(b?.design_wh) ? `Holds ${num(b.energy_full_wh, 1)} Wh of the ${num(b.design_wh, 1)} Wh it was built for` : "");
      cycles.set(isNum(b?.cycles) ? num(b.cycles) : null, isNum(b?.cycles) ? "Full charges' worth of use so far. Laptop batteries are built for several hundred." : "");
      volts.set(isNum(b?.voltage_v) ? num(b.voltage_v, 2) + " V" : null);
    },
    onTick: card.onTick,
    sync: card.sync,
    destroy: card.destroy,
  };
}

// ---------------------------------------------------------------- Temperature

function sensorLevel(c, crit, key) {
  if (!isNum(c)) return "ok";
  if (key === "ssd") return tempLevel(c, "ssd");
  if (!isNum(crit)) return "ok";
  return c >= crit - 3 ? "crit" : c >= crit - 10 ? "warn" : c >= crit - 20 ? "watch" : "ok";
}

function buildTemperature(root) {
  const hero = heroFigure();
  const card = chartCard([
    {
      id: "cpu", label: "CPU", name: "CPU temperature", unit: UNITS.temp, showThresholds: true,
      series: [{ key: "temp_c", label: "Average", color: "s1" }, { key: "temp_c_max", label: "Peak", color: "s1", kind: "peak" }],
      thresholds: () => { const [watch, warn, crit] = marks().cpu_temp; return [{ v: watch, label: `watch: ${num(watch, 1)}° for 2 min` }, { v: warn, label: `warn: ${num(warn, 1)}° for 2 min` }, { v: crit, label: `critical: ${num(crit, 1)}° for 10 s` }]; },
      absent: () => (state.ts !== undefined && !isNum(state.temps?.cpu_c)
        ? "The CPU's temperature sensor is not answering, so this chart stays empty. Virtual machines often have none." : ""),
    },
    {
      id: "ssd", label: "SSD", name: "SSD temperature", unit: UNITS.temp, showThresholds: true,
      series: [{ key: "ssd_c", label: "SSD", color: "s1" }],
      thresholds: () => { const [watch, warn, crit] = marks().ssd_temp; return [{ v: watch, label: `watch ${num(watch, 1)}°` }, { v: warn, label: `warn ${num(warn, 1)}°` }, { v: crit, label: `critical ${num(crit, 1)}°` }]; },
      absent: () => (state.ts !== undefined && !isNum(state.nvme?.temp_c) && !(state.temps?.sensors || []).some((x) => x?.key === "ssd")
        ? "No SSD in this machine reports its temperature, so this chart stays empty." : ""),
    },
    {
      id: "fans", label: "Fans", name: "Fan speed", unit: UNITS.rpm,
      series: [{ key: "fan_rpm", label: "Fastest fan", color: "s1", area: true }],
      absent: () => (state.ts !== undefined && !(state.temps?.fans || []).length
        ? "No fan reports its speed on this machine, so this chart stays empty." : ""),
    },
  ]);
  const sensorsBox = h("div", { class: "mrows" });
  const coresBox = h("div", { class: "cores" });
  const fansBox = h("div", { class: "fans" });
  let sensorRows = [], coreEls = [], fanEls = [];
  const limitPara = livePara("Chips make heat when they work. A CPU is built to run hot, and it slows itself down before its limit to stay safe. It cannot cook itself.");
  const fansPara = livePara(), marksPara = livePara();

  root.append(hero.el, card.el,
    block("Each part against its limit", sensorsBox),
    block("Fans", fansBox),
    block("Each core", coresBox),
    plainWords(
      limitPara,
      "Short spikes are normal, on many laptop chips even into the 90s. A chip that sprints flashes hot for a second or two, then drops straight back, often before any fan starts. That is why the Peak line can sit far above the Average line while all is well.",
      marksPara,
      fansPara));

  return {
    update(st) {
      const t = st.temps || {};
      const fl = (t.fans || []).length ? null : null;
      void fl;
      hero.set(num(t.cpu_c), "°C", isNum(t.cpu_c) ? ["The CPU", isNum(t.cpu_crit_c) ? `limit ${temp(t.cpu_crit_c)}` : null].filter(Boolean).join(" · ") : "The CPU sensor did not answer");

      const [watchC, warnC, critC] = marks(st).cpu_temp;
      marksPara.say(`What matters is heat that stays. Nadi nudges you at ${temp(watchC, 1)} held for 2 minutes, warns at ${temp(warnC, 1)} held for 2 minutes, and calls it serious at ${temp(critC, 1)} held for 10 seconds.`);
      limitPara.say(isNum(t.cpu_crit_c)
        ? `Chips make heat when they work. This CPU is built to run up to ${temp(t.cpu_crit_c)}, and it slows itself down before that to stay safe. It cannot cook itself.`
        : "Chips make heat when they work. A CPU is built to run hot, and it slows itself down before its limit to stay safe. It cannot cook itself.");

      const sensors = (Array.isArray(t.sensors) ? t.sensors : []).filter(Boolean);
      if (changed(sensorsBox, sensors.map((x) => [x.key, x.label]))) {
        clear(sensorsBox);
        sensorRows = sensors.map((x) => { const r = meterRow(x.label || x.key || "Sensor"); sensorsBox.append(r.el); return r; });
        if (!sensors.length) sensorsBox.append(h("p", { class: "row-empty", text: "No temperature sensors answered." }));
      }
      const cpuLevel = readVitals(st).temperature.level;
      sensors.forEach((x, i) => {
        const limit = isNum(x.crit_c) ? x.crit_c : null;
        const span = (limit ?? 100) - 20;
        const p = isNum(x.c) ? clamp(((x.c - 20) / span) * 100, 2, 100) : null;
        sensorRows[i]?.set(p, x.key === "cpu" ? cpuLevel : sensorLevel(x.c, limit, x.key), temp(x.c, 1), limit !== null ? `Limit ${temp(limit, 1)}` : "No limit given by the part");
      });

      const fans = (Array.isArray(t.fans) ? t.fans : []).filter(Boolean);
      if (changed(fansBox, fans.map((f) => f.label))) {
        clear(fansBox);
        fanEls = fans.map((f) => {
          const art = h("span", { class: "fan-art" }, icon("fan"));
          const val = h("span", { class: "fan-val" });
          fansBox.append(h("div", { class: "fan" }, art, h("div", null, h("p", { class: "fan-name", text: f.label || "Fan" }), val)));
          return { art, val };
        });
        if (!fans.length) fansBox.append(h("p", { class: "row-empty", text: "No fans reported." }));
      }
      const rpms = fans.map((f) => f.rpm).filter(isNum);
      fansPara.say(!fans.length ? "No fan reports its speed on this machine. It may cool itself without one, or its fans may not be readable from Linux."
        : !rpms.length ? ""
        : Math.max(...rpms) > 0 ? `The fans are turning now, the fastest at ${num(Math.max(...rpms))} rpm. Hearing them now and then is fine.`
        : "The fans are resting now (0 rpm): the machine is staying cool without them. Hearing them now and then is fine.");
      fans.forEach((f, i) => {
        const el = fanEls[i];
        if (!el) return;
        const spinning = isNum(f.rpm) && f.rpm > 0;
        setText(el.val, !isNum(f.rpm) ? "No reading" : spinning ? `${num(f.rpm)} rpm` : "Resting (0 rpm)");
        el.art.classList.toggle("is-spinning", spinning);
        if (spinning) setStyle(el.art, "--spin", clamp(2400 / f.rpm, 0.35, 3).toFixed(2) + "s");
      });

      const cores = (Array.isArray(t.cores) ? t.cores : []).filter(Boolean);
      if (changed(coresBox, cores.map((c) => [c.label, c.kind]))) {
        clear(coresBox);
        coreEls = cores.map((c) => {
          const dot = h("i", { class: "core-dot" });
          const val = h("span", { class: "core-val" });
          coresBox.append(h("div", { class: "core" }, dot,
            h("span", { class: "core-name", text: (c.label || "Core") + (c.kind ? " · " + c.kind : "") }), val));
          return { dot, val };
        });
        if (!cores.length) coresBox.append(h("p", { class: "row-empty", text: "No per-core readings." }));
        else if (cores.some((c) => c.kind)) coresBox.append(h("p", { class: "d-note cores-note", text: "P cores are the fast ones, E cores the thrifty ones." }));
      }
      cores.forEach((c, i) => {
        const el = coreEls[i];
        if (!el) return;
        setText(el.val, isNum(c.c) ? num(c.c) + "°" : "··");
        setStyle(el.dot, "background", isNum(c.c) ? `rgb(${heatColor(c.c).join(" ")})` : "transparent");
      });
    },
    onTick: card.onTick,
    sync: card.sync,
    destroy: card.destroy,
  };
}

// ---------------------------------------------------------------- Network

function signalWord(dbm) {
  if (!isNum(dbm)) return null;
  return dbm >= -55 ? "excellent" : dbm >= -67 ? "good" : dbm >= -75 ? "fair" : "weak";
}

const minus = (text) => String(text).replace(/^-/, "\u2212");   // a real minus sign, like the scale under it

function osIcon(os) {
  const o = String(os || "").toLowerCase();
  if (o.includes("ios") || o.includes("ipad") || o.includes("android")) return "phone";
  if (o.includes("mac") || o.includes("windows")) return "laptop";
  return "device";
}

function buildNetwork(root) {
  const mk = (dir, label) => {
    const value = h("span", { class: "hero-num", text: BLANK });
    const unit = h("span", { class: "hero-unit" });
    return { value, unit, el: h("div", { class: "net-fig" }, h("p", { class: "net-fig-label" }, icon(dir), h("span", { text: label })), h("p", { class: "hero-fig" }, value, unit)) };
  };
  const down = mk("down", "Download"), up = mk("up", "Upload");
  const heroEl = h("div", { class: "d-hero d-hero-net" }, down.el, up.el);
  const card = chartCard([{
    id: "speed", label: "Speed", name: "Download and upload speed", unit: UNITS.rate,
    series: [{ key: "rx_bps", label: "Download", color: "s1" }, { key: "tx_bps", label: "Upload", color: "s2" }],
  }]);

  const ssid = fact("Wi-Fi name"), band = fact("Band"), link = fact("Link speed");
  const sigVal = h("span", { class: "signal-val", text: BLANK });
  const sigMark = h("i", { class: "signal-mark" });
  const signal = h("div", { class: "signal" },
    h("p", { class: "signal-head" }, h("span", { class: "fact-label", text: "Signal" }), sigVal),
    h("div", { class: "signal-scale", "aria-hidden": "true" }, sigMark),
    h("div", { class: "signal-ticks", "aria-hidden": "true" }, h("span", { text: "weak −70" }), h("span", { text: "excellent −50" })));
  const pingGw = fact("To the router"), pingNet = fact("To the internet");
  const rxTot = fact("Received since it woke"), txTot = fact("Sent since it woke");
  const addr = fact("Home address"), iface = fact("Network card");
  const tsState = fact("Tailscale"), tsName = fact("Its name there");
  const peersBox = h("ul", { class: "peers" });
  const wifiNone = h("p", { class: "row-empty", hidden: true });
  const wifiFacts = facts(ssid, band), linkFacts = facts(link);
  const tsBlock = block("Tailscale devices", h("dl", { class: "facts facts-1" }, tsState.el, tsName.el), peersBox);
  const linkPara = livePara(), tsPara = livePara(), directPara = livePara();

  root.append(heroEl, card.el,
    block("Wi-Fi", wifiNone, wifiFacts, signal, linkFacts),
    block("Ping", facts(pingGw, pingNet), h("p", { class: "d-note", text: "Ping is how long a tiny hello takes to come back. A few ms to the router and under 30 ms to the internet is healthy." })),
    tsBlock,
    block("Totals and addresses", facts(rxTot, txTot, addr, iface)),
    plainWords(linkPara, tsPara, directPara));

  return {
    update(st) {
      const io = st.net_io || {};
      const d = rateParts(io.rx_bps), u = rateParts(io.tx_bps);
      setText(down.value, d ? d.value : BLANK); setText(down.unit, d ? d.unit : "");
      setText(up.value, u ? u.value : BLANK); setText(up.unit, u ? u.unit : "");

      const net = st.net || {};
      const w = net.wifi || null;
      // net.wifi is null when the main network link is not a Wi-Fi one
      wifiNone.hidden = !!w;
      wifiFacts.hidden = signal.hidden = linkFacts.hidden = !w;
      setText(wifiNone, past.on ? "The network's link is not kept for a past minute: Rewind keeps how much flowed in and out, not how." : net.iface ? "This server is not on Wi-Fi. It reaches the network through a cable." : "No network link was found right now.");
      linkPara.say(past.on ? "" : w ? "This server is on Wi-Fi. Signal is measured in dBm, and closer to zero is stronger: about −50 is excellent, −70 is weak."
        : net.iface ? "This server is on a network cable, the steadiest kind of link. Download and upload show how much is flowing through it right now." : "");
      ssid.set(w?.ssid || null);
      band.set(w?.band || null, isNum(w?.freq_mhz) ? `${num(w.freq_mhz)} MHz. 5 GHz is faster, 2.4 GHz reaches further.` : "");
      const word = signalWord(w?.signal_dbm);
      setText(sigVal, isNum(w?.signal_dbm) ? `${minus(num(w.signal_dbm))} dBm · ${word}` : "No reading");
      signal.classList.toggle("is-none", !isNum(w?.signal_dbm));
      if (isNum(w?.signal_dbm)) setStyle(sigMark, "left", clamp(((w.signal_dbm + 90) / 60) * 100, 0, 100).toFixed(1) + "%");
      link.set(isNum(w?.rx_mbps) || isNum(w?.tx_mbps) ? `${num(w?.rx_mbps) ?? "?"} Mbps down · ${num(w?.tx_mbps) ?? "?"} up` : null, "The most the Wi-Fi link could carry right now.");

      const p = net.ping || {};
      pingGw.set(isNum(p.gateway_ms) ? num(p.gateway_ms, 1) + " ms" : null);
      pingNet.set(p.internet_ok === false ? "Not reachable" : isNum(p.internet_ms) ? num(p.internet_ms, 1) + " ms" : null,
        p.internet_ok === false ? "The house's internet looks down. The server itself is fine." : "");
      rxTot.set(bytes(net.rx_total)); txTot.set(bytes(net.tx_total));
      addr.set(net.ip || null, net.ip ? "Works only at home." : "");
      iface.set(net.iface || null);

      const ts = net.tailscale || {};
      tsState.set(ts.state ? (ts.state === "Running" ? "Connected" : String(ts.state)) : null, ts.ip ? `Address ${ts.ip}, reachable from anywhere.` : "");
      tsName.set(ts.name || null);
      const peers = (Array.isArray(ts.peers) ? ts.peers : []).filter(Boolean);
      const hasTs = !!ts.state || !!ts.ip || peers.length > 0;      // all empty: Tailscale is not installed, or did not answer
      tsBlock.hidden = !hasTs;
      tsPara.say(hasTs ? "Tailscale is a private tunnel: your own devices use it to reach the server from anywhere, without opening the router to the internet." : "");
      directPara.say(hasTs ? "\"Direct\" means two devices talk straight to each other. \"Relayed\" goes through a helper server: it still works, just a little slower." : "");
      if (changed(peersBox, [peers, Math.floor(Date.now() / 60000)])) {
        clear(peersBox);
        if (!peers.length) peersBox.append(h("li", { class: "row-empty", text: "No other devices on Tailscale right now." }));
        for (const peer of peers) {
          const on = peer.online === true;
          const words = on ? (peer.direct ? "Online, direct" : "Online, relayed") : "Offline" + (isNum(peer.last_seen) ? `, last seen ${ago(peer.last_seen)}` : "");
          peersBox.append(h("li", { class: "peer", dataset: { online: String(on) } },
            h("span", { class: "peer-icon" }, icon(osIcon(peer.os))),
            h("div", { class: "peer-text" },
              h("p", { class: "peer-name", text: peer.name || "Unnamed device" }),
              h("p", { class: "peer-state" }, levelIcon(on ? "ok" : "unknown"), h("span", { text: words }))),
            peer.os ? h("span", { class: "peer-os", text: String(peer.os) }) : null));
        }
      }
    },
    onTick: card.onTick,
    sync: card.sync,
    destroy: card.destroy,
  };
}

/** The record of when the server was awake. outlook.js keeps it up to date; here it is only shown. */
function buildUptime(root) {
  const unmount = mountRecord(root);
  return { update() {}, destroy: unmount };
}

const BUILDERS = { cpu: buildCpu, memory: buildMemory, storage: buildStorage, battery: buildBattery, temperature: buildTemperature, network: buildNetwork, uptime: buildUptime };
// the views a tile can open: the six vitals, and the record behind the Uptime tile
const VIEWS = [...VITALS, "uptime"];
const VIEW_NAME = { ...VITAL_NAME, uptime: "Uptime" };
const VIEW_ICON = { uptime: "calendar" };

// ---------------------------------------------------------------- the sheet

const isWide = () => matchMedia("(min-width: 1024px)").matches;

function vitalFromHash() {
  const m = /^#\/([a-z]+)/.exec(location.hash || "");
  return m && VIEWS.includes(m[1]) ? m[1] : null;
}

function open(name) {
  clearTimeout(closeTimer);
  if (current?.name === name) return;
  current?.destroy();
  clear(body);
  body.scrollTop = 0;
  setText(titleEl, VIEW_NAME[name]);
  iconEl.replaceChildren(icon(VIEW_ICON[name] || name));
  dialog.dataset.vital = name;
  const built = BUILDERS[name](body);
  current = { name, ...built };
  if (state.ts !== undefined) current.update(state, true);
  if (!dialog.open) {
    openedAt = performance.now();
    lastFocus = document.activeElement;
    dialog.showModal();
    document.documentElement.classList.add("sheet-open");
    coverLotus(!isWide());                       // a bottom sheet hides the lotus; the side panel does not
    dialog.style.transform = "";
    // next frame: let the closed position paint once, then slide in
    requestAnimationFrame(() => requestAnimationFrame(() => dialog.classList.add("is-open")));
  }
  titleEl.focus({ preventScroll: true });
}

function close() {
  if (!dialog.open) return;
  dialog.classList.remove("is-open");
  dialog.style.transform = "";
  document.documentElement.classList.remove("sheet-open");
  coverLotus(false);
  const finish = () => {
    if (dialog.classList.contains("is-open")) return;
    dialog.close();
    current?.destroy();
    current = null;
    clear(body);
    if (lastFocus && document.contains(lastFocus)) lastFocus.focus({ preventScroll: true });
  };
  clearTimeout(closeTimer);
  closeTimer = setTimeout(finish, reducedMotion() ? 0 : 320);
}

function route() {
  const name = vitalFromHash();
  if (name) open(name); else close();
}

/** Close the detail the way the user expects: back in history when we got here by a tap. */
function requestClose() {
  if (cameFromApp) { cameFromApp = false; history.back(); }
  else {
    history.replaceState(null, "", "#/");
    route();
  }
}

function initDrag() {
  const grab = $("#sheet-grab"), head = $("#sheet-head");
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
    if (dy > 120 || (fast && dy > 30)) requestClose();
    else dialog.style.transform = "";
  };
  for (const el of [grab, head]) {
    el.addEventListener("pointerdown", onDown);
    el.addEventListener("pointermove", onMove);
    el.addEventListener("pointerup", onUp);
    el.addEventListener("pointercancel", onUp);
  }
}

export function initDetail() {
  dialog = $("#detail");
  body = $("#sheet-body");
  titleEl = $("#sheet-title");
  iconEl = $("#sheet-icon");
  if (!dialog) return;

  $("#sheet-close").addEventListener("click", requestClose);
  dialog.addEventListener("cancel", (e) => { e.preventDefault(); requestClose(); });     // Escape
  dialog.addEventListener("click", (e) => { if (e.target === dialog) requestClose(); });  // the dimmed backdrop
  initDrag();

  window.addEventListener("hashchange", (e) => {
    const was = /#\/[a-z]+/.test(new URL(e.oldURL).hash);
    if (vitalFromHash() && !was) cameFromApp = true;
    if (!vitalFromHash()) cameFromApp = false;
    route();
  });
  route();
}

export function renderDetail(st, isSnapshot) {
  if (!current) return;
  current.update(st, isSnapshot);
  if (isSnapshot) current.sync?.();
  current.onTick?.();
}

void $$; void bytesParts; void readVitals;
