"""Readings that need another program (systemctl, tailscale, iw, ping, du, apt-check).

These run in the background worker on slow cadences, never in the 2-second
sampler. Every command has a timeout, gets a fixed argument list (no shell),
and nothing in an argument list ever comes from an HTTP request.

The parsers are plain functions of text so they can be tested without the tools.
"""

import calendar
import http.client
import ipaddress
import json
import math
import os
import re
import subprocess
from urllib.parse import urlsplit

_ENV = None


def _env():
    """A small, fixed environment for child programs."""
    global _ENV
    if _ENV is None:
        env = {
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "LC_ALL": "C",
            "LANG": "C",
            "HOME": os.environ.get("HOME", "/"),
        }
        # systemctl --user needs to find the user's systemd. Inside the user
        # service this is already set; over a plain ssh it may not be.
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if not runtime:
            guess = "/run/user/%d" % os.getuid()
            if os.path.isdir(guess):
                runtime = guess
        if runtime:
            env["XDG_RUNTIME_DIR"] = runtime
        if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            env["DBUS_SESSION_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
        _ENV = env
    return _ENV


def run(argv, timeout):
    """Run a program. Returns (exit_code, stdout, stderr) or None if it can't run or is too slow."""
    try:
        done = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, env=_env(), close_fds=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return (done.returncode,
            done.stdout.decode("utf-8", "replace"),
            done.stderr.decode("utf-8", "replace"))


# ---------------------------------------------------------------- systemd

# Restart and NRestarts ride along in the same call: they say whether systemd brings a service
# back by itself, which is what "what happens next" needs to know about one that is down.
# InvocationID is the id of the unit's latest run: demos.stopped_by tells by it whether a service
# that is down is still the run someone stopped. It stays inside Nadi.
_SHOW_PROPS = ("Id,LoadState,ActiveState,SubState,Result,ExecMainStatus,ExecMainStartTimestamp,"
               "ExecMainExitTimestamp,ActiveEnterTimestamp,StateChangeTimestamp,MemoryCurrent,"
               "NextElapseUSecRealtime,LastTriggerUSec,Restart,NRestarts,InvocationID")


def parse_show(text):
    """`systemctl show` output for several units -> {unit id: {property: value}}."""
    units = {}
    for block in re.split(r"\n\s*\n", text or ""):
        props = {}
        for line in block.split("\n"):
            key, sep, value = line.partition("=")
            if sep:
                props[key.strip()] = value.strip()
        if props.get("Id"):
            units[props["Id"]] = props
    return units


def unix_ts(value):
    """'@1797148904' (from --timestamp=unix) -> 1797148904.0. Empty or odd -> None."""
    if not value or not value.startswith("@"):
        return None
    try:
        ts = float(value[1:])
    except ValueError:
        return None
    return ts if 0 < ts and math.isfinite(ts) else None


def systemctl_show(units, user):
    """One `systemctl show` call for a batch of units. {} if it fails."""
    if not units:
        return {}
    argv = ["systemctl"] + (["--user"] if user else []) + [
        "show", "--timestamp=unix", "--no-pager", "-p", _SHOW_PROPS, "--"] + list(units)
    res = run(argv, 10)
    if res is None or (res[0] != 0 and not res[1]):
        return None
    return parse_show(res[1])


def auto_restart(props):
    """Does systemd start this service again by itself after it went down? -> True, False or None.

    True for `Restart=always` and `on-failure`, which cover every unclean ending. False for `no`.
    The settings in between (`on-success`, `on-abnormal`, `on-abort`, `on-watchdog`) bring it back
    after some endings and not after others, so for them the honest answer is None, as it is for
    a unit that is not there and for an answer without the property."""
    if not props or props.get("LoadState") == "not-found":
        return None
    restart = props.get("Restart")
    if restart in ("always", "on-failure"):
        return True
    if restart == "no":
        return False
    return None


def restart_count(props):
    """How often systemd has started the service again since it was last started by hand
    (`NRestarts`). None when the unit is not there or the number is missing or odd."""
    if not props or props.get("LoadState") == "not-found":
        return None
    text = props.get("NRestarts") or ""
    # isdigit alone would let through digits of other scripts, which int() also reads.
    if not (text.isascii() and text.isdigit()) or len(text) > 9:
        return None
    return int(text)


def service_from_props(spec, props):
    """One entry of the API's `services` list from a unit's properties. `stopped_by` and `can`
    are filled in by the caller, which knows what was stopped through Nadi and what it may do;
    `found`, `first_seen` and `new` by discover.py for a found one, `open` by links.py."""
    state = props.get("ActiveState") if props else None
    if props and props.get("LoadState") == "not-found":
        state = "missing"
    ok = None if state is None else state in ("active", "reloading")
    since = None
    mem = None
    if props:
        since = unix_ts(props.get("ActiveEnterTimestamp")) if ok else None
        if since is None:
            since = unix_ts(props.get("StateChangeTimestamp"))
        try:
            mem = int(props.get("MemoryCurrent", ""))
        except ValueError:
            mem = None
        if mem is not None and mem >= 2 ** 63:
            mem = None
    return {"key": spec["key"], "label": spec["label"], "what": spec.get("what", ""),
            "scope": spec["scope"], "unit": spec.get("unit"), "state": state, "ok": ok, "since": since, "mem": mem,
            "auto_restart": auto_restart(props), "restarts": restart_count(props),
            "stopped_by": None, "can": [], "found": False, "first_seen": None, "new": False, "open": None}


def job_from_props(spec, timer, service, known=None):
    """One entry of the API's `jobs` list.

    `known` is (last_ts, last_ok) remembered from before: systemd forgets a
    job's result at a reboot and while the job is running again.
    """
    timer = timer or {}
    service = service or {}
    state = service.get("ActiveState")
    running = state in ("activating", "active", "deactivating")
    exit_ts = unix_ts(service.get("ExecMainExitTimestamp"))
    trigger_ts = unix_ts(timer.get("LastTriggerUSec"))
    if state == "failed":
        last_ts = exit_ts or unix_ts(service.get("StateChangeTimestamp"))
        last_ok = False
    elif exit_ts is not None and not running:
        last_ts, last_ok = exit_ts, service.get("Result") == "success"
    elif known and known[0] is not None and (running or trigger_ts is None or trigger_ts <= known[0]):
        last_ts, last_ok = known
    else:
        # It ran at some point we did not see the end of (before a restart), or never.
        last_ts = None if running else trigger_ts
        last_ok = None
    return {"key": spec["key"], "label": spec["label"], "what": spec.get("what", ""),
            "scope": spec["scope"], "last_ts": last_ts, "last_ok": last_ok,
            "next_ts": unix_ts(timer.get("NextElapseUSecRealtime")), "running": running}


def parse_failed(text):
    """`systemctl --failed --no-legend --plain` -> unit names."""
    out = []
    for line in (text or "").split("\n"):
        parts = line.replace("\u25cf", " ").split()
        if parts and "." in parts[0]:
            out.append(parts[0])
    return out


def failed_units_by_scope():
    """{"system": [names], "user": [names]} of failed units. None if systemctl didn't answer at
    all; a manager that did not answer gives an empty list."""
    out = {"system": [], "user": []}
    answered = False
    for user in (False, True):
        argv = ["systemctl"] + (["--user"] if user else []) + [
            "--failed", "--no-legend", "--plain", "--no-pager"]
        res = run(argv, 10)
        if res is None or res[0] != 0:
            continue
        answered = True
        names = out["user" if user else "system"]
        for name in parse_failed(res[1]):
            if name not in names:
                names.append(name)
    return out if answered else None


def failed_units():
    """Names of failed units, system and user. None if systemctl didn't answer at all."""
    return merge_failed(failed_units_by_scope())


def merge_failed(by_scope):
    """The names of failed_units_by_scope(), system first, each once. None stays None."""
    if by_scope is None:
        return None
    names = []
    for name in by_scope["system"] + by_scope["user"]:
        if name not in names:
            names.append(name)
    return names


# ---------------------------------------------------------------- HTTP probe


def probe(url, expect, timeout=3):
    """GET a local health URL. True when it answers 200 with the expected JSON values."""
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        return False
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    try:
        conn.request("GET", parts.path or "/", headers={"Accept": "application/json", "Connection": "close"})
        resp = conn.getresponse()
        body = resp.read(65536)
        if resp.status != 200:
            return False
        if not expect:
            return True
        data = json.loads(body.decode("utf-8", "replace"))
        return isinstance(data, dict) and all(data.get(k) == v for k, v in expect.items())
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


# ---------------------------------------------------------------- Wi-Fi and ping


def band_of(freq_mhz):
    if freq_mhz is None:
        return None
    if freq_mhz < 3000:
        return "2.4 GHz"
    if freq_mhz < 5925:
        return "5 GHz"
    return "6 GHz"


_NUMBER = r"(\d+(?:\.\d+)?)"      # a plain number; anything odder is not read at all


def parse_iw_link(text):
    """`iw dev <iface> link` -> ssid, band, freq_mhz, signal_dbm, rx_mbps, tx_mbps."""
    out = {"ssid": None, "band": None, "freq_mhz": None, "signal_dbm": None, "rx_mbps": None, "tx_mbps": None}
    if not text or "Not connected" in text:
        return out
    m = re.search(r"^\s*SSID:\s*(.*)$", text, re.M)
    if m:
        out["ssid"] = m.group(1).strip() or None
    m = re.search(r"^\s*freq:\s*" + _NUMBER, text, re.M)
    if m:
        out["freq_mhz"] = int(float(m.group(1)))
        out["band"] = band_of(out["freq_mhz"])
    m = re.search(r"^\s*signal:\s*(-?\d+)", text, re.M)
    if m:
        out["signal_dbm"] = int(m.group(1))
    m = re.search(r"^\s*rx bitrate:\s*" + _NUMBER + r"\s*MBit/s", text, re.M)
    if m:
        out["rx_mbps"] = float(m.group(1))
    m = re.search(r"^\s*tx bitrate:\s*" + _NUMBER + r"\s*MBit/s", text, re.M)
    if m:
        out["tx_mbps"] = float(m.group(1))
    return out


_IFACE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,15}$")


def iw_link(iface):
    if not iface or not _IFACE_RE.match(iface):
        return None
    res = run(["iw", "dev", iface, "link"], 5)
    if res is None or res[0] != 0:
        return None
    return parse_iw_link(res[1])


def parse_ping(text):
    """ping's output -> milliseconds of the reply, or None when nothing came back."""
    m = re.search(r"time[=<]\s*" + _NUMBER + r"\s*ms", text or "")
    return round(float(m.group(1)), 1) if m else None


def ping(address):
    """One ping, two seconds at most. Milliseconds, or None for no answer."""
    try:
        ipaddress.ip_address(address)
    except ValueError:
        return None
    res = run(["ping", "-n", "-c", "1", "-W", "2", address], 5)
    if res is None or res[0] != 0:
        return None
    return parse_ping(res[1])


# ---------------------------------------------------------------- Tailscale

_OS_NAMES = {"ios": "iOS", "macos": "macOS", "linux": "Linux", "windows": "Windows",
             "android": "Android", "tvos": "tvOS"}


def iso_ts(text):
    """'2026-12-14T00:54:53.1Z' -> Unix seconds. The zero time and junk give None."""
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?$", text or "")
    if not m:
        return None
    year = int(m.group(1))
    if year < 1971:
        return None
    ts = calendar.timegm((year, int(m.group(2)), int(m.group(3)),
                          int(m.group(4)), int(m.group(5)), int(m.group(6))))
    zone = m.group(7)
    if zone and zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        ts -= sign * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
    return float(ts)


def peer_name(peer):
    """A name a person recognises. Phones call themselves 'localhost', so use their DNS label."""
    host = (peer.get("HostName") or "").strip()
    label = (peer.get("DNSName") or "").split(".")[0].lower()
    if host and host.lower() != "localhost":
        return host
    if label.startswith("iphone"):
        return "iPhone"
    if label.startswith("ipad"):
        return "iPad"
    if label:
        return label.replace("-", " ")
    return host or "Unknown device"


def parse_tailscale(data):
    """`tailscale status --json` (already decoded) -> the API's `net.tailscale` section."""
    me = data.get("Self") or {}
    ips = me.get("TailscaleIPs") or data.get("TailscaleIPs") or []
    ip = next((a for a in ips if ":" not in a), None)
    peers = []
    seen = {}
    for peer in (data.get("Peer") or {}).values():
        if not isinstance(peer, dict):
            continue
        name = peer_name(peer)
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:
            name = "%s %d" % (name, seen[name])
        os_name = peer.get("OS") or ""
        os_name = _OS_NAMES.get(os_name.lower(), os_name) or None
        if os_name == "iOS" and name.startswith("iPad"):
            os_name = "iPadOS"
        online = bool(peer.get("Online"))
        peers.append({
            "name": name, "os": os_name, "online": online,
            "direct": bool(peer.get("CurAddr")),
            "last_seen": None if online else iso_ts(peer.get("LastSeen")),
        })
    peers.sort(key=lambda p: (not p["online"], p["name"].lower()))
    return {
        "state": data.get("BackendState"),
        "ip": ip,
        "name": (me.get("DNSName") or "").rstrip(".") or None,
        "peers": peers[:40],
    }


def tailscale_status():
    """None if the tool is missing or too slow. If it ran but could not reach
    tailscaled (the service is stopped), that is a clear "Stopped"."""
    res = run(["tailscale", "status", "--json"], 8)
    if res is None:
        return None
    try:
        data = json.loads(res[1])
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"state": "Stopped", "ip": None, "name": None, "peers": []}
    try:
        return parse_tailscale(data)
    except Exception:  # noqa: BLE001 - an answer in a shape we don't know (a new version?)
        return None    # counts as "no answer": after three in a row the state shows as unknown, not stale


# ---------------------------------------------------------------- folders and updates


def parse_du(text, base, top=10):
    """`du -d1 -B1 <base>` -> the biggest folders as [{"path": "~/name", "bytes": n}]."""
    base = base.rstrip("/") or "/"
    items = []
    for line in (text or "").split("\n"):
        size, sep, path = line.partition("\t")
        if not sep:
            continue
        path = path.rstrip("/")
        if path == base or not path.startswith(base + "/"):
            continue
        try:
            items.append({"path": "~/" + path[len(base) + 1:], "bytes": int(size)})
        except ValueError:
            continue
    items.sort(key=lambda item: -item["bytes"])
    return items[:top]


def folder_sizes(base, top=10, timeout=180):
    """Biggest folders under `base`, gently (lowest CPU and disk priority). None if it fails."""
    argv = ["nice", "-n", "19"]
    if os.path.exists("/usr/bin/ionice"):
        argv += ["ionice", "-c3"]
    argv += ["du", "-x", "-d1", "-B1", "--", base]
    res = run(argv, timeout)
    if res is None:
        return None
    items = parse_du(res[1], base, top)   # du exits 1 on unreadable folders but still reports
    return items or None


def parse_apt_check(text):
    """apt-check prints 'pending;security' (on stderr). -> (pending, security) or None."""
    m = re.search(r"(\d+);(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


APT_CHECK = "/usr/lib/update-notifier/apt-check"


def apt_check():
    if not os.path.exists(APT_CHECK):
        return None
    res = run(["nice", "-n", "19", APT_CHECK], 120)
    if res is None:
        return None
    return parse_apt_check(res[2]) or parse_apt_check(res[1])
