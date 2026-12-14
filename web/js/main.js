// Nadi: the conductor. Starts the stream, and on each reading tells every part of the page to
// update itself. Fast parts (lotus, tiles, open detail) update on every tick; lists on snapshots.

import { $, $$, h, clear, setText, changed, reducedMotion } from "./dom.js";
import { isNum, duration, greeting, prettyHost, ago, when } from "./format.js";
import { hydrateIcons, levelIcon, LEVEL_WORD } from "./icons.js";
import { state, conn, on, start, quietSeconds } from "./store.js";
import { initLotus, renderLotus, holdBreath } from "./lotus.js";
import { initTiles, renderTiles, renderSparks } from "./tiles.js";
import { initSections, renderSections } from "./sections.js";
import { initDetail, renderDetail } from "./detail.js";
import { initTheme } from "./theme.js";
import { vitalOfIssue, sectionOfIssue } from "./vitals.js";

const root = document.documentElement;
const LEVELS = ["ok", "watch", "warn", "crit"];

// ---------------------------------------------------------------- hero text

function renderGreeting(st) {
  const name = prettyHost(st.host?.name);
  const known = name !== "the server";
  setText($("#greeting"), `${greeting()}. Here is ${known ? name + "'s" : "the server's"} pulse.`);
  // the browser tab carries the server's own name once it has told us; until then it is plain "Nadi"
  const title = known ? `Nadi · the pulse of ${name}` : "Nadi";
  if (document.title !== title) document.title = title;
}

function sentence(text) {
  const t = String(text || "").trim();
  if (!t) return "";
  return /[.!?…]$/.test(t) ? t : t + ".";
}

function renderVerdict(st) {
  const v = st.verdict || {};
  const level = LEVELS.includes(v.level) ? v.level : "ok";
  if (root.dataset.level !== level) root.dataset.level = level;

  const box = $("#verdict");
  if (changed(box, [level, v.headline, v.summary])) {
    $("#verdict-icon").replaceChildren(levelIcon(level));
    setText($("#verdict-headline"), sentence(v.headline || { ok: "At peace", watch: "A little restless", warn: "Needs a look", crit: "In distress" }[level]));
    setText($("#verdict-summary"), v.summary || "");
  }

  paintVerdictWord();

  const list = $("#issues");
  const issues = (Array.isArray(v.issues) ? v.issues : []).filter(Boolean);
  if (changed(list, [issues, Math.floor(Date.now() / 60000)])) {
    clear(list);
    for (const it of issues) {
      const lvl = LEVELS.includes(it.level) ? it.level : "watch";
      const vital = vitalOfIssue(it.key);
      const sec = vital ? null : sectionOfIssue(it.key);
      const inner = [
        h("span", { class: "issue-icon" }, levelIcon(lvl)),
        h("span", { class: "issue-text" },
          h("b", { class: "issue-title", text: it.title || "Something needs a look" }),
          it.detail ? h("span", { class: "issue-detail", text: it.detail }) : null,
          isNum(it.since) ? h("span", { class: "issue-since", text: "Since " + when(it.since) }) : null),
      ];
      let node;
      if (vital) node = h("a", { class: "issue", href: "#/" + vital, dataset: { level: lvl } }, ...inner);
      else if (sec) {
        node = h("a", { class: "issue", href: "#" + sec, dataset: { level: lvl } }, ...inner);
        node.addEventListener("click", (e) => {
          e.preventDefault();
          document.getElementById(sec)?.scrollIntoView({ behavior: reducedMotion() ? "auto" : "smooth", block: "start" });
        });
      } else node = h("div", { class: "issue", dataset: { level: lvl } }, ...inner);
      list.append(h("li", null, node));
    }
  }
  list.hidden = !issues.length;
}

/** While we cannot hear the server, the verdict is only what we last heard. Say so. */
function paintVerdictWord() {
  if (!conn.hasData) return;
  const level = LEVELS.includes(root.dataset.level) ? root.dataset.level : "ok";
  setText($("#verdict-word"), (conn.status === "lost" ? "Last heard: " : "") + LEVEL_WORD[level]);
}

function renderAwake(st) {
  const host = st.host || {};
  let up = null;
  if (isNum(host.boot_ts) && isNum(st.ts)) up = st.ts - host.boot_ts;
  else if (isNum(host.uptime_s)) up = host.uptime_s;
  const el = $("#awake");
  el.hidden = up === null;
  if (up !== null) setText($("#awake-text"), "Awake " + duration(up));
}

// ---------------------------------------------------------------- connection

const liveEl = $("#live"), liveWord = $("#live-word"), banner = $("#conn-banner"), bannerText = $("#conn-banner-text");
const liveDot = $(".live-dot i");
const WORD = { connecting: "connecting", live: "live", stale: "stale", lost: "reconnecting" };

function renderConn() {
  const s = conn.status;
  if (root.dataset.conn !== s) root.dataset.conn = s;
  setText(liveWord, WORD[s] || s);
  holdBreath(s === "stale" || s === "lost");
  paintVerdictWord();
  renderBanner();
}

function renderBanner() {
  const s = conn.status;
  const quiet = quietSeconds();
  let text = "";
  if (s === "stale" && quiet !== null) text = `No new reading for ${duration(quiet)}. Waiting for the next one.`;
  else if (s === "lost" && conn.hasData) text = `Lost touch with the server. Last reading ${quiet === null ? "a while ago" : quiet < 50 ? duration(quiet) + " ago" : ago(Date.now() / 1000 - quiet)}. Trying again.`;
  else if (s === "lost") text = "Cannot reach the server yet. Trying again every few seconds.";
  banner.hidden = !text;
  setText(bannerText, text);
  if (!conn.hasData) {
    setText($("#verdict-word"), s === "lost" ? "No answer yet" : "Listening");
    setText($("#verdict-headline"), s === "lost" ? "No pulse yet." : "One moment.");
    setText($("#verdict-summary"), s === "lost"
      ? "The server is not answering. It may be restarting, or this device may not be on a network that reaches it."
      : "Finding the pulse of the server.");
  }
}

function beat() {
  if (reducedMotion() || document.hidden || !liveDot.animate) return;
  liveDot.animate([{ transform: "scale(1)", opacity: 0.55 }, { transform: "scale(2.6)", opacity: 0 }], { duration: 900, easing: "ease-out" });
}

// ---------------------------------------------------------------- layout helpers

const wideScreen = matchMedia("(min-width: 1024px)");

/**
 * On wide screens the lotus column stays put while the right side scrolls. "Ways in" joins that
 * column only when the window is tall enough to show all of it; otherwise it stays with the other
 * sections, so the lotus and the verdict are never pushed out of view by it.
 */
function placeDoors() {
  const doors = $("#sec-doors"), extra = $("#hero-extra"), hero = $(".hero");
  const inHero = doors.parentElement === extra;
  let want = false;
  if (wideScreen.matches && conn.hasData) {
    const room = window.innerHeight - $(".topbar").offsetHeight;
    // once inside it stays while it fits; from outside it must fit with its heading and some air
    want = inHero ? hero.offsetHeight <= room : hero.offsetHeight + doors.offsetHeight + 40 <= room;
  }
  if (want && !inHero) extra.append(doors);
  else if (!want && inHero) $("#sec-services").after(doors);
}

/** Two columns of sections should end near each other: "The machine" goes under the shorter one. */
function balanceColumns() {
  const cols = $$(".sections-col"), machine = $("#sec-machine");
  if (cols.length < 2 || !machine) return;
  if (getComputedStyle(cols[0]).display === "contents") {          // one column: the CSS order rules decide
    if (machine.parentElement !== cols[1]) cols[1].append(machine);
    return;
  }
  const own = machine.offsetHeight + 48;
  const [a, b] = cols.map((c) => c.offsetHeight - (machine.parentElement === c ? own : 0));
  const target = a + 60 < b ? cols[0] : cols[1];
  if (machine.parentElement !== target) target.append(machine);
}

/** Keep the sticky column usable when it is taller than the window: it sticks at its bottom. */
function stickHero() {
  const hero = $(".hero");
  if (!wideScreen.matches) { hero.style.top = ""; return; }
  const bar = $(".topbar").offsetHeight;
  const room = window.innerHeight - bar;
  const tall = hero.offsetHeight;
  hero.style.top = (tall > room ? window.innerHeight - tall - 16 : bar) + "px";
}

function arrange() {
  placeDoors();
  balanceColumns();
  stickHero();
}

// ---------------------------------------------------------------- go

function renderFast(st) {
  renderLotus(st);
  renderTiles(st);
  renderVerdict(st);
  renderAwake(st);
}

function init() {
  hydrateIcons();
  initTheme();
  initLotus();
  initTiles();
  initSections();
  initDetail();
  wideScreen.addEventListener("change", arrange);
  let resizeRaf = 0;
  window.addEventListener("resize", () => { cancelAnimationFrame(resizeRaf); resizeRaf = requestAnimationFrame(arrange); }, { passive: true });
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(stickHero).observe($(".hero"));
    // a column that grows or shrinks (the journal opening, a service appearing) may tip the balance
    let balanceRaf = 0;
    const ro = new ResizeObserver(() => { cancelAnimationFrame(balanceRaf); balanceRaf = requestAnimationFrame(balanceColumns); });
    for (const col of $$(".sections-col")) ro.observe(col);
  }

  on("snapshot", (st, { first }) => {
    renderGreeting(st);
    renderFast(st);
    renderSections(st);
    renderSparks();
    renderDetail(st, true);
    arrange();
    if (first) root.dataset.ready = "1";
  });
  on("tick", (st) => {
    if (!conn.hasData) return;
    renderFast(st);
    renderSparks();
    renderDetail(st, false);
  });
  on("conn", renderConn);
  on("beat", beat);

  // words like "2 h ago" and the greeting age even when no data changes
  setInterval(() => {
    if (document.hidden) return;
    if (conn.hasData) { renderSections(state); renderGreeting(state); renderVerdict(state); }
    renderBanner();
  }, 20000);
  setInterval(() => { if (!document.hidden && conn.status !== "live") renderBanner(); }, 1000);

  // iOS Safari shows :active (the small press-in of tiles and buttons) only when something listens for touches
  document.addEventListener("touchstart", () => {}, { passive: true });

  renderConn();
  start();
}

init();

void $$;
