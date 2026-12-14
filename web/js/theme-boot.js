/* Nadi: sets the theme before the first paint.
   A classic, render-blocking script on purpose (the server's CSP forbids inline scripts).
   Order of say: ?theme=light|dark in the URL (this load only), then the saved choice, then the system. */
(function () {
  var root = document.documentElement;
  var pref = "auto";
  var forced = null;
  try {
    var q = new URLSearchParams(location.search).get("theme");
    if (q === "light" || q === "dark") forced = q;
  } catch (e) { /* old browser: ignore */ }
  try {
    var saved = localStorage.getItem("nadi-theme");
    if (saved === "light" || saved === "dark" || saved === "auto") pref = saved;
  } catch (e) { /* private mode: ignore */ }
  var systemDark = false;
  try { systemDark = window.matchMedia("(prefers-color-scheme: dark)").matches; } catch (e) { /* ignore */ }
  var theme = forced || (pref === "auto" ? (systemDark ? "dark" : "light") : pref);
  root.dataset.theme = theme;
  root.dataset.themePref = forced ? "forced" : pref;
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", theme === "dark" ? "#0f1124" : "#f3ede1");
})();
