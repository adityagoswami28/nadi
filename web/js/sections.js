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
import { safeLink, footPromise } from "./actions.js";

const nowS = () => Date.now() / 1000;
const minute = () => Math.floor(Date.now() / 60000);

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
export function noteButton(cls, issueKeys, fallback, children) {
  const btn = h("button", { type: "button", class: cls, dataset: { noteKey: "row:" + issueKeys[0] } }, children, moreSign());
  bindNote(btn, () => {
    for (const key of issueKeys) {
      const model = issueModel(key, { more: false });
      if (model) return model;
    }
    return fallback ? { detail: null, since: null, next: null, selfHeals: null, issueKey: null, thread: null, more: null, ...fallback() } : null;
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

function renderServices(st) {
  const list = $("#services-list");
  const svcs = (Array.isArray(st.services) ? st.services : []).filter(Boolean);
  const okCount = svcs.filter((x) => x.ok === true).length;
  setText($("#services-count"), svcs.length ? `${okCount} of ${svcs.length} running` : "");
  $("#services-count").dataset.level = svcs.some((x) => x.ok !== true && !stopperOf(x)) ? "warn" : "ok";
  if (!changed(list, [svcs, minute()])) return;
  rebuild(list, () => {
    if (!svcs.length) {
      list.append(h("li", { class: "row row-empty", text: "No services are being watched. You can name some in the settings file, nadi.toml." }));
      return;
    }
    const now = nowS();
    for (const svc of svcs) {
      const ok = svc.ok === true;
      const stopper = stopperOf(svc);
      const lvl = ok ? "ok" : svc.ok === false && !stopper ? "warn" : "unknown";
      const name = svc.label || svc.key || "Unnamed";
      const meta = [];
      if (stopper) meta.push(`Stopped by ${stopper}` + (isNum(svc.since) ? ", " + when(svc.since, now) : ""));
      else if (isNum(svc.since)) meta.push((ok ? "For " : "Since ") + (ok ? duration(now - svc.since) : when(svc.since, now)));
      if (isNum(svc.mem)) meta.push(bytes(svc.mem) + " of memory");
      const key = svc.ok === false && !stopper && svc.key ? "service." + svc.key : null;
      const p = key ? "span" : "p";            // a button may only hold spans
      const parts = [
        h("span", { class: "row-status", "data-note-aim": !!key }, stopper ? icon("stop", "lvl lvl-unknown") : levelIcon(lvl)),
        h(key ? "span" : "div", { class: "row-main" },
          h(p, { class: "row-title" }, h("span", { class: "row-name", text: name }),
            h("span", { class: "pill pill-" + lvl, text: stopper && svc.state !== "deactivating" ? "Stopped" : stateWord(svc) })),
          svc.what ? h(p, { class: "row-what", text: svc.what }) : null,
          meta.length ? h(p, { class: "row-meta", text: meta.join(" · ") }) : null),
      ];
      if (!key) { list.append(h("li", { class: "row svc", dataset: { level: lvl } }, parts)); continue; }
      list.append(h("li", { class: "row svc has-note", id: rowId(key), dataset: { level: lvl } },
        noteButton("row-btn", [key], () => ({
          level: "warn", title: name + " is not running", detail: "It shows as " + stateWord(svc).toLowerCase() + ".",
          since: isNum(svc.since) ? svc.since : null, next: NOT_JUDGED,
        }), parts)));
    }
  });
}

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
  if (!changed(list, doors)) return;
  rebuild(list, () => {
    if (!doors.length) {
      list.append(h("li", { class: "door door-empty", text: "No ways in are being checked. You can name some in the settings file, nadi.toml." }));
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
      if (!key) { list.append(h("li", { class: "door", dataset: { level: lvl } }, parts)); continue; }
      list.append(h("li", { class: "door has-note", id: rowId(key), dataset: { level: lvl } },
        noteButton("door-btn", [key], () => ({
          level: "crit", title: name + " is closed", detail: d.detail || null, next: NOT_JUDGED,
        }), parts)));
    }
  });
}

// ---------------------------------------------------------------- night shift

function renderJobs(st) {
  const list = $("#jobs-list");
  const jobs = (Array.isArray(st.jobs) ? st.jobs : []).filter(Boolean);
  // a job is overdue only by the verdict's word (the row itself does not know how old is too old)
  const stale = jobs.filter((j) => j.key && hasIssue(st, `job.${j.key}.stale`)).map((j) => j.key);
  if (!changed(list, [jobs, minute(), stale])) return;
  rebuild(list, () => {
    if (!jobs.length) {
      list.append(h("li", { class: "row row-empty", text: "No scheduled jobs are being watched. You can name some in the settings file, nadi.toml." }));
      return;
    }
    const now = nowS();
    for (const j of jobs) {
      const ran = isNum(j.last_ts);
      const failed = j.last_ok === false, overdue = stale.includes(j.key);
      const lvl = failed || overdue ? "watch" : j.last_ok === true ? "ok" : "unknown";
      const name = j.label || j.key || "Job";
      const lastWord = j.last_ok === true ? "Went well" : failed ? "Failed" : ran ? "Ran" : "Has not run yet";
      const lastText = ran ? `${lastWord}, ${when(j.last_ts, now)}` : lastWord;
      const nextText = isNum(j.next_ts) ? (j.next_ts < now ? "Due now" : `Next ${when(j.next_ts, now)}`) : "No next run set";
      let pos = null;
      if (ran && isNum(j.next_ts) && j.next_ts > j.last_ts) pos = Math.max(4, Math.min(96, ((now - j.last_ts) / (j.next_ts - j.last_ts)) * 100));
      const keys = j.key ? [failed ? `job.${j.key}` : null, overdue ? `job.${j.key}.stale` : null].filter(Boolean) : [];
      const noted = keys.length > 0;
      const p = noted ? "span" : "p", div = noted ? "span" : "div";
      const main = h(div, { class: "row-main" },
        h(p, { class: "row-title" }, h("span", { class: "row-name", text: name })),
        j.what ? h(p, { class: "row-what", text: j.what }) : null,
        h(div, { class: "job-line", "aria-hidden": "true" },
          h("span", { class: "job-end job-last", "data-note-aim": noted }, levelIcon(lvl)),
          h("span", { class: "job-track" }, pos === null ? null : h("i", { class: "job-now", style: { left: pos.toFixed(1) + "%" } })),
          h("span", { class: "job-end job-next" }, icon("clock"))),
        h(div, { class: "job-labels" },
          h("span", { class: "job-label-last", text: lastText }),
          h("span", { class: "job-label-next", text: nextText })));
      if (!noted) { list.append(h("li", { class: "row job", dataset: { level: lvl } }, main)); continue; }
      list.append(h("li", { class: "row job has-note", id: rowId(keys[0]), dataset: { level: lvl } },
        noteButton("row-btn", keys, failed ? () => ({
          level: "watch", title: name + " failed",
          detail: ran ? `Its last run, ${when(j.last_ts, now)}, did not finish well` : "Its last run did not finish well",
          since: ran ? j.last_ts : null,
          next: isNum(j.next_ts) && j.next_ts > now ? `It runs again ${when(j.next_ts, now)}.` : null,
        }) : null, main)));
    }
  });
}

function renderUpdates(st) {
  const box = $("#updates");
  const u = st.updates || null;
  if (!changed(box, [u, minute()])) return;
  rebuild(box, () => fillUpdates(box, u));
}

function fillUpdates(box, u) {
  const now = nowS();
  box.classList.remove("has-note");
  if (!u || (!isNum(u.pending) && u.reboot_required == null)) {
    box.dataset.level = "unknown";
    box.append(h("span", { class: "row-status" }, levelIcon("unknown")),
      h("div", { class: "row-main" }, h("p", { class: "row-title", text: "Updates" }), h("p", { class: "row-what", text: "No reading on updates yet." })));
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

let journalOpen = false;
const JOURNAL_SHORT = 7;
const LEVEL_SAY = { good: "Good news", watch: "Worth a look", warn: "Warning", crit: "Serious" };

function renderJournal(st) {
  const box = $("#journal");
  const events = (Array.isArray(st.events) ? st.events : []).filter((e) => e && isNum(e.ts));
  if (!changed(box, [events, journalOpen, dayDiff(nowS(), 0)])) return;
  clear(box);
  if (!events.length) {
    box.append(h("p", { class: "journal-empty", text: "Nothing written yet. A quiet page is a good page." }));
    return;
  }
  const now = nowS();
  const shown = journalOpen ? events : events.slice(0, JOURNAL_SHORT);
  let dayKey = null, ol = null;
  for (const e of shown) {
    const key = dayDiff(e.ts, now);
    if (key !== dayKey) {
      dayKey = key;
      box.append(h("h3", { class: "journal-day", text: dayHeading(e.ts, now) }));
      ol = h("ol", { class: "journal-list" });
      box.append(ol);
    }
    const lvl = ["good", "watch", "warn", "crit"].includes(e.level) ? e.level : "info";
    const kind = hasIcon(e.kind) ? e.kind : "nadi";
    ol.append(h("li", { class: "entry", dataset: { level: lvl } },
      h("time", { class: "entry-time", datetime: new Date(e.ts * 1000).toISOString(), text: clock(e.ts) }),
      h("span", { class: "entry-dot" }, icon(kind)),
      h("div", { class: "entry-text" },
        h("p", { class: "entry-title" },
          h("span", { text: e.title || "Something happened" }),
          lvl !== "info" ? h("span", { class: "entry-level" }, levelIcon(lvl === "good" ? "good" : lvl), h("span", { class: "sr-only", text: LEVEL_SAY[lvl] })) : null),
        e.detail ? h("p", { class: "entry-detail", text: e.detail }) : null,
        // an entry may carry an address of its own: the thread of the agent that was asked
        safeLink(e.link) ? h("a", { class: "entry-link", href: safeLink(e.link), target: "_blank", rel: "noopener noreferrer" },
          h("span", { text: e.kind === "agent" ? "Open the thread" : "Open the link" }), icon("out")) : null)));
  }
  if (events.length > JOURNAL_SHORT) {
    box.append(h("button", {
      type: "button", class: "text-btn journal-more", "aria-expanded": String(journalOpen),
      text: journalOpen ? "Show fewer entries" : `Show all ${events.length} entries`,
      onclick: () => { journalOpen = !journalOpen; renderJournal(st); },
    }));
  }
}

// ---------------------------------------------------------------- busy right now

let busyBy = "cpu";

function renderBusy(st) {
  const box = $("#busy");
  const procs = st.procs || {};
  const list = (Array.isArray(busyBy === "cpu" ? procs.by_cpu : procs.by_mem) ? (busyBy === "cpu" ? procs.by_cpu : procs.by_mem) : [])
    .filter(Boolean).slice(0, 6);
  if (!changed(box, [list, busyBy, procs.count])) return;
  clear(box);
  if (!list.length) {
    box.append(h("p", { class: "row-empty", text: "No list of programs right now." }));
    return;
  }
  box.append(procList(list, busyBy));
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

/** Ranked bars for programs: one hue, largest first, value at the end of the row. Used here and in the detail views. */
export function procList(list, by) {
  const vals = list.map((p) => (by === "cpu" ? p.cpu_pct : p.mem)).map((v) => (isNum(v) ? v : 0));
  const top = Math.max(...vals, by === "cpu" ? 25 : 1);
  const ol = h("ol", { class: "procs" });
  list.forEach((p, i) => {
    const v = vals[i];
    ol.append(h("li", { class: "proc" },
      h("span", { class: "proc-name" }, h("span", { class: "proc-cmd", text: p.name || "unnamed" }), whoRuns(p) ? h("span", { class: "proc-user", text: whoRuns(p) }) : null),
      h("span", { class: "proc-val", text: by === "cpu" ? (isNum(p.cpu_pct) ? num(p.cpu_pct, 1) + "%" : "no reading") : bytes(p.mem) || "no reading" }),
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
  void now;
}

// ---------------------------------------------------------------- wiring

export function initSections() {
  const seg = $("#busy-seg");
  seg?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-busy]");
    if (!btn) return;
    busyBy = btn.dataset.busy;
    for (const b of $$("[data-busy]", seg)) b.setAttribute("aria-pressed", String(b === btn));
    if (lastState) renderBusy(lastState);
  });
}

let lastState = null;

export function renderSections(st) {
  lastState = st;
  renderServices(st);
  renderDoors(st);
  renderJobs(st);
  renderUpdates(st);
  renderJournal(st);
  renderBusy(st);
  renderMachine(st);
  // the promise at the foot of the page says what is true for this Nadi
  setText($("#foot-promise"), footPromise(st.actions));
  setText($("#foot-version"), st.version ? "Nadi " + st.version + "." : "");
}

export { ago };
