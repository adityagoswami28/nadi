"""The logs of a service or a job (API.md "Logs"), for the people in `[actions] allow` only.

`GET /api/logs` is the one read that needs an identity, because logs can hold secrets (a token
in a crash, an address with a key in it). server.py checks the header and who is asking, the
same way as for a button; this file does the rest:

- `parse_query`: the request's few values, each checked against a strict pattern. Only two of
  them can reach a command line: a cursor that matches journald's own format exactly, and a
  number of seconds that Nadi writes out again itself.
- `source`: which unit, and whether it is a user or a system unit. Both come from Nadi's own
  lists, never from the request: a service from the live snapshot's `services` (found ones
  included, so it is the same list the page shows), a job from the settings, and "Install
  updates" is one fixed root unit. A probe and a container have no logs.
- `Reader.read`: runs `journalctl` with a fixed argument list (no shell), at most 2 at once and
  at most one request a second for each person, with a 5 second timeout, and turns its JSON
  lines into short plain text.

Nothing here keeps a log line after the answer has gone out, and nothing writes one to Nadi's
own log, its history, the journal or an alert.
"""

import grp
import json
import os
import re
import selectors
import subprocess
import threading
import time
import unicodedata
from urllib.parse import parse_qs

from . import slow

KINDS = ("service", "job", "upgrade")
UPGRADE_UNIT = "nadi-upgrade.service"   # the root unit of "Install updates" (API.md "The server card")
TIMEOUT_S = 5.0                 # one request, all of its journalctl runs together
AT_ONCE = 2                     # journalctl runs at the same time, for everyone together
EVERY_S = 1.0                   # one request a second for each person
TEXT_MAX = 500                  # characters of a line that are shown
KEY_MAX = 128
UNTIL_MAX = 10 ** 10            # Unix seconds; about the year 2286
STDERR_MAX = 4096               # characters of journalctl's error output kept
OUT_MAX = 2 * 1024 * 1024       # bytes read from journalctl's output; more stops it (80 lines are far less)
ERR_MAX = 64 * 1024             # bytes read from its error output; more stops it too
PEOPLE_MAX = 64                 # people remembered for the limit of one a second

# journald's cursor, exactly: s= 32 hex digits, i=, b= 32 hex digits, m=, t=, x=, each of the
# others 1 to 16 hex digits, in that order, nothing else. This is checked before a cursor
# reaches journalctl's command line, and also before Nadi hands one out.
CURSOR_RE = re.compile(r"s=[0-9a-f]{32};i=[0-9a-f]{1,16};b=[0-9a-f]{32};m=[0-9a-f]{1,16};"
                       r"t=[0-9a-f]{1,16};x=[0-9a-f]{1,16}", re.ASCII)
UNTIL_RE = re.compile(r"[0-9]{1,11}(?:\.[0-9]{1,6})?", re.ASCII)
# What systemd allows in a unit's name (an escape like \x2d included), never starting with "-",
# and none of journalctl's pattern characters (* ? [), so `-u` matches this one unit only.
UNIT_RE = re.compile(r"(?!-)[A-Za-z0-9@_.:\\-]{1,256}", re.ASCII)

# Terminal escape sequences: CSI (colours, cursor moves), OSC (titles, links), and the short
# two-character ones. Whatever is left that is a control character goes too.
_ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x9b[0-?]*[ -/]*[@-~]"                 # CSI
                      r"|(?:\x1b[\]PX^_]|[\x90\x98\x9d\x9e\x9f])[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"  # OSC, DCS and the like
                      r"|\x1b[ -/]*[0-~]")                                               # the short ones
# Characters that turn the direction of text around: shown, they can make a line read as
# something else than it is.
_BIDI = dict.fromkeys(map(ord, "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))
_HINT_SYSTEM = re.compile(r"not seeing messages from (?:other users and )?the system")

SAY = {
    "empty": "It has written nothing that is still kept.",
    "empty-until": "Nothing was kept from before that moment.",
    "no-access": "Nadi's account may not read the system's logs. Add it to the adm group, then restart Nadi.",
    "slow": "The log took longer than 5 seconds to read. These are the lines that came.",
    "slow-none": "The log took longer than 5 seconds to read, and no line came in time.",
    "big": "The log was too long to read at once. These are the lines that came.",
    "too-long": "(A line longer than 4 KB. journalctl on the server shows it in full.)",
}
REFUSE = {
    "bad-request": "Nadi could not read that request.",
    "not-allowed": "This device may not read the logs.",
    "no-such-log": "Nadi has no log for that.",
    "not-enabled": "This Nadi shows no logs. They are switched on in the settings file.",
    "too-often": "That was asked too often. Try again in a second.",
    "busy": "Nadi is reading other logs right now. Try again in a second.",
    "failed": "Nadi could not run journalctl. Nadi's log on the server says why.",
}


def refusal(status, error, say=None):
    """(status, body) of a refusal, as API.md "Logs" writes them."""
    return status, {"ok": False, "error": error, "say": say or REFUSE[error]}


# ---------------------------------------------------------------- the settings and the snapshot

def lines_wanted(actions):
    """`[actions.logs] lines`, or None when `[actions.logs]` is not set (logs are off)."""
    table = (actions or {}).get("logs") if isinstance(actions, dict) else None
    if not isinstance(table, dict):
        return None
    lines = table.get("lines")
    return lines if isinstance(lines, int) and not isinstance(lines, bool) and lines > 0 else None


def enabled(actions):
    return lines_wanted(actions) is not None


def me(answer, actions):
    """The body of `GET /api/me`: who.identify's answer with `may_read_logs` beside `can_act`."""
    out = {"can_act": answer.get("can_act"),
           "may_read_logs": answer.get("can_act") is True and enabled(actions)}
    out.update((k, v) for k, v in answer.items() if k not in out)
    return out


def mark(snap, watch):
    """`logs` on every service and job, and `actions.logs` (API.md "Snapshot"). The lists are
    copied, never changed where they lie: they belong to the app's latest readings."""
    on = enabled((watch or {}).get("actions") if isinstance(watch, dict) else None)
    if isinstance(snap.get("services"), list):
        snap["services"] = [dict(s, logs=on and s.get("scope") in ("user", "system")) if isinstance(s, dict) else s
                            for s in snap["services"]]
    if isinstance(snap.get("jobs"), list):
        snap["jobs"] = [dict(j, logs=on) if isinstance(j, dict) else j for j in snap["jobs"]]
    if isinstance(snap.get("actions"), dict):
        snap["actions"] = dict(snap["actions"], logs=on)
    return snap


# ---------------------------------------------------------------- the request

def parse_query(query):
    """The query of `GET /api/logs` -> {"kind", "key", "after", "until"}, or None for a `400`.

    Each name may come once. `key` is only ever compared with Nadi's own keys. `after` must be
    a cursor in journald's format, `until` a plain number of seconds; never both.
    """
    try:
        values = parse_qs(query or "", keep_blank_values=True, max_num_fields=8)
    except ValueError:
        return None
    one = {}
    for name in ("kind", "key", "after", "until"):
        got = values.get(name)
        if got is not None and len(got) != 1:
            return None
        one[name] = got[0] if got else None
    kind, key, after, until = one["kind"], one["key"], one["after"], one["until"]
    if kind not in KINDS:
        return None
    if kind == "upgrade":
        if key is not None:
            return None
    elif key is None or not 0 < len(key) <= KEY_MAX:
        return None
    if after is not None and CURSOR_RE.fullmatch(after) is None:
        return None
    if until is not None:
        if after is not None or UNTIL_RE.fullmatch(until) is None:
            return None
        until = float(until)
        if until > UNTIL_MAX:
            return None
    return {"kind": kind, "key": key, "after": after, "until": until}


def unit_ok(unit):
    return isinstance(unit, str) and UNIT_RE.fullmatch(unit) is not None


def _by_key(items, key):
    return next((x for x in items or () if isinstance(x, dict) and x.get("key") == key), None)


def source(ask, snapshot, watch):
    """(unit, scope) for a request, or None (a `404`). From Nadi's own lists only."""
    kind, key = ask["kind"], ask["key"]
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    watch = watch if isinstance(watch, dict) else {}
    unit = scope = None
    if kind == "service":
        # The live list: the services of the settings and the ones Nadi found by itself.
        entry = _by_key(snapshot.get("services"), key)
        if entry is not None:
            scope = entry.get("scope")
            unit = entry.get("unit")
            if not unit:
                # An entry without its unit is one from the settings (they all carry one): look there.
                spec = _by_key(watch.get("services"), key)
                unit = spec.get("unit") if spec and spec.get("scope") == scope else None
    elif kind == "job":
        spec = _by_key(watch.get("jobs"), key)
        if spec is not None and isinstance(spec.get("unit"), str):
            unit, scope = spec["unit"] + ".service", spec.get("scope")
    elif kind == "upgrade":
        machine = (watch.get("actions") or {}).get("machine") or {}
        upgrade = (snapshot.get("machine") or {}).get("upgrade") if isinstance(snapshot.get("machine"), dict) else None
        helper_missing = isinstance(upgrade, dict) and upgrade.get("why_not") == "no-helper"
        if machine.get("upgrade") is True and not helper_missing:
            unit, scope = UPGRADE_UNIT, "system"
    if scope not in ("user", "system") or not unit_ok(unit):
        return None                                    # a probe, a container, or nothing of that name
    return unit, scope


# ---------------------------------------------------------------- journalctl

def run_journal(argv, timeout):
    """Run journalctl. (exit code or None, stdout bytes, stderr text, cut short), or None when it
    cannot be run at all. `cut short` is False, "slow" (it took longer than `timeout`) or "big"
    (it wrote more than OUT_MAX, or ERR_MAX on its error output). A run cut short is killed and
    reaped, and what it wrote by then, up to those limits, is kept. Nothing more is ever read
    into memory."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=slow._env(), close_fds=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    out, err = bytearray(), bytearray()
    room = {proc.stdout.fileno(): (out, OUT_MAX), proc.stderr.fileno(): (err, ERR_MAX)}
    late = False
    deadline = time.monotonic() + max(0.1, timeout)
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            sel.register(proc.stderr, selectors.EVENT_READ)
            while sel.get_map() and not late:
                left = deadline - time.monotonic()
                if left <= 0:
                    late = "slow"
                    break
                for key, _mask in sel.select(left):
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    buf, cap = room[key.fd]
                    space = cap - len(buf)
                    buf += chunk[:space]
                    if len(chunk) > space:
                        late = "big"                   # more than it may write: stop reading, and stop it
                        break
        if not late:
            try:
                proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                late = "slow"
    except (OSError, ValueError):
        late = late or "slow"
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        for pipe in (proc.stdout, proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass
    return proc.returncode, bytes(out), bytes(err[:STDERR_MAX]).decode("utf-8", "replace"), late


def can_read_system():
    """May this account read the system's journal? root, or a member of `adm` or `systemd-journal`."""
    try:
        if os.geteuid() == 0:
            return True
        mine = set(os.getgroups()) | {os.getegid()}
    except OSError:
        return False
    for name in ("adm", "systemd-journal"):
        try:
            if grp.getgrnam(name).gr_gid in mine:
                return True
        except KeyError:
            continue
    return False


def clean(text):
    """A log line made safe to show: terminal escapes and control characters out (a tab or a
    line break becomes a space), characters that turn text around out, anything that is not
    valid UTF-8 replaced, and at most 500 characters."""
    text = text.encode("utf-8", "surrogatepass").decode("utf-8", "replace")     # lone surrogates from JSON escapes
    text = _ESCAPES.sub("", text).translate(_BIDI)
    out = []
    for ch in text:
        if ch in "\t\n\r\v\f":
            out.append(" ")
        elif unicodedata.category(ch) == "Cc":
            continue
        else:
            out.append(ch)
    return "".join(out).strip()[:TEXT_MAX]


def _message(value):
    """journalctl's MESSAGE: text; a list of byte values (not valid UTF-8, or not printable); a
    list of those when the field was written more than once (the first counts); or null when
    it is longer than 4 KB (journalctl leaves it out without --all, which Nadi never asks for)."""
    if isinstance(value, list) and value and not all(isinstance(b, int) for b in value):
        value = value[0]
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, list):
        if all(isinstance(b, int) and not isinstance(b, bool) and 0 <= b <= 255 for b in value):
            return clean(bytes(value).decode("utf-8", "replace"))
        return ""
    if value is None:
        return SAY["too-long"]
    return ""


def _priority(value):
    if isinstance(value, str) and len(value) == 1 and value in "01234567":
        return int(value)
    return None


def _ts(value):
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        return round(int(value) / 1e6, 3)
    return None


def parse(out):
    """journalctl's `-o json` output -> [{"ts", "priority", "text", "cursor"}], oldest first.
    A line that is not a JSON object with a time (a run cut short ends in half a line) is left out."""
    entries = []
    for raw in out.split(b"\n"):
        if not raw.strip():
            continue
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, RecursionError):
            continue
        if not isinstance(data, dict):
            continue
        ts = _ts(data.get("__REALTIME_TIMESTAMP"))
        if ts is None:
            continue
        cursor = data.get("__CURSOR")
        entries.append({"ts": ts, "priority": _priority(data.get("PRIORITY")),
                        "text": _message(data.get("MESSAGE")),
                        "cursor": cursor if isinstance(cursor, str) and CURSOR_RE.fullmatch(cursor) else None})
    return entries


def _no_access(err, scope, entries, first, readable):
    """Did journalctl say it could not read the journal this unit writes to? It says so on its
    error output and still ends well, with no lines: that must never look like "nothing written".
    When it says nothing, an empty first read of a system unit is checked against the account's
    groups too (a follow-up that found nothing new is just that)."""
    if "No journal files were opened due to insufficient permissions" in err:
        return True
    if scope != "system":
        return False
    return bool(_HINT_SYSTEM.search(err)) or (first and not entries and not readable())


class Reader:
    """Runs journalctl for `GET /api/logs`: at most AT_ONCE at once, one request a second for each
    person. One Reader serves every address Nadi listens on."""

    def __init__(self, run=None, clock=None, readable=None):
        self._runner = run                 # None: run_journal, looked up when used (the tests stand in for it)
        self._clock = clock or time.monotonic
        self._readable_fn = readable
        self._slots = threading.BoundedSemaphore(AT_ONCE)
        self._lock = threading.Lock()
        self._last = {}            # person -> when their last request was let through (monotonic)

    def read(self, person, src, ask, lines):
        """(status, body) for a request that passed every other check. `person` names the
        caller for the limit of one a second; `src` is (unit, scope) from `source`."""
        now = self._clock()
        with self._lock:
            last = self._last.get(person)
            if last is not None and 0 <= now - last < EVERY_S:
                return refusal(429, "too-many", REFUSE["too-often"])
            if not self._slots.acquire(blocking=False):
                return refusal(429, "too-many", REFUSE["busy"])
            self._last.pop(person, None)
            while len(self._last) >= PEOPLE_MAX:
                self._last.pop(next(iter(self._last)))
            self._last[person] = now
        try:
            return self._read(src, ask, lines)
        finally:
            self._slots.release()

    def _run(self, argv, timeout):
        return (self._runner or run_journal)(argv, timeout)

    def _readable(self):
        return (self._readable_fn or can_read_system)()

    def _read(self, src, ask, lines):
        unit, scope = src
        after, until = ask["after"], ask["until"]
        base = ["journalctl"] + (["--user"] if scope == "user" else []) + [
            "-u", unit, "-o", "json", "--output-fields=MESSAGE,PRIORITY", "--no-pager"]
        deadline = self._clock() + TIMEOUT_S
        if until is not None:
            argv = base + ["-n", str(lines), "--until", "@%.3f" % until]
        elif after is not None:
            # With a cursor journalctl gives the oldest lines after it. One more than fit says
            # that more came than fit: then the newest are asked for instead (`skipped`).
            argv = base + ["-n", str(lines + 1), "--after-cursor", after]
        else:
            argv = base + ["-n", str(lines)]
        res = self._run(argv, TIMEOUT_S)
        if res is None:
            return refusal(502, "failed")
        code, out, err, late = res
        entries = parse(out)
        skipped = False
        if after is not None and not late and len(entries) > lines:
            left = deadline - self._clock()
            if left > 0.1:
                res = self._run(base + ["-n", str(lines)], left)
                if res is None:
                    return refusal(502, "failed")
                code, out, err, late = res
                entries, skipped = parse(out), True
            else:
                entries = entries[:lines]              # no time left: the oldest new ones, and the rest next time
        entries = entries[-lines:]

        body = {"kind": ask["kind"], "key": ask["key"], "unit": unit, "scope": scope, "lines": [],
                "cursor": after, "follow": until is None, "skipped": skipped, "state": "ok", "say": None}
        if _no_access(err, scope, entries, after is None, self._readable):
            body.update(state="no-access", say=SAY["no-access"], skipped=False)
            return 200, body
        if not late and code != 0 and not entries:
            return refusal(502, "failed")              # journalctl ran and refused (its words stay on the server)
        body["lines"] = [{"ts": e["ts"], "priority": e["priority"], "text": e["text"]} for e in entries]
        body["cursor"] = next((e["cursor"] for e in reversed(entries) if e["cursor"]), after)
        if late == "big":
            body.update(state="slow", say=SAY["big"])
        elif late:
            body.update(state="slow", say=SAY["slow"] if entries else SAY["slow-none"])
        elif not entries and after is None:
            body.update(state="empty", say=SAY["empty-until"] if until is not None else SAY["empty"])
        return 200, body
