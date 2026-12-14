// The made-up server's readings during the films, as a pure function of story time (seconds
// since the first video frame). Calm, then a big job from about 7 s to 14 s, then a cool-down.
// The shapes follow API.md; the page cannot tell them from a real server.

const hash = (salt, i) => {
  let x = (Math.imul(i | 0, 374761393) + Math.imul(salt | 0, 668265263)) | 0;
  x = Math.imul(x ^ (x >>> 13), 1274126177);
  x ^= x >>> 16;
  return (x >>> 0) / 4294967296;
};
const smooth = (t, period, salt) => {
  const x = t / period, i = Math.floor(x);
  let f = x - i;
  f = f * f * (3 - 2 * f);
  return hash(salt, i) * (1 - f) + hash(salt, i + 1) * f;
};
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const sstep = (a, b, x) => { const f = clamp((x - a) / (b - a), 0, 1); return f * f * (3 - 2 * f); };
const r1 = (v) => Math.round(v * 10) / 10;

export const JOB = { start: 7.2, full: 8.4, ease: 14.2, end: 15.4 };

/** How hard the job pushes the CPU, 0 to 1. */
export const load = (s) => sstep(JOB.start, JOB.full, s) * (1 - sstep(JOB.ease, JOB.end, s));
/** Heat follows work with a lag, and leaves slowly. */
export const heat = (s) => (s <= 14.6 ? sstep(7.6, 11.2, s) : Math.exp(-(s - 14.6) / 2.6));

// A few threads that are busier for a moment while the machine is calm, so the flower is alive.
const ACCENTS = [
  [-9, 0, 1, 44], [-9, 0, 4, 30], [-9, 0, 7, 21], [-9, 0, 10, 34], [-9, 0, 3, 17],
  [0, 2, 0, 52], [0, 2, 5, 24], [0, 2, 8, 33], [0, 2, 11, 18], [0, 2, 2, 12],
  [2, 4, 2, 38], [2, 4, 8, 27], [2, 4, 5, 16], [2, 4, 1, 20],
  [4, 6, 0, 63], [4, 6, 6, 35], [4, 6, 9, 23],
  [6, 7.4, 3, 41], [6, 7.4, 11, 28], [6, 7.4, 1, 14],
  [16, 18, 2, 26], [18, 20, 5, 31], [18, 20, 0, 22],
  [20, 22, 1, 36], [20, 22, 9, 19], [22, 24, 3, 29], [22, 24, 7, 24],
  [24, 26, 0, 47], [24, 26, 4, 26], [24, 26, 10, 33],
  [26, 28, 2, 39], [26, 28, 6, 22], [26, 28, 8, 30],
  [28, 99, 1, 34], [28, 99, 5, 24], [28, 99, 11, 28], [28, 99, 3, 18],
];

const THREADS = Array.from({ length: 12 }, (_, id) => ({ id, kind: id < 4 ? "P" : "E" }));
const MEM_TOTAL = 15879634944;

export function fast(s, epochMs) {
  const L = load(s), H = heat(s);
  const per = THREADS.map(({ id, kind }) => {
    let calm = 2 + 7 * smooth(s, 5 + id * 0.7, 20 + id) * (kind === "P" ? 1.3 : 0.8);
    for (const [a, b, tid, v] of ACCENTS) if (tid === id && s >= a && s < b) calm = v + 4 * (hash(60 + id, Math.floor(s / 2)) - 0.5);
    const busy = (kind === "P" ? 97 : 88) + (kind === "P" ? 3 : 10) * smooth(s, 2.3 + id * 0.31, 40 + id);
    const v = clamp(calm * (1 - L) + busy * L, 0.4, 100);
    const mhz = Math.round(800 + (kind === "P" ? 3900 : 2700) * Math.pow(v / 100, 0.7));
    return { id, kind, pct: r1(v), mhz };
  });
  const cpu = r1(per.reduce((a, p) => a + p.pct, 0) / per.length);
  const temp = r1(44.4 + 45.6 * H + 1.1 * smooth(s, 3.1, 7) + (cpu < 30 ? cpu * 0.06 : 1.8));
  const fan = temp < 70 ? 0 : Math.round((2200 + (temp - 70) * 118) / 10) * 10;
  const memPct = r1(31.2 + 6.4 * sstep(8, 13, s) * (1 - 0.6 * sstep(15, 22, s)) + 0.2 * smooth(s, 9, 3));
  const used = Math.round(MEM_TOTAL * memPct / 100);
  const avail = MEM_TOTAL - used;
  const free = Math.round(avail * 0.195);
  const load1 = +(0.42 + 7.9 * sstep(7.4, 13.5, s) * (1 - 0.7 * sstep(14.5, 24, s)) + 0.2 * smooth(s, 6, 5)).toFixed(2);
  const warm = temp >= 80;
  const verdict = warm
    ? {
      level: "watch", headline: "A little restless",
      summary: `The CPU has been warm for a while, now at ${Math.round(temp)} °C.`,
      issues: [{ key: "temp.cpu", level: "watch", title: "CPU is warm", detail: `${Math.round(temp)} °C for the last 2 min`, since: epochMs / 1000 + 10.5 - 120 }],
    }
    : { level: "ok", headline: "At peace", summary: `Cool at ${Math.round(temp)} °C, a third of memory in use, plugged in and fully charged.`, issues: [] };

  return {
    ts: r1(epochMs / 1000 + s),
    verdict,
    cpu: {
      pct: cpu, load: [load1, +(load1 * 0.5 + 0.2).toFixed(2), +(load1 * 0.3 + 0.24).toFixed(2)],
      cores: 10, threads: 12, mhz_avg: Math.round(per.reduce((a, p) => a + p.mhz, 0) / 12), mhz_max: 4700, per_thread: per,
    },
    mem: {
      total: MEM_TOTAL, used, available: avail, cache: Math.round((avail - free) * 1.048), free, pct: memPct,
      swap_total: 4294963200, swap_used: 9437184, swap_pct: 0.2,
    },
    temps: {
      cpu_c: temp, cpu_crit_c: 100.0,
      sensors: [
        { key: "cpu", label: "CPU", c: temp, crit_c: 100.0 },
        { key: "ssd", label: "SSD", c: r1(31.9 + 5 * H * 0.5), crit_c: 83.9 },
        { key: "wifi", label: "Wi-Fi chip", c: r1(38.0 + 9 * H * 0.6), crit_c: null },
        { key: "board", label: "Mainboard", c: r1(36.0 + 14 * H * 0.6), crit_c: null },
      ],
      cores: Array.from({ length: 10 }, (_, c) => ({
        label: `Core ${c}`, kind: c < 2 ? "P" : "E",
        c: r1(temp - 5 + 4 * smooth(s, 4 + c, 80 + c) + (c < 2 ? 2 : -1)),
      })),
      fans: [{ label: "Fan 1", rpm: fan }, { label: "Fan 2", rpm: Math.round(fan * 0.93 / 10) * 10 }],
    },
    battery: {
      present: true, pct: 100, status: "Full", on_ac: true, health_pct: 93.5, cycles: 72,
      energy_now_wh: 38.37, energy_full_wh: 38.37, design_wh: 41.05, voltage_v: 12.34, power_w: null, time_left_s: null,
      charger: { online: true, kind: "USB-C PD", max_w: 94.0 },
    },
    net_io: {
      rx_bps: Math.round(5200 + 5000 * smooth(s, 3, 11) + 1.6e6 * L * (0.6 + 0.4 * smooth(s, 2, 12))),
      tx_bps: Math.round(14000 + 12000 * smooth(s, 4, 13) + 4.2e5 * L),
    },
    disk_io: {
      read_bps: Math.round(2.4e7 * L * (0.5 + 0.5 * smooth(s, 2, 14))),
      write_bps: Math.round(1.3e5 + 1.5e5 * smooth(s, 3, 15) + 1.1e7 * L),
    },
  };
}

/** A whole snapshot: the slow, named parts from demo-data.json with the fast readings on top. */
export function snapshot(s, base, epochMs) {
  const now = epochMs / 1000 + s;
  const snap = { ...base, ...fast(s, epochMs) };
  snap.host = { ...base.host, uptime_s: Math.round(now - base.host.boot_ts) };
  const events = base.events.slice();
  if (s >= 10.5) events.unshift({ ts: r1(epochMs / 1000 + 10.5), level: "watch", kind: "temp", title: "CPU is warm", detail: "Above 80 °C during a big job." });
  if (s >= 16.5) events.unshift({ ts: r1(epochMs / 1000 + 16.5), level: "good", kind: "temp", title: "CPU has cooled down", detail: "The temperature is back to normal." });
  snap.events = events;
  if (load(s) > 0.5) {
    const by_cpu = [
      { pid: 48211, name: "ffmpeg", user: "user", cpu_pct: 782.4, mem: 842137600 },
      { ...base.procs.by_cpu[0], cpu_pct: 214.6 },
      ...base.procs.by_cpu.slice(1),
    ];
    snap.procs = { ...base.procs, count: base.procs.count + 3, by_cpu };
  }
  return snap;
}
