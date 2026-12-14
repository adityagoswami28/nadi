# Settings

Nadi reads one settings file, written in [TOML](https://toml.io). This page lists every table and key.
[`nadi.example.toml`](../nadi.example.toml) in the repo root is a commented file to copy.

## Where the file lives

- On your own computer, `deploy.sh` looks for it in this order: the path after `--config`, the path in the environment variable `NADI_CONFIG_FILE`, then `nadi.toml` beside the script. Git ignores a `nadi.toml` in the repo root, so your real addresses stay on your computer.
- The deploy checks the file before anything is sent, then copies it to `~/nadi/nadi.toml` on the server, readable by your user only.
- The service finds it through the environment variable `NADI_CONFIG`, which `nadi.service` sets to `%h/nadi/nadi.toml` (`%h` is your home folder).
- Nadi reads the file once, when it starts. After a change, deploy again.

Reading TOML needs Python 3.11 or newer, on the server and on the computer you deploy from.

## What happens when something is missing or wrong

- **No file** (or `NADI_CONFIG` not set): Nadi starts with the built-in defaults. It listens on `127.0.0.1` only, port 10800, and watches one door, SSH on port 22. No services, no jobs.
- **A table left out of the file**: that table takes its default. A file with only `[server]` still watches the SSH door.
- **A file with a mistake** (not valid TOML, an unknown table or key, an address that is not an address): Nadi does not start, and the log names the file and the problem. This is on purpose. A typo should never quietly turn into "watch nothing" or "listen somewhere else". `deploy.sh` runs the same checks on your computer first, so a file the server would refuse is normally caught before it is sent. On the server, the message is in the log: `./deploy.sh logs`, or `journalctl --user -u nadi`.

To watch nothing in a list, write it as empty: `services = []`, `doors = []` or `jobs = []`.

## `[server]`

| Key | Type | Default | What it does |
|---|---|---|---|
| `name` | text | the machine's hostname | The name shown on the page. At most 64 characters. |
| `bind` | list of IP addresses | `["127.0.0.1"]` | The exact addresses Nadi listens on. `0.0.0.0` and `::` are refused, because they mean every network the machine is on and Nadi has no login. Keep `127.0.0.1` in the list: `deploy.sh` checks Nadi through it and refuses a file without it. |
| `port` | number, 1 to 65535 | `10800` | The TCP port, the same on every address. |
| `hosts` | list of names | `[]` | Extra names a browser may use to reach Nadi, such as `"homelab.example.ts.net"`. `127.0.0.1`, `localhost` and every address in `bind` are always allowed. A request under any other name gets `403`. |

```toml
[server]
name = "homelab"
bind = ["127.0.0.1", "100.64.0.10"]
port = 10800
hosts = ["homelab", "homelab.example.ts.net"]
```

An address in `bind` that does not exist yet (a VPN that comes up late at boot) does not stop Nadi. It listens on the others and tries the missing one again every 5 seconds.

## `[[services]]`

One block for each service to watch. A watched service that is down raises the verdict to "Needs a look".

| Key | Type | Needed | What it does |
|---|---|---|---|
| `key` | text | yes | A short name, unique in the list. Letters, digits, `.`, `_` and `-`. |
| `label` | text | yes | The name shown on the page. |
| `what` | text | no | One line under the label saying what the service is for. |
| `scope` | `"user"`, `"system"` or `"probe"` | yes | `"user"`: a systemd user unit of the user Nadi runs as. `"system"`: a system unit. `"probe"`: an http health address, for things systemd cannot tell you about. |
| `unit` | text | for `user` and `system` | The unit name, such as `"tailscaled.service"`. |
| `url` | text | for `probe` | The address to ask. It must start with `http://`. It counts as healthy when it answers `200`. |
| `expect` | table | no, `probe` only | Values the answer must contain. The answer is read as JSON and each key here must have exactly this value. |

```toml
[[services]]
key = "tailscaled"
label = "Tailscale"
what = "The private network between your devices"
scope = "system"
unit = "tailscaled.service"

[[services]]
key = "notes"
label = "Notes app"
what = "A web app running in a container"
scope = "probe"
url = "http://127.0.0.1:8080/health"
expect = { status = "ok" }
```

Default: no services.

## `[[doors]]`

One block for each way into the server. A closed door raises the verdict to "In distress", because a door you cannot use may be the one you needed to fix things.

| Key | Type | Needed | What it does |
|---|---|---|---|
| `key` | text | yes | A short name, unique in the list. |
| `label` | text | yes | The name shown on the page. |
| `what` | text | no | One line under the label. |
| `check` | `"port"`, `"tailscale"` or `"lan"` | yes | `"port"`: something is listening on a TCP port. `"tailscale"`: Tailscale reports that it is connected. `"lan"`: the server has a local address and its router answers a ping. |
| `port` | number | for `port` | The TCP port to look for. |

```toml
[[doors]]
key = "ssh"
label = "SSH"
what = "Terminal login"
check = "port"
port = 22

[[doors]]
key = "tailscale"
label = "Tailscale"
what = "Reach the server from anywhere"
check = "tailscale"

[[doors]]
key = "lan"
label = "Home network"
what = "Reach it at home"
check = "lan"
```

A `port` door reads the kernel's list of listening ports. It does not make a test connection, and it cannot see firewall rules: "open" means something is listening, not that the firewall lets it through.

Default: one door, SSH on port 22.

## `[[jobs]]`

One block for each scheduled job, meaning a systemd timer and the service it starts. The page shows when it last ran, whether that run worked, and when it runs next. A failed last run raises the verdict to "A little restless".

| Key | Type | Needed | What it does |
|---|---|---|---|
| `key` | text | yes | A short name, unique in the list. |
| `label` | text | yes | The name shown on the page. |
| `what` | text | no | One line under the label. |
| `unit` | text | yes | The name the timer and its service share, without an ending: `"backup"` for `backup.timer` and `backup.service`. |
| `scope` | `"user"` or `"system"` | yes | Whether it is a user timer or a system timer. |
| `max_age_h` | number of hours | no | Complain when the last run is older than this. Use it for a job that must not be skipped, such as a backup. |

```toml
[[jobs]]
key = "backup"
label = "Nightly backup"
what = "Copies your data to the second disk"
unit = "backup"
scope = "system"
max_age_h = 36
```

Default: no jobs.

## `[folders]`

The storage view lists the biggest folders under one base folder. Nadi measures them with `du` at the lowest CPU and disk priority, and only now and then.

| Key | Type | Default | What it does |
|---|---|---|---|
| `base` | text | `"~"` | The folder to look into. `~` is the home of the user Nadi runs as. |
| `top` | number, 1 to 100 | `10` | How many folders to show. |
| `every_s` | seconds | `3600` | How often to measure. Never more often than every 300 seconds. |
| `first_after_s` | seconds | `60` | How long after start to measure for the first time. |
| `timeout_s` | seconds | `180` | Give up on a measurement after this long. |

Nadi can only measure folders its user may read.

## `[ping]`

| Key | Type | Default | What it does |
|---|---|---|---|
| `internet` | IP address, in quotes | `"1.1.1.1"` | The address to ping to see whether the internet answers. It must be an address and not a name, because a name could not be looked up while the internet is down. |

The router is also pinged. Nadi finds its address by itself.

## `[deploy]`

Only `deploy.sh` reads this table. The service ignores it.

| Key | Type | Needed | What it does |
|---|---|---|---|
| `ssh_host` | text | yes | What you type after `ssh` to reach the server: an alias from `~/.ssh/config`, or `user@host`. |
| `check` | IP address | no | An address your own computer can reach. After a deploy, Nadi must give a healthy answer there. It must be one of the `bind` addresses. Without it, Nadi is not tested from your computer. |
| `name` | text | no | A name for the same address, such as `"homelab.example.ts.net"`. It is only printed as the address to open. It must also be listed in `[server] hosts`, or Nadi would refuse a browser that asks for it. |
| `closed` | list of IP addresses | no | Addresses of the server where Nadi must **not** answer, such as its home network address. The deploy tries each one on purpose. An answer there means Nadi is open to more people than you meant, so the deploy stops and disables the service. None of them may be in `bind`. Without the list, this check is skipped. |

```toml
[deploy]
ssh_host = "homelab"
check = "100.64.0.10"
name = "homelab.example.ts.net"
closed = ["192.168.1.20"]
```

For one run, the environment variable `NADI_SSH_HOST` replaces `ssh_host`.

## Environment variables

The service also reads a few environment variables. `nadi.service` sets `NADI_CONFIG`, `NADI_WEB` and `NADI_DATA`. You rarely need the others; the settings file is the normal way.

| Variable | What it does |
|---|---|
| `NADI_CONFIG` | Path of the settings file. |
| `NADI_BIND`, `NADI_PORT`, `NADI_HOSTS` | Replace `bind`, `port` and `hosts` from the file. Lists are separated by commas. |
| `NADI_WEB` | The folder with the page. Default: `web/` next to `backend/`. |
| `NADI_DATA` | The folder for the history. Default: `~/nadi/data`. It is the only folder Nadi writes to. |
| `NADI_ROOT` | A prefix for every `/proc` and `/sys` read. The tests use it to point Nadi at fixture files. |

## Not settings yet

The thresholds behind the verdict (how hot is too hot, how full is too full) are the same for every machine. They are constants at the top of `backend/nadi/rules.py`, listed in [API.md](../API.md).
