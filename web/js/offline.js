// Nadi: opening without the network. Registers the service worker (on https only), moves the
// page to a new build at a quiet moment, says plainly what is wrong when the server cannot be
// heard, and makes the page wake up when it answers again. The reading itself is kept on the
// device by store.js. See API.md "The service worker" and web/sw.js.

import { $, $$, h, setText, changed, reducedMotion } from "./dom.js";
import { isNum, ago, when, duration } from "./format.js";
import { state, keep } from "./store.js";

const root = document.documentElement;

// ---------------------------------------------------------------- the words

/** "12 min ago" while it is recent, the day and the hour once it is not: "yesterday 10:25 PM". */
function heard(at, now) {
  const age = (now - at) / 1000;
  return age < 12 * 3600 ? ago(at / 1000, now / 1000) : when(at / 1000, now / 1000);
}

// The usual reason a phone cannot hear a home server comes first. It is a question, because the
// page cannot know: the same words must stay true on a desktop in the next room.
const AWAY = ["Away from home? Check that Tailscale is on.", "The server may also be off or restarting."];
const AWAY_PLAIN = ["Away from home? The server may only be reachable there.", "Or it may be off or restarting."];
// a thing held in the hand has mobile data; a thing with a mouse has a cable
const OFFLINE = typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches
  ? "Check its Wi-Fi or mobile data." : "Check its Wi-Fi or cable.";

/** The last reading knows whether the server runs Tailscale at all. With no reading, assume the usual. */
function away() {
  const ts = state.net?.tailscale;
  return ts && ts.state === null && ts.ip === null ? AWAY_PLAIN : AWAY;
}

// ---------------------------------------------------------------- a reason the page knows

// Sometimes the page knows why the line is down: someone pressed "Restart the server" on the
// server card (machine.js). Then that speaks instead of the usual guesses: { fact, advice, word }
// or null, where word is the small word in the top bar.
let reason = null;

/** Let fn(conn, now) say what the line's state means while it knows. */
export function speakForLine(fn) { reason = typeof fn === "function" ? fn : null; }

function known(conn, now) {
  try { return reason ? reason(conn, now) : null; }
  catch (err) { console.error("[nadi] the line's reason failed", err); return null; }
}

/**
 * What to say about the line to the server: one fact and, where there is something to try, one
 * thing to try (a list of whole sentences). Null while there is nothing to say: the line is
 * live, or the wait is still too short to speak of.
 */
export function lineWords(conn, now = Date.now()) {
  const why = known(conn, now);
  if (why) return { fact: why.fact, advice: why.advice || [] };
  if (conn.status === "live" || !conn.settled) return null;
  const quiet = conn.lastEventAt ? Math.max(0, now - conn.lastEventAt) / 1000 : null;
  const last = conn.hasData && quiet !== null ? `Last heard ${heard(conn.lastEventAt, now)}.` : null;
  if (conn.offline) {
    return last
      ? { fact: last, advice: ["This device is offline.", OFFLINE] }
      : { fact: "This device is offline.", advice: [OFFLINE] };
  }
  if (conn.status === "lost") {
    // gone for a few seconds, after a live reading: most often the server itself restarting
    if (last && !conn.kept && quiet < 50) return { fact: "Lost touch with the server.", advice: ["Trying again."] };
    return { fact: last || "The server is not answering.", advice: away() };
  }
  if (conn.status === "stale" && last) {
    return conn.kept
      ? { fact: last, advice: ["The server answers, but has no new reading yet."] }
      : { fact: `No new reading for ${duration(quiet)}.`, advice: ["Waiting for the next one."] };
  }
  return null;
}

/** With no reading on the page at all, the hero says it: a small word, a headline, a sentence. */
export function noPulseWords(conn) {
  if (conn.status !== "lost") return { word: "Listening", headline: "One moment.", summary: "Finding the pulse of the server." };
  if (conn.offline) return { word: "Offline", headline: "No pulse yet.", summary: "This device is offline. " + OFFLINE };
  return { word: "No answer yet", headline: "No pulse yet.", summary: `${away().join(" ")} Nadi keeps trying.` };
}

/** The small word beside the dot in the top bar. */
/** The small word of a reason the page knows ("restarting", "not back yet"), or null. */
export function knownWord(conn) {
  return known(conn, Date.now())?.word || null;
}

export function lineWord(conn) {
  const why = known(conn, Date.now());
  if (why?.word) return why.word;
  if (conn.status !== "live" && conn.offline) return "offline";
  return { connecting: "connecting", live: "live", stale: "waiting", lost: "reconnecting" }[conn.status] || conn.status;
}

// ---------------------------------------------------------------- the banner under the top bar

let banner, factEl, adviceEl;

function buildBanner() {
  banner = $("#conn-banner");
  const text = $("#conn-banner-text");
  if (!banner || !text) return;
  factEl = h("b", { class: "conn-fact" });
  adviceEl = h("span", { class: "conn-advice" });
  text.replaceChildren(factEl, " ", adviceEl);
}

/**
 * Show the words, or put the banner away when there are none. The banner sits in the page's flow,
 * so everything below it has to make room. That step is taken in one go and then played back as
 * a short glide (a transform, never a layout animation). True when the banner came or went.
 */
export function paintBanner(words) {
  if (!banner) return false;
  if (words) {
    setText(factEl, words.fact);
    if (changed(adviceEl, words.advice)) adviceEl.replaceChildren(...words.advice.flatMap((text) => [h("span", { text }), " "]));
  }
  if (banner.hidden === !words) return false;
  const main = $("main");
  const quiet = !main || !root.dataset.ready || document.hidden || reducedMotion();
  const before = quiet ? 0 : main.getBoundingClientRect().top;
  banner.hidden = !words;
  const step = quiet ? 0 : before - main.getBoundingClientRect().top;
  if (step) {
    main.style.setProperty("--glide", step.toFixed(1) + "px");
    main.classList.remove("is-gliding");
    void main.offsetWidth;                         // lets the same animation start again
    main.classList.add("is-gliding");
    main.addEventListener("animationend", () => main.classList.remove("is-gliding"), { once: true });
  }
  return true;
}

// ---------------------------------------------------------------- waking up

const ms = (token, fallback) => {
  const v = parseFloat(getComputedStyle(root).getPropertyValue(token));
  return isNum(v) ? v : fallback;
};

/**
 * The dimming lifts. The lotus brightens first (a transition in offline.css), then the six vitals
 * one after another, like a wave that starts at the heart of the page. Called when the line is
 * live again after the page had dimmed.
 */
export function lift() {
  if (reducedMotion() || document.hidden) return;
  const tiles = $$(".tiles .tile");
  if (!tiles.length || !tiles[0].animate) return;
  const from = 0.62;                               // how far app.css dims what is not live
  const duration = ms("--t-slow", 420), stagger = ms("--stagger", 36);
  const easing = getComputedStyle(root).getPropertyValue("--ease-out").trim() || "ease-out";
  tiles.forEach((tile, i) => {
    try {
      tile.animate([{ opacity: from }, { opacity: 1 }], { duration, delay: stagger * (i + 2), easing, fill: "backwards" });
    } catch { /* an old browser: the tiles are simply bright */ }
  });
}

// ---------------------------------------------------------------- the service worker

const LOOK_EVERY_MS = 3600000;     // ask for a new build at most once an hour, and only when the app comes to the front
let registration = null;
let lookedAt = 0;
let newBuild = false;              // a new build has taken over the page's files; this page is still the old one

/** Load the new build's page, but only while nobody is looking. */
function moveOn() {
  if (!newBuild || !document.hidden) return;
  newBuild = false;
  keep(true);                      // the reloaded page opens with what this one knew
  location.reload();
}

function registerWorker() {
  const sw = navigator.serviceWorker;
  // Browsers run a service worker only on https and on localhost. On the plain http address there
  // is none, and the page works as it always did.
  if (!sw || !window.isSecureContext) return;

  let controlled = !!sw.controller;
  sw.addEventListener("controllerchange", () => {
    if (!controlled) { controlled = true; return; }       // the very first worker: there is no older page to leave
    newBuild = true;
    moveOn();
  });

  const register = () => {
    sw.register("sw.js", { updateViaCache: "none" })
      .then((reg) => { registration = reg; lookedAt = Date.now(); })
      .catch(() => { /* no worker: the page still works, it only needs the network to open */ });
  };
  if (document.readyState === "complete") register();
  else window.addEventListener("load", register, { once: true });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) { moveOn(); return; }
    // A browser looks for a new worker when a page is opened. An installed app can stay open for
    // days without being opened again, so ask when it comes back to the front after a long while.
    if (registration && Date.now() - lookedAt > LOOK_EVERY_MS) {
      lookedAt = Date.now();
      registration.update().catch(() => { /* the server is away: next time */ });
    }
  });
}

/** Once, at start. */
export function initOffline() {
  buildBanner();
  registerWorker();
}
