"""Demos: the servers left running for a demo, and a way to stop them.

Off unless the settings file has an `[actions.demos]` table. Then Nadi lists what is
left running inside the folders that table names, and a person in `[actions] allow`
can stop one from the page (API.md "Demos").

This is the one module where Nadi changes the server itself, so every rule here leans
the same way: when in doubt, it is not listed, and what is not listed is never touched.

What a demo is. A process that
- belongs to the account Nadi runs as (all four of its user ids),
- holds a listening TCP socket of that account, and
- has its working folder inside one of the roots.
All of it is read from the kernel (/proc), without running a program: the listening
sockets from /proc/net/tcp and tcp6 (the same read the doors use), the working folder
from /proc/<pid>/cwd, the sockets a process holds from /proc/<pid>/fd.

Unit or process. A demo that is a systemd user service of its own is stopped through
systemd, and can be started again. It counts as one only when its control group is
`<name>.service` under the user's own service manager and every process in that group
runs from inside the same project folder. Anything else is a loose process: a server a
coding agent started sits in the agent's own service, and stopping that unit would stop
the agent. A loose process gets a signal, it alone: never its parent, never a group.

What a request can do. It names an id and one of two words. The id is compared with the
ids of Nadi's own list and nothing else is done with it. The unit's name and the
processes to signal come from that list, which came from the kernel. Right before a
signal the process is looked at once more: same start time (a number can be given to a
new process), same account, still inside the same project, not Nadi, not process 1.

Never listed: Nadi itself and its own unit, whatever holds Nadi's own port, anything
inside a unit named in `never`, a process of another account, a process whose working
folder cannot be read or is outside the roots.

Stopped on purpose. A unit stopped here may also be a service Nadi watches, and then it is
no trouble that it is down. `stopped_by` says so, for exactly the run that was stopped:
systemd gives every run of a unit an id of its own, and the id is remembered with the stop.
A unit that ran again since, however briefly and whoever started it, has another id, and
the old stop says nothing about it. Two times are never compared to find that out.

A folder's name and a unit's description are text someone else chose. They are tidied
(one line, nothing unseen, 60 characters) and only ever shown.

The buttons of a watched service (API.md "Service buttons"). A `[[services]]` entry may
name the buttons it gets. They live here because they share everything that matters with
the demos: one stop or start at a time, the same commands, and the same memory of what was
stopped on purpose. A request names the service's key and one of three words. The unit
comes from the settings file, never from the request, and Nadi's own unit has no buttons.
"""

import errno
import hashlib
import os
import re
import signal
import threading
import time

from . import collect, slow
from .util import ConfigError, log, log_once

STATE_KEY = "demos"             # where the stopped units live in the store's `state` table
MAX_ROOTS = 8
ROOT_MAX = 1024                 # the longest a root may be written
UNIT_MAX = 128                  # the longest unit name Nadi will pass to systemctl
NAME_MAX = 60                   # the longest name shown
MAX_ITEMS = 48                  # the most demos listed at once
MAX_FDS = 4096                  # a process with more open files than this is not looked through
MAX_GROUP = 256                 # nor a unit with more processes than this
MAX_STOPPED = 32                # stopped units remembered
MAX_NAMES = 64                  # unit descriptions kept
KEEP_STOPPED_S = 30 * 86400     # a stopped unit stays listed this long (a watched one longer, see _excuses)
STARTING_S = 60.0               # a unit Nadi started is shown as running this long before it is seen listening
SEEN_S = 900.0                  # an id that was listed is known for this long after it left the list
ACT_WAIT_S = 3.0                # a second press waits this long for the first one
SYSTEMCTL_S = 20                # `systemctl stop` and `start`
ASK_S = 5                       # the short questions to systemctl
TERM_WAIT_S = 5.0               # after SIGTERM
KILL_WAIT_S = 2.0               # after SIGKILL
STEP_S = 0.1                    # how often a stopping process is looked at
SETTLE_S = 1.5                  # a service that was started is looked at again after this long
SEEN_WAIT_S = 4.0               # after a start, how long to wait for the unit to listen
GOING_S = 180.0                 # a stop systemd had not finished when Nadi stopped waiting is watched this long
MAX_PROGRAMS = 4                # program names shown on one row
PROGRAM_MAX = 24                # the longest of them
SEEN_STEP_S = 0.4
CGROUP_FS = "/sys/fs/cgroup"

EMPTY = {"ts": None, "items": []}

_KEYS = ("roots", "never")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# A unit name Nadi is willing to hand to systemctl: plain letters, digits and `: _ . @ -`,
# ending in `.service`. Always used with fullmatch: `$` alone would let a line end through.
_UNIT_RE = re.compile(r"[A-Za-z0-9:_.@\-]{1,120}\.service")
_SOCKET_RE = re.compile(r"socket:\[([0-9]{1,20})\]")
_RUN_RE = re.compile(r"[0-9a-f]{32}")             # systemd's id of one run of a unit (InvocationID)
_STOPPED_STATES = ("inactive", "failed")
_RUNNING_STATES = ("active", "reloading")

_SAY = {
    "bad-request": "Nadi could not read that request.",
    "not-enabled": "This Nadi lists no demos. They are switched on in the settings file.",
    "no-such-demo": "That is not in the list any more.",
    "cannot-start": "Nadi can only start a service again. This one was started by hand.",
    "busy": "Nadi is still stopping or starting something else. Try again in a moment.",
    "failed": "That did not work. Nadi's log on the server says why.",
    "changed": "It changed since Nadi last looked, so nothing was stopped. Press Stop again.",
}
_NOT_STOPPED = "It did not stop. Nadi's log on the server says why."
_NOT_STARTED = "It did not start. Nadi's log on the server says why."
_CAME_BACK = "It stopped and came back. Something on the server starts it again."
_SAY_SERVICE = {
    "not-enabled": "No service has buttons on this Nadi. They are switched on in the settings file.",
    "no-such-service": "Nadi does not watch a service of that name.",
    "not-offered": "That button is not switched on for this service.",
    "not-running": "It is not running, so there is nothing to restart.",
}
_NOT_RESTARTED = "It did not restart. Nadi's log on the server says why."
_FELL_OVER = "It started and stopped again. Nadi's log on the server says when."
_STILL_STARTING = "It is taking long to start. Look again in a moment."
_STILL_GOING = "It is taking long to stop. Look again in a moment."
_JUST_STARTED = "It was started a moment ago and is not listening yet. Try again in a moment."


# ---------------------------------------------------------------- the settings

def unit_ok(name):
    """Is this a unit name Nadi will use? Checked wherever a name is about to be used."""
    return isinstance(name, str) and len(name) <= UNIT_MAX and _UNIT_RE.fullmatch(name) is not None


def _home():
    return os.path.expanduser("~")


def _parts(path):
    return [part for part in path.split("/") if part]


def inside(path, root):
    """Is `path` the folder `root` or below it? Compared folder by folder, never as text:
    /home/you/projects-old is not inside /home/you/projects."""
    here, top = _parts(path), _parts(root)
    return len(here) >= len(top) and here[:len(top)] == top


def _root(value, home):
    """One entry of `roots`, checked and written out in full."""
    if (not isinstance(value, str) or not value or len(value) > ROOT_MAX or _CONTROL_RE.search(value)):
        raise ConfigError('[actions.demos] roots has %r, which is not a folder. Write it like "~/projects"'
                          % (value,))
    if ".." in value.split("/"):
        raise ConfigError("[actions.demos] roots has %r. A folder must not hold .. : write it out in full"
                          % (value,))
    if value == "~" or value.startswith("~/"):
        if not home.startswith("/"):
            raise ConfigError("[actions.demos] roots has %r, but Nadi cannot tell where the home folder is. "
                              "Write the folder out in full" % (value,))
        path = home + "/" + value[1:]
    elif value.startswith("/"):
        path = value
    else:
        raise ConfigError('[actions.demos] roots has %r. A folder is written in full, like '
                          '"/home/you/projects", or from the home folder, like "~/projects"' % (value,))
    path = "/" + "/".join(part for part in _parts(path) if part != ".")
    if path == "/":
        raise ConfigError("[actions.demos] roots must not be / : that is the whole machine. "
                          "Name the folders the demos live in")
    if home.startswith("/") and inside(home, path):
        raise ConfigError("[actions.demos] roots has %r, which is the home folder or a folder above it. "
                          'Name the folders the demos live in, like "~/projects"' % (value,))
    return path


def check_settings(table):
    """The `[actions.demos]` table, checked -> {"roots": [...], "never": [...]}.

    Called by actions.check_settings. Anything wrong raises util.ConfigError with a
    sentence that names the key. The roots come back written out in full.
    """
    if not isinstance(table, dict):
        raise ConfigError("[actions.demos] must be a table")
    for key in table:
        if key not in _KEYS:
            raise ConfigError("[actions.demos] has an unknown key %r (known: %s)" % (key, ", ".join(_KEYS)))
    roots = table.get("roots")
    if not isinstance(roots, list) or not 1 <= len(roots) <= MAX_ROOTS:
        raise ConfigError('[actions.demos] needs roots = a list of 1 to %d folders, like ["~/projects"]'
                          % MAX_ROOTS)
    home = _home()
    out = {"roots": [], "never": []}
    for value in roots:
        path = _root(value, home)
        if path not in out["roots"]:
            out["roots"].append(path)
    never = table.get("never", [])
    if not isinstance(never, list) or len(never) > 64:
        raise ConfigError('[actions.demos] never must be a list of at most 64 unit names, like ["wiki.service"]')
    for name in never:
        if not unit_ok(name):
            raise ConfigError("[actions.demos] never has %r, which is not a unit name Nadi can use. Write the "
                              'whole name with plain letters, digits and : _ . @ - , like "wiki.service"'
                              % (name,))
        if name not in out["never"]:
            out["never"].append(name)
    return out


# ---------------------------------------------------------------- small readers

def clean(text, limit=NAME_MAX):
    """Text from outside Nadi, made fit to show: one line, nothing unseen, not too long.
    A long dash becomes a short one, so Nadi's own sentences stay in Nadi's voice."""
    if not isinstance(text, str):
        return ""
    text = text.replace("\u2014", "-").replace("\u2013", "-")
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())[:limit].strip()


def unit_id(unit):
    return "u-" + hashlib.sha256(unit.encode("utf-8", "replace")).hexdigest()[:10]


def project_id(path):
    return "p-" + hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:10]


def parse_stat(text):
    """/proc/<pid>/stat -> (state letter, start time in clock ticks, resident pages, the
    program's name as the kernel has it), or None. The name is text the program chose."""
    try:
        close = text.rindex(")")
        rest = text[close + 2:].split()
        return rest[0], int(rest[19]), int(rest[21]), text[text.index("(") + 1:close]
    except (ValueError, IndexError):
        return None


def parse_uids(text):
    """/proc/<pid>/status -> the process's four user ids (real, effective, saved, file), or None."""
    for line in (text or "").split("\n"):
        if line.startswith("Uid:"):
            words = line[4:].split()
            if len(words) == 4 and all(w.isascii() and w.isdigit() and len(w) <= 10 for w in words):
                return tuple(int(w) for w in words)
            return None
    return None


def unit_of(text, uid):
    """/proc/<pid>/cgroup -> (unit name, control group path) when the process sits directly in
    a service of this account's own service manager, else None.

    Only the unified hierarchy (the `0::` line). The path must begin with this account's
    own service manager, at the one place systemd puts it
    (`/user.slice/user-<uid>.slice/user@<uid>.service`), go on through slices only, and end
    in a name that passes `unit_ok`. A scope (a terminal session, an agent's run), a system
    service, a group below a service, a service manager inside another machine and a name
    with odd characters all give None: such a process is a loose one.
    """
    below = _below_manager(text, uid)
    if not below or not all(part.endswith(".slice") for part in below[1][:-1]) or not unit_ok(below[1][-1]):
        return None
    return below[1][-1], below[0]


def _below_manager(text, uid):
    """/proc/<pid>/cgroup -> (the whole path, its parts below this account's service manager),
    or None when the process is not below that manager."""
    path = None
    for line in (text or "").split("\n"):
        if line.startswith("0::"):
            path = line[3:]
            break
    if not path or not path.startswith("/") or "\x00" in path:
        return None
    parts = path.split("/")[1:]
    if any(part in ("", ".", "..") for part in parts):
        return None                                    # the path is used to read a file below /sys/fs/cgroup
    head = ["user.slice", "user-%d.slice" % uid, "user@%d.service" % uid]
    if parts[:3] != head or len(parts) < 4:
        return None
    return path, parts[3:]


def services_of(text, uid):
    """Every service a process sits in or below, by name: `wiki.service` for a process in
    `wiki.service` and for one in `wiki.service/workers` (a unit that sorts its own children
    into groups). Used only to leave things out, so it leans wide."""
    below = _below_manager(text, uid)
    return [part for part in below[1] if part.endswith(".service")] if below else []


class Found:
    """One demo that is running, as the last look found it. Kept inside this module: the
    page gets `item()`, and the unit name and process numbers never leave."""

    __slots__ = ("id", "kind", "unit", "group", "path", "project", "name", "ports", "procs", "programs",
                 "start", "mem", "boot", "hz")

    def __init__(self, kind, unit, path):
        self.kind = kind
        self.unit = unit                # the unit's name, or None for a loose process
        self.group = None               # the unit's control group, as the kernel names it
        self.programs = set()           # the names of the listening programs, as the kernel has them
        self.path = path                # the project folder, in full
        self.id = unit_id(unit) if unit else project_id(path)
        self.project = clean(os.path.basename(path)) or "demo"
        self.name = self.project
        self.ports = set()
        self.procs = []                 # (pid, start time in ticks) of each listening process
        self.start = None               # the oldest of those start times
        self.mem = None
        self.boot = None
        self.hz = 100

    def item(self):
        since = None
        if self.boot is not None and self.start is not None:
            since = round(self.boot + self.start / float(self.hz), 1)
        programs = sorted(name for name in (clean(p, PROGRAM_MAX) for p in self.programs) if name)
        return {"id": self.id, "kind": self.kind, "name": self.name, "project": self.project,
                "programs": programs[:MAX_PROGRAMS], "ports": sorted(self.ports), "state": "running",
                "since": since, "mem": self.mem, "can_start": False}


# ---------------------------------------------------------------- finding

class Finder:
    """Looks through /proc for demos. Reads files only; runs nothing; changes nothing."""

    def __init__(self, settings, root, port=None, uid=None, pid=None, parent=None, resolve=os.path.realpath):
        """`settings` is the checked `[actions.demos]` table, `root` a util.Root, `port` Nadi's own
        port. `uid`, `pid`, `parent` and `resolve` are there for the tests; left out, they are
        Nadi's own account and process, and the real path of a folder."""
        self.root = root
        self.port = port
        self.uid = os.getuid() if uid is None else uid
        self.pid = os.getpid() if pid is None else pid
        self.parent = os.getppid() if parent is None else parent
        self.never = frozenset(settings.get("never") or ())
        try:
            self.hz = os.sysconf("SC_CLK_TCK")
            self.page = os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError, AttributeError):
            self.hz, self.page = 100, 4096
        # A root may be a link. The kernel gives a working folder by its real path, so the
        # roots are resolved once, here. One that turns out to be the whole machine or the
        # whole home folder is left out: it would make everything a demo.
        home = resolve(_home())
        self.roots = []
        for path in settings.get("roots") or ():
            real = resolve(path)
            if not isinstance(real, str) or not real.startswith("/") or not _parts(real) or (
                    home.startswith("/") and inside(home, real)):
                log_once("demos-root:%s" % path, "demos: the root %s is left out: it leads to the whole "
                         "machine or the whole home folder" % clean(path, 200))
                continue
            real = "/" + "/".join(_parts(real))
            if real not in self.roots:
                self.roots.append(real)
        self.roots.sort(key=lambda r: -len(_parts(r)))             # the deepest root that fits is the one used
        if self.uid == 0 and self.roots:
            # Everything root owns would qualify, and root can stop anything.
            log_once("demos-root-account", "demos: Nadi runs as root here, so no demos are listed")
            self.roots = []
        own = self.root.all_text("/proc/%d/cgroup" % self.pid)
        found = unit_of(own, self.uid)
        self.own_unit = found[0] if found else None
        self.own_units = frozenset(services_of(own, self.uid))     # the same, when Nadi sits a group below

    # ---- one process

    def where(self, pid):
        """The project folder a process runs from, in full, or None when its working folder
        cannot be read or is outside every root. The project is the first folder below the root.
        The root itself is no project: a program started there belongs to no demo."""
        try:
            cwd = os.readlink(self.root.p("/proc/%d/cwd" % pid))
        except (OSError, ValueError):
            return None
        # The kernel adds " (deleted)" when the folder is gone. Such a path is not a place.
        if not cwd.startswith("/") or "\x00" in cwd or cwd.endswith(" (deleted)"):
            return None
        here = _parts(cwd)
        if "." in here or ".." in here:
            return None
        for root in self.roots:
            top = _parts(root)
            if len(here) > len(top) and here[:len(top)] == top:
                return "/" + "/".join(here[:len(top) + 1])
        return None

    def ours(self, pid):
        """Does the process belong to Nadi's account, in every one of its four user ids?"""
        data = self.root.small("/proc/%d/status" % pid)
        if not data:
            return False
        return parse_uids(data.decode("utf-8", "replace")) == (self.uid,) * 4

    def stat(self, pid):
        data = self.root.small("/proc/%d/stat" % pid)
        return parse_stat(data.decode("utf-8", "replace")) if data else None

    def alive(self, pid, start):
        """Is the process that had this number and this start time still running?"""
        st = self.stat(pid)
        return st is not None and st[1] == start and st[0] not in ("Z", "X")

    def ports(self, pid, mine):
        """The ports a process listens on: its open files that are listening sockets of this
        account (`mine`: socket inode -> port). None when its files cannot be looked through."""
        names = []
        try:
            with os.scandir(self.root.p("/proc/%d/fd" % pid)) as entries:
                for entry in entries:
                    names.append(entry.name)
                    if len(names) > MAX_FDS:
                        return None                    # not read to the end: the list itself could be huge
        except OSError:
            return None
        held = set()
        for name in names:
            try:
                link = os.readlink(self.root.p("/proc/%d/fd/%s" % (pid, name)))
            except (OSError, ValueError):
                continue
            m = _SOCKET_RE.fullmatch(link)
            if m:
                port = mine.get(int(m.group(1)))
                if port is not None:
                    held.add(port)
        return held

    def still(self, pid, start, project):
        """The look right before a signal: is this still the process that was listed?
        Not process 1, not Nadi, not Nadi's parent; the same start time; Nadi's account;
        still running from inside the same project folder."""
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or pid in (self.pid, self.parent):
            return False
        return self.alive(pid, start) and self.ours(pid) and self.where(pid) == project

    # ---- one unit

    def one_off(self, unit):
        """Was this unit made for a single run (systemd-run, an agent's own run)? systemd keeps
        such a unit's file in its `transient` folder. One of those is never stopped as a unit:
        the agent that started the server may be the unit, and it could not be started again."""
        try:
            return os.path.lexists(self.root.p("/run/user/%d/systemd/transient/%s" % (self.uid, unit)))
        except (OSError, ValueError):
            return True

    def _whole(self, group, project):
        """Is this control group a demo of its own? Yes when every process in it runs from
        inside `project`, belongs to this account, and the group has no groups below it.
        Returns {"pids": [...], "mem": bytes or None}, or None."""
        base = CGROUP_FS + group
        text = self.root.all_text(base + "/cgroup.procs")
        if text is None:
            return None
        pids = []
        for word in text.split():
            if not (word.isascii() and word.isdigit() and len(word) <= 10):
                return None
            pid = int(word)
            if pid <= 1 or pid in (self.pid, self.parent):
                return None
            if self.where(pid) != project or not self.ours(pid):
                st = self.stat(pid)
                if st is None or st[0] in ("Z", "X"):
                    continue                           # it ended while we looked: it is not in the unit any more
                return None
            pids.append(pid)
        if not pids or len(pids) > MAX_GROUP:
            return None
        try:
            with os.scandir(self.root.p(base)) as entries:
                if any(entry.is_dir(follow_symlinks=False) for entry in entries):
                    return None                        # a group below it may hold processes we did not see
        except OSError:
            return None
        mem = self.root.int(base + "/memory.current")
        if mem is None or not 0 <= mem < 2 ** 62:
            mem = 0
            for pid in pids:
                st = self.stat(pid)
                mem += st[2] * self.page if st else 0
        return {"pids": pids, "mem": mem}

    # ---- the whole look

    def look(self, sockets=None):
        """One pass over the kernel's lists -> [Found], unnamed (a unit's description is not
        asked here). `sockets` is collect.read_listen_sockets' answer when the caller already
        has it (the doors check), else it is read here."""
        if not self.roots:
            return []
        if sockets is None:
            sockets = collect.read_listen_sockets(self.root)
        mine = {}
        for port, uid, inode in sockets or ():
            if uid == self.uid and inode:
                mine[inode] = port
        if not mine:
            return []

        candidates = []                                # (pid, project folder, ports, stat, unit or None)
        groups = {}                                    # control group path -> _whole's answer for it
        shut = set()                                   # units that hold Nadi's own port: never offered
        for name in self.root.listdir("/proc"):
            if not (name.isascii() and name.isdigit()):
                continue
            pid = int(name)
            if pid <= 1 or pid in (self.pid, self.parent):
                continue
            project = self.where(pid)
            if project is None or not self.ours(pid):
                continue
            ports = self.ports(pid, mine)
            if not ports:
                continue
            st = self.stat(pid)
            if st is None or st[0] in ("Z", "X"):
                continue
            text = self.root.all_text("/proc/%d/cgroup" % pid)
            unit = unit_of(text, self.uid)
            above = services_of(text, self.uid)
            if self.port is not None and self.port in ports:
                shut.update(above)
                continue
            candidates.append((pid, project, ports, st, unit, above))

        found = {}
        for pid, project, ports, st, unit, above in candidates:
            if any(name in self.never or name in self.own_units or name in shut for name in above):
                continue                               # nothing inside such a unit is offered, in any form
            whole = None
            if unit and not self.one_off(unit[0]):
                key = (unit[1], project)
                if key not in groups:
                    groups[key] = self._whole(unit[1], project)
                whole = groups[key]
            if whole is not None:
                demo = found.get(("u", unit[0]))
                if demo is None:
                    demo = found[("u", unit[0])] = Found("unit", unit[0], project)
                    demo.group = unit[1]
                    demo.mem = whole["mem"]
            else:
                demo = found.get(("p", project))
                if demo is None:
                    demo = found[("p", project)] = Found("process", None, project)
                    demo.mem = 0
                demo.mem += st[2] * self.page
            demo.ports |= ports
            demo.programs.add(st[3])
            demo.procs.append((pid, st[1]))
            demo.start = st[1] if demo.start is None else min(demo.start, st[1])

        out = []
        if found:
            boot = collect.parse_btime(self.root.all_text("/proc/stat"))
            ids = set()
            for demo in found.values():
                if demo.id in ids:
                    continue                           # two that share an id cannot be told apart: one is left out
                ids.add(demo.id)
                demo.boot, demo.hz = boot, self.hz
                out.append(demo)
        return out


# ---------------------------------------------------------------- signals

def pin(pid):
    """A handle on one running process (a pidfd), or None where the system has none.

    A process number can be given to a new process once the old one has ended. A handle
    cannot: it stays with the process it was opened for. So the handle is opened first,
    the process is looked at second, and the signal goes to the handle.
    """
    opener = getattr(os, "pidfd_open", None)
    if opener is None or not hasattr(signal, "pidfd_send_signal"):
        return None
    try:
        return opener(pid)
    except OSError:
        return None


def send_signal(pid, sig, handle=None):
    """Send one signal to one process. Never to a group: a number of 1 or below is refused
    (0 and negative numbers mean "a whole group" or "everything" to the kernel)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        raise ValueError("not a process Nadi may signal")
    if handle is not None:
        try:
            signal.pidfd_send_signal(handle, sig)
            return
        except OSError as exc:
            if exc.errno not in (errno.ENOSYS, errno.EPERM):
                raise
            # the kernel or the service's sandbox does not offer it: the plain way, below
    os.kill(pid, sig)


def _answer(status, error, say=None):
    return status, {"ok": False, "error": error, "say": say or _SAY[error]}


def _service_answer(status, error, say=None):
    return status, {"ok": False, "error": error, "say": say or _SAY_SERVICE.get(error) or _SAY[error]}


def _done(demo, say):
    return 200, {"ok": True, "demo": demo, "say": say}


# ---------------------------------------------------------------- the list and the button

class Demos:
    """Keeps the list of demos for the snapshot, and stops or starts one. One per App."""

    def __init__(self, settings, store, root, port=None, on_event=None, run=None, finder=None, watched=(),
                 services=(), own=None):
        """`settings` is the checked `[actions]` table. `on_event` is called after the journal
        gained an entry. `watched` names the units of the user's own service manager that the
        settings watch as services, `services` the `[[services]]` entries themselves, some with
        `buttons`. `run`, `finder` and `own` (the units Nadi itself sits in) are there for the
        tests; left out, they are slow.run, a Finder over `root` and what the kernel says."""
        table = (settings or {}).get("demos")
        self.enabled = bool(table)
        self.store = store
        self.on_event = on_event
        self.root = root
        self._own = own
        self._take(services, watched)
        self.run = run or slow.run
        self.clock = time.time
        self.mono = time.monotonic
        self.sleep = time.sleep
        self.pin = pin
        self.kill = send_signal
        self.finder = None
        self._view = EMPTY
        self._lock = threading.Lock()         # guards what is below; never held while a program runs
        self._looking = threading.Lock()      # one look at a time, so an older look never replaces a newer one
        self._acting = threading.Lock()       # one stop or start at a time
        self._found = {}                      # id -> Found, from the last look
        # unit -> {"name", "project", "ports", "ts", "who", "run"?, "up"?, "going"?, "service"?}
        # "service": stopped with a service's own button. Remembered, but no row of the demo list.
        self._stopped = {}
        self._ending = None                   # (unit, its run, who asked) while a stop is under way
        self._names = {}                      # unit -> its description, or None; asked once
        self._seen = {}                       # id -> (kind, when last listed): what a page may still show
        self._shown = {}                      # id -> the processes of a loose demo, as last listed
        self._looks = 0                       # how many looks have begun
        self._marks = {}                      # unit -> the look that was newest when its row last changed
        self.own = frozenset()
        if not self.on:
            return                            # nothing below runs on a Nadi without [actions.demos] or buttons
        if self.enabled:
            self.finder = finder or Finder(table, root, port)
        self._wake()

    def _take(self, services, watched=()):
        self.buttons = {s["key"]: s for s in services if s.get("buttons") and s["scope"] == "user"}
        self.on = self.enabled or bool(self.buttons)        # is there anything here to press?
        self.watched = frozenset(watched) | {s["unit"] for s in self.buttons.values()}

    def _wake(self):
        """What is needed only once there is something to press."""
        self.own = frozenset(self._own) if self._own is not None else frozenset(
            services_of(self.root.all_text("/proc/%d/cgroup" % os.getpid()), os.getuid()))
        self._load()

    def watch_services(self, services):
        """The `[[services]]` are these from now on ("Watch it" added one, or took one out)."""
        was_on = self.on
        with self._lock:
            self._take(services, [s["unit"] for s in services if s["scope"] == "user"])
        if self.on and not was_on:
            self._wake()

    # ---- what is remembered

    def _load(self):
        """The stopped units from before a restart. A unit's name will be handed to systemctl,
        so only a name that passes the check is kept, and only what has the right shape."""
        try:
            saved = self.store.get(STATE_KEY)
        except Exception:  # noqa: BLE001 - a store that can't be read costs the memory, not the start
            saved = None
        stopped = saved.get("stopped") if isinstance(saved, dict) else None
        rows = []
        for unit, entry in (stopped.items() if isinstance(stopped, dict) else ()):
            if not unit_ok(unit) or not isinstance(entry, dict):
                continue
            service = entry.get("service") is True
            if not service and self.finder is not None and unit in self.finder.never:
                continue
            ts, up, ports = entry.get("ts"), entry.get("up"), entry.get("ports")
            if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not 0 < ts < 1e11:
                continue
            if up is not None and (isinstance(up, bool) or not isinstance(up, (int, float)) or not 0 < up < 1e11):
                continue
            if not isinstance(ports, list):
                ports = []
            ports = sorted({p for p in ports if isinstance(p, int) and not isinstance(p, bool) and 0 < p < 65536})
            row = {"name": clean(entry.get("name")) or "demo", "project": clean(entry.get("project")) or "demo",
                   "ports": ports[:32], "ts": float(ts), "who": clean(entry.get("who"), 40) or "Someone"}
            if up is not None:
                row["up"] = float(up)
            run = entry.get("run")
            if isinstance(run, str) and _RUN_RE.fullmatch(run):
                row["run"] = run
            if service:
                row["service"] = True
            rows.append((unit, row))
        rows.sort(key=lambda r: r[1]["ts"])
        self._stopped = dict(rows[-MAX_STOPPED:])

    def _save(self):
        """Call with the lock held."""
        try:
            self.store.set(STATE_KEY, {"stopped": self._stopped})
        except Exception as exc:  # noqa: BLE001 - not being able to save must not undo a stop
            log("the stopped demos could not be saved (%s: %s)" % (type(exc).__name__, exc))

    def _mark(self, unit):
        """What is remembered about this unit has just changed: a look that began before now is
        too old to judge it. Call with the lock held."""
        self._marks.pop(unit, None)
        self._marks[unit] = self._looks
        while len(self._marks) > 4 * MAX_STOPPED:
            self._marks.pop(next(iter(self._marks)))

    def _excuses(self, unit, entry):
        """Is this row what keeps a watched service from being called down? Then it stays however
        old it gets, until the service runs again. That takes its run id away, and from then on
        it is a row like any other."""
        return unit in self.watched and "run" in entry

    @staticmethod
    def _kept_item(unit, entry):
        """A unit that is remembered, as the page sees it: stopped through Nadi, or started
        through Nadi a moment ago and not yet seen listening."""
        up = entry.get("up")
        return {"id": unit_id(unit), "kind": "unit", "name": entry["name"], "project": entry["project"],
                "programs": [], "ports": list(entry["ports"]), "state": "stopped" if up is None else "running",
                "since": round(entry["ts"] if up is None else up, 1), "mem": None, "can_start": up is None}

    # ---- the list

    def view(self):
        """`demos` of the snapshot: {"ts", "items"}. Replaced whole on every look, never changed."""
        return self._view

    def refresh(self, sockets=None):
        """Look again and replace the list. Called from the 30 second doors check with the
        listening sockets it has already read, and around every stop and start."""
        if not self.enabled:
            return
        with self._looking:
            number = self.begin_look()
            found = self.finder.look(sockets)
            self._name(found)
            self._publish(found, number)

    def begin_look(self):
        """The number of a look that begins now. Asked for before the server is read, so that what
        was read can be told to be older than a stop or a start that came in between."""
        with self._lock:
            self._looks += 1
            return self._looks

    def stopped_by(self, unit, props, look):
        """Is this unit down because someone stopped it through Nadi? For the services check, and
        only for units of the account's own service manager. `props` is what systemd said of it
        (slow.systemctl_show) and `look` the number from `begin_look` taken before asking.

        Returns (who, late). `who` is the name of the person who stopped it, or None when the
        stop does not explain the state. `late` is True when the answer is older than a stop or a
        start that has happened since: it can't be judged, and the next one can.

        A remembered stop that the unit has outlived loses its run id here, for good. It can then
        never excuse a later failure, not even once systemd has forgotten that other run.
        """
        if not self.on or not props:
            return None, False
        state = props.get("ActiveState")
        found = props.get("InvocationID") or None
        refused = props.get("Result") == "start-limit-hit"      # a later start, which got no run of its own
        loaded = props.get("LoadState") != "not-found"

        def is_down(run):
            # systemd drops a unit that is stopped and that nothing refers to, and then knows no run of it. One
            # that failed is kept, so a failed unit without a run was never the one that was stopped.
            return (loaded and not refused and state in _STOPPED_STATES
                    and (found == run or (found is None and state == "inactive")))

        with self._lock:
            if self._ending is not None and self._ending[0] == unit:
                _unit, run, who = self._ending                  # not written down yet: the stop is under way
                if run is not None and (is_down(run) or (found == run and state == "deactivating")):
                    return who, False
            late = look <= self._marks.get(unit, 0)
            entry = self._stopped.get(unit)
            run = entry.get("run") if entry else None
            if run is None:
                return None, late
            if is_down(run):
                return entry["who"], False
            if found == run and state == "deactivating" and -60 < self.clock() - entry["ts"] < GOING_S:
                return entry["who"], False
            if late:
                return None, True
            runs_on = found == run and state in _RUNNING_STATES and not entry.get("going")
            if (found is not None and found != run) or refused or runs_on:
                self._unexcuse(unit)
                self._save()
            return None, False

    def _unexcuse(self, unit):
        """Being down is trouble from here on. A demo keeps its row in the list; a service that was
        stopped with its own button was remembered for this alone. Call with the lock held."""
        entry = self._stopped.get(unit)
        if entry is None:
            return
        entry.pop("run", None)
        if entry.get("service"):
            del self._stopped[unit]
        self._mark(unit)

    def _name(self, found):
        """A unit is shown by its description when it has one. systemd is asked once, when the
        unit is first seen, and the answer is kept: never on a timer."""
        for demo in found:
            if demo.unit is None:
                continue
            if demo.unit not in self._names:
                while len(self._names) >= MAX_NAMES:
                    self._names.pop(next(iter(self._names)))
                self._names[demo.unit] = self._describe(demo.unit)
            demo.name = self._names[demo.unit] or demo.project

    def _describe(self, unit):
        if not unit_ok(unit):
            return None
        res = self.run(["systemctl", "--user", "show", "-p", "Description", "--value", "--", unit], ASK_S)
        if res is None or res[0] != 0:
            return None
        text = clean((res[1] or "").strip().split("\n")[0])
        return text if text and text != unit else None      # a unit without one answers with its own name

    def _publish(self, found, number=None):
        """`number` is the look's own count. A look that began before a row was written saw
        the server as it was before that stop or start, and says nothing about the row."""
        now = self.clock()
        mono = self.mono()
        with self._lock:
            running = {demo.unit for demo in found if demo.unit}
            changed = False
            late = set()                                    # units this look saw too early to judge
            for unit in list(self._stopped):
                entry = self._stopped[unit]
                up = entry.get("up")
                if number is not None and number <= self._marks.get(unit, 0):
                    late.add(unit)
                    continue
                if (unit in running or entry.get("service")) and entry.get("going") and -60 < now - entry["ts"] < GOING_S:
                    continue                                # systemd is still stopping it: the row waits
                too_old = not self._excuses(unit, entry) and not -86400 < now - entry["ts"] < KEEP_STOPPED_S
                if (unit in running or too_old
                        or (up is not None and not -STARTING_S < now - up < STARTING_S)):
                    del self._stopped[unit]                 # seen running again, or too long ago
                    self._mark(unit)
                    changed = True
                elif entry.get("going"):
                    del entry["going"]                      # it is not listening any more: stopped
                    changed = True
            if changed:
                self._save()
            rows = [(demo.item(), demo) for demo in found if demo.unit not in late]
            rows += [(self._kept_item(unit, entry), None) for unit, entry in self._stopped.items()
                     if not entry.get("service") and not (entry.get("going") and unit in running)]
            rows.sort(key=lambda row: (row[0]["state"] != "running", row[0]["name"].casefold(), row[0]["id"]))
            rows = rows[:MAX_ITEMS]
            self._found = {demo.id: demo for _item, demo in rows if demo is not None}
            self._shown = {demo.id: frozenset(demo.procs) for demo in self._found.values() if demo.unit is None}
            self._view = {"ts": round(now, 1), "items": [item for item, _demo in rows]}
            for item, _demo in rows:
                self._seen[item["id"]] = (item["kind"], mono)
            for known in [k for k, (_kind, at) in self._seen.items() if mono - at > SEEN_S]:
                del self._seen[known]
            while len(self._seen) > 4 * MAX_ITEMS:
                self._seen.pop(next(iter(self._seen)))

    def _item(self, demo_id):
        for item in self._view["items"]:
            if item["id"] == demo_id:
                return item
        return None

    # ---- the button

    def act(self, demo_id, do, who):
        """Stop or start the demo `demo_id`. `do` is "stop" or "start"; `who` is what
        who.identify returned for the caller, who was already allowed.
        Returns (http_status, body) with the body a dict as in API.md "Demos".
        May take several seconds: it runs in the request's own thread.
        """
        if not self.enabled:
            return _answer(503, "not-enabled")
        if do == "stop":
            stop = True
        elif do == "start":
            stop = False
        else:
            return _answer(400, "bad-request")
        if not isinstance(demo_id, str):
            return _answer(404, "no-such-demo")
        if not self._acting.acquire(timeout=ACT_WAIT_S):
            return _answer(429, "busy")
        try:
            return self._act(demo_id, stop, who)
        finally:
            self._acting.release()

    def _act(self, demo_id, stop, who):
        # A press acts on what the kernel says now, not on the list of up to 30 seconds ago.
        with self._lock:
            before = dict(self._seen)
            shown = dict(self._shown)
        self.refresh()
        # The id from the request is compared with Nadi's own ids, and that is all it is ever
        # used for. From here on the demo is the list's own.
        target, kept, was = None, None, None
        with self._lock:
            for demo in self._found.values():
                if demo.id == demo_id:
                    target = demo
                    break
            for unit, entry in self._stopped.items():
                if unit_id(unit) == demo_id and not entry.get("service"):
                    kept = (unit, dict(entry))
                    break
            for known, (kind, _at) in before.items():
                if known == demo_id:
                    was = kind
                    break

        if target is not None and target.kind == "unit":
            if stop:
                return self._stop_unit(target, who)
            return _done(self._item(target.id), "%s is already running." % target.name)
        if target is not None:
            if not stop:
                return _answer(409, "cannot-start")
            # The row the person pressed was drawn from the last list. A program that began
            # to listen in that folder since then was on no row, so nothing is stopped: the
            # list is fresh now, and the next press is for what it shows.
            if not set(target.procs) <= shown.get(target.id, frozenset()):
                log("demos: %s was not stopped: more listens there than was listed" % target.id)
                return _answer(409, "changed")
            return self._stop_processes(target, who)
        if kept is not None:
            unit, entry = kept
            if entry.get("up") is not None:                 # started a moment ago, not yet seen listening
                # Nothing was seen of it yet, and Nadi stops only what it has just looked at.
                if stop:
                    return _answer(429, "busy", _JUST_STARTED)
                return _done(self._kept_item(unit, entry), "%s is already running." % entry["name"])
            if stop:
                return _done(self._kept_item(unit, entry), "%s is already stopped." % entry["name"])
            return self._start_unit(unit, entry, who)
        if was is not None:
            # It was in the list a moment ago and is gone now.
            if stop:
                return _done(None, "It is not running any more.")
            if was == "process":
                return _answer(409, "cannot-start")
        return _answer(404, "no-such-demo")

    def _usable(self, unit):
        """The check right before systemctl is run for a unit."""
        return (unit_ok(unit) and self.finder is not None and unit not in self.finder.never
                and unit not in self.finder.own_units and unit not in self.own)

    def _state(self, unit):
        """systemd's word for the unit now (`is-active`), or None when it did not answer."""
        res = self.run(["systemctl", "--user", "is-active", "--", unit], ASK_S)
        if res is None:
            return None
        word = (res[1] or "").strip().split("\n")[0].strip()
        return word if word in ("active", "reloading", "inactive", "failed", "activating",
                                "deactivating", "maintenance", "refreshing") else None

    def _loaded(self, unit):
        """Does systemd still know the unit after the stop? One that was made for a single run
        is gone once it stops, and could never be started again."""
        res = self.run(["systemctl", "--user", "show", "-p", "LoadState", "--value", "--", unit], ASK_S)
        return res is not None and res[0] == 0 and (res[1] or "").strip() == "loaded"

    def _same_group(self, unit, group):
        """Is the unit systemd would stop under this name the one Nadi looked at? The kernel
        named a control group; systemd is asked for the group of its unit of that name."""
        res = self.run(["systemctl", "--user", "show", "-p", "ControlGroup", "--value", "--", unit], ASK_S)
        return (res is not None and res[0] == 0 and isinstance(group, str) and bool(group)
                and (res[1] or "").rstrip("\n") == group)

    def _run_of(self, unit):
        """The id systemd gave the unit's present run, or None when it gave none."""
        res = self.run(["systemctl", "--user", "show", "-p", "InvocationID", "--value", "--", unit], ASK_S)
        text = (res[1] or "").strip() if res is not None and res[0] == 0 else ""
        return text if _RUN_RE.fullmatch(text) else None

    def _remember(self, unit, name, project, ports, who, run, going=False, service=False):
        with self._lock:
            self._stopped.pop(unit, None)
            while len(self._stopped) >= MAX_STOPPED:
                # The oldest makes room, and one that excuses a watched service only when all of them do.
                self._stopped.pop(min(self._stopped, key=lambda u: (self._excuses(u, self._stopped[u]),
                                                                    self._stopped[u]["ts"])))
            entry = {"name": name, "project": project, "ports": list(ports),
                     "ts": round(self.clock(), 1), "who": self._asker(who)}
            if run is not None:
                entry["run"] = run
            if going:
                entry["going"] = True
            if service:
                entry["service"] = True
            self._stopped[unit] = entry
            self._mark(unit)
            self._save()

    def _stop_unit(self, demo, who):
        unit = demo.unit
        if not self._usable(unit):
            return _answer(502, "failed")
        if not self._same_group(unit, demo.group):
            log("demos: %s was not stopped: systemd's unit of that name is not the one that was seen" % unit)
            return _answer(502, "failed")
        return self._end(demo, who)

    def _end(self, demo, who, service=False):
        unit = demo.unit
        # Which run is being stopped, asked while it still runs. Until the outcome is written
        # down, the services check knows from `_ending` that this run is meant to end.
        run = self._run_of(unit)
        with self._lock:
            self._ending = (unit, run, self._asker(who))
        try:
            return self._stop_run(demo, run, who, service)
        finally:
            with self._lock:
                self._ending = None
                self._mark(unit)

    def _stop_run(self, demo, run, who, service):
        unit, name, project, ports = demo.unit, demo.name, demo.project, sorted(demo.ports)
        res = self.run(["systemctl", "--user", "stop", "--", unit], SYSTEMCTL_S)
        state = self._state(unit)
        if state not in _STOPPED_STATES:
            log("demos: %s did not stop (systemctl %s, state %s)" % (
                unit, "gave no answer" if res is None else "exit %s" % res[0], state or "unknown"))
            self._journal("%s did not stop" % name, who, "stop")
            late = (res is None or state == "deactivating") and self._loaded(unit)
            if late:
                # systemd goes on stopping it after Nadi stopped waiting. If it does stop, it was
                # stopped through Nadi, and the row should offer Start.
                self._remember(unit, name, project, ports, who, run, going=True, service=service)
            self.refresh()
            return _answer(502, "failed", _STILL_GOING if late else _NOT_STOPPED)
        if self._loaded(unit):
            self._remember(unit, name, project, ports, who, run, service=service)
        self.refresh()
        with self._lock:
            still = any(demo.unit == unit for demo in self._found.values())
        if still:
            # systemd calls it stopped, yet something of it still listens (a unit that leaves
            # processes behind). The list says so by itself: it is back as running.
            log("demos: %s is stopped for systemd but part of it still listens" % unit)
            self._journal("%s did not stop" % name, who, "stop")
            return _answer(502, "failed", _NOT_STOPPED)
        log("demos: %s was stopped" % unit)
        self._journal("%s was stopped" % name, who, "stop")
        return _done(self._item(unit_id(unit)), "%s is stopped." % name)

    def _start_unit(self, unit, entry, who):
        if not self._usable(unit):
            return _answer(502, "failed")
        name = entry["name"]
        if self._state(unit) in _RUNNING_STATES:
            # Someone started it another way, and Nadi never saw it listen: it may not be a
            # demo any more. The row is forgotten. What it is now, the list says by itself.
            with self._lock:
                self._stopped.pop(unit, None)
                self._mark(unit)
                self._save()
            self.refresh()
            return _done(self._item(unit_id(unit)), "%s is already running." % name)
        res = self.run(["systemctl", "--user", "start", "--", unit], SYSTEMCTL_S)
        state = self._state(unit)
        if state not in _RUNNING_STATES:
            log("demos: %s did not start (systemctl %s, state %s)" % (
                unit, "gave no answer" if res is None else "exit %s" % res[0], state or "unknown"))
            with self._lock:
                # The row stays, so that Start can be pressed again. Being down is trouble from here on.
                if unit in self._stopped:
                    self._unexcuse(unit)
                    self._save()
            self._journal("%s did not start" % name, who, "start")
            self.refresh()
            return _answer(502, "failed", _NOT_STARTED)
        with self._lock:
            if unit in self._stopped:
                self._stopped[unit]["up"] = round(self.clock(), 1)
                self._stopped[unit].pop("going", None)
                self._stopped[unit].pop("run", None)
                self._mark(unit)
                self._save()
        log("demos: %s was started" % unit)
        self._journal("%s was started" % name, who, "start")
        # It takes a moment to listen again. Until it is seen, the list shows what it had.
        demo_id = unit_id(unit)
        deadline = self.mono() + SEEN_WAIT_S
        while True:
            self.refresh()
            with self._lock:
                seen = any(demo.unit == unit for demo in self._found.values())
            if seen or self.mono() >= deadline:
                break
            self.sleep(SEEN_STEP_S)
        return _done(self._item(demo_id), "%s is running again." % name)

    def _signal(self, pid, start, project, sig):
        """One signal to one listed process, after looking at it again. True when it was sent
        or the process had already ended; False when the process is no longer what was listed."""
        handle = self.pin(pid)
        try:
            if not self.finder.still(pid, start, project):
                return not self.finder.alive(pid, start)
            try:
                self.kill(pid, sig, handle)
            except ProcessLookupError:
                return True
            except (OSError, ValueError) as exc:
                log("demos: a signal could not be sent (%s)" % type(exc).__name__)
                return False
            return True
        finally:
            if handle is not None:
                try:
                    os.close(handle)
                except OSError:
                    pass

    def _wait(self, procs, seconds):
        """Wait until none of `procs` is running, `seconds` at most. Returns the ones that still are."""
        deadline = self.mono() + seconds
        while True:
            left = [(pid, start) for pid, start in procs if self.finder.alive(pid, start)]
            if not left or self.mono() >= deadline:
                return left
            self.sleep(STEP_S)

    def _stop_processes(self, demo, who):
        """SIGTERM to the listening processes of one demo, then SIGKILL to what is left. Only
        those processes: a parent may be the agent that started the server."""
        sent = [(pid, start) for pid, start in demo.procs if self._signal(pid, start, demo.path, signal.SIGTERM)]
        left = self._wait(sent, TERM_WAIT_S)
        if left:
            sent = [(pid, start) for pid, start in left if self._signal(pid, start, demo.path, signal.SIGKILL)]
            self._wait(sent, KILL_WAIT_S)
        self.refresh()
        # Everything that was listed, whether it got a signal or not: one that changed under
        # Nadi's eyes was left alone, and if it still runs the stop did not do its work.
        left = [(pid, start) for pid, start in demo.procs if self.finder.alive(pid, start)]
        with self._lock:
            back = demo.id in self._found
        if left:
            log("demos: %s did not stop (%d of %d processes left)" % (demo.id, len(left), len(demo.procs)))
            self._journal("%s did not stop" % demo.name, who, "stop")
            return _answer(502, "failed", _NOT_STOPPED)
        if back:
            log("demos: %s was stopped and is listening again" % demo.id)
            self._journal("%s was stopped and came back" % demo.name, who, "stop")
            return _answer(502, "failed", _CAME_BACK)
        log("demos: %s was stopped (%d processes)" % (demo.id, len(demo.procs)))
        self._journal("%s was stopped" % demo.name, who, "stop")
        return _done(None, "%s is stopped." % demo.name)

    # ---- the buttons of a watched service

    def offers(self, spec, entry):
        """What can be done to this service now: some of "start", "restart" and "stop", in that
        order. `spec` is its `[[services]]` entry, `entry` what the snapshot says of it. Empty
        for a service without buttons, for Nadi's own, and while it is starting or stopping."""
        if spec["key"] not in self.buttons or spec["unit"] in self.own:
            return []
        state = entry.get("state")
        now = ("restart", "stop") if state in _RUNNING_STATES else ("start",) if state in _STOPPED_STATES else ()
        return [word for word in now if word in spec["buttons"]]

    def act_service(self, key, do, who):
        """Start, stop or restart the watched service `key`. Returns (http_status, body) with the
        body a dict as in API.md "Service buttons", without `service`, which the App adds.
        The key is looked up among the settings' own, and nothing else is done with it."""
        if not self.buttons:
            return _service_answer(503, "not-enabled")
        if do not in ("start", "stop", "restart"):
            return _service_answer(400, "bad-request")
        spec = self.buttons.get(key) if isinstance(key, str) else None
        if spec is None:
            return _service_answer(404, "no-such-service")
        if do not in spec["buttons"] or not unit_ok(spec["unit"]) or spec["unit"] in self.own:
            return _service_answer(409, "not-offered")
        if not self._acting.acquire(timeout=ACT_WAIT_S):
            return _service_answer(429, "busy")
        try:
            act = {"start": self._service_start, "stop": self._service_stop, "restart": self._service_restart}[do]
            status, body = act(spec["unit"], clean(spec["label"]) or spec["key"], who)
        finally:
            self._acting.release()
        body.pop("demo", None)
        return status, body

    def _service_stop(self, unit, name, who):
        state = self._state(unit)
        if state in _STOPPED_STATES:
            return _done(None, "%s is already stopped." % name)
        self.refresh()
        with self._lock:
            demo = next((d for d in self._found.values() if d.unit == unit), None)
        if demo is not None and self._usable(unit):
            return self._stop_unit(demo, who)           # it is in the demo list too, and keeps its row there
        target = Found("unit", unit, "/")
        target.name = target.project = name
        return self._end(target, who, service=True)

    def _service_start(self, unit, name, who):
        if self._state(unit) in _RUNNING_STATES:
            return _done(None, "%s is already running." % name)
        with self._lock:
            entry = dict(self._stopped.get(unit) or {})
        if entry and not entry.get("service") and self._usable(unit):
            return self._start_unit(unit, entry, who)   # stopped as a demo: its row turns with it
        return self._bring_up("start", unit, name, who)

    def _service_restart(self, unit, name, who):
        if self._state(unit) not in _RUNNING_STATES:
            return _service_answer(409, "not-running")
        return self._bring_up("restart", unit, name, who)

    def _bring_up(self, verb, unit, name, who):
        """`systemctl start` or `restart`, and a look at what came of it. A program that gives up
        at once is called running by systemd for a moment, so it is looked at twice."""
        before = self._run_of(unit)
        res = self.run(["systemctl", "--user", verb, "--", unit], SYSTEMCTL_S)
        state = self._state(unit)
        fell = False
        if state in _RUNNING_STATES:
            self.sleep(SETTLE_S)
            state = self._state(unit)
            fell = state not in _RUNNING_STATES
        after = self._run_of(unit)
        with self._lock:
            # Whether it worked or not, an old stop explains nothing any more.
            self._unexcuse(unit)
            self._mark(unit)
            self._save()
        self.refresh()
        done = "started" if verb == "start" else "restarted"
        # A restart that systemd refused leaves the old run going: that is no restart.
        fresh = after != before if after and before else res is not None and res[0] == 0
        if state in _RUNNING_STATES and fresh:
            log("services: %s was %s" % (unit, done))
            self._journal("%s was %s" % (name, done), who, verb)
            return _done(None, "%s is running again." % name)
        log("services: %s did not %s (systemctl %s, state %s)" % (
            unit, verb, "gave no answer" if res is None else "exit %s" % res[0], state or "unknown"))
        self._journal("%s did not %s" % (name, verb), who, verb)
        slow_one = res is None and state in ("activating", "deactivating")
        return _service_answer(502, "failed", _STILL_STARTING if slow_one else _FELL_OVER if fell
                               else _NOT_STARTED if verb == "start" else _NOT_RESTARTED)

    # ---- the journal

    @staticmethod
    def _asker(who):
        who = who if isinstance(who, dict) else {}
        return clean(who.get("name"), 40) or "Someone"

    def _journal(self, title, who, verb):
        """One journal entry for every stop and start, with who asked."""
        detail = "%s asked Nadi to %s it." % (self._asker(who), verb)
        try:
            self.store.add_event(self.clock(), "info", "action", title, detail)
        except Exception as exc:  # noqa: BLE001 - the stop happened either way
            log("the journal entry for a demo could not be written (%s: %s)" % (type(exc).__name__, exc))
        if self.on_event:
            try:
                self.on_event()
            except Exception:  # noqa: BLE001
                pass
