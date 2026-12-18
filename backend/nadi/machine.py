"""Run now, Install updates and Restart the server (API.md "Run now" and "The server card").

Three buttons that reach past Nadi's own account, so each one goes through systemd and a
polkit rule that `./deploy.sh root-setup` writes (`polkit_rules` below). Nadi itself never
gains a privilege: it asks systemd over D-Bus, and polkit answers for the few units the
settings name. Without the rule systemd says no, and the answer says how to allow it.

- Run now: `systemctl [--user] start --no-block <job>.service`. A user job needs nothing
  more; a system job needs the rule. Who pressed is remembered with the run systemd gave it
  (its InvocationID), so `started_by` names the run that was pressed for, and no other.
- Install updates: starts the root unit `nadi-upgrade.service`, which writes its result to
  /var/lib/nadi/upgrade.json. Whether it runs now comes from systemd, never from the file.
- Restart the server: `systemctl reboot`, offered only while the server would come back by
  itself. That is checked from files any account may read (/proc/mounts, /sys/block,
  /etc/fstab, /etc/crypttab), never by running a root program.

One press at a time, for every button (the lock is shared with the service buttons). No
restart while updates install, at most one restart in 10 minutes, remembered in the store so
a restart of Nadi does not forget it. Every press is written to the journal with who asked.
Nothing from a request reaches a command line: a job's unit comes from the settings, and the
other two names are fixed here.
"""

import json
import os
import re
import threading
import time

from . import slow
from .util import human_dur as _ago, log

STATE_KEY = "machine"           # the store's `state` table: the last restart and who ran which job
UPGRADE_UNIT = "nadi-upgrade.service"
UPGRADE_FILE = "/var/lib/nadi/upgrade.json"
UPGRADE_FILE_MAX = 4096
CHECK_EVERY_S = 300             # the lock-out checks
RESTART_GAP_S = 600             # at most one restart in this long
REBOOT_AFTER_S = 1.0            # the answer goes out first, then the reboot
LOOK_AFTER_S = 1.0              # after a start, systemd is asked again this much later
SYSTEMCTL_S = 20
ASK_S = 5
ACT_WAIT_S = 3.0                # a second press waits this long for the first one
MAX_RUNS = 64                   # jobs whose last press is remembered
NAME_MAX = 40

# polkit's words when systemd or logind say no because of it. `--no-ask-password` makes
# systemctl give up instead of waiting for a password nobody can type.
_DENIED_RE = re.compile(r"access denied|interactive authentication required|not authorized|"
                        r"permission denied|authentication is required", re.I)
_RUN_RE = re.compile(r"[0-9a-f]{32}")
_UNIT_RE = re.compile(r"[A-Za-z0-9:_.@\-]{1,120}")
# The instance of nadi-docker-restart@.service: a container's full id, 64 hex digits (never a name).
CONTAINER_UNIT_RE = r"^nadi-docker-restart@[0-9a-f]{64}\.service$"

# File systems without a device. Everything else whose first field names a device counts.
_DEVICE_TAGS = {"UUID": "by-uuid", "LABEL": "by-label", "PARTUUID": "by-partuuid", "PARTLABEL": "by-partlabel",
                "ID": "by-id"}

SAY_RESTART = {
    "encrypted": "The main disk is encrypted and may ask for its passphrase at boot, so the server might not "
                 "come back by itself.",
    "encrypted-mount": "%s is on an encrypted part of the main disk and may ask for its passphrase at boot, so "
                       "the server might not come back by itself.",
    "crypttab": "%s in /etc/crypttab asks for a passphrase at boot, so the server might not come back by itself.",
    "mount": "%s has no nofail in /etc/fstab. If its drive were missing, the server would not finish starting.",
    "cannot-check": "Nadi could not read %s, so it cannot tell whether the server would come back by itself.",
    "upgrading": "Updates are being installed. Restart once they are done.",
    "too-soon": "The server was restarted from here a few minutes ago. Wait 10 minutes between restarts.",
}
SAY_UPGRADE = {
    "no-helper": "The updates service is not installed on the server. ./deploy.sh root-setup installs it.",
}
_SAY = {
    "busy": "Another press is still under way. Try again in a moment.",
    "failed": "That did not work. Nadi's log on the server says why.",
    "no-permission": "The server does not let Nadi do that yet. Run ./deploy.sh root-setup to allow it.",
    "jobs-off": "No job here can be started from the page. That is switched on in the settings file.",
    "machine-off": "This Nadi has no server buttons. They are switched on in the settings file.",
    "no-such-job": "No job of that name can be started here.",
}


def _answer(status, error, say=None, **more):
    body = {"ok": False, "error": error, "say": say or _SAY[error]}
    body.update(more)
    return status, body


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value \
        and abs(value) != float("inf")


def clean(text, limit=NAME_MAX):
    """Someone's name or a path, tidied for one line of the page: printable, at most `limit`."""
    if not isinstance(text, str):
        return ""
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    return text[:limit]


def asker(who):
    who = who if isinstance(who, dict) else {}
    return clean(who.get("name")) or clean(who.get("device")) or "Someone"


def denied(res):
    """Did systemd or logind say no because polkit would not allow it?"""
    return res is not None and res[0] != 0 and bool(_DENIED_RE.search((res[2] or "") + (res[1] or "")))


# ---------------------------------------------------------------- would it come back by itself?

def _unescape(field):
    """/proc/mounts and /etc/fstab write a space as \\040, a tab as \\011 and so on."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def parse_fstab(text):
    """The lines of /etc/fstab or /proc/mounts -> [(device, mount point, type, [options])]."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        kind = parts[2] if len(parts) > 2 else "auto"
        opts = parts[3].split(",") if len(parts) > 3 else ["defaults"]
        out.append((_unescape(parts[0]), _unescape(parts[1]), kind, opts))
    return out


# A key file in /etc/crypttab that means "ask for the passphrase".
_ASKS = ("", "none", "-")


def crypttab_asks(text):
    """The names in /etc/crypttab the boot waits for and that ask for a passphrase: no key file
    (or `none`, `-`), and neither `nofail` nor `noauto` in the options."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        key = parts[2] if len(parts) > 2 else ""
        opts = parts[3].split(",") if len(parts) > 3 else []
        if "nofail" in opts or "noauto" in opts:
            continue
        if key in _ASKS:
            out.append(_unescape(parts[0]))
    return out


class Disks:
    """What /sys/block says about the block devices: which one is behind a name in /dev, what
    sits under it (device mapper's `slaves`), and which whole disk a partition belongs to."""

    def __init__(self, root):
        self.root = root
        self.disks = root.listdir("/sys/block")
        self.parent = {}              # partition -> its whole disk
        for disk in self.disks:
            for name in root.listdir("/sys/block/%s" % disk):
                if name.startswith(disk) and root.exists("/sys/block/%s/%s/partition" % (disk, name)):
                    self.parent[name] = disk
        self.dm_names = {}            # device mapper name (the one in /dev/mapper) -> dm-N
        for disk in self.disks:
            if disk.startswith("dm-"):
                name = root.text("/sys/block/%s/dm/name" % disk)
                if name:
                    self.dm_names[name] = disk

    def name_of(self, dev, depth=0):
        """The kernel's name for the device `dev` ("/dev/mapper/x", "UUID=...", "/dev/sda2"), or None."""
        if depth > 8 or not dev:
            return None
        tag, sep, value = dev.partition("=")
        if sep and tag in _DEVICE_TAGS:
            value = value.strip('"')
            if not value or "/" in value:
                return None
            return self.name_of("/dev/disk/%s/%s" % (_DEVICE_TAGS[tag], value), depth + 1)
        if not dev.startswith("/dev/"):
            return None
        if dev.startswith("/dev/mapper/"):
            return self.dm_names.get(dev[len("/dev/mapper/"):])
        path = self.root.p(dev)
        if os.path.islink(path):
            try:
                target = os.readlink(path)
            except OSError:
                return None
            return self.name_of("/dev/" + os.path.basename(target), depth + 1)
        name = dev[len("/dev/"):]
        return name if name in self.parent or name in self.disks else None

    def stack(self, name):
        """Every device the device `name` is built on, itself included."""
        seen = []
        todo = [name]
        while todo and len(seen) < 64:
            one = todo.pop()
            if one in seen:
                continue
            seen.append(one)
            disk = self.parent.get(one)
            if disk:
                todo.append(disk)
                continue
            todo.extend(self.root.listdir("/sys/block/%s/slaves" % one))
        return seen

    def bottom(self, name):
        """The whole disks under the device `name`."""
        return {n for n in self.stack(name) if n in self.disks and not n.startswith(("dm-", "md"))
                and not self.root.listdir("/sys/block/%s/slaves" % n)}

    def encrypted(self, name):
        for one in self.stack(name):
            if one.startswith("dm-"):
                uuid = self.root.text("/sys/block/%s/dm/uuid" % one) or ""
                if uuid.startswith("CRYPT-"):
                    return True
        return False


def lockout(root):
    """Would the server come back by itself after a restart? -> (why_not, say), (None, None) when yes.

    `encrypted`: the root file system sits on an encrypted device, or another file system on the
    same disk does, or /etc/crypttab has a line the boot waits for that asks for a passphrase:
    each may ask for a passphrase at boot. `mount`: a line of /etc/fstab that the boot waits for
    and that may fail. `cannot-check`: a file that says so could not be read."""
    mounts = root.all_text("/proc/mounts")
    if mounts is None:
        return "cannot-check", SAY_RESTART["cannot-check"] % "/proc/mounts"
    source = None
    for dev, point, _kind, _opts in parse_fstab(mounts):
        if point == "/":
            source = dev                    # the last one wins: what is mounted on top
    if not root.exists("/sys/block") or not root.listdir("/sys/block"):
        return "cannot-check", SAY_RESTART["cannot-check"] % "/sys/block"
    disks = Disks(root)
    top = disks.name_of(source) if source else None
    if top is None:
        return "cannot-check", SAY_RESTART["cannot-check"] % "which disk holds /"
    if disks.encrypted(top):
        return "encrypted", SAY_RESTART["encrypted"]
    under_root = disks.bottom(top)
    for dev, point, _kind, _opts in parse_fstab(mounts):
        name = disks.name_of(dev) if dev.startswith("/dev/") else None
        if name is not None and under_root and disks.bottom(name) & under_root and disks.encrypted(name):
            return "encrypted", SAY_RESTART["encrypted-mount"] % (clean(point, 80) or "A file system")

    if root.exists("/etc/crypttab"):
        crypttab = root.all_text("/etc/crypttab")
        if crypttab is None:
            return "cannot-check", SAY_RESTART["cannot-check"] % "/etc/crypttab"
        asks = crypttab_asks(crypttab)
        if asks:
            return "encrypted", SAY_RESTART["crypttab"] % (clean(asks[0], 80) or "A line")

    if root.exists("/etc/fstab"):
        fstab = root.all_text("/etc/fstab")
        if fstab is None:
            return "cannot-check", SAY_RESTART["cannot-check"] % "/etc/fstab"
    else:
        fstab = ""                          # no fstab: the boot waits for nothing in it
    for dev, point, kind, opts in parse_fstab(fstab):
        if point == "/" or kind == "swap" or point in ("none", "swap"):
            continue
        if "nofail" in opts or "noauto" in opts:
            continue
        tag = dev.partition("=")[0] if "=" in dev else None
        if not dev.startswith("/dev/") and tag not in _DEVICE_TAGS:
            continue                        # tmpfs, proc, a network share: no drive to be missing
        name = disks.name_of(dev)
        if name is not None and under_root and disks.bottom(name) <= under_root:
            continue                        # on the same disk as /: if it is missing, so is /
        return "mount", SAY_RESTART["mount"] % (clean(point, 80) or "A drive")
    return None, None


# ---------------------------------------------------------------- the updates' result

def read_upgrade(root, running):
    """`machine.upgrade.last` from the file the root unit writes, or None when there is none,
    it is damaged, or it is of another version. A file that says `running` while systemd says
    the unit is not is a run that did not end (the power went, say)."""
    data = root.all(UPGRADE_FILE)
    if data is None or len(data) > UPGRADE_FILE_MAX:
        return None
    try:
        doc = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(doc, dict) or doc.get("version") != 1:
        return None
    result = doc.get("result")
    started, ended = doc.get("started"), doc.get("ended")
    packages = doc.get("packages")
    if not _num(packages) or packages < 0 or packages != int(packages):
        packages = None
    else:
        packages = int(packages)
    if result == "running":
        if running or not _num(started):
            return None                     # this run is still going: `last` is the one before, unknown
        return {"ts": round(float(started), 1), "result": "failed", "packages": None,
                "say": "The last update did not finish: the server stopped while it ran."}
    if result not in ("done", "failed", "busy") or not _num(ended):
        return None
    if result == "done":
        say = ("%d packages were updated." % packages if packages and packages != 1
               else "1 package was updated." if packages == 1
               else "Everything was up to date already." if packages == 0
               else "The updates were installed.")
    elif result == "busy":
        say = "Another program was installing updates, so nothing was installed. Try again later."
    else:
        say = "The updates did not install. The updates service's log on the server says why."
    return {"ts": round(float(ended), 1), "result": result, "packages": packages, "say": say}


# ---------------------------------------------------------------- the polkit rule

def system_units(watch):
    """The system units the rule lets Nadi's account start, sorted: the jobs with `run = true`
    and, when `upgrade` is on, the updates service."""
    units = set()
    for job in (watch or {}).get("jobs") or []:
        if job.get("run") is True and job.get("scope") == "system":
            units.add(job["unit"] + ".service")
    machine = ((watch or {}).get("actions") or {}).get("machine") or {}
    if machine.get("upgrade") is True:
        units.add(UPGRADE_UNIT)
    return sorted(u for u in units if _UNIT_RE.fullmatch(u))


def polkit_rules(user, watch):
    """The text of /etc/polkit-1/rules.d/50-nadi.rules for Nadi's account `user`.

    Lets that one account start exactly the units of `system_units`, any
    `nadi-docker-restart@<id>.service` whose instance is a container's full id (64 hex digits) while
    `[containers] restart` is on, and restart the machine while `[actions.machine] restart`
    is on. Nothing else: no stop, no other verb, no other unit, no other account.
    Returns None when nothing is on (then no rule is needed)."""
    if not isinstance(user, str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
        raise ValueError("not an account name: %r" % (user,))
    watch = watch or {}
    units = system_units(watch)
    containers = bool((watch.get("containers") or {}).get("restart"))
    reboot = bool(((watch.get("actions") or {}).get("machine") or {}).get("restart"))
    if not (units or containers or reboot):
        return None
    lines = [
        "// Written by Nadi's ./deploy.sh root-setup from the settings file. Do not edit it here:",
        "// change the settings and run root-setup again. ./deploy.sh root-setup undo removes it.",
        "//",
        "// Lets the account Nadi runs as start these few system units, and nothing else.",
        "polkit.addRule(function (action, subject) {",
        "    if (subject.user !== %s) {" % json.dumps(user),
        "        return polkit.Result.NOT_HANDLED;",
        "    }",
    ]
    if units or containers:
        lines += [
            '    if (action.id === "org.freedesktop.systemd1.manage-units" &&',
            '            action.lookup("verb") === "start") {',
            '        var unit = action.lookup("unit");',
        ]
        if units:
            lines.append("        var units = %s;" % json.dumps(units))
            lines.append("        if (units.indexOf(unit) >= 0) {")
            lines.append("            return polkit.Result.YES;")
            lines.append("        }")
        if containers:
            lines.append("        if (typeof unit === \"string\" && /%s/.test(unit)) {" % CONTAINER_UNIT_RE)
            lines.append("            return polkit.Result.YES;")
            lines.append("        }")
        lines.append("    }")
    if reboot:
        lines += [
            '    if (action.id === "org.freedesktop.login1.reboot" ||',
            '            action.id === "org.freedesktop.login1.reboot-multiple-sessions") {',
            "        return polkit.Result.YES;",
            "    }",
        ]
    lines += ["    return polkit.Result.NOT_HANDLED;", "});", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- the buttons

class Machine:
    """The server card and Run now. One per App."""

    def __init__(self, watch, store, root, run=None, on_event=None, acting=None, on_upgraded=None):
        """`watch` is the checked settings. `acting` is the lock every button shares (one press
        at a time); `run` stands in for slow.run in the tests. `on_upgraded` is called after an
        upgrade ends, so the count of pending updates is taken again then, not up to an hour later."""
        watch = watch or {}
        self.store = store
        self.root = root
        self.run = run or slow.run
        self.on_event = on_event
        self.on_upgraded = on_upgraded
        self.acting = acting or threading.Lock()
        self.clock = time.time
        self.sleep = time.sleep
        self.spawn = lambda fn: threading.Thread(target=fn, name="nadi-reboot", daemon=True).start()
        actions = watch.get("actions") or {}
        machine = actions.get("machine") or {}
        self.upgrade_on = machine.get("upgrade") is True
        self.restart_on = machine.get("restart") is True
        self.on = self.upgrade_on or self.restart_on
        self.jobs = {j["key"]: j for j in watch.get("jobs") or [] if j.get("run") is True}
        self.jobs_on = bool(self.jobs)
        self._lock = threading.Lock()         # guards what is below; never held while a program runs
        self._pressing = set()                # job keys whose press is under way
        self._rebooting = False
        self._checked = None                  # monotonic time of the last lock-out check
        self._lockout = ("cannot-check", SAY_RESTART["cannot-check"] % "the disks")
        self._unit = None                     # what systemd says of the updates service, None = not asked
        self._last = None
        self.restart_ts = None
        self.runs = {}                        # job key -> {"who", "ts", "before", "run"}
        self.upgrade_seen = False             # the last upgrade result written to the journal
        self._load()

    # ---- what is remembered

    def _load(self):
        try:
            saved = self.store.get(STATE_KEY)
        except Exception:  # noqa: BLE001 - a store that can't be read costs the memory, not the start
            saved = None
        saved = saved if isinstance(saved, dict) else {}
        ts = saved.get("restart_ts")
        self.restart_ts = float(ts) if _num(ts) and ts > 0 else None
        runs = saved.get("runs")
        for key, entry in (runs.items() if isinstance(runs, dict) else ()):
            if key not in self.jobs or not isinstance(entry, dict) or not _num(entry.get("ts")):
                continue
            row = {"who": clean(entry.get("who")) or "Someone", "ts": float(entry["ts"]), "before": None, "run": None}
            for name in ("before", "run"):
                if isinstance(entry.get(name), str) and _RUN_RE.fullmatch(entry[name]):
                    row[name] = entry[name]
            self.runs[key] = row
        seen = saved.get("upgrade_seen", False)
        if seen is None or (isinstance(seen, list) and len(seen) == 2 and all(_num(v) for v in seen)):
            self.upgrade_seen = seen

    def _save(self):
        """Call with the lock held."""
        try:
            self.store.set(STATE_KEY, {"restart_ts": self.restart_ts, "runs": self.runs,
                                       "upgrade_seen": self.upgrade_seen})
        except Exception as exc:  # noqa: BLE001 - not being able to save must not undo a press
            log("the server card's memory could not be saved (%s: %s)" % (type(exc).__name__, exc))

    def _journal(self, title, detail, level="info", kind="action"):
        try:
            self.store.add_event(self.clock(), level, kind, title, detail)
        except Exception as exc:  # noqa: BLE001 - what was done is done either way
            log("a journal entry could not be written (%s: %s)" % (type(exc).__name__, exc))
        if self.on_event:
            try:
                self.on_event()
            except Exception:  # noqa: BLE001
                pass

    # ---- looking

    def _show(self, unit, user=False):
        """A few properties of one unit, or None when systemd did not answer."""
        argv = ["systemctl"] + (["--user"] if user else []) + [
            "show", "--timestamp=unix", "--no-pager", "-p",
            "Id,LoadState,ActiveState,InvocationID,ExecMainStartTimestamp,ActiveEnterTimestamp,"
            "StateChangeTimestamp", "--", unit]
        res = self.run(argv, ASK_S)
        if res is None or (res[0] != 0 and not res[1]):
            return None
        return slow.parse_show(res[1]).get(unit) or {}

    @staticmethod
    def _since(props):
        for name in ("ExecMainStartTimestamp", "ActiveEnterTimestamp", "StateChangeTimestamp"):
            ts = slow.unix_ts((props or {}).get(name))
            if ts is not None:
                return round(ts, 1)
        return None

    @staticmethod
    def _running(props):
        return (props or {}).get("ActiveState") in ("activating", "active", "deactivating", "reloading")

    def look(self, force=False):
        """The 30 second check: is the updates service running, what did it last say, and (every
        5 minutes) would the server come back by itself. Only on a Nadi with the server card."""
        if not self.on:
            return
        unit = self._show(UPGRADE_UNIT)
        running = self._running(unit) if unit is not None else False
        last = read_upgrade(self.root, running)
        mono = time.monotonic()
        check = None
        if self.restart_on and (force or self._checked is None or mono - self._checked >= CHECK_EVERY_S):
            try:
                check = lockout(self.root)
            except Exception as exc:  # noqa: BLE001 - a file of an odd shape must not cost the page
                log("the restart checks failed (%s: %s)" % (type(exc).__name__, exc))
                check = ("cannot-check", SAY_RESTART["cannot-check"] % "the disks")
        with self._lock:
            if unit is not None:
                self._unit = unit
            self._last = last
            if check is not None:
                self._lockout, self._checked = check, mono
            note = self._upgrade_ended(last, running)
            if note:
                self._save()
        if note:
            self._journal(*note)
            if self.on_upgraded:
                try:
                    self.on_upgraded()
                except Exception as exc:  # noqa: BLE001 - the count is a nicety; the hourly look still runs
                    log("the updates count could not be taken again (%s: %s)" % (type(exc).__name__, exc))

    def _upgrade_ended(self, last, running):
        """A journal entry for an upgrade that ended since the last look, or None. Call with the
        lock held. On the very first look the result is only remembered."""
        mark = [last["ts"], last["result"] == "done"] if last and not running else None
        if mark is None or mark == self.upgrade_seen:
            return None
        first = self.upgrade_seen is False
        self.upgrade_seen = mark
        if first:
            return None
        level = "info" if last["result"] == "done" else "watch"
        title = {"done": "Updates were installed", "busy": "Updates waited for another program"}.get(
            last["result"], "Updates did not install")
        return title, last["say"], level, "update"

    def view(self):
        """`machine` of the snapshot."""
        if not self.on:
            return {"upgrade": {"offered": False, "why_not": "off", "say": None, "running": False, "since": None,
                                "last": None},
                    "restart": {"offered": False, "why_not": "off", "say": None, "last_ts": None}}
        with self._lock:
            unit = self._unit
            running = self._running(unit)
            # Before systemd has been asked, or when it did not know the unit: not installed.
            up_why = "off" if not self.upgrade_on else None if (unit or {}).get("LoadState") == "loaded" \
                else "no-helper"
            upgrade = {"offered": up_why is None, "why_not": up_why, "say": SAY_UPGRADE.get(up_why),
                       "running": running, "since": self._since(unit) if running else None, "last": self._last}
            why, say = self._restart_why(running)
            restart = {"offered": why is None, "why_not": why, "say": say,
                       "last_ts": round(self.restart_ts, 1) if self.restart_ts else None}
        return {"upgrade": upgrade, "restart": restart}

    def _restart_why(self, upgrading):
        """Call with the lock held."""
        if not self.restart_on:
            return "off", None
        why, say = self._lockout
        if why:
            return why, say
        if upgrading:
            return "upgrading", SAY_RESTART["upgrading"]
        if self.restart_ts is not None and abs(self.clock() - self.restart_ts) < RESTART_GAP_S:
            return "too-soon", SAY_RESTART["too-soon"]
        return None, None

    # ---- Run now

    def job_fields(self, spec, props, job):
        """`running_since`, `started_by` and `can_run` of one job, from its service's properties
        (`props`, from the jobs check) and what `job_from_props` made of them."""
        key = spec["key"]
        running = bool(job.get("running"))
        out = {"running_since": self._since(props) if running else None, "started_by": None, "can_run": False}
        changed = False
        with self._lock:
            rec = self.runs.get(key)
            if rec is not None:
                current = (props or {}).get("InvocationID") or ""
                current = current if _RUN_RE.fullmatch(current) else None
                if rec["run"] is None and current and current != rec["before"]:
                    start = slow.unix_ts((props or {}).get("ExecMainStartTimestamp"))
                    if start is not None and start >= rec["ts"] - 2:
                        rec["run"], changed = current, True        # the run the press started
                if rec["run"] is not None and current is not None:
                    mine = current == rec["run"]
                else:
                    # systemd forgot the run's id: go by time. A timer run after the press is not it.
                    trigger = slow.unix_ts((props or {}).get("LastTriggerUSec"))
                    last = job.get("last_ts")
                    mine = (rec["run"] is not None and not running and _num(last) and last >= rec["ts"] - 2
                            and (trigger is None or trigger < rec["ts"]))
                if mine:
                    out["started_by"] = rec["who"]
            if key in self.jobs:
                out["can_run"] = not running and key not in self._pressing
            if changed:
                self._save()
        return out

    def run_job(self, key, who, refresh=None):
        """"Run now" for the job `key`: (http_status, body) as in API.md, `job` left for the App to
        add. `refresh` is called after the start, so the jobs check has seen it."""
        if not self.jobs_on:
            return _answer(503, "not-enabled", _SAY["jobs-off"])
        spec = self.jobs.get(key) if isinstance(key, str) else None
        if spec is None:
            return _answer(404, "no-such-job")
        unit = spec["unit"] + ".service"
        user = spec["scope"] == "user"
        if not _UNIT_RE.fullmatch(unit):
            return _answer(404, "no-such-job")
        label = clean(spec.get("label"), 60) or key
        if not self.acting.acquire(timeout=ACT_WAIT_S):
            return _answer(429, "busy")
        with self._lock:
            self._pressing.add(key)
        try:
            before = self._show(unit, user)
            if before is not None and self._running(before):
                since = self._since(before)
                ago = " since %s ago" % _ago(self.clock() - since) if since else ""
                return 200, {"ok": True, "say": "%s is already running%s." % (label, ago)}
            run_before = (before or {}).get("InvocationID") or None
            now = self.clock()
            res = self.run(["systemctl"] + (["--user"] if user else []) +
                           ["--no-ask-password", "start", "--no-block", "--", unit], SYSTEMCTL_S)
            name = asker(who)
            if res is None or res[0] != 0:
                log("run now: %s did not start (%s)" % (unit, "no answer" if res is None else
                                                          "exit %s: %s" % (res[0], clean(res[2], 200))))
                self._journal("%s did not start" % label, "%s asked Nadi to run it now." % name)
                if not user and denied(res):
                    return _answer(502, "no-permission", "The server does not let Nadi start %s yet. Run "
                                   "./deploy.sh root-setup to allow it." % label)
                return _answer(502, "failed", "systemd would not start %s. Nadi's log on the server says why."
                               % label)
            self.sleep(LOOK_AFTER_S)
            after = self._show(unit, user) or {}
            run_now = after.get("InvocationID") or None
            with self._lock:
                self.runs[key] = {"who": name, "ts": round(now, 1),
                                  "before": run_before if run_before and _RUN_RE.fullmatch(run_before) else None,
                                  "run": run_now if run_now and run_now != run_before and _RUN_RE.fullmatch(run_now)
                                  else None}
                if len(self.runs) > MAX_RUNS:
                    for old in sorted(self.runs, key=lambda k: self.runs[k]["ts"])[:-MAX_RUNS]:
                        del self.runs[old]
                self._save()
            log("run now: %s was started" % unit)
            self._journal("%s was started" % label, "%s started it from Nadi." % name)
        finally:
            with self._lock:
                self._pressing.discard(key)
            self.acting.release()
        if refresh:
            refresh()
        return 200, {"ok": True, "say": "%s is running. Its row shows how it went." % label}

    # ---- Install updates and Restart the server

    def act(self, do, who):
        """"Install updates" (`do` = "upgrade") or "Restart the server" ("restart"):
        (http_status, body) as in API.md "The server card"."""
        if not self.on:
            return _answer(503, "not-enabled", _SAY["machine-off"])
        if do not in ("upgrade", "restart"):
            return _answer(400, "bad-request", "Nadi could not read that request.")
        if not self.acting.acquire(timeout=ACT_WAIT_S):
            return _answer(429, "busy")
        try:
            with self._lock:
                rebooting = self._rebooting
            if rebooting:
                return _answer(429, "busy")
            self.look(force=True)               # a press acts on what is true now, not 30 seconds ago
            card = self.view()
            if do == "upgrade":
                return self._upgrade(card, who)
            return self._restart(card, who)
        finally:
            self.acting.release()

    def _upgrade(self, card, who):
        part = card["upgrade"]
        if part["running"]:
            since = part["since"]
            ago = ", since %s ago" % _ago(self.clock() - since) if since else ""
            return 200, {"ok": True, "machine": card, "say": "Updates are being installed already%s." % ago}
        if not part["offered"]:
            return _answer(409, "not-offered", part["say"] or "Install updates is not switched on in the settings "
                           "file.", why_not=part["why_not"])
        name = asker(who)
        res = self.run(["systemctl", "--no-ask-password", "start", "--no-block", "--", UPGRADE_UNIT], SYSTEMCTL_S)
        if res is None or res[0] != 0:
            log("install updates: %s did not start (%s)" % (UPGRADE_UNIT, "no answer" if res is None else
                                                            "exit %s: %s" % (res[0], clean(res[2], 200))))
            self._journal("Updates did not start", "%s asked Nadi to install them." % name)
            if denied(res):
                return _answer(502, "no-permission", "The server does not let Nadi install updates yet. Run "
                               "./deploy.sh root-setup to allow it.")
            return _answer(502, "failed", "The updates service did not start. Nadi's log on the server says why.")
        log("install updates: started by %s" % name)
        self._journal("Installing updates", "%s asked Nadi to install them." % name)
        self.sleep(LOOK_AFTER_S)
        self.look()
        return 200, {"ok": True, "machine": self.view(),
                     "say": "Updates are being installed. This card says when they are done."}

    def _restart(self, card, who):
        part = card["restart"]
        if not part["offered"]:
            return _answer(409, "not-offered", part["say"] or "Restart the server is not switched on in the "
                           "settings file.", why_not=part["why_not"])
        # logind answers this without asking anyone: "yes" only when polkit lets this account
        # restart the machine. Only that exact answer goes on. No answer, an error, or any other
        # word ("challenge", "no", "na") refuses here, before anything is written or planned.
        res = self.run(["busctl", "call", "--system", "org.freedesktop.login1", "/org/freedesktop/login1",
                        "org.freedesktop.login1.Manager", "CanReboot"], ASK_S)
        can = (res[1] or "").strip() if res is not None and res[0] == 0 else None
        if can != 's "yes"':
            if can is None:
                log("restart: logind did not say whether Nadi may restart the server (%s)" % (
                    "no answer" if res is None else "exit %s: %s" % (res[0], clean(res[2], 120))))
                self._journal("The server was not restarted", "%s asked Nadi to restart it." % asker(who))
                return _answer(502, "failed", "Nadi could not ask the server whether it may restart it, so it "
                               "did not. Try again in a moment.")
            log("restart: logind says %s" % clean(can, 40))
            self._journal("The server was not restarted", "%s asked Nadi to restart it." % asker(who))
            return _answer(502, "no-permission", "The server does not let Nadi restart it yet. Run "
                           "./deploy.sh root-setup to allow it.")
        name = asker(who)
        now = self.clock()
        self._journal("Restarted from Nadi", "Restarted from Nadi by %s." % name)
        with self._lock:
            self.restart_ts = round(now, 1)
            self._rebooting = True
            self._save()
        log("restart: asked by %s" % name)
        self.spawn(self._reboot)
        return 200, {"ok": True, "machine": self.view(),
                     "say": "The server is restarting. It takes a minute or two, and this page comes back by itself."}

    def _reboot(self):
        """A second after the answer went out: the restart itself. When it is refused, the journal
        says so and the 10 minutes are forgotten, so it can be tried again."""
        self.sleep(REBOOT_AFTER_S)
        res = self.run(["systemctl", "--no-ask-password", "reboot"], SYSTEMCTL_S)
        if res is not None and res[0] == 0:
            return                              # the server is going down
        why = ("the server does not let Nadi restart it yet, see ./deploy.sh root-setup" if denied(res)
               else "systemd did not answer" if res is None else clean(res[2], 120) or "exit %s" % res[0])
        log("restart: did not happen (%s)" % why)
        with self._lock:
            self.restart_ts = None
            self._rebooting = False
            self._save()
        self._journal("The server did not restart", "The restart from Nadi was refused: %s." % why, level="watch")
