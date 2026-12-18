// Nadi: the next quiet time for a restart, in words (API.md "The next quiet time for a restart").
// machine.js draws them on the server card. Nothing here touches the page.
//
// The window was worked out a while ago, and the page stays open: so whether it is ahead, open or over
// is read from the clock each time, never from `state` alone. The clock can end a good time, it can never
// begin one: "Good time" needs a fresh `state: "now"` from the server itself. It only advises.

import { isNum, num, clock, ahead, until, span } from "./format.js";

const OLD_S = 15 * 60;              // worked out longer ago than this: it says nothing about now
const FRESH_S = 6 * 60;             // the server looks every 2 minutes: after three missed looks it did not say so "just now"
const EARLY_S = 10;                 // worked out this far in the future: the server's clock was set back
const SILENT = "The server does not answer now, so Nadi does not know what a restart would interrupt.";

const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);
const rows = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x === "object") : []);

/** A job's name in the middle of a sentence: "A Hermes job" is our own phrase, "Nightly backup" is a name. */
const inside = (label) => label.replace(/^A (?=\S)/, "a ");
const nameOf = (job) => inside(text(job.label) || "A job");

/** "a Hermes job", "a Hermes job and Nightly backup", "a Hermes job and 3 more". */
function listed(names) {
  if (names.length < 3) return names.join(" and ");
  return `${names[0]} and ${num(names.length - 1)} more`;
}

const isOld = (win, now) => !isNum(win.ts) || now - win.ts > OLD_S || win.ts - now > EARLY_S;

/** What could not be read, in one sentence. Null when everything was. */
function unreadWords(win) {
  if (win.complete === true) return null;
  const gone = rows(win.sources).filter((s) => s.state === "partial" || s.state === "unread");
  if (gone.length === 1) return text(gone[0].say) || `${text(gone[0].label) || "One place"} could not be read in full.`;
  const names = gone.map((s) => text(s.label)).filter(Boolean);
  return names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)} could not be read in full.`
    : "Nadi could not read everything that is planned.";
}

/**
 * The window as it stands at `now` (the server's clock). `heard` is false while the server does not
 * answer: the page then says what it last heard, and never that now is a good time. `certain` is false
 * while the page cannot tell how long ago the server spoke (sinceHeard in store.js): then it only "looks" quiet.
 *
 *   { mark, head, notes, ask }   mark: the icon; head: the one line; notes: quieter lines under it;
 *                                ask: what a restart would interrupt, for the question. Null only with
 *                                     the mark "ok", the one answer without a doubt
 *
 * Null when the server sends no window at all.
 */
export function quietWords(win, now, heard = true, certain = true) {
  if (!win || typeof win !== "object") return null;
  const start = isNum(win.start) ? win.start : null, end = isNum(win.end) ? win.end : null;
  const planned = (win.state === "now" || win.state === "later") && start !== null;
  const old = isOld(win, now);

  if (!heard && (old || !planned)) {
    return { mark: "unknown", head: "The next quiet time shows here once the server answers.", notes: [], ask: SILENT };
  }
  if (old || (!planned && win.state !== "none")) {
    return { mark: "unknown", head: "Nadi could not read what is planned.", notes: [],
      ask: "Nadi could not read what is planned, so a restart may interrupt a job." };
  }

  const unread = unreadWords(win);
  const busy = rows(win.busy);
  const running = busy.length ? `${listed(busy.map(nameOf))} ${busy.length > 1 ? "are" : "is"} running` : null;
  const stops = busy.length ? `A restart now would interrupt ${listed(busy.map(nameOf))}.` : null;

  if (win.state === "none") {
    return { mark: "clock", head: "No quiet time in the next 2 days", notes: [running && `Now: ${running}`, unread],
      ask: stops || "A restart now may interrupt a job, and no quiet time is coming in the next 2 days." };
  }

  const next = win.next && typeof win.next === "object" ? win.next : null;
  const waits = now < start, over = end !== null && now >= end;
  const stretch = end !== null ? span(start, end, now) : null;
  const from = ahead(start, now);

  if (!heard) {
    return { mark: "unknown", ask: SILENT, notes: [unread],
      head: over ? "The next quiet time shows here once the server answers."
        : `Last heard: quiet ${!waits && end !== null ? "until " + until(end, now, now) : stretch ? "from " + stretch : "from " + from}` };
  }
  if (over) {
    return { mark: "clock", head: "The quiet time is over", notes: ["Nadi is looking for the next one", unread],
      ask: next ? `A restart now may interrupt ${nameOf(next)}.` : "A restart now may interrupt a job." };
  }
  if (waits) {
    // `before` may have started since the server looked: then it is running, as far as anyone can tell
    const first = win.before && typeof win.before === "object" && isNum(win.before.ts) ? win.before : null;
    const due = first && first.ts > now ? until(first.ts, now, now) : null;
    const inTheWay = !first ? "a job is due soon" : !due ? `${nameOf(first)} is due now`
      : nameOf(first) + (due === clock(first.ts) ? ` at ${due}` : `, ${due}`);
    return { mark: "clock",
      head: (unread ? "Looks quiet from " : "Next quiet time: ") + (stretch || (unread ? from : "from " + from)),
      notes: [`Before that: ${running || inTheWay}`, end === null && (unread ? "Nadi found no other job in the next 2 days" : "No other job is planned in the next 2 days"), unread],
      ask: stops || `A restart now may interrupt ${first ? `${nameOf(first)}${due ? ", due " + (due === clock(first.ts) ? "at " + due : due) : ""}` : "a job that is due soon"}.` };
  }

  // Open by the clock. Where a job was running, its end was a guess, and a time that was still ahead was a
  // forecast: until the server has looked again and found nothing in the way, it only "looks" quiet.
  const still = win.state === "now" ? running : null;
  if (still) {
    return { mark: "clock", head: `Not yet: ${still}`, notes: [unread], ask: stops };
  }
  const looked = win.state === "now" && certain && now - win.ts <= FRESH_S;
  const sure = looked && !unread && !busy.length;
  const due = isNum(next?.ts) && clock(next.ts) !== clock(end) ? until(next.ts, now, now) : null;
  const then = !next ? null : `Then: ${nameOf(next)}` + (!due ? "" : due === clock(next.ts) ? ` at ${due}` : `, ${due}`);
  return { mark: sure ? "ok" : "clock",
    head: (sure ? "Good time to restart: now" : "Looks quiet: now") + (end !== null ? ` until ${until(end, now, now)}` : ""),
    notes: [busy.length > 0 && `${busy.length > 1 ? "The running jobs" : text(busy[0].label) || "A job"} should be done by now`,
      !busy.length && !looked && "Nadi has not looked again yet",
      end === null ? (unread ? "Nadi found no job in the next 2 days" : "No job is planned in the next 2 days") : then, unread],
    ask: sure ? null : busy.length ? `A restart now may interrupt ${listed(busy.map(nameOf))}.`
      : `${unread ? "Nadi could not read everything that is planned" : "Nadi has not looked again yet"}, so a restart may interrupt a job.` };
}

/**
 * "What was checked": { rows: [{ label, say }], absent, frequent }, or null when there is nothing to tell
 * or it was checked too long ago. `say` is the count, what could not be read, or both.
 */
export function checkedWords(win, now) {
  const all = rows(win?.sources);
  if (!all.length || isOld(win, now)) return null;
  const count = (n) => (!isNum(n) || n <= 0 ? "no jobs" : `${num(n)} job${n === 1 ? "" : "s"}`);
  const left = all.reduce((n, s) => n + (isNum(s.frequent) ? s.frequent : 0), 0);
  return {
    rows: all.filter((s) => s.state !== "absent").map((s) => {
      const lost = s.state === "ok" ? null : text(s.say) || (s.state === "partial" ? "Not all of it could be read." : "Could not be read.");
      // the server's sentence names the place itself ("T3 Code's tasks could not be read.")
      const label = s.state !== "ok" && s.state !== "partial" && text(s.say) ? null : text(s.label) || "Another place";
      return { label, say: !lost ? count(s.jobs) : s.state === "partial" ? `${count(s.jobs)}. ${lost}` : lost };
    }),
    absent: all.filter((s) => s.state === "absent").map((s) => text(s.label)).filter(Boolean),
    frequent: left > 0
      ? `${num(left)} job${left === 1 ? " that runs" : "s that run"} every 30 minutes or more often ${left === 1 ? "is" : "are"} not counted.`
      : "Jobs that run every 30 minutes or more often are not counted.",
  };
}
