#!/usr/bin/python3 -I
"""Nadi's root helper for Docker (API.md "The root helper's files").

Nadi runs as a normal account and cannot ask Docker: Docker's socket belongs to root. This
small program runs as root, asks the socket, and writes what it learned to a file Nadi reads.
It never runs a command of its own choosing, never reads a request from the network, and
writes one file. Python's standard library only.

Two ways to run it:

    nadi-containers.py watch             every 30 seconds, and at once on SIGUSR1, write
                                         /run/nadi/containers.json (nadi-containers.service)
    nadi-containers.py restart ID        restart one container by its full id (64 hex digits),
                                         only when Docker lists exactly that id right now
                                         (nadi-docker-restart@ID.service)

`--socket` and `--out` point it somewhere else, for the tests.
"""

import calendar
import http.client
import json
import os
import re
import select
import signal
import socket
import sys
import tempfile
import threading
import time
from urllib.parse import quote

SOCKET = "/run/docker.sock"
OUT = "/run/nadi/containers.json"
EVERY_S = 30.0
ASK_S = 5.0                 # Docker must answer a question in this long, or it counts as down
REFRESH_S = 20.0            # one whole refresh (the list and every container's page) must end in this long
STEP_S = 1.0                # the wait between refreshes looks at its flags at least this often
RESTART_S = 75.0            # a restart may take this long (Docker waits 10 s for the program to end)
MAX_CONTAINERS = 100
MAX_BYTES = 256 * 1024
MAX_ANSWER = 16 * 1024 * 1024   # the longest answer read from Docker
IMAGE_MAX = 200             # Nadi cuts it again, to 80
MAX_PORTS = 32

# Docker's own rule for a container's name, and its ids.
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}")
ID_RE = re.compile(r"[0-9a-f]{64}")
STATES = ("created", "running", "paused", "restarting", "removing", "exited", "dead")
HEALTH = ("starting", "healthy", "unhealthy")
POLICIES = ("no", "always", "unless-stopped", "on-failure")
_TIME_RE = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)\Z")


def say(text):
    """One line to stderr, which systemd puts in the journal."""
    try:
        sys.stderr.write("nadi-containers: %s\n" % text)
        sys.stderr.flush()
    except OSError:
        pass


# ---------------------------------------------------------------- Docker's socket

class Down(Exception):
    """Docker's socket is missing, refused, did not answer in time, or answered nonsense."""


class TooLong(Exception):
    """The whole refresh took longer than REFRESH_S: it is given up, and the old file stays."""


def _left(deadline):
    """The time a question may take: ASK_S, or what is left of the refresh. TooLong when nothing is."""
    if deadline is None:
        return ASK_S
    left = deadline - time.monotonic()
    if left <= 0:
        raise TooLong()
    return min(ASK_S, left)


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


def ask(path, method, url, timeout=None):
    """One request to Docker's API over its socket: (status, parsed JSON or None)."""
    conn = _UnixConnection(path, ASK_S if timeout is None else timeout)
    try:
        conn.request(method, url, headers={"Host": "docker"})
        resp = conn.getresponse()
        body = resp.read(MAX_ANSWER + 1)
        status = resp.status
    except (OSError, http.client.HTTPException) as exc:
        raise Down(type(exc).__name__)
    finally:
        conn.close()
    if len(body) > MAX_ANSWER:
        raise Down("answer too long")
    if not body:
        return status, None
    try:
        return status, json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Down("not JSON")


# ---------------------------------------------------------------- Docker's JSON -> the file

def unix_time(text):
    """Docker's RFC 3339 time ("2026-12-17T08:30:00.123456789Z") -> Unix seconds.
    Docker's zero time (year 1) and anything odd -> None."""
    if not isinstance(text, str):
        return None
    m = _TIME_RE.match(text.strip())
    if not m:
        return None
    year, month, day, hour, minute, sec = (int(m.group(i)) for i in range(1, 7))
    if year < 1971:
        return None
    try:
        ts = calendar.timegm((year, month, day, hour, minute, sec, 0, 0, 0))
    except (ValueError, OverflowError):
        return None
    if m.group(7):
        ts += int(m.group(7)[:6].ljust(6, "0")) / 1e6
    zone = m.group(8)
    if zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        ts -= sign * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
    return round(float(ts), 1)


def name_of(listed):
    """The container's name from `GET /containers/json`: the one of `Names` without a second slash."""
    for name in listed.get("Names") or []:
        if isinstance(name, str) and name.startswith("/") and "/" not in name[1:]:
            return name[1:]
    return None


def published_ports(listed):
    """The TCP ports a container publishes on the server, unique and sorted."""
    ports = set()
    for port in listed.get("Ports") or []:
        if not isinstance(port, dict) or port.get("Type", "tcp") != "tcp":
            continue
        public = port.get("PublicPort")
        if isinstance(public, int) and not isinstance(public, bool) and 0 < public < 65536:
            ports.add(public)
    return sorted(ports)[:MAX_PORTS]


def tidy(text, limit):
    if not isinstance(text, str):
        return ""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())[:limit]


def container(listed, inspected):
    """One container for the file, from its row of the list and its own page. None when its id
    or name breaks the rules (Nadi would skip it anyway)."""
    cid = listed.get("Id")
    name = name_of(listed)
    if not isinstance(cid, str) or not ID_RE.fullmatch(cid) or not name or not NAME_RE.fullmatch(name):
        return None
    inspected = inspected if isinstance(inspected, dict) else {}
    st = inspected.get("State") if isinstance(inspected.get("State"), dict) else {}
    state = st.get("Status") or listed.get("State")
    if state not in STATES:
        return None
    health = st.get("Health") if isinstance(st.get("Health"), dict) else {}
    host = inspected.get("HostConfig") if isinstance(inspected.get("HostConfig"), dict) else {}
    policy = host.get("RestartPolicy") if isinstance(host.get("RestartPolicy"), dict) else {}
    restarts = inspected.get("RestartCount")
    created = listed.get("Created")
    if not isinstance(created, (int, float)) or isinstance(created, bool) or created <= 0:
        created = unix_time(inspected.get("Created"))
    return {
        "id": cid,
        "name": name,
        "image": tidy(listed.get("Image") or (inspected.get("Config") or {}).get("Image"), IMAGE_MAX),
        "state": state,
        "health": health.get("Status") if health.get("Status") in HEALTH else None,
        "created": round(float(created), 1) if created else None,
        "started": unix_time(st.get("StartedAt")),
        "finished": unix_time(st.get("FinishedAt")),
        "restarts": restarts if isinstance(restarts, int) and not isinstance(restarts, bool) and restarts >= 0 else 0,
        "policy": policy.get("Name") if policy.get("Name") in POLICIES else "no",
        "ports": published_ports(listed),
    }


def listing(sock, deadline=None):
    """`GET /containers/json?all=1`: the rows Docker lists, each a dict."""
    status, rows = ask(sock, "GET", "/containers/json?all=1", timeout=_left(deadline))
    if status != 200 or not isinstance(rows, list):
        raise Down("list: status %s" % status)
    return [row for row in rows if isinstance(row, dict)]


def read_docker(sock, deadline=None):
    """Every container (at most 100, by name) as the file has them. Raises Down, and TooLong
    once the monotonic `deadline` has passed."""
    rows = []
    for row in listing(sock, deadline):
        name = name_of(row)
        cid = row.get("Id")
        if name and NAME_RE.fullmatch(name) and isinstance(cid, str) and ID_RE.fullmatch(cid):
            rows.append((name, row))
    rows.sort(key=lambda pair: pair[0])
    out = []
    for _name, row in rows[:MAX_CONTAINERS]:
        status, inspected = ask(sock, "GET", "/containers/%s/json" % row["Id"], timeout=_left(deadline))
        if status == 404:
            continue                    # it went between the two questions
        if status != 200:
            raise Down("inspect: status %s" % status)
        item = container(row, inspected)
        if item is not None:
            out.append(item)
    _left(deadline)                     # an answer that came after the deadline is not used either
    return out


def document(sock, now=None, deadline=None):
    """What the file says now, as a dict. Raises TooLong when the refresh ran past `deadline`
    (monotonic): then nothing is written, and the old file's age says how old it is."""
    now = time.time() if now is None else now
    try:
        items = read_docker(sock, deadline)
        docker = "ok"
    except Down as exc:
        if deadline is not None and time.monotonic() >= deadline:
            raise TooLong()
        say("Docker is not answering (%s)" % exc)
        items, docker = [], "down"
    return {"version": 1, "ts": round(now, 1), "docker": docker, "containers": items}


def encode(doc):
    """The file's bytes, at most 256 KB: containers are left off the end until it fits."""
    doc = dict(doc)
    items = list(doc["containers"])
    while True:
        doc["containers"] = items
        data = json.dumps(doc, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        if len(data) <= MAX_BYTES or not items:
            return data
        items = items[:-1]


def write_atomic(path, data):
    """Write to a new file in the same folder and rename it over the old one, so a reader
    never sees half of it. 0640: root and the group of Nadi's account (the unit's Group=)."""
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".containers-", dir=folder)
    try:
        os.fchmod(fd, 0o640)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_once(sock, out, limit=None):
    """One refresh: ask Docker and write the file. A refresh that takes longer than `limit`
    seconds (REFRESH_S) is given up, and the file it would have replaced stays as it was."""
    deadline = time.monotonic() + (REFRESH_S if limit is None else limit)
    try:
        data = encode(document(sock, deadline=deadline))
    except TooLong:
        say("Docker took longer than %d seconds to answer; the file was not written" % (
            REFRESH_S if limit is None else limit))
        return False
    try:
        write_atomic(out, data)
    except OSError as exc:
        say("could not write %s (%s)" % (out, type(exc).__name__))
        return False
    return True


def watch(sock, out, every=EVERY_S, stop=None):
    """Write the file now, then every `every` seconds, and at once on SIGUSR1.

    The signal handlers only set a flag: nothing that takes a lock runs inside a handler. The
    kernel's signal also wakes the wait at once, through a socket pair that Python writes a byte
    to whenever a signal comes (signal.set_wakeup_fd). The wait looks at its flags at least once
    a second besides. `stop` lets a test end it from another thread."""
    stop = stop or threading.Event()
    flags = {"stop": False, "poke": False}
    main = threading.current_thread() is threading.main_thread()
    wake_r, wake_w = socket.socketpair()
    wake_r.setblocking(False)
    wake_w.setblocking(False)
    old = None
    if main:
        old = {sig: signal.getsignal(sig) for sig in (signal.SIGUSR1, signal.SIGTERM)}
        signal.signal(signal.SIGUSR1, lambda *_a: flags.__setitem__("poke", True))
        signal.signal(signal.SIGTERM, lambda *_a: flags.__setitem__("stop", True))
        old_fd = signal.set_wakeup_fd(wake_w.fileno(), warn_on_full_buffer=False)

    def done():
        return flags["stop"] or stop.is_set()

    try:
        while not done():
            flags["poke"] = False
            write_once(sock, out)
            until = time.monotonic() + every
            while not done() and not flags["poke"]:
                left = until - time.monotonic()
                if left <= 0:
                    break
                try:
                    select.select([wake_r], [], [], min(left, STEP_S))
                    while wake_r.recv(256):
                        pass
                except (BlockingIOError, InterruptedError):
                    pass
    finally:
        if main:
            signal.set_wakeup_fd(old_fd)
            for sig, handler in old.items():
                signal.signal(sig, handler)
        wake_r.close()
        wake_w.close()
    return 0


# ---------------------------------------------------------------- restart one

def restart(sock, cid, timeout=None):
    """Restart the container whose full id is `cid`: 0 when Docker did it, 1 when not. The id
    must be 64 hex digits and Docker must list exactly that container right now; a name, a
    short id or a container that has gone is refused. Nadi sends the id it read from the file,
    so a container made since under the same name is never the one restarted."""
    if not isinstance(cid, str) or not ID_RE.fullmatch(cid):
        say("refused: not a container's full id")
        return 1
    try:
        rows = listing(sock)
    except Down as exc:
        say("refused: Docker is not answering (%s)" % exc)
        return 1
    found = [row for row in rows if row.get("Id") == cid]
    if len(found) != 1:
        say("refused: Docker lists no container with the id %s" % cid[:12])
        return 1
    name = name_of(found[0]) or cid[:12]
    name = name if NAME_RE.fullmatch(name) else cid[:12]
    try:
        status, answer = ask(sock, "POST", "/containers/%s/restart?t=10" % quote(cid),
                             timeout=RESTART_S if timeout is None else timeout)
    except Down as exc:
        say("restarting %s failed (%s)" % (name, exc))
        return 1
    if status != 204:
        why = answer.get("message") if isinstance(answer, dict) else None
        say("restarting %s failed (status %s: %s)" % (name, status, tidy(why, 200) or "no reason given"))
        return 1
    say("%s was restarted" % name)
    return 0


def main(argv):
    args = list(argv)
    sock, out = SOCKET, OUT
    rest = []
    while args:
        arg = args.pop(0)
        if arg == "--socket" and args:
            sock = args.pop(0)
        elif arg == "--out" and args:
            out = args.pop(0)
        else:
            rest.append(arg)
    if rest == ["watch"]:
        return watch(sock, out)
    if len(rest) == 2 and rest[0] == "restart":
        return restart(sock, rest[1])
    say("usage: nadi-containers.py [--socket PATH] [--out FILE] watch | restart ID")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
