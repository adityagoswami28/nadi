# Nadi

A read-only health page for a home Linux server. *Nadi* (नाड़ी) is Sanskrit for pulse.

[![A short silent clip of the Nadi page: a lotus that shows the CPU, a one-line verdict, six vitals and their history charts](docs/media/nadi-demo-preview.webp)](docs/media/nadi-demo.mp4)

The clip loops without sound. The full film is [`docs/media/nadi-demo.mp4`](docs/media/nadi-demo.mp4) (38 seconds, 1080p, also silent). Every reading in it is made up: it is the real page, fed with invented data.

## What you see

One page that answers "is my server all right?" at a glance, on a phone.

- **A lotus.** One petal for each CPU thread; a petal fills as its thread works. Three arcs around it show memory, storage and battery. The centre breathes faster when the CPU works harder and turns warmer as it heats up.
- **A verdict.** A few words for the whole machine ("At peace", "A little restless", "Needs a look", "In distress"), one plain sentence under them, and a list of what needs attention when something does.
- **Six vitals.** CPU, memory, storage, battery, temperature and network. Open one for its history (live, 1 hour, 24 hours, 7 days, 30 days) and notes that say in plain words what the numbers mean.
- **Services.** The systemd units and health addresses you asked it to watch.
- **Doors.** The ways into the server, such as SSH, and whether each one is open.
- **Jobs and updates.** Your scheduled jobs: when each last ran, whether it worked, when it runs next. Pending updates, and whether a restart is waiting.
- **A journal.** What happened and when: a start, a service that went down and came back, a switch to battery power.
- **Programs.** The busiest ones by CPU or memory. Names only, never command lines.

Light and dark themes follow the device, and there is a switch. The layout is made for a phone first and widens for a tablet or a desktop.

## Try it in a minute, with made-up data

You need Python 3 and a browser. No server, nothing to install.

```sh
git clone https://github.com/adityagoswami28/nadi.git
cd nadi
python3 dev/mock_server.py --port 10810 --scenario calm
```

Open <http://127.0.0.1:10810>. The server it shows does not exist. The readings are invented, but they move like real ones.

Other scenarios:

| Scenario | What it shows |
|---|---|
| `calm` | A quiet laptop used as a home server, everything well |
| `busy` | Working hard and warm |
| `hot` | The CPU has been hot for a few minutes |
| `on-battery` | The charger stopped giving power |
| `trouble` | A closed way in, a stopped service, a nearly full disk, a failed job |
| `sparse` | Many readings missing, as when sensors do not answer |
| `bare` | A machine unlike a laptop: no battery, no fans, a network cable, nothing set up to watch |

Start with another `--scenario`, or switch while it runs by opening <http://127.0.0.1:10810/dev/scenario?name=hot>.

## Put it on your server

### What you need

- **On the server:** Linux with systemd, Python 3.11 or newer (`python3 --version`), `curl` and `ss`. Nadi uses only Python's standard library, so there is nothing to `pip install`.
- **On your own computer:** `bash`, `ssh`, `rsync`, `curl` and Python 3.11 or newer.
- **ssh access** to the server as an ordinary user. The deploy never uses sudo.
- **Recommended:** an address for the server that only your own devices can reach, such as its Tailscale address. Nadi has no login, so where it listens is what protects it. See [How it stays safe](#how-it-stays-safe).

### Steps

1. Copy the example settings. Git ignores the name `nadi.toml` in this folder, so your real addresses do not end up in a commit.

   ```sh
   cp nadi.example.toml nadi.toml
   ```

2. Edit `nadi.toml`. The example file explains every key. A small one looks like this:

   ```toml
   [server]
   name = "Homelab"
   bind = ["127.0.0.1", "100.64.0.10"]   # exact addresses only
   port = 10800
   hosts = ["homelab.example.ts.net"]    # names you will type in the browser

   [[services]]
   key = "tailscaled"
   label = "Tailscale"
   what = "The private network between your devices"
   scope = "system"
   unit = "tailscaled.service"

   [deploy]
   ssh_host = "homelab"                  # what you type after "ssh"
   check = "100.64.0.10"                 # must answer from your computer
   name = "homelab.example.ts.net"
   closed = ["192.168.1.20"]             # must NOT answer
   ```

3. Deploy from your own computer, not from the server:

   ```sh
   ./deploy.sh
   ```

   It reads `nadi.toml` beside the script. For a settings file kept somewhere else, use `./deploy.sh --config path/to/nadi.toml`.

   The script checks your settings file, runs the tests, copies Nadi and the settings to `~/nadi` on the server over ssh, installs a systemd user service, starts it, and checks the result.

4. Open the address the script prints, for example `http://100.64.0.10:10800`, from a device on your private network.

### What the deploy checks, and why one check must fail

After every deploy the script tests four things:

1. Nadi gives a healthy answer on the server itself, at `127.0.0.1`.
2. It gives a healthy answer from your computer at the `check` address.
3. It does **not** answer at any `closed` address. This is the check that is meant to fail to connect. Put the server's ordinary home network address here. Getting no answer is the proof that Nadi is not open to every phone, television and guest on that network.
4. On the server, the port is bound only to the addresses in `bind`.

If Nadi can be reached where it should not be, the script stops and disables the service and tells you. `check` and `closed` can be left out; the script then says which check it skipped.

### Everyday commands

```sh
./deploy.sh status   # running? how much it uses, who can reach it
./deploy.sh logs     # its last 80 log lines
./deploy.sh undo     # take it off the server; its history is kept
```

On the server: `systemctl --user status nadi` and `journalctl --user -u nadi`.

A user service starts at boot only when "lingering" is on for your user. The deploy tells you when it is off. Turning it on is a single command on the server, and the only step that may ask for admin rights: `sudo loginctl enable-linger "$USER"`.

## Settings

All settings live in one TOML file. The service reads the file named in `NADI_CONFIG`, which the unit sets to `~/nadi/nadi.toml`. With no file, Nadi runs on its defaults: `127.0.0.1` only, port 10800, an SSH door, no services and no jobs. A file with a mistake in it stops Nadi with a message that names the problem. It never guesses.

| Table | What it holds |
|---|---|
| `[server]` | `name` shown on the page, `bind` (the exact addresses to listen on), `port`, `hosts` (extra names the browser may use) |
| `[[services]]` | One block for each service to watch: a systemd unit (user or system), or an http health address |
| `[[doors]]` | One block for each way into the server: a listening TCP port, Tailscale, or the home network |
| `[[jobs]]` | One block for each systemd timer to watch, with an optional "complain if older than" |
| `[folders]` | Where to look for the biggest folders, and how often |
| `[ping]` | The address to ping to see whether the internet answers |
| `[deploy]` | Read only by `deploy.sh`: `ssh_host`, `check`, `name`, `closed` |

Every key, with its default, is in [docs/settings.md](docs/settings.md). [`nadi.example.toml`](nadi.example.toml) is a commented file to copy.

## How it stays safe

Nadi has no login. That is acceptable only because of where it listens, so it helps to know what it does and what it does not do.

What it does:

- **It listens only on the exact addresses you list.** A program can be reached only on the addresses it binds. Nadi refuses to start on `0.0.0.0` or `::`, which mean "every network". If you list `127.0.0.1` and the server's Tailscale address, only the server itself and the devices in your tailnet can open the page.
- **It is read-only.** It answers `GET` and `HEAD`. Every other method gets `405`. No request changes anything on the server, and no value from a request reaches a shell command or a file path outside the web folder.
- **It checks the `Host` header.** A request is answered only when it names an address Nadi listens on, `localhost`, or a name from `hosts`. Anything else gets `403`. This stops a hostile web page from reaching Nadi through your browser by pointing a domain name of its own at your server's address (DNS rebinding).
- **The page loads nothing from other sites.** Fonts, icons and scripts are served by Nadi, and a content security policy forbids anything else.
- **It shows program names, never command lines**, because command lines can hold passwords and tokens.
- **It runs as an ordinary user, not root**, as a systemd user service. The unit caps its memory (256 MB), its CPU (half of one thread) and its number of processes, and blocks new privileges and unusual system calls.

What it does not protect against:

- **Anyone who can reach a listed address can read everything on the page**: the host name, the names of programs, users and services, network names and addresses, and the devices in your tailnet. There are no accounts and no partial views. Do not list an address that people you do not trust can reach, and do not put Nadi behind a public reverse proxy or a forwarded router port.
- **It speaks plain http.** On Tailscale or another VPN the tunnel does the encrypting. On an ordinary home network address, others on that network could read the traffic.
- **Other users and programs on the server** can read it at `127.0.0.1`.
- **It runs as your user**, so a bug in Nadi could read what your user can read. A user service cannot use the stronger systemd sandbox options, such as a private view of the file system. `nadi.service` lists which ones were tried and why they are left out.
- **It does not inspect your firewall.** An open door means something is listening on that port, not that the firewall lets it through.

If you have no private network, bind to `127.0.0.1` only and look at the page through an ssh tunnel: `ssh -L 10800:127.0.0.1:10800 homelab`, then open <http://127.0.0.1:10800>.

## How it works

```
 /proc and /sys ......... every 2 s .....> sampler ......+
                                                         |
 systemctl, ping, tailscale, iw, du,                     |
 apt-check ........ every 30 s to 1 h ...> slow checks ..+
                                                         v
                                        snapshot --> rules --> verdict, journal
                                                         |
              +------------------------------+-----------+-------------+
              v                              v                         v
       SQLite history                  /api/stream               /api/now
       one row a minute,               live updates              /api/history
       kept 90 days                    every 2 s                 /api/health
                                             |
                                             v
                            the page: static HTML, CSS and ES modules
```

- **Backend** (`backend/nadi/`): Python standard library only. `collect.py` reads `/proc` and `/sys` every 2 seconds. `slow.py` runs the checks that need another program, each on its own slower timer. `rules.py` turns the readings into the verdict. `events.py` writes the journal. `store.py` keeps the last hour in memory and one row a minute in SQLite for 90 days. `server.py` serves the API, the live stream (server-sent events) and the page.
- **Page** (`web/`): plain HTML, CSS and ES modules. No framework and no build step. The fonts are in the repo.
- **Cost**: on the author's server it uses about 30 MB of memory and under 1 % of one CPU thread.

[API.md](API.md) is the contract between the backend and the page: every endpoint, every field, what a machine without a battery or a fan looks like, and the thresholds behind the verdict.

## Development

```sh
cd backend && python3 -m unittest discover -s tests
```

The tests need nothing but Python 3.11 or newer. Fixture files stand in for `/proc` and `/sys`, so they do not need a Linux machine.

- **Mock server**: `python3 dev/mock_server.py --port 10810 --scenario calm` serves the real page with made-up readings. With `--proxy http://100.64.0.10:10800` it serves your working copy of the page against the readings of a running Nadi instead.
- **Screenshots**: `dev/shots.mjs` photographs every view on a phone, a tablet and a desktop, in light and dark, for every mock scenario, and fails when the page logs an error. It needs Node and `playwright-core`, installed outside the repo; the top of the file says how.
- **The films**: the clip at the top of this page is recorded frame by frame from the real page, with made-up data. Its script is in `dev/demo/`; the recorder it shares with a vertical trailer is in `dev/trailer/`. [dev/trailer/README.md](dev/trailer/README.md) explains both.

To change what the backend sends, change [API.md](API.md) first, then the code.

## Known limits

- **One machine so far.** Nadi was built for, and has only ever run on, one machine: a laptop used as a home server, running Ubuntu Server 26.04. Other hardware and other distributions are untested on real machines. A part the machine does not have (a battery, fans, Wi-Fi, Tailscale) is meant to show as absent instead of breaking the page, but that has only been exercised with test fixtures and the mock server's `bare` and `sparse` scenarios.
- **The verdict's thresholds are the same for every machine.** They are constants at the top of `backend/nadi/rules.py`, listed in [API.md](API.md), and not settings yet.
- **Pending updates are read the Ubuntu way**, with the `apt-check` tool. Debian has it in the package `update-notifier-common`. On other systems that part of the page stays empty.
- **Python 3.11 or newer.** Ubuntu 22.04 ships Python 3.10 and will not run Nadi as it is.
- **CPU temperature** is read from the `coretemp`, `k10temp` or `zenpower` sensors, which means Intel and AMD. A machine without one of them shows no CPU temperature: a virtual machine, or an ARM board such as a Raspberry Pi.
- **`ping` must work for an ordinary user.** Where it does not, the page reports the internet as unreachable.
- **The page keeps its laptop shape.** With no battery, the battery tile stays and says "No battery found", and the drawing of the machine is a laptop on every machine.
- **Drive temperature** is read for the first NVMe drive only.
- **Doors do not know about the firewall.** Reading firewall rules needs root, and Nadi does not run as root.
- **Containers are not listed**, for the same reason. A service with an http health address can be watched through that instead.
- **No https of its own.** It is meant to sit inside a private network that already encrypts.
- **Browsers.** The screenshot tool checks the page in WebKit and Chromium at three screen sizes. That is not the same as testing on many real phones.

## Credits

- **Fraunces** and **Figtree**, the two typefaces, are used under the SIL Open Font License 1.1. Their license texts are in [`web/fonts/`](web/fonts/).
- The small random number generator in `web/js/lotus.js` is **mulberry32** by Tommy Ettinger, which is in the public domain.
- The sun and moon theme switch uses the masking technique described in web.dev's "Building a theme switch component".

Everything else on the page, the icons and drawings included, was made for Nadi.

## License

[MIT](LICENSE).

The MIT license covers Nadi's own code. The bundled fonts keep their own license, the SIL Open Font License 1.1: see `web/fonts/Fraunces-OFL.txt` and `web/fonts/Figtree-OFL.txt`.
