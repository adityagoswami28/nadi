# Nadi API contract

Nadi ("pulse") is a health page for a home Linux server. It only reads, unless the settings file
switches on one of its actions (see "Actions", "Demos", "Service buttons", "Run now", "The server card" and
"Containers"). The backend (`backend/`) collects readings and
serves this API plus the static page (`web/`). This file is the seam between the two: change it first, then the code.

Every name and address in the examples is made up. What Nadi watches on your own server (services, ways in, jobs)
is set in a settings file: see `nadi.example.toml` and the README.

## Conventions

- Read-only by default. Only `GET` and `HEAD`; any other method gets `405`. No request changes anything on the
  server. The exceptions are the `POST /api/act/…` requests, which exist only when the settings file has an
  `[actions]` table (see "Actions" and the sections after it).
- Reading needs no identity, with one exception: `GET /api/logs` is answered only for the people in
  `[actions] allow` (see "Logs"), because logs can hold secrets.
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
| `POST /api/act/job` | Start one scheduled job now (below, "Run now"). `405` unless actions are switched on |
| `POST /api/act/machine` | Install updates or restart the server (below, "The server card"). `405` unless actions are switched on |
| `POST /api/act/container` | Restart one Docker container (below, "Containers"). `405` unless actions are switched on |
| `POST /api/act/watch` | Put a service Nadi found by itself into the settings file, or take it out again (below, "Watch it"). `405` unless actions are switched on |
| `GET /api/logs?kind=…&key=…` | The newest lines of a service's or a job's log, for the people in `allow` only (below, "Logs") |
| `GET /api/rewind?range=1h\|24h\|7d` | The strip of kept moments, for Rewind (below). `404` unless `[rewind]` is set |
| `GET /api/moment?ts=…` | The server as it was at one minute, in the shape of `/api/now` (below, "Rewind"). `404` unless `[rewind]` is set |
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
  "version": "1.7.0",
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
     "unit": "media-server.service", "state": "active", "ok": true, "since": 1796893300.0, "mem": 593494016,
     "auto_restart": true, "restarts": 0, "stopped_by": null, "can": ["restart", "stop"],
     "found": false, "first_seen": null, "new": false,
     "open": {"url": "https://homelab.example.ts.net:8443/", "from": "serve", "public": false}, "logs": true,
     "watch": null},
    {"key": "auto.recipe-box", "label": "Recipe box", "what": "", "scope": "user", "unit": "recipe-box.service",
     "state": "active", "ok": true, "since": 1797200000.0, "mem": 88000000, "auto_restart": true, "restarts": 0,
     "stopped_by": null, "can": [], "found": true, "first_seen": 1797199700.0, "new": true, "open": null, "logs": true, "watch": "add"}
  ],
  "discover": {"on": true, "ts": 1797222400.0, "more": 0, "file": "~/nadi/nadi.toml", "buttons": ["start", "stop"]},
  "doors": [
    {"key": "ssh", "label": "SSH", "what": "Terminal login from a laptop or phone", "ok": true, "detail": "Listening on port 22",
     "open": null},
    {"key": "cockpit", "label": "Cockpit", "what": "Web console with a terminal", "ok": true,
     "detail": "Listening on port 9090", "open": {"url": "https://homelab.example.ts.net:9090", "from": "settings", "public": null}}
  ],
  "shares": [
    {"key": "photo-drive", "label": "Photo drive", "what": "8 TB of photos, read-only", "ok": true, "detail": "Ready",
     "user": "sam", "share": "Photos", "host": "homeserver.example.ts.net", "address": "100.101.102.103",
     "links": {"computer": "smb://sam@homeserver.example.ts.net/Photos", "phone": "smb://100.101.102.103"}}
  ],
  "jobs": [
    {"key": "backup", "label": "Nightly backup", "what": "Copies the apps' data to a second disk",
     "scope": "system", "last_ts": 1797149000.0, "last_ok": true, "next_ts": 1797235256.0, "running": false,
     "running_since": null, "started_by": null, "can_run": true, "logs": true}
  ],
  "containers": {"state": "ok", "ts": 1797222650.0, "more": 0, "items": [
    {"name": "photo-db", "what": "The photo library's database", "image": "postgres:16", "state": "running",
     "health": "healthy", "since": 1796893320.0, "restarts": 0, "policy": "unless-stopped", "ports": [],
     "mem": 301989888, "ok": true, "open": null, "can": ["restart"]}
  ]},
  "machine": {
    "upgrade": {"offered": true, "why_not": null, "say": null, "running": false, "since": null,
                "last": {"ts": 1797163400.0, "result": "done", "packages": 14, "say": "14 packages were updated."}},
    "restart": {"offered": true, "why_not": null, "say": null, "last_ts": null}
  },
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
  "actions": {"agent": false, "demos": false, "services": true, "logs": true, "jobs": true, "containers": true,
              "machine": true, "watch": true},
  "demos": {"ts": 1797222650.0, "items": [
    {"id": "u-3f9a1c2b7d", "kind": "unit", "name": "Garden notes", "project": "garden-notes", "ports": [8420],
     "state": "running", "since": 1797000000.0, "mem": 212000000, "can_start": false},
    {"id": "p-91be02aa4c", "kind": "process", "name": "midnight-game", "project": "midnight-game", "ports": [5173],
     "state": "running", "since": 1797219000.0, "mem": 96000000, "can_start": false},
    {"id": "u-7c11d0e9a2", "kind": "unit", "name": "Photo wall", "project": "photo-wall", "ports": [8090],
     "state": "stopped", "since": 1797221000.0, "mem": null, "can_start": true}
  ]},
  "rewind": {"on": true, "keep_days": 7, "since": 1796700000.0}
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
  `share.<key>`, `job.<key>` (the last run failed), `job.<key>.stale` (overdue), `container.<name>` (a Docker container
  that should run does not, or keeps restarting; see "Containers") and `unit.<name>` (some other systemd unit failed).
  The page uses the part before the first dot to link an issue to a vital or a section.
- `verdict.issues[].since` survives a Nadi restart of 15 minutes or less.
- `verdict.issues[].next` is one plain sentence on what happens next: whether something is already trying to mend it,
  when it is tried again, or that nothing will change until a person acts. `null` when Nadi has nothing true to say.
  `self_heals` is `true` when it usually mends itself (a hot CPU cools, systemd restarts a service), `false` when it
  will stay this way until someone acts, `null` when Nadi cannot tell.
- `verdict.issues[].thread` is `{"link": "https://…", "ts": 1797222662.1}` when a coding agent was asked to look into
  this issue while it has been showing, else `null`. The key is absent when actions are switched off.
- An issue key maps to a row of the page: `service.<key>` to that service, `door.<key>` to that door,
  `share.<key>` to that share, `job.<key>` and `job.<key>.stale` to that job, `container.<name>` to that container,
  `update.reboot` to the updates box. The page shows the issue's note on that row too.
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
- `services[].scope`: `user` (a systemd user unit), `system`, or `probe` (an HTTP health check). `unit` is the
  systemd unit's name, `null` for a probe. `state` is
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
- `services[].found` is `true` for a service Nadi found by itself (see "Services Nadi found by itself"), `false`
  for one from the settings. `first_seen` is when Nadi first saw a found one, `null` for the others. `new` is `true`
  for 7 days after `first_seen`, and never for what Nadi found on its very first look.
- `services[].watch` is what `POST /api/act/watch` would do with the service: `"add"` for a found one, `"remove"` for
  one that was added with it, else `null` (always `null` without `[actions.watch]`). Whether this visitor may press is
  `can_act` of `GET /api/me`.
- `services[].open` and `doors[].open` are the address of the thing's own page, or `null` (see "Open").
- `services[].logs` and `jobs[].logs` say whether the thing has a log Nadi can show: `true` for a unit (`user` or
  `system`, found or from the settings) while `[actions.logs]` is set, `false` for a probe and whenever
  `[actions.logs]` is not set. Whether this visitor may read it is `may_read_logs` of `GET /api/me`.
- `services[].stopped_by` is the name of the person who stopped the service with Nadi's own button (see "Demos"),
  while it is down because of that, else `null`. `ok` is still `false` and `state` is still systemd's word (`failed`
  when the program ended with an error code on being told to stop), but it is no issue: the verdict, the journal
  and the alerts say nothing about it, and the page shows the row as stopped on purpose. The name is the one the
  journal has, `Someone` when Nadi had none. Only a `user` service can have it. It is `null` as soon as the
  service has run again, so a crash after that is an issue as always ("Demos" says how Nadi knows).
- `jobs[]` are systemd timers. `last_ok` is `null` if the job never ran or systemd forgot the result across a
  restart (Nadi remembers results it has seen). `running` is true while the job is at work. `scope` as for services.
  `running_since`, `started_by` and `can_run` belong to "Run now" (below).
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
  `power`, `service`, `door`, `share`, `temp` (also used for load), `disk`, `mem`, `net`, `update` (also the result of
  "Install updates"), `job`, `container`, `agent` (someone asked an agent to look into an issue), `action` (someone
  pressed a button: a demo, a service, Run now, a container, Install updates, Restart the server), `nadi` (first
  start, or trouble saving history). Nadi's own restarts are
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
  is a different question, answered by `GET /api/me`. In the same way: `actions.logs` is `true` when
  `[actions.logs]` is set; `actions.jobs` when any job has `run = true`; `actions.containers` when `[containers]`
  has `restart = true` and `[actions]` allows someone; `actions.machine` when `[actions.machine]` has `upgrade` or `restart` set to `true`.
- `containers`, `machine`, `discover` and `rewind` are described in their own sections below.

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
| `[discover]` table | `discover.on` is `false`, `ts` `null`, `more` `0`, and no service has `found: true` |
| `[actions.watch]` table | every `watch` is `null`, `actions.watch` is `false`, `discover.buttons` is `[]`, `POST /api/act/watch` is `503` |
| `[open]` table and no `open` in the settings | every `open` is `null` |
| `[actions.logs]` table | every `logs` is `false`, `actions.logs` is `false`, `may_read_logs` is `false`, `GET /api/logs` is `503` |
| `[containers]` table | `containers` is `{"state": "off", "ts": null, "more": 0, "items": []}`, `actions.containers` is `false` |
| `run = true` on any job | every `can_run` is `false`, `actions.jobs` is `false`, `POST /api/act/job` is `503` |
| `[actions.machine]` table | `machine.upgrade` and `machine.restart` both have `offered: false` and `why_not: "off"`, `actions.machine` is `false` |
| `[rewind]` table | `rewind` is `{"on": false, "keep_days": null, "since": null}`, `GET /api/rewind` and `GET /api/moment` are `404` |
| `apt-check` tool (most systems other than Ubuntu) | `updates.pending` and `security` are `null`. Without unattended upgrades `last_run_ts` is `null` too. `reboot_required` is `false` |

## Who is asking (`GET /api/me`)

```json
{"can_act": true, "may_read_logs": true, "name": "Asha", "device": "phone", "why": null}
```

Reading the page needs no identity. Pressing a button does. `can_act` is `true` only when the request comes from a
device that belongs to a person listed in `[actions] allow`. `may_read_logs` is `true` when `can_act` is and
`[actions.logs]` is set: the page shows "See the logs" only then. Nadi learns who is asking in one of two ways: a request that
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

## Open (`open` on services, doors and containers)

A link to the page of an app on this server. `open` is an object or `null`:

```json
{"url": "https://homelab.example.ts.net:8443/", "from": "serve", "public": false}
```

| Field | Meaning |
|---|---|
| `url` | The address to open, ready to use as it is. Only `http://` or `https://`, never with a login in it |
| `from` | `settings`: written as `open = …` in the entry. `serve`: Nadi found it in Tailscale Serve's table |
| `public` | `true` when Serve publishes the page to the whole internet (Funnel), `false` when only the tailnet can reach it, `null` for an address from the settings (Nadi cannot tell) |

Where the address comes from, in this order:

1. `open = "…"` in the `[[services]]` or `[[doors]]` entry, taken as written. It works without `[open]`.
2. With `[open] serve = true`: Nadi reads `tailscale serve status --json` every 5 minutes. For each web handler that
   passes requests to `http://127.0.0.1:<port>` or `http://localhost:<port>` (or `https://` or `https+insecure://` of
   those, for an app that serves https itself; without a port, 80 for http and 443 for https), it looks for what listens on that
   port: a process of Nadi's own account that runs in a watched or found service (the same socket table and
   `/proc/<pid>/cgroup` that name the programs in `procs`), a probe whose `url` uses that port, or a container
   that publishes it (`containers.items[].ports`). The link is `https://<name>:<port><path>`, or `http://…` when
   Serve serves plain http there, without `:<port>` when it is 443 for https or 80 for http. One port with both:
   the https one. A handler at a path other than `/` links to that path. The link is given only when a page
   answers behind it (below).
3. Nothing found: `null`. Nadi never guesses.

**The check.** An app can publish a port that is no page, such as a JSON API. So at the same 5 minute look Nadi sends
one `GET` to the local address behind each link from Serve. The request has the path, the `Host` and the
`X-Forwarded-Host` and `X-Forwarded-Proto` lines that Serve would send. It has no cookies and no login headers.

| What answers | A page? |
|---|---|
| `2xx` with the content type `text/html` or `application/xhtml+xml`. A login page counts | Yes |
| A redirect | Followed, at most 5 times, while the browser stays at the link's own address and under the handler's path. The last answer decides. A redirect to any other address is no page, and so is one to `127.0.0.1` written out in full, which leads a visitor to their own device |
| `401` or `403` | Yes when the browser can get in from there: `WWW-Authenticate` asks for `Basic` or `Digest`, or the HTML has a password field. HTML that sends the browser on (`<meta http-equiv="refresh">`) counts as a redirect. Otherwise no |
| Any other content type, any other `4xx`, `5xx`, a bad certificate behind `https://`, or no answer | No |

Nadi connects only to the `127.0.0.1` or `localhost` port that Serve's table names. It never connects to an address
from a redirect. Behind `https+insecure://` it takes any certificate, as Serve does. A check takes at most 5 seconds,
redirects included, and reads at most 16 KB of an answer. The checks run 4 at a time, away from the other readings, so
a port that hangs delays none of them. At most 64 links are checked. Nothing of an answer is kept, logged or sent to
the page.

A link that was good stays for two looks without a page and goes at the third, so an app that restarts keeps
it. In the first 5 minutes after Nadi starts, it looks again after a minute while a served port does not answer yet.

**Which port.** A service or a probe takes its own port. A container takes the first of its ports that has a page.
When no port of a service or a probe has a page, it may take the link of a sibling port: another port published by
the same container as its own port. This needs `[containers]`. When two siblings have a page, nothing says which one
is meant and `open` is `null`. The same holds when two containers name the service's port. For example, an app's
container publishes 8888, a JSON API with the health address the probe asks, and 9999, its web page. The probe and
the container both link to 9999. Docker names no ports for a container that is not running, so its last ones count
for the link for 10 more minutes.

An `open = "…"` from the settings always wins. Nadi never checks it.

Never linked: Nadi's own Serve entry (it is this page), a doors entry through Serve (a door links only through
`open` in the settings), a listener that belongs to another account and matches no probe or container, and an
address the server binds directly on its Tailscale address: such a page gets a link only from `open = …`.

`tailscale` missing, logged out or refusing, or a Serve answer Nadi does not understand: no links from Serve, one
line in Nadi's log, and the links from the settings still work. A service that is stopped keeps a link from Serve
for up to 15 minutes, and gets it back at the first look that finds its page again. A link from the settings
stays. The page says that it will not answer while the service is stopped.

## Services Nadi found by itself (`[discover]`)

With `[discover]` in the settings, What is running also lists the services of Nadi's own user that nobody named.
Every 5 minutes Nadi asks its user's service manager for its unit files (one `systemctl --user` call); their state
comes from the same `systemctl --user show` call the services check makes every 30 seconds. `discover` in the
snapshot:

| Field | Meaning |
|---|---|
| `on` | `true` when `[discover]` is set |
| `ts` | When Nadi last looked, `null` before the first look |
| `more` | How many more it found than the 24 it lists |
| `file` | Where the settings file is on the server, `null` when Nadi runs without one. A path in the home folder starts with `~`, so it does not name the account |
| `buttons` | The buttons a service gets when it is added from the page (`[actions.watch] buttons`), `[]` when that is off |

A unit is listed when all of these hold: its unit file is in `~/.config/systemd/user` or
`~/.local/share/systemd/user` (not generated, not made for one run with `systemd-run`, not from a package); it is
enabled, or running now; it is not `Type=oneshot` and no timer starts it (that is a job); it is not Nadi itself, not
a `[[services]]` entry with the same unit, not in `[discover] never`, and not a demo (its working folder inside
`[actions.demos] roots`: it is in the demo list already).

A found service is an entry of `services` with:

- `key`: `auto.` and the unit's name without `.service`, with every character other than letters, digits and
  `_ . -` turned into `-`, cut to 64 characters. When two units end up with the same key, the second (by unit
  name) gets `-` and the first 6 hex digits of the SHA-256 of its unit name at the end, inside the 64. A key in
  the settings file can never start with `auto.` (Nadi refuses such a file), so the two never meet.
- `label` and `what`: from the unit's `Description`, made one line. Up to 60 characters it is the `label` as it is,
  and `what` is `""`. A longer one is often "Name: what it does". So when a `: `, ` - `, `; `, `. ` or ` (` comes
  within the first 60 characters, what is before it is the `label` and what comes after it is `what`. Without
  such a place the `label` is as many whole words as fit, with `…`. `what` has at most 160 characters. No
  description: the unit's name. It is text someone else wrote: shown, never used as a command or a path.
- `scope`: `user`. `unit`: the unit's name. `found`: `true`.
- `state`, `ok`, `since`, `mem`, `auto_restart`, `restarts` as for a watched service. `stopped_by`: `null`.
  `can`: `[]`. `open` and `logs` as for any service.
- `first_seen` and `new` (above). Everything the first look after Nadi starts with `[discover]` finds counts as
  seen already, with `new: false`. So does everything after the history file was lost.

Found services come after the ones from the settings, sorted by `label`. A found service is never judged: being
down raises no issue, no `unit.<name>` issue either, writes nothing in the journal and sends no alert. Its lamp
and its note say how it is. Once the settings name its unit in `[[services]]`, it is that entry and nothing else.
A unit file that is deleted, or a unit that is disabled and stops, leaves the list at the next look. A listed unit
that fails stays listed while it is failed, even when it is not enabled (a unit started by hand that crashed). And
a failed unit of Nadi's user whose unit file lies in those two folders raises no `unit.<name>` issue either while
`[discover]` is on, unless `[[services]]` names it, also when it failed before Nadi listed it.
`systemctl` that hangs or fails: the last list stays for 3 looks, then no found services are listed.

### Watch it (`POST /api/act/watch`)

With `[actions.watch]` in the settings, one press puts a found service into the settings file, and Nadi watches it
from that moment, without a restart. The request is checked exactly like `POST /api/act/agent`:
`{"service": "auto.recipe-box", "do": "add"}`. `do` is `add` or `remove`. Nothing else in the request is looked at.

`add` takes the `key` of a found service, which Nadi looks up in its own list. It writes one `[[services]]` block after
the last one in the file, made from the unit it found: `key` (the found one without `auto.`, with `-2` and so on when
that is taken), `label`, `what` when there is one, `scope`, `unit`, and `buttons` as in `[actions.watch]`. A comment
above it says when it was added. A unit the file names already is not added again: that entry counts, and the answer
has `existing: true`. `remove` takes the `key` of a service that was added this way, and takes that same block out
again. It does so only while the block is in the file as Nadi wrote it. An entry a person wrote or changed is theirs.

How the file is changed. Under a lock that `deploy.sh` takes too, Nadi reads the file, puts the lines in, and reads the
result again: it must say what the old file said plus that one entry, and pass every check Nadi makes at a start. Then
it is written beside the old one, with the old one's permissions, and renamed over it. When anything on the way fails,
or the file was saved by someone else meanwhile, the old file stays and Nadi goes on as before. Any other change in
the file still waits for the next start.

| Status | Body | When |
|---|---|---|
| `200` | `{"ok": true, "existing": false, "service": {…}, "say": "…"}` | Done. `service` is the entry of `services` as it is now, under its new key. After a `remove` it is the found service again, or `null` when Nadi does not find it |
| `400` | `{"ok": false, "error": "bad-request", "say": "…"}` | Not JSON, too long, no `service`, a `do` that is neither of the two, or a missing header |
| `403` | `{"ok": false, "error": "not-allowed", "say": "…"}` | The caller may not act, or the `Origin` is wrong |
| `404` | `{"ok": false, "error": "no-such-service", "say": "…"}` | Nadi lists no such service |
| `404` | `{"ok": false, "error": "not-added", "say": "…"}` | `remove` for a service that was not added from the page |
| `405` | plain text | Actions are switched off |
| `409` | `{"ok": false, "error": "bad-settings", "say": "…"}` | The file has a mistake in it, or is gone. Nadi's log says what is wrong |
| `409` | `{"ok": false, "error": "edited", "say": "…"}` | `remove`, and a person changed the entry since |
| `409` | `{"ok": false, "error": "changed", "say": "…"}` | Someone else saved the file at that moment |
| `409` | `{"ok": false, "error": "no-place", "say": "…"}` | The services are written in a form a block cannot be added to (`services = [ … ]`) |
| `429` | `{"ok": false, "error": "busy", "say": "…"}` | Another change to the file is still under way |
| `502` | `{"ok": false, "error": "failed", "say": "…"}` | The file could not be written |
| `503` | `{"ok": false, "error": "not-enabled", "say": "…"}` | No `[actions.watch]`, or Nadi runs without a settings file |

Both are written in the journal with who pressed. A service that is taken out while it is down ends its issue without
a word: it is not "back".

## Logs (`GET /api/logs`)

The newest lines of the log of a service or a job, for the people in `[actions] allow` only. Off unless the
settings have `[actions.logs]`.

```
GET /api/logs?kind=service&key=photo-library
GET /api/logs?kind=service&key=photo-library&after=s=6a1f…;i=2b0c;b=93ce…;m=1f2e3d;t=63f0a1b2c3d4e;x=8c41…
GET /api/logs?kind=job&key=backup&until=1797200000
GET /api/logs?kind=upgrade
```

- `kind`: `service` (any entry of `services` with a unit, found ones included), `job`, or `upgrade` (the log of
  "Install updates", see "The server card"; no `key`).
- `key`: the entry's key. The unit, and whether it is a user or a system unit, come from Nadi's own lists, never
  from the request.
- `after`: a cursor from an earlier answer. Only lines after it come back. It must match journald's cursor format
  exactly: `s=` 32 hex digits, `;i=`, `;b=` 32 hex digits, `;m=`, `;t=`, `;x=`, each of the others 1 to 16 hex digits,
  in that order, nothing else. This and `until` are the only parts of a request that reach a command line.
- `until`: Unix seconds. The lines up to that moment, and no following (Rewind). Not together with `after`.

The request must carry the header `X-Nadi-Action: 1`, like a button's. Nadi asks
`journalctl [--user] -u <unit> -o json --output-fields=MESSAGE,PRIORITY --no-pager -n <lines>` (with `--until`, or
with `--after-cursor` and one line more: when that one more comes, more came than fit, and Nadi asks again for the
newest `<lines>`), with a 5 second timeout for the whole request and at most 2 at once.

```json
{"kind": "service", "key": "photo-library", "unit": "photo-library.service", "scope": "user",
 "lines": [{"ts": 1797222600.123, "priority": 6, "text": "Listening on port 8420"},
           {"ts": 1797222611.807, "priority": 3, "text": "Could not open the photo folder"}],
 "cursor": "s=6a1f…;i=2b0c;b=93ce…;m=1f2e3d;t=63f0a1b2c3d4e;x=8c41…",
 "follow": true, "skipped": false, "state": "ok", "say": null}
```

| Field | Meaning |
|---|---|
| `lines` | Oldest first, so the newest is at the bottom. At most `[actions.logs] lines` (80). With `after`, only newer lines; `[]` when nothing new came |
| `lines[].ts` | When journald wrote the line, Unix seconds with three decimals |
| `lines[].priority` | journald's priority, `0` (emergency) to `7` (debug), or `null`. `3` and lower are errors: the page marks them with the level icon and word "Needs a look", never colour alone |
| `lines[].text` | The message. Terminal colour codes and control characters removed, invalid UTF-8 and binary data replaced, cut to 500 characters. A message longer than 4 KB is not read at all (journalctl leaves it out unless asked for everything): its text is a short note that says so. Text someone else wrote: shown as text |
| `cursor` | The cursor of the newest line in `lines`; when `lines` is empty, the `after` that was sent, or `null` |
| `follow` | `true`: ask again with `after=<cursor>` (every 3 seconds while the panel is open and the tab is seen). `false` with `until` |
| `skipped` | `true` when more lines came after the cursor than fit, and the oldest of them were left out |
| `state` | `ok`; `empty` (the unit has written nothing that is still kept); `no-access` (Nadi's account may not read the system's logs: it needs the `adm` or `systemd-journal` group); `slow` (journalctl took longer than 5 seconds, or wrote more than 2 MB, or 64 KB of errors: it is stopped, and `lines` holds what came, `say` says which) |
| `say` | One plain sentence for any `state` other than `ok`, else `null` |

The answer has `Cache-Control: no-store`. The page never keeps logs (not in localStorage, not in the service
worker), and Nadi never writes them into Rewind's history, the journal or an alert. A probe and a container have no
logs in 1.5.

| Status | Body | When |
|---|---|---|
| `200` | above | |
| `400` | `{"ok": false, "error": "bad-request", "say": "…"}` | No `X-Nadi-Action` header, `kind` missing or unknown, `key` missing (or given with `upgrade`), a cursor that does not match, `until` that is not a plain number of seconds (digits, at most 6 after the point), both `after` and `until`, or one of these names given twice |
| `403` | `{"ok": false, "error": "not-allowed", "say": "…"}` | The caller is not in `allow`, checked exactly as for a button (see `GET /api/me`) |
| `404` | `{"ok": false, "error": "no-such-log", "say": "…"}` | No entry of that kind with that key, a probe, or `upgrade` while "Install updates" is not set up |
| `429` | `{"ok": false, "error": "too-many", "say": "…"}` | More than one request a second from this person, or 2 already running. With `Retry-After: 1`. A person is the login Tailscale vouched for, whatever device or display name they use |
| `502` | `{"ok": false, "error": "failed", "say": "…"}` | journalctl could not be run at all |
| `503` | `{"ok": false, "error": "not-enabled", "say": "…"}` | `[actions.logs]` is not set (with or without `[actions]`) |

Nadi checks in this order: the header (`400`), `503`, `403`, the rest of `400`, `404`, `429`. So a person who may
not read learns nothing about the keys.

## Run now (`POST /api/act/job`)

Starts one scheduled job now, once, without waiting for it. Checked exactly like `POST /api/act/agent` (the
headers, the `Origin`, who is asking, a JSON body of at most 1 KB): `{"job": "backup", "do": "run"}`. `do` must be
`run`. The key must be that of a `[[jobs]]` entry with `run = true`; the unit comes from the settings.

Nadi runs `systemctl [--user] start --no-block <unit>.service` and looks once, a second later. A `user` job needs
nothing more. A `system` job needs the rule `./deploy.sh root-setup` installs, which names exactly the jobs with
`run = true`; without it systemd refuses.

In the snapshot, each job has:

| Field | Meaning |
|---|---|
| `can_run` | `true` when the entry has `run = true` and the job is not running now and no press for it is under way. Whether this visitor may press is `can_act` of `GET /api/me` |
| `running_since` | When the run that is going on now started, else `null` |
| `started_by` | The name of who pressed Run now, for the run going on now or, once it ended, for the last run while it is the last one. `null` for a run the timer started. `Someone` when Nadi had no name |

When the run ends, `last_ts` and `last_ok` say how it went, as for a run the timer started, and the note offers
"See the logs".

| Status | Body | When |
|---|---|---|
| `200` | `{"ok": true, "job": {…}, "say": "…"}` | Started, or already running (then nothing is started and `say` says since when). `job` is the entry of `jobs` as it is now |
| `400` | `{"ok": false, "error": "bad-request", "say": "…"}` | Not JSON, too long, no `job`, a `do` other than `run`, or a missing header |
| `403` | `{"ok": false, "error": "not-allowed", "say": "…"}` | The caller may not act, or the `Origin` is wrong |
| `404` | `{"ok": false, "error": "no-such-job", "say": "…"}` | No job with that key has `run = true` |
| `405` | plain text | Actions are switched off |
| `429` | `{"ok": false, "error": "busy", "say": "…"}` | Another press is still under way (one at a time, for every button) |
| `502` | `{"ok": false, "error": "no-permission", "say": "…"}` | systemd refused because the server does not let Nadi start it yet. `say` names `./deploy.sh root-setup` |
| `502` | `{"ok": false, "error": "failed", "say": "…"}` | systemd refused for another reason, or did not answer in 20 seconds |
| `503` | `{"ok": false, "error": "not-enabled", "say": "…"}` | Actions are on but no job has `run = true` |

Every press is written to the journal (`kind: "action"`, `level: "info"`) with who asked. No alert goes out for it.

## The server card (`machine` in the snapshot, `POST /api/act/machine`)

"Install updates" and "Restart the server", on the server card in the Doors room. Off unless the settings have
`[actions.machine]`. Both need `./deploy.sh root-setup`.

```json
"machine": {
  "upgrade": {"offered": true, "why_not": null, "say": null, "running": true, "since": 1797222500.0,
              "last": {"ts": 1797163400.0, "result": "done", "packages": 14, "say": "14 packages were updated."}},
  "restart": {"offered": false, "why_not": "mount", "say": "/mnt/photos has no nofail in /etc/fstab. If its drive were missing, the server would not finish starting.", "last_ts": null}
}
```

| Field | Meaning |
|---|---|
| `upgrade.offered` | `true` when the button can be shown: `upgrade = true` and the root unit `nadi-upgrade.service` is installed. Whether this visitor may press is `can_act` |
| `upgrade.why_not` | `null` when offered, else `off` (`upgrade` is not `true`) or `no-helper` (the root unit is not installed). In a moment: `rewound` |
| `upgrade.say` | One plain sentence for `why_not`, else `null` |
| `upgrade.running` | `true` while `nadi-upgrade.service` runs. `since` is when it started, else `null` |
| `upgrade.last` | The last finished run, from the file the root unit writes (below), or `null`. `result`: `done`, `failed`, or `busy` (apt was busy for 5 minutes, nothing was installed). `packages` is how many were upgraded, `null` when not known. `say` is one plain sentence |
| `restart.offered` | `true` when `restart = true` and every check below passes |
| `restart.why_not` | `null` when offered, else `off`, `encrypted`, `mount`, `cannot-check`, `upgrading` or `too-soon` (below). In a moment: `rewound` |
| `restart.say` | One plain sentence for `why_not`, naming the disk or the mount, else `null` |
| `restart.last_ts` | When a restart was last asked from Nadi, else `null` |

Whether a restart is waiting is `updates.reboot_required`: the card reads it from there.

### The next quiet time for a restart (`machine.restart_window`, settings `[restart_window]`)

When a restart would interrupt no scheduled job. It is advice: it never changes `restart.offered`, and the button
works outside the window too. `null` without `[restart_window]`, and in a moment of the past.

```json
"restart_window": {
  "ts": 1797600000.0,
  "state": "later",
  "start": 1797603000.0,
  "end": 1797609900.0,
  "before": {"label": "Photo index", "source": "user", "ts": 1797601500.0},
  "next": {"label": "Nightly backup", "source": "system", "ts": 1797610200.0},
  "busy": [{"label": "A Hermes job", "source": "hermes", "until": 1797600600.0}],
  "complete": false,
  "sources": [
    {"key": "system", "label": "System timers", "state": "ok", "jobs": 21, "frequent": 1, "say": null},
    {"key": "t3", "label": "T3 Code", "state": "unread", "jobs": 0, "frequent": 0, "say": "T3 Code's tasks could not be read."}
  ]
}
```

| Field | Meaning |
|---|---|
| `ts` | When it was worked out. The page treats one older than 15 minutes, or more than 10 seconds in the future, as unknown |
| `state` | `now` (a window is open), `later` (the next one starts at `start`: a forecast, which does not turn into `now` by itself), `none` (no gap is long enough in the next 48 hours), `unknown` (no source could be read) |
| `start`, `end` | The window. `start` is `ts` or earlier when `state` is `now`. `end` is `null` when nothing is planned before the 48 hours end. Both `null` for `none` and `unknown` |
| `before` | With `later`: the first planned job that is still ahead and comes before the window, or `null` when only what runs now is in the way. `null` for the other states |
| `next` | The job that ends the window, or `null`. `ts` is its earliest start, and the window ends 5 minutes before it |
| `busy` | What is running now and would be interrupted. `until` is a guess from earlier runs, or `null` when nobody knows. At most 5 |
| `complete` | `false` when a source that is there could not be read in full. The page then never calls the time safe, and names the source |
| `sources` | Every place Nadi looked, in a fixed order: `system`, `user`, `cron`, `hermes`, `t3`, `updates`. `state` is `ok`, `absent` (not on this server; it does not touch `complete`), `partial` (some of it could not be read or understood, or there was more than Nadi looks at) or `unread`. `jobs` counts what is planned, `frequent` those left out because they run every 30 minutes or more often. `say` is one plain sentence for `partial` and `unread` |

T3 Code's agents at work now are in `busy` as "A T3 Code agent" or "2 T3 Code agents", with `until` `null`. The
label of a Hermes job or a T3 Code task is "A Hermes job" or "A T3 Code task", because their names can be
private and everyone who can open the page sees them. `names = true` shows the real names. Nadi never reads a prompt.

A client may say that now is a good time only when all of this is true: `state` is `now`, `complete` is `true`,
`busy` is empty, `end` is still ahead, and `ts` is recent (the page takes 6 minutes, three looks) by a clock that
the client can trust. After the `start` of a `later` window has passed, the page says "Looks quiet" until the next
answer. The server looks again within seconds of that start.

When Nadi is in doubt, the source is `partial` or the job stays in `busy`. A cron job counts for as long as cron
waits for it. A program that a cron job left running, or that an `@reboot` line started, counts for its first 6
hours and is then a program that stays. A service that a timer started and that is no one-shot makes its source
`partial` after 6 hours, because it may be either.

A server that does not come back by itself after a restart would lock everyone out. So before offering it, Nadi
checks, every 5 minutes, from files any account may read:

- `encrypted`: the root file system sits on an encrypted device (a `dm` device whose `dm/uuid` starts with
  `CRYPT-`, under `/` in `/sys/block`), or another file system mounted now (`/proc/mounts`) sits on one on the same
  disk as `/`, or `/etc/crypttab` has a line without `nofail` or `noauto` and without a key file (its third field
  missing, `none` or `-`). Each may ask for a passphrase at boot. Nadi cannot tell whether a key unlocks it by
  itself, so the answer is no. A crypttab line with a key file (`/dev/urandom` for swap, a key on disk) passes.
- `mount`: a line of `/etc/fstab` that the boot waits for and that may fail. Every line other than `/`, swap,
  file systems without a device (`tmpfs`, `proc`, `sysfs` and the like) and those on the same disk as `/` must
  have `nofail` or `noauto`.
- `cannot-check`: one of those files (`/proc/mounts`, `/sys/block`, `/etc/fstab`, `/etc/crypttab`) could not be
  read.
- `upgrading`: updates are being installed. `too-soon`: a restart was asked from Nadi less than 10 minutes ago.

`POST /api/act/machine` is checked exactly like `POST /api/act/agent`: `{"do": "upgrade"}` or `{"do": "restart"}`.

- **upgrade**: `systemctl start --no-block nadi-upgrade.service`. The unit runs `apt-get update` and then
  `apt-get upgrade` (never `dist-upgrade`, never removes a package, keeps changed config files, waits up to 5
  minutes for apt's lock) in its own root unit, so losing the page or Nadi does not stop it.
  When Nadi sees it has ended, it counts `updates.pending` and `security` again at once, not at the next
  hourly look.
- **restart**: Nadi writes the journal entry first (`kind: "action"`, title "Restarted from Nadi", with who asked),
  answers, and a second later runs `systemctl reboot`. The page then shows its offline state and comes back by
  itself. The boot entry after it says how long the server was away; with `[alerts] restarts = true` it goes out as
  a message, as after any restart. Before it answers, Nadi asks logind whether this account may restart the
  machine (`CanReboot`). Only the exact answer `yes` goes on: any other answer is `502 no-permission`, and no answer,
an error or a timeout is `502 failed`. Either way nothing is kept or planned and the server is not restarted. When
the reboot itself
  is refused after the answer went out, the journal says so ("The server did not restart", `level: "watch"`) and
  the 10 minutes are forgotten, so it can be tried again.

| Status | Body | When |
|---|---|---|
| `200` | `{"ok": true, "machine": {…}, "say": "…"}` | Started (upgrade), about to restart (restart), or an upgrade already running (nothing is started) |
| `400` | `{"ok": false, "error": "bad-request", "say": "…"}` | Not JSON, too long, a `do` that is neither word, or a missing header |
| `403` | `{"ok": false, "error": "not-allowed", "say": "…"}` | The caller may not act, or the `Origin` is wrong |
| `405` | plain text | Actions are switched off |
| `409` | `{"ok": false, "error": "not-offered", "why_not": "…", "say": "…"}` | That button is not offered now: `why_not` as in the snapshot |
| `429` | `{"ok": false, "error": "busy", "say": "…"}` | Another press is still under way |
| `502` | `{"ok": false, "error": "no-permission", "say": "…"}` | systemd or logind refused: the server does not let Nadi do it yet (`./deploy.sh root-setup`) |
| `502` | `{"ok": false, "error": "failed", "say": "…"}` | Refused for another reason, or no answer in 20 seconds |
| `503` | `{"ok": false, "error": "not-enabled", "say": "…"}` | `[actions.machine]` sets neither `upgrade` nor `restart` |

One machine action at a time: no restart while updates install, at most one restart in 10 minutes. Every press is
written to the journal with who asked; no alert goes out for a press. When an upgrade ends, Nadi writes its result
in the journal (`kind: "update"`, `level` `info` when done, `watch` when it failed or apt was busy).

## Containers (`containers` in the snapshot, `POST /api/act/container`)

Docker's containers, with their state, memory and restarts. Off unless the settings have `[containers]`. Nadi cannot
ask Docker (its socket belongs to root), so a small root helper asks it every 30 seconds and writes a file Nadi
reads in its 30 second doors check (see "The root helper's files" below).

```json
"containers": {"state": "ok", "ts": 1797222650.0, "more": 0, "items": [
  {"name": "photo-db", "what": "The photo library's database", "image": "postgres:16", "state": "running",
   "health": "healthy", "since": 1796893320.0, "restarts": 0, "policy": "unless-stopped", "ports": [],
   "mem": 301989888, "ok": true, "open": null, "can": ["restart"]}
]}
```

| Field | Meaning |
|---|---|
| `state` | `ok`; `stale` (the file is older than 90 seconds: `items` are as it last said); `missing` (no file: the helper is not installed); `unreadable` (the file is there but Nadi cannot read it, or it is not in the format below); `docker-down` (the helper says Docker is not answering); `off` (no `[containers]`). `items` is `[]` for `missing`, `unreadable`, `docker-down` and `off` |
| `ts` | When the helper wrote the file, `null` without one |
| `more` | How many more there are than the 32 listed |
| `items[].name` | The container's name, as Docker's rule allows it: letters, digits and `_ . -`. Text someone else chose |
| `items[].what` | The line for this name from `[containers] what`, else `""` |
| `items[].image` | The image it runs, made one line and cut to 80 characters. Text someone else chose |
| `items[].state` | Docker's word: `created`, `running`, `paused`, `restarting`, `removing`, `exited` or `dead` |
| `items[].health` | Docker's health check: `starting`, `healthy`, `unhealthy`, or `null` without one. Shown, never an issue in 1.5 |
| `items[].since` | When it started (running, paused, restarting) or ended (exited, dead), else `null` |
| `items[].restarts` | How often Docker started it again by its restart policy (Docker's `RestartCount`) |
| `items[].policy` | Docker's restart policy: `no`, `always`, `unless-stopped` or `on-failure` |
| `items[].ports` | The TCP ports it publishes on the server, sorted |
| `items[].mem` | Bytes of memory, read by Nadi from the container's cgroup (`/sys/fs/cgroup/system.slice/docker-<id>.scope/memory.current`). `null` when not running or not found |
| `items[].ok` | `false` when it is trouble (below), else `true`. A container is never judged while `state` is not `ok` |
| `items[].open` | As for a service (see "Open"): only through Serve, for the first published port that has a page |
| `items[].can` | `["restart"]` when `actions.containers` is `true`, `state` is `ok`, the container is `running`, `restarting`, `exited` or `created`, and no press is under way. Else `[]` |

The list holds at most 32: trouble first, then the running ones, then the rest, each by name. A container that
ran for a moment and went (`docker run --rm`) is listed only once two files in a row had it. A container without a
restart policy that has ended stays listed for 24 hours, then leaves.

**Trouble.** A container whose policy is `always`, `unless-stopped` or `on-failure` and that is not running, or
that restarted 3 times in 10 minutes, is an issue `container.<name>` at `warn` ("Needs a look"), like a watched
service: in the verdict, in the journal (`kind: "container"`) and in the alerts. While the file is `stale`,
`unreadable` or `docker-down`, no new container issue starts and those showing stay, for 10 minutes (Docker itself
is watched as a service). After 10 minutes of that, or at once when the file is `missing` (the helper is gone),
those showing are dropped without a journal line: Nadi cannot tell whether they mended, so it says neither "back"
nor anything else. The next fresh file judges every container again. A container Nadi saw running counts as not running only once two files in a row say so: one
file can land in the middle of a restart.

`POST /api/act/container` restarts one. Checked exactly like `POST /api/act/agent`:
`{"container": "photo-db", "do": "restart"}`. `do` must be `restart`. The name must match Docker's rule and be in
Nadi's own list from the file at that moment. Nadi takes the full id that list has for the name and runs
`systemctl start nadi-docker-restart@<id>.service` (64 hex digits, never the name), and waits for it, 60 seconds at
most. That root unit restarts exactly that id when Docker still lists it (what `docker restart` does, through the
same socket), and refuses otherwise: a container made since under the same name is not the one that was pressed.
Then it has the helper write the file again at once.

| Status | Body | When |
|---|---|---|
| `200` | `{"ok": true, "container": {…}, "say": "…"}` | Restarted. `container` is the item as the file now has it |
| `400` | `{"ok": false, "error": "bad-request", "say": "…"}` | Not JSON, too long, no `container`, a `do` other than `restart`, or a missing header |
| `403` | `{"ok": false, "error": "not-allowed", "say": "…"}` | The caller may not act, or the `Origin` is wrong |
| `404` | `{"ok": false, "error": "no-such-container", "say": "…"}` | No container of that name is listed now |
| `405` | plain text | Actions are switched off |
| `409` | `{"ok": false, "error": "not-offered", "say": "…"}` | Its `can` holds no `restart` now (its state, or the file is not fresh) |
| `429` | `{"ok": false, "error": "busy", "say": "…"}` | Another press is still under way |
| `502` | `{"ok": false, "error": "no-permission", "say": "…"}` | systemd refused: the root unit or its rule is not installed (`./deploy.sh root-setup`) |
| `502` | `{"ok": false, "error": "failed", "say": "…"}` | The restart failed (the container went, or another one has its name now) or took longer than 60 seconds |
| `503` | `{"ok": false, "error": "not-enabled", "say": "…"}` | `[containers]` is not set, or its `restart` is not `true` |

Every press is written to the journal with who asked. No alert goes out for it.

## Rewind (`GET /api/rewind`, `GET /api/moment`)

With `[rewind]`, once a minute, in the same write as the minute row of the history, Nadi keeps one more row: the
moment. It holds what the page needs to draw the server at that minute and the history row lacks. Rows older than
`keep_days` go in the hourly clean-up. Logs and anything secret are never kept. Both requests are open to anyone
who can read the page, like `/api/now`.

A moment is the server at the worst verdict of its minute (the latest of equals), so a short alarm is never lost
between two minutes; each thread's load is the minute's average. Memory in a moment (`services`, `containers`,
`procs`) is kept to three figures.

`rewind` in the snapshot: `{"on": true, "keep_days": 7, "since": 1796700000.0}`. `since` is the oldest moment kept,
`null` before the first.

### The strip (`GET /api/rewind?range=1h|24h|7d`)

No `range` means `24h`; another word is `400`.

```json
{"range": "24h", "step_s": 300, "since": 1796700000.0, "keep_from": 1796617862.0,
 "t": [1797136200, 1797136500, 1797136800],
 "level": ["ok", "warn", null],
 "gaps": [{"start": 1797136800.0, "end": 1797137400.0, "kind": "off"}]}
```

- Ranges, mark size, marks: `1h` 1 minute × 60, `24h` 5 minutes × 288, `7d` 30 minutes × 336. `t` holds the
  start of each mark, the last one holds now.
- `level` holds the worst verdict level of the moments in each mark, `null` when none was kept there.
- `gaps` are the stretches of 2 minutes or more inside the range with no moment, oldest first, cut to the range.
  `kind`: `off` (the server was off), `blind` (it was on, but Nadi was not writing: a deploy, Nadi stopped) or
  `unkept` (before `since`, or older than `keep_from`, or a stretch where Rewind was switched off: only the
  history's vitals are kept). A stretch before `since` is `unkept` only where the history has its minutes; where
  it has none, it is `off` or `blind` by the same rules as any other gap.
- `keep_from` is now minus `keep_days`.
- Nadi builds each range at most once a minute and answers from that.

### One moment (`GET /api/moment?ts=<Unix seconds>`)

The kept minute nearest to `ts` (the minute that holds `ts` first), within 2 minutes, in the shape of `/api/now`,
plus:

| Field | Meaning |
|---|---|
| `at` | The minute the row is for (Unix seconds, the start of the minute) |
| `rewound` | `true`. The live snapshot never has it |
| `kept` | `full`: a moment row. `vitals`: older than `keep_days` but within the 90 days of history, a minute with no moment (Rewind was off), or a moment row that can't be read, so only the vitals |
| `format` | The version of the row's format, so a page can tell a row it does not know. With `kept: "vitals"`, the format this Nadi writes |

What a moment holds, field by field. Anything the table does not name is as in `/api/now` at the time of asking
(the host's names, `thresholds`, the settings' labels):

| Field | In a moment |
|---|---|
| `ts` | Same as `at` |
| `host.boot_ts`, `host.uptime_s` | `null` |
| `verdict` | `level`, `headline`, `summary` and `issues` with `key`, `level`, `title`. Each issue's `detail`, `since`, `next` and `self_heals` are `null`; `thread` is left out |
| `cpu` | `pct` (the minute's average), `load` `[load1, null, null]`, `cores` and `threads`, `per_thread` with each thread's `pct` averaged over the minute (`mhz` `null`). `mhz_avg`, `mhz_max` are `null` |
| `mem` | `total`, `pct`, `swap_total`, `swap_pct`; `used` and `available` worked out from `pct`; `cache`, `free`, `swap_used` `null` |
| `disks` | The main disk only, with `pct` from the history and `used`, `free` worked out from it |
| `disk_io`, `net_io` | The minute's averages |
| `temps` | `cpu_c` (the minute's average), `cpu_crit_c`; `sensors` holds `cpu` and `ssd` only; `cores` `[]`; `fans` one entry with the fastest fan, or `[]` |
| `nvme` | `temp_c` from the history; the rest as now |
| `battery` | `present` and `pct`; every other reading `null`; `charger` with every member `null` |
| `net` | Not kept: every reading `null`, `wifi` `null`, `tailscale` with every member `null` and `peers` `[]`. The page says it is not kept, never "a network cable" |
| `folders`, `demos`, `updates`, `forecast`, `uptime` | Not kept: `folders` `{"ts": null, "base": null, "items": []}`, `demos` `{"ts": null, "items": []}`, `updates` with every member `null`, `forecast` and `uptime` `null` |
| `services` | Each kept one: `key`, `state`, `ok`, `mem`, `found` (and `label` for a found one); the rest from the settings. `since`, `auto_restart`, `restarts`, `stopped_by`, `first_seen` `null`; `new` `false`; `can` `[]`; `open` `null`; `logs` as now, but `false` for a service that is not in the live list (a found one that left: `/api/logs` knows only live keys). A service that is gone from the settings since is left out |
| `doors`, `shares` | `key` and `ok`; `detail` `null`; `open` `null`; the rest from the settings |
| `jobs` | `key`, `last_ts`, `last_ok`, `running`; `next_ts`, `running_since`, `started_by` `null`; `can_run` `false`; `logs` as now |
| `containers` | `state` (the helper's) and each item's `name`, `state`, `mem`, `ok`; `what` from the settings; `image`, `health`, `since`, `restarts`, `policy` `null`; `ports` `[]`; `open` `null`; `can` `[]`; `ts` `null`; `more` `0` |
| `procs` | `count` `null`; `by_cpu` and `by_mem` the six busiest of the minute each, with `name`, `service`, `cpu_pct`, `mem`; `pid` and `user` `null` |
| `events` | The journal's newest 40 entries up to `at`, newest first |
| `actions` | Every flag `false`, except `logs` as now: the past cannot be pressed, and its logs can be read with `until` |
| `machine` | Both buttons with `offered: false` and `why_not: "rewound"`; `running` `false`; `last` `null`; `last_ts` `null` |
| `discover` | `on`, `file` and `buttons` as now, `ts` `null`, `more` `0` |
| `rewind` | As now |

With `kept: "vitals"`, only the history's vitals are there: `verdict` is
`{"level": null, "headline": null, "summary": null, "issues": []}`, `per_thread`, `services`, `doors`, `shares`,
`jobs`, `containers.items`, `procs.by_cpu` and `procs.by_mem` are `[]`, and `containers.state` is `off`.

| Status | Body | When |
|---|---|---|
| `200` | above | |
| `400` | `{"error": "…"}` | No `ts`, or one that is not a finite number |
| `404` | `{"error": "no-moment", "before": 1797136740.0, "after": null}` | No row within 2 minutes of `ts`. `before` and `after` are the nearest minutes on each side that would answer `200`, or `null` |
| `404` | `{"error": "not-enabled"}` | `[rewind]` is not set (also for `/api/rewind`) |
| `503` | `{"error": "unavailable"}` | The history file can't be read (also for `/api/rewind`). The live page is not touched |
| `503` | `{"error": "busy"}` | Two moments or strips are being built already, and this request waited 2 seconds for its turn (also for `/api/rewind`). Ask again in a moment |

At most two moments or strips are built at the same time, for everyone together. A strip is built by one request at
a time for each range, and the others take its answer. The answers of the last 64 minutes asked for are kept for a
minute, by the minute they are for, so dragging over the same minutes again opens no row.

A clock that jumps (NTP) can write a minute twice: the newer row wins.

## The root helper's files

Containers and the server card need root, which Nadi does not have. `./deploy.sh root-setup` installs a few root
units once (the person types their password once), and they write files Nadi reads. Nadi reads each one through
`NADI_ROOT`, so the tests can point it at fixtures. The units:

- `nadi-containers.service`: asks Docker's socket every 30 seconds and writes `/run/nadi/containers.json`. It also
  writes at once when it gets `SIGUSR1`.
- `nadi-docker-restart@<id>.service`: a oneshot that restarts the container whose full id (64 hex digits) is `%i`
  (never `%I`), only when Docker lists exactly that id right now, and refuses anything else (a name, a short id, a
  container that has gone). Then it sends `SIGUSR1` to `nadi-containers.service`.
- `nadi-upgrade.service`: the oneshot of "Install updates". It writes `/var/lib/nadi/upgrade.json`.
- A polkit rule that lets the account Nadi runs as start exactly these units (`nadi-docker-restart@` only with a
  64 hex digit instance), the system jobs with `run = true`, and reboot (`org.freedesktop.login1.reboot` and
  `reboot-multiple-sessions`), each only while its setting is on. polkit sees the unit and the verb, not the job
  mode, so the account may also start one of those units in a mode that cancels other jobs queued for it.
- `/usr/local/lib/nadi/granted.sha256`: the SHA-256 of the rule root-setup installed, or `none` without one,
  `0644` so anyone may read it. A normal deploy works out the rule its settings ask for and compares, without
  sudo. When they differ it says the server still allows the old rule until `./deploy.sh root-setup` runs again.

`nadi-containers.service` asks Docker once every 30 seconds. One whole refresh (the list and every container's page)
has 20 seconds; past that it is given up and the old file stays, so its `ts` says how old it is. Its signal
handlers only set a flag, and the signal wakes the wait at once.

### `/run/nadi/containers.json`

```json
{
  "version": 1,
  "ts": 1797222650.0,
  "docker": "ok",
  "containers": [
    {"id": "4f2a…64 hex digits…", "name": "photo-db", "image": "postgres:16", "state": "running",
     "health": "healthy", "created": 1796000000.0, "started": 1796893320.0, "finished": null,
     "restarts": 0, "policy": "unless-stopped", "ports": [5432]}
  ]
}
```

- The folder `/run/nadi` is `0750` and the file `0640`, owned by root, with the primary group of the account Nadi
  runs as (root-setup writes it into the unit in place of `@NADI_GROUP@`, and refuses to install the unit while the
  placeholder is still there). No group is made, so nobody has to log in again. The file is
  written to a new file in the same folder and renamed over the old one, so Nadi never reads half of it. At most
  100 containers, sorted by name; the whole file at most 256 KB.
- `version` is `1`. `ts` is when it was written. `docker` is `ok`, or `down` when the socket is missing or did not
  answer in 5 seconds; then `containers` is `[]`.
- Each container, from `GET /containers/json?all=1` and `GET /containers/<id>/json`: `id` (64 hex digits), `name`
  (without Docker's leading `/`), `image`, `state` (Docker's word), `health` (`State.Health.Status`, else `null`),
  `created`, `started` and `finished` (Unix seconds, `null` for Docker's zero time), `restarts` (`RestartCount`),
  `policy` (`HostConfig.RestartPolicy.Name`, `no` when empty), `ports` (the published TCP ports on the server,
  unique, sorted).
- Nadi takes a file with another `version`, one that is not JSON, or one over the limit as `unreadable`. It skips a
  container whose `id` or `name` breaks the rules above.

### `/var/lib/nadi/upgrade.json`

```json
{"version": 1, "started": 1797163020.0, "ended": 1797163400.0, "result": "done", "packages": 14,
 "reboot_required": false}
```

- `0644`, owned by root, written the same way. `result` is `running` while it works, then `done`, `failed` or
  `busy` (apt's lock was held for 5 minutes and nothing was installed). `ended` is `null` while it runs.
  `packages` is how many were upgraded, `null` when not known.
- Whether it is running now comes from systemd (`nadi-upgrade.service` is `activating`), not from this file: a
  file that says `running` after a power cut is a run that did not end.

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
| A container with a restart policy is not running, or restarted 3 times in 10 minutes | | yes | |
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
- A service Nadi found by itself is never judged. Neither is a container while the root helper's file is old or
  missing: issues that were showing stay, and no new one starts.
- For the first 2 minutes after the server starts, services, doors, shares, internet and jobs are not judged.
- When a check could not be made at all (the tool didn't answer), open issues stay open instead of "solving" themselves.
- A rule whose reading is `null` is simply not judged: a machine with no battery never gets a battery warning.
