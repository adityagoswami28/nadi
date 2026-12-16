"""Small helpers shared by every module: safe file reads, logging, wording."""

import os
import sys
import threading
import time

class ConfigError(Exception):
    """A setting that must stop Nadi from starting (with a clear message)."""


_log_lock = threading.Lock()
_logged_once = set()


def log(msg):
    """One line to stderr (systemd puts it in the journal)."""
    with _log_lock:
        try:
            sys.stderr.write("nadi: %s\n" % msg)
            sys.stderr.flush()
        except Exception:
            pass


def log_once(key, msg):
    """Log a problem the first time it is seen, then stay quiet about it."""
    with _log_lock:
        if key in _logged_once:
            return
        _logged_once.add(key)
    log(msg)


def safe(name, fn, default=None):
    """Run one collector. A failure is logged once and gives `default`."""
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - a broken sensor must never stop Nadi
        log_once("collector:" + name, "collector %s failed (%s: %s); skipping it" % (
            name, type(exc).__name__, exc))
        return default


class Root:
    """A filesystem root prefix, so /proc and /sys reads can point at a fixture tree."""

    def __init__(self, root="/"):
        self.root = os.path.abspath(root or "/")

    def p(self, path):
        if self.root == "/":
            return path
        return os.path.join(self.root, path.lstrip("/"))

    # sysfs-style small files: one read is always the whole file
    def small(self, path):
        return read_small(self.p(path))

    def text(self, path):
        data = read_small(self.p(path))
        if data is None:
            return None
        return data.decode("utf-8", "replace").strip()

    def int(self, path):
        data = read_small(self.p(path))
        if data is None:
            return None
        try:
            return int(data.strip())
        except ValueError:
            return None

    # procfs-style files that can be longer than one read
    def all(self, path):
        return read_all(self.p(path))

    def all_text(self, path):
        data = read_all(self.p(path))
        if data is None:
            return None
        return data.decode("utf-8", "replace")

    def exists(self, path):
        return os.path.exists(self.p(path))

    def listdir(self, path):
        try:
            return sorted(os.listdir(self.p(path)))
        except OSError:
            return []


def read_small(path, limit=4096):
    """Read a small file with one open/read/close. None if it can't be read.

    Some sysfs files exist but fail on read (the battery's power_now gives
    "No such device" while full on AC); that is a normal None here.
    """
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        return os.read(fd, limit)
    except OSError:
        return None
    finally:
        os.close(fd)


def read_all(path, limit=4 * 1024 * 1024):
    """Read a whole (procfs) file, however many reads it takes. None on failure."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        chunks = []
        total = 0
        while total < limit:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def parse_cpu_list(text):
    """'0-3,8,10-11' -> [0, 1, 2, 3, 8, 10, 11]. Bad input gives []."""
    out = []
    if not text:
        return out
    for part in text.strip().split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                out.extend(range(int(a), int(b) + 1))
            else:
                out.append(int(part))
        except ValueError:
            return []
    return out


def rnd(value, digits=1):
    if value is None:
        return None
    return round(value, digits)


def pct(part, whole, digits=1):
    if part is None or not whole:
        return None
    return round(100.0 * part / whole, digits)


# ---- wording helpers (text a person reads on a phone) ----

def human_bytes(n):
    if n is None:
        return "?"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0 or unit == "TB":
            if unit in ("B", "KB", "MB") or abs(n) >= 100:
                return "%.0f %s" % (n, unit)
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return "?"


def human_dur(seconds):
    """A rough, friendly length of time: 'a few seconds', '3 minutes', '2 hours'."""
    if seconds is None:
        return "a while"
    s = max(0, int(seconds))
    if s < 45:
        return "a few seconds"
    if s < 90:
        return "a minute"
    if s < 3600:
        return "%d minutes" % round(s / 60.0)
    if s < 5400:
        return "an hour"
    if s < 86400 * 1.5:
        h = round(s / 3600.0)
        return "%d hours" % h
    return "%d days" % round(s / 86400.0)


def now():
    return time.time()
