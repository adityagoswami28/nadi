// Nadi: the icon set. Drawn by hand as loose line drawings (round caps, slightly uneven curves)
// so the page feels like ink on paper. These strings are our own static markup, so building them
// with innerHTML is safe; nothing from the API ever passes through here.

const A = 'fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"';

const ICONS = {
  // --- the six vitals
  cpu: `<g ${A}><rect x="6.6" y="6.6" width="10.8" height="10.8" rx="2.6"/><path d="M10.1 10.2h3.9v3.7h-3.9z"/><path d="M9.6 3.6v3M14.4 3.6v3M9.6 17.4v3M14.4 17.4v3M3.6 9.6h3M3.6 14.4h3M17.4 9.6h3M17.4 14.4h3"/></g>`,
  memory: `<g ${A}><path d="M3.4 8.4c0-.7.5-1.2 1.2-1.2h14.8c.7 0 1.2.5 1.2 1.2v6.4H3.4z"/><path d="M7.4 10.2v2.2M11 10.2v2.2M14.6 10.2v2.2"/><path d="M5.4 14.8v2.6M9.2 14.8v2.6M13 14.8v2.6M16.8 14.8v2.6"/></g>`,
  storage: `<g ${A}><ellipse cx="12" cy="6.6" rx="7.4" ry="2.9"/><path d="M4.6 6.6v10.9c0 1.6 3.3 2.9 7.4 2.9s7.4-1.3 7.4-2.9V6.6"/><path d="M4.6 12.1c0 1.6 3.3 2.9 7.4 2.9s7.4-1.3 7.4-2.9"/></g>`,
  battery: `<g ${A}><rect x="3.2" y="7.8" width="15.8" height="8.6" rx="2.3"/><path d="M21.3 10.8v2.6"/><path d="M6.4 10.6v3M9.4 10.6v3"/></g>`,
  temperature: `<g ${A}><path d="M12 3.4a2.3 2.3 0 0 0-2.3 2.3v7.9a4.2 4.2 0 1 0 4.6 0V5.7A2.3 2.3 0 0 0 12 3.4z"/><path d="M12 8.8v5.6"/></g><circle cx="12" cy="16.9" r="1.5" fill="currentColor"/>`,
  network: `<g ${A}><path d="M3.4 9.6a12.6 12.6 0 0 1 17.2 0"/><path d="M6.5 13.1a8.1 8.1 0 0 1 11 0"/><path d="M9.6 16.4a3.7 3.7 0 0 1 4.8 0"/></g><circle cx="12" cy="19.3" r="1.1" fill="currentColor"/>`,

  // --- status (the shape differs per level, so colour is never the only cue)
  ok: `<g ${A}><circle cx="12" cy="12" r="8.6"/><path d="M8.2 12.4l2.6 2.6 5-5.4"/></g>`,
  watch: `<g ${A}><path d="M2.8 12s3.4-5.9 9.2-5.9 9.2 5.9 9.2 5.9-3.4 5.9-9.2 5.9S2.8 12 2.8 12z"/><circle cx="12" cy="12" r="2.5"/></g>`,
  warn: `<g ${A}><path d="M12 4.2l8.4 14.6H3.6z"/><path d="M12 10v4.2"/></g><circle cx="12" cy="16.6" r="1" fill="currentColor"/>`,
  crit: `<g ${A}><path d="M8.5 3.6h7l4.9 4.9v7l-4.9 4.9h-7l-4.9-4.9v-7z"/><path d="M12 7.8v5"/></g><circle cx="12" cy="15.9" r="1.05" fill="currentColor"/>`,
  info: `<g ${A}><circle cx="12" cy="12" r="8.6"/><path d="M12 11v5"/></g><circle cx="12" cy="8" r="1" fill="currentColor"/>`,
  good: `<g ${A}><path d="M5.2 12.6l4.3 4.3 9.3-10"/></g>`,
  unknown: `<g ${A}><circle cx="12" cy="12" r="8.6" stroke-dasharray="2.5 3.2"/></g>`,

  // --- journal kinds
  boot: `<g ${A}><path d="M3.4 17.6h17.2"/><path d="M6.8 17.6a5.2 5.2 0 0 1 10.4 0"/><path d="M12 6v2.6M5.2 9.2l1.8 1.8M18.8 9.2L17 11"/></g>`,
  sunrise: `<g ${A}><path d="M3.4 17.6h17.2"/><path d="M6.8 17.6a5.2 5.2 0 0 1 10.4 0"/><path d="M12 6v2.6M5.2 9.2l1.8 1.8M18.8 9.2L17 11"/></g>`,
  power: `<g ${A}><path d="M9 3.6v4.2M15 3.6v4.2"/><path d="M6.4 7.8h11.2v3.4a5.6 5.6 0 0 1-11.2 0z"/><path d="M12 16.8v3.6"/></g>`,
  service: `<g ${A}><path d="M5.2 14.2c1.4 3.6 4 5.4 6.8 5.4s5.4-1.8 6.8-5.4c-2.2 1-4.4 1.5-6.8 1.5s-4.6-.5-6.8-1.5z"/><path d="M12 4.4c1.7 2.2 2.8 3.8 2.8 5.5a2.8 2.8 0 0 1-5.6 0c0-1.7 1.1-3.3 2.8-5.5z"/></g>`,
  door: `<g ${A}><path d="M6.4 20.4V8.6a5.6 5.6 0 0 1 11.2 0v11.8"/><path d="M4.4 20.4h15.2"/></g><circle cx="14.4" cy="13.4" r="1" fill="currentColor"/>`,
  temp: `<g ${A}><path d="M12 3.4a2.3 2.3 0 0 0-2.3 2.3v7.9a4.2 4.2 0 1 0 4.6 0V5.7A2.3 2.3 0 0 0 12 3.4z"/><path d="M12 8.8v5.6"/></g><circle cx="12" cy="16.9" r="1.5" fill="currentColor"/>`,
  disk: `<g ${A}><ellipse cx="12" cy="6.6" rx="7.4" ry="2.9"/><path d="M4.6 6.6v10.9c0 1.6 3.3 2.9 7.4 2.9s7.4-1.3 7.4-2.9V6.6"/><path d="M4.6 12.1c0 1.6 3.3 2.9 7.4 2.9s7.4-1.3 7.4-2.9"/></g>`,
  mem: `<g ${A}><path d="M3.4 8.4c0-.7.5-1.2 1.2-1.2h14.8c.7 0 1.2.5 1.2 1.2v6.4H3.4z"/><path d="M7.4 10.2v2.2M11 10.2v2.2M14.6 10.2v2.2"/><path d="M5.4 14.8v2.6M9.2 14.8v2.6M13 14.8v2.6M16.8 14.8v2.6"/></g>`,
  net: `<g ${A}><path d="M3.4 9.6a12.6 12.6 0 0 1 17.2 0"/><path d="M6.5 13.1a8.1 8.1 0 0 1 11 0"/><path d="M9.6 16.4a3.7 3.7 0 0 1 4.8 0"/></g><circle cx="12" cy="19.3" r="1.1" fill="currentColor"/>`,
  update: `<g ${A}><path d="M19.6 12a7.6 7.6 0 1 1-2.6-5.7"/><path d="M19.8 4.4v4.2h-4.2"/></g>`,
  job: `<g ${A}><path d="M18.6 14.6A7.6 7.6 0 0 1 9.4 5.4a7.6 7.6 0 1 0 9.2 9.2z"/></g>`,
  nadi: `<g ${A}><path d="M2.8 15.4c2.4 0 2.5-4.8 4.7-4.8s2.4 4.8 4.6 4.8 2.3-4.8 4.5-4.8 2.3 4.8 4.6 4.8"/></g><circle cx="7.5" cy="6.4" r="1.2" fill="currentColor"/><circle cx="12" cy="5.2" r="1.2" fill="currentColor"/><circle cx="16.5" cy="6.4" r="1.2" fill="currentColor"/>`,

  // --- small helpers
  down: `<g ${A}><path d="M12 4.6v14M6.6 13.4l5.4 5.4 5.4-5.4"/></g>`,
  up: `<g ${A}><path d="M12 19.4v-14M6.6 10.6L12 5.2l5.4 5.4"/></g>`,
  chevron: `<g ${A}><path d="M9.4 5.8l6 6.2-6 6.2"/></g>`,
  clock: `<g ${A}><circle cx="12" cy="12" r="8.4"/><path d="M12 7.4v5l3.2 2"/></g>`,
  keyboard: `<g ${A}><rect x="2.8" y="6.6" width="18.4" height="10.8" rx="2.4"/><path d="M6.6 10.4h.1M10.2 10.4h.1M13.8 10.4h.1M17.4 10.4h.1M8.2 14h7.6"/></g>`,
  fan: `<g ${A}><circle cx="12" cy="12" r="1.5"/><path d="M12 10.5c-.8-3 .2-6 2.6-6.6 1.6 2-.2 4.8-2.6 6.6z"/><path d="M13.5 12c3-.8 6 .2 6.6 2.6-2 1.6-4.8-.2-6.6-2.6z"/><path d="M12 13.5c.8 3-.2 6-2.6 6.6-1.6-2 .2-4.8 2.6-6.6z"/><path d="M10.5 12c-3 .8-6-.2-6.6-2.6 2-1.6 4.8.2 6.6 2.6z"/></g>`,
  table: `<g ${A}><rect x="3.6" y="5" width="16.8" height="14" rx="2.2"/><path d="M3.6 9.8h16.8M3.6 14.4h16.8M9.6 5v14"/></g>`,
  chart: `<g ${A}><path d="M3.6 18.6l4.8-6.2 3.8 3 4.2-7.6 4 4.4"/></g>`,
  plug: `<g ${A}><path d="M9 3.6v4.2M15 3.6v4.2"/><path d="M6.4 7.8h11.2v3.4a5.6 5.6 0 0 1-11.2 0z"/><path d="M12 16.8v3.6"/></g>`,
  bolt: `<g ${A}><path d="M13 3.4L5.8 13.2h5.4L10.4 20.6l7.8-10.4h-5.6z"/></g>`,
  leaf: `<g ${A}><path d="M5 19c0-8 5-13.4 14.4-14.2C19.2 14 14 19 6 19z"/><path d="M5 19l7.4-7.6"/></g>`,
  laptop: `<g ${A}><rect x="5" y="5.4" width="14" height="9.6" rx="1.6"/><path d="M2.8 18.4h18.4l-1.6-3.4H4.4z"/></g>`,
  phone: `<g ${A}><rect x="7.2" y="3" width="9.6" height="18" rx="2.4"/><path d="M10.8 17.8h2.4"/></g>`,
  device: `<g ${A}><rect x="3.6" y="5" width="16.8" height="11" rx="2"/><path d="M9 20h6M12 16v4"/></g>`,
  direct: `<g ${A}><path d="M4 12h16M14.6 6.6L20 12l-5.4 5.4"/></g>`,
  relay: `<g ${A}><path d="M3.6 16.6c2.6 0 3-9.2 6-9.2s2.8 9.2 5.4 9.2 2.6-4.6 5.4-4.6"/></g>`,
};

const ART_A = 'fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"';

// Little section illustrations, 48 x 48. `.art-dab` is a soft wash of accent colour behind the ink.
const ART = {
  lamp: `<path class="art-dab" d="M24 9c4.6 5.6 7 9.6 7 13.4a7 7 0 0 1-14 0c0-3.8 2.4-7.8 7-13.4z"/>
    <g ${ART_A}><path d="M24 11.4c3.6 4.6 5.4 7.8 5.4 10.8a5.4 5.4 0 0 1-10.8 0c0-3 1.8-6.200 5.4-10.8z"/><path d="M24 19.200c1.200 1.600 1.800 2.800 1.800 3.800"/>
    <path d="M8.600 29.400c2.400 6.600 8.200 10.200 15.400 10.200s13-3.600 15.400-10.200c-4.800 2-9.800 3-15.400 3s-10.600-1-15.400-3z"/><path d="M38.800 30.400c2.600-.8 4.400-.4 5 .8"/></g>`,
  arch: `<path class="art-dab" d="M15 40V20a9 9 0 0 1 18 0v20z"/>
    <g ${ART_A}><path d="M12.400 40.200V19.600a11.600 11.600 0 0 1 23.200 0v20.600"/><path d="M8 40.200h32"/><path d="M17.400 40V20.600a6.600 6.600 0 0 1 6.600-6.600l5.800 3.400v25.800l-5.800-3.200"/><path d="M26.200 28.600v2.600"/></g>`,
  moon: `<path class="art-dab" d="M33.600 29.200A13.600 13.600 0 0 1 17.200 12.800a13.600 13.600 0 1 0 16.400 16.400z"/>
    <g ${ART_A}><path d="M35.400 29.800A14.800 14.800 0 0 1 17.400 11.800a14.800 14.800 0 1 0 18 18z"/><path d="M31.400 9.400v5.200M28.800 12h5.200"/><path d="M39.400 17.800v3.200M37.800 19.400H41"/></g><circle cx="25.600" cy="20.400" r="1" fill="currentColor"/>`,
  book: `<path class="art-dab" d="M24 14.600c-3.800-2.600-8.800-3.200-14.600-2.200v22.400c5.800-1 10.800-.4 14.600 2.200z"/>
    <g ${ART_A}><path d="M24 14.600c-3.800-2.600-8.800-3.200-14.600-2.200v22.400c5.800-1 10.800-.4 14.600 2.200 3.800-2.600 8.800-3.200 14.600-2.200V12.400c-5.800-1-10.800-.4-14.600 2.200z"/><path d="M24 14.600V37"/><path d="M13.400 18.400c2.400-.2 4.600 0 6.600.8M13.400 23.400c2.400-.2 4.600 0 6.600.8M28 19.200c2-.8 4.200-1 6.600-.8"/></g>`,
  wheel: `<circle class="art-dab" cx="24" cy="24" r="10"/>
    <g ${ART_A}><circle cx="24" cy="24" r="15.400"/><circle cx="24" cy="24" r="3.200"/><path d="M24 8.600v12.200M24 27.200v12.200M8.600 24h12.200M27.200 24h12.200M13.100 13.100l8.600 8.600M26.300 26.300l8.600 8.600M13.100 34.900l8.600-8.600M26.300 21.700l8.600-8.600"/></g>`,
  laptop: `<path class="art-dab" d="M12.600 13.600h22.800v15.200H12.600z"/>
    <g ${ART_A}><rect x="10.400" y="11.400" width="27.200" height="19.400" rx="2.600"/><path d="M5.200 37h37.600l-3.400-6.200H8.600z"/><path d="M20.600 34h6.800"/><path d="M19.400 21.600c1.400 0 1.500-2.800 2.800-2.800s1.400 2.800 2.700 2.800 1.400-2.800 2.700-2.800"/></g>`,
};

function make(markup, viewBox, cls) {
  const tpl = document.createElement("template");
  tpl.innerHTML = `<svg viewBox="${viewBox}" aria-hidden="true" focusable="false" class="${cls}">${markup}</svg>`;
  return tpl.content.firstChild;
}

/** An icon as an SVG element. Unknown names give a quiet dotted circle. */
export function icon(name, cls = "") {
  return make(ICONS[name] || ICONS.unknown, "0 0 24 24", ("ico " + cls).trim());
}

export function art(name) {
  return make(ART[name] || "", "0 0 48 48", "art");
}

export const hasIcon = (name) => Object.prototype.hasOwnProperty.call(ICONS, name);

/** Fill every [data-icon] and [data-art] placeholder in the static page. */
export function hydrateIcons(root = document) {
  for (const el of root.querySelectorAll("[data-icon]")) {
    if (!el.firstChild) el.append(icon(el.dataset.icon));
  }
  for (const el of root.querySelectorAll("[data-art]")) {
    if (!el.firstChild) el.append(art(el.dataset.art));
  }
}

export const LEVEL_WORD = { ok: "All is well", watch: "Keep an eye", warn: "Needs a look", crit: "Act now" };

/** icon + word for a level: the pair that carries status (never colour alone). */
export function levelIcon(level) {
  const name = ["ok", "watch", "warn", "crit", "info", "good"].includes(level) ? level : "unknown";
  return icon(name, "lvl lvl-" + name);
}
