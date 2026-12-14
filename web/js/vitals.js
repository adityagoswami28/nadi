// Nadi: what each of the six vitals says right now, in one place, so the lotus, the tiles and the
// detail views always agree. Thresholds mirror the table in API.md.

import { isNum, pct, num, bytesOf, duration, rate, ghz, temp } from "./format.js";
import { mainDisk } from "./store.js";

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
  if (/^(door|way|ssh|cockpit)/.test(k)) return "sec-doors";
  if (/^(job|backup|update|reboot|restart)/.test(k)) return "sec-night";
  return null;
}

export function memLevel(m) {
  if (!m) return "ok";
  let availPct = null;
  if (isNum(m.available) && isNum(m.total) && m.total > 0) availPct = (m.available / m.total) * 100;
  else if (isNum(m.pct)) availPct = 100 - m.pct;
  let lvl = "ok";
  if (isNum(availPct)) lvl = availPct < 4 ? "crit" : availPct < 8 ? "warn" : availPct < 15 ? "watch" : "ok";
  if (isNum(m.swap_pct)) lvl = worse(lvl, m.swap_pct >= 80 ? "warn" : m.swap_pct >= 50 ? "watch" : "ok");
  return lvl;
}

export function diskLevel(p) {
  if (!isNum(p)) return "ok";
  return p >= 95 ? "crit" : p >= 90 ? "warn" : p >= 80 ? "watch" : "ok";
}

export function batteryLevel(b) {
  if (!b || b.present === false) return "ok";
  let lvl = "ok";
  if (b.on_ac === false || b.status === "Discharging") lvl = isNum(b.pct) && b.pct < 20 ? "crit" : "warn";
  if (isNum(b.health_pct) && b.health_pct < 70) lvl = worse(lvl, "watch");
  return lvl;
}

export function tempLevel(c, kind = "cpu") {
  if (!isNum(c)) return "ok";
  if (kind === "ssd") return c >= 83 ? "crit" : c >= 78 ? "warn" : c >= 70 ? "watch" : "ok";
  return c >= 97 ? "crit" : c >= 90 ? "warn" : c >= 80 ? "watch" : "ok";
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
      sub: batteryWords(bat, true), pct: hasBattery ? bat.pct : null, present: hasBattery,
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
