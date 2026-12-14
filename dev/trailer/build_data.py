#!/usr/bin/env python3
"""Builds demo-data.json for the two films (trailer and demo): a made-up home server.

The numbers (history curves, sizes) come from the dev mock server's simulator at a fixed moment.
Every name, address and label is set to a generic one here, and the result is checked before it
is written: only the demo's own two addresses may appear, no e-mail address, no home folder but
the demo's.

If you record on a machine whose real names must never slip into a film, list them in a file of
your own (one word or fragment per line, lines starting with # are skipped, case does not matter)
and point NADI_PRIVATE_WORDS at it. The build then also refuses any of those. Keep that file out
of this repository.

    python3 dev/trailer/build_data.py
    NADI_PRIVATE_WORDS=~/private-words.txt python3 dev/trailer/build_data.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

# A fixed "now" for the recording: Wednesday 18 November 2026, 21:40 UTC. The browser runs in UTC too.
os.environ["TZ"] = "UTC"
time.tzset()
NOW = 1795038000.0
assert time.strftime("%Y-%m-%d %H:%M", time.gmtime(NOW)) == "2026-11-18 21:40", time.gmtime(NOW)
time.time = lambda: NOW                                  # the simulator reads the clock in a few places

sys.path.insert(0, os.path.join(HERE, ".."))
import mock_server as m                                  # noqa: E402

TEMP_SHIFT = -13.5                                       # the demo machine idles cooler: about 44 °C
BOOT = m.BOOT_TS
LAN_IP = "192.168.1.20"
TS_IP = "100.64.0.10"


def last_clock(hour, minute=0):
    return m._last_clock(NOW, hour, minute)


def next_clock(hour, minute=0):
    return m._next_clock(NOW, hour, minute)


def base_snapshot() -> dict:
    snap = m.snapshot(NOW)
    snap["version"] = "1.0.0"
    snap["host"] = {
        "name": "homelab", "model": "15-inch laptop, lid closed", "os": "Ubuntu Server 26.04 LTS",
        "kernel": "7.0.0-generic", "cpu_model": "Intel Core i7, 12 threads",
        "boot_ts": float(BOOT), "uptime_s": int(NOW - BOOT), "tz": "UTC",
    }
    snap["folders"] = {
        "ts": round(NOW - 2460, 1), "base": "/home/user",
        "items": [
            {"path": "~/media", "bytes": 31460000000},
            {"path": "~/photos", "bytes": 14890000000},
            {"path": "~/backups", "bytes": 6764573491},
            {"path": "~/projects", "bytes": 5583457484},
            {"path": "~/.cache", "bytes": 3221225472},
            {"path": "~/notes", "bytes": 1288490188},
            {"path": "~/.local", "bytes": 912680550},
        ],
    }
    snap["nvme"] = {"model": "NVMe SSD, 512 GB", "temp_c": 33.2, "warn_c": 78.9, "crit_c": 83.9}
    snap["net"] = {
        "iface": "wlan0", "ip": LAN_IP,
        "rx_total": 11747427317, "tx_total": 6001249695,
        "wifi": {"ssid": "Home Wi-Fi", "band": "5 GHz", "freq_mhz": 5785, "signal_dbm": -54, "quality_pct": 80,
                 "rx_mbps": 960.7, "tx_mbps": 720.6},
        "ping": {"gateway_ms": 2.9, "internet_ms": 14.6, "internet_ok": True},
        "tailscale": {
            "state": "Running", "ip": TS_IP, "name": "homelab.example.ts.net",
            "peers": [
                {"name": "laptop", "os": "macOS", "online": True, "direct": True, "last_seen": None},
                {"name": "phone", "os": "iOS", "online": True, "direct": False, "last_seen": None},
                {"name": "tablet", "os": "iOS", "online": False, "direct": False, "last_seen": round(NOW - 86400 * 6.4, 1)},
            ],
        },
    }

    def svc(key, label, what, scope, since, mem, state="active"):
        return {"key": key, "label": label, "what": what, "scope": scope, "state": state, "ok": True,
                "since": float(since), "mem": mem}

    snap["services"] = [
        svc("media", "Media server", "Films and series for the living room", "user", BOOT + 41, 1508401152),
        svc("photos", "Photo library", "Every phone's photos, kept safe here", "user", BOOT + 44, 593494016),
        svc("notes", "Notes sync", "Keeps notes the same on every device", "user", NOW - 3 * 3600 - 2160, 31352422),
        svc("home", "Home automation", "Lights, sensors and schedules", "probe", BOOT + 95, 412316860, state="healthy"),
        svc("docker", "Docker", "Runs the apps, each in its own box", "system", BOOT + 12, 148897792),
        svc("tailscaled", "Tailscale", "The private network between your devices", "system", BOOT + 9, 61865984),
        svc("ufw", "Firewall", "Blocks everything except the ways in", "system", BOOT + 6, None),
        svc("updates", "Auto updates", "Installs security fixes by itself", "system", BOOT + 15, 16672358),
        svc("nadi", "Nadi", "This page: it takes the pulse every 2 seconds", "user", BOOT + 55, 20971520),
    ]
    snap["doors"] = [
        {"key": "ssh", "label": "SSH", "what": "Terminal login from a laptop or phone", "ok": True,
         "detail": "Listening on port 22"},
        {"key": "cockpit", "label": "Cockpit", "what": "Web console with a terminal", "ok": True,
         "detail": "Listening on port 9090"},
        {"key": "tailscale", "label": "Tailscale", "what": "Reach the server from anywhere", "ok": True,
         "detail": "Connected as " + TS_IP},
        {"key": "wifi", "label": "Home Wi-Fi", "what": "Reach it at home on " + LAN_IP, "ok": True,
         "detail": "On Home Wi-Fi, 5 GHz"},
    ]

    def job(key, label, what, hour, minute, took, scope="system"):
        return {"key": key, "label": label, "what": what, "scope": scope,
                "last_ts": last_clock(hour, minute) + took, "last_ok": True, "next_ts": next_clock(hour, minute)}

    snap["jobs"] = [
        job("backup", "Nightly backup", "Copies the apps' data to a second disk", 3, 0, 700),
        job("offsite", "Off-site copy", "Sends an encrypted backup to cloud storage", 3, 20, 780),
        job("offsite-check", "Backup check", "Checks the cloud copy every morning", 9, 0, 35),
        job("photo-index", "Photo index", "Sorts new photos by date and place", 3, 50, 340, scope="user"),
        job("apt-daily", "Security updates", "Ubuntu installs security fixes", 6, 49, 180),
    ]
    snap["updates"] = {"pending": 0, "security": 0, "reboot_required": False, "last_run_ts": last_clock(6, 49)}
    snap["procs"] = {
        "count": 253,
        "by_cpu": [
            {"pid": 1310, "name": "mediaserver", "user": "user", "cpu_pct": 2.1, "mem": 1508401152},
            {"pid": 1447, "name": "node", "user": "user", "cpu_pct": 1.2, "mem": 593494016},
            {"pid": 1584, "name": "python3", "user": "user", "cpu_pct": 0.5, "mem": 412316860},
            {"pid": 1721, "name": "postgres", "user": "999", "cpu_pct": 0.4, "mem": 301989888},
            {"pid": 1037, "name": "dockerd", "user": "root", "cpu_pct": 0.4, "mem": 148897792},
            {"pid": 900, "name": "tailscaled", "user": "root", "cpu_pct": 0.3, "mem": 61865984},
        ],
    }
    snap["procs"]["by_mem"] = sorted(snap["procs"]["by_cpu"], key=lambda p: -p["mem"])

    ev = []

    def add(ts, level, kind, title, detail):
        ev.append({"ts": round(ts, 1), "level": level, "kind": kind, "title": title, "detail": detail})

    add(BOOT - m.UPTIME_GAP_S, "info", "update", "Restarted for updates", "A new kernel needed a restart.")
    add(BOOT, "info", "boot", "Woke up", "The server started.")
    add(BOOT + 22, "good", "door", "All ways in are open", "SSH, Cockpit, Tailscale and home Wi-Fi answered.")
    add(BOOT + 55, "info", "nadi", "Nadi is watching", "Nadi started keeping an eye on the server.")
    for d in range(4):
        b = last_clock(3, 0) - d * 86400
        if b > BOOT:
            add(b + 700, "good", "job", "Nightly backup finished", "The apps' data was copied to the second disk.")
            add(b + 1980, "good", "job", "Off-site copy finished", "An encrypted copy went to cloud storage.")
    add(last_clock(6, 49), "info", "update", "Checked for updates", "Nothing new to install.")
    add(NOW - 3600 * 30.5, "watch", "temp", "CPU is warm", "81 °C for 4 minutes during a big job.")
    add(NOW - 3600 * 30.4, "good", "temp", "CPU has cooled down", "The temperature is back to normal.")
    add(NOW - 3600 * 9.3, "info", "power", "Power flickered", "Ran on battery for 40 seconds.")
    add(NOW - 3600 * 52, "watch", "net", "Internet was slow to answer", "Ping took 180 ms for a minute.")
    add(NOW - 3600 * 51.9, "good", "net", "Internet is back to normal", "Ping is 14 ms.")
    ev = [e for e in ev if e["ts"] <= NOW]
    ev.sort(key=lambda e: -e["ts"])
    snap["events"] = ev
    return snap


def cool(v):
    return None if v is None else round(v + TEMP_SHIFT, 1)


def histories() -> dict:
    out = {}
    for rng in m.RANGES:
        h = m.history(rng)
        h["series"]["temp_c"] = [cool(v) for v in h["series"]["temp_c"]]
        h["series"]["temp_c_max"] = [cool(v) for v in h["series"]["temp_c_max"]]
        h["series"]["fan_rpm"] = [None if v is None else 0 for v in h["series"]["fan_rpm"]]
        h["series"]["ssd_c"] = [None if v is None else round(31.8 + 0.1 * ((i * 7) % 9), 1) for i, v in enumerate(h["series"]["ssd_c"])]
        out[rng] = h
    return out


ADDRESSES = {LAN_IP, TS_IP}                              # the only addresses the films may show
HOME = "/home/user"
_IPV4 = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_HOME = re.compile(r"/(?:home|Users)/[\w.-]+")


def private_words() -> list[str]:
    """Extra words to refuse, from the file NADI_PRIVATE_WORDS names (none if it is not set)."""
    path = os.environ.get("NADI_PRIVATE_WORDS")
    if not path:
        return []
    with open(os.path.expanduser(path), encoding="utf-8") as f:
        return [line.strip().lower() for line in f if line.strip() and not line.lstrip().startswith("#")]


def check(text: str) -> int:
    """Stop if the demo data holds anything it should not. Returns how many private words were checked."""
    problems = []
    for hit in sorted(set(_IPV4.findall(text)) - ADDRESSES):
        problems.append("an address that is not one of the demo's: %s" % hit)
    for hit in sorted(set(_EMAIL.findall(text))):
        problems.append("an e-mail address: %s" % hit)
    for hit in sorted(set(_HOME.findall(text)) - {HOME}):
        problems.append("a home folder that is not the demo's: %s" % hit)
    low = text.lower()
    words = private_words()
    for word in words:
        if word in low:
            at = low.index(word)
            problems.append("the private word %r near: %r" % (word, low[max(0, at - 40): at + 40]))
    if problems:
        for line in problems:
            print("  found " + line)
        raise SystemExit("the demo data was not written")
    return len(words)


def main() -> None:
    m.DEV.scenario = "calm"
    m.DEV.since = NOW - 86400
    data = {"epoch_ms": int(NOW * 1000), "snapshot": base_snapshot(), "history": histories()}
    text = json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    words = check(text)
    path = os.path.join(HERE, "demo-data.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    print("wrote %s (%d kB); addresses, e-mail and home folders checked, %d private words checked"
          % (path, len(text) // 1024, words))


if __name__ == "__main__":
    main()
