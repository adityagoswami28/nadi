// Nadi: Run now. Starts one scheduled job at once (POST /api/act/job, API.md "Run now"), and
// says how that goes: in the job's note (the button, the press under way, what came of it) and
// in its row of the night shift (running, who started it and when, and how it went).
//
// The note shows the job's part through fillJobPart(); sections.js asks runLine() for the line
// under a row. Everything here reads the job it is given, never the live state, so a page that
// shows the past draws the past. Every button carries data-act (Rewind hides them).

import { h, reducedMotion } from "./dom.js";
import { isNum, clock, duration } from "./format.js";
import { icon, levelIcon } from "./icons.js";
import { me, postAction, askWho } from "./actions.js";
import { past } from "./store.js";

const listeners = new Set();

/** Be told when a press for a job changes (it starts, gets its answer). Returns a function that stops it. */
export function onRun(fn) { listeners.add(fn); return () => listeners.delete(fn); }

function tell() {
  for (const fn of listeners) {
    try { fn(); } catch (err) { console.error("[nadi] run-now listener failed", err); }
  }
}

const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

/** "Asha", or "someone" when Nadi had no name for who pressed. */
export function whoOf(name) {
  const who = text(name);
  return !who ? null : who === "Someone" ? "someone" : who;
}

// ---------------------------------------------------------------- the logs (web/js/logs.js, the Logs part)

/**
 * Open the logs panel for one thing: { kind: "job", key } or { kind: "upgrade" }. logs.js is
 * loaded only when asked, so this page works before the logs part is in. Resolves to null, or to
 * a sentence when the panel could not be opened.
 */
export async function seeLogs(target) {
  try {
    const mod = await import("./logs.js");
    if (typeof mod.openLogs !== "function") throw new Error("logs.js has no openLogs");
    mod.openLogs(target);
    return null;
  } catch (err) {
    console.warn("[nadi] the logs could not be opened", err);
    return "The logs cannot be shown on this page yet.";
  }
}

// ---------------------------------------------------------------- pressing Run now

const SAY = {
  403: "This device is not allowed to start jobs here.",
  404: "This job can no longer be started from here.",
  405: "This Nadi is not set up to start jobs.",
  429: "Another press is still under way. Try again in a moment.",
  503: "No job here can be started from the page. That is switched on in the settings file.",
  other: "That did not work. Nadi's log on the server says why.",
  network: "The server did not answer. The row shows whether the job started.",
  slow: "This is taking long. The row shows whether the job started.",
};
const HOLD_MS = 40000;          // how long the server's answer outweighs an older reading still on its way

const presses = new Map();      // job key -> { phase: "working" | "failed" | "said", say }
const holds = new Map();        // job key -> { job, at }: the job as the server answered, until a reading agrees

/** What was pressed for this job and how it went, or null. */
export function runState(key) { return presses.get(key) || null; }

/** Forget a failed try or a sentence once its note closes. */
export function forgetRun(key) {
  const p = presses.get(key);
  if (p && p.phase !== "working") presses.delete(key);
}

/**
 * The jobs of a reading, with what the server just answered laid over a job the reading does
 * not show as running yet. A moment from the past (it has `at`) is left as it was.
 */
export function withRunHolds(jobs, st) {
  if (!holds.size || !Array.isArray(jobs) || (st && st.at != null)) return jobs;
  return jobs.map((j) => {
    const hold = j && holds.get(j.key);
    if (!hold) return j;
    const agrees = j.running === hold.job.running && j.started_by === hold.job.started_by;
    if (agrees || j.last_ts !== hold.job.last_ts || Date.now() - hold.at > HOLD_MS) {
      holds.delete(j.key);
      return j;
    }
    return hold.job;
  });
}

/** Start one job now. A second press while one is under way does nothing. */
export async function runNow(key, name) {
  if (past.on || presses.get(key)?.phase === "working") return;      // the past cannot be pressed
  presses.set(key, { phase: "working", say: null });
  tell();
  const res = await postAction("/api/act/job", { job: key, do: "run" }, 40000);
  const body = res.body;
  if (res.ok && body?.ok === true) {
    const job = body.job && typeof body.job === "object" && body.job.key === key ? body.job : null;
    if (job) holds.set(key, { job, at: Date.now() });
    // "already running": nothing was started, and the note shows since when from the job itself
    presses.delete(key);
  } else {
    let say;
    if (res.failed) say = SAY[res.failed];
    else if (body?.error === "no-permission") {
      say = `The server does not let Nadi start ${name || "this job"} yet. Run ./deploy.sh root-setup to allow it.`;
    } else say = text(body?.say) || SAY[res.status] || SAY.other;
    presses.set(key, { phase: "failed", say: say.slice(0, 300) });
    if (body?.error === "not-allowed") askWho();          // who may act has changed since we asked
  }
  tell();
}

// ---------------------------------------------------------------- the row's line

const ENDED_SHOWN_S = 3600;     // a run started from here is told under its row for an hour after it ended

/**
 * The run that is going on, or the one just started from here that ended, in words:
 * { kind: "running" | "ended", ok, words } or null.
 */
export function runWords(j, now = Date.now() / 1000) {
  if (!j) return null;
  const who = whoOf(j.started_by);
  // a minute of the past keeps that it ran, not who started it nor when: say no more than that
  if (j.running === true && past.on) return { kind: "running", ok: null, words: "Running then." };
  if (j.running === true) {
    const at = isNum(j.running_since) ? clock(j.running_since) : null;
    const by = who ? `Started by ${who}` : "Started by its timer";
    return { kind: "running", ok: null, words: `Running. ${by}${at ? " at " + at : ""}.` };
  }
  if (who && isNum(j.last_ts) && now - j.last_ts < ENDED_SHOWN_S && j.last_ok !== null && j.last_ok !== undefined) {
    const how = j.last_ok === true ? "It went well" : "It failed";
    return { kind: "ended", ok: j.last_ok === true, words: `Started by ${who}. ${how}, ${clock(j.last_ts)}.` };
  }
  return null;
}

/** The line under a job's row in the night shift, or null. */
export function runLine(j, now) {
  const run = runWords(j, now);
  if (!run) return null;
  const mark = run.kind === "running" ? h("i", { class: "run-dot", "aria-hidden": "true" }) : levelIcon(run.ok ? "ok" : "watch");
  return h("p", { class: "lane-run", dataset: { run: run.kind } }, mark, h("span", { text: run.words }));
}

/** The note of a job that is running and has no issue: what it is, and since when. */
export function runningModel(j, name) {
  return {
    level: "info", kicker: "Running", title: name,
    detail: text(j.what) ? text(j.what).replace(/[.!?…]?$/, ".") : null,
    since: null, next: null, selfHeals: null, issueKey: null, thread: null, more: null,
  };
}

// ---------------------------------------------------------------- the job's part of the note

/**
 * Fill the job's part of the note (`box`) from the note's model: m.job is the job as the row
 * knows it, m.jobsOn whether this Nadi starts jobs at all. (Its "See the logs" is note.js's own.)
 * ctx: { pin, turn, focusCard }, from note.js. Returns true when the part changed shape.
 */
export function fillJobPart(box, m, ctx) {
  const j = m?.job || null;
  const key = j ? text(j.key) : null;
  if (!key) {
    if (box.dataset.sig) { box.dataset.sig = ""; box.replaceChildren(); }
    box.hidden = true;
    return false;
  }
  const name = text(j.label) || key;
  // a note of the past (Rewind) holds the job as it was then: no press of now, no button
  const then = past.on;
  const press = then ? null : presses.get(key) || null;
  const working = press?.phase === "working";
  const running = j.running === true;
  const may = !then && m.jobsOn === true && me.can_act === true;
  const offer = may && !working && !running && j.can_run === true;
  const failed = !working && press?.phase === "failed" ? press.say : null;
  const who = whoOf(j.started_by);
  const ended = !running && who && isNum(j.last_ts) && (j.last_ok === true || j.last_ok === false);
  const minute = Math.floor(Date.now() / 60000);
  // "See the logs" of a job is note.js's own (it opens up to the minute shown in the past)

  const sig = working || running || offer || failed || ended
    ? JSON.stringify([key, name, then, working, running, j.running_since, who, offer, failed, ended && j.last_ts, j.last_ok, !!m.issueKey, running && !then && minute])
    : "";
  if (box.dataset.sig === sig) return false;
  const fresh = !!box.dataset.sig && !!sig;
  const hadFocus = box.contains(document.activeElement);
  box.dataset.sig = sig;
  box.hidden = !sig;

  const parts = [];
  if (working) {
    parts.push(h("p", { class: "svc-busy" }, h("i", { class: "ask-dot", "aria-hidden": "true" }), h("span", { text: `Starting ${name}…` })));
  } else if (running) {
    // already running: since when, and no button
    const since = isNum(j.running_since) ? j.running_since : null;
    const by = who ? `started by ${who}` : "started by its timer";
    const so = since && !then ? Date.now() / 1000 - since : 0;
    // the past keeps only that it was running (not since when, nor who started it)
    parts.push(h("p", { class: "job-run" }, h("i", { class: "run-dot", "aria-hidden": "true" }),
      h("span", { text: then ? "It was running at that minute." : (since ? `Running since ${clock(since)}, ${by}.` : `Running now, ${by}.`) +
        (so >= 60 ? ` ${duration(so)} so far.` : "") })));
  } else if (ended) {
    // how it went is the note's own words above; this says whose run it was
    parts.push(h("p", { class: "job-run" }, icon("person"),
      h("span", { text: `${who[0].toUpperCase() + who.slice(1)} started this run from here.` })));
  }
  const btns = [];
  if (offer) {
    const run = h("button", { type: "button", class: "svc-btn" + (m.issueKey ? "" : " is-main"), dataset: { act: "run" } },
      icon("start"), h("span", { text: "Run now" }));
    run.addEventListener("click", () => { ctx.pin(); forgetRun(key); runNow(key, name); });
    btns.push(run);
  }
  if (btns.length) parts.push(h("div", { class: "svc-btns" }, btns));
  if (failed) {
    parts.push(h("p", { class: "act-line", dataset: { kind: "fail" } },
      h("span", { class: "act-line-icon", "aria-hidden": "true" }, icon("warn")), h("span", { text: failed })));
  }
  box.replaceChildren(...parts);
  box.classList.remove("is-arriving");
  if (!fresh) return false;
  if (!reducedMotion()) {
    void box.offsetWidth;
    box.classList.add("is-arriving");
  }
  // the pressed button is gone: the focus goes to the note, so a held Enter key presses nothing else
  if (hadFocus && !box.contains(document.activeElement)) ctx.focusCard();
  return true;
}
