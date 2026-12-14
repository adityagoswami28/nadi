#!/usr/bin/env bash
# deploy.sh: put Nadi on your server, check it, or take it off again.
# Run it on your own computer, not on the server. It reaches the server over ssh,
# never uses sudo, and can be run as often as you like.
#
#   ./deploy.sh                    deploy (same as "deploy")
#   ./deploy.sh deploy --skip-tests
#   ./deploy.sh status             is it running, how much it uses, who can reach it
#   ./deploy.sh logs               its last 80 log lines
#   ./deploy.sh undo               remove it from the server (keeps its history)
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
# Three decisions worth knowing:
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

SSH_OPTS=(-o ConnectTimeout=10)
FAILED=0
EXPOSED=0

# ---------------------------------------------------------------- small helpers

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
ok()   { printf '  \xe2\x9c\x93 %s\n' "$*"; }
bad()  { printf '  \xe2\x9c\x97 %s\n' "$*"; FAILED=1; }
note() { printf '  ! %s\n' "$*"; }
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


try:
    found = config.read_file(path)
except config.ConfigError as exc:
    sys.exit(str(exc))
if found is None:
    sys.exit("there is no settings file at %s" % path)

server, deploy = found["server"], found["deploy"]
known = ("ssh_host", "check", "name", "closed")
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
PY

load_settings() {
  local out="" key value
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

# 3. From this computer, at every [deploy] closed address. These must NOT answer.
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

# 4. The same thing seen from the server: which addresses is the port bound to?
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

step_sync() {
  step "Copying to $SSH_HOST:~/$REMOTE_DIR"
  on_server 'true' || die "Cannot reach $SSH_HOST over ssh. Is the network (or Tailscale) up? Nothing was changed."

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
  # to read that. It is written under another name first and then moved into place, so
  # Nadi can never start on half a file.
  ssh "${SSH_OPTS[@]}" "$SSH_HOST" \
    "umask 077 && cat > $REMOTE_DIR/nadi.toml.new && chmod 600 $REMOTE_DIR/nadi.toml.new && mv -f $REMOTE_DIR/nadi.toml.new $REMOTE_DIR/nadi.toml" \
    < "$CONFIG" || die "Could not write the settings file on the server. The service was not restarted."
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
  else
    check_remote 1          # it is not even up locally: no point waiting
  fi
  check_closed
  check_listeners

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

cmd_deploy() {
  step_check_files
  step_tests
  step_sync
  step_install_unit
  step_verify

  if [ "$FAILED" -ne 0 ]; then
    show_journal_tail
    die "Deploy finished with problems (the lines marked above)."
  fi

  step "Nadi is up. Open it"
  if [ -n "$NAME" ]; then
    say "  http://$NAME:$PORT"
  fi
  if [ -n "$CHECK" ]; then
    say "  http://$(url_host "$CHECK"):$PORT     (the address itself, for devices where a name does not resolve)"
  fi
  say "  It listens only on: $BIND"
  say "  Anything that cannot reach one of those addresses cannot open it, on purpose."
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
      echo "  settings:   ~/$dir/nadi.toml"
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
  check_closed
  check_listeners
  if [ "$FAILED" -ne 0 ]; then exit 1; fi
}

cmd_logs() {
  # Your own user's journal needs no extra rights, so plain ssh is enough.
  on_server 'journalctl --user -u "$1" -n 80 --no-pager' "$UNIT"
}

cmd_undo() {
  step "Removing Nadi from $SSH_HOST"
  on_server '
    set -u
    cd "$HOME"
    systemctl --user stop "$1" 2>/dev/null || true
    systemctl --user disable --quiet "$1" 2>/dev/null || true
    rm -f -- "$3/$1"
    systemctl --user daemon-reload
    systemctl --user reset-failed "$1" 2>/dev/null || true
    rm -rf -- "$2/backend" "$2/web"
    rm -f -- "$2/nadi.toml" "$2/nadi.toml.new"' "$UNIT" "$REMOTE_DIR" "$UNIT_DIR"
  ok "service stopped and disabled, unit file removed"
  ok "~/$REMOTE_DIR/backend, ~/$REMOTE_DIR/web and ~/$REMOTE_DIR/nadi.toml removed"
  if [ -n "$(on_server 'ss -ltnH "sport = :$1"' "$PORT" || true)" ]; then
    bad "something is still listening on port $PORT on the server"
  else
    ok "nothing listens on port $PORT any more"
  fi
  say ""
  say "  Kept: ~/$REMOTE_DIR/data (Nadi's history). A new deploy picks it up again."
  say "  To delete that too (cannot be undone):"
  say "    ssh $SSH_HOST 'rm -rf ~/$REMOTE_DIR'"
  if [ "$FAILED" -ne 0 ]; then exit 1; fi
}

usage() {
  sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

main() {
  local cmd="deploy"
  SKIP_TESTS=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      deploy|status|logs|undo) cmd="$1" ;;
      --skip-tests)            SKIP_TESTS=1 ;;
      --config)
        [ "$#" -ge 2 ] || die "--config needs the path of your settings file."
        CONFIG="$2"; shift ;;
      --config=*)              CONFIG="${1#--config=}" ;;
      -h|--help|help)          usage; exit 0 ;;
      *)                       usage >&2; die "Unknown argument: $1" ;;
    esac
    shift
  done
  load_settings
  case "$cmd" in
    deploy) cmd_deploy ;;
    status) cmd_status ;;
    logs)   cmd_logs ;;
    undo)   cmd_undo ;;
  esac
}

# Run only when executed, not when another script sources this file to test its parts.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi
