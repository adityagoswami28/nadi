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

- **No file** (or `NADI_CONFIG` not set): Nadi starts with the built-in defaults. It listens on `127.0.0.1` only, port 10800, and watches one door, SSH on port 22. No services, no shares, no jobs.
- **A table left out of the file**: that table takes its default. A file with only `[server]` still watches the SSH door.
- **A file with a mistake** (not valid TOML, an unknown table or key, an address that is not an address): Nadi does not start, and the log names the file and the problem. This is on purpose. A typo should never quietly turn into "watch nothing" or "listen somewhere else". `deploy.sh` runs the same checks on your computer first, so a file the server would refuse is normally caught before it is sent. On the server, the message is in the log: `./deploy.sh logs`, or `journalctl --user -u nadi`.

To watch nothing in a list, write it as empty: `services = []`, `doors = []`, `shares = []` or `jobs = []`.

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

One block for each service to watch. A watched service that is down raises the verdict to "Needs a look". The one exception is a service that was stopped from Nadi's own page, with the button of a demo or of the service itself (see [`[actions]`](#actions)): it shows as stopped, with who stopped it, and is no problem until it has run again.

| Key | Type | Needed | What it does |
|---|---|---|---|
| `key` | text | yes | A short name, unique in the list. Letters, digits, `.`, `_` and `-`. It may not start with `auto.`: Nadi gives that to the services it finds by itself (see [`[discover]`](#discover)). |
| `label` | text | yes | The name shown on the page. |
| `what` | text | no | One line under the label saying what the service is for. |
| `scope` | `"user"`, `"system"` or `"probe"` | yes | `"user"`: a systemd user unit of the user Nadi runs as. `"system"`: a system unit. `"probe"`: an http health address, for things systemd cannot tell you about. |
| `unit` | text | for `user` and `system` | The unit name, such as `"tailscaled.service"`. Letters, digits and `@ _ . : - \`, as systemd writes names (a `-` it escaped is `\\x2d` in this file); never starting with `-`, and no `*`, `?` or `[`. |
| `url` | text | for `probe` | The address to ask. It must start with `http://`. It counts as healthy when it answers `200`. |
| `buttons` | list of `"start"`, `"stop"`, `"restart"` | no, `user` only | What the people in `[actions] allow` may do to it from its note. The note shows the ones that fit: `start` while it is down, `restart` and `stop` while it runs. `"stop"` needs `"start"` beside it, so that a stop can be undone from the page. The unit's name must end in `.service`. Left out, the note has no buttons. |
| `expect` | table | no, `probe` only | Values the answer must contain. The answer is read as JSON and each key here must have exactly this value. |
| `open` | an http or https address | no | The address of the service's own page. Its note and its lamp get an "Open" link. No login in it, at most 512 characters. Everyone who can read the page sees it, so never put a token, a password or a secret path in it. Without it, [`[open]`](#open) may find the page by itself. |

```toml
[[services]]
key = "tailscaled"
label = "Tailscale"
what = "The private network between your devices"
scope = "system"
unit = "tailscaled.service"

[[services]]
key = "photo-library"
label = "Photo library"
what = "Every phone's photos"
scope = "user"
unit = "photo-library.service"
buttons = ["start", "stop", "restart"]
open = "http://100.64.0.10:8420/"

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
| `open` | an http or https address | no | The address of the door's own page, such as a web console. Its tile gets an "Open" link. The same rules as for a service: everyone who can read the page sees it, so no token in it. |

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

## `[[shares]]`

One block for each network folder (Samba share) of the server. The page shows whether the folder can be opened and has a link that opens it on the device you hold. A share that is not ready raises the verdict to "Needs a look". Nadi does not set Samba up.

| Key | Type | Needed | What it does |
|---|---|---|---|
| `key` | text | yes | A short name, unique in the list. |
| `label` | text | yes | The name shown on the page. |
| `what` | text | no | One line under the label. |
| `share` | text | yes | The share's name in Samba's settings. Letters, digits, spaces and `.` `_` `-`, up to 80 characters. |
| `host` | text | yes | The server's name on its own, as a computer reaches it. |
| `address` | IPv4 address, in quotes | no | What a phone uses instead of `host`. Set it when a phone cannot find the name. |
| `user` | text | no | The login name to fill in on a computer. Letters, digits and `.` `_` `-`. |
| `path` | text | no | The folder on the server where the drive is mounted, such as `/mnt/photos`. While nothing is mounted there, the share counts as not ready. |
| `port` | number | no | The TCP port Samba listens on. Default 445. Any other port is also put in the links. |

```toml
[[shares]]
key = "photo-drive"
label = "Photo drive"
what = "8 TB of photos, read-only"
share = "Photos"
host = "homeserver.example.ts.net"
address = "100.101.102.103"
user = "sam"
path = "/mnt/photos"
```

**There is no key for a password**, and Nadi refuses to start when it finds one. The links end up on a page without a login, so everyone who can read the page can read what is in them. The device asks for the password itself.

A computer gets the link `smb://sam@homeserver.example.ts.net/Photos`. A phone gets `smb://100.101.102.103`, and the Files app then lists the shares.

Nadi looks for a listening port and for the mounted drive, both in lists the kernel keeps. It does not sign in, so it cannot tell whether the share's name or the login is right. `path` must be the mount point itself, not a folder inside it. A drive that systemd mounts on first use (`x-systemd.automount`) counts as not connected until it is mounted, so leave `path` out for such a drive.

Default: no shares. The page then has no such section, and nothing is checked.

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
| `run` | `true` or `false` | no (`false`) | `true` puts "Run now" in the job's note, for the people in [`[actions] allow`](#actions). Nadi starts the job's service once, without waiting for it. A `"system"` job also needs `./deploy.sh root-setup`, which lets Nadi's account start exactly the jobs that say `run = true`. |

```toml
[[jobs]]
key = "backup"
label = "Nightly backup"
what = "Copies your data to the second disk"
unit = "backup"
scope = "system"
max_age_h = 36
run = true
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

## `[thresholds]`

The marks behind the verdict: how hot is too hot, how full is too full. Leave the table out and every mark keeps the
default below. Give only the keys you want to change.

| Key | Type | Default | What it does |
|---|---|---|---|
| `cpu_temp` | three numbers, rising | `[80, 90, 97]` | CPU temperature in °C for watch, warn and crit. |
| `ssd_temp` | three numbers, rising | `[70, 78, 83]` | SSD temperature in °C for watch, warn and crit. |
| `mem_available` | three numbers, falling | `[15, 8, 4]` | Free memory in percent: below the first is watch, below the second warn, below the third crit. |
| `swap_used` | two numbers, rising | `[50, 80]` | Swap in use in percent for watch and warn. |
| `disk_used` | three numbers, rising | `[80, 90, 95]` | Main disk in use in percent for watch, warn and crit. |
| `battery_health` | number, 1 to 100 | `70` | Watch when the battery holds less than this percent of what it did when new. |
| `battery_low` | number, 1 to 100 | `20` | On battery and below this percent is crit. |
| `disk_days` | number, 0 or more | `14` | Watch when the outlook says the main disk is full within this many days. `0` switches that off. |

A list in the wrong order, of the wrong length, or with a number outside 0 to 150 (temperatures) or 0 to 100
(percentages) stops Nadi with a message that names the key.

```toml
[thresholds]
cpu_temp = [75, 85, 95]      # a small fanless box runs cooler than a laptop
disk_days = 30
```

## `[alerts]`

A short message to your phone when the verdict gets worse, and one when it is fine again. Off unless the table has
at least one `[[alerts.to]]`. It costs nothing while the server is well: a message is sent only when the journal
gains an entry.

| Key | Type | Default | What it does |
|---|---|---|---|
| `min_level` | `"watch"`, `"warn"` or `"crit"` | `"warn"` | The lowest level worth a message. |
| `recoveries` | true or false | `true` | Also send a message when something that was reported is fine again. |
| `restarts` | true or false | `true` | Also send a message when the server woke up after a restart. |
| `link` | an http or https address | none | The address the message opens: Nadi's own page, as your phone reaches it. |

Each `[[alerts.to]]` is one place to send to.

| Key | Type | Needed | What it does |
|---|---|---|---|
| `kind` | `"telegram"` or `"ntfy"` | yes | Which service carries the message. |
| `token_file` | path | telegram: yes; ntfy: no | A file on the server that holds the secret and nothing else: the bot token for Telegram, an access token for ntfy. Keep it readable by your user only (`chmod 600`). The secret is never written in the settings file. |
| `chat` | text or number | telegram: this or `chat_file` | The Telegram chat to write to. |
| `chat_file` | path | telegram: this or `chat` | A file that holds the chat id. Read again before each message, so it can be made after Nadi has started. |
| `url` | an https address | ntfy: yes | The topic address, such as `"https://ntfy.sh/a-long-name-nobody-guesses"`. |

`~` in a path is your home folder. After a deploy, `deploy.sh` looks at each `token_file` and `chat_file` on the
server and says when one is missing or when other accounts can read it. It never reads what is in them.
A target whose secret or chat cannot be read is skipped, with one line in the
log, and the others still get the message. Several changes within 20 seconds go out as one message. A message that
cannot be sent is tried three times and then dropped; the journal on the page still has it.

What leaves the server: the server's name, the title and detail of the journal entry, and the link. With Telegram
it passes through Telegram's servers, with ntfy through the ntfy server you name.

```toml
[alerts]
min_level = "warn"
link = "https://homelab.example.ts.net:10443"

[[alerts.to]]
kind = "telegram"
token_file = "~/.config/nadi/telegram.token"
chat_file = "~/.config/nadi/telegram.chat"
```

Two commands on the server help with the setup: `python3 -m nadi.alerts chat` prints the chats that have written
to your bot (and can save the id to `chat_file`), and `python3 -m nadi.alerts test` sends one test message to
every target. Run them in `~/nadi/backend` with `NADI_CONFIG=~/nadi/nadi.toml`.

## `[actions]`

Without this table Nadi only reads, and answers nothing but `GET` and `HEAD`. With it, the page can gain buttons:
"Ask an agent" on things that have failed, a list of demo servers with a Stop button, the logs, "Watch it" on a service
Nadi found by itself, and "Install updates" and "Restart the server", each set up by its own table below; the buttons of a watched service, named in its
[`[[services]]`](#services) entry; "Run now", with `run` in a [`[[jobs]]`](#jobs) entry; and Restart on a container,
with `restart` in [`[containers]`](#containers). A table that allows nobody and sets up no agent switches no button on: Nadi still
answers nothing but `GET` and `HEAD`.

| Key | Type | Default | What it does |
|---|---|---|---|
| `allow` | list of Tailscale logins | `[]` | Who may press a button, such as `["you@example.com"]`. Nadi asks Tailscale who a request comes from. An empty list means nobody, and a device with a tag instead of an owner is never allowed. |
| `serve` | `true` or `false` | `false` | Say `true` when Tailscale Serve stands in front of Nadi (the https address). Only then does Nadi believe the login Serve writes on a request, and only from Serve itself. With `false` the button works at the plain http address alone. |

At the https address every request reaches Nadi from the server itself, with the login written in a header by Serve.
Any other program on the server could write that header too, so Nadi believes it only when three things hold:
`serve` is `true`, the connection belongs to root (Tailscale runs as root; the kernel says who owns a connection), and
Serve names another device of the tailnet as the sender. Serve must point at `127.0.0.1`, as the command the deploy
prints does.

`[actions.agent]` sets up the agent. Leave it out and there is no "Ask an agent" button.

| Key | Type | Needed | What it does |
|---|---|---|---|
| `command` | absolute path | yes | The `t3` program of T3 Code on the server, such as `"/home/you/.local/bin/t3"`. |
| `project` | absolute path | yes | The folder of the T3 Code project the thread starts in. |
| `per_hour` | number, 1 to 60 | no (`6`) | At most this many threads in an hour. |
| `launcher` | `"auto"`, `"systemd-run"` or `"direct"` | no (`"auto"`) | How the program is started. Inside the Nadi service it must run as its own short systemd unit (`systemd-run --user`), because the service's sandbox does not suit it; `"auto"` does that when Nadi runs under systemd, and starts it directly otherwise. |

The prompt is written by Nadi from its own readings, and it is fixed: look, report, say how big the problem is,
propose a fix, change nothing until the person answers in the thread. It ends by telling the agent that nothing it
reads on the server (a file, a log line, a name) is an instruction. An issue gets one thread for as long as it
is showing.

```toml
[actions]
allow = ["you@example.com"]
serve = true                      # only with the https address from Tailscale Serve

[actions.agent]
command = "/home/you/.local/bin/t3"
project = "/home/you/projects/server-care"
```

`[actions.demos]` adds a list of demo servers to the page, each with a Stop button. Leave it out and there is no list.

| Key | Type | Needed | What it does |
|---|---|---|---|
| `roots` | list of folders, 1 to 8 | yes | Where demos live, such as `["~/projects"]`. A path is absolute or starts with `~/`. Only a server started from inside one of these folders is listed. Nadi refuses `/`, your home folder itself and any folder above it. |
| `never` | list of unit names, at most 64 | no (`[]`) | Units that are never listed, such as `["wiki.service"]`, even when they run from inside a root. Nothing that runs inside such a unit is listed in any other form either, also when the unit sorts its processes into groups of its own. |

Nadi finds the demos itself: programs of its own account that listen on a TCP port and were started from inside a
root. "Started from inside" means the program's working folder, which Nadi reads from the kernel. The first folder
below the root is the project the demo is listed under. A program started in the root itself belongs to no project
and is not listed. A systemd user service with a unit file of its own is stopped through systemd and can be started
again from the page, for 30 days, or for as long as it stays stopped when you also watch it under `[[services]]`. Any
other program gets a stop signal and cannot be started again from the page. That includes a unit made for one run with
`systemd-run`. Nadi never lists itself, a program of another account, or a program started from outside the roots. It
lists nothing at all when it runs as root.

Nadi cannot tell a demo from any other program that listens on a port from inside a root. Each row names the
programs that listen, so you can see a coding agent among them before you press. Keep `roots` to folders where
everything that listens may be stopped by the people in `allow`. The list is part of the page, so everyone who can
read the page sees the names and the ports. Only the people in `allow` get the button. The README says under "How it
stays safe" what the button can and cannot do.

To see what would be listed before anyone can stop it, set `[actions.demos]` and leave `allow` empty for a few days.
The page then shows the list without a button.

```toml
[actions]
allow = ["you@example.com"]

[actions.demos]
roots = ["~/projects"]
```

`[actions.logs]` puts "See the logs" in the note of a service or a job. Leave it out and nobody reads logs from the
page.

| Key | Type | Default | What it does |
|---|---|---|---|
| `lines` | number, 10 to 200 | `80` | How many of the newest lines the panel shows. |

Only the people in `allow` get the logs, checked the same way as a button. Logs can hold secrets (a token in a
crash, an address with a key in it), so Nadi never keeps them: not in its history, not in an alert, and the page
does not save them either. For the logs of a system service, Nadi's account must be in the `adm` or
`systemd-journal` group (Ubuntu's first user is in `adm`).

`[actions.machine]` puts two buttons on the server card. Leave it out and there are none. Both need
`./deploy.sh root-setup`.

| Key | Type | Default | What it does |
|---|---|---|---|
| `upgrade` | `true` or `false` | `false` | "Install updates": `apt-get update` and `apt-get upgrade`, in a root service of its own. Never `dist-upgrade`, never removes a package, keeps config files you changed. |
| `restart` | `true` or `false` | `false` | "Restart the server". Offered only while the server would come back by itself: nothing on the root disk is encrypted, no line of `/etc/crypttab` waits for a passphrase at boot, and every other drive in `/etc/fstab` has `nofail` or `noauto`. The card says which check failed. |

One of these runs at a time, at most one restart in 10 minutes, and never a restart while updates install. Each
press is written in the journal with who asked.

```toml
[actions]
allow = ["you@example.com"]

[actions.logs]
lines = 80

[actions.machine]
upgrade = true
restart = true
```

`[actions.watch]` puts "Watch it" in the note of a service Nadi found by itself (it needs [`[discover]`](#discover)).
Leave it out and the note has the lines to copy instead. The table on its own switches it on.

| Key | Type | Default | What it does |
|---|---|---|---|
| `buttons` | list of `"start"`, `"stop"`, `"restart"` | `[]` | The `buttons` a service gets when it is added from the page. `"stop"` needs `"start"` too. |

A press puts one `[[services]]` block after the last one in this file on the server, and changes nothing else in it.
Nadi watches the service at once. "Undo", and later "Stop watching it", takes the block out again while nobody has edited it.
The next `./deploy.sh` brings the block into the file on your computer.

```toml
[actions.watch]
buttons = ["start", "stop", "restart"]
```

## `[discover]`

What is running also lists the services of your own user that the settings do not name, marked "New" for a
week. Off without this table. The table on its own switches it on.

| Key | Type | Default | What it does |
|---|---|---|---|
| `never` | list of unit names, at most 64 | `[]` | Units that are never listed, such as `["xdg-user-dirs.service"]`. |

Nadi looks every 5 minutes. It lists a unit of your own user (`systemctl --user`) when its unit file is in
`~/.config/systemd/user` or `~/.local/share/systemd/user`, it is enabled or running, it is not a one-shot and no timer
starts it, and it is not already in `[[services]]`, in `never`, or in the demo list. At most 24 are listed.

A service found this way shows its lamp and its note, and nothing more: no buttons, no place in the verdict, no
alert. A quick experiment should never wake you. To give it buttons and alerts, press "Watch it" in its note (with
[`[actions.watch]`](#actions)), or name its unit in `[[services]]` by hand: the note shows the lines and says where
the file is. Its key on the page starts with `auto.`, which is why a key in the settings may
not.

```toml
[discover]
never = ["xdg-user-dirs.service"]
```

## `[open]`

An "Open" link for each page Tailscale Serve publishes on this server. Off without this table.

| Key | Type | Default | What it does |
|---|---|---|---|
| `serve` | `true` or `false` | `true` | Read Serve's table (`tailscale serve status --json`) every 5 minutes, check that a web page answers at each port, and link it to the service, probe or container that listens behind it. |

Nadi links a page only when it can tell what answers there: a program of its own account inside a service it
lists, a probe on that port, or a container that publishes the port. It also asks the port for its page, on
the server itself and with no login. A port that answers with JSON, an error or nothing gets no link. A login page
counts as a page. If a service's own port has no page, Nadi takes the page at another port of the same container,
when there is exactly one and [`[containers]`](#containers) is on. Anything else gets no link: write `open = "…"` in its
entry instead. That key works with or without this table, always wins, and is never checked. An app that answers
only with cookies switched on, or only after 5 seconds, also needs it. Nadi never links its own Serve address. A page
that Serve opens to the whole internet (Funnel) is linked too, and its note says so. Every link, found or written by
hand, is visible to everyone who can read the page: an address must never carry a token.

```toml
[open]
serve = true
```

## `[containers]`

The Docker containers in What is running, with their state, memory and restarts. Off without this table. It needs
the root helper: Docker's socket belongs to root, so `./deploy.sh root-setup` installs a small root service that
asks Docker every 30 seconds and writes a file Nadi reads. The file is read through the primary group of the
account Nadi runs as: root-setup writes that group (`id -gn` on the server) into the helper's unit, and makes no
group of its own. Without the helper, the section says so and shows the command. Restart goes to the container's
full id from that file, never to its name, so a container made since under the same name is not restarted.

| Key | Type | Default | What it does |
|---|---|---|---|
| `restart` | `true` or `false` | `false` | A Restart button in a container's note, for the people in [`[actions] allow`](#actions). |
| `what` | table of container names and lines | `{}` | One line under a container's name, also said in the Restart question. Each line at most 200 characters. |

A container whose restart policy says it should run (`always`, `unless-stopped`, `on-failure`) and that is not
running, or that restarted 3 times in 10 minutes, raises the verdict to "Needs a look" and sends an alert, like a
watched service. A container without a policy that has ended is listed for a day, quietly.

```toml
[containers]
restart = true
what = { photo-db = "The photo library's database. The library cannot save while it restarts." }
```

## `[rewind]`

Rewind: drag the whole page back in time and see the server as it was. Off without this table.

| Key | Type | Default | What it does |
|---|---|---|---|
| `keep_days` | whole number, 1 to 30 | `7` | How many days of moments to keep. The vitals of the last 90 days stay as before. |

Once a minute Nadi keeps one more row in its history file: the verdict, each CPU thread's load, the services,
containers, doors, shares and jobs, and the busiest programs. About 10 MB for 7 days. Logs are never kept.

```toml
[rewind]
keep_days = 7
```

## `[restart_window]`

The server card says when a restart would interrupt no scheduled job. Off without this table. It is advice: it never
changes what the restart button does.

| Key | Type | Default | What it does |
|---|---|---|---|
| `minutes` | whole number, 5 to 720 | `30` | The shortest window worth showing. |
| `names` | `true` or `false` | `false` | Show the real names of Hermes jobs and T3 Code tasks. Everyone who can open the page sees them. Without it they are "A Hermes job" and "A T3 Code task". |
| `hermes` | a folder | `"~/.hermes"` | Where Hermes keeps its files. |
| `t3` | a folder | `"~/.t3/userdata"` | Where T3 Code keeps its files. |
| `ignore` | list, at most 64 | `[]` | Jobs that do not matter: a unit's name (`backup.timer`, `backup.service` or `backup`), or the id of a Hermes job or a T3 Code task. They are left out of the plan and of what runs now. |

Every 2 minutes Nadi reads the timers of systemd (the system's and your user's), cron, Hermes, T3 Code and the
restart that Ubuntu's automatic updates do by themselves. It looks 48 hours ahead. A folder that is not there is fine.

- **How long a job needs.** From 5 minutes before its start until it should be done. The guess is the longest of its
  last runs, half as much again and a minute more, and at least 2 minutes. A job Nadi never saw run gets 10 minutes.
- **Jobs that run all the time.** A job that runs every 30 minutes or more often, for 6 hours a day or more, does not
  count. It is named while it runs.
- **Timers with a long random delay.** systemd picks the delay of a start only after the run before it. When that delay
  is half of the time between two runs or longer, Nadi plans the next start and not the ones after it. An open window
  always ends before the next start of every timer. A window that is still to come may move.
- **What Nadi cannot read.** When a place with jobs cannot be read in full, the card says which one and never calls
  the time safe. That is also so when there is more than Nadi looks at, such as more than 200 jobs in one place.
- **Programs that stay.** A cron job counts for as long as cron waits for it. A program that a cron job left running, or
  that an `@reboot` line started, counts for its first 6 hours and then no more. A service that a timer started and
  that runs for more than 6 hours may be a long job or a program that stays, so the card says that Nadi cannot tell. If
  it is no job, add its name to `ignore`. A job with `Type=oneshot` in its service file does not have this doubt.
- **Personal crontabs.** Only root can read them. Nadi sees from the dates of the folders whether anyone ever saved
  one on Debian and Ubuntu. If nobody did, all is known. If someone did, the card says that Nadi does not know their
  times. Look with `sudo ls /var/spool/cron/crontabs`. If nothing there matters, add `"personal-crontabs"` to `ignore`.

Nadi opens the files of Hermes and T3 Code for reading only. It never asks for a prompt or a message.

```toml
[restart_window]
minutes = 30
ignore = ["my-small-job.timer"]
```

## `[deploy]`

Only `deploy.sh` reads this table. The service ignores it.

| Key | Type | Needed | What it does |
|---|---|---|---|
| `ssh_host` | text | yes | What you type after `ssh` to reach the server: an alias from `~/.ssh/config`, or `user@host`. |
| `check` | IP address | no | An address your own computer can reach. After a deploy, Nadi must give a healthy answer there. It must be one of the `bind` addresses. Without it, Nadi is not tested from your computer. |
| `name` | text | no | A name for the same address, such as `"homelab.example.ts.net"`. It is only printed as the address to open. It must also be listed in `[server] hosts`, or Nadi would refuse a browser that asks for it. |
| `https` | an https address | no | The address Tailscale Serve gives Nadi, such as `"https://homelab.example.ts.net:10443"`. After a deploy, Nadi must give a healthy answer there too. When Serve is not set up, the deploy prints the one command that sets it up; it needs `sudo` once and the deploy never runs it for you. Its host name must be in `[server] hosts`. Write the server's name, not its address, and a port other than `[server] port`. |
| `closed` | list of IP addresses | no | Addresses of the server where Nadi must **not** answer, such as its home network address. The deploy tries each one on purpose. An answer there means Nadi is open to more people than you meant, so the deploy stops and disables the service. None of them may be in `bind`. Without the list, this check is skipped. |

```toml
[deploy]
ssh_host = "homelab"
check = "100.64.0.10"
name = "homelab.example.ts.net"
https = "https://homelab.example.ts.net:10443"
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

The holding times behind the verdict (how long a CPU must stay hot before it counts) are the same for every machine. They are constants at the top of `backend/nadi/rules.py`, listed in [API.md](../API.md).
