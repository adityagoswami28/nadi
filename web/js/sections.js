// Nadi: the magazine below the vitals. Services, ways in, night shift, journal, busy programs,
// the machine. Lists re-render only when their data (or the minute) changes.
//
// A row that has failed (a service that is not running, a closed door, a failed or overdue job,
// a restart that is waiting) is a button: it opens the note of its issue. Healthy rows stay plain,
// and so does a service that someone stopped with Nadi's own button: that is no failure.

import { $, $$, h, clear, changed, setText } from "./dom.js";
import { isNum, num, bytes, duration, when, ago, clock, dayHeading, dayDiff, dateLong, prettyHost } from "./format.js";
import { icon, levelIcon, hasIcon } from "./icons.js";
import { bindNote, issueModel, rowId } from "./note.js";
import { safeLink, footPromise, onActions, withServiceHolds } from "./actions.js";
import { roomView } from "./rooms.js";
import { foundModel, foundLook, foundMoreLine, openOf, openLink, openExtra, watchedExtra, renderContainers, initRunning } from "./running.js";
// Run now: a job's run under its row, and the job's part of its note (runnow.js)
import { withRunHolds, runLine, runWords, runningModel, onRun } from "./runnow.js";
import { rewindOn } from "./rewind.js";

const nowS = () => Date.now() / 1000;
const minute = () => Math.floor(Date.now() / 60000);

// ---------------------------------------------------------------- a minute of the past (Rewind)

/** A moment of the past that kept only the vitals: its lists were not kept, which is not the same as empty. */
const vitalsOnly = (st) => st.rewound === true && st.kept === "vitals";
export const NOT_KEPT = "Not kept for this minute. Rewind kept only the vitals then.";
/** The time a section is drawn at: now, or the minute of the past the page shows. */
const timeOf = (st) => (st.rewound === true && isNum(st.at) ? st.at + 30 : nowS());

// ---------------------------------------------------------------- rows with a note

/** What Nadi can truly say about a row that looks failed while the verdict has no issue for it yet. */
export const NOT_JUDGED = "Nadi checks again before it calls this a problem.";

/** The small sign that a row has more to tell. */
const moreSign = () => h("span", { class: "more-sign", "aria-hidden": "true" }, icon("chevron"));

/**
 * A row's button. It shows the note of its issue (found by key in the verdict); while there is
 * none, in the first minutes after a start for one, a modest note made from the row's own reading.
 * The key also lets an open note find the new button when the list is rebuilt.
 */
export function noteButton(cls, issueKeys, fallback, children, extra = null) {
  const btn = h("button", { type: "button", class: cls, dataset: { noteKey: "row:" + issueKeys[0] } }, children, moreSign());
  const withExtra = (m) => (m && extra ? { ...m, extra } : m);      // extra: a part of the note from running.js (Open)
  bindNote(btn, () => {
    for (const key of issueKeys) {
      const model = issueModel(key, { more: false });
      if (model) return withExtra(model);
    }
    return withExtra(fallback ? { detail: null, since: null, next: null, selfHeals: null, issueKey: null, thread: null, more: null, ...fallback() } : null);
  });
  return btn;
}

/** What a button that outlives a rebuild is known by: the note it opens, or a mark of its own (data-hold). */
const holdOf = (el) => el.dataset.noteKey || el.dataset.hold || null;

/** Rebuild a list, and give the keyboard back to the same row if it was holding one. */
export function rebuild(list, fill) {
  const held = list.contains(document.activeElement) ? holdOf(document.activeElement) : null;
  clear(list);
  fill();
  if (!held) return;
  for (const btn of $$("[data-note-key], [data-hold]", list)) {
    if (holdOf(btn) === held) { btn.focus({ preventScroll: true }); break; }
  }
}

const hasIssue = (st, key) => (Array.isArray(st.verdict?.issues) ? st.verdict.issues : []).some((x) => x && x.key === key);

// ---------------------------------------------------------------- services

const STATE_WORD = {
  active: "Running", healthy: "Running", failed: "Failed", inactive: "Stopped", down: "Down",
  activating: "Starting", deactivating: "Stopping", reloading: "Reloading", maintenance: "In maintenance",
};

function stateWord(svc) {
  const st = String(svc.state || "").toLowerCase();
  if (STATE_WORD[st]) return STATE_WORD[st];
  if (svc.ok === true) return "Running";
  if (st) return st[0].toUpperCase() + st.slice(1);
  return svc.ok === false ? "Not running" : "Unknown";
}

/** Who stopped it with Nadi's own button, or null. Such a service is down on purpose: the row stays calm. */
function stopperOf(svc) {
  const who = svc.ok === false && typeof svc.stopped_by === "string" ? svc.stopped_by.trim() : "";
  return who ? (who === "Someone" ? "someone" : who) : null;       // what the server says when it has no name
}

// One lamp for each service: lit while it runs, out when it does not. The few words a lamp cannot
// say (what the service is for, since when, how much memory) are in its note.
const LAMP_LIT = `<path class="lamp-dab" d="M20 4.600c3.900 4.700 5.900 8.100 5.900 11.300a5.900 5.900 0 0 1-11.800 0c0-3.200 2-6.600 5.900-11.300z"/>
  <g fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
  <path d="M20 6.600c3 3.900 4.500 6.600 4.500 9.100a4.500 4.500 0 0 1-9 0c0-2.500 1.500-5.200 4.500-9.100z"/><path d="M20 13.200c1 1.300 1.500 2.300 1.500 3.200"/>
  <path d="M7.200 24.600c2 5.500 6.800 8.500 12.800 8.500s10.800-3 12.800-8.500c-4 1.700-8.200 2.500-12.800 2.500s-8.800-.8-12.800-2.500z"/><path d="M32.400 25.400c2.200-.7 3.700-.3 4.200.7"/></g>`;
const LAMP_OUT = `<g fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
  <path d="M20 23.400v-3.600"/>
  <path d="M7.200 24.600c2 5.500 6.800 8.500 12.800 8.500s10.800-3 12.800-8.500c-4 1.700-8.200 2.500-12.800 2.500s-8.800-.8-12.800-2.500z"/><path d="M32.400 25.400c2.200-.7 3.700-.3 4.200.7"/></g>`;

function lampArt(lit) {
  const tpl = document.createElement("template");
  tpl.innerHTML = `<svg viewBox="0 0 40 38" class="lamp-art" aria-hidden="true" focusable="false">${lit ? LAMP_LIT : LAMP_OUT}</svg>`;
  return tpl.content.firstChild;
}

function renderServices(st) {
  const list = $("#services-list");
  const all = withServiceHolds((Array.isArray(st.services) ? st.services : []).filter(Boolean));
  // the services Nadi found by itself are not judged: they never colour the count (running.js has their notes)
  const svcs = all.filter((x) => x.found !== true), found = all.filter((x) => x.found === true);
  const moreFound = foundMoreLine(st);
  const okCount = svcs.filter((x) => x.ok === true).length;
  setText($("#services-count"), svcs.length ? `${okCount} of ${svcs.length} running` : found.length ? `${found.filter((x) => x.ok === true).length} of ${found.length} running` : "");
  $("#services-count").dataset.level = svcs.some((x) => x.ok !== true && !stopperOf(x)) ? "warn" : "ok";
  if (!changed(list, [all, moreFound, minute(), vitalsOnly(st), st.rewound === true])) return;
  rebuild(list, () => {
    if (!svcs.length && !found.length) {
      list.append(h("li", { class: "row row-empty", text: vitalsOnly(st) ? NOT_KEPT : "No services are being watched. You can name some in the settings file, nadi.toml." }));
      return;
    }
    const now = timeOf(st);           // in the past: the minute the page shows
    for (const svc of svcs) {
      const ok = svc.ok === true;
      const stopper = stopperOf(svc);
      const lvl = ok ? "ok" : svc.ok === false && !stopper ? "warn" : "unknown";
      const name = svc.label || svc.key || "Unnamed";
      const word = stopper && svc.state !== "deactivating" ? "Stopped" : stateWord(svc);
      const key = svc.ok === false && !stopper && svc.key ? "service." + svc.key : null;
      const uses = isNum(svc.mem) ? `It uses ${bytes(svc.mem)} of memory.` : null;
      const art = lampArt(ok);
      art.setAttribute("data-note-aim", "");
      const btn = h("button", {
        type: "button", class: "lamp-btn",
        dataset: { noteKey: "row:service." + (svc.key || name) },      // the same up or down: an open note stays through a start
        "aria-label": `${name}: ${word.toLowerCase()}.`,
      },
        art,
        h("span", { class: "lamp-name", text: name }),
        ok ? null : h("span", { class: "lamp-state" }, stopper ? icon("stop", "lvl lvl-unknown") : levelIcon(lvl), h("span", { text: word })));
      const words = () => {
        const issue = key ? issueModel(key, { more: false }) : null;
        if (issue) return issue;
        const base = { since: null, next: null, selfHeals: null, issueKey: null, thread: null, more: null };
        if (key) {
          return { ...base, level: "warn", title: name + " is not running", detail: "It shows as " + stateWord(svc).toLowerCase() + ".",
            since: isNum(svc.since) ? svc.since : null, next: NOT_JUDGED };
        }
        if (stopper) {
          return { ...base, level: "info", kicker: word, title: name,
            detail: [svc.what ? sentenceOf(svc.what) : null, `Stopped by ${stopper}` + (isNum(svc.since) ? ", " + when(svc.since, now) : "") + "."].filter(Boolean).join(" ") };
        }
        return { ...base, level: ok ? "ok" : "info", kicker: word, title: name,
          detail: [svc.what ? sentenceOf(svc.what) : null, uses].filter(Boolean).join(" ") || null,
          since: isNum(svc.since) ? svc.since : null };
      };
      // what can be done to it now, for the services that have buttons; the others have the words alone
      const service = svc.key ? { key: svc.key, name, can: Array.isArray(svc.can) ? svc.can : [] } : null;
      // Open, and the way back for one that was added from the page (running.js); read anew for each showing
      bindNote(btn, () => ({ ...words(), service, extra: watchedExtra(svc, name, ok) }));
      list.append(h("li", { class: "lamp" + (key ? " has-note" : ""), id: key ? rowId(key) : null, dataset: { level: lvl, lit: String(ok) } },
        btn, openLink(openOf(svc.open), name, { cls: "open-link lamp-open", down: !ok })));
    }
    // ---- 1.5: the services Nadi found by itself, after the named ones (running.js)
    if (found.length) {
      if (svcs.length) list.append(h("li", { class: "lamps-sub", "aria-hidden": "true" }, h("span", { class: "kicker", text: "Found by Nadi" })));
      for (const svc of found) list.append(foundLamp(svc, now));
    }
    if (moreFound) list.append(h("li", { class: "row-empty lamps-more", text: moreFound }));
  });
}

/** The lamp of a service Nadi found by itself: like any other, with a small "New" mark for a week. */
function foundLamp(svc, now) {
  const { ok, word, level } = foundLook(svc);
  const name = svc.label || svc.unit || svc.key || "Unnamed";
  const art = lampArt(ok);
  art.setAttribute("data-note-aim", "");
  const btn = h("button", {
    type: "button", class: "lamp-btn",
    dataset: { noteKey: "row:service." + (svc.key || name) },
    "aria-label": `${name}: ${word.toLowerCase()}. Found by Nadi${svc.new === true ? ", new" : ""}.`,
  },
    art,
    h("span", { class: "lamp-name", text: name }),
    svc.new === true ? h("span", { class: "lamp-new", text: "New" }) : null,
    ok ? null : h("span", { class: "lamp-state" }, icon("stop", "lvl lvl-unknown"), h("span", { text: word })));
  bindNote(btn, () => foundModel(svc, now));
  return h("li", { class: "lamp is-found", dataset: { level, lit: String(ok) } },
    btn, openLink(openOf(svc.open), name, { cls: "open-link lamp-open", down: !ok }));
}

/** A short description as a sentence: with a full stop when it has none. */
const sentenceOf = (text) => { const t = String(text).trim(); return /[.!?]$/.test(t) ? t : t + "."; };

// ---------------------------------------------------------------- ways in

const DOOR_OPEN = `<path class="door-glow" d="M10.500 48.500V20.500a11.500 11.500 0 0 1 23 0v28z"/>
  <g fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
  <path d="M8 48.500V20.500a14 14 0 0 1 28 0v28"/><path d="M3.500 48.500h37"/>
  <path class="door-leaf" d="M10.500 14.500l11 5.200v31.300l-11-3z"/><path d="M18.300 33.500v3"/>
  <path class="door-ray" d="M27 27.500h4.500M27 33h6M27 38.500h4.500"/></g>`;
const DOOR_SHUT = `<path class="door-shut" d="M10.500 48.500V20.500a11.500 11.500 0 0 1 23 0v28z"/>
  <g fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
  <path d="M8 48.500V20.500a14 14 0 0 1 28 0v28"/><path d="M3.500 48.500h37"/>
  <path d="M10.500 48.500V20.500a11.500 11.500 0 0 1 23 0v28"/><path d="M29 32v4"/>
  <path d="M10.500 27h23"/></g>`;

function doorArt(open) {
  const tpl = document.createElement("template");
  tpl.innerHTML = `<svg viewBox="0 0 44 52" class="door-art" aria-hidden="true" focusable="false">${open ? DOOR_OPEN : DOOR_SHUT}</svg>`;
  return tpl.content.firstChild;
}

function renderDoors(st) {
  const list = $("#doors-list");
  const doors = (Array.isArray(st.doors) ? st.doors : []).filter(Boolean);
  const open = doors.filter((d) => d.ok === true).length;
  setText($("#doors-count"), doors.length ? `${open} of ${doors.length} open` : "");
  $("#doors-count").dataset.level = doors.length && open < doors.length ? "crit" : "ok";
  if (!changed(list, [doors, vitalsOnly(st)])) return;
  rebuild(list, () => {
    if (!doors.length) {
      list.append(h("li", { class: "door door-empty", text: vitalsOnly(st) ? NOT_KEPT : "No ways in are being checked. You can name some in the settings file, nadi.toml." }));
      return;
    }
    for (const d of doors) {
      const ok = d.ok === true;
      const lvl = ok ? "ok" : d.ok === false ? "crit" : "unknown";
      const name = d.label || d.key || "Door";
      const key = d.ok === false && d.key ? "door." + d.key : null;
      const p = key ? "span" : "p";
      const art = doorArt(ok);
      if (key) art.setAttribute("data-note-aim", "");
      const parts = [
        art,
        h(key ? "span" : "div", { class: "door-text" },
          h(p, { class: "door-name", text: name }),
          h(p, { class: "door-state" }, levelIcon(lvl), h("span", { text: ok ? "Open" : d.ok === false ? "Closed" : "Not checked" })),
          d.what ? h(p, { class: "door-what", text: d.what }) : null,
          d.detail ? h(p, { class: "door-detail", text: d.detail }) : null),
      ];
      const opens = openOf(d.open);          // 1.5: Open, on the tile (running.js)
      if (!key) { list.append(h("li", { class: "door", dataset: { level: lvl } }, parts, openLink(opens, name, { cls: "open-link door-open" }))); continue; }
      const btn = noteButton("door-btn", [key], () => ({
        level: "crit", title: name + " is closed", detail: d.detail || null, next: NOT_JUDGED,
      }), parts, openExtra(d.open, name, true, "closed"));
      list.append(h("li", { class: "door has-note", id: rowId(key), dataset: { level: lvl } },
        btn, openLink(opens, name, { cls: "open-link door-open", down: "closed" })));
    }
  });
}

// ---------------------------------------------------------------- night shift

// One picture for all the jobs: a day back and a day ahead, with now in the middle. Each job has a
// lane; its last run stands where it happened (with the icon of how it went), its next run where
// it is due. The hours of the night are shaded, so the night's work is seen as one cluster.
const SPAN = 86400;               // the chart looks this far back and this far ahead
const NIGHT_FROM = 20, NIGHT_TO = 6;

const place = (ts, now) => 50 + ((ts - now) / (2 * SPAN)) * 100;
const pct = (x) => Math.max(0, Math.min(100, x)).toFixed(2) + "%";

/** The nights inside the chart, as [from, to] in percent of its width. On the viewer's clock, like the times in words. */
function nights(now) {
  const out = [];
  const dusk = new Date(now * 1000);
  dusk.setHours(NIGHT_FROM, 0, 0, 0);
  for (let i = -2; i <= 1; i++) {
    const a = new Date(dusk); a.setDate(dusk.getDate() + i);
    const b = new Date(a); b.setDate(a.getDate() + 1); b.setHours(NIGHT_TO, 0, 0, 0);
    const from = Math.max(a.getTime() / 1000, now - SPAN), to = Math.min(b.getTime() / 1000, now + SPAN);
    if (to > from) out.push([place(from, now), place(to, now)]);
  }
  return out;
}

function renderJobs(st) {
  const list = $("#jobs-list");
  const jobs = withRunHolds((Array.isArray(st.jobs) ? st.jobs : []).filter(Boolean), st);
  // Run now: whether this Nadi starts jobs, and shows their logs, rides along into each note
  const jobsOn = st.actions?.jobs === true, logsOn = st.actions?.logs === true;
  // a job is overdue only by the verdict's word (the row itself does not know how old is too old)
  const stale = jobs.filter((j) => j.key && hasIssue(st, `job.${j.key}.stale`)).map((j) => j.key);
  const then = st.rewound === true;
  if (!changed(list, [jobs, minute(), stale, jobsOn, logsOn, then && st.at, vitalsOnly(st)])) return;
  rebuild(list, () => {
    if (!jobs.length) {
      list.append(h("p", { class: "row row-empty", text: vitalsOnly(st) ? NOT_KEPT : "No scheduled jobs are being watched. You can name some in the settings file, nadi.toml." }));
      return;
    }
    const now = timeOf(st);           // in the past the chart stands at the minute the page shows
    const lanes = h("ul", { class: "lanes" });
    const bad = [];
    let well = 0, ranCount = 0, soonest = null;
    for (const j of jobs) {
      const ran = isNum(j.last_ts);
      const failed = j.last_ok === false, overdue = stale.includes(j.key);
      const lvl = failed || overdue ? "watch" : j.last_ok === true ? "ok" : "unknown";
      const name = j.label || j.key || "Job";
      const lastWord = j.last_ok === true ? "Went well" : failed ? "Failed" : ran ? "Ran" : "Has not run yet";
      const lastText = ran ? `${lastWord}, ${when(j.last_ts, now)}` : lastWord;
      const due = isNum(j.next_ts) && j.next_ts < now;
      const nextText = isNum(j.next_ts) ? (due ? "Due now" : `Next ${when(j.next_ts, now)}`) : then ? "Its next run was not kept" : "No next run set";
      if (ran) ranCount++;
      if (j.last_ok === true && !overdue) well++;
      if (failed) bad.push(`${name} failed`); else if (overdue) bad.push(`${name} is overdue`);
      if (isNum(j.next_ts) && j.next_ts >= now && (!soonest || j.next_ts < soonest.ts)) soonest = { ts: j.next_ts, name };

      const keys = j.key ? [failed ? `job.${j.key}` : null, overdue ? `job.${j.key}.stale` : null].filter(Boolean) : [];
      const noted = keys.length > 0;
      // where the two marks stand; a run outside the chart waits at its edge, pointing outwards
      const lastAt = ran ? place(j.last_ts, now) : null;
      const nextAt = isNum(j.next_ts) ? place(Math.max(j.next_ts, now), now) : null;
      const track = h("span", { class: "lane-track", "aria-hidden": "true" },
        lastAt === null ? null : h("i", { class: "lane-mark lane-last" + (lastAt < 0 ? " is-off" : ""), style: { left: pct(Math.max(lastAt, 0)) }, "data-note-aim": true },
          lastAt < 0 ? icon("chevron", "lane-far") : null, levelIcon(lvl)),
        nextAt === null ? null : h("i", { class: "lane-mark lane-next" + (nextAt > 100 ? " is-off" : ""), style: { left: pct(Math.min(nextAt, 100)) } },
          h("i", { class: "lane-ring" }), nextAt > 100 ? icon("chevron", "lane-far") : null),
        // Run now: a job at work now stands at now
        j.running === true ? h("i", { class: "lane-mark lane-now", style: { left: "50%" } }, h("i", { class: "run-dot" })) : null);
      const run = runWords(j, now);
      const btn = h("button", {
        type: "button", class: "lane-btn",
        dataset: { noteKey: "row:" + (keys[0] || "lane." + (j.key || name)) },
        "aria-label": `${name}. ${run ? run.words + " " : ""}${lastText}. ${nextText}.`,
      }, h("span", { class: "lane-name", text: name }), track);
      const jobNote = () => {
        for (const key of keys) {
          const model = issueModel(key, { more: false });
          if (model) return model;
        }
        const base = { since: null, next: null, selfHeals: null, issueKey: null, thread: null, more: null };
        if (j.running === true && !failed) return runningModel(j, name);
        if (failed) {
          return { ...base, level: "watch", title: name + " failed",
            detail: ran ? `Its last run, ${when(j.last_ts, now)}, did not finish well` : "Its last run did not finish well",
            since: ran ? j.last_ts : null,
            next: isNum(j.next_ts) && j.next_ts > now ? `It runs again ${when(j.next_ts, now)}.` : null };
        }
        return { ...base, level: lvl === "ok" ? "ok" : "info", kicker: lastWord, title: name,
          detail: [j.what ? sentenceOf(j.what) : null, lastText + ".", nextText + "."].filter(Boolean).join(" ") };
      };
      // Run now (runnow.js) and the logs part (note.js shows "See the logs" only to who may read them)
      const jobLogs = j.key ? { kind: "job", key: j.key, name } : null;
      const withJob = (model) => model && { ...model, job: j, jobsOn, logsOn, logs: jobLogs };
      bindNote(btn, () => withJob(jobNote()));
      lanes.append(h("li", { class: "lane" + (noted ? " has-note" : "") + (j.running === true ? " is-running" : ""), id: noted ? rowId(keys[0]) : null, dataset: { level: lvl } },
        btn, runLine(j, now)));
    }

    // words first: how the last round went, then who is next
    const say = !ranCount ? "Nothing has run yet."
      : well === jobs.length ? (jobs.length === 1 ? "The last run went well." : `All ${jobs.length} went well on their last run.`)
      : `${well} of ${jobs.length} went well on their last run.`;
    const sayEl = h("p", { class: "night-say" }, h("span", { text: say }),
      bad.length ? h("span", { class: "night-bad" }, levelIcon("watch"), h("span", { text: bad.join(", ") + "." })) : null);
    const ground = h("div", { class: "night-ground", "aria-hidden": "true" },
      nights(now).map(([from, to]) => h("i", { class: "night-band", style: { left: pct(from), width: pct(to - from) } }, icon("job"))),
      h("i", { class: "night-now" }));
    const axis = h("div", { class: "night-axis", "aria-hidden": "true" },
      h("span", { text: then ? "Before" : "Yesterday" }), h("span", { class: "night-axis-now", text: then ? "Then" : "Now" }),
      h("span", { text: then ? "After" : "Tomorrow" }));
    list.append(sayEl, h("div", { class: "night-chart" }, ground, lanes, axis));
    // a moment of the past may hold no next run: append(null) would write the word "null"
    if (soonest) list.append(h("p", { class: "night-next" }, icon("clock"), h("span", { text: `Next up: ${soonest.name}, ${when(soonest.ts, now)}.` })));
  });
}

function renderUpdates(st) {
  const box = $("#updates");
  const u = st.updates || null;
  if (!changed(box, [u, minute(), st.rewound === true])) return;
  rebuild(box, () => fillUpdates(box, u, st.rewound === true));
}

function fillUpdates(box, u, then = false) {
  const now = nowS();
  box.classList.remove("has-note");
  if (!u || (!isNum(u.pending) && u.reboot_required == null)) {
    box.dataset.level = "unknown";
    box.append(h("span", { class: "row-status" }, levelIcon("unknown")),
      h("div", { class: "row-main" }, h("p", { class: "row-title", text: "Updates" }),
        h("p", { class: "row-what", text: then ? "Not kept for a past minute. Rewind keeps the vitals, the verdict and what ran, not the updates." : "No reading on updates yet." })));
    return;
  }
  const counted = isNum(u.pending);          // false where Nadi has no way to count waiting updates
  const pending = counted ? u.pending : 0;
  const sec = isNum(u.security) ? u.security : 0;
  const reboot = u.reboot_required === true;
  const lvl = reboot ? "watch" : "ok";
  box.dataset.level = lvl;
  let title;
  if (!counted) title = reboot ? "Updates: a restart is needed" : "Updates";
  else if (pending === 0) title = "Updates: all caught up";
  else title = `${num(pending)} update${pending === 1 ? "" : "s"} waiting` + (sec > 0 ? `, ${num(sec)} for security` : "");
  const p = reboot ? "span" : "p";             // with a restart waiting, the box is a button that opens its note
  const lines = [];
  if (reboot) lines.push(h(p, { class: "row-what row-strong", text: "A restart is needed to finish. Some updates only take effect after one." }));
  else if (!counted) lines.push(h(p, { class: "row-what", text: "Nadi has no count of waiting updates on this system." }));
  else lines.push(h(p, { class: "row-what", text: pending ? "Security fixes install by themselves where automatic updates are switched on." : "Nothing is waiting to be installed." }));
  if (isNum(u.last_run_ts)) lines.push(h(p, { class: "row-meta", text: "Last checked " + when(u.last_run_ts, now) }));
  const parts = [
    h("span", { class: "row-status", "data-note-aim": reboot }, reboot ? levelIcon("watch") : icon("update", "lvl lvl-ok")),
    h(reboot ? "span" : "div", { class: "row-main" }, h(p, { class: "row-title", text: title }), lines),
  ];
  if (!reboot) { box.append(...parts); return; }
  box.classList.add("has-note");
  box.append(noteButton("row-btn", ["update.reboot"], () => ({
    level: "watch", title: "A restart is needed to finish updates", detail: "Some updates only take effect after a restart",
    next: "Nothing changes until the server is restarted.", selfHeals: false,
  }), parts));
}

// ---------------------------------------------------------------- journal

let journalOpen = false;            // someone asked for all of it
let journalFit = 0;                 // entries more (or fewer) than the usual, so the journal fills its room (fitJournal)
let journalRows = [];               // every entry, newest first: its row, and the day it opens (heading and list) when it opens one
let journalMore = null;
const JOURNAL_SHORT = 7;            // the usual number
const JOURNAL_LEAST = 4;            // never fewer, however long the column is
const LEVEL_SAY = { good: "Good news", watch: "Worth a look", warn: "Warning", crit: "Serious" };

/** How many entries are shown right now. */
function journalCount() {
  const total = journalRows.length;
  if (journalOpen) return total;
  return Math.max(Math.min(JOURNAL_LEAST, total), Math.min(total, JOURNAL_SHORT + journalFit));
}

/** Show the first so many entries, and a day only when its first entry is among them. Nothing is rebuilt. */
function showJournal() {
  const n = journalCount(), total = journalRows.length;
  journalRows.forEach((row, i) => {
    const off = i >= n;
    if (row.li.hidden !== off) row.li.hidden = off;
    if (row.day && row.day.head.hidden !== off) { row.day.head.hidden = off; row.day.ol.hidden = off; }
  });
  if (!journalMore) return;
  const show = journalOpen || n < total;
  if (journalMore.hidden === show) journalMore.hidden = !show;
  setText(journalMore, journalOpen ? "Show fewer entries" : `Show all ${total} entries`);
  journalMore.setAttribute("aria-expanded", String(journalOpen));
}

function renderJournal(st) {
  const box = $("#journal");
  const events = (Array.isArray(st.events) ? st.events : []).filter((e) => e && isNum(e.ts));
  const offer = rewindOn();          // each entry's note can show the page at that minute
  if (!changed(box, [events, dayDiff(nowS(), 0), offer])) return;
  clear(box);
  journalRows = [];
  journalMore = null;
  if (!events.length) {
    box.append(h("p", { class: "journal-empty", text: "Nothing written yet. A quiet page is a good page." }));
    return;
  }
  const now = nowS();
  let dayKey = null, ol = null;
  // every entry is drawn once; how many are shown is decided apart from that (showJournal)
  for (const e of events) {
    const key = dayDiff(e.ts, now);
    let day = null;
    if (key !== dayKey) {
      dayKey = key;
      const head = h("h3", { class: "journal-day", text: dayHeading(e.ts, now) });
      ol = h("ol", { class: "journal-list" });
      box.append(head, ol);
      day = { head, ol };
    }
    const lvl = ["good", "watch", "warn", "crit"].includes(e.level) ? e.level : "info";
    const kind = hasIcon(e.kind) ? e.kind : "nadi";
    const title = e.title || "Something happened";
    // the level's icon stays with the last word of the title, so it never drops to a line of its own
    const tail = lvl !== "info" ? title.lastIndexOf(" ") + 1 : title.length;
    const li = ol.appendChild(h("li", { class: "entry", dataset: { level: lvl } },
      h("time", { class: "entry-time", datetime: new Date(e.ts * 1000).toISOString(), text: clock(e.ts) }),
      h("span", { class: "entry-dot" }, icon(kind)),
      h("div", { class: "entry-text" },
        h("p", { class: "entry-title" },
          h("span", { text: title.slice(0, tail) }),
          lvl !== "info" ? h("span", { class: "entry-tail" },
            h("span", { text: title.slice(tail) }),
            h("span", { class: "entry-level" }, levelIcon(lvl === "good" ? "good" : lvl), h("span", { class: "sr-only", text: LEVEL_SAY[lvl] }))) : null),
        e.detail ? h("p", { class: "entry-detail", text: e.detail }) : null,
        // an entry may carry an address of its own: the thread of the agent that was asked
        safeLink(e.link) ? h("a", { class: "entry-link", href: safeLink(e.link), target: "_blank", rel: "noopener noreferrer" },
          h("span", { text: e.kind === "agent" ? "Open the thread" : "Open the link" }), icon("out")) : null)));
    if (offer) {
      li.dataset.noteKey = "journal:" + e.ts + ":" + title;
      bindNote(li, () => ({
        level: lvl, kicker: upperFirst(when(e.ts)), title, detail: e.detail || null,
        since: null, next: null, selfHeals: null, issueKey: null, thread: null, more: null,
        moment: { ts: e.ts, label: "See this moment" },
      }));
    }
    journalRows.push({ li, day });
  }
  if (events.length > JOURNAL_LEAST) {
    journalMore = h("button", {
      type: "button", class: "text-btn journal-more", "aria-expanded": "false",
      onclick: () => { journalOpen = !journalOpen; showJournal(); },
    });
    box.append(journalMore);
  }
  showJournal();
}

const upperFirst = (t) => (t ? t[0].toUpperCase() + t.slice(1) : "");

/**
 * The journal is the one list that can be longer or shorter, and the Journal room is its home.
 * Where the room stands in two stacks (a tablet, a desktop from 1180 px) the journal has a stack of
 * its own, and it is as long as the room can show without scrolling: down to the bottom of the
 * window under the strip, above the time bar when that is out. When the night shift beside it
 * reaches further, the journal ends level with it instead. Never fewer than four entries. On one
 * column (a phone, a desktop under 1180 px), or once someone has asked for all of it, it shows
 * seven and the room scrolls. Called whenever a stack changes height or the window changes (main.js).
 */
export function fitJournal() {
  const sec = $("#sec-journal"), col = sec?.closest(".sections-col"), room = col?.closest(".room");
  const view = roomView();
  const stacked = !!room && !room.hidden && view > 0 && getComputedStyle(col).display !== "contents";
  const shown = stacked ? Array.from(col.children).filter((x) => (x.classList.contains("sec")) && !x.hidden) : [];
  const closes = shown.length > 0 && shown[shown.length - 1] === sec;
  if (!closes || journalOpen || !journalRows.length) {
    if (journalFit) { journalFit = 0; showJournal(); }
    return;
  }
  const total = journalRows.length, least = Math.min(JOURNAL_LEAST, total);
  const put = (n) => { journalFit = n - JOURNAL_SHORT; showJournal(); };
  const beside = Array.from(room.children).find((c) => c !== col && c.classList.contains("sections-col") && c.offsetHeight > 0);
  // the room's own air above the stack, and a little below it, are part of what the window must show
  const fits = view - (col.getBoundingClientRect().top - room.getBoundingClientRect().top) - 24;
  let n = journalCount();
  if (beside && beside.offsetHeight > fits) {
    // Level with the stack beside: one more while that brings the two ends closer, then one fewer
    // while that does. Each entry only lengthens the stack, so the nearest end is found this way.
    const apart = () => Math.abs(col.offsetHeight - beside.offsetHeight);
    let best = apart();
    for (const step of [1, -1]) {
      for (let m = n + step; m >= least && m <= total; m += step) {
        put(m);
        const now = apart();
        if (now >= best) { put(n); break; }
        n = m; best = now;
      }
    }
    return;
  }
  // As many as the window shows: one more while it still fits, then one fewer while it does not.
  while (n < total) {
    put(n + 1);
    if (col.offsetHeight > fits) { put(n); break; }
    n += 1;
  }
  while (n > least && col.offsetHeight > fits) { n -= 1; put(n); }
}

// ---------------------------------------------------------------- busy right now

let busyBy = "cpu";

function renderBusy(st) {
  const box = $("#busy");
  const procs = st.procs || {};
  const list = (Array.isArray(busyBy === "cpu" ? procs.by_cpu : procs.by_mem) ? (busyBy === "cpu" ? procs.by_cpu : procs.by_mem) : [])
    .filter(Boolean).slice(0, 6);
  setText($("#sec-busy-title"), st.rewound === true ? "Busy then" : "Busy right now");
  if (!changed(box, [list, busyBy, procs.count, vitalsOnly(st)])) return;
  clear(box);
  if (!list.length) {
    box.append(h("p", { class: "row-empty", text: vitalsOnly(st) ? NOT_KEPT : "No list of programs right now." }));
    return;
  }
  box.append(procList(list, busyBy, st.services));
  const notes = [];
  if (isNum(procs.count)) notes.push(`${num(procs.count)} programs are running in all.`);
  if (busyBy === "cpu") notes.push("100% is one whole thread, so a program using several can pass it.");
  box.append(h("p", { class: "busy-note", text: notes.join(" ") }));
}

/** Who a program runs as, with a word for the two kinds a newcomer would not recognise. */
function whoRuns(p) {
  const user = p.user === null || p.user === undefined ? "" : String(p.user);
  const name = String(p.name || "");
  // "irq/9-acpi", "napi/phy0-0", "kworker/3:1": small helpers inside Linux itself, not installed programs
  if (user === "root" && /^(irq|napi|kworker|ksoftirqd|rcu|kswapd|migration|khugepaged|kcompactd|jbd2|watchdog|cpuhp|idle_inject|kthreadd|oom_reaper)(?![a-z])|^k[a-z]+d\/|\/\d/.test(name)) return "root · part of Linux itself";
  if (/^\d+$/.test(user)) return "user " + user;       // a numbered account, usually inside a container
  return user;
}

/** The watched service a program belongs to, in the words of the settings file. Two programs can share one name. */
function partOf(p, services) {
  const svc = p.service && Array.isArray(services) ? services.find((s) => s && s.key === p.service) : null;
  return svc ? [svc.label, svc.what].filter(Boolean).join(" · ") : "";
}

/** Ranked bars for programs: one hue, largest first, value at the end of the row. Used here and in the detail views. */
export function procList(list, by, services) {
  const vals = list.map((p) => (by === "cpu" ? p.cpu_pct : p.mem)).map((v) => (isNum(v) ? v : 0));
  const top = Math.max(...vals, by === "cpu" ? 25 : 1);
  const ol = h("ol", { class: "procs" });
  list.forEach((p, i) => {
    const v = vals[i];
    const part = partOf(p, services);
    ol.append(h("li", { class: "proc" },
      h("span", { class: "proc-name" }, h("span", { class: "proc-cmd", text: p.name || "unnamed" }), whoRuns(p) ? h("span", { class: "proc-user", text: whoRuns(p) }) : null),
      h("span", { class: "proc-val", text: by === "cpu" ? (isNum(p.cpu_pct) ? num(p.cpu_pct, 1) + "%" : "no reading") : bytes(p.mem) || "no reading" }),
      part ? h("span", { class: "proc-part", text: part }) : null,
      h("span", { class: "proc-bar", "aria-hidden": "true" }, h("i", { style: { width: Math.max(0.5, (v / top) * 100).toFixed(1) + "%" } }))));
  });
  return ol;
}

// ---------------------------------------------------------------- the machine

function renderMachine(st) {
  const dl = $("#machine");
  const host = st.host || {};
  if (!changed(dl, [host.name, host.model, host.cpu_model, host.os, host.kernel, host.boot_ts, host.tz, st.version, Math.floor(minute() / 10)])) return;
  clear(dl);
  const now = nowS();
  const rows = [
    ["Name", host.name ? prettyHost(host.name) : null],
    ["Model", host.model],
    ["Processor", host.cpu_model],
    ["System", host.os],
    ["Kernel", host.kernel ? host.kernel + " (the core of the system)" : null],
    ["Awake since", isNum(host.boot_ts) ? `${dateLong(host.boot_ts)}, ${clock(host.boot_ts)}` : null],
    ["Its time zone", host.tz],
    ["Nadi", st.version ? "version " + st.version : null],
  ];
  let any = false;
  for (const [k, v] of rows) {
    if (!v) continue;
    any = true;
    dl.append(h("div", { class: "machine-row" }, h("dt", { text: k }), h("dd", { text: String(v) })));
  }
  if (!any) dl.append(h("p", { class: "row-empty", text: "The machine has not introduced itself yet." }));
  setText($("#machine-brief"), [host.name ? prettyHost(host.name) : null, host.model].filter(Boolean).join(" · "));
  void now;
}

// ---------------------------------------------------------------- wiring

export function initSections() {
  initRunning();
  const seg = $("#busy-seg");
  seg?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-busy]");
    if (!btn) return;
    busyBy = btn.dataset.busy;
    for (const b of $$("[data-busy]", seg)) b.setAttribute("aria-pressed", String(b === btn));
    if (lastState) renderBusy(lastState);
  });
  onActions(() => { if (lastState) renderServices(lastState); });      // a service's button got its answer
  onRun(() => { if (lastState) renderJobs(lastState); });             // Run now got its answer: the row turns at once
}

let lastState = null;

export function renderSections(st) {
  lastState = st;
  renderServices(st);
  renderContainers(st);          // 1.5 (running.js)
  renderDoors(st);
  renderJobs(st);
  renderUpdates(st);
  renderJournal(st);
  renderBusy(st);
  renderMachine(st);
  // the promise at the foot of the page says what is true for this Nadi (now: a moment of the past has no actions)
  if (st.rewound !== true) setText($("#foot-promise"), footPromise(st.actions));
  setText($("#foot-version"), st.version ? "Nadi " + st.version + "." : "");
}

export { ago };
