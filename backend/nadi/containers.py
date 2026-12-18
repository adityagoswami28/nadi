"""Docker's containers (API.md "Containers"): the list, their memory, trouble, and Restart.

Nadi cannot ask Docker: its socket belongs to root. A small root helper
(root/nadi-containers.py) asks it every 30 seconds and writes /run/nadi/containers.json.
Nadi reads that file in its 30 second doors check (App._task_doors), through NADI_ROOT so the
tests can point it at a fixture. Memory comes from the container's own cgroup, which any
account may read.

What is decided here:
- the state of the file: ok, stale (older than 90 seconds), missing, unreadable, docker-down;
  off without `[containers]`;
- which containers are listed: seen in two files in a row (a `docker run --rm` that came and
  went is not), an ended one without a restart policy for 24 hours, at most 32;
- whether one is trouble (`ok: false`): its policy says it should run and it does not, or it
  restarted 3 times in 10 minutes. rules.py turns that into the issue `container.<name>`.
  Nothing is judged from a file that is not fresh;
- the Restart button: `systemctl start nadi-docker-restart@<id>.service`, by the container's full
  64-character id from Nadi's own list (never the name), one press at a time.

Names and images are someone else's text: a name must match Docker's rule or the container is
skipped, an image is made one line and cut. Neither is ever used as a command or a path. The
instance of Nadi's own root unit is the id the helper's file gives for that name, 64 hex digits.
"""

import json
import math
import threading
import time

from . import slow
from .config import CONTAINER_NAME_RE
from .util import log, log_once

FILE = "/run/nadi/containers.json"
FILE_MAX = 256 * 1024
FILE_FORMAT = 1
STALE_S = 90.0                # a file older than this is not believed any more
LIST_MAX = 32                 # rows in the snapshot
READ_MAX = 100                # containers taken from the file
ENDED_KEEP_S = 86400.0        # an ended container without a policy stays listed this long
LOOP_WINDOW_S = 600.0         # "restarted 3 times in 10 minutes"
LOOP_COUNT = 3
SEEN_OLD_S = 60.0             # on Nadi's first file, a container made this long before counts as seen twice
IMAGE_MAX = 80
PORTS_MAX = 16
PORTS_KEEP_S = 600.0          # Docker names no ports while a container restarts: for its Open link, the old ones stay this long
RESTART_S = 60                # how long Nadi waits for the root unit
FRESH_WAIT_S = 5.0            # after a restart, how long Nadi waits for the helper's new file
FRESH_STEP_S = 0.25
ACT_WAIT_S = 3.0              # a second press waits this long for the first one
UNIT = "nadi-docker-restart@%s.service"      # filled with the container's full id, never its name

STATES = ("created", "running", "paused", "restarting", "removing", "exited", "dead")
HEALTH = ("starting", "healthy", "unhealthy")
POLICIES = ("no", "always", "unless-stopped", "on-failure")
SHOULD_RUN = ("always", "unless-stopped", "on-failure")
ENDED = ("exited", "dead")
RESTARTABLE = ("running", "restarting", "exited", "created")
_HEX = frozenset("0123456789abcdef")

# The container's memory, by Docker's cgroup driver: systemd or cgroupfs, cgroup v2 or v1.
_CGROUP_MEMORY = (
    "/sys/fs/cgroup/system.slice/docker-%s.scope/memory.current",
    "/sys/fs/cgroup/docker/%s/memory.current",
    "/sys/fs/cgroup/memory/system.slice/docker-%s.scope/memory.usage_in_bytes",
    "/sys/fs/cgroup/memory/docker/%s/memory.usage_in_bytes",
)

# What systemctl says when polkit, or a missing root unit, is the reason it refused.
_NO_PERMISSION = ("access denied", "interactive authentication required", "not authorized",
                  "authentication is required", "permission denied", "not found", "does not exist",
                  "no such file")

_SAY = {
    "bad-request": "Nadi could not read that request.",
    "not-enabled": "Containers cannot be restarted from this Nadi. It is switched on in the settings file.",
    "no-such-container": "No container of that name is listed now.",
    "not-offered": "It cannot be restarted now.",
    "busy": "Another press is still under way. Try again in a moment.",
    "no-permission": ("The server does not let Nadi restart containers yet. "
                      "Run ./deploy.sh root-setup on your computer to allow it."),
    "failed": "Docker did not restart it. Nadi's log on the server says why.",
    "slow": "It took longer than a minute. Look again in a moment.",
}

EMPTY = {"state": "off", "ts": None, "more": 0, "items": []}


def tidy(text, limit):
    """Someone else's text, made fit to show: one line, nothing unseen, not too long."""
    if not isinstance(text, str):
        return ""
    text = text.replace("\u2014", "-").replace("\u2013", "-")
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())[:limit].strip()


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _when(value):
    value = _number(value)
    return round(value, 1) if value is not None and value > 0 else None


def _is_id(value):
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def parse(data):
    """The helper's file (bytes) -> {"ts", "docker", "containers": [...]}, or None when it is not
    in the format API.md gives. A container whose id or name breaks the rules is skipped."""
    if data is None or len(data) > FILE_MAX:
        return None
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(doc, dict) or doc.get("version") != FILE_FORMAT or isinstance(doc.get("version"), bool):
        return None
    ts = _number(doc.get("ts"))
    rows = doc.get("containers")
    if ts is None or doc.get("docker") not in ("ok", "down") or not isinstance(rows, list):
        return None
    out = []
    seen = set()
    for row in rows[:READ_MAX]:
        if not isinstance(row, dict):
            continue
        cid, name = row.get("id"), row.get("name")
        if not _is_id(cid) or not isinstance(name, str) or not CONTAINER_NAME_RE.fullmatch(name):
            continue
        if name in seen or row.get("state") not in STATES:
            continue
        seen.add(name)
        restarts = row.get("restarts")
        ports = row.get("ports") if isinstance(row.get("ports"), list) else []
        out.append({
            "id": cid,
            "name": name,
            "image": tidy(row.get("image"), IMAGE_MAX),
            "state": row["state"],
            "health": row.get("health") if row.get("health") in HEALTH else None,
            "created": _when(row.get("created")),
            "started": _when(row.get("started")),
            "finished": _when(row.get("finished")),
            "restarts": restarts if isinstance(restarts, int) and not isinstance(restarts, bool)
            and restarts >= 0 else 0,
            "policy": row.get("policy") if row.get("policy") in POLICIES else "no",
            "ports": sorted({p for p in ports if isinstance(p, int) and not isinstance(p, bool)
                             and 0 < p < 65536})[:PORTS_MAX],
        })
    return {"ts": round(ts, 1), "docker": doc["docker"], "containers": out}


def read_file(root):
    """("ok", parsed) | ("missing", None) | ("unreadable", None)."""
    try:
        with open(root.p(FILE), "rb") as fh:
            data = fh.read(FILE_MAX + 1)
    except FileNotFoundError:
        return "missing", None
    except NotADirectoryError:
        return "missing", None
    except OSError:
        return "unreadable", None
    parsed = parse(data)
    return ("unreadable", None) if parsed is None else ("ok", parsed)


def memory(root, cid):
    """Bytes in use by the container, from its cgroup. None when it cannot be found."""
    for path in _CGROUP_MEMORY:
        value = root.int(path % cid)
        if value is not None and value >= 0:
            return value
    return None


def since_of(c):
    """When it started (running, paused, restarting) or ended (exited, dead), else None."""
    if c["state"] in ("running", "paused", "restarting"):
        return c["started"]
    if c["state"] in ENDED:
        return c["finished"]
    return None


def refused_by_polkit(text):
    text = (text or "").lower()
    return any(word in text for word in _NO_PERMISSION)


class Containers:
    """The Containers section, and its Restart button. One per App."""

    def __init__(self, settings, actions_on, root, store=None, on_event=None, run=None, acting=None,
                 open_for=None, clock=None, sleep=None):
        """`settings` is the checked `[containers]` table (None: off). `actions_on` says whether
        `[actions]` lets anyone press at all. `acting` is the lock every button shares (one press at
        a time). `open_for(port)` gives a published port's link (API.md "Open") or None; without
        it, no container has a link. `run`, `clock` and `sleep` are there for the tests."""
        self.settings = settings
        self.enabled = settings is not None
        self.can_restart = bool(self.enabled and settings.get("restart") and actions_on)
        self.what = dict((settings or {}).get("what") or {})
        self.root = root
        self.store = store
        self.on_event = on_event
        self.run = run or slow.run
        self.acting = acting or threading.Lock()
        self.open_for = open_for
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.mono = time.monotonic
        self._lock = threading.Lock()         # guards what is below; never held while a program runs
        self._reading = threading.Lock()      # one read of the file at a time
        self._state = "off" if not self.enabled else "missing"
        self._ts = None
        self._rows = []                       # every container listed, in order, before the cut to 32
        self._file_ts = None                  # the `ts` of the last file taken in
        self._first = True                    # no file taken in yet
        self._before = frozenset()            # ids in the last file taken in
        self._seen = frozenset()              # ids that file let be listed (seen in two files in a row)
        self._counts = {}                     # id -> [(file ts, restart count)], the last 10 minutes
        self._judged = {}                     # name -> ok, as last judged from a fresh file
        self._doubts = set()                  # ids seen running, then not, once: looked at again next file
        self._ports_seen = {}                 # id -> (file ts, ports), when it last published any
        self._open_ports = {}                 # id -> the ports its Open link may come from (_note_ports)
        self._pressing = None                 # the name being restarted

    # ---- reading the file

    def refresh(self):
        """Read the helper's file again. Called by the doors check every 30 seconds, and after a press."""
        if not self.enabled:
            return
        with self._reading:
            self._take(*read_file(self.root))

    def _take(self, status, doc):
        now = self.clock()
        if status != "ok":
            with self._lock:
                self._state, self._ts, self._rows = status, None, []
            return
        if doc["docker"] == "down":
            with self._lock:
                self._state, self._ts, self._rows = "docker-down", doc["ts"], []
            return
        fresh = now - doc["ts"] <= STALE_S
        new = doc["ts"] != self._file_ts
        if not new and self._state in ("ok", "stale"):
            with self._lock:                  # the same file as last time: only its age changed
                self._state = "ok" if fresh else "stale"
            self._refresh_memory()
            return
        found = doc["containers"]
        ids = frozenset(c["id"] for c in found)
        if not new:
            seen = self._seen                 # the same file again (after a gap): the same answer
        elif self._first:
            # Nothing was seen before Nadi started: what was made a while ago counts as seen twice.
            seen = {c["id"] for c in found if c["created"] is not None and c["created"] <= doc["ts"] - SEEN_OLD_S}
        else:
            seen = self._before
        if new:
            self._note_counts(found, doc["ts"])
            self._note_ports(found, doc["ts"])
            self._before = ids
            self._seen = frozenset(seen)
            self._first = False
            self._file_ts = doc["ts"]
        rows = []
        for c in found:
            if c["id"] not in seen:
                continue                      # seen in one file only so far
            if c["policy"] not in SHOULD_RUN and c["state"] in ENDED:
                ended = c["finished"] or c["created"]
                if ended is not None and doc["ts"] - ended > ENDED_KEEP_S:
                    continue                  # ended more than a day ago, and nothing should start it
            rows.append(c)
        judged = {}
        for c in rows:
            if fresh and new:
                judged[c["name"]] = self._judge(c, doc["ts"])
            else:
                judged[c["name"]] = self._judged.get(c["name"], True)
        if fresh and new:
            self._doubts &= ids
            self._judged = judged
        items = [self._item(c, judged[c["name"]]) for c in rows]
        items.sort(key=lambda i: (i["ok"], i["state"] != "running", i["name"]))
        with self._lock:
            self._state = "ok" if fresh else "stale"
            self._ts = doc["ts"]
            self._rows = items

    def _note_counts(self, found, ts):
        for c in found:
            seen = self._counts.setdefault(c["id"], [])
            if seen and c["restarts"] < seen[-1][1]:
                seen.clear()                  # Docker counts from 0 again after a start by hand
            seen.append((ts, c["restarts"]))
            while seen and seen[0][0] < ts - LOOP_WINDOW_S:
                seen.pop(0)
        alive = {c["id"] for c in found}
        for cid in list(self._counts):
            if cid not in alive:
                del self._counts[cid]

    def _note_ports(self, found, ts):
        """Which ports belong to which container, for the Open links. A container that names none now
        (it restarts) keeps its last ones for a while, except a port another one publishes by now."""
        taken = {port for c in found for port in c["ports"]}
        seen, out = {}, {}
        for c in found:
            if c["ports"]:
                seen[c["id"]] = (ts, c["ports"])
                out[c["id"]] = c["ports"]
            elif c["id"] in self._ports_seen:
                last, ports = self._ports_seen[c["id"]]
                if 0 <= ts - last <= PORTS_KEEP_S:
                    seen[c["id"]] = (last, ports)
                    out[c["id"]] = [port for port in ports if port not in taken]
        with self._lock:
            self._ports_seen, self._open_ports = seen, out

    def siblings(self, port):
        """The other ports of the container that publishes `port`. [] when none does, when more than
        one does, or when the helper's file is too old to say."""
        with self._lock:
            if self._file_ts is None or self.clock() - self._file_ts > PORTS_KEEP_S:
                return []
            groups = [ports for ports in self._open_ports.values() if port in ports]
        return [other for other in groups[0] if other != port] if len(groups) == 1 else []

    def _link(self, cid):
        """The link of the first of its ports that has one (links.py gives none to a port without a page)."""
        for port in self._open_ports.get(cid, ()) if self.open_for is not None else ():
            try:
                link = self.open_for(port)
            except Exception as exc:  # noqa: BLE001 - a link is a nicety, never the list
                log_once("containers:open", "a container's link failed (%s)" % type(exc).__name__)
                continue
            if link:
                return link
        return None

    def restarts_lately(self, cid):
        """How often Docker started it again within the last 10 minutes of files Nadi read."""
        seen = self._counts.get(cid) or []
        if len(seen) < 2:
            return 0
        return max(0, seen[-1][1] - seen[0][1])

    def _judge(self, c, ts):
        """True when all is well. A container that should run and does not is trouble; one Nadi
        saw running is given a second look first (one file can land inside a restart)."""
        if c["policy"] not in SHOULD_RUN:
            return True
        if c["state"] != "running":
            was = self._judged.get(c["name"])
            if was is True and c["id"] not in self._doubts:
                self._doubts.add(c["id"])
                return True
            self._doubts.discard(c["id"])
            return False
        self._doubts.discard(c["id"])
        return self.restarts_lately(c["id"]) < LOOP_COUNT

    def _item(self, c, ok):
        return {"name": c["name"], "what": self.what.get(c["name"], ""), "image": c["image"],
                "state": c["state"], "health": c["health"], "since": since_of(c), "restarts": c["restarts"],
                "policy": c["policy"], "ports": list(c["ports"]),
                "mem": memory(self.root, c["id"]) if c["state"] in ("running", "paused") else None,
                "ok": ok, "open": None, "can": [], "_id": c["id"]}

    def _refresh_memory(self):
        with self._lock:
            rows = [dict(r) for r in self._rows]
        for r in rows:
            r["mem"] = memory(self.root, r["_id"]) if r["state"] in ("running", "paused") else None
        with self._lock:
            if [r["_id"] for r in self._rows] == [r["_id"] for r in rows]:
                self._rows = rows

    # ---- the snapshot

    def _can(self, row):
        if (self.can_restart and self._state == "ok" and row["state"] in RESTARTABLE
                and self._pressing is None):
            return ["restart"]
        return []

    def _public(self, row):
        out = {k: v for k, v in row.items() if not k.startswith("_")}
        out["open"] = self._link(row["_id"])      # asked now: the links may be newer than the helper's file
        out["can"] = self._can(row)
        return out

    def view(self):
        """`containers` of the snapshot."""
        if not self.enabled:
            return dict(EMPTY)
        with self._lock:
            items = [self._public(r) for r in self._rows[:LIST_MAX]]
            return {"state": self._state, "ts": self._ts, "more": max(0, len(self._rows) - LIST_MAX),
                    "items": items}

    def find(self, name):
        with self._lock:
            for row in self._rows:
                if row["name"] == name:
                    return self._public(row)
        return None

    def id_of(self, name):
        """The full id (64 hex digits) Nadi's own list has for the name, or None."""
        with self._lock:
            for row in self._rows:
                if row["name"] == name and _is_id(row.get("_id")):
                    return row["_id"]
        return None

    # ---- the button

    def act(self, name, do, who):
        """Restart the container `name`. Returns (http_status, body) as in API.md "Containers".
        The name is only compared with Nadi's own list, read again now. What reaches the command
        line is the full id that list has for it, as the instance of Nadi's own root unit."""
        if not self.can_restart:
            return _answer(503, "not-enabled")
        if do != "restart":
            return _answer(400, "bad-request")
        if not isinstance(name, str) or not CONTAINER_NAME_RE.fullmatch(name):
            return _answer(404, "no-such-container")
        self.refresh()
        item = self.find(name)
        cid = self.id_of(name)
        if item is None or cid is None:
            return _answer(404, "no-such-container")
        if "restart" not in item["can"]:
            return _answer(409, "not-offered")
        if not self.acting.acquire(timeout=ACT_WAIT_S):
            return _answer(429, "busy")
        try:
            with self._lock:
                if self._pressing is not None:
                    return _answer(429, "busy")
                self._pressing = name
            return self._restart(name, cid, who)
        finally:
            with self._lock:
                self._pressing = None
            self.acting.release()

    def _restart(self, name, cid, who):
        """Restart by the id, so the root side restarts exactly the container Nadi listed: one
        made since under the same name is not that one, and is refused there."""
        before = self._ts
        res = self.run(["systemctl", "--no-ask-password", "start", "--", UNIT % cid], RESTART_S)
        if res is None:
            log("containers: restarting %s took too long, or systemctl could not run" % name)
            self._journal("%s did not restart" % name, who)
            self._wait_for_file(before)
            return _answer(502, "failed", _SAY["slow"])
        code, _out, err = res
        if code != 0:
            if refused_by_polkit(err):
                log("containers: systemd did not let Nadi restart %s (%s)" % (name, tidy(err, 200)))
                self._journal("%s was not restarted" % name, who)
                return _answer(502, "no-permission")
            log("containers: restarting %s failed (systemctl exit %s: %s)" % (name, code, tidy(err, 200)))
            self._journal("%s did not restart" % name, who)
            self._wait_for_file(before)
            return _answer(502, "failed")
        log("containers: %s was restarted" % name)
        self._journal("%s was restarted" % name, who)
        self._wait_for_file(before)
        return 200, {"ok": True, "container": self.find(name), "say": "%s was restarted." % name}

    def _wait_for_file(self, before):
        """The root unit has the helper write its file again at once: wait for it, briefly."""
        deadline = self.mono() + FRESH_WAIT_S
        while True:
            self.refresh()
            with self._lock:
                now_ts = self._ts
            if (now_ts is not None and now_ts != before) or self.mono() >= deadline:
                return
            self.sleep(FRESH_STEP_S)

    @staticmethod
    def _asker(who):
        who = who if isinstance(who, dict) else {}
        return tidy(who.get("name"), 40) or "Someone"

    def _journal(self, title, who):
        """One journal entry for every press that did something or tried to, with who asked."""
        if self.store is None:
            return
        try:
            self.store.add_event(self.clock(), "info", "action", title,
                                 "%s asked Nadi to restart it." % self._asker(who))
        except Exception as exc:  # noqa: BLE001 - the restart happened either way
            log("the journal entry for a container could not be written (%s)" % type(exc).__name__)
        if self.on_event:
            try:
                self.on_event()
            except Exception:  # noqa: BLE001
                pass


def _answer(status, error, say=None):
    return status, {"ok": False, "error": error, "say": say or _SAY[error]}
