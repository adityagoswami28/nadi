// Nadi: shared folders. One row for each network folder of the server (snapshot.shares): can it be
// reached, and one button that opens it on the device this page is open on. See API.md "shares".
//
//   - A Mac and an iPhone or iPad hand an smb:// link to Finder and to Files, so there the button is
//     a link. It stays in the same window: an app on the home screen has no other one to open.
//   - Browsers on Windows, Android and Linux do nothing with such a link, so there the button copies
//     the address. It says "Copied" only when the browser said the copy worked.
//   - A folder that cannot be reached has no button: the system would only hang on it. Its row opens
//     the note of its issue, like every failed row.
//   - While the page shows an old reading, a row says "Last heard: ready", as the verdict does.

import { $, $$, h, changed, setText } from "./dom.js";
import { icon, levelIcon } from "./icons.js";
import { conn, state } from "./store.js";
import { rowId } from "./note.js";
import { noteButton, rebuild, NOT_JUDGED } from "./sections.js";
import { deviceOf, offerFor } from "./device.js";

const device = deviceOf(navigator);
const THIS = { mac: "Mac", iphone: "iPhone", ipad: "iPad", windows: "PC", android: "phone or tablet", linux: "computer" }[device] || "device";
const COPIED_MS = 2400;

const opened = new Set();        // the shares whose first-time help is open: it stays open when the list is rebuilt
let sayEl = null;

const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

// ---------------------------------------------------------------- the first time

/** What to do the first time on this device: a list of steps, each a list of words and bold words. */
function steps(share) {
  const b = (t) => h("b", { text: t });
  const user = text(share.user), folder = text(share.share);
  const login = user ? ["the name ", b(user), " and the folder's password"] : ["the name and password of the folder"];
  switch (device) {
    case "mac": return [
      ["Press ", b("Open in Finder"), ", then ", b("Connect"), "."],
      ["Choose ", b("Registered User"), ". Give ", ...login, ", not your Mac's."],
      ["Tick ", b("Remember this password"), ". From then on it opens at once."],
    ];
    case "iphone": case "ipad": return [
      ["Press ", b("Open in Files"), ". The address is already filled in: tap the tick."],
      ["Choose ", b("Registered User"), ". Give ", ...login, "."],
      folder ? ["Open ", b(folder), ". From then on the server stays in Files, under ", b("Shared"), "."]
        : ["From then on the server stays in Files, under ", b("Shared"), "."],
    ];
    case "windows": return [
      ["Copy the address, and paste it into the address bar of ", b("File Explorer"), "."],
      ["Give ", ...login, "."],
      ["Tick ", b("Remember my credentials"), "."],
    ];
    case "android": return [
      ["Copy the address."],
      ["Paste it into a file app that can open network folders (SMB)."],
      ["Give ", ...login, "."],
    ];
    default: return [
      ["Copy the address, and paste it into the address bar of your file manager."],
      ["Give ", ...login, "."],
    ];
  }
}

function helpFor(share, key) {
  const body = h("div", { class: "share-steps" },
    h("ol", null, steps(share).map((words) => h("li", null, words))),
    h("p", { text: "If this page only opens with Tailscale or another private network switched on, so does the folder." }));
  const help = h("details", { class: "share-help", open: opened.has(key) },
    h("summary", { dataset: { hold: "help:" + key } }, h("span", { text: `First time on this ${THIS}` }), icon("chevron")), body);
  help.addEventListener("toggle", () => {
    if (help.open === opened.has(key)) return;       // the row was rebuilt with the help already open
    if (help.open) opened.add(key); else opened.delete(key);
    body.classList.toggle("is-arriving", help.open);
  });
  return help;
}

// ---------------------------------------------------------------- copying

/** Copy a text. True only when it truly reached the clipboard. */
async function copyText(words) {
  // navigator.clipboard is only there on https; Nadi is often read over plain http
  if (navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(words); return true; } catch { /* not allowed: try the old way */ }
  }
  const held = document.activeElement;
  const box = h("textarea", { class: "sr-only", readonly: true, "aria-hidden": "true", tabindex: "-1" });
  box.value = words;
  document.body.append(box);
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

/** For a screen reader. Emptied first, so the same words are spoken again after a second press. */
function speak(words) {
  sayEl.textContent = "";
  setTimeout(() => { sayEl.textContent = words; }, 60);
}

function copyButton(address, name, key) {
  // its faces lie on top of each other, so the button keeps one width whatever it says
  const face = (k, mark, words) => h("span", { class: "share-face", "aria-hidden": "true", dataset: { for: k } }, icon(mark), h("span", { text: words }));
  const btn = h("button", { type: "button", class: "share-open", "aria-label": `Copy address of ${name}`, dataset: { face: "copy", hold: "open:" + key } },
    face("copy", "copy", "Copy address"), face("copied", "good", "Copied"));
  const shown = h("p", { class: "share-address", text: address });
  const fail = h("p", { class: "share-fail", hidden: true }, icon("warn"),
    h("span", { text: "This browser did not allow the copy. The address is selected: copy it by hand." }));
  let timer = 0;
  btn.addEventListener("click", async () => {
    const done = await copyText(address);
    clearTimeout(timer);
    fail.hidden = done;
    btn.dataset.face = done ? "copied" : "copy";
    if (done) {
      timer = setTimeout(() => { btn.dataset.face = "copy"; }, COPIED_MS);
      speak("Copied");
    } else {
      getSelection()?.selectAllChildren(shown);
      speak(fail.textContent);
    }
  });
  return [shown, btn, fail];
}

// ---------------------------------------------------------------- a row

const WORD = { ok: "Ready", warn: "Not ready", unknown: "Checking" };
const levelOf = (share) => (share.ok === true ? "ok" : share.ok === false ? "warn" : "unknown");

function row(share) {
  const lvl = levelOf(share);
  const name = text(share.label) || text(share.key) || "Shared folder";
  const key = text(share.key) || name;
  const failed = lvl === "warn";
  const p = failed ? "span" : "p";               // a button may only hold spans
  const parts = [
    h("span", { class: "row-status", "data-note-aim": failed }, levelIcon(lvl)),
    h(failed ? "span" : "div", { class: "row-main" },
      h(p, { class: "row-title" }, h("span", { class: "row-name", text: name }), h("span", { class: "pill share-state" })),
      text(share.what) ? h(p, { class: "row-what", text: text(share.what) }) : null,
      failed && text(share.detail) ? h(p, { class: "row-what row-strong", text: text(share.detail) }) : null),
  ];
  if (failed) {
    const issue = "share." + key;
    return h("li", { class: "row share has-note", id: rowId(issue), dataset: { level: lvl } },
      noteButton("row-btn", [issue], () => ({
        level: "warn", title: name + " cannot be opened", detail: text(share.detail), next: NOT_JUDGED,
      }), parts));
  }
  const offer = lvl === "ok" ? offerFor(device, share) : null;
  if (offer) {
    parts[1].append(h("div", { class: "share-do" },
      offer.open
        ? h("a", { class: "share-open", href: offer.open, dataset: { hold: "open:" + key } }, icon("out"),
          h("span", null, `Open in ${offer.app}`, h("span", { class: "sr-only", text: ": " + name })))
        : copyButton(offer.copy, name, key),
      helpFor(share, key)));
  }
  return h("li", { class: "row share", dataset: { level: lvl } }, parts);
}

/** The state in words. An old reading is only what we last heard, so it does not carry the green tick. */
function paintStates(shares) {
  const old = conn.settled && conn.status !== "live";
  $$("#shares-list > .share").forEach((li, i) => {
    const lvl = levelOf(shares[i]), shown = old ? "unknown" : lvl;
    const pill = $(".share-state", li);
    const words = old && lvl !== "unknown" ? "Last heard: " + WORD[lvl].toLowerCase() : WORD[lvl];
    if (pill.textContent === words) return;
    pill.textContent = words;
    pill.className = "pill share-state pill-" + shown;
    $(".row-status", li).replaceChildren(levelIcon(shown));
  });
  const ready = shares.filter((x) => x.ok === true).length;
  setText($("#shares-count"), old || shares.every((x) => x.ok == null) ? "" : `${ready} of ${shares.length} ready`);
  $("#shares-count").dataset.level = shares.some((x) => x.ok === false) ? "warn" : "ok";
}

/** On every full reading, and when the line to the server changes. */
export function renderShares(st = state) {
  const sec = $("#sec-shares"), list = $("#shares-list");
  const shares = (Array.isArray(st.shares) ? st.shares : []).filter((x) => x && typeof x === "object");
  sec.hidden = !shares.length;
  if (changed(list, shares)) rebuild(list, () => list.append(...shares.map(row)));
  if (shares.length) paintStates(shares);
}

/** Once, at start. */
export function initShares() {
  sayEl = h("p", { class: "sr-only", "aria-live": "polite" });
  $("#sec-shares").append(sayEl);
}
