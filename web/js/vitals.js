// Nadi: what each of the six vitals says right now, in one place, so the lotus, the tiles and the
// detail views always agree. The marks come from the server (snapshot.thresholds), so the page's
// colours and the verdict are judged by the same numbers; the table in API.md is the fallback.

import { isNum, pct, num, bytesOf, duration, rate, ghz, temp } from "./format.js";
import { state, mainDisk } from "./store.js";

export const VITALS = ["cpu", "memory", "storage", "battery", "temperature", "network"];
export const VITAL_NAME = { cpu: "CPU", memory: "Memory", storage: "Storage", battery: "Battery", temperature: "Temperature", network: "Network" };

const ORDER = ["ok", "watch", "warn", "crit"];
export const worse = (a, b) => (ORDER.indexOf(b) > ORDER.indexOf(a) ? b : a);
export const levelRank = (l) => Math.max(0, ORDER.indexOf(l));

/** Which vital an issue belongs to, from its key ("temp.cpu" belongs to temperature). */
export function vitalOfIssue(key) {
  const k = String(key || "").toLowerCase();
  if (/^(temp|heat|fan)/.test(k)) return "temperature";
  if (/^(mem|swap|ram)/.test(k)) return "memory";
  if (/^(disk|storage|ssd|nvme)/.test(k)) return "storage";
  if (/^(power|batt|ac|charger)/.test(k)) return "battery";
  if (/^(net|internet|wifi|ping|tailscale)/.test(k)) return "network";
  if (/^(load|cpu)/.test(k)) return "cpu";
  return null;
}

/** Where in the page an issue lives when it is not about a vital. */
export function sectionOfIssue(key) {
  const k = String(key || "").toLowerCase();
  if (/^(service|unit|probe)/.test(k)) return "sec-services";
  if (/^container/.test(k)) return "sec-containers";
  if (/^(door|way|ssh|cockpit)/.test(k)) return "sec-doors";
  if (/^share/.test(k)) return "sec-shares";
  if (/^(job|backup|update|reboot|restart)/.test(k)) return "sec-night";
  return null;
}

// ---------------------------------------------------------------- the marks

/** The verdict's rules when the server does not send them (an older backend). Same as API.md. */
export const DEFAULT_MARKS = Object.freeze({
  cpu_temp: [80, 90, 97], ssd_temp: [70, 78, 83], mem_available: [15, 8, 4], swap_used: [50, 80],
  disk_used: [80, 90, 95], battery_health: 70, battery_low: 20, disk_days: 14,
});

let marksOf = null, marksNow = DEFAULT_MARKS;

/**
 * The marks in use on this server: snapshot.thresholds, key by key, with the default for any key
 * that is missing or not the shape it should be. Worked out once per snapshot, not per reading.
 */
export function marks(s = state) {
  const th = s?.thresholds;
  if (!th || typeof th !== "object") return DEFAULT_MARKS;
  if (th === marksOf) return marksNow;
  const out = {};
  for (const [key, def] of Object.entries(DEFAULT_MARKS)) {
    const v = th[key];
    if (Array.isArray(def)) out[key] = Array.isArray(v) && v.length >= def.length && v.slice(0, def.length).every(isNum) ? v.slice(0, def.length) : def;
    else out[key] = isNum(v) ? v : def;
  }
  marksOf = th;
  marksNow = out;
  return out;
}

/** Rising marks (heat, fullness): the highest one reached. Two marks give watch and warn only. */
const reached = (v, [watch, warn, crit]) => (isNum(crit) && v >= crit ? "crit" : v >= warn ? "warn" : v >= watch ? "watch" : "ok");

export function swapLevel(p, th = marks()) {
  return isNum(p) ? reached(p, th.swap_used) : "ok";
}

export function memLevel(m, th = marks()) {
  if (!m) return "ok";
  let availPct = null;
  if (isNum(m.available) && isNum(m.total) && m.total > 0) availPct = (m.available / m.total) * 100;
  else if (isNum(m.pct)) availPct = 100 - m.pct;
  let lvl = "ok";
  const [watch, warn, crit] = th.mem_available;       // falling marks: less available is worse
  if (isNum(availPct)) lvl = availPct < crit ? "crit" : availPct < warn ? "warn" : availPct < watch ? "watch" : "ok";
  return worse(lvl, swapLevel(m.swap_pct, th));
}

export function diskLevel(p, th = marks()) {
  return isNum(p) ? reached(p, th.disk_used) : "ok";
}

/** A battery's health against new: a watch below the mark, and only ever a watch. */
export function healthLevel(p, th = marks()) {
  return isNum(p) && p < th.battery_health ? "watch" : "ok";
}

export function batteryLevel(b, th = marks()) {
  if (!b || b.present === false) return "ok";
  let lvl = "ok";
  if (b.on_ac === false || b.status === "Discharging") lvl = isNum(b.pct) && b.pct < th.battery_low ? "crit" : "warn";
  return worse(lvl, healthLevel(b.health_pct, th));
}

export function tempLevel(c, kind = "cpu", th = marks()) {
  return isNum(c) ? reached(c, kind === "ssd" ? th.ssd_temp : th.cpu_temp) : "ok";
}

export function cpuLevel(cpu) {
  const l5 = cpu?.load?.[1], th = cpu?.threads;
  if (!isNum(l5) || !isNum(th) || th <= 0) return "ok";
  return l5 > 2 * th ? "warn" : l5 > th ? "watch" : "ok";
}

export function netLevel(net) {
  return net?.ping?.internet_ok === false ? "warn" : "ok";
}

export function effortWord(p) {
  if (!isNum(p)) return "No reading";
  return p < 15 ? "Resting" : p < 45 ? "Working" : p < 80 ? "Busy" : "Flat out";
}

export function fansLine(fans) {
  const rpms = (fans || []).map((f) => f?.rpm).filter(isNum);
  if (!rpms.length) return null;
  const top = Math.max(...rpms);
  return top > 0 ? `Fans at ${num(top)} rpm` : "Fans resting";
}

export function batteryWords(b, short = false) {
  if (!b || b.present === false) return "No battery found";
  const st = b.status;
  if (b.on_ac === false || st === "Discharging") {
    const left = duration(b.time_left_s);
    if (short) return left ? `${left} left` : "On battery";
    return left ? `On battery, ${left} left` : "On battery";
  }
  if (st === "Full") return "Full, on the charger";
  if (st === "Charging") return "Charging";
  if (st === "Not charging") return "Plugged in, holding its charge";
  if (b.on_ac) return "On the charger";
  return "No reading";
}

/**
 * Everything the tiles and the lotus need, computed once per reading.
 * Each entry: { level, value, unit, sub, pct, raw }.
 */
export function readVitals(s) {
  const issues = Array.isArray(s.verdict?.issues) ? s.verdict.issues : [];
  const fromIssues = {};
  for (const it of issues) {
    const v = vitalOfIssue(it?.key);
    if (v) fromIssues[v] = worse(fromIssues[v] || "ok", ORDER.includes(it.level) ? it.level : "ok");
  }
  const flag = (name, own) => worse(own, fromIssues[name] || "ok");

  const cpu = s.cpu || {};
  const mem = s.mem || {};
  const disk = mainDisk(s);
  const bat = s.battery || null;
  const temps = s.temps || {};
  const io = s.net_io || {};

  const cpuSub = isNum(cpu.pct) && isNum(cpu.load?.[0]) ? `${effortWord(cpu.pct)} · load ${num(cpu.load[0], 2, true)}` : "";
  const hasBattery = !!bat && bat.present !== false;

  return {
    cpu: {
      level: flag("cpu", cpuLevel(cpu)), raw: cpu.pct, value: num(cpu.pct), unit: "%",
      sub: cpuSub || effortWord(cpu.pct), pct: cpu.pct,
    },
    memory: {
      level: flag("memory", memLevel(mem)), raw: mem.pct, value: num(mem.pct), unit: "%",
      sub: bytesOf(mem.used, mem.total) ? bytesOf(mem.used, mem.total) + " in use" : "No reading", pct: mem.pct,
      meterLevel: memLevel(mem),
    },
    storage: {
      level: flag("storage", diskLevel(disk?.pct)), raw: disk?.pct, value: num(disk?.pct), unit: "%",
      sub: bytesOf(disk?.used, disk?.total) ? bytesOf(disk.used, disk.total) + " used" : "No reading", pct: disk?.pct,
      meterLevel: diskLevel(disk?.pct),
    },
    battery: {
      level: flag("battery", batteryLevel(bat)), raw: hasBattery ? bat.pct : null, value: hasBattery ? num(bat.pct) : null, unit: "%",
      // a moment of the past (Rewind) keeps the charge alone: never "no reading", never "no battery"
      sub: s.rewound === true && hasBattery ? "Only the charge kept" : batteryWords(bat, true), pct: hasBattery ? bat.pct : null, present: hasBattery,
      meterLevel: batteryLevel(bat),
    },
    temperature: {
      // Only the verdict can flag heat: its rules need the heat to stay (2 minutes, or 10 seconds at 97 °C).
      // One hot second while the chip sprints is normal here and must not raise a flag.
      level: flag("temperature", "ok"), raw: temps.cpu_c, value: num(temps.cpu_c), unit: "°C",
      sub: fansLine(temps.fans) || (isNum(temps.cpu_crit_c) ? "Limit " + temp(temps.cpu_crit_c) : isNum(temps.cpu_c) ? "CPU" : "No sensor answered"),
    },
    network: {
      level: flag("network", netLevel(s.net)), raw: io.rx_bps,
      sub: rate(io.tx_bps) ? "Up " + rate(io.tx_bps) : "No reading",
    },
  };
}

export { pct };
