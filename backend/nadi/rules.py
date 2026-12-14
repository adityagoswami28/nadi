"""The verdict: thresholds from API.md turned into issues, a headline and a sentence.

Pure: a snapshot and a little state go in, issues come out. The state dict
remembers since when a condition has held ("held 2 min" rules) and since when
each issue has been showing. Nothing here reads a file or the clock.

Every text in here is read by a person on a phone: plain, short, no jargon.
"""

from .util import human_bytes, human_dur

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

# watch, warn, crit
CPU_TEMP = (80.0, 90.0, 97.0)
SSD_TEMP = (70.0, 78.0, 83.0)
MEM_AVAILABLE = (15.0, 8.0, 4.0)
SWAP_USED = (50.0, 80.0)
DISK_USED = (80.0, 90.0, 95.0)
BATTERY_HEALTH = 70.0
BATTERY_LOW = 20.0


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


def evaluate(snap, state, now, max_age_h=None):
    """Returns (verdict, issues). `issues` carry extra '_' keys for the event log.

    `snap` is the snapshot plus `failed_units` (names of failed systemd units
    that are not already watched). `max_age_h` maps a job key to the age, in
    hours, after which its last run counts as overdue.
    """
    max_age_h = max_age_h or {}
    hold = state.setdefault("hold", {})
    since = state.setdefault("since", {})
    issues = []
    # What could not be judged this time (no reading yet, a tool that did not answer, the
    # minutes after a boot, a "held 2 min" timer still running). An issue that is missing
    # for one of these reasons is not over: the event log must not call it solved.
    blind = state["blind"] = set()

    def add(key, level, title, detail, say, kind, started=None, event=None, clear=None,
            appear_s=10, clear_s=60):
        detail = detail[:1].upper() + detail[1:]
        issues.append({
            "key": key, "level": level, "title": title, "detail": detail,
            "since": started,
            "_say": say, "_kind": kind,
            "_event": event or (title, detail + "."),
            "_clear": clear, "_appear_s": appear_s, "_clear_s": clear_s,
        })

    host = snap.get("host") or {}
    uptime = host.get("uptime_s")
    settled = uptime is None or uptime >= BOOT_GRACE_S
    if not settled:
        blind.update(("service.", "door.", "job.", "unit.", "net.internet"))

    # ---- CPU temperature: watch and warn must hold for 2 minutes, crit for 10 seconds
    temps = snap.get("temps") or {}
    cpu_c = temps.get("cpu_c")
    if cpu_c is not None:
        warm = _held(hold, "temp.cpu.watch", cpu_c >= CPU_TEMP[0], now)
        hot = _held(hold, "temp.cpu.warn", cpu_c >= CPU_TEMP[1], now)
        burning = _held(hold, "temp.cpu.crit", cpu_c >= CPU_TEMP[2], now, CPU_CRIT_HOLD_S)
        cooled = ("CPU has cooled down", "The temperature is back to normal.")
        if burning is not None:
            add("temp.cpu", "crit", "CPU is dangerously hot", "%s right now" % _deg(cpu_c),
                "The CPU is at %s, close to its limit." % _deg(cpu_c), "temp",
                started=burning, clear=cooled, appear_s=0, clear_s=600)
        elif hot is not None:
            add("temp.cpu", "warn", "CPU is running hot",
                "%s for the last %s" % (_deg(cpu_c), human_dur(now - hot)),
                "The CPU has been running hot, now at %s." % _deg(cpu_c), "temp",
                started=hot, clear=cooled, appear_s=0, clear_s=600)
        elif warm is not None:
            add("temp.cpu", "watch", "CPU is warm",
                "%s for the last %s" % (_deg(cpu_c), human_dur(now - warm)),
                "The CPU has been warm for a while, now at %s." % _deg(cpu_c), "temp",
                started=warm, clear=cooled, appear_s=0, clear_s=600)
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
        level = _level_for(ssd_c, SSD_TEMP)
        if level:
            title = {"watch": "SSD is warm", "warn": "SSD is running hot",
                     "crit": "SSD is dangerously hot"}[level]
            add("temp.ssd", level, title, "%s right now" % _deg(ssd_c),
                "The SSD is at %s." % _deg(ssd_c), "temp",
                clear=("SSD has cooled down", "The temperature is back to normal."), clear_s=600)
    else:
        blind.add("temp.ssd")

    # ---- memory and swap
    mem = snap.get("mem") or {}
    total, available = mem.get("total"), mem.get("available")
    if total and available is not None:
        free_pct = 100.0 * available / total
        level = _level_for(free_pct, MEM_AVAILABLE, falling=True)
        if level:
            title = {"watch": "Memory is getting tight", "warn": "Memory is nearly full",
                     "crit": "Memory is almost gone"}[level]
            add("mem.low", level, title,
                "%d%% free, %s of %s" % (round(free_pct), human_bytes(available), human_bytes(total)),
                "Only %s of memory is free." % human_bytes(available), "mem",
                clear=("Memory has room again", "There is enough free memory again."), clear_s=300)
    else:
        blind.add("mem.low")
    swap_pct = mem.get("swap_pct")
    if swap_pct is not None and mem.get("swap_total"):
        level = _level_for(swap_pct, SWAP_USED)
        if level:
            title = {"watch": "Swap is filling up", "warn": "Swap is nearly full"}[level]
            add("mem.swap", level, title, "%d%% of the overflow space on disk is in use" % round(swap_pct),
                "Memory is spilling onto the disk, %d%% of that space is used." % round(swap_pct), "mem",
                clear=("Swap has room again", "Less memory is spilling onto the disk."), clear_s=300)
    elif swap_pct is None:
        blind.add("mem.swap")

    # ---- main disk
    root_disk = next((d for d in snap.get("disks") or [] if d.get("mount") == "/"), None)
    if root_disk and root_disk.get("pct") is not None:
        level = _level_for(root_disk["pct"], DISK_USED)
        if level:
            title = {"watch": "Main disk is filling up", "warn": "Main disk is nearly full",
                     "crit": "Main disk is almost full"}[level]
            left = human_bytes(root_disk.get("free"))
            add("disk.main", level, title, "%d%% used, %s left" % (round(root_disk["pct"]), left),
                "The main disk has only %s left." % left, "disk",
                clear=("Main disk has room again", "Space was freed on the main disk."), clear_s=300)
    else:
        blind.add("disk.main")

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
                clear=("The machine has calmed down", "The workload is back to normal."), clear_s=300)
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
            tail = ", about %s left" % human_dur(left) if left else ""
            at = "at %d%%" % level_pct if level_pct is not None else "on battery"
            back = ("Power is back", "The server is plugged in again.")
            if level_pct is not None and level_pct < BATTERY_LOW:
                add("power.battery", "crit", "Battery is almost empty", "%s%s" % (at, tail),
                    "The server is on battery and almost empty, %s%s." % (at, tail), "power",
                    event=("Battery is almost empty", "On battery %s%s." % (at, tail)),
                    clear=back, appear_s=0, clear_s=0)
            else:
                add("power.battery", "warn", "Running on battery", "%s%s" % (at, tail),
                    "The server is running on battery, %s%s." % (at, tail), "power",
                    event=("Running on battery", "The charger is unplugged or the power is out."),
                    clear=back, appear_s=0, clear_s=0)
        health = battery.get("health_pct")
        if health is not None and health < BATTERY_HEALTH:
            add("power.health", "watch", "Battery is wearing out",
                "it holds %d%% of what it did when new" % round(health),
                "The battery holds only %d%% of what it did when new." % round(health), "power",
                clear=None, clear_s=3600)

    # ---- watched services
    if settled:
        for svc in snap.get("services") or []:
            ok, st = svc.get("ok"), svc.get("state")
            name = "service.%s" % svc.get("key")
            starting = st in ("activating", "deactivating")
            stuck = _held(hold, name + ".starting", ok is False and starting, now)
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
            elif starting:
                detail = "it has been trying to start for a while"
            else:
                detail = "it is stopped"
            add(name, "warn", "%s is not running" % label, detail,
                "%s is not running." % label, "service",
                event=("%s stopped" % label, detail[:1].upper() + detail[1:] + "."),
                clear=("%s is back" % label, "It is running again."), appear_s=0, clear_s=0)

    # ---- the ways in
    if settled:
        for door in snap.get("doors") or []:
            if door.get("ok") is None:
                blind.add("door.%s" % door.get("key"))
            if door.get("ok") is not False:
                continue
            label = door.get("label") or door.get("key")
            detail = door.get("detail") or "it is not reachable"
            add("door.%s" % door.get("key"), "crit", "%s is closed" % label, detail,
                "%s, a way into the server, is closed." % label, "door",
                event=("%s is closed" % label, detail.rstrip(".") + "."),
                clear=("%s is open again" % label, "This way into the server works again."),
                appear_s=0, clear_s=0)

    # ---- internet, unreachable for 2 minutes
    ping = (snap.get("net") or {}).get("ping") or {}
    offline = _held(hold, "net.internet", settled and ping.get("internet_ok") is False, now)
    if offline is None and ping.get("internet_ok") is not True:
        blind.add("net.internet")                      # no answer yet, or the two minutes are still running
    if offline is not None:
        add("net.internet", "warn", "Internet is unreachable",
            "no answer for the last %s" % human_dur(now - offline),
            "The server cannot reach the internet.", "net", started=offline,
            event=("Internet is unreachable", "Nothing outside the home network has answered for 2 minutes."),
            clear=("Internet is back", "The server can reach the internet again."),
            appear_s=0, clear_s=0)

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
            add("job.%s" % job.get("key"), "watch", "%s failed" % label,
                "its last run, %s, did not finish well" % when,
                "%s did not finish well on its last run." % label, "job",
                event=("%s failed" % label, "Its last run did not finish well."),
                clear=("%s worked again" % label, "Its latest run finished well."),
                appear_s=0, clear_s=0)
        limit_h = max_age_h.get(job.get("key"))
        if limit_h and last_ts and now - last_ts > limit_h * 3600:
            add("job.%s.stale" % job.get("key"), "watch", "%s is overdue" % label,
                "the last one was %s ago" % human_dur(now - last_ts),
                "%s has not run for %s." % (label, human_dur(now - last_ts)), "job",
                event=("%s is overdue" % label, "It has not run for more than %d hours." % limit_h),
                clear=("%s ran again" % label, "It is up to date again."),
                appear_s=0, clear_s=0)
    if snap.get("failed_units") is None:
        blind.add("unit.")
    if settled:
        for unit in snap.get("failed_units") or []:
            add("unit.%s" % unit, "watch", "A background task failed",
                "%s stopped with an error" % unit,
                "A background task (%s) stopped with an error." % unit, "job",
                event=("A background task failed", "%s stopped with an error." % unit),
                clear=("A failed task recovered", "%s is fine again." % unit),
                appear_s=0, clear_s=0)

    # ---- restart needed
    if (snap.get("updates") or {}).get("reboot_required") is None:
        blind.add("update.reboot")
    if (snap.get("updates") or {}).get("reboot_required"):
        add("update.reboot", "watch", "A restart is needed to finish updates",
            "some updates only take effect after a restart",
            "A restart is needed to finish updates.", "update",
            event=("A restart is needed to finish updates", "Some updates only take effect after a restart."),
            clear=None, appear_s=0, clear_s=0)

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
