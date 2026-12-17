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
    GET /dev/reset                  forget the made-up threads; bring the demos back as they were, mode ok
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

VERSION = "1.1.0-mock"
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

    def set(self, *, scenario: str | None = None, stream_mode: str | None = None) -> None:
        with self.cond:
            if scenario is not None and scenario != self.scenario:
                self.scenario = scenario
                self.since = time.time()
                self.threads, self.agent_events = {}, []
                self.demo_changes = {}
                self.service_changes = {}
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
    used = int(DISK_TOTAL * dp / 100)
    free = int(DISK_TOTAL * 0.9643) - used     # the file system keeps a little back, so used + free < total
    return {"mount": "/", "label": "Main disk", "total": DISK_TOTAL, "used": used, "free": max(free, 0), "pct": dp}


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
        add("job.offsite-copy", "watch", "Off-site copy failed", f"Its last run, {_dur(now - failed)} ago, did not finish well",
            failed, "Off-site copy did not finish well on its last run.")
        add("update.reboot", "watch", "A restart is needed to finish updates",
            "Some updates only take effect after a restart", now - 30000, "A restart is needed to finish updates.")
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


def _events(scenario: str, now: float, since: float) -> list[dict]:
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
    ev = [e for e in ev if e["ts"] <= now]
    ev.sort(key=lambda e: -e["ts"])
    return ev[:40]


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
        return {"key": key, "label": label, "what": what, "scope": scope, "state": state, "ok": ok,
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
             "state": "active" if d["state"] == "running" else "failed", "ok": d["state"] == "running",
             "since": d["since"], "mem": d["mem"], "auto_restart": True, "restarts": 0,
             "stopped_by": None if d["state"] == "running" else "Asha", "can": []}
            for d in demos["items"] if d["kind"] == "unit"]


def _doors(trouble: bool) -> list[dict]:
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
        "doors": _doors(trouble),
        "shares": _shares(scenario),
        "jobs": _jobs(now, trouble),
        "updates": {"pending": 14, "security": 3, "reboot_required": True, "last_run_ts": _last_clock(now, 6, 49)}
        if trouble else {"pending": 0, "security": 0, "reboot_required": False, "last_run_ts": _last_clock(now, 6, 49)},
        "procs": _procs(now, scenario),
        "events": sorted(DEV.agent_events + _events(scenario, now, since), key=lambda e: -e["ts"])[:40],
        "forecast": _forecast_dev(_forecast(now, scenario)),
        "uptime": _uptime(now, scenario),
        "thresholds": dict(THRESHOLDS),
        "actions": {"agent": DEV.agent_mode != "off"},
    })
    snap["actions"]["demos"] = _demos_on(scenario)
    snap["actions"]["services"] = DEV.agent_mode != "off" and scenario not in ("sparse", "bare")
    snap["demos"] = _demos(now, scenario)
    snap["services"] += _watched_demos(snap["demos"])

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
        if path == "/api/act/demo" and not PROXY:
            return self._act_demo()
        if path == "/api/act/service" and not PROXY:
            return self._act_service()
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
        if svc is None or key not in SERVICE_BUTTONS:
            return self._json({"ok": False, "error": "no-such-service", "say": "Nadi does not watch a service of that name."}, 404)
        if verb not in SERVICE_BUTTONS[key]:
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
            DEV.set()
            return self._json({"ok": True})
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
            if PROXY:
                return self._proxy(self.path)
            if path == "/api/now":
                return self._json(snapshot())
            if path == "/api/health":
                return self._json({"ok": True, "ts": round(time.time(), 1), "version": VERSION})
            if path == "/api/me":
                on = DEV.agent_mode != "off"
                return self._json({"can_act": on and DEV.can_act, "name": "Asha" if on else None,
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
                if mode == "down":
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
