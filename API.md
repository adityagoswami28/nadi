# Nadi API contract

Nadi ("pulse") is a health page for a home Linux server. It only reads, unless the settings file
switches on one of its two actions (see "Actions" and "Demos"). The backend (`backend/`) collects readings and
serves this API plus the static page (`web/`). This file is the seam between the two: change it first, then the code.

Every name and address in the examples is made up. What Nadi watches on your own server (services, ways in, jobs)
is set in a settings file: see `nadi.example.toml` and the README.

## Conventions

- Read-only by default. Only `GET` and `HEAD`; any other method gets `405`. No request changes anything on the
  server. The two exceptions are `POST /api/act/agent` and `POST /api/act/demo`, which exist only when the
  settings file has an `[actions]` table (see "Actions" and "Demos").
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
| `GET /api/me` | Who is asking and whether they may press a button (below) |
| `GET /api/brief` | The whole reading as one or two sentences of plain text, fit to be read aloud. `?format=json` gives `{"level", "headline", "text", "issues": [{"key", "level", "title"}], "ts"}` |
| `POST /api/act/agent` | Ask a coding agent to look into one issue (below). `405` unless actions are switched on |
| `POST /api/act/demo` | Stop or start one demo server (below). `405` unless actions are switched on |
| `POST /api/act/service` | Start, stop or restart one watched service (below). `405` unless actions are switched on |
| `GET /sw.js` | The page's service worker, with a build mark and the list of the page's files put in front of it (below) |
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
  "version": "1.4.0",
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
      {"key": "temp.cpu", "level": "warn", "title": "CPU is running hot", "detail": "92 °C for the last 3 minutes",
       "since": 1797222000.0, "next": "It cools down by itself when the work eases. At 100 °C the CPU slows itself down.",
       "self_heals": true, "thread": null}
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
     "state": "active", "ok": true, "since": 1796893300.0, "mem": 593494016, "auto_restart": true, "restarts": 0,
     "stopped_by": null, "can": ["restart", "stop"]}
  ],
  "doors": [
    {"key": "ssh", "label": "SSH", "what": "Terminal login from a laptop or phone", "ok": true, "detail": "Listening on port 22"}
  ],
  "shares": [
    {"key": "photo-drive", "label": "Photo drive", "what": "8 TB of photos, read-only", "ok": true, "detail": "Ready",
     "user": "sam", "share": "Photos", "host": "homeserver.example.ts.net", "address": "100.101.102.103",
     "links": {"computer": "smb://sam@homeserver.example.ts.net/Photos", "phone": "smb://100.101.102.103"}}
  ],
  "jobs": [
    {"key": "backup", "label": "Nightly backup", "what": "Copies the apps' data to a second disk",
     "scope": "system", "last_ts": 1797149000.0, "last_ok": true, "next_ts": 1797235256.0, "running": false}
  ],
  "updates": {"pending": 0, "security": 0, "reboot_required": false, "last_run_ts": 1797163020.0},
  "procs": {
    "count": 253,
    "by_cpu": [{"pid": 1234, "name": "mediaserver", "user": "user", "service": "media-server", "cpu_pct": 5.6, "mem": 1508401152}],
    "by_mem": [{"pid": 1234, "name": "mediaserver", "user": "user", "service": "media-server", "cpu_pct": 5.6, "mem": 1508401152}]
  },
  "events": [
    {"ts": 1796893279.0, "level": "info", "kind": "boot", "title": "Woke up", "detail": "The server started.", "link": null}
  ],
  "forecast": {
    "ts": 1797220000.0,
    "disk": {"state": "ok", "days_to_full": 41.5, "full_ts": 1800806000.0, "per_day": 10200547328,
             "pct_per_day": 2.04, "basis_days": 12.4},
    "battery": {"state": "ok", "per_year_pct": -6.2, "months_to_limit": 45, "basis_days": 61.0}
  },
  "uptime": {
    "since_ts": 1794630000.0,
    "pct_30d": 99.82,
    "days": [{"day": 1794614400, "down_s": 0, "blind_s": 0}, {"day": 1794700800, "down_s": 4380, "blind_s": 120}],
    "outages": [{"start": 1794742000.0, "end": 1794746380.0, "kind": "off"}]
  },
  "thresholds": {"cpu_temp": [80, 90, 97], "ssd_temp": [70, 78, 83], "mem_available": [15, 8, 4],
                 "swap_used": [50, 80], "disk_used": [80, 90, 95], "battery_health": 70, "battery_low": 20,
                 "disk_days": 14},
  "actions": {"agent": false, "demos": false, "services": true},
  "demos": {"ts": 1797222650.0, "items": [
    {"id": "u-3f9a1c2b7d", "kind": "unit", "name": "Garden notes", "project": "garden-notes", "ports": [8420],
     "state": "running", "since": 1797000000.0, "mem": 212000000, "can_start": false},
    {"id": "p-91be02aa4c", "kind": "process", "name": "midnight-game", "project": "midnight-game", "ports": [5173],
     "state": "running", "since": 1797219000.0, "mem": 96000000, "can_start": false},
    {"id": "u-7c11d0e9a2", "kind": "unit", "name": "Photo wall", "project": "photo-wall", "ports": [8090],
     "state": "stopped", "since": 1797221000.0, "mem": null, "can_start": true}
  ]}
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
  `share.<key>`, `job.<key>` (the last run failed), `job.<key>.stale` (overdue) and `unit.<name>` (some other systemd unit failed).
  The page uses the part before the first dot to link an issue to a vital or a section.
- `verdict.issues[].since` survives a Nadi restart of 15 minutes or less.
- `verdict.issues[].next` is one plain sentence on what happens next: whether something is already trying to mend it,
  when it is tried again, or that nothing will change until a person acts. `null` when Nadi has nothing true to say.
  `self_heals` is `true` when it usually mends itself (a hot CPU cools, systemd restarts a service), `false` when it
  will stay this way until someone acts, `null` when Nadi cannot tell.
- `verdict.issues[].thread` is `{"link": "https://…", "ts": 1797222662.1}` when a coding agent was asked to look into
  this issue while it has been showing, else `null`. The key is absent when actions are switched off.
- An issue key maps to a row of the page: `service.<key>` to that service, `door.<key>` to that door,
  `share.<key>` to that share, `job.<key>` and `job.<key>.stale` to that job, `update.reboot` to the updates box. The page shows the issue's note on that row too.
- `disk.forecast` is one more issue key (level `watch`): the outlook says the main disk is full within
  `thresholds.disk_days` days. It only shows while there is no `disk.main` issue. Once the disk is an issue itself,
  the outlook is part of that issue's `next` instead, so the disk never has two issues at once.
- A time in `next` is always relative ("in about 5 hours"), never a clock time: the sentence is built again on
  every reading, and it may be read in another time zone.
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
- `procs.*[].service` is the `key` of the entry in `services` that the program runs in, or `null` when it runs in none
  of them. Nadi reads it from `/proc/<pid>/cgroup`. The page shows that service's `label` and `what` under the
  program's name, which tells two programs with the same name apart.
- `services[].scope`: `user` (a systemd user unit), `system`, or `probe` (an HTTP health check). `state` is
  systemd's `ActiveState` (`active`, `inactive`, `failed`, `activating`…), `missing` (no such unit), `healthy`/`down`
  for probes, or `null` when it could not be asked. Probes have `mem: null`, and `since: null` until a change is seen.
- `services[].auto_restart` says whether systemd starts the service again by itself after it went down: `true` when
  the unit's `Restart=` is `always` or `on-failure`, `false` when it is `no`. It is `null` for probes, for a unit
  that is missing, when systemd could not be asked, and for the other `Restart=` settings, which bring a service
  back after some endings and not after others. `restarts` is how often systemd has started it again since it was
  last started by hand (systemd's `NRestarts`), `null` wherever `auto_restart` has nothing to go on. A service whose
  `state` is `failed` is one systemd has stopped trying to start. Both come from the same `systemctl show` call as
  the rest, and the verdict uses them for an issue's `next`.
- `services[].can` is what `POST /api/act/service` would do to the service now: some of `"start"`, `"restart"` and
  `"stop"`. It holds only words from the service's `buttons` in the settings. `[]` for a service without `buttons`, for
  Nadi itself, and while the service is starting or stopping. `actions.services` is `true` when any service has
  `buttons`. Whether this visitor may press is `can_act` of `GET /api/me`.
- `services[].stopped_by` is the name of the person who stopped the service with Nadi's own button (see "Demos"),
  while it is down because of that, else `null`. `ok` is still `false` and `state` is still systemd's word (`failed`
  when the program ended with an error code on being told to stop), but it is no issue: the verdict, the journal
  and the alerts say nothing about it, and the page shows the row as stopped on purpose. The name is the one the
  journal has, `Someone` when Nadi had none. Only a `user` service can have it. It is `null` as soon as the
  service has run again, so a crash after that is an issue as always ("Demos" says how Nadi knows).
- `jobs[]` are systemd timers. `last_ok` is `null` if the job never ran or systemd forgot the result across a
  restart (Nadi remembers results it has seen). `running` is true while the job is at work. `scope` as for services.
- `doors[]` are the ways into the server. A door of the "port" kind is read from the kernel's list of listening
  ports (a test connection would start a service that is started on demand). It only says something is listening;
  the firewall's rules can't be read without root. `ok` is `null` until the first check.
- `shares[]` are the network folders (Samba shares) from the settings file, `[]` when it names none. `ok` is `true`
  (`detail` is `Ready`), `false` (`Nothing is listening on port 445` or `The drive is not connected to the server`),
  or `null` when it has not been looked at yet or could not be read (`detail` is `null` too). Both readings come from
  the kernel's lists, in the same 30 second check as the doors. Nadi never signs in to a share. `what` is `""` when
  the settings give none; `user` and `address` are `null`.
- `shares[].links` are ready to use as they are. `computer` opens the share itself, with the login name when there is
  one. `phone` is the bare server address (`address`, else `host`) with no login and no share name: the Files app
  lists the shares after signing in. A share name's spaces are `%20`. A port other than 445 is in both links. No link
  ever holds a password: the settings file has no key for one.
- `updates.pending` and `security` come from the tool `/usr/lib/update-notifier/apt-check` (Ubuntu has it; on
  Debian it comes with the package `update-notifier-common`). `reboot_required` says whether the file
  `/run/reboot-required` exists, so it is always `false` on systems that never write it. `last_run_ts` is when
  unattended upgrades last ran.
- `events` holds the newest 40, newest first. `level`: `info`, `good`, `watch`, `warn`, `crit`. `kind`: `boot`,
  `power`, `service`, `door`, `share`, `temp` (also used for load), `disk`, `mem`, `net`, `update`, `job`, `agent` (someone
  asked an agent to look into an issue), `action` (someone stopped or started a demo), `nadi` (first start, or
  trouble saving history). Nadi's own restarts are
  not logged. `link` is an address that belongs to the entry (the agent's thread), else `null`.
- `forecast` is worked out once an hour from the history Nadi already keeps. `ts` is when; `null` before the first
  time. `disk.state` is `learning` (less than 3 days of history: every number is `null`), `steady` (not growing: no
  date), `shrinking`, or `ok` (growing: `days_to_full`, `full_ts` and the growth are set). `per_day` is bytes a day,
  `pct_per_day` the same in percent of the disk, `basis_days` how many days of history the answer rests on.
  `battery.state` is `none` (the machine has no battery), `learning` (less than 14 days), `steady` or `ok`; `per_year_pct` is how the battery's health
  (`battery.health_pct`) changes in a year at this rate, a negative number when it wears; `months_to_limit` is
  when it would cross `thresholds.battery_health`, `null` when that is more than ten years away or never.
- `uptime` is the record of when the server was running. `since_ts` is the first reading Nadi kept. `days` holds the
  last 30 days of the server's own clock, oldest first: `day` is the Unix time of that day's midnight, `down_s` the
  seconds the server was off, `blind_s` the seconds it was up but Nadi was not watching (a deploy). A day before
  `since_ts` is left out. `pct_30d` is the share of the recorded time in those days that the server was up (only
  `down_s` counts against it), with two decimals. `outages` lists gaps of 3 minutes or more from the last 90 days,
  newest first, at most 20; `kind` is `off` or `blind`.
- `thresholds` are the marks the verdict uses on this server (the table at the end, or the settings file's
  `[thresholds]`). The page reads them from here so its colours always agree with the verdict.
- `actions.agent` says whether this Nadi can ask an agent at all. Whether the person looking may press the button
  is a different question, answered by `GET /api/me`.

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
| services, doors, shares or jobs set up | the list is `[]` |
| history yet (a first start) | `forecast` has `state: "learning"` and `null` numbers; `uptime` is `{"since_ts": null, "pct_30d": null, "days": [], "outages": []}` |
| `[actions]` table | `actions.agent` and `actions.demos` are `false`, issues have no `thread` key, `demos` is `{"ts": null, "items": []}`, `POST /api/act/agent` and `POST /api/act/demo` are `405` |
| `apt-check` tool (most systems other than Ubuntu) | `updates.pending` and `security` are `null`. Without unattended upgrades `last_run_ts` is `null` too. `reboot_required` is `false` |

## Who is asking (`GET /api/me`)

```json
{"can_act": true, "name": "Asha", "device": "phone", "why": null}
```

Reading the page needs no identity. Pressing a button does. `can_act` is `true` only when the request comes from a
device that belongs to a person listed in `[actions] allow`. Nadi learns that in one of two ways: a request that
arrives straight over the tailnet is looked up with `tailscale whois <its address>`; a request that arrives through
Tailscale Serve (the https address) carries the `Tailscale-User-Login` header, which Serve sets itself and removes
from anything the browser sent. A device with a tag instead of an owner (a server, a container) is never allowed.

Through Serve the request reaches Nadi from the server itself, where any program could write that header. So the
header is believed only when `[actions] serve` is `true`, the connection belongs to root (as Tailscale's does; Nadi
reads the owner from the kernel's list of connections), and the `X-Forwarded-For` header, which Serve also writes
itself, names a tailnet device other than the server. A request from the server's own tailnet address is never
looked up: Tailscale would answer with the server's owner, whichever program sent it.

`why` says why not: `not-enabled` (no `[actions]` table), `unknown-device` (Nadi could not tell who is asking: the
request came from a program on this machine itself, Serve is not switched on in the settings, or Tailscale did not
answer), `not-allowed` (a known person who is not on the list). `name` and `device` describe only the caller, and are `null` when unknown. Through Serve the
device is not known, so `device` is `null` there. The answer is the same for one device for 5 minutes (Nadi does
not ask Tailscale on every request); a device Tailscale could not name is asked about again after 30 seconds.

## Actions (`POST /api/act/agent`)

Asks a coding agent to look into one issue that is showing right now. Nadi starts one thread in T3 Code with a prompt
it writes itself from its own readings: what failed, how serious, since when, and the readings around it. The prompt
tells the agent to look, report what it finds, say how big the problem is and propose a fix, and to change nothing
on the server until the person answers in the thread.

Request: `Content-Type: application/json`, a body of at most 1 KB: `{"issue": "service.photo-library"}`. The request
must also carry the header `X-Nadi-Action: 1` and an `Origin` that is Nadi's own address, which a page on another
site cannot send. Nothing else in the request is used. The issue key must match an issue in the current verdict;
no text from the request reaches the prompt or a command line.

| Status | Body | When |
|---|---|---|
| `200` | `{"ok": true, "thread": {"link": "https://…", "ts": 1797222662.1}, "existing": false}` | A thread was started. `existing` is `true` when this issue already had one: that one is returned, and no second thread is made |
| `400` | `{"ok": false, "error": "bad-request", "say": "…"}` | Not JSON, too long, no `issue`, or a missing header |
| `403` | `{"ok": false, "error": "not-allowed", "say": "…"}` | The caller may not act (see `GET /api/me`) or the `Origin` is wrong |
| `404` | `{"ok": false, "error": "no-such-issue", "say": "…"}` | No issue with that key is showing now (it may have mended itself) |
| `405` | plain text | Actions are switched off. This is what every Nadi without an `[actions]` table answers |
| `429` | `{"ok": false, "error": "too-many", "say": "…"}` | More than `per_hour` threads were started in the last hour |
| `502` | `{"ok": false, "error": "agent-failed", "say": "…"}` | The agent's program could not be started or gave no thread |
| `503` | `{"ok": false, "error": "not-enabled", "say": "…"}` | Actions are on but no agent is set up |

`say` is one plain sentence the page shows as it is. Starting a thread takes a second or two; the request waits for
it, 20 seconds at most. Every thread that is started is written to the journal (`kind: "agent"`, with its `link`).

## Demos (`demos` in the snapshot, `POST /api/act/demo`)

Servers the owner left running for a demo, and a way to stop them. Off unless the settings have `[actions.demos]`;
then `actions.demos` is `true`. When off, `demos` is `{"ts": null, "items": []}`.

A demo is a program that belongs to the account Nadi runs as, listens on a TCP port, and was started from inside
one of the folders in `[actions.demos] roots`. Nadi finds them itself, from the kernel's list of listening ports
and each process's working folder, in the same 30 second check that looks at the doors. `ts` is when it last looked.
`items` holds at most 48, the running ones first, then by name. The project is the first folder below a root: a
program started in a root itself is not listed.

| Field | Meaning |
|---|---|
| `id` | Made by Nadi, opaque, at most 40 of `a-z 0-9 -`. The same demo keeps its id while it runs. A unit keeps it across a stop and a start |
| `kind` | `unit`: a systemd user service with a unit file of its own, in which every process runs from inside the same project folder. `process`: anything else, such as a server an agent started in a terminal, or a unit made for one run with `systemd-run` |
| `name` | For showing. A unit's description when it has one, else the folder's name |
| `project` | The first folder below the root it was started from |
| `programs` | The names of the programs that listen, as the kernel has them: at most 4, sorted, each at most 24 characters. `[]` for a stopped unit. The programs chose these names: show them as text |
| `ports` | The TCP ports it listens on, sorted. For a stopped unit, the ports it had. A unit that was just started shows them too, for a minute at most, until it is seen listening |
| `state` | `running` or `stopped`. `stopped` only for a unit that was stopped through Nadi: it stays listed for 30 days, so it can be started again, and a watched service for as long as `services[].stopped_by` names who stopped it |
| `since` | Epoch seconds: when it started, or when it was stopped |
| `mem` | Bytes of memory it holds, or `null` |
| `can_start` | `true` only for a stopped unit |

`POST /api/act/demo` stops or starts one. The request is checked exactly like `POST /api/act/agent` (the headers,
the `Origin`, who is asking, a JSON body of at most 1 KB): `{"demo": "u-3f9a1c2b7d", "do": "stop"}`. `do` is `stop`
or `start`. The id must match a demo in Nadi's own list at that moment; the unit's name or the process to signal is
taken from that list, never from the request.

- **Stop, a unit:** `systemctl --user stop` for that unit. Nadi first asks systemd which control group its unit of
  that name runs in, and goes on only when it is the group the kernel named for the processes Nadi saw. It stays
  stopped until it is started again or the server restarts.
- **Stop, a process:** the listening processes of that demo get SIGTERM, and SIGKILL if they are still there 5 seconds
  later. Their parents get no signal, because a parent may be the agent that started them. A press stops only what
  the list held at Nadi's last look. When another program listens in that folder by now, nothing is stopped and the
  answer is `409 changed`. Nadi has looked again by then, so the next snapshot shows the row as it is and the next
  press is for that.
- **Start:** a unit that was stopped through Nadi, with `systemctl --user start`. Nadi starts the unit of that name
  as it is now. A process cannot be started again, because Nadi does not know how it was launched. For a minute
  after a start, until the unit is seen listening, a stop is answered with `429`. Nadi stops only what it has just
  looked at.

Never offered, whatever the settings say: Nadi itself, a unit named in `[actions.demos] never`, a program of another
account (Docker's included), and a program started from outside the roots.

| Status | Body | When |
|---|---|---|
| `200` | `{"ok": true, "demo": {…} or null, "say": "…"}` | Done. `demo` is the item as it is now, or `null` when a process is gone. Stopping what is already stopped, or starting what already runs, is also `200` |
| `400` | `{"ok": false, "error": "bad-request", "say": "…"}` | Not JSON, too long, no `demo`, a `do` that is neither word, or a missing header |
| `403` | `{"ok": false, "error": "not-allowed", "say": "…"}` | The caller may not act, or the `Origin` is wrong |
| `404` | `{"ok": false, "error": "no-such-demo", "say": "…"}` | Nothing with that id is listed now |
| `405` | plain text | Actions are switched off |
| `409` | `{"ok": false, "error": "cannot-start", "say": "…"}` | `start` for a process, which only a unit has |
| `409` | `{"ok": false, "error": "changed", "say": "…"}` | `stop` for a process, when more listens in its folder than the list held. Nothing was stopped |
| `429` | `{"ok": false, "error": "busy", "say": "…"}` | Another stop or start is still under way, or the unit was started a moment ago and is not listening yet |
| `502` | `{"ok": false, "error": "failed", "say": "…"}` | systemd refused or is still stopping it, the program is still running after the wait, or it stopped and something started it again at once |
| `503` | `{"ok": false, "error": "not-enabled", "say": "…"}` | Actions are on but `[actions.demos]` is not set up |

A stop for a demo that was listed in the last 15 minutes and has gone since is `200` with `demo: null`. So is a stop
of a unit that systemd no longer knows once it has stopped. Such a unit cannot be started again. A start for a unit
that already runs is `200`, and Nadi forgets the stopped row. `demo` is then the unit as the list has it now, or
`null` when it is no demo any more.

The request waits for the stop. systemd gets 20 seconds at most, and the looks before and after take a few more. When
systemd is still stopping the unit after that, the answer is `502`, and the row turns to stopped by itself if the
stop does finish. Every stop and start is written to the journal
(`kind: "action"`, `level: "info"`), with who asked. A try that did not work is written too.

**A demo that is also a watched service.** When a unit stopped here is one of the settings' `[[services]]` (scope
`user`, the same unit name), being down is no issue: `services[].stopped_by` names who stopped it. An issue that was
already showing for it ends without a "back" entry or message. That lasts until the service runs again, however
briefly and whoever starts it:

- systemd gives every run of a unit an id of its own (`InvocationID`). Nadi asks for it right before the stop and
  remembers it with the stopped unit. Only a unit whose latest run is still that one is down on purpose. A unit that
  was started by hand or at boot and then crashed has another id, also when no look ever saw it running.
- systemd forgets a stopped unit that nothing refers to, and all of them when the server restarts. Such a unit is
  `inactive` without an id, and counts as still stopped.
- A start from the page ends it, whether the start works or not. So does a stop that did not work.
- While systemd is still stopping the unit it is no issue either, for 3 minutes at most.
- It has no end by age. Nadi keeps the stopped unit past the 30 days of the list for as long as the unit is in
  `[[services]]` with scope `user` and has not run again, also when Nadi restarts. Nadi remembers 32 stopped units.
  When there are more, the oldest goes first, and a watched service only when all 32 are such services.

## Service buttons (`POST /api/act/service`)

Starts, stops or restarts one watched service. The request is checked exactly like `POST /api/act/agent`:
`{"service": "media-server", "do": "restart"}`. `do` is `start`, `stop` or `restart`. The key must be that of a
`[[services]]` entry with `buttons`, and the word must be one of them. The unit comes from the settings, never from the
request. Nadi runs `systemctl --user` with that word and that unit.

After a start or a restart Nadi looks twice, 1.5 seconds apart, because systemd calls a program that gives up at once
running for a moment. A restart counts only when systemd gave the unit a new run (`InvocationID`).

| Status | Body | When |
|---|---|---|
| `200` | `{"ok": true, "service": {…}, "say": "…"}` | Done. `service` is the entry of `services` as it is now. Stopping what is stopped, or starting what runs, is also `200` |
| `400` | `{"ok": false, "error": "bad-request", "say": "…"}` | Not JSON, too long, no `service`, a `do` that is none of the three, or a missing header |
| `403` | `{"ok": false, "error": "not-allowed", "say": "…"}` | The caller may not act, or the `Origin` is wrong |
| `404` | `{"ok": false, "error": "no-such-service", "say": "…"}` | No service with that key has `buttons` |
| `405` | plain text | Actions are switched off |
| `409` | `{"ok": false, "error": "not-offered", "say": "…"}` | The word is not in the service's `buttons`, or the unit is Nadi's own |
| `409` | `{"ok": false, "error": "not-running", "say": "…"}` | `restart` for a service that is not running |
| `429` | `{"ok": false, "error": "busy", "say": "…"}` | Another stop or start is still under way, a demo's included |
| `502` | `{"ok": false, "error": "failed", "say": "…"}` | systemd refused, took longer than 20 seconds, or the program ended right after the start |
| `503` | `{"ok": false, "error": "not-enabled", "say": "…"}` | Actions are on but no service has `buttons` |

A service stopped this way is down on purpose: `stopped_by` names who did it, under the same rules as "A demo that is
also a watched service" above. It gets no row in the demo list. A service that is in the demo list too is stopped and
started as that demo, so its row turns with it. Every press that did something, or tried to, is written to the journal.

## The service worker (`GET /sw.js`)

The page's own script `web/sw.js`, with two lines in front:

```js
const NADI_BUILD = "3fa1c09d2be47a10";
const NADI_FILES = ["./", "./css/app.css", "./js/main.js"];
```

`NADI_BUILD` changes whenever any file of the page changes; `NADI_FILES` lists every file the page is made of. A
browser only runs a service worker on https (or on `localhost`), so on the plain http address the page works as
before, without one. The worker keeps a copy of the page's files so the page opens without the network; it never
keeps or answers `/api/…` requests, which always go to the server.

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
| A watched service down, unless it was stopped with Nadi's own button | | any | |
| A way in closed (any door in the settings) | | | any |
| A network folder not ready (any share in the settings) | | yes | |
| Internet unreachable for 2 min | | yes | |
| A job's last run failed, or a systemd unit is in `failed` | yes | | |
| A job's last run is older than its `max_age_h` | yes | | |
| Restart needed for updates | yes | | |
| Main disk full within `disk_days` (14) days, by the outlook | yes | | |

These are the defaults. The settings file's `[thresholds]` table changes them for one server, and the snapshot's
`thresholds` says which are in use. The holding times (2 minutes, 10 seconds) are constants in
`backend/nadi/rules.py`.

How the rules avoid false alarms:

- Some laptop CPUs really do touch 95 to 98 °C for a second or two when they sprint, with the fans still at rest.
  That is why "critical" needs 10 s in a row (`CPU_CRIT_HOLD_S` in `rules.py`).
- A service, probe, door or share that looks down right after looking fine is checked again 10 s later before it counts.
  A service that is `activating` gets 2 minutes. The home network door needs two failed checks in a row.
- A service stopped with Nadi's own button is down on purpose until it runs again (see "Demos").
- For the first 2 minutes after the server starts, services, doors, shares, internet and jobs are not judged.
- When a check could not be made at all (the tool didn't answer), open issues stay open instead of "solving" themselves.
- A rule whose reading is `null` is simply not judged: a machine with no battery never gets a battery warning.
