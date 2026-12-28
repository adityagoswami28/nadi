#!/usr/bin/env python3
"""Nadi dev mock server (Python standard library, runs on any computer).

Serves the real page from ``web/`` plus a made-up but believable, moving API that
follows ``API.md``. The server it shows ("homelab") does not exist, and nothing here
touches a real one.

    python3 dev/mock_server.py --port 10810 --scenario calm

Scenarios:
    calm        a quiet laptop used as a home server, everything well
    busy        working hard and warm
    hot         the CPU has been hot for a few minutes
    on-battery  the charger stopped giving power
    trouble     a closed way in, a stopped service, a nearly full disk, a failed job,
                a shared folder whose drive is not connected
    sparse      many readings are null (sensors that do not answer)
    bare        a machine unlike a laptop: no battery, no fans, a network cable
                instead of Wi-Fi, no Tailscale, a CPU without fast and thrifty
                cores, and nothing set up to watch (no services, doors, jobs or shared folders)

Demos (API.md "Demos"): calm, hot and on-battery have two running, a service and one started
in a terminal; trouble has three, one of them a service that was stopped; busy has one with a
long name and two ports; sparse and bare have the feature switched off. POST /api/act/demo
really changes the list here: a stopped service stays and can be started, a stopped program
leaves. The service among them is also one of the watched services, so stopping it shows the
calm row "Stopped by Asha" under "What is running"; trouble starts with one such row.

What 1.5 adds (API.md has each one). sparse and bare have all of it switched off, as a machine without the
new tables; every other scenario has it on:
    open        Open links: two from Tailscale Serve, one from the settings, a door's (Cockpit), a
                container's, and one page that Funnel opens to the whole internet
    found       two services Nadi found by itself: "Recipe box" (new) and "Music tagger" (seen on the first
                look, so not new; in trouble it has failed, which is no issue)
                "Watch it" (1.7) really moves one to the watched services here, and "Undo" moves it back
    logs        GET /api/logs works for every unit: made-up lines, one every few seconds, so following with
                the cursor brings new ones. Firewall has written nothing (state "empty"); in trouble Photo
                library's log ends in its crash, and Auto updates answers "no-access"
    containers  four, one of them ended and without a policy; in trouble notes-search keeps restarting
                (policy always), which is the issue container.notes-search
    run now     Nightly backup, Off-site copy and Photo index have run = true. A run takes 20 seconds here;
                in trouble a good run of Off-site copy clears its issue
    machine     the server card. Install updates takes 30 seconds here. Restart the server takes the
                made-up server away for 25 seconds: /api/* answers 503 and streams are cut, then a "Woke up"
                entry. In trouble the restart is not offered (a drive without nofail)
    quiet time  machine.restart_window (1.6): calm is open now, busy opens once a Hermes job has ended, trouble
                opens later and T3 Code could not be read, hot has none in 48 hours, on-battery is open now
    rewind      7 days of moments: the journal's own events, a bad night two nights before the mock started
                (hot CPU, Photo library down, Tailscale closed for 8 minutes), the restart before this boot
                (a gap), a deploy 7 hours ago (a blind stretch), and in trouble what is wrong now, from when it
                began. Older than 7 days and within 90: the vitals only

Dev-only endpoints (not part of the API contract):
    GET /dev/scenario?name=hot      switch the scenario while running
    GET /dev/stream?mode=ok         ok   = normal
                                    hold = /api/stream connects but stays silent
                                           (the page keeps its loading state)
                                    down = /api/* answers 503 and open streams
                                           are cut (the page shows "lost touch")
    GET /dev/me?can_act=0           0 = this visitor may not press buttons, 1 = may (default)
    GET /dev/agent?mode=ok          ok   = "Ask an agent" starts a made-up thread after a second
                                    slow = the same, after 4 seconds
                                    fail = the agent's program fails (502)
                                    off  = this Nadi has no actions at all (as with no [actions] table)
    GET /dev/demos?mode=ok          ok   = Stop and Start work, after about a second
                                    slow = the same, after 4 seconds
                                    fail = the stop or start fails (502, with a sentence)
                                    off  = this Nadi has no demos (as with no [actions.demos] table)
                                    The buttons of the watched services follow the same mode
    GET /dev/reset                  forget the made-up threads and every press; every mode back to ok or on
    GET /dev/logs?mode=ok           ok        = GET /api/logs answers
                                    slow      = after 2 seconds, with state "slow"
                                    forbidden = 403, as for a person not in allow
                                    off       = no [actions.logs]: 503, and every `logs` is false
    GET /dev/jobs?mode=ok           Run now: ok, slow (4 seconds), fail (502: no-permission for a system job,
                                    failed for a user job), off (no job has run = true)
    GET /dev/machine?mode=ok        Install updates and Restart the server: ok, slow, fail (502 no-permission),
                                    off (no [actions.machine]).
                                    &why_not=mount|encrypted|cannot-check|upgrading|too-soon|off|none sets
                                    machine.restart.why_not ("none" = offered); &why_not=as gives it back
    GET /dev/window?state=now       machine.restart_window: now, later, none, unknown, off (no [restart_window]);
                                    as gives back what the scenario says
    GET /dev/containers?mode=ok     Restart on a container: ok, slow, fail (502), off (no [containers] at all).
                                    &file=ok|stale|missing|unreadable|docker-down: what the root helper's file says
    GET /dev/discover?mode=on       on | off: [discover]
    GET /dev/watch?mode=ok          "Watch it" on a found service: ok, slow (4 seconds), fail (409: the settings file
                                    has a mistake in it), off (no [actions.watch]: the card has the lines to copy)
    GET /dev/open?mode=on           on | off: [open] (the links from the settings stay)
    GET /dev/rewind?mode=on         on     = 7 days of moments, with 3 hours about 3 days ago when Rewind
                                             was switched off (only the vitals: kept "vitals", an "unkept" gap)
                                    young  = Rewind was switched on 50 minutes ago
                                    fresh  = Rewind was switched on just now: nothing kept yet (since null)
                                    broken = the history file can't be read: /api/rewind and /api/moment are 503
                                    off    = no [rewind]: /api/rewind and /api/moment are 404
    GET /dev/forecast?mode=learning as = what the scenario says (default)
                                    learning = the disk and the battery are both still learning
                                               (a young history, in any scenario that has a battery)
    GET /dev/state                  what is set right now

It sends the same security headers as the real backend, so a CSP problem shows
up here first.

To see the working copy of ``web/`` against REAL readings, pass a running Nadi:

    python3 dev/mock_server.py --port 10811 --proxy http://100.64.0.10:10800

Static files still come from this folder; every ``GET /api/*`` (the event stream
too) is passed through to that server, read-only. Scenarios do nothing then.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import struct
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

WEB_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web"))

SCENARIOS = ("calm", "busy", "hot", "on-battery", "trouble", "sparse", "bare")
STREAM_MODES = ("ok", "hold", "down")
AGENT_MODES = ("ok", "slow", "fail", "off")
FORECAST_MODES = ("as", "learning")
DEMO_MODES = ("ok", "slow", "fail", "off")

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}

VERSION = "1.7.0-mock"
STARTED = time.time()
BOOT_TS = math.floor(STARTED - 329383)          # "awake 3 d 19 h"
UPTIME_GAP_S = 40 * 60                           # it was off for 40 minutes before that boot

MEM_TOTAL = 15879634944
SWAP_TOTAL = 4294963200
DISK_TOTAL = 500363689984
# The made-up laptop: 2 fast cores (4 threads) and 8 thrifty cores. "bare" has 4 plain cores, 8 threads.
THREADS = [(i, "P") for i in range(4)] + [(i, "E") for i in range(4, 12)]
BARE_THREADS = [(i, None) for i in range(8)]

HOST_NAME = "homelab"
LAN_IP = "192.168.1.20"
TS_IP = "100.64.0.10"
TS_NAME = "homelab.example.ts.net"
WIFI_NAME = "Home Wi-Fi"


class Dev:
    """What the dev endpoints can change. Guarded by a condition so streams wake up at once."""

    def __init__(self, scenario: str):
        self.scenario = scenario
        self.stream_mode = "ok"
        self.since = time.time()        # when the scenario was last switched
        self.version = 0
        self.cond = threading.Condition()
        self.can_act = True             # may this visitor press a button? (GET /api/me)
        self.agent_mode = "ok"          # what "Ask an agent" does
        self.threads = {}               # issue key -> {"link", "ts"}: made-up agent threads
        self.agent_events = []          # journal entries for them (and for the demos that were stopped or started)
        self.demos_mode = "ok"          # what Stop and Start do
        self.demo_changes = {}          # demo id -> {"state": "stopped" | "running" | "gone", "ts"}: what was pressed
        self.service_changes = {}       # service key -> {"state": "active" | "inactive", "ts"}: what was pressed
        self.demo_lock = threading.Lock()   # one stop or start at a time, as on the real server
        self.forecast_mode = "as"       # "learning": every forecast is still learning
        # 1.5
        self.logs_mode = "ok"           # what GET /api/logs does
        self.log_asks = {}              # client address -> when it last asked for logs (one a second)
        self.jobs_mode = "ok"           # what Run now does
        self.job_runs = {}              # job key -> {"start", "end", "ok", "who"}: runs started here
        self.machine_mode = "ok"        # what Install updates and Restart the server do
        self.window_state = "as"        # /dev/window?state=: an override of machine.restart_window
        self.restart_why = None         # /dev/machine?why_not=: an override of machine.restart.why_not
        self.upgrade = None             # {"start", "end", "packages"}: "Install updates" pressed here
        self.restart = None             # {"asked", "back"}: "Restart the server" pressed here
        self.containers_mode = "ok"     # what a container's Restart does ("off": no [containers] at all)
        self.containers_file = "ok"     # what the root helper's file says
        self.container_changes = {}     # container name -> when it was restarted here
        self.discover_mode = "on"       # [discover]
        self.watch_mode = "ok"          # what "Watch it" does ("off": no [actions.watch])
        self.watched = {}               # stem of a found unit -> when it was put into the settings here
        self.open_mode = "on"           # [open] serve
        self.rewind_mode = "on"         # [rewind]; "young": it was switched on 50 minutes ago
        self.rewind_young = time.time() - 50 * 60

    def forget_presses(self) -> None:
        """What was pressed in 1.5's buttons, forgotten (a new scenario, or /dev/reset)."""
        self.job_runs, self.container_changes, self.watched = {}, {}, {}
        self.upgrade = self.restart = None

    def set(self, *, scenario: str | None = None, stream_mode: str | None = None) -> None:
        with self.cond:
            if scenario is not None and scenario != self.scenario:
                self.scenario = scenario
                self.since = time.time()
                self.threads, self.agent_events = {}, []
                self.demo_changes = {}
                self.service_changes = {}
                self.forget_presses()
            if stream_mode is not None:
                self.stream_mode = stream_mode
            self.version += 1
            self.cond.notify_all()


DEV = Dev("calm")
PROXY: str | None = None            # --proxy: pass /api/* through to this running Nadi


# --------------------------------------------------------------------------- noise

def _h(*parts) -> float:
    """A repeatable pseudo-random number in 0..1 for these parts."""
    d = hashlib.blake2b(repr(parts).encode(), digest_size=8).digest()
    return struct.unpack(">Q", d)[0] / 2**64


def _smooth(t: float, period: float, salt: str) -> float:
    """Smooth value noise in 0..1: random knots every `period` seconds, eased between."""
    x = t / period
    i = math.floor(x)
    f = x - i
    f = f * f * (3 - 2 * f)
    return _h(salt, i) * (1 - f) + _h(salt, i + 1) * f


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _r1(v):
    return None if v is None else round(v, 1)


# --------------------------------------------------------------------------- the moving parts

def _daily_cpu(t: float) -> float:
    """Background CPU percent by time of day: a quiet machine with a nightly backup."""
    lt = time.localtime(t)
    hour = lt.tm_hour + lt.tm_min / 60
    base = 3.6 + 1.4 * _smooth(t, 1800, "cpu-slow")
    # the apps get used during the day and evening
    day = math.exp(-((hour - 15.5) ** 2) / 18) * 4.0 + math.exp(-((hour - 21.3) ** 2) / 3) * 6.0
    # nightly backup 03:00 to 03:12, photo index 03:30 to 03:36
    night = 0.0
    if 3.0 <= hour < 3.2:
        night = 38 + 10 * _smooth(t, 120, "backup")
    elif 3.5 <= hour < 3.6:
        night = 22
    # now and then an app does real work for a few minutes
    burst = 0.0
    if _h("burst", math.floor(t / 2700)) > 0.72 and 8 <= hour <= 23.5:
        ph = (t % 2700) / 2700
        if 0.3 < ph < 0.42:
            burst = 30 * math.sin((ph - 0.3) / 0.12 * math.pi)
    return base + day * (0.4 + 0.6 * _smooth(t, 900, "day")) + night + burst


def sim(t: float, scenario: str) -> dict:
    """Every fast-moving reading at time t. Pure, so history and the stream agree."""
    jitter = _h("j", math.floor(t / 2))
    wob = _smooth(t, 14, "wob")
    wob2 = _smooth(t, 47, "wob2")

    if scenario == "busy":
        cpu = 70 + 25 * (0.5 * wob + 0.5 * wob2) + (jitter - 0.5) * 4
        temp = 80.5 + 4.5 * wob2 + (jitter - 0.5)
        fan = 3300 + 900 * wob2
        load1 = 8.2 + 3.5 * wob2
        rx, tx = 2.4e6 * (0.3 + wob), 6.0e5 * (0.3 + wob2)
        rd, wr = 4.0e6 * wob, 2.2e7 * (0.2 + wob2)
        mem = 61.0 + 3 * wob2
    elif scenario == "hot":
        cpu = 46 + 20 * wob + (jitter - 0.5) * 5
        temp = 92.0 + 2.6 * wob2 + (jitter - 0.5) * 0.8
        fan = 4700 + 500 * wob
        load1 = 4.4 + 1.5 * wob2
        rx, tx = 3.0e5 * (0.2 + wob), 9.0e4 * (0.2 + wob2)
        rd, wr = 1.0e5 * wob, 1.2e6 * (0.2 + wob2)
        mem = 44.0 + 2 * wob2
    else:
        cpu = _daily_cpu(t) + (jitter - 0.5) * 2.2 + 1.5 * wob
        spike = _h("spike", math.floor(t / 2)) > 0.94
        if spike:
            cpu += 9 + 12 * jitter
        temp = 55.5 + 0.34 * cpu + 2.0 * wob2 + (jitter - 0.5) * 0.9
        fan = 0.0 if temp < 70 else 2200 + (temp - 70) * 120
        load1 = 0.25 + cpu / 22 + 0.3 * wob2
        chatty = _h("net", math.floor(t / 20)) > 0.8
        rx = 4200 + 5200 * wob + (2.6e5 * jitter if chatty else 0)
        tx = 14000 + 15000 * wob2 + (9.0e4 * jitter if chatty else 0)
        rd = 0.0 if jitter < 0.8 else 2.0e5 * jitter
        wr = 1.2e5 + 1.6e5 * wob + (2.5e6 if _h("wr", math.floor(t / 2)) > 0.96 else 0)
        mem = 30.3 + 1.6 * _smooth(t, 5400, "mem") + 0.25 * wob2
        if scenario == "trouble":
            mem += 17.5
            cpu += 6
            load1 += 0.8

    cpu = _clamp(cpu, 0.4, 100.0)
    # per-thread: spread the whole-machine number unevenly; P threads take more of it
    per = []
    threads = BARE_THREADS if scenario == "bare" else THREADS
    for tid, kind in threads:
        share = (1.5 if kind == "P" else 0.75 if kind == "E" else 1.0) * (0.35 + 1.3 * _smooth(t, 6 + tid, f"th{tid}"))
        v = cpu * share + (_h("tj", tid, math.floor(t / 2)) - 0.5) * 3
        if cpu < 25 and _h("ts", tid, math.floor(t / 2)) > 0.93:
            v += 20 + 30 * jitter
        v = _clamp(v, 0.0, 100.0)
        mhz = 800 + (3900 if kind == "P" else 2800 if kind is None else 2700) * (v / 100) ** 0.7
        per.append({"id": tid, "kind": kind, "pct": round(v, 1), "mhz": int(mhz)})
    return {
        "cpu": round(cpu, 1), "per": per, "temp": round(temp, 1), "fan": int(fan) // 10 * 10,
        "load1": round(load1, 2), "rx": int(rx), "tx": int(tx), "rd": int(rd), "wr": int(wr),
        "mem": round(_clamp(mem, 1, 99), 1),
    }


def battery_pct(t: float, scenario: str, since: float) -> float:
    if scenario != "on-battery":
        return 100.0
    # unplugged 52 minutes before the scenario was chosen, losing about 0.7 % a minute
    unplugged = since - 52 * 60
    return _clamp(100.0 - (t - unplugged) / 60 * 0.69, 5.0, 100.0)


# How fast the main disk fills, in percent of the disk a day. The history and the outlook
# (_forecast) both use it, so the dashed line on the chart carries on at the slope of the readings.
DISK_GROWTH = {"trouble": 1.31, "bare": 0.0}
DISK_GROWTH_CALM = 0.213


def disk_pct(t: float, scenario: str) -> float:
    now_pct = 91.1 if scenario == "trouble" else 12.1
    per_day = DISK_GROWTH.get(scenario, DISK_GROWTH_CALM)
    return round(max(1.0, now_pct - (time.time() - t) / 86400 * per_day), 1)


# --------------------------------------------------------------------------- snapshot

def _dur(seconds: float) -> str:
    """A rough, friendly length of time, worded the way the real backend words it."""
    s = max(0, int(seconds))
    if s < 45:
        return "a few seconds"
    if s < 90:
        return "a minute"
    if s < 3600:
        return "%d minutes" % round(s / 60)
    if s < 5400:
        return "an hour"
    if s < 86400 * 1.5:
        return "%d hours" % round(s / 3600)
    return "%d days" % round(s / 86400)


def _size(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0 or unit == "TB":
            return ("%.0f %s" if unit in ("B", "KB", "MB") or abs(n) >= 100 else "%.1f %s") % (n, unit)
        n /= 1024.0
    return "?"


def _main_disk(now: float, scenario: str) -> dict:
    dp = disk_pct(now, scenario)
    room = int(DISK_TOTAL * 0.9462)            # the file system keeps a little back, so used + free < total
    used = int(room * dp / 100)                # the percentage is of that room, as `df` and the backend count it
    return {"mount": "/", "label": "Main disk", "total": DISK_TOTAL, "used": used, "free": room - used, "pct": dp}


def _issues(scenario: str, now: float, s: dict, since: float, battery: dict) -> list[dict]:
    """The scenario's issues, with the keys and wording of the real rules. `_say` is the summary sentence."""
    deg = f"{s['temp']:.0f} °C"
    out = []

    def add(key, level, title, detail, started, say):
        out.append({"key": key, "level": level, "title": title, "detail": detail, "since": round(started, 1), "_say": say})

    if scenario == "busy":
        add("temp.cpu", "watch", "CPU is warm", f"{deg} for the last {_dur(now - (since - 140))}", since - 140,
            f"The CPU has been warm for a while, now at {deg}.")
    elif scenario == "hot":
        add("temp.cpu", "warn", "CPU is running hot", f"{deg} for the last {_dur(now - (since - 180))}", since - 180,
            f"The CPU has been running hot, now at {deg}.")
    elif scenario == "on-battery":
        at = f"at {battery['pct']}%, about {_dur(battery['time_left_s'])} left"
        add("power.battery", "warn", "Running on battery", at[:1].upper() + at[1:], since - 52 * 60,
            f"The server is running on battery, {at}.")
    elif scenario == "trouble":
        disk = _main_disk(now, scenario)
        left = _size(disk["free"])
        failed = _last_clock(now, 3, 20) + 780
        add("door.cockpit", "crit", "Cockpit is closed", "Nothing is listening on port 9090", now - 1260,
            "Cockpit, a way into the server, is closed.")
        if "photo-library" not in DEV.service_changes:        # started from its own button: no trouble any more
            add("service.photo-library", "warn", "Photo library is not running", "It crashed or could not start", now - 2520,
                "Photo library is not running.")
        add("disk.main", "warn", "Main disk is nearly full", f"{disk['pct']:.0f}% used, {left} left", now - 86400 * 2.2,
            f"The main disk has only {left} left.")
        add("share.photo-drive", "warn", "Photo drive cannot be opened", "The drive is not connected to the server", now - 5400,
            "Photo drive, a network folder, cannot be opened.")
        if not _job_fixed("offsite-copy", now):                 # a Run now that went well clears it
            add("job.offsite-copy", "watch", "Off-site copy failed", f"Its last run, {_dur(now - failed)} ago, did not finish well",
                failed, "Off-site copy did not finish well on its last run.")
        if not (DEV.restart and now >= DEV.restart["back"]):      # restarted from the server card
            add("update.reboot", "watch", "A restart is needed to finish updates",
                "Some updates only take effect after a restart", now - 30000, "A restart is needed to finish updates.")
        if _containers_on(scenario) and _container_trouble(scenario):     # stays while the helper's file is old
            add("container.notes-search", "warn", "notes-search keeps restarting",
                "It restarted 7 times in the last 10 minutes", now - 1800, "notes-search, a container, keeps restarting.")
    ahead = {"left": _dur(battery.get("time_left_s") or 3600), "run": _dur(_next_clock(now, 3, 20) - now)}
    for issue in out:
        then, heals = _NEXT.get(issue["key"], (None, None))
        issue["next"], issue["self_heals"] = (then.format(**ahead) if then else None), heals
    order = ["ok", "watch", "warn", "crit"]
    out.sort(key=lambda i: (-order.index(i["level"]), i["since"], i["key"]))
    return out


# What happens next, per issue: (sentence, does it usually mend itself).
# The sentences are the real rules' own (backend/nadi/rules.py), word for word. Times are always
# relative ("in about 5 h"), never a clock time: the page is read in other time zones.
_NEXT = {
    "temp.cpu": ("It cools down by itself when the work eases. At 100 °C the CPU slows itself down to stay safe.", True),
    "power.battery": ("At this rate the battery is empty in about {left}, and then the server switches off. "
                      "It charges by itself when the power is back.", None),
    "door.cockpit": ("It stays closed until the program behind it runs again. "
                     "Nadi cannot tell whether anything starts that program by itself.", None),
    "service.photo-library": ("systemd started it again 5 times and then gave up. "
                              "It stays down until someone starts it.", False),
    "disk.main": ("At this rate the disk is full in about 6 days. Nothing frees space by itself.", False),
    "disk.forecast": ("Nothing frees space by itself. A full disk stops programs from saving their work.", False),
    "share.photo-drive": ("This clears once the drive is connected and mounted on the server again. "
                          "Nadi cannot tell whether that happens by itself.", None),
    "job.offsite-copy": ("It runs again in about {run}. If that run goes well, this clears by itself.", True),
    "update.reboot": ("Nothing changes until the server is restarted. "
                      "Until then it runs on as before, without those updates.", False),
    "container.notes-search": ("Docker starts it again by itself each time, and each time it stops again. "
                               "It stays this way until someone looks.", False),
}

THRESHOLDS = {"cpu_temp": [80, 90, 97], "ssd_temp": [70, 78, 83], "mem_available": [15, 8, 4],
              "swap_used": [50, 80], "disk_used": [80, 90, 95], "battery_health": 70, "battery_low": 20,
              "disk_days": 14}


def _forecast(now: float, scenario: str) -> dict:
    """Where the disk and the battery are heading, per scenario."""
    learning_disk = {"state": "learning", "days_to_full": None, "full_ts": None, "per_day": None,
                     "pct_per_day": None, "basis_days": 1.6}
    learning_batt = {"state": "learning", "per_year_pct": None, "months_to_limit": None, "basis_days": 1.6}
    if scenario == "sparse":            # a first start: nothing to go on yet
        return {"ts": None, "disk": dict(learning_disk, basis_days=0.0), "battery": dict(learning_batt, basis_days=0.0)}
    battery = {"state": "ok", "per_year_pct": -5.8, "months_to_limit": 49, "basis_days": 47.0}
    if scenario == "bare":              # no battery, and a disk that is not growing
        return {"ts": round(now - 1500, 1),
                "disk": {"state": "steady", "days_to_full": None, "full_ts": None, "per_day": 0,
                         "pct_per_day": 0.0, "basis_days": 30.0},
                "battery": {"state": "none", "per_year_pct": None, "months_to_limit": None, "basis_days": 0.0}}
    if scenario == "trouble":
        days = 6.4
        return {"ts": round(now - 1500, 1),
                "disk": {"state": "ok", "days_to_full": days, "full_ts": round(now + days * 86400, 1),
                         "per_day": int(DISK_TOTAL * DISK_GROWTH["trouble"] / 100), "pct_per_day": DISK_GROWTH["trouble"],
                         "basis_days": 30.0},
                "battery": battery}
    days = 412.0
    return {"ts": round(now - 1500, 1),
            "disk": {"state": "ok", "days_to_full": days, "full_ts": round(now + days * 86400, 1),
                     "per_day": int(DISK_TOTAL * DISK_GROWTH_CALM / 100), "pct_per_day": round(DISK_GROWTH_CALM, 2),
                     "basis_days": 30.0},
            "battery": battery}


def _forecast_dev(forecast: dict) -> dict:
    """The forecast as the dev switch wants it: with "learning", a history of 1.6 days for both."""
    if DEV.forecast_mode != "learning":
        return forecast
    out = dict(forecast)
    out["disk"] = {"state": "learning", "days_to_full": None, "full_ts": None, "per_day": None,
                   "pct_per_day": None, "basis_days": 1.6}
    if (forecast.get("battery") or {}).get("state") != "none":
        out["battery"] = {"state": "learning", "per_year_pct": None, "months_to_limit": None, "basis_days": 1.6}
    return out


def _uptime(now: float, scenario: str) -> dict:
    """The uptime record, per scenario. Days are those of the server's clock (UTC here)."""
    if scenario == "sparse":
        record_days, gaps = 2, []
    elif scenario == "bare":
        record_days, gaps = 64, []
    else:
        record_days = 47
        # counted back from when the mock started, not from "now": an outage in the past does not move
        gaps = [(BOOT_TS - UPTIME_GAP_S, BOOT_TS, "off"),                       # the restart before this boot
                (STARTED - 86400 * 12.3, STARTED - 86400 * 12.3 + 250, "blind"),        # a deploy of Nadi
                (STARTED - 86400 * 21.6, STARTED - 86400 * 21.6 + 95 * 60, "off")]      # a power cut
        if scenario == "trouble":
            gaps += [(STARTED - 86400 * 2.2, STARTED - 86400 * 2.2 + 26 * 60, "off"),
                     (STARTED - 86400 * 9.1, STARTED - 86400 * 9.1 + 3.2 * 3600, "off")]
    since = now - record_days * 86400 + 3 * 3600
    today = int(now // 86400) * 86400
    days = []
    for back in range(29, -1, -1):
        start, end = today - back * 86400, today - back * 86400 + 86400
        if end <= since:
            continue                                                            # before the record began
        down = sum(max(0.0, min(e, end) - max(s, start)) for s, e, kind in gaps if kind == "off")
        blind = sum(max(0.0, min(e, end) - max(s, start)) for s, e, kind in gaps if kind == "blind")
        days.append({"day": start, "down_s": int(down), "blind_s": int(blind)})
    window = min(30 * 86400, now - since)
    down_all = sum(max(0.0, min(e, now) - max(s, now - window)) for s, e, kind in gaps if kind == "off")
    return {"since_ts": round(since, 1),
            "pct_30d": round(100.0 * (1 - down_all / window), 2) if window > 0 else None,
            "days": days,
            "outages": [{"start": round(s, 1), "end": round(e, 1), "kind": kind}
                        for s, e, kind in sorted(gaps, key=lambda g: -g[0])]}


def _brief(snap: dict) -> str:
    verdict = snap.get("verdict") or {}
    name = (snap.get("host") or {}).get("name") or "The server"
    headline = (verdict.get("headline") or "at peace").lower()
    summary = (verdict.get("summary") or "").replace("°C", "degrees")
    return f"{name[:1].upper() + name[1:]} is {headline}. {summary}".strip()


def _worker_script() -> bytes | None:
    """web/sw.js with a build mark and the page's file list in front, as the real backend sends it."""
    path = os.path.join(WEB_ROOT, "sw.js")
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as f:
        script = f.read()
    exts = (".html", ".css", ".js", ".woff2", ".svg", ".png", ".webmanifest", ".ico")
    mark, files = hashlib.sha256(script), []
    for folder, dirs, names in os.walk(WEB_ROOT):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            rel = os.path.relpath(os.path.join(folder, name), WEB_ROOT).replace(os.sep, "/")
            if name.startswith(".") or rel == "sw.js" or os.path.splitext(name)[1].lower() not in exts:
                continue
            st = os.stat(os.path.join(folder, name))
            mark.update(f"{rel}:{st.st_size}:{st.st_mtime_ns}\n".encode())
            files.append(rel)
    paths = ["./"] + ["./" + rel for rel in files if rel != "index.html"]
    head = f"const NADI_BUILD = {json.dumps(mark.hexdigest()[:16])};\nconst NADI_FILES = {json.dumps(paths)};\n"
    return head.encode() + script


_FRACTIONS = (
    (8, "hardly any memory in use"), (15, "a tenth of memory in use"), (22, "a fifth of memory in use"),
    (29, "a quarter of memory in use"), (38, "a third of memory in use"), (45, "under half of memory in use"),
    (55, "half of memory in use"), (62, "over half of memory in use"), (71, "two thirds of memory in use"),
    (80, "three quarters of memory in use"), (101, "most of memory in use"),
)


def _verdict(issues: list[dict], cpu_c, mem_pct, battery: dict) -> dict:
    level = issues[0]["level"] if issues else "ok"
    headline = {"ok": "At peace", "watch": "A little restless", "warn": "Needs a look", "crit": "In distress"}[level]
    if issues:
        summary = issues[0]["_say"]
        more = len(issues) - 1
        if more == 1:
            summary += " One more thing needs a look."
        elif more > 1:
            summary += " %d more things need a look." % more
    else:
        parts = []
        if cpu_c is not None:
            parts.append("%s at %.0f °C" % ("Cool" if cpu_c < 60 else "Warm" if cpu_c < 75 else "Working hard", cpu_c))
        if mem_pct is not None:
            parts.append(next(text for limit, text in _FRACTIONS if mem_pct < limit))
        if battery.get("on_ac"):
            parts.append("plugged in and fully charged" if battery.get("present") else "plugged in")
        summary = (", ".join(parts) + ".") if parts else "All is well."
        summary = summary[:1].upper() + summary[1:]
    shown = [{k: v for k, v in i.items() if not k.startswith("_")} for i in issues]
    if DEV.agent_mode != "off":
        for issue in shown:
            issue["thread"] = DEV.threads.get(issue["key"])
    return {"level": level, "headline": headline, "summary": summary, "issues": shown}


_NO_BATTERY = {
    "present": False, "pct": None, "status": None, "on_ac": None, "health_pct": None, "cycles": None,
    "energy_now_wh": None, "energy_full_wh": None, "design_wh": None, "voltage_v": None,
    "power_w": None, "time_left_s": None,
}


def _tick_parts(now: float, scenario: str, since: float) -> dict:
    s = sim(now, scenario)
    sparse, bare = scenario == "sparse", scenario == "bare"
    batt = battery_pct(now, scenario, since)
    n_threads = len(s["per"])

    cpu = {
        "pct": s["cpu"],
        "load": [s["load1"], round(s["load1"] * 0.62 + 0.1, 2), round(s["load1"] * 0.45 + 0.08, 2)],
        "cores": 4 if bare else 10, "threads": n_threads,
        "mhz_avg": int(sum(p["mhz"] for p in s["per"]) / n_threads), "mhz_max": 3600 if bare else 4700,
        "per_thread": s["per"],
    }
    if sparse:
        cpu.update({"load": [None, None, None], "mhz_avg": None, "mhz_max": None,
                    "per_thread": [{"id": p["id"], "kind": None, "pct": p["pct"], "mhz": None} for p in s["per"]]})

    used = int(MEM_TOTAL * s["mem"] / 100)
    avail = MEM_TOTAL - used
    free = int(avail * 0.195)
    mem = {
        "total": MEM_TOTAL, "used": used, "available": avail, "cache": int((avail - free) * 1.048), "free": free,
        "pct": s["mem"],
        "swap_total": SWAP_TOTAL, "swap_used": 9437184 if scenario != "trouble" else 1503238553,
        "swap_pct": 0.2 if scenario != "trouble" else 35.0,
    }
    if sparse:
        mem.update({"cache": None, "free": None, "swap_total": None, "swap_used": None, "swap_pct": None})
    if bare:                                              # a machine set up without swap
        mem.update({"swap_total": 0, "swap_used": 0, "swap_pct": 0.0})

    ssd_c = round(33.9 + (s["temp"] - 58) * 0.12, 1)
    board_c = round(44.0 + (s["temp"] - 58) * 0.3, 1)
    temps = {
        "cpu_c": s["temp"], "cpu_crit_c": 100.0,
        "sensors": [
            {"key": "cpu", "label": "CPU", "c": s["temp"], "crit_c": 100.0},
            {"key": "ssd", "label": "SSD", "c": ssd_c, "crit_c": 83.9},
            {"key": "wifi", "label": "Wi-Fi chip", "c": round(42.0 + (s["temp"] - 58) * 0.2, 1), "crit_c": None},
            {"key": "board", "label": "Mainboard", "c": board_c, "crit_c": None},
        ],
        "cores": [
            {"label": f"Core {c}", "kind": "P" if c < 2 else "E",
             "c": round(s["temp"] - 16 + 6 * _smooth(now, 9 + c, f"core{c}") + (10 if c < 2 else 0), 1)}
            for c in range(10)
        ],
        "fans": [{"label": "Fan 1", "rpm": s["fan"]}, {"label": "Fan 2", "rpm": int(s["fan"] * 0.93) // 10 * 10}],
    }
    if sparse:
        temps = {"cpu_c": None, "cpu_crit_c": None, "sensors": [], "cores": [], "fans": []}
    if bare:                                              # only the CPU and the mainboard have a sensor; no fan is readable
        temps["sensors"] = [temps["sensors"][0], temps["sensors"][3]]
        temps["cores"] = [{"label": f"Core {c}", "kind": None,
                           "c": round(s["temp"] - 6 + 5 * _smooth(now, 9 + c, f"core{c}"), 1)} for c in range(4)]
        temps["fans"] = []

    if scenario == "on-battery":
        watts = round(9.2 + 2.5 * _smooth(now, 30, "w"), 2)
        wh = round(38.37 * batt / 100, 2)
        battery = {
            "present": True, "pct": round(batt), "status": "Discharging", "on_ac": False,
            "health_pct": 93.5, "cycles": 72,
            "energy_now_wh": wh, "energy_full_wh": 38.37, "design_wh": 41.05,
            "voltage_v": round(11.2 + batt / 100 * 1.1, 2), "power_w": watts,
            "time_left_s": int(wh / watts * 3600),
            "charger": {"online": False, "kind": None, "max_w": None},
        }
    elif sparse:
        battery = dict(_NO_BATTERY, charger=None)
    elif bare:                                            # what the real backend sends when it finds no battery
        battery = dict(_NO_BATTERY, charger={"online": None, "kind": None, "max_w": None})
    else:
        battery = {
            "present": True, "pct": 100, "status": "Full", "on_ac": True,
            "health_pct": 93.5, "cycles": 72,
            "energy_now_wh": 38.37, "energy_full_wh": 38.37, "design_wh": 41.05,
            "voltage_v": 12.34, "power_w": None, "time_left_s": None,
            "charger": {"online": True, "kind": "USB-C PD", "max_w": 94.0},
        }

    issues = _issues(scenario, now, s, since, battery)
    return {
        "ts": round(now, 1),
        "verdict": _verdict(issues, temps["cpu_c"], mem["pct"], battery),
        "cpu": cpu,
        "mem": mem,
        "temps": temps,
        "battery": battery,
        "net_io": {"rx_bps": None, "tx_bps": None} if sparse else {"rx_bps": s["rx"], "tx_bps": s["tx"]},
        "disk_io": {"read_bps": None, "write_bps": None} if sparse else {"read_bps": s["rd"], "write_bps": s["wr"]},
    }


def _next_clock(now: float, hour: int, minute: int = 0) -> float:
    lt = time.localtime(now)
    target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, minute, 0, 0, 0, -1))
    return target if target > now else target + 86400


def _last_clock(now: float, hour: int, minute: int = 0) -> float:
    return _next_clock(now, hour, minute) - 86400


def _all_events(now: float) -> list[dict]:
    """Every journal entry, newest first: the scenario's and what was pressed here."""
    return sorted(DEV.agent_events + _events(DEV.scenario, now, DEV.since, limit=None), key=lambda e: -e["ts"])


def _events(scenario: str, now: float, since: float, limit: int | None = 40) -> list[dict]:
    if scenario == "sparse":
        return []
    ev = []

    def add(ts, level, kind, title, detail):
        ev.append({"ts": round(ts, 1), "level": level, "kind": kind, "title": title, "detail": detail, "link": None})

    add(BOOT_TS, "info", "boot", "Woke up", "The server started.")
    add(BOOT_TS + 55, "info", "nadi", "Nadi is watching", "Nadi started keeping an eye on the server.")
    add(now - 3600 * 30.5, "watch", "temp", "CPU is warm", "81 °C for the last 4 minutes.")
    add(now - 3600 * 30.4, "good", "temp", "CPU has cooled down", "The temperature is back to normal.")
    if scenario != "bare":
        for d in range(4):
            b = _last_clock(now, 3, 0) - d * 86400
            if b > BOOT_TS and scenario == "trouble" and d == 0:      # in "trouble" last night's copy failed instead
                add(b + 1980, "watch", "job", "Off-site copy failed", "Its last run did not finish well.")
        add(now - 3600 * 9.3, "warn", "power", "Running on battery", "The charger is unplugged or the power is out.")
        add(now - 3600 * 9.3 + 40, "good", "power", "Power is back", "The server is plugged in again.")
        add(now - 3600 * 52, "warn", "net", "Internet is unreachable",
            "Nothing outside the home network has answered for 2 minutes.")
        add(now - 3600 * 51.9, "good", "net", "Internet is back", "The server can reach the internet again.")
        add(now - 3600 * 70, "warn", "service", "Notes sync stopped", "It crashed or could not start.")
        add(now - 3600 * 70 + 95, "good", "service", "Notes sync is back", "It is running again.")
        # the bad night Rewind shows, two nights before the mock started
        night = _bad_night()
        add(night - 360, "watch", "temp", "CPU is warm", "82 °C for the last 2 minutes.")
        add(night, "warn", "temp", "CPU is running hot", "91 °C for the last 2 minutes.")
        add(night + 15 * 60, "warn", "service", "Photo library stopped", "It crashed or could not start.")
        add(night + 20 * 60, "crit", "door", "Tailscale is closed", "The server is not connected to the tailnet.")
        add(night + 28 * 60, "good", "door", "Tailscale is open again", "The server is connected again.")
        add(night + 39 * 60, "good", "temp", "CPU has cooled down", "The temperature is back to normal.")
        add(night + 50 * 60, "good", "service", "Photo library is back", "It is running again.")

    if scenario == "busy":
        add(since - 140, "watch", "temp", "CPU is warm", "83 °C for the last 2 minutes.")
    if scenario == "hot":
        add(since - 420, "watch", "temp", "CPU is warm", "84 °C for the last 2 minutes.")
        add(since - 180, "warn", "temp", "CPU is running hot", "92 °C for the last 2 minutes.")
    if scenario == "on-battery":
        add(since - 52 * 60, "warn", "power", "Running on battery", "The charger is unplugged or the power is out.")
    if scenario == "trouble":
        add(now - 1260, "crit", "door", "Cockpit is closed", "Nothing is listening on port 9090.")
        add(now - 2520, "warn", "service", "Photo library stopped", "It crashed or could not start.")
        add(now - 5400, "warn", "share", "Photo drive cannot be opened", "The drive is not connected to the server.")
        add(now - 30000, "watch", "update", "A restart is needed to finish updates",
            "Some updates only take effect after a restart.")
        disk = _main_disk(now, scenario)
        add(now - 86400 * 2.2, "warn", "disk", "Main disk is nearly full",
            "%.0f%% used, %s left." % (disk["pct"], _size(disk["free"])))
        if _containers_on(scenario):
            add(now - 1800, "warn", "container", "notes-search keeps restarting", "It restarted 3 times in 10 minutes.")
    up = DEV.upgrade
    if up and now >= up["end"]:
        add(up["end"], "info", "update", "Updates were installed",
            "%d packages were updated." % up["packages"] if up["packages"] else "Everything was up to date already.")
    if DEV.restart and now >= DEV.restart["back"]:
        add(DEV.restart["back"], "info", "boot", "Woke up",
            "The server started again. It was away for %s." % _dur(DEV.restart["back"] - DEV.restart["asked"]))
    ev = [e for e in ev if e["ts"] <= now]
    ev.sort(key=lambda e: -e["ts"])
    return ev[:limit] if limit else ev


def _demos_on(scenario: str) -> bool:
    """Is the feature switched on? Not without actions at all, and not on the two sparse machines."""
    return DEV.agent_mode != "off" and DEV.demos_mode != "off" and scenario not in ("sparse", "bare")


def _demo_list(scenario: str, now: float) -> list[dict]:
    """The scenario's demos before anything was pressed. `_mem` is what a stopped one holds once it runs again."""
    def demo(id_, kind, name, project, programs, ports, since, mem, state="running"):
        running = state == "running"
        held = int(mem * (0.985 + 0.03 * _smooth(now, 90, id_)))
        return {"id": id_, "kind": kind, "name": name, "project": project,
                "programs": programs if running else [], "ports": ports, "state": state,
                "since": round(float(since), 1), "mem": held if running else None,
                "can_start": kind == "unit" and not running, "_mem": held, "_programs": programs}

    garden = demo("u-3f9a1c2b7d", "unit", "Garden notes", "garden-notes", ["python3"], [8420], BOOT_TS + 70, 212000000)
    game = demo("p-91be02aa4c", "process", "midnight-game", "midnight-game", ["node"], [5173], STARTED - 3900,
                96000000)
    if scenario == "trouble":
        return [
            garden,
            # two programs listen in this folder: the server, and the coding agent that started it
            demo("p-5d20c7e1b9", "process", "tide-table", "tide-table", ["claude", "node"], [5173, 5174],
                 STARTED - 26 * 3600, 148000000),
            # a service that was stopped through Nadi five minutes before the mock started: it stays listed
            demo("u-7c11d0e9a2", "unit", "Photo wall", "photo-wall", ["node"], [8090], STARTED - 300, 61000000,
                 state="stopped"),
        ]
    if scenario == "busy":
        # a folder with a long name, for the narrowest phone
        return [demo("p-0b6f4a83de", "process", "weekend-recipe-box-prototype-with-search",
                     "weekend-recipe-box-prototype-with-search", ["node"], [3000, 3001], STARTED - 2.1 * 86400,
                     388000000)]
    return [garden, game]


def _demos(now: float, scenario: str) -> dict:
    """`demos` of the snapshot: the scenario's list with what was pressed laid over it."""
    if not _demos_on(scenario):
        return {"ts": None, "items": []}
    items = []
    for d in _demo_list(scenario, now):
        change = DEV.demo_changes.get(d["id"])
        if change:
            if change["state"] == "gone":
                continue
            running = change["state"] == "running"
            d = dict(d, state=change["state"], since=change["ts"], mem=d["_mem"] if running else None,
                     programs=d["_programs"] if running else [], can_start=d["kind"] == "unit" and not running)
        items.append({k: v for k, v in d.items() if not k.startswith("_")})
    # Nadi looks every 30 seconds
    return {"ts": round(now - (now - STARTED) % 30, 1), "items": items}


def _services(now: float, trouble: bool) -> list[dict]:
    # auto_restart: does systemd start it again by itself after a crash. restarts: how often it has.
    def svc(key, label, what, scope, since, mem, state="active", ok=True, auto_restart=True, restarts=0):
        return {"key": key, "label": label, "what": what, "scope": scope,
                "unit": None if scope == "probe" else key + ".service", "state": state, "ok": ok,
                "since": round(float(since), 1), "mem": mem, "auto_restart": auto_restart, "restarts": restarts, "stopped_by": None, "can": []}

    return [
        svc("media-server", "Media server", "Films and series for the living room", "user", BOOT_TS + 41, 1508401152),
        # in "trouble" systemd started it again five times and then gave up
        svc("photo-library", "Photo library", "Every phone's photos, kept safe here", "user", now - 2520, None,
            state="failed", ok=False, restarts=5) if trouble else
        svc("photo-library", "Photo library", "Every phone's photos, kept safe here", "user", BOOT_TS + 44, 593494016),
        svc("notes-sync", "Notes sync", "Keeps notes the same on every device", "user", now - 3600 * 70 + 95, 31352422),
        # a probe has no memory figure, no "since" until Nadi has seen it change, and nothing known about restarts
        dict(svc("home-automation", "Home automation", "Lights, sensors and schedules", "probe", 0, None, state="healthy",
                 auto_restart=None, restarts=None), since=None),
        svc("docker", "Docker", "Runs the apps, each in its own box", "system", BOOT_TS + 12, 148897792),
        svc("tailscaled", "Tailscale", "The private network between your devices", "system", BOOT_TS + 9, 61865984),
        # a one-shot that sets the rules and ends: nothing to start again
        svc("ufw", "Firewall", "Blocks everything except the ways in", "system", BOOT_TS + 6, None, auto_restart=False),
        svc("unattended-upgrades", "Auto updates", "Installs security fixes by itself", "system", BOOT_TS + 15, 16672358),
        svc("nadi", "Nadi", "This page: it takes the pulse every 2 seconds", "user", BOOT_TS + 55, 39845888),
    ]


# The services with buttons, as `buttons` in the settings file. The others have the words of their note alone.
SERVICE_BUTTONS = {"media-server": ("start", "restart"), "photo-library": ("start", "restart", "stop"),
                   "notes-sync": ("start", "restart", "stop")}


def _with_buttons(services: list[dict]) -> list[dict]:
    """What was pressed laid over the services, and what can be pressed now."""
    out = []
    for svc in services:
        change = DEV.service_changes.get(svc["key"])
        if change:
            runs = change["state"] == "active"
            svc = dict(svc, state=change["state"], ok=runs, since=change["ts"], mem=(svc["mem"] or 212000000) if runs else None,
                       restarts=0, stopped_by=None if runs else "Asha")
        now = ("restart", "stop") if svc["state"] == "active" else ("start",)
        out.append(dict(svc, can=[verb for verb in now if verb in SERVICE_BUTTONS.get(svc["key"], ())]))
    return out


def _watched_demos(demos: dict) -> list[dict]:
    """The demos that are services, as watched services too: one that was stopped from the page is no trouble.
    systemd calls it failed when the program ends with an error code on being told to stop."""
    return [{"key": d["project"], "label": d["name"], "what": "Runs from its project folder", "scope": "user",
             "unit": d["project"] + ".service", "state": "active" if d["state"] == "running" else "failed", "ok": d["state"] == "running",
             "since": d["since"], "mem": d["mem"], "auto_restart": True, "restarts": 0,
             "stopped_by": None if d["state"] == "running" else "Asha", "can": []}
            for d in demos["items"] if d["kind"] == "unit"]


def _doors(trouble: bool, scenario: str = "calm") -> list[dict]:
    return [dict(door, open=_open("door." + door["key"], scenario)) for door in _doors_plain(trouble)]


def _doors_plain(trouble: bool) -> list[dict]:
    return [
        {"key": "ssh", "label": "SSH", "what": "Terminal login from a laptop or phone", "ok": True,
         "detail": "Listening on port 22"},
        {"key": "cockpit", "label": "Cockpit", "what": "Web console with a terminal", "ok": not trouble,
         "detail": "Nothing is listening on port 9090" if trouble else "Listening on port 9090"},
        {"key": "tailscale", "label": "Tailscale", "what": "Reach the server from anywhere", "ok": True,
         "detail": "Connected as " + TS_IP},
        {"key": "wifi", "label": "Home Wi-Fi", "what": "Reach it at home on " + LAN_IP, "ok": True,
         "detail": "On %s as %s" % (WIFI_NAME, LAN_IP)},
    ]


def _shares(scenario: str) -> list[dict]:
    """One shared folder: ready, its drive missing in "trouble", not looked at yet in "sparse", none in "bare"."""
    if scenario == "bare":
        return []
    ok, detail = {"trouble": (False, "The drive is not connected to the server"), "sparse": (None, None)}.get(scenario, (True, "Ready"))
    return [{"key": "photo-drive", "label": "Photo drive", "what": "8 TB of photos, read-only", "ok": ok, "detail": detail,
             "user": "sam", "share": "Photos", "host": "homeserver.example.ts.net", "address": "100.101.102.103",
             "links": {"computer": "smb://sam@homeserver.example.ts.net/Photos", "phone": "smb://100.101.102.103"}}]


# When each made-up job runs, and how long it takes: (hour, minute, seconds).
JOB_CLOCK = {"backup": (3, 0, 700), "offsite-copy": (3, 20, 780), "backup-check": (9, 0, 35),
             "photo-index": (3, 30, 340), "apt-daily-upgrade": (6, 49, 180)}


def _jobs(now: float, trouble: bool) -> list[dict]:
    def job(key, label, what, hour, minute, took, scope="system", ok=True):
        return {"key": key, "label": label, "what": what, "scope": scope,
                "last_ts": _last_clock(now, hour, minute) + took, "last_ok": ok,
                "next_ts": _next_clock(now, hour, minute), "running": False}

    return [
        job("backup", "Nightly backup", "Copies the apps' data to a second disk", 3, 0, 700),
        job("offsite-copy", "Off-site copy", "Sends an encrypted backup to cloud storage", 3, 20, 780, ok=not trouble),
        # in "trouble" the result of this one is not known (systemd forgets it across a restart)
        job("backup-check", "Backup check", "Checks the cloud copy every morning", 9, 0, 35, ok=None if trouble else True),
        job("photo-index", "Photo index", "Sorts new photos by date and place", 3, 30, 340, scope="user"),
        job("apt-daily-upgrade", "Security updates", "Installs security fixes by itself", 6, 49, 180),
    ]


def snapshot(now: float | None = None) -> dict:
    now = now or time.time()
    scenario, since = DEV.scenario, DEV.since
    sparse, trouble, bare = scenario == "sparse", scenario == "trouble", scenario == "bare"
    snap = _tick_parts(now, scenario, since)
    ssd = next((x for x in snap["temps"]["sensors"] if x["key"] == "ssd"), None)

    snap.update({
        "version": VERSION,
        "host": {
            "name": HOST_NAME, "model": "15-inch laptop", "os": "Ubuntu 26.04 LTS",
            "kernel": "7.0.0-generic", "cpu_model": "Intel Core i7, 12 threads",
            "boot_ts": float(BOOT_TS), "uptime_s": int(now - BOOT_TS), "tz": "Etc/UTC",
        },
        "disks": [
            _main_disk(now, scenario),
            {"mount": "/boot", "label": "Boot", "total": 2040373248, "used": 193986560, "free": 1722302464, "pct": 10.1},
            {"mount": "/boot/efi", "label": "EFI", "total": 1124999168, "used": 6709248, "free": 1118289920, "pct": 0.6},
        ],
        "folders": {
            "ts": round(now - 2460, 1), "base": "/home/user",
            "items": [
                {"path": "~/media", "bytes": 31460000000},
                {"path": "~/photos", "bytes": 14890000000},
                {"path": "~/backups", "bytes": 6764573491},
                {"path": "~/projects", "bytes": 5583457484},
                {"path": "~/.cache", "bytes": 3221225472},
                {"path": "~/notes", "bytes": 1288490188},
                {"path": "~/.local", "bytes": 912680550},
            ] if not trouble else [
                {"path": "~/media", "bytes": 288230376151},
                {"path": "~/Downloads", "bytes": 96636764160},
                {"path": "~/photos", "bytes": 14890000000},
                {"path": "~/backups", "bytes": 6764573491},
                {"path": "~/projects", "bytes": 5583457484},
            ],
        },
        "nvme": {"model": "NVMe SSD, 512 GB", "temp_c": ssd["c"] if ssd else None, "warn_c": 78.9, "crit_c": 83.9},
        "net": {
            "iface": "wlan0", "ip": LAN_IP,
            "rx_total": 11747427317 + int((now - STARTED) * 9000), "tx_total": 6001249695 + int((now - STARTED) * 24000),
            "wifi": {"ssid": WIFI_NAME, "band": "5 GHz", "freq_mhz": 5785,
                     "signal_dbm": -53 - int(3 * _smooth(now, 40, "sig")), "quality_pct": 80,
                     "rx_mbps": 960.7, "tx_mbps": 720.6},
            "ping": {"gateway_ms": round(2.2 + 1.4 * _smooth(now, 10, "pg"), 1),
                     "internet_ms": round(12.5 + 5 * _smooth(now, 12, "pi"), 1), "internet_ok": True},
            "tailscale": {
                "state": "Running", "ip": TS_IP, "name": TS_NAME,
                "peers": [
                    {"name": "laptop", "os": "macOS", "online": True, "direct": True, "last_seen": None},
                    {"name": "phone", "os": "iOS", "online": True, "direct": False, "last_seen": None},
                    {"name": "tablet", "os": "Android", "online": False, "direct": False,
                     "last_seen": round(now - 86400 * 6.4, 1)},
                ],
            },
        },
        "services": _with_buttons(_services(now, trouble)),
        "doors": _doors(trouble, scenario),
        "shares": _shares(scenario),
        "jobs": [_job_extras(job, now, scenario) for job in _jobs(now, trouble)],
        "updates": {"pending": 14, "security": 3, "reboot_required": True, "last_run_ts": _last_clock(now, 6, 49)}
        if trouble else {"pending": 0, "security": 0, "reboot_required": False, "last_run_ts": _last_clock(now, 6, 49)},
        "procs": _procs(now, scenario),
        "events": _all_events(now)[:40],
        "forecast": _forecast_dev(_forecast(now, scenario)),
        "uptime": _uptime(now, scenario),
        "thresholds": dict(THRESHOLDS),
        "actions": {"agent": DEV.agent_mode != "off"},
    })
    snap["actions"]["demos"] = _demos_on(scenario)
    snap["actions"]["services"] = DEV.agent_mode != "off" and scenario not in ("sparse", "bare")
    snap["demos"] = _demos(now, scenario)
    snap["services"] += _watched_demos(snap["demos"]) + _found_watched(now, scenario)
    # 1.5
    snap["services"] = [_service_extras(svc, scenario) for svc in snap["services"]]
    found = _found(now, scenario)
    snap["services"] += [dict(svc, open=_open(svc["key"], scenario), logs=_logs_on(scenario))
                         for svc in found[:FOUND_MAX]]
    snap["discover"] = {"on": _discover_on(scenario),
                        "ts": round(now - (now - STARTED) % 300, 1) if _discover_on(scenario) else None,
                        "more": max(0, len(found) - FOUND_MAX), "file": "~/nadi/nadi.toml",
                        "buttons": list(WATCH_BUTTONS) if _watch_on(scenario) else []}
    snap["containers"] = _containers(now, scenario)
    snap["machine"] = _machine(now, scenario)
    snap["updates"] = _pending_after_upgrade(now, snap["updates"])
    if DEV.restart and now >= DEV.restart["back"]:
        snap["updates"] = dict(snap["updates"], reboot_required=False)
        snap["host"].update({"boot_ts": round(DEV.restart["back"], 1), "uptime_s": int(now - DEV.restart["back"])})
    snap["rewind"] = _rewind_state(now, scenario)
    snap["actions"].update({
        "logs": _logs_on(scenario),
        "jobs": _jobs_on(scenario),
        "containers": _container_restart_on(scenario),
        "machine": _machine_on(scenario),
        "watch": _watch_on(scenario),
    })

    if sparse:
        snap["host"].update({"model": None, "kernel": None, "cpu_model": None, "tz": None})
        snap["disks"] = [snap["disks"][0]]
        snap["folders"] = {"ts": None, "base": None, "items": []}
        snap["nvme"] = None
        # on Wi-Fi, but the tool that describes the link did not answer: the object is there, its readings are null
        snap["net"].update({"wifi": dict.fromkeys(snap["net"]["wifi"]), "rx_total": None, "tx_total": None,
                            "ping": {"gateway_ms": None, "internet_ms": None, "internet_ok": None},
                            "tailscale": {"state": None, "ip": None, "name": None, "peers": []}})
        snap["services"] = snap["services"][:2]
        for svc in snap["services"]:
            svc.update({"since": None, "mem": None})
        snap["doors"] = snap["doors"][:1]
        snap["jobs"] = []
        snap["updates"] = {"pending": None, "security": None, "reboot_required": None, "last_run_ts": None}
        snap["procs"] = {"count": None, "by_cpu": [], "by_mem": []}
    if bare:
        # Each part below is what the real backend sends for a machine of that kind.
        snap["host"].update({"model": "Mini PC", "os": "Debian GNU/Linux 13 (trixie)", "kernel": "6.12.0-amd64",
                             "cpu_model": "Intel Core i5, 8 threads"})
        snap["disks"] = [
            snap["disks"][0],
            # a mount point with no friendly name of its own is labelled with its path
            {"mount": "/mnt/data", "label": "/mnt/data", "total": 2000398934016, "used": 1176821039104,
             "free": 721554505728, "pct": 62.0},
        ]
        snap["nvme"] = {"model": None, "temp_c": None, "warn_c": None, "crit_c": None}        # no NVMe drive
        snap["net"].update({"iface": "eth0", "wifi": None,                                       # a network cable
                            "tailscale": {"state": None, "ip": None, "name": None, "peers": []}})  # not installed
        snap["services"], snap["doors"], snap["jobs"] = [], [], []                              # nothing set up
        # no tool to count waiting updates on this system; the restart flag is a plain file check
        snap["updates"] = {"pending": None, "security": None, "reboot_required": False, "last_run_ts": None}
    return snap


def _procs(now: float, scenario: str) -> dict:
    busy = scenario in ("busy", "hot")
    names = [
        ("mediaserver", "user", 5.6, 1508401152), ("node", "user", 2.3, 593494016),
        ("python3", "user", 1.9, 412316860), ("postgres", "999", 1.1, 301989888),
        ("dockerd", "root", 0.7, 148897792), ("tailscaled", "root", 0.4, 61865984),
        ("notes-sync", "user", 0.6, 31352422), ("systemd-journald", "root", 0.2, 54525952),
        ("cockpit-ws", "root", 0.1, 23068672), ("sshd", "root", 0.0, 9437184),
    ]
    if scenario == "bare":
        names = [n for n in names if n[0] not in ("tailscaled", "cockpit-ws")]
    part_of = {"mediaserver": "media-server", "node": "photo-library", "dockerd": "docker", "tailscaled": "tailscaled",
               "notes-sync": "notes-sync"}
    procs = []
    for i, (name, user, cpu, mem) in enumerate(names):
        c = cpu * (0.5 + _smooth(now, 8 + i, f"p{i}"))
        if busy and i < 3:
            c = [640.0, 212.0, 96.0][i] * (0.8 + 0.3 * _smooth(now, 7, f"pb{i}"))
        procs.append({"pid": 900 + i * 137, "name": name, "user": user, "service": part_of.get(name), "cpu_pct": round(c, 1),
                      "mem": int(mem * (0.97 + 0.06 * _smooth(now, 60, f"pm{i}")))})
    if busy:
        procs.append({"pid": 48211, "name": "ffmpeg", "user": "user", "service": "media-server", "cpu_pct": round(310 + 40 * _smooth(now, 5, "ff"), 1),
                      "mem": 842137600})
    return {
        "count": 253 + int(6 * _smooth(now, 30, "pc")),
        "by_cpu": [p for p in sorted(procs, key=lambda p: -p["cpu_pct"]) if p["cpu_pct"] > 0][:8],
        "by_mem": sorted(procs, key=lambda p: -p["mem"])[:8],
    }


def tick(now: float | None = None) -> dict:
    return _tick_parts(now or time.time(), DEV.scenario, DEV.since)


# --------------------------------------------------------------------------- 1.5: open, found services, logs,
# containers, run now, the server card and rewind (API.md has each one)

LOG_MODES = ("ok", "slow", "forbidden", "off")
JOB_MODES = ("ok", "slow", "fail", "off")
MACHINE_MODES = ("ok", "slow", "fail", "off")
CONTAINER_MODES = ("ok", "slow", "fail", "off")
WATCH_MODES = ("ok", "slow", "fail", "off")
WATCH_BUTTONS = ("start", "stop", "restart")        # [actions.watch] buttons
CONTAINER_FILES = ("ok", "stale", "missing", "unreadable", "docker-down")
REWIND_MODES = ("on", "off", "young", "fresh", "broken")
ON_OFF = ("on", "off")
RESTART_WHY = ("none", "off", "encrypted", "mount", "cannot-check", "upgrading", "too-soon")
LEVELS = ("ok", "watch", "warn", "crit")
HEADLINES = {"ok": "At peace", "watch": "A little restless", "warn": "Needs a look", "crit": "In distress"}

LOG_LINES = 80              # [actions.logs] lines
JOB_RUN_S = 20              # how long a job started here runs
UPGRADE_S = 30              # how long "Install updates" takes here
REBOOT_S = 25               # how long the made-up server is away after "Restart the server"
REWIND_DAYS = 7             # [rewind] keep_days
FOUND_MAX = 24


def _rich(scenario: str) -> bool:
    """sparse and bare keep every 1.5 feature off, as a machine without the new tables."""
    return scenario not in ("sparse", "bare")


def _discover_on(scenario: str) -> bool:
    return _rich(scenario) and DEV.discover_mode == "on"


def _watch_on(scenario: str) -> bool:
    return _discover_on(scenario) and DEV.agent_mode != "off" and DEV.watch_mode != "off"


def _serve_on(scenario: str) -> bool:
    return _rich(scenario) and DEV.open_mode == "on"


def _logs_on(scenario: str) -> bool:
    return _rich(scenario) and DEV.agent_mode != "off" and DEV.logs_mode != "off"


def _jobs_on(scenario: str) -> bool:
    return _rich(scenario) and DEV.agent_mode != "off" and DEV.jobs_mode != "off"


def _machine_on(scenario: str) -> bool:
    return _rich(scenario) and DEV.agent_mode != "off" and DEV.machine_mode != "off"


def _containers_on(scenario: str) -> bool:
    return _rich(scenario) and DEV.containers_mode != "off"


def _container_restart_on(scenario: str) -> bool:
    return _containers_on(scenario) and DEV.agent_mode != "off"


def _rewind_on(scenario: str) -> bool:
    return _rich(scenario) and DEV.rewind_mode != "off"


def _rebooting(now: float | None = None) -> bool:
    """Is the made-up server away, after "Restart the server"? /api/* answers 503 and streams are cut."""
    now = now or time.time()
    return bool(DEV.restart) and DEV.restart["asked"] + 1.5 <= now < DEV.restart["back"]


# Open (API.md "Open"). From the settings these show without [open]; from Serve only with it.
OPEN_LINKS = {
    "media-server": {"url": "https://homelab.example.ts.net:8443/", "from": "serve", "public": False},
    "photo-library": {"url": "http://100.64.0.10:8420/", "from": "settings", "public": None},
    "home-automation": {"url": "https://homelab.example.ts.net:8123/", "from": "serve", "public": False},
    # a page Tailscale Funnel opens to the whole internet
    "auto.recipe-box": {"url": "https://homelab.example.ts.net:10000/", "from": "serve", "public": True},
    "door.cockpit": {"url": "https://homelab.example.ts.net:9090", "from": "settings", "public": None},
    "container.notes-search": {"url": "https://homelab.example.ts.net:7700/", "from": "serve", "public": False},
    "container.home-automation": {"url": "https://homelab.example.ts.net:8123/", "from": "serve", "public": False},
}


def _open(key: str, scenario: str):
    link = OPEN_LINKS.get(key)
    if not link or not _rich(scenario):
        return None
    if link["from"] == "serve" and not _serve_on(scenario):
        return None
    return dict(link)


# Services Nadi found by itself (API.md "Services Nadi found by itself"). first_seen is fixed from when the
# mock started, so "new" does not flicker. music-tagger was there on the first look: never new.
def _found(now: float, scenario: str) -> list[dict]:
    return [dict(svc, watch="add" if _watch_on(scenario) else None) for svc in _found_all(now, scenario)
            if svc["key"].removeprefix("auto.") not in DEV.watched]


def _found_watched(now: float, scenario: str) -> list[dict]:
    """The found ones that "Watch it" put into the settings here: watched like any other."""
    out = []
    for svc in _found_all(now, scenario):
        stem = svc["key"].removeprefix("auto.")
        if stem in DEV.watched:
            change = DEV.service_changes.get(stem)
            if change:
                runs = change["state"] == "active"
                svc = dict(svc, state=change["state"], ok=runs, since=change["ts"], mem=41943040 if runs else None, restarts=0,
                           stopped_by=None if runs else "Asha")
            out.append(dict(svc, key=stem, found=False, first_seen=None, new=False,
                            can=["restart", "stop"] if svc["state"] == "active" else ["start"],
                            watch="remove" if _watch_on(scenario) else None))
    return out


def _found_all(now: float, scenario: str) -> list[dict]:
    if not _discover_on(scenario):
        return []
    trouble = scenario == "trouble"

    def found(stem, label, first_seen, since, mem, state="active", restarts=0, first_look=False, what=""):
        runs = state == "active"
        return {"key": "auto." + stem, "label": label, "what": what, "scope": "user", "unit": stem + ".service",
                "state": state, "ok": runs, "since": round(since, 1), "mem": mem if runs else None,
                "auto_restart": True, "restarts": restarts, "stopped_by": None, "can": [],
                "found": True, "first_seen": round(first_seen, 1),
                "new": not first_look and now < first_seen + 7 * 86400}

    out = [
        found("recipe-box", "Recipe box", STARTED - 86400 * 1.6, STARTED - 86400 * 1.6, 88000000),
        # in "trouble" it crashed three hours ago: its lamp says so, and nothing else does
        found("music-tagger", "Music tagger", STARTED - 86400 * 30,
              STARTED - 3 * 3600 if trouble else BOOT_TS + 61, 41943040,
              state="failed" if trouble else "active", restarts=3 if trouble else 0, first_look=True,
              what="Tidies the tags of new albums and fetches the covers they lack"),
    ]
    return sorted(out, key=lambda svc: svc["label"].lower())


def _service_extras(svc: dict, scenario: str) -> dict:
    """The 1.5 fields of one service from the settings."""
    out = dict(svc)
    out.setdefault("unit", None if svc["scope"] == "probe" else svc["key"] + ".service")
    out.setdefault("found", False)
    out.setdefault("first_seen", None)
    out.setdefault("new", False)
    out.setdefault("watch", None)
    out["open"] = _open(svc["key"], scenario)
    out["logs"] = _logs_on(scenario) and out["scope"] != "probe"
    return out


# Containers (API.md "Containers"). In "trouble" notes-search keeps restarting: its policy says it should run.
CONTAINER_WHAT = {"photo-db": "The photo library's database. The library cannot save while it restarts.",
                  "notes-search": "Search for the notes app"}


def _container_trouble(scenario: str) -> bool:
    return scenario == "trouble" and "notes-search" not in DEV.container_changes


def _containers(now: float, scenario: str) -> dict:
    if not _containers_on(scenario):
        return {"state": "off", "ts": None, "more": 0, "items": []}
    written = round(now - (now - STARTED) % 30, 1)          # the helper writes every 30 seconds
    file = DEV.containers_file
    if file in ("missing", "unreadable"):
        return {"state": file, "ts": None, "more": 0, "items": []}
    if file == "docker-down":
        return {"state": "docker-down", "ts": written, "more": 0, "items": []}
    stale = file == "stale"

    def item(name, image, state, since, policy, ports, mem, health=None, restarts=0, ok=True):
        changed = DEV.container_changes.get(name)
        if changed:
            state, since, restarts, ok, health = "running", changed, 0, True, health or None
        runs = state in ("running", "restarting", "paused")
        can = (["restart"] if _container_restart_on(scenario) and not stale
               and state in ("running", "restarting", "exited", "created") else [])
        return {"name": name, "what": CONTAINER_WHAT.get(name, ""), "image": image, "state": state,
                "health": health, "since": round(float(since), 1) if since else None, "restarts": restarts,
                "policy": policy, "ports": ports,
                "mem": int(mem * (0.97 + 0.06 * _smooth(now, 50, name))) if mem and state == "running" else None,
                "ok": ok, "open": _open("container." + name, scenario), "can": can}

    trouble = _container_trouble(scenario)
    items = [
        item("photo-db", "postgres:16", "running", BOOT_TS + 30, "unless-stopped", [], 301989888, health="healthy"),
        item("notes-search", "getmeili/meilisearch:v1.11", "restarting" if trouble else "running",
             now - 40 if trouble else BOOT_TS + 31, "always", [7700], 196083712,
             restarts=7 if trouble else 0, ok=not trouble),
        item("home-automation", "ghcr.io/home-assistant/home-assistant:stable", "running", BOOT_TS + 33,
             "unless-stopped", [8123], 412316860),
        # no restart policy, ended by itself: listed for a day, quietly
        item("image-resize-test", "alpine:3.20", "exited", STARTED - 3 * 3600, "no", [], None),
    ]
    order = {"running": 0, "restarting": 0, "paused": 0}
    items.sort(key=lambda c: (c["ok"], order.get(c["state"], 1), c["name"]))
    return {"state": "stale" if stale else "ok", "ts": round(written - 240, 1) if stale else written,
            "more": 0, "items": items}


# Run now (API.md "Run now"). The jobs with run = true in the made-up settings.
JOB_RUN = ("backup", "offsite-copy", "photo-index")


def _job_extras(job: dict, now: float, scenario: str) -> dict:
    out = dict(job, running_since=None, started_by=None, can_run=False, logs=_logs_on(scenario))
    run = DEV.job_runs.get(job["key"])
    if run:
        out["started_by"] = run["who"]
        if now < run["end"]:
            out.update(running=True, running_since=round(run["start"], 1))
        else:
            out.update(last_ts=round(run["end"], 1), last_ok=run["ok"])
    out["can_run"] = _jobs_on(scenario) and job["key"] in JOB_RUN and not out["running"]
    return out


def _job_fixed(key: str, now: float) -> bool:
    """Did a run started here end well? Then the job's issue is over."""
    run = DEV.job_runs.get(key)
    return bool(run) and now >= run["end"] and run["ok"]


# The server card (API.md "The server card").
RESTART_SAY = {
    "off": None,
    "encrypted": "The main disk is encrypted and may ask for its passphrase at boot, so the server might not come back by itself.",
    "mount": "/mnt/photos has no nofail in /etc/fstab. If its drive were missing, the server would not finish starting.",
    "cannot-check": "Nadi could not read /etc/fstab, so it cannot tell whether the server would come back by itself.",
    "upgrading": "Updates are being installed. Restart once they are done.",
    "too-soon": "The server was restarted from here a few minutes ago. Wait 10 minutes between restarts.",
}


def _machine(now: float, scenario: str) -> dict:
    off = {"upgrade": {"offered": False, "why_not": "off", "say": None, "running": False, "since": None, "last": None},
           "restart": {"offered": False, "why_not": "off", "say": None, "last_ts": None},
           "restart_window": _restart_window(now, scenario)}
    if not _machine_on(scenario):
        return off
    trouble = scenario == "trouble"
    up = DEV.upgrade
    running = bool(up) and now < up["end"]
    if up and not running:
        n = up["packages"]
        last = {"ts": round(up["end"], 1), "result": "done", "packages": n,
                "say": "%d packages were updated." % n if n else "Everything was up to date already."}
    elif trouble:
        last = {"ts": round(STARTED - 86400 * 9, 1), "result": "busy", "packages": None,
                "say": "Another program was installing updates, so nothing was installed. Try again later."}
    else:
        last = {"ts": round(STARTED - 86400 * 5.2, 1), "result": "done", "packages": 6, "say": "6 packages were updated."}
    if DEV.restart_why is not None:
        why = None if DEV.restart_why == "none" else DEV.restart_why
    elif running:
        why = "upgrading"
    elif DEV.restart and now - DEV.restart["asked"] < 600:
        why = "too-soon"
    else:
        why = "mount" if trouble else None
    return {"upgrade": {"offered": True, "why_not": None, "say": None, "running": running,
                        "since": round(up["start"], 1) if running else None, "last": last},
            "restart": {"offered": why is None, "why_not": why, "say": RESTART_SAY.get(why),
                        "last_ts": round(DEV.restart["asked"], 1) if DEV.restart else None},
            "restart_window": _restart_window(now, scenario)}


WINDOW_STATES = ("now", "later", "none", "unknown", "off")
WINDOW_AS = {"calm": "now", "on-battery": "now", "busy": "later", "trouble": "later", "hot": "none"}
WINDOW_SOURCES = (("system", "System timers", 21, 1), ("user", "User timers", 3, 1), ("cron", "Cron", 1, 0),
                  ("hermes", "Hermes", 5, 1), ("t3", "T3 Code", 2, 0), ("updates", "Automatic updates", 0, 0))


def _restart_window(now: float, scenario: str):
    """`machine.restart_window`: the next quiet time for a restart."""
    state = WINDOW_AS.get(scenario, "off") if DEV.window_state == "as" else DEV.window_state
    if state == "off" or not _rich(scenario):
        return None
    ts = now - (now - STARTED) % 120                        # worked out every 2 minutes
    trouble = scenario == "trouble"
    sources = [{"key": key, "label": label, "state": "ok", "jobs": jobs, "frequent": frequent, "say": None}
               for key, label, jobs, frequent in WINDOW_SOURCES]
    if state == "unknown":
        sources = [dict(s, state="unread", jobs=0, frequent=0, say="%s could not be read." % s["label"])
                   for s in sources]
    elif trouble:
        sources[4].update(state="unread", jobs=0, frequent=0, say="T3 Code's tasks could not be read.")
    out = {"ts": round(ts, 1), "state": state, "start": None, "end": None, "before": None, "next": None, "busy": [],
           "complete": state != "unknown" and not trouble, "sources": sources}
    if state in ("now", "later"):
        slot = (now // 600 + 1) * 600                       # a start that stays put while the page is open
        start = ts if state == "now" else slot + (1500 if trouble else 0)
        job, label = min((job, label) for job, label in (
            (_next_clock(start + 3600, 3), "Nightly backup"), (_next_clock(start + 3600, 9), "Backup check"),
            (_next_clock(start + 3600, 18), "Photo index")))
        out.update(start=round(start, 1), end=round(job - 300, 1),
                   next={"label": label, "source": "user" if label == "Photo index" else "system",
                         "ts": round(job, 1)})
        if state == "later" and not trouble:
            out["busy"] = [{"label": "A Hermes job", "source": "hermes", "until": round(slot, 1)}]
        elif state == "later":
            out["before"] = {"label": "A Hermes job", "source": "hermes", "ts": round(slot + 600, 1)}
    return out


def _pending_after_upgrade(now: float, updates: dict) -> dict:
    """An "Install updates" that ended here leaves nothing pending."""
    up = DEV.upgrade
    if up and now >= up["end"] and updates.get("pending") is not None:
        return dict(updates, pending=0, security=0)
    return updates


# Logs (API.md "Logs"). Lines are made up from a pool per thing, one every few seconds, so following works.
LOG_ANCHOR = 1_700_000_000
LOG_SEQNUM = hashlib.sha256(b"seqnum").hexdigest()[:32]
LOG_BOOT = hashlib.sha256(b"boot").hexdigest()[:32]
CURSOR_RE = re.compile(r"s=[0-9a-f]{32};i=[0-9a-f]{1,16};b=[0-9a-f]{32};m=[0-9a-f]{1,16};t=[0-9a-f]{1,16};"
                       r"x=[0-9a-f]{1,16}")
_LONG = ("Library scan details: " + ", ".join("Films/Season %d/Episode %02d.mkv" % (season, ep)
                                               for season in range(1, 4) for ep in range(1, 12)))
LOG_POOL = {
    "media-server": [(6, "GET /library/sections 200 in 12 ms"), (6, "Scanned the Films folder: 3 new files"),
                     (6, "Transcoder started for Living room TV (1080p)"), (6, "Transcoder stopped after 42 minutes"),
                     (4, "Slow disk read: 1.8 s for one thumbnail"), (6, "Session from Asha's phone ended"),
                     (6, _LONG)],
    "photo-library": [(6, "Indexed 12 new photos from Asha's phone"), (6, "GET /api/assets?page=3 200 in 41 ms"),
                      (6, "Thumbnail cache holds 1.2 GB"), (6, "Face groups updated: 2 new"),
                      (4, "Upload from tablet paused: the device went to sleep")],
    "notes-sync": [(6, "Synced 4 changes with laptop"), (6, "Synced 1 change with phone"),
                   (5, "Device tablet has been away for 6 days")],
    "docker": [(6, "Container notes-search: health check passed"), (6, "Pulled image postgres:16 (up to date)"),
               (6, "Cleaned up 2 unused networks")],
    "tailscaled": [(6, "netcheck: UDP is true, nearest relay is fra"), (6, "magicsock: endpoints changed"),
                   (6, "peer laptop is now direct")],
    "unattended-upgrades": [(6, "Checking for new security updates"),
                            (6, "No packages found that can be upgraded unattended")],
    "nadi": [(6, "history: 1 row written"), (6, "Nadi 1.6.0 is watching 8 services")],
    "auto.recipe-box": [(6, "GET / 200 in 3 ms"), (6, "Saved recipe 'Lentil soup'"),
                        (4, "Image too large, resized to 1600 px")],
    "auto.music-tagger": [(6, "Tagged 14 tracks of a new album"), (6, "Waiting for new albums")],
    "job.backup": [(6, "Copying ~/photos to the backup disk"), (6, "Copied 1,204 files (2.3 GB) in 11 minutes"),
                   (6, "Backup finished, 412 GB free on the backup disk")],
    "job.offsite-copy": [(6, "Uploading the night's changes"), (6, "Sent 380 MB in 9 minutes")],
    "job.photo-index": [(6, "Sorting 31 new photos by date and place"), (6, "Done: 31 photos sorted")],
}
LOG_GENERIC = [(6, "Working"), (6, "Health check passed")]
LOG_FAILURE = {
    "photo-library": [(3, "Could not open the photo folder /srv/photos: No such file or directory"),
                      (4, "photo-library.service: Main process exited, code=exited, status=1/FAILURE"),
                      (4, "photo-library.service: Failed with result 'exit-code'."),
                      (6, "photo-library.service: Scheduled restart job, restart counter is at 5."),
                      (3, "photo-library.service: Start request repeated too quickly."),
                      (3, "Failed to start photo-library.service - Photo library.")],
    "auto.music-tagger": [(2, "Out of memory while reading a cover image"),
                          (4, "music-tagger.service: Main process exited, code=killed, status=9/KILL"),
                          (3, "Failed to start music-tagger.service - Music tagger.")],
    "job.offsite-copy": [(3, "Upload failed: the storage service answered 503 three times"),
                         (4, "offsite-copy.service: Main process exited, code=exited, status=2/INVALIDARGUMENT")],
}
UPGRADE_LOG = [(6, "Hit:1 http://archive.ubuntu.com/ubuntu resolute InRelease"), (6, "Reading package lists..."),
               (6, "Calculating upgrade..."), (6, "The following packages will be upgraded:"),
               (6, "  curl libcurl4t64 openssl libssl3t64 python3.14 tzdata"),
               (6, "Unpacking openssl (3.5.1-1ubuntu2) over (3.5.1-1ubuntu1) ..."),
               (6, "Setting up tzdata (2026b-1) ..."), (6, "Processing triggers for man-db ..."),
               (6, "6 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.")]


def _log_source(kind: str, key, snap: dict):
    """(unit, scope, pool name) for a request, or None when there is no such log."""
    if kind == "service":
        svc = next((x for x in snap["services"] if x["key"] == key), None)
        if svc is None or svc["scope"] == "probe":
            return None
        return svc["unit"], ("user" if svc["scope"] == "user" else "system"), key
    if kind == "job":
        job = next((x for x in snap["jobs"] if x["key"] == key), None)
        return (key + ".service", job["scope"], "job." + key) if job else None
    if kind == "upgrade":
        return ("nadi-upgrade.service", "system", "upgrade") if snap["machine"]["upgrade"]["offered"] else None
    return None


def _cursor(n: int, ts: float) -> str:
    return "s=%s;i=%x;b=%s;m=%x;t=%x;x=%s" % (LOG_SEQNUM, n, LOG_BOOT, max(0, int((ts - BOOT_TS) * 1e6)),
                                             int(ts * 1e6), hashlib.sha256(b"%d" % n).hexdigest()[:16])


def _log_entries(name: str, now: float, scenario: str) -> list[tuple]:
    """The newest 200 lines of one log, oldest first: (n, ts, priority, text)."""
    if name == "upgrade":
        up = DEV.upgrade
        start = up["start"] if up else STARTED - 86400 * 5.2 - 300
        out = []
        for i, (prio, text) in enumerate(UPGRADE_LOG):
            ts = start + 1 + i * (UPGRADE_S / len(UPGRADE_LOG))
            if ts <= now:
                out.append((int(start) * 16 + i, ts, prio, text))
        return out
    period = 6 + int(_h("lp", name) * 14)
    pool = LOG_POOL.get(name, LOG_GENERIC)
    stop = None
    if scenario == "trouble":
        if name == "photo-library" and "photo-library" not in DEV.service_changes:
            stop = DEV.since - 2520
        elif name == "auto.music-tagger":
            stop = STARTED - 3 * 3600
        elif name == "job.offsite-copy" and not _job_fixed("offsite-copy", now):
            stop = _last_clock(now, 3, 20) + 780
    end = min(now, stop) if stop else now
    last = int((end - LOG_ANCHOR) // period)
    out = []
    for n in range(last - 199, last + 1):
        prio, text = pool[int(_h("ll", name, n) * len(pool))]
        out.append((n, LOG_ANCHOR + n * period + _h("lt", name, n) * (period - 1), prio, text))
    failure = LOG_FAILURE.get(name) if stop else None
    if failure:
        tail = out[-len(failure):]
        out[-len(failure):] = [(n, ts, prio, text) for (n, ts, _p, _t), (prio, text) in zip(tail, failure)]
    return out


def logs_answer(kind: str, key, after, until, snap: dict, now: float):
    """(status, body) of GET /api/logs, past the checks of who is asking."""
    src = _log_source(kind, key, snap)
    if src is None:
        return 404, {"ok": False, "error": "no-such-log", "say": "Nadi has no log for that."}
    unit, scope, name = src
    body = {"kind": kind, "key": key, "unit": unit, "scope": scope, "lines": [], "cursor": after,
            "follow": until is None, "skipped": False, "state": "ok", "say": None}
    if name == "ufw":
        return 200, dict(body, state="empty", say="It has written nothing that is still kept.")
    if scenario_is("trouble") and name == "unattended-upgrades":
        return 200, dict(body, state="no-access",
                         say="Nadi's account may not read the system's logs. Add it to the adm group, then restart Nadi.")
    entries = _log_entries(name, now, DEV.scenario)
    if after is not None:
        seen = int(after.split(";")[1][2:], 16)
        entries = [e for e in entries if e[0] > seen]
    if until is not None:
        entries = [e for e in entries if e[1] <= until]
    if len(entries) > LOG_LINES:
        body["skipped"] = after is not None
        entries = entries[-LOG_LINES:]
    body["lines"] = [{"ts": round(ts, 3), "priority": prio, "text": text[:500]} for _n, ts, prio, text in entries]
    if entries:
        body["cursor"] = _cursor(entries[-1][0], entries[-1][1])
    if not entries and after is None:
        body.update(state="empty", say="It has written nothing that is still kept.")
    if DEV.logs_mode == "slow":
        body.update(state="slow", say="The log took longer than 5 seconds to read. These are the lines that came.")
    return 200, body


def scenario_is(name: str) -> bool:
    return DEV.scenario == name


# Rewind (API.md "Rewind"). The made-up week: what the journal says happened, a bad night two nights
# before the mock started, the restart before this boot (a gap), a deploy of Nadi (a blind stretch)
# and, in "trouble", what is wrong now from when it began.

def _bad_night() -> float:
    return _last_clock(STARTED, 2, 50) - 2 * 86400


def _windows(now: float, scenario: str) -> list[tuple]:
    """Every issue of the past week: (key, level, title, start, end). The present ones end in the future."""
    if not _rich(scenario):
        return []
    night = _bad_night()
    out = [
        ("temp.cpu", "watch", "CPU is warm", night - 360, night),
        ("temp.cpu", "warn", "CPU is running hot", night, night + 39 * 60),
        ("service.photo-library", "warn", "Photo library is not running", night + 15 * 60, night + 50 * 60),
        ("door.tailscale", "crit", "Tailscale is closed", night + 20 * 60, night + 28 * 60),
        ("temp.cpu", "watch", "CPU is warm", now - 3600 * 30.5, now - 3600 * 30.4),
        ("power.battery", "warn", "Running on battery", now - 3600 * 9.3, now - 3600 * 9.3 + 40),
        ("net.internet", "warn", "Internet is unreachable", now - 3600 * 52, now - 3600 * 51.9),
        ("service.notes-sync", "warn", "Notes sync is not running", now - 3600 * 70, now - 3600 * 70 + 95),
    ]
    for issue in _tick_parts(now, scenario, DEV.since)["verdict"]["issues"]:
        out.append((issue["key"], issue["level"], issue["title"], issue["since"], now + 86400))
    return out


def _rewind_gaps(now: float, scenario: str) -> list[tuple]:
    """Stretches with no moment: (start, end, kind)."""
    blind = math.floor((now - 7.2 * 3600) / 60) * 60
    gaps = [(BOOT_TS - UPTIME_GAP_S, BOOT_TS, "off"), (blind, blind + 900, "blind")]
    if scenario == "trouble":
        gaps.append((STARTED - 86400 * 2.2, STARTED - 86400 * 2.2 + 26 * 60, "off"))
    if DEV.restart:
        gaps.append((DEV.restart["asked"] + 1.5, DEV.restart["back"], "off"))
    return sorted(gaps)


def _rewind_since(now: float):
    """The oldest moment kept, or None before the first (fresh)."""
    if DEV.rewind_mode == "fresh":
        return None
    if DEV.rewind_mode == "young":
        return math.ceil(DEV.rewind_young / 60) * 60
    return math.ceil((now - REWIND_DAYS * 86400) / 60) * 60


def _rewind_unkept(now: float) -> list[tuple]:
    """Stretches after `since` when Rewind was switched off: the history kept the vitals, no moment
    was kept. (start, end), whole minutes."""
    if DEV.rewind_mode != "on":
        return []
    start = math.floor((now - 3.3 * 86400) / 60) * 60
    return [(start, start + 3 * 3600)]


def _rewind_state(now: float, scenario: str) -> dict:
    if not _rewind_on(scenario):
        return {"on": False, "keep_days": None, "since": None}
    since = _rewind_since(now)
    return {"on": True, "keep_days": REWIND_DAYS, "since": None if since is None else float(since)}


def _worst(levels) -> str:
    return max(levels, key=LEVELS.index, default="ok")


def rewind_strip(rng: str, now: float, scenario: str) -> dict:
    step, count = {"1h": (60, 60), "24h": (300, 288), "7d": (1800, 336)}[rng]
    end = math.floor(now / step) * step
    ts = [end - step * (count - 1 - i) for i in range(count)]
    since, keep_from = _rewind_since(now), now - REWIND_DAYS * 86400
    kept_from = now if since is None else since
    gaps, windows = _rewind_gaps(now, scenario) + [(a, b, "unkept") for a, b in _rewind_unkept(now)], \
        _windows(now, scenario)
    levels = []
    for t in ts:
        lo, hi = max(t, kept_from), min(t + step, now)
        if lo >= hi or any(g0 <= lo and hi <= g1 for g0, g1, _k in gaps):
            levels.append(None)
            continue
        levels.append(_worst(w[1] for w in windows if w[3] < hi and w[4] > lo))
    first = ts[0]
    out_gaps = []
    if kept_from > first:
        out_gaps.append({"start": float(first), "end": round(float(kept_from), 1), "kind": "unkept"})
    for g0, g1, kind in sorted(gaps):
        g0, g1 = max(g0, first, kept_from), min(g1, now)
        if g1 - g0 >= 120:
            out_gaps.append({"start": round(float(g0), 1), "end": round(float(g1), 1), "kind": kind})
    return {"range": rng, "step_s": step, "since": None if since is None else float(since),
            "keep_from": round(keep_from, 1), "t": ts, "level": levels, "gaps": out_gaps}


def _minute_kept(m: float, now: float, gaps) -> bool:
    latest = math.floor(now / 60) * 60 - 60
    return now - 90 * 86400 <= m <= latest and not any(g0 <= m < g1 for g0, g1, _k in gaps)


def _nearest(m: float, now: float, gaps, way: int):
    """The nearest minute on one side of m that would answer 200, or None."""
    latest = math.floor(now / 60) * 60 - 60
    oldest = math.ceil((now - 90 * 86400) / 60) * 60
    x = min(m, latest) if way < 0 else max(m, oldest)
    for _ in range(len(gaps) + 2):
        inside = next((g for g in gaps if g[0] <= x < g[1]), None)
        if inside is None:
            break
        x = (math.floor(inside[0] / 60) * 60 - 60) if way < 0 else math.ceil(inside[1] / 60) * 60
    return float(x) if oldest <= x <= latest else None


def moment(ts: float, now: float, scenario: str):
    """(status, body) of GET /api/moment."""
    gaps = _rewind_gaps(now, scenario)
    m = math.floor(ts / 60) * 60
    at = next((c for c in (m, m - 60, m + 60, m - 120, m + 120)
               if abs(c - ts) <= 150 and _minute_kept(c, now, gaps)), None)
    if at is None:
        return 404, {"error": "no-moment", "before": _nearest(m, now, gaps, -1), "after": _nearest(m, now, gaps, 1)}
    live = snapshot(now)
    since = _rewind_since(now)
    vitals_only = since is None or at < since or at < now - REWIND_DAYS * 86400 or \
        any(a <= at < b for a, b in _rewind_unkept(now))
    reach = {"busy": 25 * 60, "hot": 9 * 60, "on-battery": 52 * 60}.get(scenario, 10 ** 9)
    sc = scenario if at >= DEV.since - reach else "calm"
    s = sim(at + 30, sc)
    windows = [w for w in _windows(now, scenario) if w[3] <= at < w[4]]
    down = set(w[0] for w in windows)

    def nulls(obj):
        return {k: None for k in obj}

    snap = dict(live)
    snap.update({"ts": float(at), "at": float(at), "rewound": True, "kept": "vitals" if vitals_only else "full",
                 "format": 1})
    snap["host"] = dict(live["host"], boot_ts=None, uptime_s=None)
    issues = []
    for key, level, title, _start, _end in sorted(windows, key=lambda w: (-LEVELS.index(w[1]), w[3])):
        if not any(i["key"] == key for i in issues):
            issues.append({"key": key, "level": level, "title": title, "detail": None, "since": None,
                           "next": None, "self_heals": None})
    level = issues[0]["level"] if issues else "ok"
    if issues:
        summary = issues[0]["title"] + "." + (" %d more things needed a look." % (len(issues) - 1)
                                               if len(issues) > 2 else " One more thing needed a look."
                                               if len(issues) == 2 else "")
    else:
        summary = "All was well."
    snap["verdict"] = {"level": level, "headline": HEADLINES[level], "summary": summary, "issues": issues}
    cpu = live["cpu"]
    snap["cpu"] = dict(cpu, pct=s["cpu"], load=[s["load1"], None, None], mhz_avg=None, mhz_max=None,
                       per_thread=[dict(p, mhz=None) for p in s["per"]])
    mem = live["mem"]
    used = int(mem["total"] * s["mem"] / 100)
    snap["mem"] = dict(nulls(mem), total=mem["total"], pct=s["mem"], used=used, available=mem["total"] - used,
                       swap_total=mem["swap_total"], swap_pct=mem["swap_pct"])
    main = _main_disk(at, scenario)
    snap["disks"] = [main]
    snap["disk_io"] = {"read_bps": s["rd"], "write_bps": s["wr"]}
    snap["net_io"] = {"rx_bps": s["rx"], "tx_bps": s["tx"]}
    ssd_c = round(33.9 + (s["temp"] - 58) * 0.12, 1)
    snap["temps"] = {"cpu_c": s["temp"], "cpu_crit_c": live["temps"]["cpu_crit_c"],
                     "sensors": [x for x in ({"key": "cpu", "label": "CPU", "c": s["temp"], "crit_c": 100.0},
                                             {"key": "ssd", "label": "SSD", "c": ssd_c, "crit_c": 83.9})
                                 if any(y["key"] == x["key"] for y in live["temps"]["sensors"])],
                     "cores": [], "fans": [{"label": "Fan 1", "rpm": s["fan"]}] if live["temps"]["fans"] else []}
    snap["nvme"] = dict(live["nvme"], temp_c=ssd_c) if live["nvme"] else None
    battery = live["battery"]
    snap["battery"] = dict(nulls(battery), present=battery["present"],
                           pct=round(battery_pct(at, sc, DEV.since)) if battery["present"] else None,
                           charger={"online": None, "kind": None, "max_w": None})
    snap["net"] = {"iface": None, "ip": None, "rx_total": None, "tx_total": None, "wifi": None,
                   "ping": {"gateway_ms": None, "internet_ms": None, "internet_ok": None},
                   "tailscale": {"state": None, "ip": None, "name": None, "peers": []}}
    snap["folders"] = {"ts": None, "base": None, "items": []}
    snap["demos"] = {"ts": None, "items": []}
    snap["updates"] = {"pending": None, "security": None, "reboot_required": None, "last_run_ts": None}
    snap["forecast"] = None
    snap["uptime"] = None
    services = []
    for svc in live["services"]:
        if svc["found"] and (svc["first_seen"] or 0) > at:
            continue                            # not there yet
        fails = "service." + svc["key"] in down or (
            svc["found"] and svc["state"] == "failed" and at >= (svc["since"] or 0))
        state = "failed" if fails else ("healthy" if svc["scope"] == "probe" else "active")
        services.append(dict(svc, state=state, ok=not fails, since=None, auto_restart=None, restarts=None,
                             stopped_by=None, first_seen=None, new=False, can=[], open=None,
                             mem=None if fails or svc["mem"] is None else int(svc["mem"] * (0.9 + 0.2 * _h("m", svc["key"], at)))))
    snap["services"] = services
    snap["doors"] = [dict(d, ok="door." + d["key"] not in down, detail=None, open=None) for d in live["doors"]]
    snap["shares"] = [dict(x, ok="share." + x["key"] not in down, detail=None) for x in live["shares"]]
    jobs = []
    for job in live["jobs"]:
        hour, minute, took = JOB_CLOCK.get(job["key"], (3, 0, 600))
        start = _last_clock(at, hour, minute)
        running = start <= at < start + took
        last = start + took if not running else start - 86400 + took
        jobs.append(dict(job, last_ts=round(last, 1), last_ok="job." + job["key"] not in down, running=running,
                         next_ts=None, running_since=None, started_by=None, can_run=False))
    snap["jobs"] = jobs
    cont = live["containers"]
    snap["containers"] = dict(cont, ts=None, more=0, items=[
        dict(c, state="restarting" if "container." + c["name"] in down else
             ("exited" if c["state"] == "exited" else "running"),
             ok="container." + c["name"] not in down, image=None, health=None, since=None, restarts=None,
             policy=None, ports=[], open=None, can=[]) for c in cont["items"]])
    procs = _procs(at, sc)
    trim = lambda rows: [dict(p, pid=None, user=None) for p in rows[:6]]      # noqa: E731
    snap["procs"] = {"count": None, "by_cpu": trim(procs["by_cpu"]), "by_mem": trim(procs["by_mem"])}
    snap["events"] = [e for e in _all_events(now) if e["ts"] <= at + 60][:40]
    snap["actions"] = {k: (v if k == "logs" else False) for k, v in live["actions"].items()}
    snap["machine"] = {"upgrade": {"offered": False, "why_not": "rewound", "say": None, "running": False,
                                   "since": None, "last": None},
                       "restart": {"offered": False, "why_not": "rewound", "say": None, "last_ts": None},
                       "restart_window": None}
    snap["discover"] = dict(live["discover"], ts=None, more=0)
    if vitals_only:
        snap["verdict"] = {"level": None, "headline": None, "summary": None, "issues": []}
        snap["cpu"]["per_thread"] = []
        for name in ("services", "doors", "shares", "jobs"):
            snap[name] = []
        snap["containers"] = {"state": "off", "ts": None, "more": 0, "items": []}
        snap["procs"] = {"count": None, "by_cpu": [], "by_mem": []}
    return 200, snap


# --------------------------------------------------------------------------- history

RANGES = {"live": (2, 150), "1h": (10, 360), "24h": (300, 288), "7d": (1800, 336), "30d": (7200, 360)}
SERIES = ["cpu_pct", "cpu_pct_max", "mem_pct", "swap_pct", "temp_c", "temp_c_max", "load1", "rx_bps", "tx_bps",
          "read_bps", "write_bps", "disk_pct", "batt_pct", "fan_rpm", "ssd_c"]


def _in_gap(t: float, now: float, rng: str) -> bool:
    if BOOT_TS - UPTIME_GAP_S <= t < BOOT_TS:                 # off before the last boot
        return True
    if rng == "30d" and now - 86400 * 17.3 <= t < now - 86400 * 17.3 + 5 * 3600:   # a longer power cut
        return True
    if rng in ("24h", "1h") and now - 7.2 * 3600 <= t < now - 7.2 * 3600 + 900:    # Nadi itself restarted
        return True
    if rng == "1h" and now - 1500 <= t < now - 1440:
        return True
    return False


def history(rng: str) -> dict:
    step, count = RANGES[rng]
    now = time.time()
    scenario, since = DEV.scenario, DEV.since
    end = math.floor(now / step) * step
    ts = [end - step * (count - 1 - i) for i in range(count)]
    series = {k: [] for k in SERIES}
    sub = 1 if step <= 10 else 6                       # samples per bucket for avg / max
    # how far back the scenario "has been going on"
    reach = {"busy": 25 * 60, "hot": 9 * 60, "on-battery": 52 * 60}.get(scenario, 10**9)
    for t in ts:
        if _in_gap(t, now, rng) or (scenario == "sparse" and (t < now - step * count * 0.45)):
            for k in SERIES:
                series[k].append(None)
            continue
        sc = scenario if (t >= since - reach) else "calm"
        samples = [sim(t + step * j / sub, sc) for j in range(sub)]
        n = len(samples)
        avg = lambda key: sum(s[key] for s in samples) / n      # noqa: E731
        cpu_max = max(s["cpu"] for s in samples)
        temp_max = max(s["temp"] for s in samples)
        if sub > 1:                                             # a long bucket has seen higher peaks
            cpu_max = min(100.0, cpu_max + 4 + 26 * _h("cm", t) ** 3)
            temp_max = temp_max + 1.0 + 5 * _h("tm", t) ** 3
        row = {
            "cpu_pct": _r1(avg("cpu")), "cpu_pct_max": _r1(cpu_max),
            "mem_pct": _r1(avg("mem")), "swap_pct": 0.2 if scenario != "trouble" else 35.0,
            "temp_c": _r1(avg("temp")), "temp_c_max": _r1(temp_max),
            "load1": round(avg("load1"), 2),
            "rx_bps": int(avg("rx")), "tx_bps": int(avg("tx")),
            "read_bps": int(avg("rd")), "write_bps": int(avg("wr")),
            "disk_pct": disk_pct(t, scenario),
            "batt_pct": _r1(battery_pct(t, sc, since)),
            "fan_rpm": int(avg("fan")),
            "ssd_c": _r1(33.9 + (avg("temp") - 58) * 0.12),
        }
        if scenario == "sparse":
            for k in ("temp_c", "temp_c_max", "rx_bps", "tx_bps", "read_bps", "write_bps", "batt_pct",
                      "fan_rpm", "ssd_c", "swap_pct", "load1", "cpu_pct_max"):
                row[k] = None
        if scenario == "bare":                                  # no battery, no fan, no SSD sensor, no swap
            row.update({"batt_pct": None, "fan_rpm": None, "ssd_c": None, "swap_pct": 0.0})
        for k in SERIES:
            series[k].append(row[k])
    return {"range": rng, "step_s": step, "t": ts, "series": series}


# --------------------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "nadi-mock"

    def log_message(self, fmt, *args):  # quieter log: skip static files
        if self.path.startswith(("/api/", "/dev/")) and "/api/stream" not in self.path:
            super().log_message(fmt, *args)

    # -- helpers
    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        self._send(status, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    # -- routes
    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith("/api/") and _rebooting():
            return self._json({"error": "the made-up server is restarting"}, 503)
        if path == "/api/act/demo" and not PROXY:
            return self._act_demo()
        if path == "/api/act/service" and not PROXY:
            return self._act_service()
        if path == "/api/act/job" and not PROXY:
            return self._act_job()
        if path == "/api/act/machine" and not PROXY:
            return self._act_machine()
        if path == "/api/act/container" and not PROXY:
            return self._act_container()
        if path == "/api/act/watch" and not PROXY:
            return self._act_watch()
        if path != "/api/act/agent" or DEV.agent_mode == "off" or PROXY:
            return self._send(405, b"Method Not Allowed\n", "text/plain; charset=utf-8", {"Allow": "GET, HEAD"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 1024)) or b"{}")
            key = body.get("issue") if isinstance(body, dict) else None
        except (ValueError, OSError):
            key = None
        if not isinstance(key, str) or self.headers.get("X-Nadi-Action") != "1":
            return self._json({"ok": False, "error": "bad-request", "say": "That request was not understood."}, 400)
        if not DEV.can_act:
            return self._json({"ok": False, "error": "not-allowed",
                               "say": "This device is not allowed to ask an agent."}, 403)
        issue = next((i for i in snapshot()["verdict"]["issues"] if i["key"] == key), None)
        if issue is None:
            return self._json({"ok": False, "error": "no-such-issue",
                               "say": "That is no longer showing. It may have mended itself."}, 404)
        if key in DEV.threads:
            return self._json({"ok": True, "thread": DEV.threads[key], "existing": True})
        time.sleep(4.0 if DEV.agent_mode == "slow" else 1.1)
        if DEV.agent_mode == "fail":
            return self._json({"ok": False, "error": "agent-failed",
                               "say": "The agent could not be started. Nothing was changed."}, 502)
        now = round(time.time(), 1)
        thread = {"link": "https://app.t3.codes/threads/example/" + key.replace(".", "-"), "ts": now}
        with DEV.cond:
            DEV.threads[key] = thread
            DEV.agent_events.append({"ts": now, "level": "info", "kind": "agent",
                                     "title": "An agent was asked to look",
                                     "detail": "About: %s." % issue["title"], "link": thread["link"]})
            DEV.version += 1
            DEV.cond.notify_all()
        return self._json({"ok": True, "thread": thread, "existing": False})

    def _act_service(self):
        """POST /api/act/service: start, stop or restart one watched service. /dev/demos?mode= sets how it goes."""
        if DEV.agent_mode == "off":
            return self._send(405, b"Method Not Allowed\n", "text/plain; charset=utf-8", {"Allow": "GET, HEAD"})
        key = verb = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 1024)) or b"{}")
            if isinstance(body, dict):
                key, verb = body.get("service"), body.get("do")
        except (ValueError, OSError):
            pass
        if not isinstance(key, str) or verb not in ("start", "stop", "restart") or self.headers.get("X-Nadi-Action") != "1":
            return self._json({"ok": False, "error": "bad-request", "say": "Nadi could not read that request."}, 400)
        if not DEV.can_act:
            return self._json({"ok": False, "error": "not-allowed", "say": "This device may not stop or start a service."}, 403)

        def find():
            return next((s for s in snapshot()["services"] if s["key"] == key), None)
        svc = find()
        if svc is None or key not in SERVICE_BUTTONS and key not in DEV.watched:
            return self._json({"ok": False, "error": "no-such-service", "say": "Nadi does not watch a service of that name."}, 404)
        if verb not in SERVICE_BUTTONS.get(key, WATCH_BUTTONS):
            return self._json({"ok": False, "error": "not-offered", "say": "That button is not switched on for this service."}, 409)
        with DEV.demo_lock:
            time.sleep(4.0 if DEV.demos_mode == "slow" else 1.4)
            if DEV.demos_mode == "fail":
                return self._json({"ok": False, "error": "failed",
                                   "say": "It did not %s. Nadi's log on the server says why." % verb}, 502)
            now = round(time.time(), 1)
            done = {"start": "started", "stop": "stopped", "restart": "restarted"}[verb]
            with DEV.cond:
                DEV.service_changes[key] = {"state": "inactive" if verb == "stop" else "active", "ts": now}
                DEV.agent_events.append({"ts": now, "level": "info", "kind": "action", "title": "%s was %s" % (svc["label"], done),
                                         "detail": "Asha asked Nadi to %s it." % verb, "link": None})
                DEV.version += 1
                DEV.cond.notify_all()
        return self._json({"ok": True, "service": find(),
                           "say": "%s is %s." % (svc["label"], "stopped" if verb == "stop" else "running again")})

    def _act_demo(self):
        """POST /api/act/demo: stop or start one demo, with the checks the agent route has."""
        if DEV.agent_mode == "off":                 # no [actions] table at all
            return self._send(405, b"Method Not Allowed\n", "text/plain; charset=utf-8", {"Allow": "GET, HEAD"})
        demo_id = verb = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 1024)) or b"{}") if length <= 1024 else None
            if isinstance(body, dict):
                demo_id, verb = body.get("demo"), body.get("do")
        except (ValueError, OSError):
            pass
        if not isinstance(demo_id, str) or verb not in ("stop", "start") or self.headers.get("X-Nadi-Action") != "1":
            return self._json({"ok": False, "error": "bad-request", "say": "That request was not understood."}, 400)
        if not DEV.can_act:
            return self._json({"ok": False, "error": "not-allowed",
                               "say": "This device is not allowed to stop or start things."}, 403)
        scenario = DEV.scenario
        if not _demos_on(scenario):
            return self._json({"ok": False, "error": "not-enabled",
                               "say": "Stopping demos is not set up on this Nadi."}, 503)

        def find():
            return next((d for d in _demos(time.time(), scenario)["items"] if d["id"] == demo_id), None)

        item = find()
        if item is None:
            return self._json({"ok": False, "error": "no-such-demo",
                               "say": "That is no longer in the list. It may have stopped by itself."}, 404)
        if verb == "start" and item["kind"] != "unit":
            return self._json({"ok": False, "error": "cannot-start",
                               "say": "Nadi cannot start %s. It does not know how it was started." % item["name"]}, 409)
        if not DEV.demo_lock.acquire(blocking=False):
            return self._json({"ok": False, "error": "busy",
                               "say": "Another stop or start is still under way. Try again in a moment."}, 429)
        try:
            name = item["name"]
            want = "stopped" if verb == "stop" else "running"
            if item["state"] != want:               # stopping what is stopped, or starting what runs, is done already
                time.sleep(4.0 if DEV.demos_mode == "slow" else 0.9)
                if DEV.demos_mode == "fail":
                    say = ("%s is still running after the wait. Nothing else was changed." % name if verb == "stop"
                           else "systemd would not start %s. It stays stopped." % name)
                    return self._json({"ok": False, "error": "failed", "say": say}, 502)
                now = round(time.time(), 1)
                with DEV.cond:
                    gone = verb == "stop" and item["kind"] != "unit"
                    DEV.demo_changes[demo_id] = {"state": "gone" if gone else want, "ts": now}
                    DEV.agent_events.append({
                        "ts": now, "level": "info", "kind": "action",
                        "title": "%s was %s" % (name, "stopped" if verb == "stop" else "started again"),
                        "detail": "Asha asked for it, from a phone.", "link": None})
                    DEV.version += 1
                    DEV.cond.notify_all()
            say = "%s is stopped." % name if verb == "stop" else "%s is running again." % name
            return self._json({"ok": True, "demo": find(), "say": say})
        finally:
            DEV.demo_lock.release()

    def _not_allowed_method(self):
        return self._send(405, b"Method Not Allowed\n", "text/plain; charset=utf-8", {"Allow": "GET, HEAD"})

    def _press(self, fields: tuple[str, ...]):
        """The checks every button shares. (body, None) when it may go on, else (None, the answer sent)."""
        if DEV.agent_mode == "off":                 # no [actions] table at all
            return None, self._not_allowed_method()
        body = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 1024)) or b"{}") if length <= 1024 else None
        except (ValueError, OSError):
            body = None
        if (not isinstance(body, dict) or self.headers.get("X-Nadi-Action") != "1"
                or any(not isinstance(body.get(f), str) for f in fields)):
            return None, self._json({"ok": False, "error": "bad-request", "say": "Nadi could not read that request."}, 400)
        if not DEV.can_act:
            return None, self._json({"ok": False, "error": "not-allowed", "say": "This device may not press that."}, 403)
        return body, None

    def _journal(self, title: str, detail: str, kind: str = "action", level: str = "info") -> float:
        now = round(time.time(), 1)
        with DEV.cond:
            DEV.agent_events.append({"ts": now, "level": level, "kind": kind, "title": title, "detail": detail,
                                     "link": None})
            DEV.version += 1
            DEV.cond.notify_all()
        return now

    def _act_watch(self):
        """POST /api/act/watch: put a found service into the settings, or take it out. /dev/watch?mode= sets how it goes."""
        body, sent = self._press(("service", "do"))
        if sent:
            return sent
        key, verb = body["service"], body["do"]
        if verb not in ("add", "remove"):
            return self._json({"ok": False, "error": "bad-request", "say": "Nadi could not read that request."}, 400)
        if not _watch_on(DEV.scenario):
            return self._json({"ok": False, "error": "not-enabled", "say": "This Nadi can't add services from the page. "
                               "It is switched on in the settings file."}, 503)
        with DEV.demo_lock:
            svc = next((s for s in snapshot()["services"] if s["key"] == key), None)
            stem = key.removeprefix("auto.")
            existing = verb == "add" and stem in DEV.watched
            if not existing and (svc is None or svc["watch"] != verb):
                return self._json({"ok": False, "error": "no-such-service",
                                   "say": "Nadi does not list that service any more."}, 404)
            time.sleep(4.0 if DEV.watch_mode == "slow" else 0.9)
            if DEV.watch_mode == "fail":
                return self._json({"ok": False, "error": "bad-settings",
                                   "say": "The settings file has a mistake in it, so Nadi did not touch it. "
                                          "Nadi's log on the server says what."}, 409)
            label = next(s["label"] for s in _found_all(time.time(), DEV.scenario) if s["key"] == "auto." + stem)
            if verb == "add" and not existing:
                DEV.watched[stem] = time.time()
                self._journal("%s is watched now" % label, "Asha asked Nadi to watch it. It is in the settings file.")
            elif verb == "remove":
                DEV.watched.pop(stem, None)
                self._journal("%s is not watched any more" % label, "Asha took it back out of the settings file.")
        now_key = stem if verb == "add" else "auto." + stem
        return self._json({"ok": True, "existing": existing,
                           "service": next((s for s in snapshot()["services"] if s["key"] == now_key), None),
                           "say": ("Nadi watches %s now." if verb == "add" else "Nadi does not watch %s any more.") % label})

    def _act_job(self):
        """POST /api/act/job: Run now. /dev/jobs?mode= sets how it goes."""
        body, sent = self._press(("job", "do"))
        if sent:
            return sent
        if body["do"] != "run":
            return self._json({"ok": False, "error": "bad-request", "say": "Nadi could not read that request."}, 400)
        scenario = DEV.scenario
        if not _jobs_on(scenario):
            return self._json({"ok": False, "error": "not-enabled", "say": "No job here can be started from the page."}, 503)
        key = body["job"]

        def find():
            return next((j for j in snapshot()["jobs"] if j["key"] == key), None)
        job = find()
        if job is None or key not in JOB_RUN:
            return self._json({"ok": False, "error": "no-such-job", "say": "No job of that name can be started here."}, 404)
        if job["running"]:
            return self._json({"ok": True, "job": job, "say": "%s is already running, since %s ago."
                               % (job["label"], _dur(time.time() - (job["running_since"] or time.time())))})
        if not DEV.demo_lock.acquire(blocking=False):
            return self._json({"ok": False, "error": "busy", "say": "Another press is still under way. Try again in a moment."}, 429)
        try:
            time.sleep(4.0 if DEV.jobs_mode == "slow" else 1.0)
            if DEV.jobs_mode == "fail":
                if job["scope"] == "system":
                    return self._json({"ok": False, "error": "no-permission",
                                       "say": "The server does not let Nadi start %s yet. Run ./deploy.sh root-setup "
                                              "to allow it." % job["label"]}, 502)
                return self._json({"ok": False, "error": "failed", "say": "systemd would not start %s." % job["label"]}, 502)
            now = time.time()
            with DEV.cond:
                DEV.job_runs[key] = {"start": now, "end": now + JOB_RUN_S, "ok": True, "who": "Asha"}
            self._journal("%s was started" % job["label"], "Asha started it from Nadi.")
            return self._json({"ok": True, "job": find(), "say": "%s is running. Its row shows how it went." % job["label"]})
        finally:
            DEV.demo_lock.release()

    def _act_machine(self):
        """POST /api/act/machine: Install updates, Restart the server. /dev/machine?mode= sets how it goes."""
        body, sent = self._press(("do",))
        if sent:
            return sent
        verb = body["do"]
        if verb not in ("upgrade", "restart"):
            return self._json({"ok": False, "error": "bad-request", "say": "Nadi could not read that request."}, 400)
        scenario = DEV.scenario
        if not _machine_on(scenario):
            return self._json({"ok": False, "error": "not-enabled", "say": "This Nadi has no server buttons."}, 503)
        card = _machine(time.time(), scenario)
        if verb == "upgrade" and card["upgrade"]["running"]:
            return self._json({"ok": True, "machine": card, "say": "Updates are being installed already."})
        part = card[verb]
        if not part["offered"]:
            return self._json({"ok": False, "error": "not-offered", "why_not": part["why_not"],
                               "say": part["say"] or "That is not offered now."}, 409)
        if not DEV.demo_lock.acquire(blocking=False):
            return self._json({"ok": False, "error": "busy", "say": "Another press is still under way. Try again in a moment."}, 429)
        try:
            time.sleep(4.0 if DEV.machine_mode == "slow" else 1.0)
            if DEV.machine_mode == "fail":
                return self._json({"ok": False, "error": "no-permission",
                                   "say": "The server does not let Nadi do that yet. Run ./deploy.sh root-setup to allow it."}, 502)
            now = time.time()
            if verb == "upgrade":
                pending = (snapshot(now)["updates"].get("pending") or 0)
                with DEV.cond:
                    DEV.upgrade = {"start": now, "end": now + UPGRADE_S, "packages": pending}
                self._journal("Installing updates", "Asha asked Nadi to install them.")
                return self._json({"ok": True, "machine": _machine(now, scenario),
                                   "say": "Updates are being installed. This card says when they are done."})
            self._journal("Restarted from Nadi", "Asha asked for it.")
            with DEV.cond:
                DEV.restart = {"asked": now, "back": now + 1.5 + REBOOT_S}
            return self._json({"ok": True, "machine": _machine(now, scenario),
                               "say": "The server is restarting. It takes about two minutes, and this page comes back by itself."})
        finally:
            DEV.demo_lock.release()

    def _act_container(self):
        """POST /api/act/container: restart one container. /dev/containers?mode= sets how it goes."""
        body, sent = self._press(("container", "do"))
        if sent:
            return sent
        if body["do"] != "restart":
            return self._json({"ok": False, "error": "bad-request", "say": "Nadi could not read that request."}, 400)
        scenario = DEV.scenario
        if not _container_restart_on(scenario):
            return self._json({"ok": False, "error": "not-enabled", "say": "Containers cannot be restarted from this Nadi."}, 503)
        name = body["container"]

        def find():
            return next((c for c in _containers(time.time(), scenario)["items"] if c["name"] == name), None)
        item = find()
        if item is None:
            return self._json({"ok": False, "error": "no-such-container", "say": "No container of that name is listed now."}, 404)
        if "restart" not in item["can"]:
            return self._json({"ok": False, "error": "not-offered", "say": "%s cannot be restarted now." % name}, 409)
        if not DEV.demo_lock.acquire(blocking=False):
            return self._json({"ok": False, "error": "busy", "say": "Another press is still under way. Try again in a moment."}, 429)
        try:
            time.sleep(4.0 if DEV.containers_mode == "slow" else 1.2)
            if DEV.containers_mode == "fail":
                return self._json({"ok": False, "error": "failed", "say": "Docker could not restart %s." % name}, 502)
            with DEV.cond:
                DEV.container_changes[name] = round(time.time(), 1)
            self._journal("%s was restarted" % name, "Asha asked Nadi to restart it.")
            return self._json({"ok": True, "container": find(), "say": "%s was restarted." % name})
        finally:
            DEV.demo_lock.release()

    def _logs(self, q: dict):
        """GET /api/logs, with the checks in the order API.md gives."""
        def one(name):
            values = q.get(name) or []
            return values[-1] if values else None
        bad = {"ok": False, "error": "bad-request", "say": "Nadi could not read that request."}
        if self.headers.get("X-Nadi-Action") != "1":
            return self._json(bad, 400)
        scenario = DEV.scenario
        if not _logs_on(scenario):
            return self._json({"ok": False, "error": "not-enabled", "say": "This Nadi shows no logs."}, 503)
        if not DEV.can_act or DEV.logs_mode == "forbidden":
            return self._json({"ok": False, "error": "not-allowed", "say": "Only the people in allow may read logs."}, 403)
        kind, key, after, until = one("kind"), one("key"), one("after"), one("until")
        if kind not in ("service", "job", "upgrade") or (kind == "upgrade") != (key is None):
            return self._json(bad, 400)
        if after is not None and not CURSOR_RE.fullmatch(after):
            return self._json(bad, 400)
        if until is not None:
            try:
                until = float(until)
                if not math.isfinite(until):
                    raise ValueError
            except ValueError:
                return self._json(bad, 400)
            if after is not None:
                return self._json(bad, 400)
        now = time.time()
        status, body = logs_answer(kind, key, after, until, snapshot(now), now)
        if status != 200:
            return self._json(body, status)
        who = self.client_address[0]
        if now - DEV.log_asks.get(who, 0) < 1.0:
            return self._send(429, json.dumps({"ok": False, "error": "too-many",
                                               "say": "Asked too often. Try again in a second."}).encode(),
                              "application/json; charset=utf-8", {"Cache-Control": "no-store", "Retry-After": "1"})
        DEV.log_asks[who] = now
        if DEV.logs_mode == "slow":
            time.sleep(2.0)
        return self._json(body)

    do_PUT = do_DELETE = do_PATCH = do_POST

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        path = url.path

        if path == "/dev/scenario":
            name = (q.get("name") or [""])[0]
            if name not in SCENARIOS:
                return self._json({"ok": False, "error": f"unknown scenario, use one of {list(SCENARIOS)}"}, 400)
            DEV.set(scenario=name)
            return self._json({"ok": True, "scenario": DEV.scenario})
        if path == "/dev/stream":
            mode = (q.get("mode") or [""])[0]
            if mode not in STREAM_MODES:
                return self._json({"ok": False, "error": f"unknown mode, use one of {list(STREAM_MODES)}"}, 400)
            DEV.set(stream_mode=mode)
            return self._json({"ok": True, "stream_mode": DEV.stream_mode})
        if path == "/dev/me":
            DEV.can_act = (q.get("can_act") or ["1"])[0] not in ("0", "false", "no")
            return self._json({"ok": True, "can_act": DEV.can_act})
        if path == "/dev/agent":
            mode = (q.get("mode") or [""])[0]
            if mode not in AGENT_MODES:
                return self._json({"ok": False, "error": f"unknown mode, use one of {list(AGENT_MODES)}"}, 400)
            DEV.agent_mode = mode
            DEV.set()
            return self._json({"ok": True, "agent_mode": DEV.agent_mode})
        if path == "/dev/demos":
            mode = (q.get("mode") or [""])[0]
            if mode not in DEMO_MODES:
                return self._json({"ok": False, "error": f"unknown mode, use one of {list(DEMO_MODES)}"}, 400)
            DEV.demos_mode = mode
            DEV.set()
            return self._json({"ok": True, "demos_mode": DEV.demos_mode})
        if path == "/dev/reset":
            DEV.threads, DEV.agent_events = {}, []
            DEV.demos_mode, DEV.demo_changes, DEV.service_changes = "ok", {}, {}
            DEV.logs_mode = DEV.jobs_mode = DEV.watch_mode = DEV.machine_mode = DEV.containers_mode = DEV.containers_file = "ok"
            DEV.discover_mode = DEV.open_mode = DEV.rewind_mode = "on"
            DEV.restart_why, DEV.window_state = None, "as"
            DEV.forget_presses()
            DEV.set()
            return self._json({"ok": True})
        switches = {"/dev/logs": ("logs_mode", LOG_MODES), "/dev/jobs": ("jobs_mode", JOB_MODES),
                    "/dev/machine": ("machine_mode", MACHINE_MODES),
                    "/dev/containers": ("containers_mode", CONTAINER_MODES),
                    "/dev/discover": ("discover_mode", ON_OFF), "/dev/watch": ("watch_mode", WATCH_MODES),
                    "/dev/open": ("open_mode", ON_OFF),
                    "/dev/rewind": ("rewind_mode", REWIND_MODES)}
        if path in switches:
            attr, modes = switches[path]
            mode = (q.get("mode") or [getattr(DEV, attr)])[0]
            if mode not in modes:
                return self._json({"ok": False, "error": f"unknown mode, use one of {list(modes)}"}, 400)
            setattr(DEV, attr, mode)
            if path == "/dev/rewind" and mode == "young":
                DEV.rewind_young = time.time() - 50 * 60
            extra = {}
            if path == "/dev/containers" and q.get("file"):
                file = q["file"][0]
                if file not in CONTAINER_FILES:
                    return self._json({"ok": False, "error": f"unknown file, use one of {list(CONTAINER_FILES)}"}, 400)
                DEV.containers_file = file
                extra["file"] = file
            if path == "/dev/machine" and q.get("why_not"):
                why = q["why_not"][0]
                if why not in RESTART_WHY + ("as",):
                    return self._json({"ok": False, "error": f"unknown why_not, use one of {list(RESTART_WHY) + ['as']}"}, 400)
                DEV.restart_why = None if why == "as" else why
                extra["why_not"] = why
            DEV.set()
            return self._json(dict({"ok": True, attr: mode}, **extra))
        if path == "/dev/window":
            state = (q.get("state") or [""])[0]
            if state not in WINDOW_STATES + ("as",):
                return self._json({"ok": False, "error": f"unknown state, use one of {list(WINDOW_STATES) + ['as']}"}, 400)
            DEV.window_state = state
            DEV.set()
            return self._json({"ok": True, "window_state": DEV.window_state})
        if path == "/dev/forecast":
            mode = (q.get("mode") or [""])[0]
            if mode not in FORECAST_MODES:
                return self._json({"ok": False, "error": f"unknown mode, use one of {list(FORECAST_MODES)}"}, 400)
            DEV.forecast_mode = mode
            DEV.set()
            return self._json({"ok": True, "forecast_mode": DEV.forecast_mode})
        if path == "/dev/state":
            return self._json({"ok": True, "scenario": DEV.scenario, "stream_mode": DEV.stream_mode,
                               "can_act": DEV.can_act, "agent_mode": DEV.agent_mode,
                               "forecast_mode": DEV.forecast_mode,
                               "demos_mode": DEV.demos_mode, "demo_modes": DEMO_MODES,
                               "logs_mode": DEV.logs_mode, "jobs_mode": DEV.jobs_mode,
                               "machine_mode": DEV.machine_mode, "restart_why": DEV.restart_why,
                               "containers_mode": DEV.containers_mode, "containers_file": DEV.containers_file,
                               "discover_mode": DEV.discover_mode, "watch_mode": DEV.watch_mode, "open_mode": DEV.open_mode,
                               "rewind_mode": DEV.rewind_mode, "window_state": DEV.window_state,
                               "scenarios": SCENARIOS, "stream_modes": STREAM_MODES, "agent_modes": AGENT_MODES})
        if path == "/sw.js":
            script = _worker_script()
            if script is None:
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            return self._send(200, script, "text/javascript; charset=utf-8",
                              {"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

        if path.startswith("/api/"):
            if DEV.stream_mode == "down":
                return self._json({"error": "mock is playing dead"}, 503)
            if _rebooting() and not PROXY:
                return self._json({"error": "the made-up server is restarting"}, 503)
            if PROXY:
                return self._proxy(self.path)
            if path == "/api/now":
                return self._json(snapshot())
            if path == "/api/health":
                return self._json({"ok": True, "ts": round(time.time(), 1), "version": VERSION})
            if path == "/api/me":
                on = DEV.agent_mode != "off"
                return self._json({"can_act": on and DEV.can_act,
                                   "may_read_logs": on and DEV.can_act and _logs_on(DEV.scenario),
                                   "name": "Asha" if on else None,
                                   "device": "phone" if on else None,
                                   "why": None if on and DEV.can_act else "not-allowed" if on else "not-enabled"})
            if path == "/api/brief":
                snap = snapshot()
                if (q.get("format") or ["text"])[-1] == "json":
                    v = snap["verdict"]
                    return self._json({"level": v["level"], "headline": v["headline"], "text": _brief(snap),
                                       "issues": [{"key": i["key"], "level": i["level"], "title": i["title"]}
                                                  for i in v["issues"]], "ts": snap["ts"]})
                return self._send(200, (_brief(snap) + "\n").encode(), "text/plain; charset=utf-8",
                                  {"Cache-Control": "no-store"})
            if path == "/api/history":
                rng = (q.get("range") or ["1h"])[-1]
                if rng not in RANGES:
                    return self._json({"error": "range must be one of live, 1h, 24h, 7d, 30d"}, 400)
                return self._json(history(rng))
            if path == "/api/stream":
                return self._stream()
            if path == "/api/logs":
                return self._logs(q)
            if path in ("/api/rewind", "/api/moment"):
                if not _rewind_on(DEV.scenario):
                    return self._json({"error": "not-enabled"}, 404)
                if DEV.rewind_mode == "broken":
                    return self._json({"error": "unavailable"}, 503)
                now = time.time()
                if path == "/api/rewind":
                    rng = (q.get("range") or ["24h"])[-1]
                    if rng not in ("1h", "24h", "7d"):
                        return self._json({"error": "range must be one of 1h, 24h, 7d"}, 400)
                    return self._json(rewind_strip(rng, now, DEV.scenario))
                try:
                    ts = float((q.get("ts") or [""])[-1])
                    if not math.isfinite(ts):
                        raise ValueError
                except ValueError:
                    return self._json({"error": "ts must be a time in Unix seconds"}, 400)
                status, body = moment(ts, now, DEV.scenario)
                return self._json(body, status)
            return self._json({"error": "not found"}, 404)

        return self._static(path)

    def _static(self, path: str):
        rel = path.lstrip("/") or "index.html"
        full = os.path.normpath(os.path.join(WEB_ROOT, rel))
        if not (full == WEB_ROOT or full.startswith(WEB_ROOT + os.sep)):
            return self._send(403, b"forbidden", "text/plain; charset=utf-8")
        if os.path.isdir(full):
            full = os.path.join(full, "index.html")
        if not os.path.isfile(full):
            return self._send(404, b"not found", "text/plain; charset=utf-8")
        with open(full, "rb") as f:
            body = f.read()
        ctype = MIME.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
        self._send(200, body, ctype, {"Cache-Control": "no-cache"})

    def _proxy(self, path_qs: str):
        """Pass one GET through to the running Nadi. Read-only by construction: only GET is sent."""
        is_stream = path_qs.startswith("/api/stream")
        req = urllib.request.Request(PROXY + path_qs, method="GET",
                                     headers={"Accept": "text/event-stream" if is_stream else "application/json"})
        try:
            up = urllib.request.urlopen(req, timeout=40 if is_stream else 10)
        except urllib.error.HTTPError as err:
            return self._json({"error": f"upstream answered {err.code}"}, err.code)
        except (urllib.error.URLError, OSError) as err:
            return self._json({"error": f"upstream unreachable: {err}"}, 502)
        with up:
            ctype = up.headers.get("Content-Type", "application/json; charset=utf-8")
            if not is_stream:
                return self._send(up.status, up.read(), ctype, {"Cache-Control": "no-store"})
            self.send_response(200)
            for k, v in SECURITY_HEADERS.items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            if self.command == "HEAD":
                return
            try:
                while DEV.stream_mode != "down":
                    line = up.readline()            # event streams are line based
                    if not line:
                        return
                    self.wfile.write(line)
                    if line in (b"\n", b"\r\n"):
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

    def _stream(self):
        self.send_response(200)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        if self.command == "HEAD":
            return

        def emit(event: str, obj) -> None:
            data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            self.wfile.write(f"event: {event}\ndata: {data}\n\n".encode())
            self.wfile.flush()

        try:
            sent_first = False
            n = 0
            last_ping = time.time()
            seen = DEV.version
            next_at = time.time()
            while True:
                mode = DEV.stream_mode
                if mode == "down" or _rebooting():
                    return                                  # cut the stream
                if mode == "hold":
                    if time.time() - last_ping > 15:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = time.time()
                else:
                    now = time.time()
                    if not sent_first or DEV.version != seen:
                        emit("snapshot", snapshot(now))
                        sent_first, seen, n = True, DEV.version, 0
                        next_at = now + 2
                    elif now >= next_at:
                        n += 1
                        emit("tick", tick(now))
                        if n % 5 == 0:
                            emit("snapshot", snapshot(now))
                        next_at += 2
                        if next_at < now:
                            next_at = now + 2
                with DEV.cond:
                    DEV.cond.wait(timeout=0.25)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128        # several browser pages load at once when the screenshot harness runs


def main() -> None:
    ap = argparse.ArgumentParser(description="Nadi dev mock server")
    ap.add_argument("--port", type=int, default=10810)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--scenario", default="calm", choices=SCENARIOS)
    ap.add_argument("--proxy", default=None, metavar="URL",
                    help="serve web/ from here but pass /api/* through to this running Nadi (real readings)")
    args = ap.parse_args()
    DEV.scenario = args.scenario
    global PROXY
    PROXY = args.proxy.rstrip("/") if args.proxy else None
    srv = Server((args.host, args.port), Handler)
    print(f"Nadi mock: http://{args.host}:{args.port}/  (scenario: {args.scenario})")
    if PROXY:
        print(f"  proxy:   /api/* comes from {PROXY} (real readings, read-only)")
    print(f"  switch:  http://{args.host}:{args.port}/dev/scenario?name=<{'|'.join(SCENARIOS)}>")
    print(f"  stream:  http://{args.host}:{args.port}/dev/stream?mode=<{'|'.join(STREAM_MODES)}>")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
