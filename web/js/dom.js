// Nadi: tiny DOM helpers. API text always goes in through textContent, never innerHTML.

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const SVG_NS = "http://www.w3.org/2000/svg";

function apply(el, attrs, children, isSvg) {
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") { if (isSvg) el.setAttribute("class", v); else el.className = v; }
      else if (k === "text") el.textContent = v;
      else if (k === "dataset") Object.assign(el.dataset, v);
      else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (v === true) el.setAttribute(k, "");
      else el.setAttribute(k, v);
    }
  }
  for (const c of children) {
    if (c === null || c === undefined || c === false) continue;
    if (Array.isArray(c)) { for (const cc of c) if (cc) el.append(cc); }
    else el.append(c);
  }
  return el;
}

/** Make an HTML element: h("p", {class: "x"}, "text", child). */
export function h(tag, attrs, ...children) {
  return apply(document.createElement(tag), attrs, children, false);
}

/** Make an SVG element. */
export function s(tag, attrs, ...children) {
  return apply(document.createElementNS(SVG_NS, tag), attrs, children, true);
}

/** Set text only when it changed (no needless DOM writes on every tick). */
export function setText(el, text) {
  if (!el) return;
  const t = text === null || text === undefined ? "" : String(text);
  if (el.__t !== t) { el.textContent = t; el.__t = t; }
}

export function setAttr(el, name, value) {
  if (!el) return;
  const key = "__a_" + name;
  if (el[key] === value) return;
  el[key] = value;
  if (value === null || value === undefined || value === false) el.removeAttribute(name);
  else el.setAttribute(name, value === true ? "" : value);
}

export function setStyle(el, prop, value) {
  if (!el) return;
  const key = "__s_" + prop;
  if (el[key] === value) return;
  el[key] = value;
  if (prop.startsWith("--")) el.style.setProperty(prop, value);
  else el.style[prop] = value;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export const reducedMotion = () =>
  typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Whether changed() would say yes, without remembering the answer: for looking before a change is made. */
export function differs(el, data) {
  return el.__sig !== JSON.stringify(data ?? null);
}

/** Re-render a list only when its data really changed. */
export function changed(el, data) {
  const sig = JSON.stringify(data ?? null);
  if (el.__sig === sig) return false;
  el.__sig = sig;
  return true;
}

/** Copy a text. True only when it truly reached the clipboard. `host` holds the stand-in box of the
 *  old way: inside an open dialog it must be the dialog, since everything outside it is out of reach. */
export async function copyText(words, host = document.body) {
  // navigator.clipboard is only there on https; Nadi is often read over plain http
  if (navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(words); return true; } catch { /* not allowed: try the old way */ }
  }
  const held = document.activeElement;
  const box = h("textarea", { class: "sr-only", readonly: true, "aria-hidden": "true", tabindex: "-1" });
  box.value = words;
  host.append(box);
  let wrote = false;
  const onCopy = (e) => { e.clipboardData?.setData("text/plain", words); wrote = !!e.clipboardData; e.preventDefault(); };
  document.addEventListener("copy", onCopy);
  try {
    box.focus({ preventScroll: true });
    box.select();
    return document.execCommand("copy") && wrote;
  } catch { return false; }
  finally {
    document.removeEventListener("copy", onCopy);
    box.remove();
    held?.focus?.({ preventScroll: true });
  }
}
