# Nadi

A health page for a home Linux server. It reads, and it can show the server as it was at any minute of the last days. If you switch them on, it also has buttons. They ask a coding agent to look into something that failed, stop a demo server you left running, start, stop or restart a service you named, run a scheduled job now, install updates, restart a Docker container and restart the server. The people you allow can also read a service's logs. *Nadi* (नाड़ी) is Sanskrit for pulse.

https://github.com/user-attachments/assets/e6855996-13f8-4288-a423-cc561c4f377d

A 48-second look at Nadi on a laptop and a phone, with music. The desk is a 3D scene. Both screens show the real page, fed with invented data. The same film as a file: [`docs/media/nadi-film.mp4`](docs/media/nadi-film.mp4). It was filmed with version 1.3. The buttons of a watched service and everything version 1.5 added are not in it.

## What you see

One page that answers "is my server all right?" at a glance, on a phone.

- **A lotus.** One petal for each CPU thread; a petal fills as its thread works. Three arcs around it show memory, storage and battery. The centre breathes faster when the CPU works harder and turns warmer as it heats up.
- **A verdict.** A few words for the whole machine ("At peace", "A little restless", "Needs a look", "In distress"), one plain sentence under them, and a list of what needs attention when something does.
- **A note.** Hover over or tap anything that has failed. A small card says how serious it is, what failed and since when. When Nadi can tell, it also says what happens next: something is already mending it, or it stays this way until someone acts.
- **Six vitals.** CPU, memory, storage, battery, temperature and network. Open one for its history (live, 1 hour, 24 hours, 7 days, 30 days) and notes that say in plain words what the numbers mean.
- **An outlook.** The day the main disk will be full if it keeps growing as it has, and how much of its capacity the battery loses in a year. Nadi works both out from its own history.
- **A record.** The last 30 days, one mark for each day, with the share of the time the server was up. Gaps of 3 minutes or more are listed with their times. The record tells a server that was off from a server that was up while Nadi was not watching.
- **Services.** The systemd units and health addresses you asked it to watch. With `[discover]`, also the services of your own account that the settings do not name, marked "New" for a week. Nadi raises no alarm about those until you want it to: with `[actions.watch]`, one press on "Watch it" adds one to the settings.
- **Open links.** A service or a door whose own page you can open gets an Open link. The address comes from the settings or from what Tailscale Serve already publishes on the server. Nadi never guesses one.
- **Containers.** The Docker containers, with their state, memory and restarts, and a Restart button if you want one. A container that should run and does not, or that restarted 3 times in 10 minutes, is a problem in the verdict.
- **Logs.** "See the logs" in the note of a service or a job opens its newest lines, for the people you allow. Logs can hold secrets, so nobody else gets them, and Nadi never keeps them.
- **Doors.** The ways into the server, such as SSH, and whether each one is open.
- **Shares.** The network folders (Samba shares) you named, whether each one can be opened, and a link that opens it on the device you hold. Only there when the settings file lists some.
- **Jobs and updates.** Your scheduled jobs: when each last ran, whether it worked, when it runs next. A job you mark can be started now. Pending updates, and whether a restart is waiting. The server card can install the updates and restart the server, and it offers the restart only while the server would come back by itself. With `[restart_window]` it also says when a restart would interrupt no planned job.
- **Rewind.** The clock button in the top bar opens a time bar at the bottom of the screen. Drag its handle, or step back and forward by 1 or 15 minutes, over the last hour, day or week. The whole page then shows the server as it was at that minute. The lotus, the verdict, the services, the jobs, the containers and the busiest programs all show the past. A "past" mark replaces "live". No button acts in the past. "See the logs" stays, and shows the lines up to that minute. Escape or "Back to now" returns to the present.
- **A journal.** What happened and when: a start, a service that went down and came back, a switch to battery power.
- **Programs.** The busiest ones by CPU or memory. Names only, never command lines. A program that belongs to a watched service shows that service under its name, so two programs called `python3` can be told apart.

Light and dark themes follow the device, and there is a switch. The page is four rooms at every width: Pulse, Running, Journal and Doors. On a phone they stand side by side. Swipe between them, or tap a tab at the bottom. On a tablet or a desktop the tabs stand at the top of the room. On a desktop the lotus and the verdict stay in a column on the left while the room on the right scrolls. A tab shows the level's icon when its room holds a problem.

Opened at its https address, the page keeps a copy of itself and of the last reading on the device. It then opens without the network, shows that last reading at once, and says plainly when the server cannot be reached.

The same reading is also there as one or two spoken sentences at `/api/brief`. [docs/siri.md](docs/siri.md) shows how to have Siri say them.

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
- **For the four optional parts:** Tailscale for the https address and for the two buttons, T3 Code on the server for the agent button, and a Telegram bot or an ntfy topic for alerts. See [Off until you switch it on](#off-until-you-switch-it-on).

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

   The script checks your settings file, runs the tests, brings in what was changed in the settings on the server, copies Nadi and the settings to `~/nadi` on the server over ssh, installs a systemd user service, starts it, and checks the result.

4. Open the address the script prints, for example `http://100.64.0.10:10800`, from a device on your private network.

### What the deploy checks, and why one check must fail

After every deploy the script tests five things:

1. Nadi gives a healthy answer on the server itself, at `127.0.0.1`.
2. It gives a healthy answer from your computer at the `check` address.
3. It gives a healthy answer from your computer at the `https` address, if you set one. When it does not, the script reads `tailscale serve status` on the server and says which case it is. If Tailscale Serve is not set up, it prints the one command that sets it up. The check fails if Tailscale Funnel has opened Nadi to the internet, if a raw Tailscale forwarder ends at Nadi's port, or if another app is served beside Nadi on the same name and port. With the agent button set up, the script also says whether Nadi knows your computer at the https address.
4. It does **not** answer at any `closed` address. This is the check that is meant to fail to connect. Put the server's ordinary home network address here. Getting no answer is the proof that Nadi is not open to every phone, television and guest on that network.
5. On the server, the port is bound only to the addresses in `bind`.

If check 4 or 5 finds Nadi where it should not be, the script stops and disables the service and tells you. `check`, `https` and `closed` can be left out; the script then says which check it skipped.

If the settings file names a `token_file` or a `chat_file` for alerts, the script also looks at those files on the server. It says when one is missing or when other accounts can read it. It reads their permissions and never what is in them. These are remarks and do not fail the deploy.

### When the settings change on the server

The settings file is in two places: yours, and the copy on the server. "Watch it" on the page changes the copy on the server, and so can you, in an editor. A deploy sends your file, so it looks at the server's first. Each deploy leaves a copy of what it sent, `~/nadi/nadi.toml.deployed`, and compares with that.

- **A service that was added, changed or taken out on the server** is brought into your file, with its comments, and the result is sent. The script says what it brought. If you keep the file in git, commit it.
- **Any other change on the server stops the deploy.** The script shows it, and nothing is sent. `./deploy.sh pull` takes it into your file. Who may press buttons and where Nadi listens are your decisions, so they never come in by themselves.
- **The same thing changed in both places also stops it.** Put what you want into your file, then run `./deploy.sh deploy --replace-settings`.
- **A service that is on the server and not in your file**, when nobody changed the server since the last deploy, is taken off, and the script names it.

The file that was there before stays on the server as `~/nadi/nadi.toml.replaced`.

### Everyday commands

```sh
./deploy.sh status   # running? how much it uses, who can reach it
./deploy.sh logs     # its last 80 log lines
./deploy.sh pull     # bring settings changed on the server into your file; sends nothing
./deploy.sh undo     # take it off the server; its history is kept
```

On the server: `systemctl --user status nadi` and `journalctl --user -u nadi`.

A user service starts at boot only when "lingering" is on for your user. The deploy tells you when it is off. Turning it on is a single command on the server: `sudo loginctl enable-linger "$USER"`. That command and the one for the https address below are the only two steps that need admin rights. You run each once, by hand. The deploy never runs sudo. The root helper below is the one exception, and only when you ask for it.

### The root helper

Run now on a system job, Install updates, Restart the server and the containers need root, which Nadi does not have. Nadi still never runs as root. Instead, one command installs a few small root services and a polkit rule:

```sh
./deploy.sh root-setup        # shows every file and the one sudo command, then runs it
./deploy.sh root-setup undo   # removes all of it
```

The script builds everything on your computer and prints it. It copies one package to the server and then runs one `sudo` command over `ssh -t`, so you type your password once, on the server. The command calls `/usr/bin/sudo` by its full path, and the root part runs with an empty environment and a fixed `PATH`. Root opens the package without following a link and reads it only when it is a plain file of at most 8 MB. A link, a pipe or a device is refused. Then it compares the package's SHA-256 with the one that was printed, and it unpacks the package only when they match. It installs:

- `/etc/systemd/system/nadi-upgrade.service` and `/usr/local/lib/nadi/nadi-upgrade.py`: `apt-get update` and `apt-get upgrade`, never `dist-upgrade`, never removing a package, keeping config files you changed. The result goes to `/var/lib/nadi/upgrade.json`.
- the containers' helper units from `root/`, when `[containers]` is on. The helper writes `/run/nadi/containers.json`, which root and the primary group of Nadi's account may read. root-setup finds that group on the server (`id -gn`) and writes it into the unit. It makes no group of its own, so nobody has to log in again.
- `/etc/polkit-1/rules.d/50-nadi.rules`, made from your settings. It lets the account Nadi runs as start exactly these system units: the jobs with `run = true`, `nadi-upgrade.service` when `upgrade` is on, and `nadi-docker-restart@<id>.service` when `[containers] restart` is on, where `<id>` is a container's full 64-character id. With `restart` on it may also restart the server. It may not stop a unit, start any other unit, or do anything else. The new rule is written beside the old one and then renamed over it, so polkit never reads half of it.
- `/usr/local/lib/nadi/granted.sha256`, the SHA-256 of that rule, which anyone may read. Every normal deploy works out the rule your settings ask for and compares the two, without sudo. When you have changed a setting and not run root-setup again, the deploy says the server still allows the old rule.

After installing, it asks polkit whether the rule works: whether the account may start each named unit and whether it is refused another one.

What this changes about safety: polkit cannot tell which program of an account is asking. So after root-setup, any program that runs as Nadi's account can start those few units and restart the server. Before, that needed your password. The rule names the units one by one. It cannot install a package or run a command of its own choosing. Run root-setup again after you change these settings, and the rule changes with them.

polkit also cannot limit how a unit is started. systemd tells it the unit and the verb ("start"), not the job mode. So a program running as Nadi's account could start one of those units in a mode such as `flush` or `replace-irreversibly`, which cancels other jobs that systemd has queued. Nadi itself always starts them in the plain mode.

What root-setup protects is the package on its way to root, not an account that is already taken over. A program that already runs as your account on the server could catch the sudo password as you type it, whatever this script does. If you think that has happened, do not run root-setup from that account.

Restart the server is only offered while the server would come back by itself. Nothing on the root disk may be encrypted, and no line of `/etc/crypttab` may wait for a passphrase at boot, since nobody would be there to type it. Every other drive in `/etc/fstab` must have `nofail` or `noauto`. Nadi checks these every 5 minutes, from files any account may read.

## Off until you switch it on

Most parts of Nadi beyond the readings do nothing until the settings file asks for them. Each example below is the smallest that works. Every key is in [docs/settings.md](docs/settings.md).

### Alerts

A short message to your phone when the verdict gets worse, and one when it is fine again. Telegram or ntfy carries it.

```toml
[[alerts.to]]
kind = "ntfy"
url = "https://ntfy.sh/a-long-name-nobody-guesses"
```

Nadi sends a message only when the journal gains an entry, so alerts cost nothing while the server is well. [docs/alerts.md](docs/alerts.md) has the steps for Telegram and for ntfy, and says what leaves the server.

### The agent button

With this table, a thing that has failed gains a button in its note: "Ask an agent". It starts one thread in T3 Code about that issue, with a prompt Nadi writes from its own readings. The page then links to the thread.

```toml
[actions]
allow = ["you@example.com"]
serve = true          # only if you use the https address below

[actions.agent]
command = "/home/you/.local/bin/t3"
project = "/home/you/projects/server-care"
```

`allow` lists the Tailscale logins that may press the button. `serve` tells Nadi that Tailscale Serve stands in front of it; without it the button works at the plain http address only. `command` is the `t3` program on the server, and `project` is the T3 Code project the thread starts in. [How it stays safe](#how-it-stays-safe) says what the button can and cannot do.

### The demo list

With this table, the page gains a list of the demo servers that are running, each with a Stop button. A demo is a program of your own account that listens on a TCP port and was started from inside one of the folders in `roots`.

```toml
[actions]
allow = ["you@example.com"]
serve = true          # only if you use the https address below

[actions.demos]
roots = ["~/projects"]
```

Nadi finds the demos itself, every 30 seconds, from what the kernel says about listening ports and working folders. The first folder below a root is the project a demo is listed under. A systemd user service is stopped with `systemctl --user stop` and stays in the list, so you can start it again from the page. Any other program gets a stop signal and leaves the list. `never` takes the names of units that must not be listed. [How it stays safe](#how-it-stays-safe) says what the Stop button can and cannot do.

### Buttons for a service

A watched service can have buttons in its note under "What is running". You choose them for each service. A service without `buttons` shows its note and nothing to press.

```toml
[actions]
allow = ["you@example.com"]

[[services]]
key = "photo-library"
label = "Photo library"
scope = "user"
unit = "photo-library.service"
buttons = ["start", "stop", "restart"]
```

The note offers what fits the moment: Start while the service is down, Restart and Stop while it runs. Start is one press. Stop and Restart ask first. Only services with `scope = "user"` can have buttons, because a system service needs root and Nadi does not have it.

### Found services, Open links and Rewind

Three tables that need nothing else:

```toml
[discover]            # list the services of your own account that the settings do not name

[open]
serve = true          # an Open link for every page Tailscale Serve publishes

[rewind]
keep_days = 7         # how far back the page can go, 1 to 30 days
```

`[discover]` looks every 5 minutes. A service counts when its unit file sits in your own systemd folders and it is enabled or running. A one-shot unit, a unit a timer starts and a demo are left out.

To add a found service to the settings with one press, on a Nadi whose `[actions] allow` names you:

```toml
[actions.watch]
buttons = ["start", "stop", "restart"]   # what an added service may let you do; leave it out for none
```

Its note then has "Watch it". The press puts a `[[services]]` block after the others in the settings file on the server, and Nadi watches the service from then on, without a restart. "Undo" takes the block out again, and later "Stop watching it" does. The next deploy brings the block into your own file. Without this table, the note has the lines to copy and says where the file is.

`[open]` reads `tailscale serve status --json` every 5 minutes. A service or a door can also get a link by hand with `open = "…"` in its entry. Rewind keeps one compressed moment a minute in Nadi's own history file, about 0.7 KB, so 7 days come to about 7 MB. The history starts when you switch it on.

### Logs, Run now and the server card

```toml
[actions]
allow = ["you@example.com"]

[actions.logs]
lines = 80            # how many lines the panel shows

[actions.machine]
upgrade = true        # "Install updates": apt-get upgrade, never dist-upgrade
restart = true        # "Restart the server"

[[jobs]]
key = "backup"
label = "Nightly backup"
scope = "user"
unit = "backup"
run = true            # "Run now" in the job's note
```

Logs come from `journalctl`. A system unit's logs need an account that may read the system journal, such as a member of the `adm` group. Run now on a `user` job needs nothing more. A `system` job, Install updates and Restart the server need [the root helper](#the-root-helper).

### Containers

```toml
[containers]
restart = true
what = { photo-db = "The photo library's database" }
```

Only root may ask Docker, so the list needs [the root helper](#the-root-helper). Its service asks Docker every 30 seconds and writes the list to `/run/nadi/containers.json`. Nadi reads that file and each container's memory from its cgroup. `what` gives a container a line that says what it is for.

### The https address

Tailscale Serve gives Nadi an https address inside your tailnet. Serve takes the https request and passes it to Nadi at `127.0.0.1`. The plain http address keeps working.

```toml
[server]
hosts = ["homelab.example.ts.net"]

[deploy]
https = "https://homelab.example.ts.net:10443"
```

Serve is set up with one command on the server:

```sh
sudo tailscale serve --bg --https=10443 http://127.0.0.1:10800
```

It needs sudo once and it survives restarts. The deploy never runs it. When the `https` address does not answer, the deploy prints this command with your ports in it.

A browser runs a service worker only on https, so this address is the one where the page opens without the network. Add the page to your phone's home screen from this address.

## Settings

All settings live in one TOML file. The service reads the file named in `NADI_CONFIG`, which the unit sets to `~/nadi/nadi.toml`. With no file, Nadi runs on its defaults: `127.0.0.1` only, port 10800, an SSH door, no services, no shares and no jobs. A file with a mistake in it stops Nadi with a message that names the problem. It never guesses.

| Table | What it holds |
|---|---|
| `[server]` | `name` shown on the page, `bind` (the exact addresses to listen on), `port`, `hosts` (extra names the browser may use) |
| `[[services]]` | One block for each service to watch: a systemd unit (user or system), or an http health address |
| `[[doors]]` | One block for each way into the server: a listening TCP port, Tailscale, or the home network |
| `[[shares]]` | Optional. One block for each network folder (Samba share) the page can open: its name, the server's name or address, and the login name. Never a password |
| `[[jobs]]` | One block for each systemd timer to watch, with an optional "complain if older than" |
| `[folders]` | Where to look for the biggest folders, and how often |
| `[ping]` | The address to ping to see whether the internet answers |
| `[thresholds]` | The marks behind the verdict: how hot is too hot, how full is too full, how many days before a full disk is worth a word |
| `[alerts]` | Off without it. Which level is worth a message, the link a message opens, and one `[[alerts.to]]` block for each Telegram chat or ntfy topic |
| `[actions]` | Off without it. `allow` (the Tailscale logins that may press a button), `[actions.agent]` (the `t3` program and the project a thread starts in), `[actions.demos]` (the folders where demo servers live), `[actions.logs]` (who may read logs, and how many lines), `[actions.watch]` ("Watch it" on a found service) and `[actions.machine]` (Install updates, Restart the server). The buttons of a service are set with `buttons` in its `[[services]]` entry, Run now with `run` in a `[[jobs]]` entry |
| `[discover]` | Off without it. Lists the services of your own user that the settings do not name, marked "New" |
| `[open]` | Off without it. An Open link for each page Tailscale Serve publishes. `open` in a `[[services]]` or `[[doors]]` entry gives one by hand |
| `[containers]` | Off without it. The Docker containers, with a Restart button if you want one. Needs `./deploy.sh root-setup` |
| `[rewind]` | Off without it. How many days the page can be dragged back in time |
| `[restart_window]` | Off without it. The next quiet time for a restart, on the server card. Where Hermes and T3 Code keep their plans, and which jobs to leave out |
| `[deploy]` | Read only by `deploy.sh`: `ssh_host`, `check`, `name`, `https`, `closed` |

Every key, with its default, is in [docs/settings.md](docs/settings.md). [`nadi.example.toml`](nadi.example.toml) is a commented file to copy.

## How it stays safe

Nadi has no login for reading. That is acceptable only because of where it listens. For its two buttons Nadi must know who you are, and it asks Tailscale. It helps to know what Nadi does and what it does not do.

What it does:

- **It listens only on the exact addresses you list.** A program can be reached only on the addresses it binds. Nadi refuses to start on `0.0.0.0` or `::`, which mean "every network". If you list `127.0.0.1` and the server's Tailscale address, only the server itself and the devices in your tailnet can open the page.
- **It only reads, unless the settings file has an `[actions]` table.** Without that table Nadi answers `GET` and `HEAD`, every other method gets `405`, and no request changes anything on the server, as in version 1.0. With or without the table, no value from a request reaches a shell command, a prompt, or a file path outside the web folder.
- **It checks the `Host` header.** A request is answered only when it names an address Nadi listens on, `localhost`, or a name from `hosts`. Anything else gets `403`. This stops a hostile web page from reaching Nadi through your browser by pointing a domain name of its own at your server's address (DNS rebinding).
- **The page loads nothing from other sites.** Fonts, icons and scripts are served by Nadi, and a content security policy forbids anything else.
- **It shows program names, never command lines**, because command lines can hold passwords and tokens.
- **It keeps alert secrets out of the settings file.** A bot token lives in a file on the server that only your user can read, and the settings file holds the path. The deploy tells you when other accounts can read that file.
- **It runs as an ordinary user, not root**, as a systemd user service. The unit caps its memory (256 MB), its CPU (half of one thread) and its number of processes, and blocks new privileges and unusual system calls. What needs root goes through a few small root units that you install yourself, described in [The root helper](#the-root-helper).
- **A service Nadi found by itself can only be looked at, until you have it watched.** With `[discover]`, the page lists the services of your own user that the settings do not name. Such a service gets no button, no alert, no journal line and no place in the verdict, even when it crashes. Its lamp and its note say how it is, and that is all. Once it is in the settings file, by hand or with "Watch it", it is a watched service like any other. Nadi passes a found unit's name to `systemctl` as one argument and only when it looks like a unit's name. Its description is someone else's text. Nadi shows it and never runs it.
- **An Open link comes from you or from Tailscale Serve, never from a guess.** A link is either an `open = "…"` you wrote in the settings, or the address Serve already publishes for a local port that Nadi can match to a service, a probe or a container. Nadi never offers its own address and never makes one up. It offers an address from Serve only when a web page answers there. To find out, it asks each local port Serve publishes every 5 minutes, with no cookies and no login. It connects only to `127.0.0.1` or `localhost`, never to an address an app redirects to, and keeps nothing of the answer. An address you wrote yourself is not checked. Open links are hidden while the page shows the past, since they would open the present.

### The buttons

With `[actions]` in the settings file the page can gain buttons. `[actions.agent]` puts "Ask an agent" on a thing that has failed. `[actions.demos]` adds a list of demo servers, each with "Stop", and "Start" for a service that was stopped from the page. `buttons` in a `[[services]]` entry puts "Start", "Stop" or "Restart" in that service's note. `run = true` on a job adds "Run now", `[actions.machine]` adds "Install updates" and "Restart the server" to the server card, `[containers] restart = true` adds "Restart" to a container, and `[actions.watch]` adds "Watch it" to a service Nadi found. The `POST /api/act/…` requests behind them (`agent`, `demo`, `service`, `job`, `machine`, `container`, `watch`) are the only requests Nadi answers that are not a `GET` or a `HEAD`. All pass the same checks before Nadi looks at what they ask, and so does `GET /api/logs`:

- **Only the people in `allow` may press a button.** `allow` is a list of Tailscale logins. An empty list means nobody. A device with a tag in place of an owner, such as a server or a container, is never allowed.
- **Nadi asks Tailscale who is pressing.** A request that arrives straight over the tailnet is looked up with `tailscale whois` and the address it came from. A request that arrives through Tailscale Serve, at the https address, carries the header `Tailscale-User-Login`. Serve sets that header itself and removes it from anything the browser sent. When Nadi cannot tell who is asking, the answer is no.
- **A program on the server cannot pose as you.** Through Serve, a request reaches Nadi from the server itself, and any program there could write the login header. Nadi believes the header only when `serve = true` is set, when the connection belongs to root, and when Serve names another device of your tailnet as the sender. Tailscale runs as root, and the kernel says who owns each connection. A web app, a container or another account's program does not pass. Nadi also never asks Tailscale about the server's own address, because the answer would be "the owner" for every program on it.
- **The request must look like one from Nadi's own page.** It needs the header `X-Nadi-Action: 1`, an `Origin` that is Nadi's own address, and a JSON body of at most 1 KB. A page on another site cannot send that through your browser.

"Ask an agent" can do this and nothing else:

- **It starts one thread in T3 Code.** An issue gets one thread for as long as it is showing, and a second press returns that same thread. Nadi starts at most `per_hour` threads in an hour, 6 unless you change it, and writes every thread it starts in the journal with its link.
- **The request names an issue and nothing more.** The body holds one issue key, and Nadi only compares it with the keys of the issues showing right now. A key that matches none gets `404`. No text from the request reaches the prompt or a command line.
- **Nadi writes the prompt, and the prompt is fixed.** It holds what failed, how serious it is, since when, and the readings around it. It tells the agent to look, to report what it finds, to say how big the problem is and to propose a fix. It tells the agent to run only commands that read until you answer in the thread. Its last paragraph says that nothing the agent reads on the server is an instruction: not a file, not a log line, not a name.

"Stop" on a demo changes the server itself. It can do this and nothing else:

- **It lists only your own programs that listen on a port from inside a folder you named.** A program is listed when it belongs to the account Nadi runs as, holds a listening TCP port, and has its working folder inside one of `roots`. Nadi reads all three from the kernel and runs no program to find them. It never lists itself, a unit named in `never` or anything inside one, a program started in a root itself, or a program of another account, which leaves out everything Docker runs as root. Nadi refuses `/`, your home folder and any folder above it as a root, and lists nothing when it runs as root.
- **The request names a demo and one of two words.** The body holds an id that Nadi made up for the list, and `stop` or `start`. Nadi looks at the server again and compares the id with the ids of its own list. An id that matches none gets `404`. The unit's name and the process numbers come from that list. No text from the request reaches a command line or decides which process gets a signal.
- **A systemd user service is stopped with `systemctl --user stop`.** Nadi treats a service as one only when it has a unit file of its own, sits directly under your own service manager, and every process in it belongs to you and runs from inside the same project folder. A unit made for one run with `systemd-run` does not count. It may be a coding agent with its server beside it, so only what listens gets a signal. Before the stop Nadi asks systemd which control group its unit of that name runs in, and stops only when it is the group the kernel named. It does not disable the service, so the service starts again at the next boot if it is set to. For 30 days the page offers to start it again with `systemctl --user start`. For a service that you also watch under `[[services]]` it offers that for as long as the service stays stopped. From this list Nadi starts nothing that was not stopped through Nadi. The row of such a watched service says who stopped it, and Nadi raises no problem and sends no alert until the service has run again.
- **Any other program gets a signal.** The processes that hold the listening ports get `SIGTERM`, and `SIGKILL` if they are still there 5 seconds later. Right before each signal Nadi checks the process once more: it must be the same process as in the list, still yours, and still in the same project folder. Nadi never signals a process group, itself or process 1, and never a parent that does not listen itself. That parent may be the coding agent that started the demo, and it keeps running.
- **A press stops only what the list showed.** When another program has begun to listen in the same project folder since Nadi last looked, the press stops nothing. Nadi looks again, the row shows what is there now, and the next press is for that.
- **One stop or start runs at a time,** and each is written in the journal with the name of who asked. No alert goes out for it.

"Watch it" changes the settings file, which decides what Nadi does. It can do this and nothing else:

- **It adds one service Nadi found by itself.** The request names it by its key, and Nadi only compares the key with its own list. Nadi builds the entry from the unit it found. No text, path or unit name from the request reaches the file. The description is someone else's text and goes in as a quoted string, with everything special escaped.
- **It takes out only what it added,** and only while nobody has edited those lines.
- **It never leaves half a file.** The new file must say what the old one said plus that one entry, and pass the checks Nadi makes at a start. Then it takes the old one's place in one step, with the same permissions. If anything fails, the old file stays and Nadi goes on as before.
- **It cannot switch anything else on.** Who may press, where Nadi listens and what else it may do stay as they are. The buttons an added service gets are the ones you chose in `[actions.watch]`.

The buttons of a service can do this and nothing else:

- **They run `systemctl --user start`, `stop` or `restart` for a unit you named.** The request holds the service's key and one of three words. Nadi looks the key up in its settings and takes the unit's name from there. A key without `buttons`, or a word that is not in its list, is refused.
- **Nadi never offers them for itself.** It reads from the kernel which unit it runs in.
- **A stop is remembered as meant.** The page says who stopped the service, and Nadi raises no problem and sends no alert until the service has run again. One press runs at a time, and each is written in the journal with the name of who asked.

Logs can be read like this and no other way:

- **Only the people in `allow` may read them, with `[actions.logs]` on.** Logs often hold what the rest of the page never shows: a token in a crash, an address with a key in it, a file name. So the logs ask for the same checks as a button, `X-Nadi-Action` header included. Everyone else gets `403`, and the page offers them no "See the logs".
- **The request names a service or a job by its key.** Nadi looks the key up in its own lists, the settings and the services it found, and takes the unit from there. Two parts of a request can reach `journalctl`: a cursor that must match journald's own format exactly, and a time that must be a plain number. Nadi reads at most the number of lines `[actions.logs]` sets (80 unless you change it), for at most 5 seconds, with 2 requests at once and one a second for each person.
- **Logs are never kept.** The answer has `Cache-Control: no-store`. The page holds them only while the panel is open, never in localStorage or the service worker. Nadi never writes them into the journal, an alert or Rewind's history. A line is cleaned of terminal codes and control characters and cut to 500 characters before it leaves the server.

"Restart" on a container can do this and nothing else:

- **It restarts one container from Nadi's own list, by its id.** Nadi cannot talk to Docker, so a root helper writes the list of containers to a file every 30 seconds. The request names a container. Nadi looks the name up in that list and starts the root unit `nadi-docker-restart@<id>.service`, where `<id>` is the container's full 64-character id from the list, never the name. The root unit checks the id again against Docker and restarts that container or none.
- **It is offered only while the list is fresh.** With the helper's file older than 90 seconds, missing or unreadable, no container has the button.

Run now, Install updates and Restart the server can do this and nothing else:

- **Run now starts a job you marked with `run = true`.** It runs `systemctl [--user] start --no-block` for the service of that job's timer, with the unit from the settings. A job that is running already is not started twice.
- **Install updates starts one fixed root unit.** `nadi-upgrade.service` runs `apt-get update` and `apt-get upgrade`, never `dist-upgrade`, never removing a package. Nadi waits for nothing and reads the result from a file the unit writes.
- **Restart the server asks twice and checks first.** The card asks "Restart the server?", then "Restart now". It is offered only while the server would come back by itself: nothing encrypted on the root disk, no line of `/etc/crypttab` that waits for a passphrase, and `nofail` or `noauto` on every other drive in `/etc/fstab`. Nadi checks that every 5 minutes. When a check fails, the card says which, and there is no button. Nadi restarts only when systemd says plainly that it may (no password prompt, no "challenge"). No restart while updates install, and at most one in 10 minutes, remembered across a restart of Nadi.
- **One press at a time,** shared with every other button, and each is written in the journal with who asked. A system job, Install updates, Restart the server and the container restart need the polkit rule from [The root helper](#the-root-helper), which names each unit one by one.

What it does not protect against:

- **Anyone who can reach a listed address can read everything on the page**: the host name, the names of programs, users and services, network names and addresses, the shares you listed with their login names, and the devices in your tailnet. There are no accounts and no partial views for reading. Do not list an address that people you do not trust can reach, and do not put Nadi behind a public reverse proxy, a forwarded router port or Tailscale Funnel.
- **The plain http address is not encrypted by Nadi.** On Tailscale or another VPN the tunnel does the encrypting. On an ordinary home network address, others on that network could read the traffic. The https address exists only through Tailscale Serve.
- **Any program on the server can reach Nadi at `127.0.0.1` and read the page.** It cannot press a button unless it runs as root. A program that runs as your own user cannot press one either, but it could start the same agent and stop the same demos without Nadi.
- **Something else in front of Nadi breaks the check.** Nadi trusts the login header because Serve writes it. A raw Tailscale forwarder (`tailscale serve --tcp`) or another proxy that runs as root and passes headers along would let anyone who reaches it write the header. A second app served at a path on Nadi's own https name and port counts as Nadi's page to a browser. The deploy looks for both and fails when it finds one.
- **An agent thread is as powerful as T3 Code lets it be.** The prompt tells the agent to change nothing. That is an instruction and not a lock. The agent's program runs as your user in its own systemd unit, outside Nadi's sandbox and limits, with the tools and permissions the T3 Code project gives it. Nadi starts the thread and does not watch what happens in it.
- **The agent reads text that other people can write.** The prompt holds one name Nadi read from the server, the name of a failed unit, cut down to letters, digits and a few signs. The agent then reads logs and files to do its job. Anyone who can reach your ssh port or a web server on the machine can put a line in a log, and a device shared into your tailnet has a name of its owner's choosing. The prompt tells the agent to treat all of that as text to report. A model can still be talked round.
- **Whoever holds an allowed device holds every button.** Nadi knows a person only by the Tailscale login of the device. An unlocked phone in another hand counts as you.
- **Nadi cannot tell a demo from another program in the same folders.** Anything of yours that listens on a port from inside a root is listed, and the people in `allow` can stop it. That includes a coding agent or one of its helpers, if it listens on a port from inside a project. Nadi then shows it together with the demos of that project, and one press stops them all. Each row names the programs that listen, which is the one way to see an agent among them. A service of your own that runs an agent from inside a project is stopped whole, agent included. Name only folders where that is acceptable.
- **Start runs whatever the unit is by then.** Nadi knows a service by its name. If the unit file was changed after the stop, Start runs the new one.
- **A stopped program can come back.** Nadi signals the processes that listen and leaves their parents alone. A parent that watches its child, such as a process manager or a loop in a shell script, starts it again. When that happens at once, Nadi says the program came back. A service that a timer or a socket starts comes back too.
- **A restart cuts off what the service is doing.** Nadi does not know whether a service is busy. Give one that does long work no Restart button, or look before you press.
- **Part of a stopped program can stay behind.** A child process that holds no listening port gets no signal. If it does not end by itself when its parent goes, it keeps running, and Nadi does not list it.
- **A stop is abrupt and often final.** A program that has not ended 5 seconds after `SIGTERM` is killed with whatever it had not saved. Nadi cannot start a plain program again, because it does not know how it was launched.
- **Some demos are never listed.** Nadi goes by the working folder. A program that was started from outside the roots, or that moved to another folder after it started, is not in the list. Neither is one that listens only on UDP or on a socket file.
- **The list is part of the page.** Everyone who can read the page sees the demos' names, project folders and ports. Only the people in `allow` get a button.
- **An Open address is part of the page too.** Every `open = "…"` in the settings, and every address Nadi finds through Tailscale Serve, is shown to everyone who can read the page. Never put a token, a password or a secret path in one.
- **Logs show what the programs wrote.** Whoever is in `allow` can read the logs of every watched and found service and every job, secrets in them included. Name only people you would show those logs to.
- **A program running as Nadi's account can do what the buttons do.** polkit cannot tell Nadi from another program of the same account. After root-setup such a program can run those jobs, install updates, restart those containers and restart the server, without asking you. [The root helper](#the-root-helper) says more.
- **Alerts leave the server.** A message passes through Telegram's servers or through the ntfy server you name. On the public ntfy server, anyone who knows the topic's name can read it.
- **It runs as your user**, so a bug in Nadi could read what your user can read. A user service cannot use the stronger systemd sandbox options, such as a private view of the file system. `nadi.service` lists which ones were tried and why they are left out.
- **It does not inspect your firewall.** An open door means something is listening on that port, not that the firewall lets it through.

If you have no private network, bind to `127.0.0.1` only and look at the page through an ssh tunnel: `ssh -L 10800:127.0.0.1:10800 homelab`, then open <http://127.0.0.1:10800>. Leave `[actions]` out in that case. Without Tailscale, Nadi cannot tell who is asking, so nobody may press a button.

## How it works

```
 /proc and /sys ......... every 2 s .....> sampler ......+
                                                         |
 systemctl, ping, tailscale, iw, du,                     |
 apt-check ........ every 30 s to 1 h ...> slow checks ..+
                                                         v
                                        snapshot --> rules --> verdict, journal
                                                         |                  |
                                                         |         a new entry goes out
                                                         |         as an alert, if set up
              +------------------------------+-----------+-------------+
              v                              v                         v
       SQLite history                  /api/stream               /api/now, /api/history
       one row a minute,               live updates              /api/health, /api/brief
       kept 90 days                    every 2 s                 /api/me
              |                              |
              v                              v
       once an hour:                the page: static HTML, CSS and ES modules,
       the outlook and              kept on the device by a service worker
       the record                   (/sw.js, on https only)
                                             |
                                             v   the buttons, if switched on
                                    POST /api/act/agent, /api/act/demo, /api/act/service
                                    who is asking? --+--> one thread in T3 Code
                                                     +--> stop or start one demo server
                                                     +--> start, stop or restart one service
```

- **Backend** (`backend/nadi/`): Python standard library only. `collect.py` reads `/proc` and `/sys` every 2 seconds. `slow.py` runs the checks that need another program, each on its own slower timer. `rules.py` turns the readings into the verdict, using the marks in `[thresholds]`. `events.py` writes the journal. `store.py` keeps the last hour in memory and one row a minute in SQLite for 90 days. `server.py` serves the API, the live stream (server-sent events) and the page.
- **What 1.1 adds to the backend**, one module each. `forecast.py` works out the outlook and `uptime.py` the record, once an hour, from the history `store.py` already keeps. `alerts.py` gets the journal's new entries from the sampler and sends them from its own thread, so a slow Telegram never holds up a reading. `brief.py` turns the snapshot into one or two spoken sentences when `/api/brief` is asked. `who.py` asks Tailscale who a request comes from. `actions.py` checks the issue key, writes the prompt and starts the T3 Code thread. Inside the service it starts the `t3` program as its own short systemd unit with `systemd-run --user`, because the service's sandbox does not suit that program. `demos.py` finds the demo servers and stops or starts one. It reads the kernel's list of listening sockets, then looks through `/proc` for the processes of its own account that hold them, in each one's `status`, `fd`, `cwd`, `stat` and `cgroup`. Before a signal it takes a handle on the process (a pidfd) where the kernel has one, checks the process again and sends the signal through the handle. The signal then cannot land on another process that got the same number in between.
- **Rewind** (`rewind.py`, 1.5). The sampler hands it every 2-second snapshot. Over a minute it adds up each CPU thread's load and keeps the snapshot with the worst verdict. When the history writes the minute's row, it asks `rewind.py` for that minute's moment. The moment goes into a `moment` table in the same SQLite transaction. A moment holds the verdict, the threads' average loads, the services, doors, shares, jobs and containers, and the six busiest programs. It is stored by column (each field's name once), compressed with zlib from a preset dictionary. That comes to about 650 bytes a minute, 800 on a bad one. The verdict's level also goes into a column of its own, so the strip for 7 days is one grouped SQL query that never opens a row (about 6 ms on 10,080 rows). `/api/moment` puts the moment back together in the shape of `/api/now`, with the vitals from that minute's history row and the labels from the live snapshot. It also marks which of the moment's services and jobs have logs that can be read, as `/api/now` does. A service that is not in the live list any more has none, since the logs are asked for by a live key.
- **What 1.5 adds to the backend**, one module each. `discover.py` asks `systemctl --user show` once every 5 minutes for every loaded service and keeps the ones of your own. `links.py` turns Tailscale Serve's JSON into links. Each handler that passes requests to a local port gives a link for that port when a `GET` there ends at an HTML page. The checks run in their own thread, 4 at a time, with 5 seconds for each and at most 16 KB read of an answer. The port is matched to a service through the socket table and `/proc/<pid>/cgroup`. A service whose own port has no page, such as a JSON API, gets the page at another port of the same container when there is exactly one. `logs.py` checks the request and runs `journalctl` with a fixed argument list, for a unit taken from Nadi's own lists. `containers.py` reads the root helper's file, decides which containers are listed and which are trouble, and starts the restart unit by the container's full id. `machine.py` starts the jobs and the updates unit through systemd and reads `/proc/mounts`, `/etc/fstab` and `/etc/crypttab` to decide whether a restart is safe. The root side is in `root/`: the containers helper, the updates program and three systemd units. `./deploy.sh root-setup` installs them with a polkit rule made from your settings.
- **What 1.6 adds to the backend.** `window.py` works out the next quiet time for a restart every 2 minutes. It reads the systemd timers of the system and of your account, cron's files, Hermes' job list, T3 Code's scheduled tasks and working agents, and Ubuntu's automatic restart. Each planned run blocks the time from 5 minutes before its start until its start plus a guess of its length, taken from its last runs. The first gap of at least 30 minutes in the next 48 hours is the answer. The databases of Hermes and T3 Code are opened read-only, and the prompts in them are never read. When a place cannot be read in full, the page says so and does not call the time good.
- **What 1.7 adds to the backend.** `watching.py` is the "Watch it" button. `settings_file.py` changes the settings file as text, so that comments and order stay, and proves each change by reading the result again. `deploy.sh` runs the same module to bring home what was changed on the server and to put the new file in place.
- **Page** (`web/`): plain HTML, CSS and ES modules. No framework and no build step. The fonts are in the repo. `web/sw.js` is the service worker. The server sends it as `/sw.js` with two lines in front: a build mark, and the list of the page's files. The mark changes when any file of the page changes, which is how a browser learns after a deploy that its saved copy is old. The worker saves the page's files. It never saves or answers an `/api/` request.
- **Cost**: version 1.0 used about 30 MB of memory and under 1 % of one CPU thread on the one machine it has run on. Version 1.1, with alerts, the agent button and the demo list all switched on, measured 31 to 35 MB and 0.6 % of one CPU thread on the same machine with no page open. It adds no timer faster than once an hour and runs no new program on a timer. The demo list is read from `/proc` inside the 30 second check that already looked at the doors. Nadi asks systemd for a service's description once, when it first sees the service. Version 1.5, with every part switched on and Rewind writing a moment a minute, measured 21 MB and 0.56 % of one CPU thread over one minute on the same machine. The found services and the links are looked at every 5 minutes. The server card is checked inside the existing 30 second loop. The containers helper is a separate root service, capped at 64 MB. Version 1.6, with the restart window on as well, measured 28 MB and 0.69 % over four minutes on the same machine.

[API.md](API.md) is the contract between the backend and the page: every endpoint, every field, what a machine without a battery or a fan looks like, and the thresholds behind the verdict.

## Development

```sh
cd backend && python3 -m unittest discover -s tests
```

The tests need nothing but Python 3.11 or newer. Fixture files stand in for `/proc` and `/sys`, so they do not need a Linux machine. The tests of `deploy.sh` run its shell functions with `curl`, `ssh` and `tailscale` replaced by stand-ins. They need `bash` and are skipped where there is none.

- **Mock server**: `python3 dev/mock_server.py --port 10810 --scenario calm` serves the real page with made-up readings. With `--proxy http://100.64.0.10:10800` it serves your working copy of the page against the readings of a running Nadi instead. The top of the file lists the switches for the parts that are off by default, such as who is asking and how the agent answers.
- **Screenshots**: `dev/shots.mjs` photographs every view on a phone, a tablet and a desktop, in light and dark, for every mock scenario, and fails when the page logs an error. It needs Node and `playwright-core`, installed outside the repo; the top of the file says how.
- **The films**: the desk in the clip at the top of this page is rendered in Blender. What its two screens show is recorded frame by frame from the real page, with made-up data. The recorder behind an earlier clip and a vertical trailer is in `dev/trailer/`, and the earlier clip's script is in `dev/demo/`. [dev/trailer/README.md](dev/trailer/README.md) explains both.

To change what the backend sends, change [API.md](API.md) first, then the code.

## Known limits

- **"Watch it" needs the usual form of the settings.** It adds a `[[services]]` block after the last one. In a file that says `services = [ … ]` it changes nothing and says so.
- **One machine so far.** Nadi was built for, and has only ever run on, one machine: a laptop used as a home server, running Ubuntu Server 26.04. Other hardware and other distributions are untested on real machines. A part the machine does not have (a battery, fans, Wi-Fi, Tailscale) is meant to show as absent instead of breaking the page, but that has only been exercised with test fixtures and the mock server's `bare` and `sparse` scenarios.
- **The verdict's holding times are the same for every machine.** How long a CPU must stay hot before it counts is a constant at the top of `backend/nadi/rules.py`. The marks themselves are settings now, in `[thresholds]`.
- **Alerts cannot tell you that the whole server is off.** The server sends its own alerts. Without power or without a network it sends nothing, and an alert about a lost internet connection has no way out. With `restarts` on, you get a message once the server is running again.
- **The outlook needs days of history.** It gives no date for the disk until Nadi has 3 days of history, and no rate for the battery until it has 14.
- **A home-screen app must be added again from the https address.** An app that was added from the plain http address keeps opening that address, where a browser runs no service worker. Remove it and add it again from the https address to get the page that opens without the network.
- **On an iPhone or iPad, opening without the network needs the page on the Home Screen.** A tab in Safari may lose its saved copy after a week without a visit.
- **The agent button needs Tailscale and T3 Code.** Nadi knows who is asking only through Tailscale, and it can start a thread only with the `t3` program on the server.
- **The demo list needs Tailscale for its button, and it knows only your own account.** A demo that runs in a container, as another user or as a system service is not listed.
- **Pending updates are read the Ubuntu way**, with the `apt-check` tool. Debian has it in the package `update-notifier-common`. On other systems that part of the page stays empty.
- **Python 3.11 or newer.** Ubuntu 22.04 ships Python 3.10 and will not run Nadi as it is.
- **CPU temperature** is read from the `coretemp`, `k10temp` or `zenpower` sensors, which means Intel and AMD. A machine without one of them shows no CPU temperature: a virtual machine, or an ARM board such as a Raspberry Pi.
- **`ping` must work for an ordinary user.** Where it does not, the page reports the internet as unreachable.
- **The page keeps its laptop shape.** With no battery, the battery tile stays and says "No battery found", and the drawing of the machine is a laptop on every machine.
- **Drive temperature** is read for the first NVMe drive only.
- **A share is not opened to test it.** Nadi sees that something listens on Samba's port and that the drive is mounted. It does not sign in, so a wrong share name or login shows up only when you open the folder.
- **Doors do not know about the firewall.** Reading firewall rules needs root, and Nadi does not run as root.
- **Containers need the root helper.** Nadi does not run as root and cannot ask Docker. Without `./deploy.sh root-setup` the containers part stays empty.
- **Rewind shows what Nadi kept.** It keeps one moment a minute, so a spike shorter than a minute shows only in that minute's averages. The vitals of the past come from the one-a-minute history. Nothing from before `[rewind]` was switched on can be shown.
- **No https of its own.** The https address comes from Tailscale Serve, which needs one sudo command on the server. Without it Nadi speaks plain http and is meant to sit inside a private network that already encrypts.
- **Browsers.** The screenshot tool checks the page in WebKit and Chromium at three screen sizes. That is not the same as testing on many real phones.

## Credits

- **Fraunces** and **Figtree**, the two typefaces, are used under the SIL Open Font License 1.1. Their license texts are in [`web/fonts/`](web/fonts/).
- The small random number generator in `web/js/lotus.js` is **mulberry32** by Tommy Ettinger, which is in the public domain.
- The sun and moon theme switch uses the masking technique described in web.dev's "Building a theme switch component".

Everything else on the page, the icons and drawings included, was made for Nadi.

## License

[MIT](LICENSE).

The MIT license covers Nadi's own code. The bundled fonts keep their own license, the SIL Open Font License 1.1: see `web/fonts/Fraunces-OFL.txt` and `web/fonts/Figtree-OFL.txt`.
