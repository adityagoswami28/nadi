// Nadi: the Running room's 1.5 parts. See API.md "Open", "Services Nadi found by itself" and
// "Containers", and docs/design.md.
//
//   - Open: one link to a thing's own page, in a new tab. The note shows the address's host, says
//     when the page will not answer (the thing is down) and when the page is open to the internet.
//   - Services Nadi found by itself: their notes say so and offer "Watch it", which adds one to the
//     settings on the server, with the way back. Where that is off, or not for this visitor, the note
//     has the lines to paste, a Copy button and where the file is. sections.js draws their lamps.
//   - Containers: one row each, its note holds Restart behind a question.
//
// Every renderer here works only from the reading it is given (st), so Rewind can hand it a reading
// from the past. Everything a person can press carries data-act, so Rewind can put it away.

import { $, h, setText, changed } from "./dom.js";
import { isNum, bytes, duration, ago, when } from "./format.js";
import { icon, levelIcon } from "./icons.js";
import { bindNote, noteTurn, renameNote, rowId } from "./note.js";
import { me, onActions, postAction, askWho, safeLink, watchState, watchService, forgetWatch } from "./actions.js";
import { copyText } from "./dom.js";
import { rebuild } from "./sections.js";
import { past, on, state } from "./store.js";

const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);
const nowS = () => Date.now() / 1000;
/** The time a part is drawn at: now, or the middle of the minute of the past the page shows (Rewind). */
const timeOf = (st) => (st?.rewound === true && isNum(st.at) ? st.at + 30 : nowS());
const minute = () => Math.floor(Date.now() / 60000);
const sentence = (t) => { const s = String(t).trim(); return /[.!?]$/.test(s) ? s : s + "."; };
const capital = (t) => t[0].toUpperCase() + t.slice(1);
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const moreSign = () => h("span", { class: "more-sign", "aria-hidden": "true" }, icon("chevron"));

// ---------------------------------------------------------------- Open

/** An `open` of the API made safe to use: { url, host, public }, or null. */
export function openOf(o) {
  const url = o && typeof o === "object" ? safeLink(o.url) : null;
  if (!url) return null;
  let host = url;
  try { const u = new URL(url); host = u.host + (u.pathname !== "/" ? u.pathname : ""); } catch { /* keep the address */ }
  return { url, host, public: o.public === true };
}

/**
 * The small "Open" link that stands on a row or a tile: a new tab, never the address of this page.
 * `down`: the thing is not running, so the page will not answer (said to a screen reader here, and
 * in words in the note).
 */
export function openLink(open, name, { cls = "open-link", down = false } = {}) {
  if (!open) return null;
  return h("a", {
    class: cls, href: open.url, target: "_blank", rel: "noopener", "data-act": "open",
    "aria-label": `Open ${name}` + (down ? `, it will not answer while it is ${down === true ? "stopped" : down}` : "") + (open.public ? ", open to the internet" : ""),
  }, h("span", { text: "Open" }), icon(open.public ? "globe" : "out"));
}

/**
 * The Open part of a note: the link, quiet, and under it the host it leads to and the plain words
 * that go with it. The note puts them in its quiet row, beside "See the logs" (data-place).
 */
function openPart(open, name, down, what = "stopped") {
  if (!open) return [];
  const say = (mark, words, cls = "") => h("p", { class: "note-open-say" + cls, dataset: { place: "quiet-say" } }, icon(mark), words);
  const lines = [say("out", h("span", { class: "note-open-host", text: open.host }))];
  if (down) lines.push(say("info", h("span", { text: `The page will not answer while it is ${what}.` })));
  if (open.public) lines.push(say("globe", h("span", { text: "This page is open to the whole internet, not only to your own devices." })));
  return [h("a", {
    class: "svc-btn note-open", href: open.url, target: "_blank", rel: "noopener", "data-act": "open", dataset: { place: "quiet" },
    "aria-label": `Open ${name} in a new tab, at ${open.host}`,
  }, icon("out"), h("span", { text: "Open" })), ...lines];
}

/** A note's extra part for anything with an Open link and nothing else to offer (a watched service, a door). */
export function openExtra(o, name, down, what) {
  const open = openOf(o);
  if (!open) return null;
  return { sig: JSON.stringify(["open", open, !!down, what || ""]), build: () => openPart(open, name, !!down, what) };
}

// ---------------------------------------------------------------- services Nadi found by itself

/** A TOML basic string: the description is someone else's text, so every quote and backslash is escaped. */
function tomlString(v) {
  return '"' + String(v).replace(/[\\"]/g, (c) => "\\" + c)
    .replace(/[\u0000-\u001f\u007f]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0")) + '"';
}

/** The [[services]] lines that would name a found service in nadi.toml, with its unit filled in. */
export function pasteLines(svc) {
  const stem = String(svc.key || "").replace(/^auto\./, "") || String(svc.unit || "service").replace(/\.service$/, "");
  let key = stem.replace(/[^A-Za-z0-9_.-]+/g, "-") || "service";
  // a key in the settings may not start with "auto." (config.py keeps that for found ones): a unit
  // named auto.something is offered as found-auto.something
  if (/^auto\./i.test(key)) key = "found-" + key;
  key = key.slice(0, 64);
  const rows = [["key", key], ["label", text(svc.label) || key], ["what", text(svc.what)], ["scope", "user"], ["unit", text(svc.unit) || stem + ".service"]]
    .filter(([, v]) => v);
  return "[[services]]\n" + rows.map(([k, v]) => `${k.padEnd(5)} = ${tomlString(v)}`).join("\n");
}

const COPIED_MS = 2400;

function pastePart(svc, api) {
  const lines = pasteLines(svc);
  const code = h("pre", { class: "paste-lines", tabindex: "-1" }, h("code", { text: lines }));
  const face = (k, mark, words) => h("span", { class: "share-face", "aria-hidden": "true", dataset: { for: k } }, icon(mark), h("span", { text: words }));
  const btn = h("button", { type: "button", class: "svc-btn paste-copy", "data-act": "copy", "aria-label": "Copy the lines", dataset: { face: "copy" } },
    face("copy", "copy", "Copy"), face("copied", "good", "Copied"));
  const fail = h("p", { class: "act-line", dataset: { kind: "fail" }, hidden: true },
    h("span", { class: "act-line-icon", "aria-hidden": "true" }, icon("warn")),
    h("span", { text: "This browser did not allow the copy. The lines are selected: copy them by hand." }));
  const said = h("span", { class: "sr-only", "aria-live": "polite" });
  let timer = 0;
  btn.addEventListener("click", async () => {
    api.pin();
    const done = await copyText(lines);
    clearTimeout(timer);
    fail.hidden = done;
    btn.dataset.face = done ? "copied" : "copy";
    said.textContent = "";
    setTimeout(() => { said.textContent = done ? "Copied" : fail.textContent; }, 60);
    if (done) timer = setTimeout(() => { btn.dataset.face = "copy"; }, COPIED_MS);
    else getSelection()?.selectAllChildren(code);
  });
  const file = text(state.discover?.file);
  return [
    h("p", { class: "paste-say" }, "To watch it, add these lines to the settings file on the server, ",
      h("code", { class: "paste-file", text: file || "nadi.toml" }), ", under the last [[services]] block. Then restart Nadi."),
    code, h("div", { class: "svc-btns" }, btn), fail, said,
  ];
}

// ---- Watch it: one press puts it in the settings, one press takes it back

const mayWatch = () => state.actions?.watch === true && me.can_act === true;
const press = (svc, verb) => watchService(svc, verb, (from, to) => renameNote("row:service." + from, "row:service." + to));

const busyLine = (words) => h("p", { class: "svc-busy" }, h("i", { class: "ask-dot", "aria-hidden": "true" }), h("span", { text: words }));
const failLine = (words) => h("p", { class: "act-line", dataset: { kind: "fail" } },
  h("span", { class: "act-line-icon", "aria-hidden": "true" }, icon("warn")), h("span", { text: words }));

function watchButton(svc, verb, words, mark, api, { cls = "", quiet = false } = {}) {
  const btn = h("button", { type: "button", class: "svc-btn" + cls, dataset: { act: "watch", ...(quiet ? { place: "quiet" } : {}) } }, icon(mark), h("span", { text: words }));
  btn.addEventListener("click", () => { api.pin(); press(svc, verb); });
  return btn;
}

/** What a press gives, in one line: "… You also get Start, Stop and Restart here." */
function watchPromise() {
  const words = (Array.isArray(state.discover?.buttons) ? state.discover.buttons : []).filter((w) => ["start", "stop", "restart"].includes(w))
    .map((w) => w[0].toUpperCase() + w.slice(1));
  const list = words.length > 1 ? words.slice(0, -1).join(", ") + " and " + words.at(-1) : words[0];
  return "Nadi adds it to its settings and raises an alarm when it goes down." + (list ? ` You also get ${list} here.` : "");
}

/** The part of a found service's note that gets it watched. */
function adoptPart(svc, api) {
  const act = watchState(svc.unit);
  if (act?.phase === "working") return [busyLine(act.verb === "add" ? "Adding it to the settings…" : "Taking it out of the settings…")];
  if (svc.watch !== "add" || !mayWatch()) return pastePart(svc, api);
  const failed = act?.phase === "failed";
  return [
    h("div", { class: "svc-btns" }, watchButton(svc, "add", failed ? "Try again" : "Watch it", "watch", api, { cls: " is-main" })),
    ...(failed ? [failLine(act.say), ...pastePart(svc, api)] : [h("p", { class: "act-line", dataset: { kind: "plain" } }, h("span", { text: watchPromise() }))]),
  ];
}

/** A watched service's extra part: Open, and for one that was added from the page the way back. */
export function watchedExtra(svc, name, ok) {
  const open = openOf(svc.open), act = watchState(svc.unit);
  const back = svc.watch === "remove" && mayWatch();
  if (!open && !back && !act) return null;
  return {
    sig: JSON.stringify(["watched", svc.key, open, ok, back, act]),
    closed: () => forgetWatch(svc.unit),
    build: (api) => {
      const parts = openPart(open, name, !ok);
      if (act?.phase === "working") return [...parts, busyLine(act.verb === "add" ? "Adding it to the settings…" : "Taking it out of the settings…")];
      if (act?.phase === "done") {
        parts.push(h("div", { class: "watch-done" },
          h("p", { class: "watch-done-say" }, icon("good"), h("span", { text: "Added to the settings. Nadi watches it now." })),
          back ? watchButton(svc, "remove", "Undo", "rewind", api) : null));
        return parts;
      }
      if (act?.phase === "failed") parts.push(failLine(act.say));
      if (back) parts.push(watchButton(svc, "remove", "Stop watching it", "close", api, { quiet: true }));
      return parts;
    },
  };
}

const FOUND_WORD = { active: "Running", failed: "Failed", inactive: "Stopped", activating: "Starting", deactivating: "Stopping", reloading: "Reloading" };

/** How a found service's lamp looks: its level, its word, whether it is lit. Never an issue. */
export function foundLook(svc) {
  const ok = svc.ok === true;
  const word = FOUND_WORD[String(svc.state || "").toLowerCase()] || (ok ? "Running" : "Not running");
  // a failed one is out like a stopped one: it raises no alarm, so it has no level's mark either
  return { ok, word, level: ok ? "ok" : "unknown" };
}

/**
 * The note of a service Nadi found by itself: that it found it, what it does now, "Watch it" (or the
 * lines to paste), and Open. No other buttons and no agent: it is not judged until it is watched.
 */
export function foundModel(svc, now = nowS()) {
  const name = text(svc.label) || text(svc.unit) || "This service";
  const { ok, word } = foundLook(svc);
  const facts = [];
  if (ok && isNum(svc.mem)) facts.push(`It uses ${bytes(svc.mem)} of memory.`);
  if (!ok && svc.state === "failed") facts.push("It ended with an error.");
  if (!ok && isNum(svc.restarts) && svc.restarts > 0) facts.push(`systemd started it again ${plural(svc.restarts, "time", "times")} before it gave up.`);
  // a time is said once: when it was found is left out where "Since …" under it says the same minute
  const sameTime = isNum(svc.since) && isNum(svc.first_seen) && Math.abs(svc.since - svc.first_seen) < 120;
  const first = svc.new === true && isNum(svc.first_seen) && !sameTime ? `Nadi found this one by itself, ${when(svc.first_seen, now)}.` : "Nadi found this one by itself.";
  const open = openOf(svc.open);
  const sig = JSON.stringify(["found", svc.key, svc.label, svc.what, svc.unit, open, ok, svc.watch, mayWatch(), watchState(svc.unit), state.discover?.file, state.discover?.buttons]);
  return {
    level: ok ? "ok" : "info",
    kicker: svc.new === true ? word + " · New" : word,
    title: name,
    detail: [text(svc.what) ? sentence(capital(text(svc.what))) : null, first, ...facts, ok ? null : "Nadi raises no alarm for it until it is watched."].filter(Boolean).join(" "),
    since: isNum(svc.since) ? svc.since : null,
    next: null, selfHeals: null, issueKey: null, thread: null, more: null,
    // "See the logs", as a watched service's note has it (logs.js shows it only to who may read them)
    logs: { kind: "service", key: svc.key, name },
    extra: { sig, closed: () => forgetWatch(svc.unit), build: (api) => [...openPart(open, name, !ok), ...adoptPart(svc, api)] },
  };
}

/** The one line under the shelf when Nadi found more than it lists. */
export function foundMoreLine(st) {
  const more = st?.discover?.on === true && Number.isInteger(st.discover.more) && st.discover.more > 0 ? st.discover.more : 0;
  return more ? `Nadi found ${plural(more, "more service", "more services")} by itself that ${more === 1 ? "is" : "are"} not listed here.` : null;
}

// ---------------------------------------------------------------- containers: words

const STATE = {
  running: ["ok", "Running"], restarting: ["restart", "Restarting"], paused: ["pause", "Paused"],
  exited: ["stop", "Ended"], dead: ["stop", "Dead"], created: ["unknown", "Not started"], removing: ["stop", "Being removed"],
};
const UP = new Set(["running", "restarting", "paused"]);

function look(c) {
  const [mark, word] = STATE[c.state] || ["unknown", text(c.state) ? c.state[0].toUpperCase() + c.state.slice(1) : "Unknown"];
  const level = c.ok === false ? "warn" : c.state === "running" ? "ok" : "unknown";
  const ico = c.ok === false ? levelIcon("warn") : mark === "ok" ? levelIcon("ok") : icon(mark, "lvl lvl-unknown");
  return { level, word, ico };
}

/** "Up 3 d · 288 MB · no restarts", or "Ended 3 h ago · restarted 7 times". counts: false leaves the
 * restarts out, where the words beside it already count them. */
function factsOf(c, now, counts = true) {
  const parts = [];
  if (isNum(c.since)) {
    const t = Math.min(c.since, now);
    parts.push(UP.has(c.state) ? (now - t < 50 ? "Just started" : "Up " + duration(now - t)) : "Ended " + ago(t, now));
  }
  if (isNum(c.mem)) parts.push(bytes(c.mem));
  if (counts && Number.isInteger(c.restarts)) parts.push(c.restarts > 0 ? "restarted " + plural(c.restarts, "time", "times") : "no restarts");
  const s = parts.join(" · ");
  return s ? s[0].toUpperCase() + s.slice(1) : "";
}

/** The sentence the section says before it lists anything. */
function stateSay(box, items, now) {
  switch (box.state) {
    case "missing": return { level: "info", say: "The container helper is not installed, so Nadi cannot see Docker. Install it with ./deploy.sh root-setup from the computer you deploy from." };
    case "unreadable": return { level: "watch", say: "Nadi cannot read the container helper's file, so it cannot list the containers. Running ./deploy.sh root-setup again sets it right." };
    case "docker-down": return { level: "watch", say: "Docker is not answering, so there are no containers to list." };
    case "stale": return { level: "watch", say: (isNum(box.ts) ? `Nadi last heard from the container helper ${ago(box.ts, now)}.` : "Nadi has not heard from the container helper for a while.") + " The list is as it was then." };
    default: break;
  }
  if (!items.length) return { level: "ok", say: "Docker has no containers on this server." };
  const bad = items.filter((c) => c.ok === false);
  if (bad.length) {
    const names = bad.slice(0, 2).map((c) => c.name).join(" and ") + (bad.length > 2 ? ` and ${bad.length - 2} more` : "");
    return { level: "warn", say: bad.length === 1 && bad[0].state === "restarting" ? `${names} keeps restarting.` : `${names} should be running and ${bad.length === 1 ? "is" : "are"} not.` };
  }
  const running = items.filter((c) => c.state === "running").length;
  if (running === items.length) return { level: "ok", say: items.length === 1 ? "It is running." : `All ${items.length} are running.` };
  const rest = items.length - running;
  return { level: "ok", say: `${running} ${running === 1 ? "is" : "are"} running. ${rest} ended, and nothing is set to start ${rest === 1 ? "it" : "them"} again.` };
}

const ROOT_SETUP = "./deploy.sh root-setup";

// ---------------------------------------------------------------- containers: Restart

const SAY = {
  403: "This device is not allowed to restart containers.",
  404: "That container is no longer listed.",
  405: "This Nadi is not set up to restart containers.",
  409: "It cannot be restarted right now.",
  429: "Another press is still under way. Try again in a moment.",
  503: "This Nadi is not set up to restart containers.",
  other: "It could not be restarted. Nadi's log on the server says why.",
  network: "The server did not answer. This card will show whether anything changed.",
  slow: "This is taking long. This card will show whether anything changed.",
};
const HOLD_MS = 40000;          // the server's answer outweighs an older reading for this long
const ARM_MS = 250;             // "Restart it" does nothing for this long after it appears: a double tap is not a yes

const acts = new Map();         // container name -> { phase: "working" | "failed", say }
const holds = new Map();        // container name -> { item, at }
let asking = null;              // { name, at }: the question that is open

function withHolds(items) {
  if (!holds.size || past.on) return items;          // a press of now never draws over the past
  return items.map((c) => {
    const hold = holds.get(c.name);
    if (!hold) return c;
    if ((c.state === hold.item.state && c.since === hold.item.since) || Date.now() - hold.at > HOLD_MS) { holds.delete(c.name); return c; }
    return hold.item;
  });
}

async function restart(name) {
  if (past.on || acts.get(name)?.phase === "working") return;      // the past cannot be pressed
  asking = null;
  acts.set(name, { phase: "working", say: null });
  noteTurn();
  // the server waits 60 seconds at most for the root unit
  const res = await postAction("/api/act/container", { container: name, do: "restart" }, 75000);
  const body = res.body;
  if (res.ok && body?.ok === true) {
    acts.delete(name);
    if (body.container && body.container.name === name) holds.set(name, { item: body.container, at: Date.now() });
  } else {
    const say = res.failed ? SAY[res.failed] : text(body?.say) || SAY[res.status] || SAY.other;
    acts.set(name, { phase: "failed", say: say.slice(0, 300) });
    if (body?.error === "not-allowed") askWho();
  }
  if (lastSt) renderContainers(lastSt);
  noteTurn();
}

function restartPart(c, box, actions, api) {
  const name = c.name;
  const act = acts.get(name);
  const may = actions?.containers === true && me.can_act === true && box.state === "ok" && Array.isArray(c.can) && c.can.includes("restart");
  if (act?.phase === "working") {
    return [h("p", { class: "svc-busy" }, h("i", { class: "ask-dot", "aria-hidden": "true" }), h("span", { text: "Restarting…" }))];
  }
  const button = (cls, children, onclick) => {
    const el = h("button", { type: "button", class: "svc-btn" + cls, "data-act": "restart" }, children);
    el.addEventListener("click", () => { api.pin(); onclick(); });
    return el;
  };
  const parts = [];
  if (may && asking?.name === name) {
    // what a restart does first, then what the container is for (which says who will miss it)
    const what = text(c.what);
    const page = openOf(c.open) ? " Its page will not answer until it is back." : "";
    parts.push(
      h("p", { class: "svc-ask-title", text: `Restart ${name}?` }),
      h("p", { class: "svc-ask-text", text: `It stops for a moment and comes back. What it is doing now is cut off.${what ? " " + sentence(what) : ""}${page}` }),
      h("div", { class: "svc-btns is-even" },
        button("", "Keep it running", () => { asking = null; noteTurn(); }),
        button(" is-main", "Restart it", () => {
          if (!asking || performance.now() - asking.at < ARM_MS) return;
          restart(name);
        })));
    return parts;
  }
  if (may) {
    parts.push(h("div", { class: "svc-btns" }, button("", [icon("restart"), h("span", { text: "Restart" })], () => {
      if (acts.get(name)?.phase === "failed") acts.delete(name);
      asking = { name, at: performance.now() };
      noteTurn();
    })));
  }
  if (act?.phase === "failed") {
    parts.push(h("p", { class: "act-line", dataset: { kind: "fail" } }, h("span", { class: "act-line-icon", "aria-hidden": "true" }, icon("warn")), h("span", { text: act.say })));
  }
  return parts;
}

// ---------------------------------------------------------------- containers: the note

/** The issue of a container in this reading, as a note. */
function issueOf(st, key) {
  const it = (Array.isArray(st.verdict?.issues) ? st.verdict.issues : []).find((x) => x && x.key === key);
  if (!it) return null;
  return {
    level: ["watch", "warn", "crit"].includes(it.level) ? it.level : "watch",
    title: it.title || "Something needs a look", detail: it.detail || null,
    since: isNum(it.since) ? it.since : null, next: it.next || null,
    selfHeals: it.self_heals === true ? true : it.self_heals === false ? false : null,
    issueKey: key, thread: it.thread || null, more: null,
  };
}

function containerModel(st, name) {
  const box = st.containers || {};
  const c = withHolds(Array.isArray(box.items) ? box.items : []).find((x) => x && x.name === name);
  if (!c) return null;
  const now = timeOf(st);
  const { level, word } = look(c);
  const what = text(c.what), image = text(c.image);
  const issue = c.ok === false ? issueOf(st, "container." + name) : null;
  // the issue's words already count the restarts ("It restarted 7 times in the last 10 minutes"): once is enough
  const facts = factsOf(c, now, !/restart/i.test(issue?.detail || ""));
  const lines = [what ? sentence(what) : null, image ? `It runs ${image}.` : null,
    c.health === "unhealthy" ? "Its own health check says it is unhealthy." : c.health === "starting" ? "Its own health check has not answered yet." : null,
    facts ? facts + "." : null,
    box.state === "stale" ? "This is as the container helper last said." : null].filter(Boolean);
  const base = issue || {
    level: c.ok === false ? "warn" : level === "ok" ? "ok" : "info", kicker: word, title: name,
    since: null, next: null, selfHeals: null, issueKey: null, thread: null, more: null,
  };
  const open = openOf(c.open);
  const down = c.state !== "running";
  const downWord = downOf(c);
  const may = st.actions?.containers === true && me.can_act === true && box.state === "ok" && Array.isArray(c.can) && c.can.includes("restart");
  const act = acts.get(name);
  const sig = JSON.stringify(["ctr", name, open, downWord, may, act?.phase || null, act?.say || null, asking?.name === name, c.what]);
  return {
    ...base,
    detail: issue ? [issue.detail ? sentence(issue.detail) : null, ...lines].filter(Boolean).join(" ") : lines.join(" ") || null,
    extra: {
      sig, build: (api) => [...openPart(open, name, down, downWord), ...restartPart(c, box, st.actions, api)],
      closed: () => { if (acts.get(name)?.phase === "failed") acts.delete(name); if (asking?.name === name) asking = null; },
    },
  };
}

/** What a container that is not running is doing, as the Open line says it: "restarting", "paused", "stopped". */
function downOf(c) {
  return c.state === "restarting" ? "restarting" : c.state === "paused" ? "paused" : "stopped";
}

// ---------------------------------------------------------------- containers: the section

let lastSt = null;

function row(c, now) {
  const name = c.name;
  const key = "container." + name;
  const { level, word, ico } = look(c);
  const facts = factsOf(c, now);
  const what = text(c.what);
  const btn = h("button", { type: "button", class: "row-btn", dataset: { noteKey: "row:" + key }, "aria-label": `${name}: ${word.toLowerCase()}.` + (facts ? " " + facts + "." : "") },
    h("span", { class: "row-status", "data-note-aim": "" }, ico),
    h("span", { class: "row-main" },
      h("span", { class: "row-title" }, h("span", { class: "row-name ctr-name", text: name }), h("span", { class: "pill pill-" + (level === "unknown" ? "unknown" : level), text: word })),
      what ? h("span", { class: "row-what", text: what }) : null,
      facts ? h("span", { class: "row-meta", text: facts }) : null),
    moreSign());
  bindNote(btn, () => (lastSt ? containerModel(lastSt, name) : null));
  const open = openOf(c.open);
  return h("li", { class: "row ctr has-note", id: rowId(key), dataset: { level } },
    btn, open ? h("div", { class: "ctr-open" }, openLink(open, name, { down: c.state !== "running" && downOf(c) })) : null);
}

/** The Containers section. Hidden without [containers]. */
export function renderContainers(st) {
  lastSt = st;
  const sec = $("#sec-containers"), list = $("#containers-list"), sayEl = $("#containers-say"), count = $("#containers-count");
  if (!sec || !list) return;
  const box = st && typeof st.containers === "object" && st.containers ? st.containers : { state: "off", items: [] };
  const on = box.state && box.state !== "off";
  if (sec.hidden === on) sec.hidden = !on;
  if (!on) return;
  const now = timeOf(st);
  const items = withHolds((Array.isArray(box.items) ? box.items : []).filter((c) => c && typeof c.name === "string" && c.name));
  const said = stateSay(box, items, now);
  const listed = ["ok", "stale"].includes(box.state);
  const running = items.filter((c) => c.state === "running").length;
  setText(count, listed && items.length ? `${running} of ${items.length} running` : "");
  count.dataset.level = items.some((c) => c.ok === false) ? "warn" : "ok";
  if (sayEl && changed(sayEl, [said, minute()])) {
    sayEl.dataset.level = said.level;
    // the command to type stands out as code
    const [before, after] = said.say.split(ROOT_SETUP);
    sayEl.replaceChildren(said.level === "ok" ? icon("container", "lvl lvl-ok") : levelIcon(said.level),
      h("span", null, before, after === undefined ? null : h("code", { text: ROOT_SETUP }), after ?? null));
  }
  const more = Number.isInteger(box.more) && box.more > 0 ? box.more : 0;
  if (!changed(list, [items, box.state, more, minute(), past.on])) return;
  list.hidden = !listed || !items.length;
  rebuild(list, () => {
    for (const c of items) list.append(row(c, now));
    if (more) list.append(h("li", { class: "row ctr-more", text: `And ${plural(more, "more container", "more containers")} that ${more === 1 ? "is" : "are"} not listed here.` }));
  });
}

/** Once, at start: who may press changed, or a press came back. */
export function initRunning() {
  onActions(() => { if (lastSt) renderContainers(lastSt); });
  // Rewind: a question that was open is not waiting when the page comes back from the past
  on("snapshot", (st, info) => { if (info?.turned && past.on) asking = null; });
}
