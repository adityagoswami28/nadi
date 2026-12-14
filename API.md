# Nadi API contract

Nadi ("pulse") is a read-only health page for a home Linux server. The backend (`backend/`) collects readings and
serves this API plus the static page (`web/`). This file is the seam between the two: change it first, then the code.

Every name and address in the examples is made up. What Nadi watches on your own server (services, ways in, jobs)
is set in a settings file: see `nadi.example.toml` and the README.

## Conventions

- Read-only. Only `GET` and `HEAD`; any other method gets `405`. No request ever changes anything on the server.
- A request whose `Host` header is not an address or name Nadi was told to answer to gets `403`.
- JSON, UTF-8, `snake_case`. Timestamps are Unix seconds (float). Sizes are bytes. Rates (`*_bps`) are **bytes** per
  second. Temperatures are °C. Percentages are 0 to 100 with one decimal.
- **Any reading can be `null`** (a sensor that didn't answer, or a part the machine does not have) and any list can
  be empty. The page must not break. "What a machine without it looks like" below lists the usual cases.
- New keys may be added later; clients ignore keys they don't know.
- Levels, in rising order: `ok` < `watch` < `warn` < `crit`.

## Endpoints

| Path | What |
|---|---|
| `GET /api/now` | The full snapshot (below) |
| `GET /api/stream` | Server-sent events. On connect: one `snapshot` event (full snapshot). Then a `tick` event every 2 s and a `snapshot` event every 10 s. A `: ping` comment at least every 15 s. At most 24 streams at once; one more gets `503` (the page retries by itself) |
| `GET /api/history?range=live\|1h\|24h\|7d\|30d` | Downsampled history (below). No `range` means `1h`; an unknown one is `400` |
| `GET /api/health` | `{"ok": true, "ts": …, "version": "…"}` for monitors. `ok` turns `false` when no reading has been taken for 15 s |
| any other `/api/…` | `404` |
| anything else | Static files from the web folder; `/` serves `index.html` |

A `tick` is a **subset of the snapshot's top-level keys, each one complete**: `ts`, `verdict`, `cpu`, `mem`, `temps`,
`battery`, `net_io`, `disk_io`. The client keeps the latest snapshot and does `Object.assign(state, tick)`.
Inside a tick, the slow readings refresh less often than the rest: fans, per-core and SSD temperatures every 10 s;
the battery every 10 s on battery power and every 30 s while plugged in. Everything else in a tick is 2 s fresh.

## Snapshot (`/api/now`, `snapshot` events)

```json
{
  "ts": 1797222662.1,
  "version": "1.0.0",
  "host": {
    "name": "homelab",
    "model": "15-inch laptop",
    "os": "Ubuntu 26.04 LTS",
    "kernel": "7.0.0-generic",
    "cpu_model": "Intel Core i7, 12 threads",
    "boot_ts": 1796893279.0,
    "uptime_s": 329383,
    "tz": "Etc/UTC"
  },
  "verdict": {
    "level": "warn",
    "headline": "Needs a look",
    "summary": "The CPU has been running hot, now at 92 °C.",
    "issues": [
      {"key": "temp.cpu", "level": "warn", "title": "CPU is running hot", "detail": "92 °C for the last 3 minutes", "since": 1797222000.0}
    ]
  },
  "cpu": {
    "pct": 6.2,
    "load": [0.88, 0.36, 0.24],
    "cores": 10,
    "threads": 12,
    "mhz_avg": 1210,
    "mhz_max": 4700,
    "per_thread": [
      {"id": 0, "kind": "P", "pct": 12.0, "mhz": 2100},
      {"id": 4, "kind": "E", "pct": 3.1, "mhz": 800}
    ]
  },
  "mem": {
    "total": 15879634944, "used": 4812963840, "available": 11066671104, "cache": 9339666432, "free": 2156920832,
    "pct": 30.3,
    "swap_total": 4294963200, "swap_used": 9437184, "swap_pct": 0.2
  },
  "disks": [
    {"mount": "/", "label": "Main disk", "total": 500363689984, "used": 58382585456, "free": 424118120795, "pct": 12.1},
    {"mount": "/boot", "label": "Boot", "total": 2040373248, "used": 193986560, "free": 1722302464, "pct": 10.1},
    {"mount": "/boot/efi", "label": "EFI", "total": 1124999168, "used": 6709248, "free": 1118289920, "pct": 0.6}
  ],
  "disk_io": {"read_bps": 0, "write_bps": 184320},
  "folders": {
    "ts": 1797220000.0,
    "base": "/home/user",
    "items": [{"path": "~/media", "bytes": 31460000000}, {"path": "~/photos", "bytes": 14890000000}]
  },
  "nvme": {"model": "NVMe SSD, 512 GB", "temp_c": 33.9, "warn_c": 78.9, "crit_c": 83.9},
  "battery": {
    "present": true,
    "pct": 100,
    "status": "Full",
    "on_ac": true,
    "health_pct": 93.5,
    "cycles": 72,
    "energy_now_wh": 38.37, "energy_full_wh": 38.37, "design_wh": 41.05,
    "voltage_v": 12.34,
    "power_w": null,
    "time_left_s": null,
    "charger": {"online": true, "kind": "USB-C PD", "max_w": 94.0}
  },
  "temps": {
    "cpu_c": 58.0,
    "cpu_crit_c": 100.0,
    "sensors": [
      {"key": "cpu", "label": "CPU", "c": 58.0, "crit_c": 100.0},
      {"key": "ssd", "label": "SSD", "c": 33.9, "crit_c": 83.9},
      {"key": "wifi", "label": "Wi-Fi chip", "c": 42.0, "crit_c": null},
      {"key": "board", "label": "Mainboard", "c": 44.0, "crit_c": null}
    ],
    "cores": [{"label": "Core 0", "kind": "P", "c": 40.0}, {"label": "Core 8", "kind": "E", "c": 41.0}],
    "fans": [{"label": "Fan 1", "rpm": 0}, {"label": "Fan 2", "rpm": 0}]
  },
  "net_io": {"rx_bps": 5120, "tx_bps": 20480},
  "net": {
    "iface": "wlan0",
    "ip": "192.168.1.20",
    "rx_total": 11747427317, "tx_total": 6001249695,
    "wifi": {"ssid": "Home Wi-Fi", "band": "5 GHz", "freq_mhz": 5785, "signal_dbm": -53, "quality_pct": 80,
             "rx_mbps": 960.7, "tx_mbps": 720.6},
    "ping": {"gateway_ms": 2.7, "internet_ms": 14.2, "internet_ok": true},
    "tailscale": {
      "state": "Running", "ip": "100.64.0.10", "name": "homelab.example.ts.net",
      "peers": [{"name": "laptop", "os": "macOS", "online": true, "direct": true, "last_seen": null},
                {"name": "phone", "os": "iOS", "online": false, "direct": false, "last_seen": 1797220000.0}]
    }
  },
  "services": [
    {"key": "media-server", "label": "Media server", "what": "Films and series for the living room", "scope": "user",
     "state": "active", "ok": true, "since": 1796893300.0, "mem": 593494016}
  ],
  "doors": [
    {"key": "ssh", "label": "SSH", "what": "Terminal login from a laptop or phone", "ok": true, "detail": "Listening on port 22"}
  ],
  "jobs": [
    {"key": "backup", "label": "Nightly backup", "what": "Copies the apps' data to a second disk",
     "scope": "system", "last_ts": 1797149000.0, "last_ok": true, "next_ts": 1797235256.0, "running": false}
  ],
  "updates": {"pending": 0, "security": 0, "reboot_required": false, "last_run_ts": 1797163020.0},
  "procs": {
    "count": 253,
    "by_cpu": [{"pid": 1234, "name": "mediaserver", "user": "user", "cpu_pct": 5.6, "mem": 1508401152}],
    "by_mem": [{"pid": 1234, "name": "mediaserver", "user": "user", "cpu_pct": 5.6, "mem": 1508401152}]
  },
  "events": [
    {"ts": 1796893279.0, "level": "info", "kind": "boot", "title": "Woke up", "detail": "The server started."}
  ]
}
```

Notes on fields:

- `host.name` is the machine's hostname, or the display name from the settings file when one is given. The page
  shows it in the greeting and in the browser tab. `model` is what the firmware calls the machine; `tz` is its
  time zone name.
- `verdict.level` is the highest level among `issues`. `headline` is two or three words for the whole machine
  (`ok`: "At peace", `watch`: "A little restless", `warn`: "Needs a look", `crit`: "In distress"). `summary` is one
  plain sentence. `issues` is sorted worst first; empty when all is well.
- `verdict.issues[].key` says what the issue is about: `temp.cpu`, `temp.ssd`, `mem.low`, `mem.swap`, `disk.main`,
  `cpu.load`, `power.battery`, `power.health`, `net.internet`, `update.reboot`, `service.<key>`, `door.<key>`,
  `job.<key>` (the last run failed), `job.<key>.stale` (overdue) and `unit.<name>` (some other systemd unit failed).
  The page uses the part before the first dot to link an issue to a vital or a section.
- `verdict.issues[].since` survives a Nadi restart of 15 minutes or less.
- `cpu.pct` is whole-machine busy time over the last sample. `per_thread[].kind` is `"P"` (a performance thread)
  or `"E"` (an efficiency thread) on CPUs that have both kinds, read from `/sys/devices/cpu_core/cpus` and
  `cpu_atom/cpus`; `null` on every other CPU. `cpu_pct` in `procs` is percent of **one** thread (can pass 100).
- `mem.used` = total − available. `mem.cache` = buffers + page cache + reclaimable slab.
- `disks[]` lists mounted real file systems, `/` first. `label` is a friendly name for `/`, `/boot`, `/boot/efi` and
  `/home`, and the mount point itself for any other. `free` is what a normal user can still write, so `used + free`
  is a little less than `total`; `pct` = used ÷ (used + free), the way `df` counts.
- `folders.items` are the biggest folders right under `base`, largest first, measured about once an hour.
- `nvme` describes the first NVMe drive. `warn_c` is where the drive starts to slow itself down.
- `battery.status` is the kernel's word: `Full`, `Charging`, `Discharging`, `Not charging`, `Unknown`. `power_w` is
  the draw from (or into) the battery when the kernel reports it, else `null` (many machines report nothing while
  full and plugged in). `time_left_s` is only set while discharging. `health_pct` = full ÷ design.
  `charger.kind` is `USB-C PD`, `USB-C`, `USB`, `Power adapter` or `null`; `max_w` is only known for USB chargers.
- `temps.sensors` is the short list for people (one per part, only the parts that have a sensor). `temps.cores` is
  the per-core detail, with `kind` as in `per_thread`. `cpu_crit_c` is the limit the CPU itself reports.
- `net.iface` is the interface that carries the default route, `net.ip` its address on the home network.
  `net.wifi` is an object when that interface is a Wi-Fi one (its members can be `null`) and `null` when it is not.
- `net.tailscale.state` is Tailscale's own word (`Running`, `Stopped`, `NeedsLogin`…). `peers` holds at most 40,
  online ones first.
- `procs.*[].name` is the short program name only. **Never command lines** (they can hold secrets). Each list holds
  at most 8. `user` is a login name, or a number when the account has no name on this machine (a container's).
- `services[].scope`: `user` (a systemd user unit), `system`, or `probe` (an HTTP health check). `state` is
  systemd's `ActiveState` (`active`, `inactive`, `failed`, `activating`…), `missing` (no such unit), `healthy`/`down`
  for probes, or `null` when it could not be asked. Probes have `mem: null`, and `since: null` until a change is seen.
- `jobs[]` are systemd timers. `last_ok` is `null` if the job never ran or systemd forgot the result across a
  restart (Nadi remembers results it has seen). `running` is true while the job is at work. `scope` as for services.
- `doors[]` are the ways into the server. A door of the "port" kind is read from the kernel's list of listening
  ports (a test connection would start a service that is started on demand). It only says something is listening;
  the firewall's rules can't be read without root. `ok` is `null` until the first check.
- `updates.pending` and `security` come from the tool `/usr/lib/update-notifier/apt-check` (Ubuntu has it; on
  Debian it comes with the package `update-notifier-common`). `reboot_required` says whether the file
  `/run/reboot-required` exists, so it is always `false` on systems that never write it. `last_run_ts` is when
  unattended upgrades last ran.
- `events` holds the newest 40, newest first. `level`: `info`, `good`, `watch`, `warn`, `crit`. `kind`: `boot`,
  `power`, `service`, `door`, `temp` (also used for load), `disk`, `mem`, `net`, `update`, `job`, `nadi` (first
  start, or trouble saving history). Nadi's own restarts are not logged.

### What a machine without it looks like

The shape never changes. A part that is missing shows up as `null` readings or an empty list:

| The machine has no… | What the snapshot holds |
|---|---|
| battery | `battery.present` is `false`, every other reading in `battery` is `null`, `charger` is `{"online": null, "kind": null, "max_w": null}`. `on_ac` is `true` only when a mains adapter reports itself. History `batt_pct` is `null` |
| fans the kernel can read | `temps.fans` is `[]`. History `fan_rpm` is `null` |
| CPU temperature sensor (a virtual machine) | `temps.cpu_c` and `cpu_crit_c` are `null`, `temps.sensors` has no `cpu` entry, `temps.cores` is `[]` |
| "Core N" sensors (many AMD CPUs) | `temps.cores` is `[]`; `cpu_c` is still there |
| fast and thrifty cores | every `kind` is `null` |
| NVMe drive | `nvme` is `{"model": null, "temp_c": null, "warn_c": null, "crit_c": null}`, no `ssd` entry in `temps.sensors` |
| swap | `swap_total` and `swap_used` are `0`, `swap_pct` is `0.0` |
| Wi-Fi (a network cable) | `net.wifi` is `null` |
| Tailscale | `net.tailscale` is `{"state": null, "ip": null, "name": null, "peers": []}` |
| services, doors or jobs set up | the list is `[]` |
| `apt-check` tool (most systems other than Ubuntu) | `updates.pending` and `security` are `null`. Without unattended upgrades `last_run_ts` is `null` too. `reboot_required` is `false` |

## History (`/api/history`)

```json
{
  "range": "24h",
  "step_s": 300,
  "t": [1797136200, 1797136500],
  "series": {
    "cpu_pct": [4.1, 5.0], "cpu_pct_max": [22.0, 31.5],
    "mem_pct": [30.1, 30.2], "swap_pct": [0.2, 0.2],
    "temp_c": [51.0, 52.5], "temp_c_max": [58.0, 61.0],
    "load1": [0.3, 0.4],
    "rx_bps": [1200, 900], "tx_bps": [800, 400],
    "read_bps": [0, 0], "write_bps": [20480, 16384],
    "disk_pct": [12.1, 12.1],
    "batt_pct": [100, 100],
    "fan_rpm": [0, 0],
    "ssd_c": [33.9, 34.0]
  }
}
```

- `t` holds the start of each bucket; every series has the same length as `t`. A bucket with no data is `null` in
  every series (the server was off, or Nadi wasn't running). A series the machine has no reading for is all `null`.
- Plain series are bucket averages; `*_max` are bucket maxima. `fan_rpm` is the fastest fan. `disk_pct` is the
  main disk (`/`).
- Ranges, bucket size, about how many points: `live` 2 s × 150 (5 min) · `1h` 10 s × 360 · `24h` 5 min × 288 ·
  `7d` 30 min × 336 · `30d` 2 h × 360.
- `live` and `1h` come from memory, the longer ranges from the history file, which keeps 90 days.

## Thresholds (the verdict's rules)

| What | watch | warn | crit |
|---|---|---|---|
| CPU temperature, held 2 min | ≥ 80 °C | ≥ 90 °C | ≥ 97 °C, held 10 s |
| SSD temperature | ≥ 70 °C | ≥ 78 °C | ≥ 83 °C |
| Memory available | < 15 % | < 8 % | < 4 % |
| Swap used | ≥ 50 % | ≥ 80 % | |
| Main disk used | ≥ 80 % | ≥ 90 % | ≥ 95 % |
| Load (5 min) | > threads | > 2 × threads | |
| Power | battery health < 70 % | running on battery | on battery and < 20 % |
| A watched service down | | any | |
| A way in closed (any door in the settings) | | | any |
| Internet unreachable for 2 min | | yes | |
| A job's last run failed, or a systemd unit is in `failed` | yes | | |
| A job's last run is older than its `max_age_h` | yes | | |
| Restart needed for updates | yes | | |

The numbers are the same for every machine. They are constants at the top of `backend/nadi/rules.py`.

How the rules avoid false alarms:

- Some laptop CPUs really do touch 95 to 98 °C for a second or two when they sprint, with the fans still at rest.
  That is why "critical" needs 10 s in a row (`CPU_CRIT_HOLD_S` in `rules.py`).
- A service, probe or door that looks down right after looking fine is checked again 10 s later before it counts.
  A service that is `activating` gets 2 minutes. The home network door needs two failed checks in a row.
- For the first 2 minutes after the server starts, services, doors, internet and jobs are not judged.
- When a check could not be made at all (the tool didn't answer), open issues stay open instead of "solving" themselves.
- A rule whose reading is `null` is simply not judged: a machine with no battery never gets a battery warning.
