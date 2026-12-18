// Nadi: turning raw readings into plain words. Everything here is null-safe:
// a missing reading gives null (callers show a placeholder), never "NaN".

const LOCALE = (typeof navigator !== "undefined" && navigator.language) || undefined;
export const BLANK = "··";

const nfCache = new Map();
function nf(min, max) {
  const k = min + ":" + max;
  let f = nfCache.get(k);
  if (!f) {
    f = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: min, maximumFractionDigits: max });
    nfCache.set(k, f);
  }
  return f;
}

export const isNum = (v) => typeof v === "number" && Number.isFinite(v);

/** A plain number. digits = most decimals; fixed = always that many. */
export function num(v, digits = 0, fixed = false) {
  if (!isNum(v)) return null;
  return nf(fixed ? digits : 0, digits).format(v);
}

export function pct(v, digits = 0) {
  if (!isNum(v)) return null;
  return num(v, digits) + "%";
}

export function temp(v, digits = 0) {
  if (!isNum(v)) return null;
  return num(v, digits) + " °C";
}

/** Bytes as { value, unit } with decimal units (1 GB = 1000 MB), like the label on the box. */
export function bytesParts(b) {
  if (!isNum(b)) return null;
  const a = Math.abs(b);
  if (a < 1000) return { value: num(b, 0), unit: "B" };
  if (a < 1e6) return { value: num(b / 1e3, a < 1e4 ? 1 : 0), unit: "KB" };
  if (a < 1e9) return { value: num(b / 1e6, a < 1e8 ? 1 : 0), unit: "MB" };
  if (a < 1e12) return { value: num(b / 1e9, a < 1e11 ? 1 : 0), unit: "GB" };
  if (a < 1e15) return { value: num(b / 1e12, 2), unit: "TB" };
  return { value: num(b / 1e15, 2), unit: "PB" };
}

export function bytes(b) {
  const p = bytesParts(b);
  return p ? p.value + " " + p.unit : null;
}

const UNIT_SIZE = { B: 1, KB: 1e3, MB: 1e6, GB: 1e9, TB: 1e12, PB: 1e15 };
// one decimal only where it says something: "4.9 of 15.9 GB", "0.2 of 2 GB", but "57 of 500 GB"
const decimalTells = (part, whole) => part < 10 || (part < 100 && whole < 100);

/** "58.0 of 500 GB": both in the unit of the bigger one. */
export function bytesOf(used, total) {
  if (!isNum(used) || !isNum(total)) return null;
  const t = bytesParts(total);
  const div = UNIT_SIZE[t.unit];
  const u = used / div;
  if (used > 0 && u < 0.1) return bytes(used) + " of " + t.value + " " + t.unit;   // "9.4 MB of 4.3 GB"
  return num(u, decimalTells(u, total / div) ? 1 : 0) + " of " + t.value + " " + t.unit;
}

/** The first half of bytesOf() on its own, in its own unit: "57 GB" of 500 GB, "240 GB" or "1.23 TB" of 2 TB. */
export function bytesPart(used, total) {
  const p = bytesParts(used);
  if (!p) return null;
  const div = UNIT_SIZE[p.unit];
  return div >= 1e12 || !isNum(total) || decimalTells(used / div, total / div) ? bytes(used) : num(used / div) + " " + p.unit;
}

export function rateParts(bps) {
  if (!isNum(bps)) return null;
  const a = Math.abs(bps);
  if (a < 1000) return { value: num(bps, 0), unit: "B/s" };
  if (a < 1e6) return { value: num(bps / 1e3, a < 1e5 ? 1 : 0), unit: "KB/s" };
  if (a < 1e9) return { value: num(bps / 1e6, a < 1e8 ? 1 : 0), unit: "MB/s" };
  return { value: num(bps / 1e9, 2), unit: "GB/s" };
}

export function rate(bps) {
  const p = rateParts(bps);
  return p ? p.value + " " + p.unit : null;
}

/** "3 d 19 h", "5 h 12 min", "12 min", "40 s". The two biggest units. */
export function duration(seconds) {
  if (!isNum(seconds)) return null;
  let s = Math.max(0, Math.round(seconds));
  const d = Math.floor(s / 86400); s -= d * 86400;
  const h = Math.floor(s / 3600); s -= h * 3600;
  const m = Math.floor(s / 60); s -= m * 60;
  if (d > 0) return h > 0 ? `${num(d)} d ${h} h` : `${num(d)} d`;
  if (h > 0) return m > 0 ? `${h} h ${m} min` : `${h} h`;
  if (m > 0) return `${m} min`;
  return `${s} s`;
}

const tfCache = new Map();
function dtf(opts) {
  const k = JSON.stringify(opts);
  let f = tfCache.get(k);
  if (!f) { f = new Intl.DateTimeFormat(LOCALE, opts); tfCache.set(k, f); }
  return f;
}

export function clock(ts, withSeconds = false) {
  if (!isNum(ts)) return null;
  return dtf(withSeconds ? { hour: "numeric", minute: "2-digit", second: "2-digit" } : { hour: "numeric", minute: "2-digit" })
    .format(new Date(ts * 1000));
}

export function dateShort(ts) {
  if (!isNum(ts)) return null;
  return dtf({ day: "numeric", month: "short" }).format(new Date(ts * 1000));
}

export function weekday(ts, style = "short") {
  if (!isNum(ts)) return null;
  return dtf({ weekday: style }).format(new Date(ts * 1000));
}

export function dateLong(ts) {
  if (!isNum(ts)) return null;
  return dtf({ weekday: "long", day: "numeric", month: "long" }).format(new Date(ts * 1000));
}

export function dateTime(ts) {
  if (!isNum(ts)) return null;
  return dtf({ weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }).format(new Date(ts * 1000));
}

function dayIndex(ts) {
  const d = new Date(ts * 1000);
  return Math.floor(new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 86400000 + 0.5);
}

/** How many calendar days from now to ts (negative = in the past), in the browser's time zone. */
export function dayDiff(ts, now = Date.now() / 1000) {
  return dayIndex(ts) - dayIndex(now);
}

/**
 * "just now", "5 min ago", "2 h ago", "3 d ago", "2 Dec". Only for things that have happened: a
 * moment that seems to lie ahead means the server's clock and this one disagree by a little, and
 * it reads "just now" too (never "in 0 s").
 */
export function ago(ts, now = Date.now() / 1000) {
  if (!isNum(ts)) return null;
  const s = now - ts;
  if (s < 50) return "just now";
  if (s < 3600) return Math.max(1, Math.round(s / 60)) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago";
  if (s < 86400 * 14) return Math.round(s / 86400) + " d ago";
  return dateShort(ts);
}

/** A moment as people say it: "tonight 03:00", "today 14:10", "yesterday 21:04", "Sat 03:00", "2 Dec". */
export function when(ts, now = Date.now() / 1000) {
  if (!isNum(ts)) return null;
  const dd = dayDiff(ts, now);
  const hour = new Date(ts * 1000).getHours();
  const nowHour = new Date(now * 1000).getHours();
  const c = clock(ts);
  if (dd === 0) {
    if (ts > now && (hour >= 18 || hour < 5)) return "tonight " + c;
    if (ts <= now && hour < 5 && nowHour >= 5) return "last night " + c;
    return "today " + c;
  }
  if (dd === 1) return (hour < 6 && nowHour >= 12 ? "tonight " : "tomorrow ") + c;
  if (dd === -1) return "yesterday " + c;
  if (Math.abs(dd) < 7) return weekday(ts) + " " + c;
  return dateShort(ts) + ", " + c;
}

/** "2:10 to 4:00 PM", "11:30 PM to 1:00 AM": AM or PM once when both share it. */
function clockSpan(a, b) {
  const f = dtf({ hour: "numeric", minute: "2-digit" });
  const half = (ts) => f.formatToParts(new Date(ts * 1000)).find((p) => p.type === "dayPeriod")?.value;
  const from = clock(a), to = clock(b), shared = half(a);
  // only where the half of the day stands last ("2:10 PM"): some languages write it first
  const bare = shared && shared === half(b) && from.endsWith(shared) ? from.slice(0, -shared.length).trimEnd() : from;
  return `${bare} to ${to}`;
}

/** The day of a moment that lies ahead, when it needs one: "" today, else "tonight ", "tomorrow ", "Sun ". */
function dayAhead(ts, now) {
  return dayDiff(ts, now) === 0 ? "" : when(ts, now).slice(0, -clock(ts).length);
}

/** A moment ahead, with its day when that is not today: "2:10 PM", "tonight 3:00 AM", "tomorrow 2:10 PM". */
export function ahead(ts, now = Date.now() / 1000) {
  return isNum(ts) ? dayAhead(ts, now) + clock(ts) : null;
}

/** The end of a stretch that starts at `from`: it names its day only when the clock alone would leave it open. */
export function until(end, from, now = Date.now() / 1000) {
  return (dayDiff(end, from) !== 0 && end - from >= 43200 ? dayAhead(end, now) : "") + clock(end);
}

/** A stretch ahead: "2:10 to 4:00 PM", "tomorrow 11:30 PM to 1:00 AM", "tomorrow 8:00 AM to Sun 3:00 AM". */
export function span(start, end, now = Date.now() / 1000) {
  const to = until(end, start, now);
  return dayAhead(start, now) + (to === clock(end) && end - start < 43200 ? clockSpan(start, end) : `${clock(start)} to ${to}`);
}

/** Heading for a day in the journal. */
export function dayHeading(ts, now = Date.now() / 1000) {
  const dd = dayDiff(ts, now);
  if (dd === 0) return "Today";
  if (dd === -1) return "Yesterday";
  return dateLong(ts);
}

export function ghz(mhz) {
  if (!isNum(mhz)) return null;
  return num(mhz / 1000, 1, true) + " GHz";
}

/** A clock speed as people say it: "4.7 GHz", but "440 MHz" at idle rather than an odd "0.4 GHz". */
export function clockSpeed(mhz) {
  if (!isNum(mhz)) return null;
  return mhz >= 1000 ? ghz(mhz) : num(Math.round(mhz / 10) * 10) + " MHz";
}

export function greeting(d = new Date()) {
  const h = d.getHours();
  if (h >= 5 && h < 12) return "Good morning";
  if (h >= 12 && h < 17) return "Good afternoon";
  if (h >= 17 && h < 22) return "Good evening";
  return "Up late";
}

/** "my-server" becomes "My-Server". */
export function prettyHost(name) {
  if (!name || typeof name !== "string") return "the server";
  return name.split("-").map((p) => (p ? p[0].toUpperCase() + p.slice(1) : p)).join("-");
}

export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

/** Round-number ticks between lo and hi (about `count` of them). */
export function niceTicks(lo, hi, count = 4) {
  if (!(hi > lo)) return [lo];
  const span = hi - lo;
  const raw = span / Math.max(1, count);
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  const step = (norm >= 7.5 ? 10 : norm >= 3.5 ? 5 : norm >= 1.5 ? 2 : 1) * mag;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-6; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : +v.toPrecision(12));
  return out;
}

export function niceCeil(v) {
  if (!(v > 0)) return 1;
  const mag = Math.pow(10, Math.floor(Math.log10(v)));
  const n = v / mag;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * mag;
}
