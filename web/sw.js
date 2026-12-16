// Nadi: the service worker. It keeps a copy of the page's own files on the device, so the page
// opens at once and without the network. It never touches the readings: everything under /api/
// goes straight to the server, always.
//
// The server puts two lines in front of this file (see API.md, "The service worker"):
//   const NADI_BUILD = "...";   a mark that changes whenever any file of the page changes
//   const NADI_FILES = [...];   every file the page is made of, "./" for the page itself
// Opened without them (straight from the folder), this file does nothing at all.
//
// How a new build reaches the phone, without surprises:
//   1. After a deploy the mark is new, so to the browser this is a new worker. It installs: every
//      file is fetched again into a copy of its own, named after the new mark. If one file fails,
//      nothing changes and the old copy stays in use.
//   2. It takes over at once and throws the older copies away. A page that is open keeps running
//      the scripts it already has in memory (it loads none later), so nothing moves under a finger.
//   3. The page hears of the takeover (offline.js) and loads itself again at a quiet moment: at
//      once when it is in the background, otherwise the next time it is put away. The next opening
//      gets the new files in any case.
//
// A new backend with an old page still open (an installed app can sleep for days): the old page
// goes on reading the new backend's stream. That works because the API only ever grows: new fields
// are added and an old page does not look at them, so it shows the new readings in the old layout.
// When the app comes to the front after a while it asks the browser to look for a new worker
// (offline.js), steps 1 to 3 run, and the new page is there the next time the app is opened or
// put away. Nothing is reloaded while it is being looked at.

/* global NADI_BUILD, NADI_FILES */

const BUILD = typeof NADI_BUILD === "string" ? NADI_BUILD : "";
const FILES = typeof NADI_FILES !== "undefined" && Array.isArray(NADI_FILES) ? NADI_FILES : [];
const PREFIX = "nadi-page-";
const COPY = PREFIX + BUILD;
const ROOT = new URL("./", self.location.href);                 // the folder the page lives in
const ME = self.location.origin + self.location.pathname;
// The page's files by full address, without a query: "/?theme=dark" opens the same page as "/".
const OWN = new Set(FILES.map((f) => new URL(f, ROOT).href));

if (BUILD && FILES.length) {
  self.addEventListener("install", (event) => {
    event.waitUntil((async () => {
      const copy = await caches.open(COPY);
      // "no-cache" asks the server about each file (it answers "not changed" for most), so a stale
      // file from the browser's own cache can never end up in a new copy.
      await copy.addAll([...OWN].map((href) => new Request(href, { cache: "no-cache" })));
      await self.skipWaiting();
    })());
  });

  self.addEventListener("activate", (event) => {
    event.waitUntil((async () => {
      for (const name of await caches.keys()) {
        if (name.startsWith(PREFIX) && name !== COPY) await caches.delete(name);
      }
      await self.clients.claim();
    })());
  });

  self.addEventListener("fetch", (event) => {
    const req = event.request;
    if (req.method !== "GET") return;
    const url = new URL(req.url);
    if (url.origin !== ROOT.origin) return;
    const address = url.origin + url.pathname;
    // Readings, and this file itself, are the server's to answer. Not answering here leaves the
    // request exactly as it was, so the event stream stays one long open line to the server.
    if (url.pathname === "/api" || url.pathname.startsWith("/api/") || address.startsWith(ROOT.href + "api/") || address === ME) return;
    const own = address === ROOT.href + "index.html" ? ROOT.href : address;
    event.respondWith(OWN.has(own) ? fromCopy(own, req) : fromServer(req));
  });
}

/** One of the page's own files: the copy answers, the network only if the copy has lost it. */
async function fromCopy(address, req) {
  const copy = await caches.open(COPY);
  return (await copy.match(address, { ignoreVary: true })) || fetch(req);
}

/** Anything else from this server: ask the server, and fall back to a copy if there is one. */
async function fromServer(req) {
  try {
    return await fetch(req);
  } catch (err) {
    const copy = await caches.open(COPY);
    const kept = await copy.match(req, { ignoreSearch: true, ignoreVary: true });
    if (kept) return kept;
    throw err;
  }
}
