#!/usr/bin/env bash
# deploy.sh: put Nadi on your server, check it, or take it off again.
# Run it on your own computer, not on the server. It reaches the server over ssh,
# never uses sudo (root-setup aside), and can be run as often as you like.
#
#   ./deploy.sh                    deploy (same as "deploy")
#   ./deploy.sh deploy --skip-tests
#   ./deploy.sh pull               bring settings changed on the server into your settings file
#   ./deploy.sh deploy --replace-settings    drop what was changed there (a copy stays on the server)
#   ./deploy.sh status             is it running, how much it uses, who can reach it
#   ./deploy.sh logs               its last 80 log lines
#   ./deploy.sh undo               remove it from the server (keeps its history)
#   ./deploy.sh root-setup         install the root helper for the buttons that need root
#   ./deploy.sh root-setup undo    remove the root helper again
#
# Every command needs your settings file: a copy of nadi.example.toml with your server
# in it. This script reads its [deploy] and [server] tables, and sends the whole file
# to the server, where Nadi reads it. It is looked for in this order:
#   --config <path>                on the command line
#   NADI_CONFIG_FILE=<path>        in the environment
#   nadi.toml beside this script   (git ignores that name, so it stays on your computer)
# NADI_SSH_HOST=<alias> uses another ssh name than [deploy] ssh_host, for one run.
#
# Needs on this computer: bash, ssh, rsync, curl, and python3 version 3.11 or newer.
# Needs on the server: systemd, python3 version 3.11 or newer, curl, and ss (iproute2).
#
# Five decisions worth knowing:
#
# * Why a systemd USER service. It runs as your own user, not root, so the worst a bug
#   can do is what that user can do, and nadi.service caps even that (memory, CPU,
#   sandbox). Installing and removing it needs no sudo. To start at boot without anyone
#   logging in, "lingering" must be on for your user; this script says so when it is off.
#
# * Why it listens only on the addresses in [server] bind. A program is reachable only on
#   the addresses it binds. The example binds 127.0.0.1 and the server's Tailscale
#   address, so only your own signed-in devices can get there. Binding to 0.0.0.0
#   ("everything") would also open it on the server's home network address, to every
#   phone, TV and guest on that network. A firewall is a second lock; the bind address is
#   the first.
#
# * Why one check here must FAIL. After each deploy this script tries every address in
#   [deploy] closed on purpose (the server's home network address, say). Getting no
#   answer there is the proof that Nadi can only be reached where you meant. If it ever
#   does answer, the script stops Nadi and tells you.
#
# * Why the https address is checked but never set up here. [deploy] https is the address
#   Tailscale Serve gives Nadi. Serve is switched on with one sudo command on the server,
#   once, and it stays on across restarts. This script never uses sudo, so it only looks:
#   when Serve is missing it prints that command and leaves the step to you.
#
# * Why a deploy reads the settings on the server first. They can change there: "Watch it"
#   on the page adds a service, and so can you, in an editor. Each deploy leaves a copy of
#   what it sent beside them (nadi.toml.deployed), so the next one can tell your changes
#   from the server's. A service that was added, changed or taken out there is brought into
#   your settings file, and the result is sent. Any other change there stops the deploy and
#   is shown to you: who may press buttons, or where Nadi listens, is for you to decide and
#   not for whoever could write to the server.
#
# Works with the old bash 3.2 that macOS ships. Does not need zsh.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

UNIT="nadi.service"
REMOTE_DIR="nadi"                     # on the server, relative to the home folder: ~/nadi
UNIT_DIR=".config/systemd/user"       # where a user's own systemd units live

# These come from the settings file (load_settings fills them in).
CONFIG="${NADI_CONFIG_FILE:-}"        # path of the settings file on this computer
SSH_HOST=""                           # [deploy] ssh_host: ssh alias or user@host
PORT=""                               # [server] port
BIND=""                               # [server] bind: every address Nadi may listen on, space-separated
CHECK=""                              # [deploy] check: Nadi must answer here from this computer
NAME=""                               # [deploy] name: a nicer name for the same address (only printed)
CLOSED=""                             # [deploy] closed: Nadi must NOT answer on these, space-separated
HTTPS=""                              # [deploy] https: the address Tailscale Serve gives Nadi, as https://name[:port]
HTTPS_HOST=""                         #   the name in it
HTTPS_PORT=""                         #   the port in it (443 when it names none)
ACT_SERVE="none"                      # the agent button: "none" (not set up), else [actions] serve as "true" or "false"
ALERT_FILES=()                        # [[alerts.to]] token_file and chat_file, as "token:<path>" or "chat:<path>"
ROOT_ON=0                             # 1 when a setting needs the root helper (./deploy.sh root-setup)
BACKEND_DIR=""                        # the backend the settings were read with

SSH_OPTS=(-o ConnectTimeout=10)
FAILED=0                              # how many checks failed
HTTPS_FAILED=0                        # how many of those were about the https address
EXPOSED=0
REPLACE=0                             # 1 with --replace-settings: what was changed on the server is dropped
TAKE_ALL=0                            # 1 for `pull`: take every change from the server, not only its services
SERVER_SHA="none"                     # the SHA-256 of the settings file the server had when we looked
SCRATCH=""                            # a folder of our own for the server's copy; gone when the script ends

# ---------------------------------------------------------------- small helpers

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
ok()   { printf '  \xe2\x9c\x93 %s\n' "$*"; }
bad()  { printf '  \xe2\x9c\x97 %s\n' "$*"; FAILED=$((FAILED+1)); }
note() { printf '  ! %s\n' "$*"; }
hint() { printf '    %s\n' "$*"; }     # a line that belongs to the mark above it
die()  { printf '\n\xe2\x9c\x97 %s\n' "$*" >&2; exit 1; }

# Run a bash script on the server:  on_server '<script>' [arg...]
# The script travels on stdin, so nothing in it needs shell-escaping; the args become
# its $1, $2... Over a non-interactive ssh, `systemctl --user` finds the user's systemd
# through XDG_RUNTIME_DIR; it is normally set, and we set it when it is not.
on_server() {
  local script="$1" args="" a
  shift
  for a in "$@"; do args="$args $(printf '%q' "$a")"; done
  printf '%s\n' "$script" | ssh "${SSH_OPTS[@]}" "$SSH_HOST" \
    'export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"; exec bash -s --'"$args"
}

# True if the text looks like Nadi's health answer: {"ok": true, ...}
looks_healthy() {
  printf '%s' "$1" | grep -Eq '"ok"[[:space:]]*:[[:space:]]*true'
}

# An address the way a URL wants it: IPv6 goes in square brackets.
url_host() {
  case "$1" in
    *:*) printf '[%s]' "$1" ;;
    *)   printf '%s' "$1" ;;
  esac
}

show_journal_tail() {
  step "Last 15 log lines"
  on_server 'journalctl --user -u "$1" -n 15 --no-pager 2>&1 || true' "$UNIT" || true
}

# ---------------------------------------------------------------- the settings file

# A small Python program reads the settings file, because TOML is not something a shell
# should parse. It uses the backend's own checks (backend/nadi/config.py), so a file the
# server would refuse never leaves this computer. It prints plain NAME=value lines; every
# value is checked to be a plain address or name first, so nothing in the file can turn
# into a shell command here.
IFS= read -r -d '' SETTINGS_PY <<'PY' || true
import sys

if sys.version_info < (3, 11):
    sys.exit("python3 on this computer is version %d.%d. deploy.sh needs 3.11 or newer: the settings "
             "file is TOML, which Python reads by itself only since 3.11." % sys.version_info[:2])

import ipaddress
import re
import tomllib

path, backend = sys.argv[1], sys.argv[2]
sys.dont_write_bytecode = True
sys.path.insert(0, backend)
from nadi import config


def fail(problem):
    sys.exit("the settings file %s has a problem: %s" % (path, problem))


def address(value, where):
    try:
        if not isinstance(value, str):
            raise ValueError(value)
        return str(ipaddress.ip_address(value.strip().strip("[]")))
    except ValueError:
        fail("%s must be an IP address in quotes, not %r" % (where, value))


def https_address(value):
    """[deploy] https -> (host, port). Only "https://", a host name and at most a port: this
    text ends up in a curl command here and in a command printed for the server."""
    example = 'like "https://homelab.example.ts.net:10443"'
    if not isinstance(value, str):
        fail("[deploy] https must be an https address in quotes, %s" % example)
    found = re.match(r"^https://([A-Za-z0-9.\-]{1,253})(?::([0-9]{1,5}))?/?$", value.strip())
    if not found:
        fail("[deploy] https must be https://, then a host name, then at most a port, %s. "
             "It is %r" % (example, value))
    host = found.group(1).lower().rstrip(".")
    labels = host.split(".")
    if not all(re.match(r"^[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?$", label) for label in labels):
        fail("[deploy] https has %r, which is not a host name" % found.group(1))
    if not re.search(r"[a-z]", labels[-1]):
        fail("[deploy] https must use the server's name, not its address (%s): the certificate "
             "Tailscale Serve answers with is made out to the name" % host)
    port = int(found.group(2) or 443)
    if not 1 <= port <= 65535:
        fail("[deploy] https has port %d, which is not between 1 and 65535" % port)
    return host, port


try:
    found = config.read_file(path)
except config.ConfigError as exc:
    sys.exit(str(exc))
if found is None:
    sys.exit("there is no settings file at %s" % path)

server, deploy = found["server"], found["deploy"]
known = ("ssh_host", "check", "name", "https", "closed")
for key in deploy:
    if key not in known:
        fail("[deploy] has an unknown key %r (known: %s)" % (key, ", ".join(known)))

bind = server["bind"] or list(config.DEFAULT_BIND)
port = server["port"] or config.DEFAULT_PORT
if "127.0.0.1" not in bind:
    fail("[server] bind must include 127.0.0.1: deploy.sh checks Nadi on the server itself through it")

# An ssh name must not start with "-": ssh would read it as an option.
ssh_host = deploy.get("ssh_host")
if not isinstance(ssh_host, str) or not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_.@:\-]{0,252}$", ssh_host):
    fail('[deploy] needs ssh_host = "an ssh alias or user@host"')

check = ""
if "check" in deploy:
    check = address(deploy["check"], "[deploy] check")
    if check not in bind:
        fail("[deploy] check is %s, but [server] bind does not list that address (%s), so Nadi could "
             "never answer there" % (check, ", ".join(bind)))

name = deploy.get("name", "")
if not isinstance(name, str) or (name and not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,252}$", name)):
    fail("[deploy] name must be a host name in quotes")
if name and name.lower().rstrip(".") not in (server["hosts"] or []) + bind:
    fail("[deploy] name is %s, but [server] hosts does not list it, so Nadi would refuse a browser "
         "that asks for it" % name)

https, https_host, https_port = "", "", ""
if "https" in deploy:
    https_host, https_port = https_address(deploy["https"])
    if https_host not in (server["hosts"] or []):
        fail("[deploy] https uses the name %s, but [server] hosts does not list it, so Nadi would "
             "refuse a browser that asks for it. Add it to hosts." % https_host)
    if https_port == port:
        fail("[deploy] https uses port %d, which is Nadi's own ([server] port). Give Tailscale Serve "
             "a port of its own, such as 10443, so the plain http address keeps working." % port)
    https = "https://%s" % https_host + ("" if https_port == 443 else ":%d" % https_port)

closed = deploy.get("closed", [])
if not isinstance(closed, list):
    fail('[deploy] closed must be a list, like ["192.168.1.20"]')
closed = [address(value, "[deploy] closed") for value in closed]
for value in closed:
    if value in bind:
        fail("[deploy] closed has %s, but [server] bind tells Nadi to listen there. "
             "Take it out of one of the two." % value)

print("SSH_HOST=%s" % ssh_host)
print("PORT=%d" % port)
print("BIND=%s" % " ".join(bind))
print("CHECK=%s" % check)
print("NAME=%s" % name)
print("CLOSED=%s" % " ".join(closed))
print("HTTPS=%s" % https)
print("HTTPS_HOST=%s" % https_host)
print("HTTPS_PORT=%s" % https_port)

# Is the agent button set up, and do the settings say Tailscale Serve stands in front of Nadi?
# "none": no button. Otherwise "true" or "false": [actions] serve.
with open(path, "rb") as fh:
    acts = tomllib.load(fh).get("actions")
acts = acts if isinstance(acts, dict) else {}
print("ACT_SERVE=%s" % ("none" if not (acts.get("allow") and isinstance(acts.get("agent"), dict))
                        else "true" if acts.get("serve") is True else "false"))

# Does anything here need the root helper (root-setup)? The deploy then says when it is missing.
from nadi import machine
_watch = found["watch"]
_mach = (_watch.get("actions") or {}).get("machine") or {}
print("ROOT_ON=%d" % bool(machine.system_units(_watch) or _watch.get("containers")
                          or _mach.get("upgrade") or _mach.get("restart")))

# The files that hold the alert secrets. Only their paths are read here, never what is in
# them: after the copy, the deploy looks on the server whether each one is there and closed
# to other accounts. The backend's check above has already judged the [alerts] table, so
# this does not judge it again. A path that would not travel safely on one line is skipped.
with open(path, "rb") as fh:
    alerts = tomllib.load(fh).get("alerts")
targets = alerts.get("to") if isinstance(alerts, dict) else None
seen = set()
for target in targets if isinstance(targets, list) else []:
    if not isinstance(target, dict):
        continue
    for key, what in (("token_file", "token"), ("chat_file", "chat")):
        value = target.get(key)
        if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > 1024:
            continue
        value = value.strip()
        if (what, value) not in seen:
            seen.add((what, value))
            print("ALERT_FILE=%s:%s" % (what, value))
PY

load_settings() {
  local out="" key value
  ALERT_FILES=()
  BACKEND_DIR="$HERE/backend"
  if [ -z "$CONFIG" ] && [ -f "$HERE/nadi.toml" ]; then CONFIG="$HERE/nadi.toml"; fi
  [ -n "$CONFIG" ] || die "No settings file yet. Make one from the example and put your server in it:
    cp nadi.example.toml nadi.toml
  or point at one you keep elsewhere:  ./deploy.sh --config <path>   (or NADI_CONFIG_FILE=<path>)"
  [ -f "$CONFIG" ] || die "There is no settings file at $CONFIG"
  command -v python3 >/dev/null 2>&1 || die "python3 was not found on this computer. deploy.sh needs it (3.11 or newer) to read the settings file."
  [ -f "$HERE/backend/nadi/config.py" ] || die "backend/nadi/config.py is missing beside deploy.sh."
  out="$(python3 -c "$SETTINGS_PY" "$CONFIG" "$HERE/backend")" \
    || die "The settings file could not be used (the reason is on the line above). Nothing was changed."
  while IFS='=' read -r key value; do
    case "$key" in
      SSH_HOST) SSH_HOST="$value" ;;
      PORT)     PORT="$value" ;;
      BIND)     BIND="$value" ;;
      CHECK)    CHECK="$value" ;;
      NAME)     NAME="$value" ;;
      CLOSED)   CLOSED="$value" ;;
      HTTPS)      HTTPS="$value" ;;
      HTTPS_HOST) HTTPS_HOST="$value" ;;
      HTTPS_PORT) HTTPS_PORT="$value" ;;
      ACT_SERVE)  ACT_SERVE="$value" ;;
      ROOT_ON)    ROOT_ON="$value" ;;
      ALERT_FILE) ALERT_FILES+=("$value") ;;
    esac
  done <<EOF
$out
EOF
  if [ -n "${NADI_SSH_HOST:-}" ]; then
    case "$NADI_SSH_HOST" in
      -*|*[!A-Za-z0-9_.@:-]*) die "NADI_SSH_HOST must be an ssh alias or user@host." ;;
    esac
    SSH_HOST="$NADI_SSH_HOST"
  fi
  [ -n "$SSH_HOST" ] && [ -n "$PORT" ] && [ -n "$BIND" ] || die "The settings file gave no ssh host, port or bind address."
}

# ---------------------------------------------------------------- the checks

# 1. On the server itself, through 127.0.0.1.
check_local() {  # check_local <tries>
  local body=""
  if body="$(on_server '
      i=0
      while [ "$i" -lt "$2" ]; do
        curl -fsS -m 3 "http://127.0.0.1:$1/api/health" 2>/dev/null && exit 0
        i=$((i+1)); sleep 1.5
      done
      exit 1' "$PORT" "$1")" && looks_healthy "$body"; then
    ok "answers on the server itself (127.0.0.1:$PORT)"
  else
    bad "no healthy answer on the server itself (127.0.0.1:$PORT/api/health)"
  fi
}

# 2. From this computer, at the [deploy] check address: the way you will really open it.
#    That address can come up a little after the service starts (a Tailscale address
#    right after a reboot, most of all), so retry.
check_remote() {  # check_remote <tries>
  local tries="$1" i=0 body="" url=""
  if [ -z "$CHECK" ]; then
    note "no [deploy] check address in the settings file: not tested from this computer"
    return 0
  fi
  url="http://$(url_host "$CHECK"):$PORT"
  while [ "$i" -lt "$tries" ]; do
    if body="$(curl -fsS -m 3 "$url/api/health" 2>/dev/null)" && looks_healthy "$body"; then
      ok "answers from this computer ($url)"
      return 0
    fi
    i=$((i+1))
    if [ "$i" -lt "$tries" ]; then sleep 3; fi
  done
  bad "no healthy answer from this computer ($url/api/health)"
}

# 3. From this computer, at the [deploy] https address: the one Tailscale Serve gives Nadi.
#    Serve runs inside Tailscale on the server, takes the https request, and passes it to
#    Nadi at 127.0.0.1 as plain http. Switching it on needs sudo, so this script only looks.

# One request to the https address. True when the answer is healthy; either way it leaves
# curl's exit code in HTTPS_RC and the HTTP status in HTTPS_CODE, for the explanation.
HTTPS_RC=0
HTTPS_CODE=""
https_try() {
  local out="" nl=$'\n'
  HTTPS_RC=0
  out="$(curl -s -m 8 -w '\n%{http_code}' "$HTTPS/api/health" 2>/dev/null)" || HTTPS_RC=$?
  HTTPS_CODE="${out##*$nl}"
  [ "$HTTPS_RC" -eq 0 ] && [ "$HTTPS_CODE" = "200" ] && looks_healthy "${out%$nl*}"
}

# Runs on the server: what does Tailscale Serve do with our https port? Reading that needs
# no sudo. Args: the name and the port of the https address, then Nadi's own port.
# It prints one word, then tab-separated details:
#   set            that name and port are passed on to Nadi
#   unset          nothing is served on that port
#   elsewhere      the port is served, but not to Nadi (then: the name and port, and where it goes)
#   no-tailscale   there is no tailscale program on the server
#   unknown        Tailscale gave no answer that could be read
# and more lines, one for each thing that must not be:
#   funnel <name:port>          Tailscale Funnel opens that address to the whole internet, and it ends at Nadi
#   forward <port>              a raw forwarder (tailscale serve --tcp or --tls-terminated-tcp) ends at Nadi
#   shared <name:port> <path>   something else is served at a path beside Nadi, on Nadi's own address
IFS= read -r -d '' SERVE_SH <<'SH' || true
command -v tailscale >/dev/null 2>&1 || { echo "no-tailscale"; exit 0; }
conf="$(tailscale serve status --json 2>/dev/null </dev/null)" || { echo "unknown"; exit 0; }
prog="$(cat <<'PY'
import json
import sys

conf_text, host, port, nadi = sys.argv[1:5]
try:
    conf = json.loads(conf_text) or {}
    if not isinstance(conf, dict):
        raise ValueError(conf)
except ValueError:
    print("unknown")
    sys.exit(0)


def table(value):
    return value if isinstance(value, dict) else {}


def clean(value):
    return "".join(ch for ch in str(value) if ch.isprintable() and ch != "\t")[:200] or "-"


to_nadi = ("http://127.0.0.1:" + nadi, "http://localhost:" + nadi, "127.0.0.1:" + nadi, "localhost:" + nadi)
state, detail, public, forwards, shared = "unset", "", [], [], []
# A Serve started without --bg lives under "Foreground" while its terminal is open. It counts too.
for part in [conf] + [table(v) for v in table(conf.get("Foreground")).values()]:
    for hostport, web in table(part.get("Web")).items():
        handlers = table(table(web).get("Handlers"))
        targets = [str(table(h).get("Proxy") or "").rstrip("/").lower() for h in handlers.values()]
        root = str(table(handlers.get("/")).get("Proxy") or "").rstrip("/").lower()
        if any(t in to_nadi for t in targets) and table(part.get("AllowFunnel")).get(hostport):
            public.append(hostport)
        if root in to_nadi:
            shared.extend((hostport, path) for path in handlers if path != "/")
        if str(hostport).rsplit(":", 1)[-1] != port:
            continue
        if str(hostport).lower() == "%s:%s" % (host, port) and root in to_nadi:
            state = "set"
        elif state != "set":
            state, detail = "elsewhere", "%s\t%s" % (clean(hostport), clean(root))
    # A raw forwarder passes bytes on untouched: nothing takes a typed login header out, and
    # everything arrives at Nadi from this machine itself.
    for tcp_port, entry in table(part.get("TCP")).items():
        if str(table(entry).get("TCPForward") or "").strip().lower() in to_nadi:
            forwards.append(tcp_port)
            public.extend(hp for hp, on in table(part.get("AllowFunnel")).items()
                          if on and str(hp).rsplit(":", 1)[-1] == str(tcp_port))
    if state == "unset" and port in table(part.get("TCP")):
        state, detail = "elsewhere", "port %s\t-" % port
print(state + ("\t" + detail if detail else ""))
for hostport in dict.fromkeys(public):
    print("funnel\t" + clean(hostport))
for tcp_port in dict.fromkeys(forwards):
    print("forward\t" + clean(tcp_port))
for hostport, path in dict.fromkeys(shared):
    print("shared\t%s\t%s" % (clean(hostport), clean(path)))
PY
)"
python3 -c "$prog" "$conf" "$1" "$2" "$3" 2>/dev/null || echo "unknown"
SH

# The one command that sets Serve up. It is printed, never run: it needs sudo.
serve_command() {
  printf 'sudo tailscale serve --bg --https=%s http://127.0.0.1:%s' "$HTTPS_PORT" "$PORT"
}

# Why curl got no healthy answer although Serve is set up, in a sentence.
https_reason() {
  case "$HTTPS_RC:$HTTPS_CODE" in
    6:*)   hint "This computer could not look up the name $HTTPS_HOST. Is Tailscale running here, with MagicDNS on?" ;;
    7:*|28:*) hint "This computer could not connect. Is it on the same tailnet as the server?" ;;
    35:*|51:*|58:*|60:*)
           hint "The certificate was not accepted. Tailscale fetches it on the first request, which"
           hint "can take a minute: try  ./deploy.sh status  again." ;;
    0:403) hint "Nadi refused the name $HTTPS_HOST. The settings on the server must list it in [server] hosts." ;;
    0:502) hint "Serve answered, but Nadi did not answer Serve at 127.0.0.1:$PORT." ;;
    0:*)   hint "The answer was HTTP $HTTPS_CODE, not a healthy one." ;;
    *)     hint "curl gave up with exit code $HTTPS_RC." ;;
  esac
}

bad_https() { bad "$@"; HTTPS_FAILED=$((HTTPS_FAILED+1)); }

check_https() {  # check_https <tries>
  local tries="$1" i=1 good=0 serve="" state="unknown" detail="" where="" funnel="" forward="" shared="" word a b f tab=$'\t'
  if [ -z "$HTTPS" ]; then
    note "no [deploy] https address in the settings file: https was not tested"
    return 0
  fi
  if https_try; then good=1; fi
  serve="$(on_server "$SERVE_SH" "$HTTPS_HOST" "$HTTPS_PORT" "$PORT" 2>/dev/null)" || serve="unknown"
  while IFS="$tab" read -r word a b; do
    case "$word" in
      funnel) funnel="$funnel $a" ;;
      forward) forward="$forward $a" ;;
      shared) shared="$shared $a$b" ;;
      set|unset|elsewhere|no-tailscale|unknown) state="$word"; detail="$a"; where="$b" ;;
    esac
  done <<EOF
$serve
EOF

  # A Serve that is set up may still need a moment: its certificate is fetched on the first
  # request. One that is not set up will not start answering, so there is nothing to wait for.
  if [ "$good" -eq 0 ] && [ "$state" = "set" ]; then
    while [ "$i" -lt "$tries" ]; do
      sleep 3
      if https_try; then good=1; break; fi
      i=$((i+1))
    done
  fi

  if [ "$good" -eq 1 ]; then
    ok "answers over https from this computer ($HTTPS)"
    # A browser runs a service worker on https only, so this is the address where the page
    # can keep a copy of itself for a time without the network. Look that the worker is served.
    if [ -f "$HERE/web/sw.js" ]; then
      if curl -fsS -m 8 "$HTTPS/sw.js" 2>/dev/null | grep -q 'NADI_BUILD'; then
        ok "the page's service worker is served there (the page can open without the network)"
      else
        bad_https "the page's service worker did not come from $HTTPS/sw.js"
      fi
    fi
  else
    bad_https "no healthy answer over https from this computer ($HTTPS/api/health)"
    case "$state" in
      unset)
        hint "Tailscale Serve is not set up for port $HTTPS_PORT on the server. Set it up there, once:"
        hint "  $(serve_command)"
        hint "It needs sudo that one time and then survives restarts. This script never runs"
        hint "sudo, so the step is yours. Afterwards  ./deploy.sh status  shows it answering." ;;
      set)
        hint "Tailscale Serve is set up for it on the server, but it does not answer here."
        https_reason ;;
      elsewhere)
        if [ "$where" = "-" ] || [ -z "$where" ]; then
          hint "Tailscale Serve already uses port $HTTPS_PORT on the server for something else."
        else
          hint "Tailscale Serve already uses port $HTTPS_PORT on the server: $detail goes to $where,"
          hint "not to Nadi at http://127.0.0.1:$PORT."
        fi
        hint "See it there with  tailscale serve status . Then choose another port in [deploy] https,"
        hint "or point that one at Nadi:  $(serve_command)" ;;
      no-tailscale)
        hint "There is no tailscale program on the server. The https address comes from Tailscale"
        hint "Serve, so it needs Tailscale there." ;;
      *)
        hint "\"tailscale serve status\" gave nothing readable on the server, so this script cannot tell"
        hint "whether Serve is set up. Is Tailscale running there? If Serve is missing, set it up once:"
        hint "  $(serve_command)"
        hint "It needs sudo that one time and then survives restarts. This script never runs sudo." ;;
    esac
  fi

  # Funnel is Serve opened to the whole internet. Nadi has no login, so that is never right.
  for f in $funnel; do
    bad_https "Tailscale Funnel is on for $f: anyone on the internet can open Nadi there"
    if [ "${forward#* ${f##*:}}" != "$forward" ]; then
      hint "Nadi has no login. Turn Funnel off on the server ( tailscale funnel status  shows it)."
    else
      hint "Nadi has no login. Turn Funnel off on the server:  sudo tailscale funnel --https=${f##*:} off"
    fi
  done

  # A raw forwarder hands Nadi the bytes as they came. Nadi knows who is asking through Serve
  # only because Serve writes the login itself; through a forwarder anyone could write it.
  for f in $forward; do
    bad_https "Tailscale forwards port $f straight to Nadi (a raw TCP forwarder, not Serve's https)"
    hint "Everything through it reaches Nadi as if it came from the server itself. Take it away on"
    hint "the server ( tailscale serve status  shows it), and use the https address:  $(serve_command)"
  done

  # Pages served on the same name and port count as Nadi's own page to a browser.
  for f in $shared; do
    bad_https "something else is served beside Nadi on its own address: $f"
    hint "A browser treats every page on one name and port as the same site, so that page could"
    hint "press Nadi's button. Give it a port of its own on the server ( tailscale serve status )."
  done
}

# The agent button and the https address: do the settings fit together, and does the button
# know this computer there? Remarks only: none of this fails a deploy.
check_button() {
  local me=""
  [ "$ACT_SERVE" = "none" ] && return 0
  if [ -z "$HTTPS" ]; then
    if [ "$ACT_SERVE" = "true" ]; then
      note "[actions] serve is true, but there is no [deploy] https address to test it at"
    fi
    return 0
  fi
  if [ "$ACT_SERVE" = "false" ]; then
    note "the agent button will not show at the https address: [actions] serve is not true"
    hint "At that address every request reaches Nadi through Tailscale Serve. Nadi believes the"
    hint "login Serve writes only when the settings say so. Add  serve = true  under [actions]."
    return 0
  fi
  me="$(curl -fsS -m 8 "$HTTPS/api/me" 2>/dev/null)" || me=""
  case "$me" in
    *'"can_act":true'*)
      ok "at the https address, Nadi knows this computer and it may ask an agent" ;;
    *'"why":"not-allowed"'*)
      note "at the https address, Nadi knows this computer, but its login is not in [actions] allow" ;;
    *'"why":"unknown-device"'*)
      note "at the https address, Nadi could not tell who this computer is, so it may not ask an agent"
      hint "Nadi believes Serve only when Serve runs as root and points at 127.0.0.1:$PORT." ;;
    *)
      note "the https address gave no answer about who is asking (/api/me)" ;;
  esac
}

# 4. From this computer, at every [deploy] closed address. These must NOT answer.
#    curl's exit code says why it failed: 7 = connection refused, 28 = timed out.
check_closed() {
  local addr rc code url
  if [ -z "$CLOSED" ]; then
    note "no [deploy] closed addresses in the settings file: the \"must not answer\" check was skipped"
    return 0
  fi
  for addr in $CLOSED; do
    rc=0; code=""
    url="http://$(url_host "$addr"):$PORT"
    code="$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$url/api/health" 2>/dev/null)" || rc=$?
    if [ "$rc" -eq 0 ]; then
      bad "ANSWERS at $url (HTTP $code). [deploy] closed says it must not."
      EXPOSED=1
    elif [ "$rc" -eq 7 ]; then
      ok "closed at $addr (port $PORT refused the connection)"
    elif [ "$rc" -eq 28 ]; then
      ok "closed at $addr (port $PORT gave no answer)"
    else
      ok "closed at $addr (port $PORT unreachable, curl exit $rc)"
    fi
  done
}

# 5. The same thing seen from the server: which addresses is the port bound to?
#    This works even when this computer is somewhere it cannot see the closed addresses at all.
check_listeners() {
  local lines="" line addr a allowed wide=""
  lines="$(on_server 'ss -ltnH "sport = :$1" | while read -r _ _ _ addr _; do echo "$addr"; done' "$PORT")" || true
  if [ -z "$lines" ]; then
    bad "nothing is listening on port $PORT on the server"
    return 0
  fi
  for line in $lines; do
    addr="${line%:*}"            # "100.64.0.10:10800" -> "100.64.0.10"
    addr="${addr#[}"             # "[fd7a::10]" -> "fd7a::10"
    addr="${addr%]}"
    allowed=0
    for a in $BIND; do
      if [ "$addr" = "$a" ]; then allowed=1; fi
    done
    if [ "$allowed" -eq 0 ]; then wide="$wide $addr"; fi
  done
  if [ -n "$wide" ]; then
    bad "port $PORT is also bound to:$wide (the settings file allows only: $BIND)"
    EXPOSED=1
  else
    ok "bound only to: $(printf '%s' "$lines" | tr '\n' ' ')"
  fi
}

# 6. The files that hold the alert secrets ([[alerts.to]] token_file and chat_file). They
#    are made by hand on the server and never travel with a deploy, so a deploy can only
#    look: is each one there, and closed to the other accounts on the machine? What it
#    finds is a remark and never a failure, because a chat file may be made later, and
#    Nadi itself skips a target it cannot read and still sends to the others. Only names
#    and permissions are read, never what is in a file.
IFS= read -r -d '' ALERT_FILES_SH <<'SH' || true
dir="$1"; shift
for item in "$@"; do
  what="${item%%:*}"; path="${item#*:}"; mode=""
  case "$path" in
    "~/"*) full="$HOME/${path#??}" ;;
    /*)    full="$path" ;;
    *)     printf 'relative\t%s\t%s\t-\n' "$what" "$path"; continue ;;
  esac
  case "$full" in
    "$HOME/$dir/backend/"*|"$HOME/$dir/web/"*) printf 'inside\t%s\t%s\t-\n' "$what" "$path"; continue ;;
  esac
  if [ ! -e "$full" ]; then
    state="missing"
  elif [ ! -f "$full" ] || [ ! -r "$full" ]; then
    state="unreadable"
  else
    mode="$(stat -L -c %a -- "$full" 2>/dev/null)" || mode=""
    case "$mode" in
      "")  state="unknown" ;;
      *00) if [ -s "$full" ]; then state="good"; else state="empty"; fi ;;
      *)   state="open" ;;
    esac
  fi
  printf '%s\t%s\t%s\t%s\n' "$state" "$what" "$path" "${mode:--}"
done
SH

check_alert_files() {
  local out="" state what path mode label tab=$'\t'
  if [ "${#ALERT_FILES[@]}" -eq 0 ]; then return 0; fi
  if ! out="$(on_server "$ALERT_FILES_SH" "$REMOTE_DIR" "${ALERT_FILES[@]}" 2>/dev/null)"; then
    note "could not look at the alert files on the server"
    return 0
  fi
  while IFS="$tab" read -r state what path mode; do
    [ -n "$state" ] || continue
    label="the alert $what file $path"
    case "$state" in
      good)    ok "$label is on the server, readable by your user only" ;;
      missing)
        if [ "$what" = "chat" ]; then
          note "$label is not on the server yet. That is fine before the first setup:"
          hint "\"python3 -m nadi.alerts chat\" makes it (docs/alerts.md). Until then that target is skipped."
        else
          note "$label is not on the server yet: no alert goes to that target until it is"
          hint "there (docs/alerts.md says how to make it)."
        fi ;;
      open)
        note "$label can be read by other accounts on the server (mode $mode)."
        hint "Close it there:  chmod 600 $path" ;;
      empty)      note "$label is empty" ;;
      unreadable) note "$label is on the server, but your user cannot read it as a file" ;;
      relative)
        note "$label is not a full path. Start it with ~/ or with /, so it does not"
        hint "depend on the folder Nadi runs in." ;;
      inside)
        note "$label sits in a folder that every deploy replaces, and ~/$REMOTE_DIR/web is"
        hint "served to browsers. Keep it somewhere else, such as ~/.config/nadi/" ;;
      *)          note "$label: its permissions could not be read" ;;
    esac
  done <<EOF
$out
EOF
}

# ---------------------------------------------------------------- deploy

step_check_files() {
  step "Checking the files to send"
  [ -f "$HERE/web/index.html" ]           || die "web/index.html is missing. Nothing was sent."
  [ -f "$HERE/backend/nadi/__main__.py" ] || die "backend/nadi/__main__.py is missing. Nothing was sent."
  [ -f "$HERE/nadi.service" ]             || die "nadi.service is missing. Nothing was sent."
  ok "web/index.html, backend/nadi/__main__.py and nadi.service are there"
  ok "settings file $CONFIG is valid (server $SSH_HOST, port $PORT, listening on: $BIND)"
}

step_tests() {
  step "Backend unit tests (on this computer)"
  if [ "$SKIP_TESTS" -eq 1 ]; then
    note "skipped (--skip-tests)"
    return 0
  fi
  [ -d "$HERE/backend/tests" ] || die "backend/tests is missing. Use --skip-tests to deploy anyway."
  if ( cd "$HERE/backend" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests ); then
    ok "tests pass"
  else
    die "Tests failed. Nothing was sent. (--skip-tests deploys anyway.)"
  fi
}

# A file in ~/nadi on the server, on standard output. Exit 44 is the clear "there is none", so an ssh
# that failed, or a file that could not be read, is never taken for a server without one.
IFS= read -r -d '' FETCH_SH <<'SH' || true
cd "$HOME" || exit 1
if [ ! -e "$1" ] && [ ! -L "$1" ]; then exit 44; fi
exec cat -- "$1"
SH

# One of the commands of backend/nadi/settings_file.py, on this computer.
settings_file() {
  PYTHONDONTWRITEBYTECODE=1 python3 -c '
import sys
sys.path[0] = sys.argv.pop(1)
from nadi import settings_file
sys.exit(settings_file.main(sys.argv[1:]))' "$BACKEND_DIR" "$@"
}

fetch_settings() {  # sets SCRATCH (with live.toml, and base.toml when there is one) and SERVER_SHA
  local rc=0
  SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/nadi-settings.XXXXXX")"
  trap 'rm -rf -- "${SCRATCH:?}"' EXIT
  on_server "$FETCH_SH" "$REMOTE_DIR/nadi.toml" > "$SCRATCH/live.toml" || rc=$?
  case "$rc" in
    0)  SERVER_SHA="$(python3 -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$SCRATCH/live.toml")" ;;
    44) SERVER_SHA="none"; rm -f -- "$SCRATCH/live.toml"; return 0 ;;
    *)  die "Could not read the settings file on $SSH_HOST (ssh exit $rc). Is the network (or Tailscale) up? Nothing was changed." ;;
  esac
  rc=0
  on_server "$FETCH_SH" "$REMOTE_DIR/nadi.toml.deployed" > "$SCRATCH/base.toml" || rc=$?
  case "$rc" in
    0)  ;;
    44) rm -f -- "$SCRATCH/base.toml" ;;
    *)  die "Could not read ~/$REMOTE_DIR/nadi.toml.deployed on $SSH_HOST (ssh exit $rc). Nothing was changed." ;;
  esac
}

# Bring what only the server's settings file has into yours. See "Five decisions" at the top.
step_settings() {
  local out="" rc=0
  step "The settings on the server"
  fetch_settings
  if [ "$SERVER_SHA" = "none" ]; then
    ok "there are none yet"
    return 0
  fi
  if [ "$REPLACE" -eq 1 ]; then
    note "whatever was changed there is replaced by $CONFIG (--replace-settings)"
    hint "The old file stays there as ~/$REMOTE_DIR/nadi.toml.replaced."
    return 0
  fi
  set -- "$CONFIG" "$SCRATCH/live.toml"
  if [ -f "$SCRATCH/base.toml" ]; then set -- "$@" "$SCRATCH/base.toml"; fi
  if [ "$TAKE_ALL" -eq 1 ]; then set -- --all "$@"; fi
  out="$(settings_file merge "$@")" || rc=$?
  case "$rc" in
    0)
      ok "nothing in them that $CONFIG lacks" ;;
    10)
      ok "changed there, and now in $CONFIG too:"
      say "$out"
      hint "If you keep that file in git, commit it." ;;
    11)
      note "changed there:"
      say "$out"
      die "The settings on the server were changed in more than their services. A deploy does not take that by
  itself, and does not drop it either. Nothing was sent. Look at the lines above, then one of these:
    ./deploy.sh pull                         takes all of it into $CONFIG
    ./deploy.sh deploy --replace-settings    drops it (the old file stays on the server as nadi.toml.replaced)" ;;
    12)
      note "changed there:"
      say "$out"
      die "Your settings file and the one on the server do not go together by themselves. Nothing was changed.
  Put what you want to keep from the lines above into $CONFIG by hand. Then
    ./deploy.sh deploy --replace-settings    sends it (the old file stays on the server as nadi.toml.replaced)" ;;
    *)
      say "$out"
      die "The settings on the server could not be compared with $CONFIG. Nothing was sent." ;;
  esac
  if [ "$TAKE_ALL" -eq 1 ]; then return 0; fi
  out="$(settings_file gone "$CONFIG" "$SCRATCH/live.toml")" || die "The settings on the server could not be compared with $CONFIG. Nothing was sent."
  if [ -n "$out" ]; then
    note "on the server now, and not in $CONFIG, so this deploy takes it off:"
    say "$out"
    hint "Not meant? The old file stays there as ~/$REMOTE_DIR/nadi.toml.replaced: put the lines back and deploy again."
  fi
}

step_sync() {
  local rc=0
  step "Copying to $SSH_HOST:~/$REMOTE_DIR"

  # Make the folders. data/ holds the SQLite history: it is created once (mode 700:
  # only your user may open it) and no deploy ever writes into it or deletes it.
  on_server '
    set -euo pipefail
    cd "$HOME"
    mkdir -p "$1/backend" "$1/web" "$2"
    if [ ! -d "$1/data" ]; then mkdir -m 700 "$1/data"; fi' "$REMOTE_DIR" "$UNIT_DIR"

  # -a keeps permissions and times; --delete removes files on the server that are gone
  # here, so the server always matches this folder. Each rsync is given one folder only
  # (backend/ or web/), so --delete can never reach data/ or the settings file.
  local rsh="ssh ${SSH_OPTS[*]}"
  rsync -a --delete -e "$rsh" \
    --exclude '__pycache__' --exclude '*.pyc' --exclude 'tests/' --exclude '.DS_Store' \
    "$HERE/backend/" "$SSH_HOST:$REMOTE_DIR/backend/"
  ok "backend/"
  rsync -a --delete -e "$rsh" \
    --exclude '__pycache__' --exclude '*.pyc' --exclude 'tests/' --exclude '.DS_Store' \
    "$HERE/web/" "$SSH_HOST:$REMOTE_DIR/web/"
  ok "web/"

  # The settings file goes beside them as ~/nadi/nadi.toml, mode 600: it lists this
  # server's addresses and what runs on it, and no other account on the machine needs
  # to read that. The backend that was just sent puts it in place, under the lock the page's
  # "Watch it" takes too: in one step, and only if the file is still the one we looked at.
  # It leaves a copy beside it, nadi.toml.deployed, for the next deploy to compare with, and
  # the file that was there before as nadi.toml.replaced.
  ssh "${SSH_OPTS[@]}" "$SSH_HOST" \
    "cd $REMOTE_DIR/backend && PYTHONDONTWRITEBYTECODE=1 exec python3 -m nadi.settings_file put $SERVER_SHA \"\$HOME/$REMOTE_DIR/nadi.toml\"" \
    < "$CONFIG" || rc=$?
  if [ "$rc" -eq 3 ]; then
    die "The settings on the server were changed just now, while this ran. They were left as they are, and the
  service was not restarted. Run the same command again: it takes the change along."
  fi
  if [ "$rc" -ne 0 ]; then die "Could not write the settings file on the server. The service was not restarted."; fi
  ok "nadi.toml (your settings, readable by your user only)"
}

step_install_unit() {
  step "Installing and restarting the service"
  rsync -a -e "ssh ${SSH_OPTS[*]}" "$HERE/nadi.service" "$SSH_HOST:$UNIT_DIR/$UNIT"
  # daemon-reload: systemd re-reads unit files. enable: start it at every boot.
  # restart: run the new code and the new settings now (it also starts it if it was not running).
  on_server '
    set -euo pipefail
    systemctl --user daemon-reload
    systemctl --user enable --quiet "$1"
    systemctl --user restart "$1"' "$UNIT"
  ok "$UNIT installed, enabled, restarted"
}

step_verify() {
  step "Checking it"
  local state="" pid1="" pid2=""

  sleep 3
  state="$(on_server 'systemctl --user is-active "$1" || true' "$UNIT")" || true
  pid1="$(on_server 'systemctl --user show "$1" -p MainPID --value' "$UNIT")" || true
  if [ "$state" = "active" ]; then
    ok "service is active (process $pid1)"
    check_local 10
  else
    bad "service is not active (systemd says: ${state:-nothing})"
    check_local 2
  fi
  if [ "$FAILED" -eq 0 ]; then
    check_remote 10         # up to about 30 s
    check_https 5
  else
    check_remote 1          # it is not even up locally: no point waiting
    check_https 1
  fi
  check_button
  check_closed
  check_listeners
  check_alert_files
  check_granted

  # A program that starts, answers once and then crashes would pass the checks above
  # while systemd restarts it every 5 s. Same process as at the start = it stayed up.
  if [ "$state" = "active" ]; then
    pid2="$(on_server 'systemctl --user show "$1" -p MainPID --value' "$UNIT")" || true
    if [ -n "$pid1" ] && [ "$pid1" != "0" ] && [ "$pid1" = "$pid2" ]; then
      ok "still the same process after the checks (not crash-looping)"
    else
      bad "the process changed during the checks ($pid1 -> $pid2): it is crashing and restarting"
    fi
  fi

  if [ "$(on_server 'loginctl show-user "$USER" -p Linger --value 2>/dev/null || true')" != "yes" ]; then
    note "lingering is off for your user on the server: Nadi would stop when you log out and not start at boot"
    note "turn it on once, on the server:  sudo loginctl enable-linger \"\$USER\""
  fi

  if [ "$EXPOSED" -eq 1 ]; then
    # Stop it now, and disable it so a reboot cannot bring it back. The next deploy
    # enables it again.
    on_server 'systemctl --user disable --quiet --now "$1"' "$UNIT" || true
    say ""
    say "  Nadi was STOPPED and disabled: it could be reached where it must not be (the"
    say "  lines marked above). It may listen only on: $BIND"
    say "  Check [server] bind and [deploy] closed in $CONFIG,"
    say "  and that nothing on the server sets NADI_BIND, then deploy again."
  fi
}

cmd_pull() {
  TAKE_ALL=1
  step_settings
  if [ "$SERVER_SHA" != "none" ]; then
    say ""
    say "  Nothing was sent. ./deploy.sh sends $CONFIG to the server."
  fi
}

cmd_deploy() {
  step_check_files
  step_tests
  step_settings
  step_sync
  step_install_unit
  step_verify

  # Nadi's own log says nothing about Tailscale Serve, so it is shown only when something
  # other than the https address failed.
  if [ "$FAILED" -gt "$HTTPS_FAILED" ]; then
    show_journal_tail
    die "Deploy finished with problems (the lines marked above)."
  fi

  step "Nadi is up. Open it"
  if [ -n "$HTTPS" ] && [ "$HTTPS_FAILED" -eq 0 ]; then
    say "  $HTTPS     (https: the one to add to a phone's home screen)"
  fi
  if [ -n "$NAME" ]; then
    say "  http://$NAME:$PORT"
  fi
  if [ -n "$CHECK" ]; then
    say "  http://$(url_host "$CHECK"):$PORT     (the address itself, for devices where a name does not resolve)"
  fi
  say "  It listens only on: $BIND"
  say "  Anything that cannot reach one of those addresses cannot open it, on purpose."
  if [ -n "$HTTPS" ] && [ "$HTTPS_FAILED" -eq 0 ]; then
    say "  The https address goes through Tailscale Serve, which only devices in your tailnet reach."
  fi
  if [ "$HTTPS_FAILED" -ne 0 ]; then
    die "Nadi is up over plain http, but its https address is not right yet (the lines marked above)."
  fi
}

# ---------------------------------------------------------------- status / logs / undo

cmd_status() {
  local rc=0
  step "Nadi on $SSH_HOST"
  on_server '
    unit="$1"; dir="$2"
    get() { systemctl --user show "$unit" -p "$1" --value; }
    num() { case "$1" in ""|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }
    if [ "$(get LoadState)" != "loaded" ]; then
      echo "  not installed on this server (deploy.sh installs it)"
      exit 3
    fi
    state="$(get ActiveState)"
    echo "  state:      $state ($(get SubState)), $(get UnitFileState)"
    if [ "$state" = "active" ]; then
      since="$(get ActiveEnterTimestamp)"
      up=$(( $(date +%s) - $(date -d "$since" +%s) ))
      echo "  up since:   $since ($((up/86400))d $((up%86400/3600))h $((up%3600/60))m)"
      mem="$(get MemoryCurrent)"; peak="$(get MemoryPeak)"; max="$(get MemoryMax)"; cpu="$(get CPUUsageNSec)"
      if num "$mem"; then
        line="  memory:     $((mem/1048576)) MB now"
        if num "$peak"; then line="$line, $((peak/1048576)) MB at most"; fi
        if num "$max"; then line="$line (limit $((max/1048576)) MB)"; fi
        echo "$line"
      fi
      if num "$cpu"; then echo "  cpu time:   $((cpu/1000000000)).$((cpu/100000000%10)) s"; fi
    fi
    echo "  restarts:   $(get NRestarts) (automatic ones)"
    cd "$HOME"
    if [ -f "$dir/nadi.toml" ]; then
      if [ -f "$dir/nadi.toml.deployed" ] && ! cmp -s "$dir/nadi.toml" "$dir/nadi.toml.deployed"; then
        echo "  settings:   ~/$dir/nadi.toml, changed there since the last deploy (./deploy.sh pull brings it home)"
      else
        echo "  settings:   ~/$dir/nadi.toml"
      fi
    else
      echo "  settings:   ~/$dir/nadi.toml is missing, so Nadi runs on its defaults (127.0.0.1 only)"
    fi
    if [ -d "$dir/data" ]; then
      echo "  history:    $(du -sh "$dir/data" | cut -f1) in ~/$dir/data"
    else
      echo "  history:    ~/$dir/data does not exist yet"
    fi' "$UNIT" "$REMOTE_DIR" || rc=$?
  if [ "$rc" -eq 3 ]; then exit 1; fi
  if [ "$rc" -ne 0 ]; then die "Could not ask $SSH_HOST (ssh exit $rc). Is the network (or Tailscale) up?"; fi

  step "Who can reach it"
  check_local 1
  check_remote 2
  check_https 2
  check_button
  check_closed
  check_listeners
  if [ "$FAILED" -ne 0 ]; then exit 1; fi
}

cmd_logs() {
  # Your own user's journal needs no extra rights, so plain ssh is enough.
  on_server 'journalctl --user -u "$1" -n 80 --no-pager' "$UNIT"
}

# The settings file goes too, unless it says something your copy may not have.
IFS= read -r -d '' UNDO_SETTINGS_SH <<'SH' || true
cd "$HOME/$1" 2>/dev/null || exit 0
rm -f -- nadi.toml.new
if [ ! -f nadi.toml ] || cmp -s nadi.toml nadi.toml.deployed 2>/dev/null; then
  rm -f -- nadi.toml nadi.toml.deployed nadi.toml.replaced
else
  echo kept
fi
SH

cmd_undo() {
  local kept=""
  step "Removing Nadi from $SSH_HOST"
  on_server '
    set -u
    cd "$HOME"
    systemctl --user stop "$1" 2>/dev/null || true
    systemctl --user disable --quiet "$1" 2>/dev/null || true
    rm -f -- "$3/$1"
    systemctl --user daemon-reload
    systemctl --user reset-failed "$1" 2>/dev/null || true
    rm -rf -- "$2/backend" "$2/web"' "$UNIT" "$REMOTE_DIR" "$UNIT_DIR"
  kept="$(on_server "$UNDO_SETTINGS_SH" "$REMOTE_DIR")" || kept="kept"
  ok "service stopped and disabled, unit file removed"
  if [ -n "$kept" ]; then
    ok "~/$REMOTE_DIR/backend and ~/$REMOTE_DIR/web removed"
    note "~/$REMOTE_DIR/nadi.toml stays: it may have been changed there since the last deploy"
    hint "./deploy.sh pull brings those changes into $CONFIG."
  else
    ok "~/$REMOTE_DIR/backend, ~/$REMOTE_DIR/web and ~/$REMOTE_DIR/nadi.toml removed"
  fi
  if [ -n "$(on_server 'ss -ltnH "sport = :$1"' "$PORT" || true)" ]; then
    bad "something is still listening on port $PORT on the server"
  else
    ok "nothing listens on port $PORT any more"
  fi
  say ""
  say "  Kept: ~/$REMOTE_DIR/data (Nadi's history). A new deploy picks it up again."
  say "  To delete that too (cannot be undone):"
  say "    ssh $SSH_HOST 'rm -rf ~/$REMOTE_DIR'"
  if [ -n "$HTTPS" ]; then
    say ""
    say "  Not touched: Tailscale Serve. If it was set up, $HTTPS still answers, with an"
    say "  error now. Switching it off needs sudo, on the server:"
    say "    sudo tailscale serve --https=$HTTPS_PORT off"
  fi
  if [ "${#ALERT_FILES[@]}" -gt 0 ]; then
    say ""
    say "  Not touched: the alert files you made on the server (the token and chat files"
    say "  named in the settings file)."
  fi
  if [ "$FAILED" -ne 0 ]; then exit 1; fi
}

# ---------------------------------------------------------------- root-setup

# The one command of this script that uses sudo, and the only one that changes anything
# outside your own account. A normal deploy never comes here.
#
# What it installs (API.md "The root helper's files"), all of it from root/ beside this script
# and from your settings file, nothing fetched:
#   /usr/local/lib/nadi/                   the helpers' programs, root's, 0755
#   /etc/systemd/system/nadi-*.service     their units, root's, 0644
#   /etc/polkit-1/rules.d/50-nadi.rules    the rule that lets Nadi's account start exactly those
#                                          units, the system jobs with run = true, and restart
#                                          the server: each only while its setting is on
#   /usr/local/lib/nadi/granted.sha256     the SHA-256 of that rule ("none" without one), which
#                                          anyone may read: a normal deploy compares it with the
#                                          rule the settings ask for, without sudo
# /run/nadi is read through the primary group of Nadi's account (`id -gn` on the server): no
# group is made, and nobody has to log in again.
#
# How. Everything is made on this computer first, shown here in full, packed into one file and
# copied to the server. Then one sudo command runs over `ssh -t`, so you type your password
# once, on the server. That command copies the package somewhere only root can write, checks it
# is byte for byte what was shown here (its SHA-256), and only then unpacks and runs it. Running
# it again is safe: it makes the server match the settings again. `root-setup undo` removes
# all of it.
#
# What this changes about safety: polkit cannot tell which program of an account asks. Any
# program that runs as Nadi's account can now start those few units and restart the server,
# which before needed your password. The rule names the units one by one and nothing else: it
# cannot install a package or run a command of its own choosing.
#
# What the checks protect: the package, between this computer and root. sudo is called by its
# full path (/usr/bin/sudo) and the root part runs with a clean environment and a fixed PATH;
# root copies the package only when it is a plain file (no link, no pipe, no device, at most
# 8 MB), opened without following links, and runs it only when its SHA-256 is the one shown
# here. A program that already runs as your account on the server could still watch you type
# the sudo password: root-setup cannot protect an account that is already taken over.

ROOT_FILES="nadi-upgrade.py nadi-upgrade.service nadi-containers.py nadi-containers.service nadi-docker-restart@.service"

# Reads the settings file with the backend's own checks, writes the polkit rule
# (backend/nadi/machine.py polkit_rules) and the package's files into a folder, packs them,
# and prints the package's SHA-256 and what the settings switch on.
IFS= read -r -d '' ROOT_PY <<'PY' || true
import hashlib
import os
import re
import shutil
import sys
import tarfile

config_path, backend, user, mode, folder, here = sys.argv[1:7]
sys.dont_write_bytecode = True
sys.path.insert(0, backend)
from nadi import config, machine

if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
    sys.exit("the account on the server is %r, which root-setup does not use as a name" % user)
try:
    found = config.read_file(config_path)
except config.ConfigError as exc:
    sys.exit(str(exc))
if found is None:
    sys.exit("there is no settings file at %s" % config_path)
watch = found["watch"]
units = machine.system_units(watch)
containers = watch.get("containers")
mach = (watch.get("actions") or {}).get("machine") or {}
bundle = os.path.join(folder, "bundle")
os.makedirs(os.path.join(bundle, "files"))
shutil.copy(os.path.join(folder, "install.sh"), os.path.join(bundle, "install.sh"))
lines = ["USER=" + user, "MODE=" + mode, "UNITS=" + " ".join(units),
         "CONTAINERS=" + ("on" if containers else "off"),
         "CONTAINER_RESTART=" + ("on" if containers and containers.get("restart") else "off"),
         "UPGRADE=" + ("on" if mach.get("upgrade") else "off"),
         "REBOOT=" + ("on" if mach.get("restart") else "off")]
with open(os.path.join(bundle, "settings"), "w") as fh:
    fh.write("\n".join(lines) + "\n")
if mode == "install":
    rules = machine.polkit_rules(user, watch)
    if rules:
        with open(os.path.join(bundle, "50-nadi.rules"), "w") as fh:
            fh.write(rules)
    for name in os.environ["ROOT_FILES"].split():
        source = os.path.join(here, "root", name)
        if os.path.isfile(source):
            shutil.copy(source, os.path.join(bundle, "files", name))
pack = os.path.join(folder, "nadi-root-setup.tar")
with tarfile.open(pack, "w", format=tarfile.USTAR_FORMAT) as tar:
    for dirpath, dirnames, filenames in os.walk(bundle):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            info = tar.gettarinfo(full, os.path.relpath(full, bundle))
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = 0
            info.mode = 0o644
            with open(full, "rb") as fh:
                tar.addfile(info, fh)
with open(pack, "rb") as fh:
    print("SHA=" + hashlib.sha256(fh.read()).hexdigest())
for line in lines:
    print(line)
PY

# Runs as root on the server, from the checked package: install.sh <folder of the package>.
# It reads what to do from the package's `settings` file and from nothing else.
IFS= read -r -d '' ROOT_INSTALL_SH <<'SH' || true
set -euo pipefail
umask 022
d="$1"
LIB=/usr/local/lib/nadi
UNITS_DIR=/etc/systemd/system
RULE=/etc/polkit-1/rules.d/50-nadi.rules
ok()   { printf '  \xe2\x9c\x93 %s\n' "$*"; }
bad()  { printf '  \xe2\x9c\x97 %s\n' "$*"; FAILED=$((FAILED+1)); }
note() { printf '  ! %s\n' "$*"; }
FAILED=0
USER_NAME="" MODE="" UNITS="" CONTAINERS="off" CONTAINER_RESTART="off" UPGRADE="off" REBOOT="off"
while IFS='=' read -r key value; do
  case "$key" in
    USER) USER_NAME="$value" ;;
    MODE) MODE="$value" ;;
    UNITS) UNITS="$value" ;;
    CONTAINERS) CONTAINERS="$value" ;;
    CONTAINER_RESTART) CONTAINER_RESTART="$value" ;;
    UPGRADE) UPGRADE="$value" ;;
    REBOOT) REBOOT="$value" ;;
  esac
done < "$d/settings"
case "$USER_NAME" in ""|-*|*[!a-z0-9_-]*) echo "root-setup: no usable account name" >&2; exit 1 ;; esac
case "$UNITS" in *[!A-Za-z0-9:_.@\ -]*) echo "root-setup: a unit name it cannot use" >&2; exit 1 ;; esac
id "$USER_NAME" >/dev/null 2>&1 || { echo "root-setup: there is no account $USER_NAME here" >&2; exit 1; }

if [ "$MODE" = "undo" ]; then
  systemctl disable --now nadi-containers.service >/dev/null 2>&1 || true
  for f in nadi-upgrade.service nadi-containers.service nadi-docker-restart@.service; do
    rm -f -- "${UNITS_DIR:?}/${f:?}"
  done
  rm -f -- "${RULE:?}"
  rm -rf -- "${LIB:?}" /var/lib/nadi /run/nadi
  systemctl daemon-reload
  systemctl reset-failed 'nadi-*' >/dev/null 2>&1 || true
  ok "the units, the programs in $LIB and the polkit rule are removed"
  ok "/var/lib/nadi and /run/nadi are removed"
  exit 0
fi

# /run/nadi is read through the primary group of Nadi's account: the unit gets that group in
# place of @NADI_GROUP@. Nothing is installed while the placeholder would survive.
if [ -f "$d/files/nadi-containers.service" ]; then
  GROUP_NAME="$(id -gn "$USER_NAME" 2>/dev/null || true)"
  case "$GROUP_NAME" in
    ""|-*|*[!a-z0-9_-]*) echo "root-setup: the primary group of $USER_NAME ($GROUP_NAME) is not a name it can use" >&2; exit 1 ;;
  esac
  sed "s/@NADI_GROUP@/$GROUP_NAME/g" "$d/files/nadi-containers.service" > "$d/nadi-containers.service"
  if grep -q '@NADI_GROUP@' "$d/nadi-containers.service" || ! grep -qx "Group=$GROUP_NAME" "$d/nadi-containers.service"; then
    echo "root-setup: nadi-containers.service still has @NADI_GROUP@ in it. Nothing was installed." >&2
    exit 1
  fi
fi

install -d -o root -g root -m 0755 "$LIB"
for f in nadi-upgrade.py nadi-containers.py; do
  if [ -f "$d/files/$f" ]; then
    install -o root -g root -m 0755 "$d/files/$f" "$LIB/$f"; ok "$LIB/$f"
  else
    rm -f -- "${LIB:?}/${f:?}"
  fi
done
for f in nadi-upgrade.service nadi-containers.service nadi-docker-restart@.service; do
  src="$d/files/$f"
  [ "$f" = "nadi-containers.service" ] && src="$d/nadi-containers.service"
  if [ -f "$d/files/$f" ]; then
    install -o root -g root -m 0644 "$src" "$UNITS_DIR/$f"; ok "$UNITS_DIR/$f"
  else
    rm -f -- "${UNITS_DIR:?}/${f:?}"
  fi
done
if [ -f "$d/files/nadi-containers.service" ]; then
  ok "/run/nadi is read through the group $GROUP_NAME, the primary group of $USER_NAME"
fi

# The rule goes in under another name and is then renamed over the old one, so polkit never
# reads half of it. Its SHA-256 goes beside the programs, where anyone may read it: a normal
# deploy compares it with the rule the settings ask for.
if [ -f "$d/50-nadi.rules" ]; then
  install -d -o root -g root -m 0755 /etc/polkit-1/rules.d
  install -o root -g root -m 0644 "$d/50-nadi.rules" "$RULE.new"
  mv -f -- "$RULE.new" "$RULE"; ok "$RULE"
  granted="$(sha256sum < "$d/50-nadi.rules")"
  granted="${granted%% *}"
  case "$granted" in *[!0-9a-f]*|"") echo "root-setup: could not take the rule's SHA-256" >&2; exit 1 ;; esac
else
  rm -f -- "${RULE:?}"; ok "no polkit rule is needed: none of its settings is on"
  granted="none"
fi
printf '%s\n' "$granted" > "$d/granted.sha256"
install -o root -g root -m 0644 "$d/granted.sha256" "$LIB/granted.sha256.new"
mv -f -- "$LIB/granted.sha256.new" "$LIB/granted.sha256"; ok "$LIB/granted.sha256"

systemctl daemon-reload
if [ "$CONTAINERS" = "on" ] && [ -f "$d/files/nadi-containers.service" ]; then
  systemctl enable --quiet nadi-containers.service
  systemctl restart nadi-containers.service
  ok "nadi-containers.service is enabled and running"
else
  systemctl disable --now nadi-containers.service >/dev/null 2>&1 || true
fi

# The proof: polkit asked, for a process of Nadi's account, about each unit the rule names, and
# about one it does not name. polkit reads a changed rule by itself within a moment.
if ! command -v pkcheck >/dev/null 2>&1 || ! command -v setpriv >/dev/null 2>&1; then
  note "pkcheck or setpriv is missing, so the rule could not be tried"
  exit 0
fi
sleep 2
setpriv --reuid="$USER_NAME" --regid="$(id -g "$USER_NAME")" --init-groups sleep 60 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
sleep 0.5
may() {  # may <action> [unit verb]
  if [ "$#" -gt 1 ]; then
    pkcheck --action-id "$1" --process "$pid" --detail unit "$2" --detail verb "$3" >/dev/null 2>&1
  else
    pkcheck --action-id "$1" --process "$pid" >/dev/null 2>&1
  fi
}
START=org.freedesktop.systemd1.manage-units
for u in $UNITS; do
  if may "$START" "$u" start; then ok "$USER_NAME may start $u"; else bad "$USER_NAME may not start $u"; fi
  if may "$START" "$u" stop; then bad "$USER_NAME may stop $u, which the rule must not allow"; fi
done
if [ "$CONTAINER_RESTART" = "on" ]; then
  if may "$START" "nadi-docker-restart@0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef.service" start; then
    ok "$USER_NAME may restart a container"
  else
    bad "$USER_NAME may not restart a container"
  fi
  if may "$START" "nadi-docker-restart@photo-db.service" start; then bad "a container's name, not its full id, is let through"; fi
fi
if may "$START" "ssh.service" start; then
  bad "$USER_NAME may start ssh.service, which the rule must not allow"
else
  ok "$USER_NAME may not start another unit (tried ssh.service)"
fi
if [ "$REBOOT" = "on" ]; then
  if may org.freedesktop.login1.reboot; then ok "$USER_NAME may restart the server"; else bad "$USER_NAME may not restart the server"; fi
elif may org.freedesktop.login1.reboot; then
  note "$USER_NAME may restart the server through another rule than Nadi's"
fi
[ "$FAILED" -eq 0 ] || exit 1
SH

# The command that runs as root on the server: <package> <its SHA-256>. It copies the package
# where only root can write, checks it, unpacks it there and runs its install.sh. The package is
# opened without following a link, and only a plain file of at most 8 MB is read: a link, a
# pipe or a device is refused before its SHA-256 is even looked at.
IFS= read -r -d '' ROOT_SUDO_SH <<'SH' || true
set -eu
umask 077
d="$(mktemp -d)"
trap 'rm -rf -- "${d:?}"' EXIT
python3 -I -c '
import hashlib, os, stat, sys
src, sha, dst = sys.argv[1:4]
most = 8 * 1024 * 1024
try:
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
except OSError as exc:
    sys.exit("The package on the server could not be opened (%s). Nothing was installed." % exc.strerror)
try:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        sys.exit("The package on the server is not a plain file. Nothing was installed.")
    if st.st_size > most:
        sys.exit("The package on the server is too big. Nothing was installed.")
    chunks, size = [], 0
    while size <= most:
        chunk = os.read(fd, 1 << 16)
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
finally:
    os.close(fd)
data = b"".join(chunks)
if len(data) > most:
    sys.exit("The package on the server is too big. Nothing was installed.")
if hashlib.sha256(data).hexdigest() != sha:
    sys.exit("The package changed on the server after it was sent. Nothing was installed.")
with open(dst, "xb") as fh:
    fh.write(data)
' "$1" "$2" "$d/package.tar"
mkdir "$d/x"
tar -xf "$d/package.tar" -C "$d/x" --no-same-owner --no-same-permissions
bash "$d/x/install.sh" "$d/x"
SH

# How the root part is started on the server: sudo by its full path, then a clean environment
# with a PATH of root's own folders, then bash by its full path.
ROOT_LAUNCH="/usr/bin/sudo -- /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8 /bin/bash -c"

cmd_root_setup() {  # cmd_root_setup install|undo
  local mode="$1" who="" user="" home="" tmp="" out="" key value sha="" units="" containers="" upgrade="" reboot=""
  local package="" remote="" f rc=0
  step "Root setup on $SSH_HOST ($mode)"
  who="$(on_server 'printf "%s\n%s\n" "$(id -un)" "$HOME"')" || die "Cannot reach $SSH_HOST over ssh. Nothing was changed."
  user="$(printf '%s\n' "$who" | sed -n 1p)"
  home="$(printf '%s\n' "$who" | sed -n 2p)"
  case "$user" in ""|-*|*[!a-z0-9_-]*) die "The account on the server ($user) is not a name root-setup can use." ;; esac
  case "$home" in /*) ;; *) die "The home folder on the server ($home) is not a full path." ;; esac
  case "$home" in *[!A-Za-z0-9_./-]*) die "The home folder on the server ($home) has characters root-setup does not use." ;; esac

  tmp="$(mktemp -d "${TMPDIR:-/tmp}/nadi-root.XXXXXX")"
  printf '%s' "$ROOT_INSTALL_SH" > "$tmp/install.sh"
  if ! out="$(ROOT_FILES="$ROOT_FILES" python3 -c "$ROOT_PY" "$CONFIG" "$HERE/backend" "$user" "$mode" "$tmp" "$HERE")"; then
    rm -rf -- "${tmp:?}"
    die "The package could not be made (the reason is on the line above). Nothing was changed."
  fi
  while IFS='=' read -r key value; do
    case "$key" in
      SHA) sha="$value" ;;
      UNITS) units="$value" ;;
      CONTAINERS) containers="$value" ;;
      UPGRADE) upgrade="$value" ;;
      REBOOT) reboot="$value" ;;
    esac
  done <<EOF
$out
EOF
  case "$sha" in *[!0-9a-f]*|"") rm -rf -- "${tmp:?}"; die "The package has no checksum. Nothing was changed." ;; esac

  if [ "$mode" = "install" ]; then
    say "  For the account $user. From the settings:"
    say "    system units it may start:  ${units:-none}"
    say "    containers:                 $containers"
    say "    Install updates:            $upgrade"
    say "    Restart the server:         $reboot"
    for f in $ROOT_FILES; do
      if [ ! -f "$tmp/bundle/files/$f" ]; then note "root/$f is not beside this script: it is not installed"; fi
    done
  else
    say "  Removes the root helper of the account $user: the units, the programs, the polkit rule,"
    say "  /var/lib/nadi and /run/nadi."
  fi
  step "Every file, as it will run as root"
  for f in "$tmp/bundle/settings" "$tmp/bundle/50-nadi.rules" "$tmp/bundle/files/"* "$tmp/bundle/install.sh"; do
    [ -f "$f" ] || continue
    say ""
    say "----- ${f#"$tmp/bundle/"}"
    cat "$f"
  done

  # The script travels as base64, which any login shell passes on untouched, and is turned back
  # into text on the server before sudo starts. The package's path has only plain characters.
  package="$home/$REMOTE_DIR/nadi-root-setup.tar"
  remote="$ROOT_LAUNCH \"\$(printf '%s' $(printf '%s' "$ROOT_SUDO_SH" | base64 | tr -d '\n') | /usr/bin/base64 -d)\" nadi-root-setup $package $sha"
  step "The one command that runs as root"
  say "  $ROOT_LAUNCH \"<the script below>\" nadi-root-setup $package $sha"
  say ""
  printf '%s' "$ROOT_SUDO_SH" | sed 's/^/    /'
  say ""
  say "  It runs on $SSH_HOST now. Type your password there when sudo asks for it."

  # Like the settings file in a deploy: written under another name, then moved into place.
  if ! ssh "${SSH_OPTS[@]}" "$SSH_HOST" \
      "mkdir -p $REMOTE_DIR && umask 077 && cat > $REMOTE_DIR/nadi-root-setup.tar.new && mv -f $REMOTE_DIR/nadi-root-setup.tar.new $REMOTE_DIR/nadi-root-setup.tar" \
      < "$tmp/nadi-root-setup.tar"; then
    rm -rf -- "${tmp:?}"
    die "Could not copy the package to $SSH_HOST. Nothing was changed."
  fi
  rm -rf -- "${tmp:?}"
  ssh -t "${SSH_OPTS[@]}" "$SSH_HOST" "$remote" || rc=$?
  on_server 'rm -f -- "${HOME:?}/${1:?}/nadi-root-setup.tar"' "$REMOTE_DIR" || true
  if [ "$rc" -ne 0 ]; then die "The root setup did not finish (exit $rc). The lines above say where it stopped."; fi
  if [ "$mode" = "install" ]; then
    step "The root helper is installed"
    say "  Run it again after you change [actions.machine], [containers] or a job's run = true."
    say "  ./deploy.sh root-setup undo  removes it."
  else
    step "The root helper is removed"
  fi
}

# ---------------------------------------------------------------- does the server allow what the settings ask?

# The rule the settings ask for, for the account <user>: its SHA-256, or "none" when no rule is
# needed. The same text root-setup would install (backend/nadi/machine.py polkit_rules).
IFS= read -r -d '' GRANTED_PY <<'PY' || true
import hashlib
import sys

config_path, backend, user = sys.argv[1:4]
sys.dont_write_bytecode = True
sys.path.insert(0, backend)
from nadi import config, machine

rules = machine.polkit_rules(user, config.read_file(config_path)["watch"])
print(hashlib.sha256(rules.encode("utf-8")).hexdigest() if rules else "none")
PY

GRANTED_FILE=/usr/local/lib/nadi/granted.sha256

# A normal deploy never uses sudo, but it can read what root-setup left: the SHA-256 of the rule
# it installed. When the settings now ask for another rule, the server still allows the old one
# until root-setup runs again, and this says so. A remark, never a failure.
check_granted() {
  local got="" user="" have="" want=""
  got="$(on_server 'id -un; if [ -r "$1" ]; then head -c 80 -- "$1"; echo; else echo missing; fi' "$GRANTED_FILE")" || got=""
  user="$(printf '%s\n' "$got" | sed -n 1p)"
  have="$(printf '%s\n' "$got" | sed -n 2p)"
  case "$user" in ""|-*|*[!a-z0-9_-]*) return 0 ;; esac          # could not ask: the checks above say why
  if [ "$have" = "missing" ]; then
    if [ "$ROOT_ON" = "1" ]; then
      note "the settings ask for buttons or containers that need the root helper, and it is not installed"
      hint "Run  ./deploy.sh root-setup  once (it shows everything first, and asks for your password on the server)."
    fi
    return 0
  fi
  if ! want="$(python3 -c "$GRANTED_PY" "$CONFIG" "$BACKEND_DIR" "$user" 2>/dev/null)" || [ -z "$want" ]; then
    note "could not tell whether the server's polkit rule matches the settings"
    return 0
  fi
  if [ "$have" = "$want" ]; then
    if [ "$want" != "none" ]; then ok "the server allows exactly what the settings ask for (root-setup is up to date)"; fi
    return 0
  fi
  if [ "$want" = "none" ]; then
    note "the server still allows what an older settings file asked for (Run now, Install updates, Restart"
    note "the server or Restart on a container), though these settings switch it off; run ./deploy.sh root-setup"
  else
    note "the server still allows what root-setup installed before, not what these settings ask for;"
    note "run ./deploy.sh root-setup"
  fi
  hint "Until then the polkit rule on the server is the old one. root-setup shows the new one before it asks for your password."
}

usage() {
  sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

main() {
  local cmd="deploy"
  SKIP_TESTS=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      deploy|status|logs|pull|root-setup) cmd="$1" ;;
      undo)
        if [ "$cmd" = "root-setup" ]; then cmd="root-undo"; else cmd="undo"; fi ;;
      --skip-tests)            SKIP_TESTS=1 ;;
      --replace-settings)      REPLACE=1 ;;
      --config)
        [ "$#" -ge 2 ] || die "--config needs the path of your settings file."
        CONFIG="$2"; shift ;;
      --config=*)              CONFIG="${1#--config=}" ;;
      -h|--help|help)          usage; exit 0 ;;
      *)                       usage >&2; die "Unknown argument: $1" ;;
    esac
    shift
  done
  if [ "$REPLACE" -eq 1 ] && [ "$cmd" != "deploy" ]; then die "--replace-settings goes with a deploy only."; fi
  load_settings
  case "$cmd" in
    deploy) cmd_deploy ;;
    pull)   cmd_pull ;;
    status) cmd_status ;;
    logs)   cmd_logs ;;
    undo)   cmd_undo ;;
    root-setup) cmd_root_setup install ;;
    root-undo)  cmd_root_setup undo ;;
  esac
}

# Run only when executed, not when another script sources this file to test its parts.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
