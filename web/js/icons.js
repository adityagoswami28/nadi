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
  // someone stopped or started a demo from this page: a switch that was flipped
  action: `<g ${A}><path d="M8 7.3h8c2.7 0 4.7 2 4.7 4.7s-2 4.7-4.7 4.7H8c-2.7 0-4.7-2-4.7-4.7s2-4.7 4.700-4.700z"/></g><circle cx="15.800" cy="12" r="2.100" fill="currentColor"/>`,
  nadi: `<g ${A}><path d="M2.8 15.4c2.4 0 2.5-4.8 4.7-4.8s2.4 4.8 4.6 4.8 2.3-4.8 4.5-4.8 2.3 4.8 4.6 4.8"/></g><circle cx="7.5" cy="6.4" r="1.2" fill="currentColor"/><circle cx="12" cy="5.2" r="1.2" fill="currentColor"/><circle cx="16.5" cy="6.4" r="1.2" fill="currentColor"/>`,
  // the journal as a tab on the phone: the open book of its section, at icon size
  book: `<g ${A}><path d="M12 7.300c-1.900-1.300-4.400-1.600-7.300-1.100v11.200c2.900-.5 5.400-.2 7.300 1.100 1.900-1.300 4.400-1.600 7.300-1.100V6.200c-2.900-.5-5.400-.2-7.300 1.100z"/><path d="M12 7.300v11.200"/></g>`,

  // --- small helpers
  down: `<g ${A}><path d="M12 4.6v14M6.6 13.4l5.4 5.4 5.4-5.4"/></g>`,
  up: `<g ${A}><path d="M12 19.4v-14M6.6 10.6L12 5.2l5.4 5.4"/></g>`,
  chevron: `<g ${A}><path d="M9.4 5.8l6 6.2-6 6.2"/></g>`,
  calendar: `<g ${A}><path d="M6.4 5.6h11.2c1.200 0 2 .8 2 2v10.200c0 1.200-.8 2-2 2H6.4c-1.200 0-2-.8-2-2V7.600c0-1.200.8-2 2-2z"/><path d="M4.4 10c5-.3 10.200-.3 15.200 0"/><path d="M8.600 3.600v3.400M15.400 3.600v3.400"/><path d="M8.300 13.600h.01M12 13.600h.01M15.700 13.600h.01M8.300 16.800h.01M12 16.800h.01"/></g>`,
  clock: `<g ${A}><circle cx="12" cy="12" r="8.4"/><path d="M12 7.4v5l3.2 2"/></g>`,
  // Rewind: a clock whose hand of time turns back (the arrow runs the other way round)
  rewind: `<g ${A}><path d="M4.900 9.400A7.600 7.600 0 1 1 4.500 13.300"/><path d="M2.700 7.300l2.300 2.300 2.600-1.900"/><path d="M12 7.800v4.500l-2.700 1.800"/></g>`,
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

  // --- shared folders (share is also a journal kind), and copying an address
  share: `<g ${A}><path d="M3.6 17.8V7.2c0-.9.7-1.6 1.6-1.6h3.9l2.1 2.3h7.6c.9 0 1.6.7 1.6 1.6v8.3c0 .9-.7 1.6-1.6 1.6H5.2c-.9 0-1.6-.7-1.6-1.6z"/><path d="M3.8 11.4h16.4"/></g>`,
  copy: `<g ${A}><rect x="8.8" y="8.6" width="11" height="11.6" rx="2.4"/><path d="M15.4 5.6c-.3-1-1-1.6-2.1-1.6H6.6c-1.4 0-2.4 1-2.4 2.4v7.2c0 1.1.6 1.9 1.6 2.2"/></g>`,

  // --- the note and the agent (agent is also a journal kind: a lens held over the pulse)
  agent: `<g ${A}><circle cx="10.7" cy="10.7" r="6.5"/><path d="M15.5 15.5l4.9 4.9"/><path d="M7.7 11c.9 0 .9-1.9 1.7-1.9s1 3.4 1.8 3.4.9-1.5 2.5-1.5"/></g>`,
  mend: `<g ${A}><path d="M12 20.4v-8"/><path d="M12 15c-3.6.2-5.9-1.6-6.5-5.1 3.6-.4 5.9 1.4 6.5 5.1z"/><path d="M12 12.4c0-3.9 2.2-6.3 6.5-6.9.2 4.3-2 6.7-6.5 6.9z"/></g>`,
  person: `<g ${A}><circle cx="12" cy="8.2" r="3.5"/><path d="M5.2 19.8c.7-4 3.3-6 6.8-6s6.1 2 6.8 6"/></g>`,
  out: `<g ${A}><path d="M7.4 16.6l9.2-9.2"/><path d="M9.4 7.2h7.4v7.4"/></g>`,
  close: `<g ${A}><path d="M6.8 6.8l10.4 10.4M17.2 6.8L6.8 17.2"/></g>`,

  // --- demos: one started in a terminal, and the two things a button there does
  terminal: `<g ${A}><rect x="3.2" y="5.2" width="17.6" height="13.6" rx="2.6"/><path d="M7.4 9.800l2.800 2.200-2.800 2.200M12.800 14.600h3.800"/></g>`,
  stop: `<g ${A}><rect x="6.2" y="6.2" width="11.6" height="11.6" rx="2.8"/></g>`,
  restart: `<g ${A}><path d="M18.900 13.400a7 7 0 1 1-1.700-6.100l1.900 1.900"/><path d="M19.300 4.900v4.400h-4.400"/></g>`,
  start: `<g ${A}><path d="M8.400 5.600c3.400 1.900 6.600 4 9.600 6.400-3 2.400-6.200 4.500-9.600 6.400z"/></g>`,

  // --- containers and Open (1.5): a box on its way, a container held, and the whole wide world
  container: `<g ${A}><path d="M4.200 8.400l7.800-3.800 7.800 3.800v7.400L12 19.600l-7.800-3.800z"/><path d="M4.400 8.600L12 12.300l7.600-3.700M12 12.300v7.100"/><path d="M8.200 6.500l7.700 3.800"/></g>`,
  pause: `<g ${A}><path d="M9 6.400v11.200M15 6.400v11.200"/></g>`,
  globe: `<g ${A}><circle cx="12" cy="12" r="8.500"/><path d="M3.700 10.200c5.500 1.300 11.100 1.300 16.600 0M4 15.200c5.300 1.100 10.700 1.100 16 0"/><path d="M12 3.500c-2.600 2.600-3.800 5.400-3.800 8.500s1.200 5.900 3.800 8.500c2.600-2.600 3.800-5.400 3.800-8.500S14.600 6.100 12 3.500z"/></g>`,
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
  // the record: a leaf of a wall calendar, a mark for each day, one day ringed
  calendar: `<path class="art-dab" d="M12.400 22.600h23.800v13.800c0 1.400-1 2.400-2.400 2.400H14.800c-1.400 0-2.400-1-2.400-2.400z"/>
    <g ${ART_A}><path d="M12.800 11.800h22.400c1.900 0 3.200 1.300 3.200 3.200v21.400c0 1.900-1.300 3.200-3.200 3.200H12.800c-1.900 0-3.200-1.300-3.200-3.200V15c0-1.900 1.300-3.200 3.200-3.200z"/><path d="M9.600 19.800c9.400-.5 19.200-.5 28.800 0"/><path d="M17.200 8.400v6M30.800 8.400v6"/>
    <path d="M16 26.400h.1M21.400 26.400h.1M26.800 26.400h.1M32.200 26.400h.1M16 33h.1M21.400 33h.1"/><circle cx="27.400" cy="33" r="2.600"/></g>`,
  // shared folders: an open folder with a picture looking out of it
  folder: `<path class="art-dab" d="M11.6 22.4h29.8l-4.6 16.2H7.8z"/>
    <g ${ART_A}><path d="M7.6 38.2V12.8c0-1.4 1-2.4 2.4-2.4h7.4l3.6 4h2.4"/><path d="M7.8 38.6l4.4-14.8c.3-.9 1-1.4 1.9-1.4h26c1.2 0 1.9 1 1.6 2.1l-3.9 12.8c-.3.9-1 1.4-1.9 1.4H8.4"/>
    <path d="M22.4 22.2V9.8c0-1 .7-1.7 1.7-1.7h11.2c1 0 1.7.7 1.7 1.7v12.4"/><path d="M25.2 18.6l3-3.8 2.2 2.4 1.5-1.5 2.3 2.9"/></g><circle cx="32.4" cy="12" r="1" fill="currentColor"/>`,
  // containers: two boxes stacked, the way a ship carries them
  crate: `<path class="art-dab" d="M9.4 26h29.2v12.800H9.400z"/>
    <g ${ART_A}><rect x="8.400" y="24.200" width="31.200" height="15.800" rx="2"/><path d="M14.600 24.200V40M20.800 24.200V40M27.200 24.200V40M33.400 24.200V40"/>
    <rect x="14.800" y="9.400" width="18.400" height="14.800" rx="2"/><path d="M20.800 9.400v14.800M27.200 9.400v14.800"/></g>`,
  // the server card: the machine as a cabinet of three drawers, a light on each
  rack: `<path class="art-dab" d="M13.200 29.400h21.600v9.200H13.200z"/>
    <g ${ART_A}><rect x="11.400" y="8.400" width="25.200" height="31.200" rx="2.600"/><path d="M11.400 18.800h25.200M11.400 29.200h25.200"/>
    <path d="M16.200 13.600h.1M16.200 24h.1M16.200 34.400h.1"/><path d="M25.600 13.600h6.200M25.600 24h6.200M25.600 34.400h6.200"/></g>`,
  // demos: a paper boat, folded for the occasion and left afloat
  boat: `<path class="art-dab" d="M16.400 25.800L24 11.800l7.600 14z"/>
    <g ${ART_A}><path d="M5.600 25.800c12.200.5 24.600.5 36.800 0l-7.400 9.800H13z"/><path d="M15.400 26L24 10.400 32.600 26"/><path d="M24 10.400V26"/>
    <path d="M5.400 41.200c2.400 0 2.600-2.200 4.800-2.200s2.400 2.200 4.800 2.200 2.600-2.200 4.800-2.200 2.400 2.200 4.800 2.200 2.600-2.200 4.800-2.200 2.400 2.200 4.800 2.200 2.600-2.200 4.800-2.200 2.400 2.200 3.600 2.200"/></g>`,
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
