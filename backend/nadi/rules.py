"""The verdict: thresholds from API.md turned into issues, a headline and a sentence.

Pure: a snapshot and a little state go in, issues come out. The state dict
remembers since when a condition has held ("held 2 min" rules) and since when
each issue has been showing. Nothing here reads a file or the clock.

Every text in here is read by a person on a phone: plain, short, no jargon.
"""

import math

from .util import ConfigError, human_bytes, human_dur

LEVELS = {"ok": 0, "watch": 1, "warn": 2, "crit": 3}
HEADLINES = {
    "ok": "At peace",
    "watch": "A little restless",
    "warn": "Needs a look",
    "crit": "In distress",
}

HOLD_S = 120           # "held 2 min"
# API.md says CPU crit is "at once". Measured on a laptop used as a server: the package
# sensor reads 95 to 98 degrees for a single 2-second sample on ordinary short bursts,
# with the fans still at rest, several times an hour. That flashed "In distress" for
# nothing. So crit needs 10 seconds in a row. Set this to 0 for the literal rule.
CPU_CRIT_HOLD_S = 10
BOOT_GRACE_S = 120     # right after a boot, services are still starting
CONTAINERS_KEEP_S = 600  # container issues are kept this long while the helper's file is not fresh

# watch, warn, crit
CPU_TEMP = (80.0, 90.0, 97.0)
SSD_TEMP = (70.0, 78.0, 83.0)
MEM_AVAILABLE = (15.0, 8.0, 4.0)
SWAP_USED = (50.0, 80.0)
DISK_USED = (80.0, 90.0, 95.0)
BATTERY_HEALTH = 70.0
BATTERY_LOW = 20.0
DISK_DAYS = 14.0       # watch when the outlook says the main disk is full within this many days

# The marks as the settings file names them (`[thresholds]`), with the values above as defaults.
# The holding times above are not in here: they are the same for every machine.
DEFAULT_THRESHOLDS = {
    "cpu_temp": list(CPU_TEMP), "ssd_temp": list(SSD_TEMP), "mem_available": list(MEM_AVAILABLE),
    "swap_used": list(SWAP_USED), "disk_used": list(DISK_USED),
    "battery_health": BATTERY_HEALTH, "battery_low": BATTERY_LOW, "disk_days": DISK_DAYS,
}

# What a list of marks must look like: how many numbers, which way they run, and the highest
# number that still makes sense (150 for degrees, 100 for percent).
_MARK_LISTS = {
    "cpu_temp": (3, "rising", 150),
    "ssd_temp": (3, "rising", 150),
    "mem_available": (3, "falling", 100),
    "swap_used": (2, "rising", 100),
    "disk_used": (3, "rising", 100),
}
_COUNT_WORDS = {2: "two", 3: "three"}


def _num(value):
    """A real, finite number. In Python True is also an int, and TOML can write inf and nan."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _plain(value):
    """A number the way a person wrote it: 80, not 80.0."""
    return "%g" % value


def check_thresholds(table):
    """The `[thresholds]` table of the settings file, checked -> a dict shaped like
    DEFAULT_THRESHOLDS. None (no table) gives the defaults. A key left out keeps its default.
    Anything wrong raises util.ConfigError with a sentence that names the key."""
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_THRESHOLDS.items()}
    if table is None:
        return out
    if not isinstance(table, dict):
        raise ConfigError("[thresholds] must be a table")
    for key in table:
        if key not in DEFAULT_THRESHOLDS:
            raise ConfigError("[thresholds] has an unknown key %r (known: %s)" % (key, ", ".join(DEFAULT_THRESHOLDS)))
    for key, value in table.items():
        where = "[thresholds] %s" % key
        if key in _MARK_LISTS:
            count, order, top = _MARK_LISTS[key]
            like = "[%s]" % ", ".join(_plain(n) for n in DEFAULT_THRESHOLDS[key])
            if not isinstance(value, list) or len(value) != count or not all(_num(n) for n in value):
                raise ConfigError("%s must be a list of %s numbers, like %s" % (where, _COUNT_WORDS[count], like))
            for n in value:
                if not 0 <= n <= top:
                    raise ConfigError("%s has %s, which is outside 0 to %d" % (where, _plain(n), top))
            # Two marks that are the same would hide the lower level for good, so that is refused too.
            pairs = list(zip(value, value[1:]))
            if not all((a < b) if order == "rising" else (a > b) for a, b in pairs):
                raise ConfigError("%s must be %s, like %s (it is [%s])" % (
                    where, order, like, ", ".join(_plain(n) for n in value)))
            out[key] = [float(n) for n in value]
        elif key == "disk_days":
            if not _num(value) or value < 0:
                raise ConfigError("%s must be a number of days, 0 or more (0 switches it off)" % where)
            out[key] = float(value)
        else:
            if not _num(value) or not 1 <= value <= 100:
                raise ConfigError("%s must be a number between 1 and 100, not %s" % (
                    where, _plain(value) if _num(value) else repr(value)))
            out[key] = float(value)
    return out


def _level_for(value, marks, falling=False):
    """Highest level whose mark the value has reached (or fallen below, if `falling`)."""
    names = ("watch", "warn", "crit")
    found = None
    for name, mark in zip(names, marks):
        if mark is None:
            continue
        if (value < mark) if falling else (value >= mark):
            found = name
    return found


def _deg(c):
    return "%d °C" % round(c)


def _span(seconds):
    """A rough length of time that may be long: human_dur, then months and years."""
    days = seconds / 86400.0
    if days < 60:
        return human_dur(seconds)
    if days < 730:
        return "%d months" % round(days / 30.44)
    return "%d years" % round(days / 365.25)


def _ahead(seconds):
    """How far off a moment is: 'in about 5 hours'. Always relative, never a clock time: the
    sentence is built again on every reading, and it is read in other time zones."""
    text = _span(seconds)
    return "in %s" % text if text == "a few seconds" else "in about %s" % text


def _times(n):
    return "once" if n == 1 else "twice" if n == 2 else "%d times" % n


# ---- what happens next
#
# One plain sentence or two for an issue, and whether it usually mends itself (True), stays
# until a person acts (False) or cannot be told (None). Only what Nadi's own readings say:
# a sentence that might be wrong is left out.

def _heat_next(now_c, limit_c, eases, part):
    """A hot part cools when it has less to do. When the part's own limit is known, say what it
    does there: `limit_c` is where it starts to slow itself down."""
    if not _num(limit_c) or limit_c <= 0:
        return eases
    if now_c >= limit_c:
        return "%s It is at the heat where the %s slows itself down to stay safe." % (eases, part)
    return "%s At %s the %s slows itself down to stay safe." % (eases, _deg(limit_c), part)


def _disk_outlook(snap):
    """The outlook for the main disk -> (state, seconds until it is full). The state is None when
    there is no outlook at all; the seconds are only set when it is growing towards full."""
    disk = (snap.get("forecast") or {}).get("disk")
    if not isinstance(disk, dict):
        return None, None
    state = disk.get("state")
    if state != "ok":
        return state, None
    days = disk.get("days_to_full")
    if not _num(days) or days < 0:
        return None, None
    return "ok", days * 86400.0


def _disk_next(outlook, full_in):
    if full_in is not None:
        return "At this rate the disk is full %s. Nothing frees space by itself." % _ahead(full_in), False
    if outlook == "steady":
        return "It has stopped growing for now. Nothing frees space by itself.", False
    if outlook == "shrinking":
        return "It has been getting emptier lately. If that goes on, this clears by itself.", None
    return "Nothing frees space by itself. A full disk stops programs from saving their work.", False


def _battery_next(left_s):
    back = "It charges by itself when the power is back."
    if left_s:
        return "At this rate the battery is empty %s, and then the server switches off. %s" % (_ahead(left_s), back)
    return "It runs until the battery is empty, and then the server switches off. %s" % back


def _health_next(snap):
    """A worn battery stays worn. The outlook, when it has one, says how fast it is wearing."""
    rate = ""
    wear = (snap.get("forecast") or {}).get("battery")
    if isinstance(wear, dict) and wear.get("state") == "ok" and _num(wear.get("per_year_pct")):
        loss = round(-wear["per_year_pct"])
        if loss >= 1:
            rate = ", and at this rate it holds about %d%% less each year" % loss
    return ("A worn battery does not get better%s. "
            "It still works, only for a shorter time without mains power." % rate)


def _service_next(svc, state):
    """A watched service that is down. `auto_restart` says whether systemd is set to start it
    again after a crash, `restarts` how often it has done so since the service was last started
    by hand. State `failed` means systemd is not trying any more."""
    auto, n = svc.get("auto_restart"), svc.get("restarts")
    tries = _times(n) if _num(n) and n >= 1 else None
    stays = "It stays down until someone starts it."
    if state == "failed":
        if auto and tries:
            return "systemd started it again %s and then gave up. %s" % (tries, stays), False
        if auto:
            return "systemd is not starting it again. %s" % stays, False
        if auto is False:
            return "systemd is not set to start it again by itself. %s" % stays, False
        return stays, False
    if state == "activating":
        if auto and tries:
            return ("systemd keeps starting it again by itself, %s so far. "
                    "This clears as soon as it stays up." % tries), True
        if auto:
            return "It is still starting. If this try fails, systemd starts it again by itself.", True
        if auto is False:
            return "It is still starting. If this try fails, it stays down until someone starts it.", None
        return None, None
    if state == "inactive":
        return "It ended or was stopped, and systemd is not starting it again. %s" % stays, False
    if state == "missing":
        return ("Nothing brings it back by itself. It has to be installed again, "
                "or taken off Nadi's list in the settings."), False
    if state == "down":
        # A probe: Nadi sees an answer or none, not the program behind it.
        return ("Nadi only asks it for an answer, so it cannot tell whether anything starts it again. "
                "This clears as soon as it answers."), None
    return None, None


def _door_next(detail):
    """A closed way in. A door entry does not say which kind it is, so the port kind is known
    by the detail app.py writes for it. Any other wording gets the sentence that is true for all."""
    if detail.startswith("Nothing is listening on port"):
        return ("It stays closed until the program behind it runs again. "
                "Nadi cannot tell whether anything starts that program by itself."), None
    return "Nadi keeps checking. This clears by itself as soon as this way in works again.", None


def _share_next(detail):
    """A network folder that cannot be opened: which half is missing is in app.py's detail."""
    if detail.startswith("Nothing is listening on port"):
        return ("It cannot be opened until Samba, the program that shares it, runs again. "
                "Nadi cannot tell whether anything starts Samba by itself."), None
    return ("This clears once the drive is connected and mounted on the server again. "
            "Nadi cannot tell whether that happens by itself."), None


def _job_next(job, now, failed):
    """When a job runs again, from its timer. `failed`: the issue is a failed last run (it clears
    when a run goes well); otherwise the job is overdue (it clears when any run finishes)."""
    when = job.get("next_ts")
    if job.get("running"):
        first, run = "It is running again right now.", "this run"
    elif _num(when) and when > now:
        first, run = "It runs again %s." % _ahead(when - now), "that run"
    elif _num(when):
        first, run = "It is due to run again now.", "that run"
    elif failed:
        return "No next run is set. This stays until it is run by hand and goes well.", False
    else:
        return "No next run is set. It stays overdue until it is run by hand.", False
    if failed:
        return "%s If %s goes well, this clears by itself." % (first, run), True
    return "%s This clears when %s finishes." % (first, run), True


def _container_issue(item):
    """The issue for a container containers.py judged as trouble (`ok` false): the arguments of
    `add`. Its policy says it should run, and it does not, or it keeps restarting."""
    name = item.get("name")
    st = item.get("state")
    tries = _times(item.get("restarts")) if _num(item.get("restarts")) and item["restarts"] >= 1 else None
    if st == "running":
        detail = "it restarted 3 times or more in the last 10 minutes"
        title = "%s keeps restarting" % name
        say = "%s, a container, keeps restarting." % name
        then, heals = ("Docker starts it again by itself each time, and each time it stops again. "
                       "It stays this way until someone looks."), False
    else:
        title = "%s is not running" % name
        say = "%s, a container, is not running." % name
        if st == "restarting":
            detail = "Docker is starting it again" + (", %s so far" % tries if tries else "")
            then, heals = "Docker keeps starting it again by itself. This clears as soon as it stays up.", True
        elif st == "paused":
            detail = "it is paused"
            then, heals = "It stays paused until someone resumes it.", False
        elif st == "created":
            detail = "it was made but never started"
            then, heals = "It stays this way until someone starts it.", False
        else:
            detail = "it has ended" if st in ("exited", "dead") else "it is %s" % st
            then, heals = ("Docker did not start it again: it was stopped by hand, or Docker gave up. "
                           "It stays down until someone starts it."), False
    return {"key": "container.%s" % name, "level": "warn", "title": title, "detail": detail, "say": say,
            "kind": "container",
            "event": (title, detail[:1].upper() + detail[1:] + "."),
            "clear": ("%s is back" % name, "It is running steadily again."),
            "appear_s": 0, "clear_s": 0, "next": then, "self_heals": heals}


def _containers(cont, state, settled, blind, quiet, add, now):
    """Container issues. Judged only from a fresh file (`state` "ok"). While the root helper's
    file is old, unreadable or says Docker is down, no new issue starts and the ones that were
    showing stay as they were (`state["containers"]` keeps them), for 10 minutes. Then, or at
    once when the file is missing (the helper is gone), they are dropped without a line: Nadi
    cannot tell whether they are mended, so it says nothing either way (`quiet`)."""
    shown = state.setdefault("containers", {})
    word = cont.get("state")
    if word in (None, "off"):
        shown.clear()
        state.pop("containers_blind", None)
        return
    if word == "ok":
        state.pop("containers_blind", None)
    else:
        began = state.get("containers_blind")
        if not _num(began) or began > now:
            began = state["containers_blind"] = now
        if word == "missing" or now - began > CONTAINERS_KEEP_S:
            # still nothing new is judged, and nothing is "back"; what was showing ends quietly
            blind.add("container.")
            quiet.update(shown)
            for key in shown:
                state.get("since", {}).pop(key, None)
            shown.clear()
            return
    if word != "ok" or not settled:
        blind.add("container.")
        for args in shown.values():
            add(**args)
        return
    shown.clear()
    for item in cont.get("items") or []:
        if item.get("ok") is not False or not isinstance(item.get("name"), str):
            continue
        args = _container_issue(item)
        shown[args["key"]] = args
        add(**args)


def _held(hold, name, cond, now, secs=HOLD_S):
    """Since when `cond` has been true without a break, once that is `secs` or more."""
    if not cond:
        hold.pop(name, None)
        return None
    start = hold.setdefault(name, now)
    return start if now - start >= secs else None


def is_blind(key, blind):
    """Is this issue one the rules could not judge this time? `blind` holds issue keys and
    whole families ("service.": every key that starts so)."""
    for mark in blind or ():
        if key == mark or (mark.endswith(".") and key.startswith(mark)):
            return True
    return False


def _find(items, key):
    for item in items or []:
        if item.get("key") == key:
            return item
    return None


def evaluate(snap, state, now, max_age_h=None, marks=None):
    """Returns (verdict, issues). `issues` carry extra '_' keys for the event log.

    `snap` is the snapshot plus `failed_units` (names of failed systemd units
    that are not already watched). `max_age_h` maps a job key to the age, in
    hours, after which its last run counts as overdue. `marks` is the checked
    `[thresholds]` table (None: the defaults).

    Every issue also says what happens next (`next`, one plain sentence or None) and
    whether it usually mends itself (`self_heals`: True, False, or None when unknown).
    """
    max_age_h = max_age_h or {}
    # A key the caller left out keeps its default, the same as in the settings file.
    marks = dict(DEFAULT_THRESHOLDS, **(marks or {}))
    hold = state.setdefault("hold", {})
    since = state.setdefault("since", {})
    issues = []
    # What could not be judged this time (no reading yet, a tool that did not answer, the
    # minutes after a boot, a "held 2 min" timer still running). An issue that is missing
    # for one of these reasons is not over: the event log must not call it solved.
    blind = state["blind"] = set()
    # What is down because someone stopped it through Nadi. It is no issue, and an issue that was
    # showing for it is over without being mended: the event log must not call it "back".
    quiet = state["quiet"] = set()

    def add(key, level, title, detail, say, kind, started=None, event=None, clear=None,
            appear_s=10, clear_s=60, next=None, self_heals=None):   # noqa: A002 - the API's own word
        detail = detail[:1].upper() + detail[1:]
        issues.append({
            "key": key, "level": level, "title": title, "detail": detail,
            "since": started, "next": next, "self_heals": self_heals,
            "_say": say, "_kind": kind,
            "_event": event or (title, detail + "."),
            "_clear": clear, "_appear_s": appear_s, "_clear_s": clear_s,
        })

    host = snap.get("host") or {}
    uptime = host.get("uptime_s")
    settled = uptime is None or uptime >= BOOT_GRACE_S
    if not settled:
        blind.update(("service.", "door.", "share.", "job.", "unit.", "net.internet"))

    # ---- CPU temperature: watch and warn must hold for 2 minutes, crit for 10 seconds
    temps = snap.get("temps") or {}
    cpu_c = temps.get("cpu_c")
    if cpu_c is not None:
        cpu_marks = marks["cpu_temp"]
        warm = _held(hold, "temp.cpu.watch", cpu_c >= cpu_marks[0], now)
        hot = _held(hold, "temp.cpu.warn", cpu_c >= cpu_marks[1], now)
        burning = _held(hold, "temp.cpu.crit", cpu_c >= cpu_marks[2], now, CPU_CRIT_HOLD_S)
        cooled = ("CPU has cooled down", "The temperature is back to normal.")
        # `cpu_crit_c` is the CPU's own limit: there it throttles itself.
        then = _heat_next(cpu_c, temps.get("cpu_crit_c"), "It cools down by itself when the work eases.", "CPU")
        if burning is not None:
            add("temp.cpu", "crit", "CPU is dangerously hot", "%s right now" % _deg(cpu_c),
                "The CPU is at %s, close to its limit." % _deg(cpu_c), "temp",
                started=burning, clear=cooled, appear_s=0, clear_s=600, next=then, self_heals=True)
        elif hot is not None:
            add("temp.cpu", "warn", "CPU is running hot",
                "%s for the last %s" % (_deg(cpu_c), human_dur(now - hot)),
                "The CPU has been running hot, now at %s." % _deg(cpu_c), "temp",
                started=hot, clear=cooled, appear_s=0, clear_s=600, next=then, self_heals=True)
        elif warm is not None:
            add("temp.cpu", "watch", "CPU is warm",
                "%s for the last %s" % (_deg(cpu_c), human_dur(now - warm)),
                "The CPU has been warm for a while, now at %s." % _deg(cpu_c), "temp",
                started=warm, clear=cooled, appear_s=0, clear_s=600, next=then, self_heals=True)
    else:
        blind.add("temp.cpu")
        hold.pop("temp.cpu.watch", None)
        hold.pop("temp.cpu.warn", None)
        hold.pop("temp.cpu.crit", None)

    # ---- SSD temperature
    ssd_c = (snap.get("nvme") or {}).get("temp_c")
    if ssd_c is None:
        ssd_c = (_find(temps.get("sensors"), "ssd") or {}).get("c")
    if ssd_c is not None:
        level = _level_for(ssd_c, marks["ssd_temp"])
        if level:
            title = {"watch": "SSD is warm", "warn": "SSD is running hot",
                     "crit": "SSD is dangerously hot"}[level]
            # `warn_c` is where the drive starts to slow itself down (see API.md).
            then = _heat_next(ssd_c, (snap.get("nvme") or {}).get("warn_c"),
                              "It cools down by itself when the drive has less to do.", "drive")
            add("temp.ssd", level, title, "%s right now" % _deg(ssd_c),
                "The SSD is at %s." % _deg(ssd_c), "temp",
                clear=("SSD has cooled down", "The temperature is back to normal."), clear_s=600,
                next=then, self_heals=True)
    else:
        blind.add("temp.ssd")

    # ---- memory and swap
    mem = snap.get("mem") or {}
    total, available = mem.get("total"), mem.get("available")
    if total and available is not None:
        free_pct = 100.0 * available / total
        level = _level_for(free_pct, marks["mem_available"], falling=True)
        if level:
            title = {"watch": "Memory is getting tight", "warn": "Memory is nearly full",
                     "crit": "Memory is almost gone"}[level]
            add("mem.low", level, title,
                "%d%% free, %s of %s" % (round(free_pct), human_bytes(available), human_bytes(total)),
                "Only %s of memory is free." % human_bytes(available), "mem",
                clear=("Memory has room again", "There is enough free memory again."), clear_s=300,
                next="It eases by itself when the programs need less. "
                     "If memory runs out, Linux stops a program to make room.")
    else:
        blind.add("mem.low")
    swap_pct = mem.get("swap_pct")
    if swap_pct is not None and mem.get("swap_total"):
        level = _level_for(swap_pct, marks["swap_used"])
        if level:
            title = {"watch": "Swap is filling up", "warn": "Swap is nearly full"}[level]
            add("mem.swap", level, title, "%d%% of the overflow space on disk is in use" % round(swap_pct),
                "Memory is spilling onto the disk, %d%% of that space is used." % round(swap_pct), "mem",
                clear=("Swap has room again", "Less memory is spilling onto the disk."), clear_s=300,
                next="Everything answers more slowly while memory spills onto the disk. "
                     "It eases as programs finish or give their memory back.")
    elif swap_pct is None:
        blind.add("mem.swap")

    # ---- main disk
    root_disk = next((d for d in snap.get("disks") or [] if d.get("mount") == "/"), None)
    outlook, full_in = _disk_outlook(snap)
    main_shows = False
    if root_disk and root_disk.get("pct") is not None:
        level = _level_for(root_disk["pct"], marks["disk_used"])
        if level:
            main_shows = True
            title = {"watch": "Main disk is filling up", "warn": "Main disk is nearly full",
                     "crit": "Main disk is almost full"}[level]
            left = human_bytes(root_disk.get("free"))
            then, heals = _disk_next(outlook, full_in)
            add("disk.main", level, title, "%d%% used, %s left" % (round(root_disk["pct"]), left),
                "The main disk has only %s left." % left, "disk",
                clear=("Main disk has room again", "Space was freed on the main disk."), clear_s=300,
                next=then, self_heals=heals)
    else:
        blind.add("disk.main")

    # ---- the main disk's outlook: not full yet, but on course to be
    # One issue about the disk is enough. While "disk.main" shows (or cannot be judged) the outlook
    # lives in that issue's own sentence, and this one is neither shown nor over.
    if outlook in (None, "learning") or main_shows or "disk.main" in blind:
        blind.add("disk.forecast")
    elif marks["disk_days"] and full_in is not None and full_in <= marks["disk_days"] * 86400.0:
        detail = "full %s at this rate" % _ahead(full_in)
        per_day = snap["forecast"]["disk"].get("per_day")
        if _num(per_day) and per_day > 0:
            detail += ", growing by %s a day" % human_bytes(per_day)
        # The outlook is worked out once an hour, so a figure that sways around the mark
        # must not write a line to the journal every hour: six hours gone before it is over.
        add("disk.forecast", "watch", "Main disk is on course to fill up", detail,
            "The main disk is on course to be full %s." % _ahead(full_in), "disk",
            clear=("Main disk has more time again", "It is no longer on course to fill up soon."),
            clear_s=6 * 3600,
            next="Nothing frees space by itself. A full disk stops programs from saving their work.",
            self_heals=False)

    # ---- load
    cpu = snap.get("cpu") or {}
    load = cpu.get("load")
    threads = cpu.get("threads")
    if load and threads and len(load) > 1 and load[1] is not None:
        load5 = load[1]
        level = "warn" if load5 > 2 * threads else "watch" if load5 > threads else None
        if level:
            title = "The machine is overloaded" if level == "warn" else "The machine is very busy"
            add("cpu.load", level, title,
                "more work waiting than its %d threads can take (load %.1f)" % (threads, load5),
                "There is more work than the processor can keep up with.", "temp",
                clear=("The machine has calmed down", "The workload is back to normal."), clear_s=300,
                next="It settles by itself when the work is done. Until then everything answers more slowly.",
                self_heals=True)
    else:
        blind.add("cpu.load")

    # ---- power
    battery = snap.get("battery") or {}
    if battery.get("on_ac") is None:
        blind.add("power.battery")
    if battery.get("health_pct") is None:
        blind.add("power.health")
    if battery.get("present"):
        level_pct = battery.get("pct")
        if battery.get("on_ac") is False:
            left = battery.get("time_left_s")
            if not _num(left) or left <= 0:
                left = None                            # not known, or a figure no clock can show
            tail = ", about %s left" % human_dur(left) if left else ""
            at = "at %d%%" % level_pct if level_pct is not None else "on battery"
            back = ("Power is back", "The server is plugged in again.")
            # Whether it mends depends on the power coming back or someone plugging it in: not known.
            then = _battery_next(left)
            if level_pct is not None and level_pct < marks["battery_low"]:
                add("power.battery", "crit", "Battery is almost empty", "%s%s" % (at, tail),
                    "The server is on battery and almost empty, %s%s." % (at, tail), "power",
                    event=("Battery is almost empty", "On battery %s%s." % (at, tail)),
                    clear=back, appear_s=0, clear_s=0, next=then)
            else:
                add("power.battery", "warn", "Running on battery", "%s%s" % (at, tail),
                    "The server is running on battery, %s%s." % (at, tail), "power",
                    event=("Running on battery", "The charger is unplugged or the power is out."),
                    clear=back, appear_s=0, clear_s=0, next=then)
        health = battery.get("health_pct")
        if health is not None and health < marks["battery_health"]:
            add("power.health", "watch", "Battery is wearing out",
                "it holds %d%% of what it did when new" % round(health),
                "The battery holds only %d%% of what it did when new." % round(health), "power",
                clear=None, clear_s=3600, next=_health_next(snap), self_heals=False)

    # ---- watched services
    if settled:
        for svc in snap.get("services") or []:
            ok, st = svc.get("ok"), svc.get("state")
            name = "service.%s" % svc.get("key")
            starting = st in ("activating", "deactivating")
            stuck = _held(hold, name + ".starting", ok is False and starting, now)
            if ok is False and svc.get("stopped_by") and st in ("inactive", "failed", "deactivating"):
                quiet.add(name)
                continue
            if ok is None or (ok is False and starting and stuck is None):
                blind.add(name)                        # not known, or still on its way up or down
            if ok is not False or (starting and stuck is None):
                continue
            label = svc.get("label") or svc.get("key")
            if st == "failed":
                detail = "it crashed or could not start"
            elif st == "down":
                detail = "it is not answering"
            elif st == "missing":
                detail = "it is not installed any more"
            elif st == "deactivating":
                detail = "it has been stopping for a while"
            elif starting:
                detail = "it has been trying to start for a while"
            else:
                detail = "it is stopped"
            then, heals = _service_next(svc, st)
            add(name, "warn", "%s is not running" % label, detail,
                "%s is not running." % label, "service",
                event=("%s stopped" % label, detail[:1].upper() + detail[1:] + "."),
                clear=("%s is back" % label, "It is running again."), appear_s=0, clear_s=0,
                next=then, self_heals=heals)

    # ---- the ways in
    if settled:
        for door in snap.get("doors") or []:
            if door.get("ok") is None:
                blind.add("door.%s" % door.get("key"))
            if door.get("ok") is not False:
                continue
            label = door.get("label") or door.get("key")
            detail = door.get("detail") or "it is not reachable"
            then, heals = _door_next(detail)
            add("door.%s" % door.get("key"), "crit", "%s is closed" % label, detail,
                "%s, a way into the server, is closed." % label, "door",
                event=("%s is closed" % label, detail.rstrip(".") + "."),
                clear=("%s is open again" % label, "This way into the server works again."),
                appear_s=0, clear_s=0, next=then, self_heals=heals)

    # ---- network folders
    if settled:
        for share in snap.get("shares") or []:
            name = "share.%s" % share.get("key")
            if share.get("ok") is None:
                blind.add(name)
            if share.get("ok") is not False:
                continue
            label = share.get("label") or share.get("key")
            detail = share.get("detail") or "it is not ready"
            then, heals = _share_next(detail)
            add(name, "warn", "%s cannot be opened" % label, detail,
                "%s, a network folder, cannot be opened." % label, "share",
                clear=("%s can be opened again" % label, "This network folder is ready again."),
                appear_s=0, clear_s=0, next=then, self_heals=heals)

    # ---- Docker's containers (API.md "Containers")
    _containers(snap.get("containers") or {}, state, settled, blind, quiet, add, now)

    # ---- internet, unreachable for 2 minutes
    ping = (snap.get("net") or {}).get("ping") or {}
    offline = _held(hold, "net.internet", settled and ping.get("internet_ok") is False, now)
    if offline is None and ping.get("internet_ok") is not True:
        blind.add("net.internet")                      # no answer yet, or the two minutes are still running
    if offline is not None:
        # The router is pinged too, and that says on which side of it the break is.
        if ping.get("gateway_ms") is not None:
            then, heals = ("The home router still answers, so the break is beyond the home network. "
                           "It usually comes back by itself."), True
        else:
            then, heals = ("The home router does not answer either. Nadi keeps trying, "
                           "and this clears as soon as something outside answers."), None
        add("net.internet", "warn", "Internet is unreachable",
            "no answer for the last %s" % human_dur(now - offline),
            "The server cannot reach the internet.", "net", started=offline,
            event=("Internet is unreachable", "Nothing outside the home network has answered for 2 minutes."),
            clear=("Internet is back", "The server can reach the internet again."),
            appear_s=0, clear_s=0, next=then, self_heals=heals)

    # ---- jobs and failed units
    for job in snap.get("jobs") or []:
        label = job.get("label") or job.get("key")
        last_ts = job.get("last_ts")
        if not settled:
            continue
        if job.get("last_ok") is None:
            blind.add("job.%s" % job.get("key"))
        if last_ts is None:
            blind.add("job.%s.stale" % job.get("key"))
        if job.get("last_ok") is False:
            when = "%s ago" % human_dur(now - last_ts) if last_ts else "recently"
            then, heals = _job_next(job, now, failed=True)
            add("job.%s" % job.get("key"), "watch", "%s failed" % label,
                "its last run, %s, did not finish well" % when,
                "%s did not finish well on its last run." % label, "job",
                event=("%s failed" % label, "Its last run did not finish well."),
                clear=("%s worked again" % label, "Its latest run finished well."),
                appear_s=0, clear_s=0, next=then, self_heals=heals)
        limit_h = max_age_h.get(job.get("key"))
        if limit_h and last_ts and now - last_ts > limit_h * 3600:
            then, heals = _job_next(job, now, failed=False)
            add("job.%s.stale" % job.get("key"), "watch", "%s is overdue" % label,
                "the last one was %s ago" % human_dur(now - last_ts),
                "%s has not run for %s." % (label, human_dur(now - last_ts)), "job",
                event=("%s is overdue" % label, "It has not run for more than %d hours." % limit_h),
                clear=("%s ran again" % label, "It is up to date again."),
                appear_s=0, clear_s=0, next=then, self_heals=heals)
    if snap.get("failed_units") is None:
        blind.add("unit.")
    if settled:
        for unit in snap.get("failed_units") or []:
            add("unit.%s" % unit, "watch", "A background task failed",
                "%s stopped with an error" % unit,
                "A background task (%s) stopped with an error." % unit, "job",
                event=("A background task failed", "%s stopped with an error." % unit),
                clear=("A failed task recovered", "%s is fine again." % unit),
                appear_s=0, clear_s=0,
                # Only its name is known: not what starts it, nor when.
                next="Nadi does not know whether anything runs it again. "
                     "It stays marked as failed until it runs well or someone clears it.")

    # ---- restart needed
    if (snap.get("updates") or {}).get("reboot_required") is None:
        blind.add("update.reboot")
    if (snap.get("updates") or {}).get("reboot_required"):
        add("update.reboot", "watch", "A restart is needed to finish updates",
            "some updates only take effect after a restart",
            "A restart is needed to finish updates.", "update",
            event=("A restart is needed to finish updates", "Some updates only take effect after a restart."),
            clear=None, appear_s=0, clear_s=0,
            next="Nothing changes until the server is restarted. "
                 "Until then it runs on as before, without those updates.",
            self_heals=False)

    # ---- since, order, verdict
    live = set()
    for issue in issues:
        key = issue["key"]
        live.add(key)
        first = since.setdefault(key, round(issue["since"] if issue["since"] is not None else now, 1))
        issue["since"] = first
    for key in list(since):
        if key not in live and not is_blind(key, blind):
            del since[key]
    issues.sort(key=lambda i: (-LEVELS[i["level"]], i["since"], i["key"]))

    level = issues[0]["level"] if issues else "ok"
    verdict = {
        "level": level,
        "headline": HEADLINES[level],
        "summary": _summary(snap, issues),
        "issues": [{k: v for k, v in i.items() if not k.startswith("_")} for i in issues],
    }
    return verdict, issues


_FRACTIONS = (
    (8, "hardly any memory in use"),
    (15, "a tenth of memory in use"),
    (22, "a fifth of memory in use"),
    (29, "a quarter of memory in use"),
    (38, "a third of memory in use"),
    (45, "under half of memory in use"),
    (55, "half of memory in use"),
    (62, "over half of memory in use"),
    (71, "two thirds of memory in use"),
    (80, "three quarters of memory in use"),
    (101, "most of memory in use"),
)


def _summary(snap, issues):
    if issues:
        text = issues[0]["_say"]
        more = len(issues) - 1
        if more == 1:
            text += " One more thing needs a look."
        elif more > 1:
            text += " %d more things need a look." % more
        return text

    parts = []
    cpu_c = (snap.get("temps") or {}).get("cpu_c")
    if cpu_c is not None:
        word = "Cool" if cpu_c < 60 else "Warm" if cpu_c < 75 else "Working hard"
        parts.append("%s at %s" % (word, _deg(cpu_c)))
    mem_pct = (snap.get("mem") or {}).get("pct")
    if mem_pct is not None:
        parts.append(next(text for limit, text in _FRACTIONS if mem_pct < limit))
    battery = snap.get("battery") or {}
    if battery.get("on_ac"):
        status = battery.get("status")
        if status == "Full" or (battery.get("pct") or 0) >= 99:
            parts.append("plugged in and fully charged" if battery.get("present") else "plugged in")
        elif status == "Charging" and battery.get("pct") is not None:
            parts.append("plugged in and charging (%d%%)" % battery["pct"])
        else:
            parts.append("plugged in")
    if not parts:
        return "All is well."
    text = ", ".join(parts) + "."
    return text[:1].upper() + text[1:]
