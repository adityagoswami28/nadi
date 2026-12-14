// Nadi: light and dark. The choice is auto (follow the system), light or dark, kept in
// localStorage as "nadi-theme". ?theme=light|dark in the URL wins for one load without saving.
// The switch in the top bar reveals the new theme in a circle from the button when the browser can.

import { $, $$, reducedMotion } from "./dom.js";

const root = document.documentElement;
const KEY = "nadi-theme";
const THEME_COLOR = { light: "#f3ede1", dark: "#0f1124" };
const media = typeof matchMedia === "function" ? matchMedia("(prefers-color-scheme: dark)") : null;

let pref = root.dataset.themePref === "forced" ? root.dataset.theme : readPref();

function readPref() {
  try {
    const v = localStorage.getItem(KEY);
    return v === "light" || v === "dark" ? v : "auto";
  } catch { return "auto"; }
}

const systemTheme = () => (media && media.matches ? "dark" : "light");
const resolve = (p) => (p === "auto" ? systemTheme() : p);

function paint(theme) {
  root.dataset.theme = theme;
  root.dataset.themePref = pref;
  $('meta[name="theme-color"]')?.setAttribute("content", THEME_COLOR[theme]);
  const btn = $("#theme-toggle");
  btn?.setAttribute("aria-label", theme === "dark" ? "Switch to the light theme" : "Switch to the dark theme");
  for (const b of $$("button[data-theme-pref]")) b.setAttribute("aria-pressed", String(b.dataset.themePref === pref));
  window.dispatchEvent(new CustomEvent("nadi:theme", { detail: { theme } }));
}

function apply(nextPref, origin) {
  pref = nextPref;
  try { localStorage.setItem(KEY, pref); } catch { /* private mode: the choice lasts for this visit */ }
  const theme = resolve(pref);
  if (theme === root.dataset.theme || !origin || reducedMotion() || !document.startViewTransition) {
    paint(theme);
    return;
  }
  const r = origin.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const far = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
  root.classList.add("theme-switching");
  const vt = document.startViewTransition(() => paint(theme));
  vt.ready.then(() => {
    root.animate(
      { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${far}px at ${x}px ${y}px)`] },
      { duration: 620, easing: "cubic-bezier(.4,0,.2,1)", pseudoElement: "::view-transition-new(root)" });
  }).catch(() => {});
  vt.finished.finally(() => root.classList.remove("theme-switching"));
}

export function initTheme() {
  paint(root.dataset.theme || resolve(pref));
  const btn = $("#theme-toggle");
  btn?.addEventListener("click", () => {
    const next = root.dataset.theme === "dark" ? "light" : "dark";
    // going back to what the system uses means "follow the system" again
    apply(next === systemTheme() ? "auto" : next, btn);
  });
  for (const b of $$("button[data-theme-pref]")) b.addEventListener("click", () => apply(b.dataset.themePref, b));
  media?.addEventListener?.("change", () => { if (pref === "auto") paint(systemTheme()); });
}
