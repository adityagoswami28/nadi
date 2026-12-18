"""The next quiet time for a restart (API.md "The next quiet time for a restart", `[restart_window]`).

When would a restart interrupt no scheduled job? Every 2 minutes Nadi reads every place where jobs
are planned, marks the time each planned run needs, and takes the first gap that is long enough in
the next 48 hours. It is advice. Nothing here changes what the restart button does.

Each planned run blocks from 5 minutes before its start (`LEAD_S`: the server needs a minute or two
to come back) until its start plus a guess of how long it takes. The guess is the longest of its
last 5 runs, half as much again and a minute more, and never under 2 minutes. A job that Nadi never
saw run gets 10 minutes. A run with a random delay blocks from the earliest to the latest start.
Something that runs now blocks until its guess ends, or for 10 more minutes when nobody knows.

Some timers have a random delay about as long as the time between two runs (Ubuntu's apt-daily: twice
a day, with 12 hours of delay). Only their next start can be planned, because systemd picks the delay
of each start after the one before. Were the doubt of the later ones to block as well, no time would
ever be free on such a server. So when the doubt covers half of the time between two starts or more,
only the next start counts. This can never make `now` wrong: every timer's next start is known and
blocks, so a window that is open ends before any of them. It can make `later` move, when systemd picks
a start inside it, and the next look shows that.

A job that runs every 30 minutes or more often, for at least 6 hours a day, is left out of the plan:
no restart could avoid it. It is still listed in `busy` while it runs.

`now` is a promise, so doubt never ends in it. What cannot be read makes its source `partial`, and what
may be running is `busy` with `until: None`. The rules for the doubtful cases:

- An error of `systemctl show` makes the source `partial`, also when it printed something. The one
  exception is a unit that Nadi only asks about, such as cron's, and that systemd says is not there.
- A time that cannot be read is replaced by the one in the job's own schedule. Without that the source
  is `partial`. A row that says "running" without a readable time is busy. One that began before the
  last start of the server, or more than 24 hours ago, is left over and does not count.
- Every limit below (files, jobs, profiles, rows, lengths) makes the source `partial` when it leaves
  something out.
- When /etc/localtime is there and cannot be read, the last known zone stays, and the sources whose
  times need it are `partial`: `cron`, `hermes`, `t3` and `updates`. No file at all means UTC, for
  systemd and cron too.
- A service that a timer started, that is no one-shot and that has run for more than 6 hours may be a
  long job or a program that stays. Nadi cannot tell, so the source is `partial` and names it. `ignore`
  settles it.

The sources:

- `system` and `user`: the systemd timers. One `systemctl show` for each service manager gives the
  timers and their services. The next start is systemd's own and has the random delay in it. Later
  starts of a calendar timer come from `systemd-analyze calendar`, which knows systemd's calendar
  words and the clock changes. Its answer is kept for hours and asked again when systemd names a
  next start that is not in it, when the server's time zone changes and when the clock jumps. How
  long a run took is measured on systemd's monotonic clock, so a clock change cannot bend it.
- `cron`: /etc/crontab, /etc/cron.d and the hourly, daily, weekly and monthly folders. A line or a
  script that does nothing on this server (a guard for anacron or systemd, an empty folder) is no
  job, when the guard covers the whole line. A line with a `CRON_TZ` counts in that zone and in the
  server's, because not every cron knows the word.

  Whether a cron job runs now is seen in the cgroup of the cron service. cron keeps a copy of itself
  for each job and waits there for its end, so a job counts for as long as it takes. Two kinds of
  program may stay for ever and must not keep the window shut, so they count only for their first 6
  hours: what a job left running when cron no longer waits for it, and what an @reboot line started.
  Nadi knows the second kind by its start: in the same 10 seconds as cron's own, while no other line
  was due. Was one due, nobody can tell, and it counts.

  Personal crontabs are the hard part. Only root may list them, and `crontab -l` needs a privilege
  that Nadi gave up. To say "could not read" on every Debian and Ubuntu server for ever would make
  the advice useless, so Nadi looks at what it may see: the dates of the folders. Every change of a
  crontab writes a new file in /var/spool/cron/crontabs and so changes that folder's date. While its
  date is still that of /var/spool/cron, in which the package made it, nobody ever saved a personal
  crontab: there is nothing to read and the source is `ok`. Once the dates differ there may be one,
  Nadi cannot know, and the source is `partial`. Who has looked as root can say so in the settings
  with `ignore = ["personal-crontabs"]`.
- `hermes`: `cron/jobs.json` for the plan, `cron/executions.db` for the runs.
- `t3`: `statev2.sqlite`: the scheduled tasks, and the agents at work now.
- `updates`: the restart Ubuntu does by itself (`Automatic-Reboot`), only while one is waiting, a
  shutdown someone planned, and Nadi's own updates service while it runs.

A folder that is not there is `absent`. What is there but cannot be read, or has another shape than
Nadi knows, is `unread` or `partial`, and then `complete` is false: the page never calls the time safe.

The databases belong to other programs. They are opened read-only, for a few short queries, and the
columns that hold a prompt, a message or a webhook are never named in a query. A job's name is only
kept when the settings say `names = true`.
"""

import datetime
import errno
import json
import math
import os
import re
import sqlite3
import stat
import time
import urllib.parse
import zoneinfo

from . import slow
from .demos import clean
from .util import log_once, read_all, safe

LOOK_S = 120                    # how often the app's task works it out
SOON_S = 10                     # and never sooner than this after the last time
AHEAD_S = 48 * 3600
LEAD_S = 300                    # a run blocks from this long before its start
GUESS_S = 600                   # how long a job takes when nobody knows
GUESS_MIN_S = 120
GUESS_MAX_S = 12 * 3600
KEEP_TOOK = 5                   # runs remembered for each timer
OFTEN_S = 1800                  # a job this often, or more often ...
OFTEN_SHARE = 0.25              # ... for this share of the 48 hours does not count
OVERDUE_S = 600                 # a planned start this far in the past was missed, not late
STALE_S = 24 * 3600             # a "running" row older than this never ended
DAEMON_S = 6 * 3600             # what runs longer than this may be a program that stays (see the sources above)
TOGETHER_S = 10                 # what an @reboot line starts begins this soon after cron itself
MAX_JOBS = 200                  # in each source
MAX_RUNS = 400                  # starts worked out for one job
MAX_BUSY = 5
MAX_ROWS = 1000                 # running rows read from a database, and programs under cron
MAX_PROFILES = 16               # of Hermes
MAX_FILE = 8 * 1024 * 1024
MAX_TEXT = 4 * 1024 * 1024      # a crontab, or a file of apt's settings
FIRST_RUNS = 8                  # starts asked of systemd-analyze at first; most timers are daily or rarer
ASK_S = 10
LABEL_MAX = 60
STATE_KEY = "window"            # the store's state table: {"v": 1, "took": {"system:x.service": {"end", "s"}}}
PERSONAL = "personal-crontabs"  # the word in `ignore` for crontabs only root can read

LABELS = (("system", "System timers"), ("user", "User timers"), ("cron", "Cron"), ("hermes", "Hermes"),
          ("t3", "T3 Code"), ("updates", "Automatic updates"))
UPGRADE_UNIT = "nadi-upgrade.service"
CRON_UNITS = ("cron.service", "crond.service", "cronie.service")

PROPS = ("Id,Unit,Type,LoadState,ActiveState,SubState,Description,TimersCalendar,TimersMonotonic,"
         "NextElapseUSecRealtime,NextElapseUSecMonotonic,AccuracyUSec,RandomizedDelayUSec,RandomizedOffsetUSec,"
         "WakeSystem,InactiveEnterTimestamp,InactiveExitTimestampMonotonic,InactiveEnterTimestampMonotonic,"
         "ExecMainStartTimestampMonotonic,ExecMainExitTimestampMonotonic,MainPID")
_RUNNING = ("activating", "active", "deactivating", "reloading", "refreshing")
_GONE_RE = re.compile(r"Unit (\S+) (?:could not be found|not found|not loaded)\.?\s*$")
_UNIT_RE = re.compile(r"[A-Za-z0-9:_.@\\][A-Za-z0-9:_.@\\\-]{0,254}")


class Unread(Exception):
    """A source that is there and cannot be read. Its text is the sentence for the page."""


class Look:
    """What one source said: its state, the planned runs and what runs now."""

    def __init__(self, key, label):
        self.key, self.label = key, label
        self.state, self.say = "ok", None
        self.jobs = self.frequent = 0
        self.blocks = []            # (begin, end, start of the run, label, source)
        self.busy = []              # (label, source, until or None)

    def partial(self, say):
        if self.state == "ok":
            self.state, self.say = "partial", say

    def plan(self, label, runs, guess, often=False):
        """Count one job. `runs` are (earliest start, latest start)."""
        if often:
            self.frequent += 1
            return
        self.jobs += 1
        self.blocks += [(a - LEAD_S, b + guess, a, label, self.key) for a, b in runs]

    def view(self):
        return {"key": self.key, "label": self.label, "state": self.state, "jobs": self.jobs,
                "frequent": self.frequent, "say": self.say}


# ---------------------------------------------------------------- the gap

def find(blocks, busy, now, minutes):
    """The first gap of at least `minutes`: (state, start, end, next). `blocks` as in Look."""
    need = minutes * 60
    edge = now + AHEAD_S
    reached = max([now] + [now + GUESS_S if until is None else until for _l, _s, until in busy])
    for begin, end, ts, label, source in sorted(blocks):
        if begin - reached >= need:
            break
        reached = max(reached, end)
    else:
        begin = None
    if reached >= edge:
        return "none", None, None, None
    state = "now" if reached <= now else "later"
    if begin is None or begin >= edge:
        return state, reached, None, None
    return state, reached, begin, {"label": label, "source": source, "ts": round(ts, 1)}


def first_before(blocks, now, start):
    """The first planned run that is still ahead and stands before a window that opens at `start`, or None."""
    ahead = [(ts, label, source) for begin, _end, ts, label, source in blocks if ts > now and begin < start]
    if not ahead:
        return None
    ts, label, source = min(ahead)
    return {"label": label, "source": source, "ts": round(ts, 1)}


def is_often(starts, cut=False):
    """Does a job with these sorted starts (of the next 48 hours) run so often that it does not count?
    `cut` means there were more starts than Nadi works out."""
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    short = sum(g for g in gaps if g <= OFTEN_S)
    return short >= AHEAD_S * OFTEN_SHARE or bool(cut and gaps and max(gaps) <= OFTEN_S)


def _hopeless(spread, starts):
    """Is the doubt about a start half of the time between two starts, or more?"""
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    return bool(gaps) and spread >= min(gaps) / 2


def guess_s(took):
    """A careful guess from the lengths of earlier runs."""
    took = [t for t in took if 0 <= t < 86400]
    if not took:
        return GUESS_S
    return min(GUESS_MAX_S, max(GUESS_MIN_S, max(took) * 1.5 + 60))


# ---------------------------------------------------------------- time zones and cron expressions

class _Zones:
    """The server's own zone, read again when /etc/localtime changes, and zones by name."""

    def __init__(self, root):
        self.root = root
        self.stamp = None
        self.local = datetime.timezone.utc
        self.sure = False           # `local` is what the server uses now
        self.named = {}

    def look(self):
        """Read the server's zone. True when it changed. When the file is there and cannot be read,
        the last known zone stays and `sure` is False."""
        path = self.root.p("/etc/localtime")
        try:
            try:
                st = os.stat(path)
                stamp = (st.st_mtime_ns, st.st_ino, st.st_size)
                if stamp == self.stamp:
                    return False
                with open(path, "rb") as fh:
                    zone = zoneinfo.ZoneInfo.from_file(fh, key="server")
            except FileNotFoundError:
                if os.path.lexists(path):           # a link to a zone that is not installed
                    raise
                stamp, zone = (), datetime.timezone.utc     # no file: every program takes UTC
        except Exception as exc:  # noqa: BLE001 - zoneinfo has no one error for a damaged file
            log_once("window-zone", "restart window: /etc/localtime could not be read (%s)" % type(exc).__name__)
            self.stamp, self.sure = None, False
            return False
        self.sure = True
        if stamp == self.stamp:
            return False
        self.stamp, self.local = stamp, zone
        return True

    def get(self, name):
        """A zone by name, or None when this server does not know it."""
        if name not in self.named:
            if len(self.named) > 32:
                self.named.clear()
            try:
                self.named[name] = zoneinfo.ZoneInfo(name)
            except (KeyError, ValueError, OSError, TypeError):      # ZoneInfoNotFoundError is a KeyError
                self.named[name] = None
        return self.named[name]


def instants(zone, wall):
    """When a wall clock time comes: [(earliest, latest)].

    Once on most days. Twice in the hour that the autumn change repeats: both count, because
    programs do not agree on which one they take. In the hour the spring change skips it never
    comes: some programs run such a job at the change, some an hour later, some not at all, so it
    counts as one run somewhere between."""
    one = wall.replace(tzinfo=zone, fold=0).timestamp()
    two = wall.replace(tzinfo=zone, fold=1).timestamp()
    if one == two:
        return [(one, one)]
    if one < two:
        return [(one, one), (two, two)]
    low, high = two, one                        # the change lies between
    before = datetime.datetime.fromtimestamp(low, zone).utcoffset()
    while high - low > 1:
        middle = (low + high) / 2
        if datetime.datetime.fromtimestamp(middle, zone).utcoffset() == before:
            low = middle
        else:
            high = middle
    return [(float(round(high)), one)]


_MONTHS = {n: i for i, n in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_DAYS = {n: i for i, n in enumerate("sun mon tue wed thu fri sat".split())}
_FIELDS = ((0, 59, {}), (0, 23, {}), (1, 31, {}), (1, 12, _MONTHS), (0, 7, _DAYS))
_WORDS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@weekly": "0 0 * * 0",
          "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
_PART_RE = re.compile(r"(\*|[0-9]{1,2}|[a-z]{3})(?:-([0-9]{1,2}|[a-z]{3}))?(?:/([0-9]{1,3}))?")


def _field(text, low, high, names):
    """One field of a cron expression as a set, or None when Nadi does not understand it."""
    out = set()
    for part in text.lower().split(","):
        m = _PART_RE.fullmatch(part)
        if not m:
            return None
        first, last, step = m.groups()
        if first == "*":
            if last is not None:
                return None
            a, b = low, high
        else:
            a = int(first) if first.isdigit() else names.get(first)
            b = a if last is None else int(last) if last.isdigit() else names.get(last)
            if last is None and step is not None:
                b = high                        # "5/15" is "5-59/15"
        if a is None or b is None or not (low <= a <= high and low <= b <= high):
            return None
        step = 1 if step is None else int(step)
        if step < 1:
            return None
        if a <= b:
            out.update(range(a, b + 1, step))
        elif names:                             # fri-mon goes round the end
            size = 7 if names is _DAYS else 12
            out.update((v - low) % size + low for v in range(a, b + size + 1, step))
        else:
            return None
    return out


class Cron:
    """A cron expression. `parse` gives None for one Nadi does not understand."""

    def __init__(self, minutes, hours, days, months, weekdays, either):
        self.times = [(h, m) for h in sorted(hours) for m in sorted(minutes)]
        self.days, self.months, self.weekdays = days, months, weekdays
        self.either = either            # both day fields are set: one of them is enough

    @classmethod
    def parse(cls, text, vixie=True):
        """`vixie`: a day field that starts with * leaves the other one to decide, as cron does it.
        Without it only a bare * does (croniter, which Hermes uses)."""
        if not isinstance(text, str) or len(text) > 200:
            return None
        fields = _WORDS.get(text.strip().lower(), text).split()
        if len(fields) != 5 or (not vixie and re.search(r"(?<!\w)(\w+)-\1(?!\w)", text)):
            return None                 # croniter reads "6-6" as every month, which nobody means
        sets = [_field(f, *how) for f, how in zip(fields, _FIELDS)]
        if any(s is None for s in sets):
            return None
        sets[4] = {d % 7 for d in sets[4]}
        free = (lambda f: f.startswith("*")) if vixie else (lambda f: f == "*")
        return cls(*sets, either=not free(fields[2]) and not free(fields[4]))

    def on(self, day):
        if day.month not in self.months:
            return False
        one, two = day.day in self.days, day.isoweekday() % 7 in self.weekdays
        return (one or two) if self.either else (one and two)

    def runs(self, zones, after, until):
        """(sorted [(earliest, latest)] after `after` and before `until`, was the list cut?)"""
        out, cut = set(), False
        for zone in zones:
            found = 0
            day = datetime.datetime.fromtimestamp(after, zone).date() - datetime.timedelta(days=1)
            last = datetime.datetime.fromtimestamp(until, zone).date()
            while day <= last and not cut:
                for hour, minute in self.times if self.on(day) else ():
                    wall = datetime.datetime(day.year, day.month, day.day, hour, minute)
                    for a, b in instants(zone, wall):
                        if b > after and a < until:
                            out.add((a, b))
                            found += 1
                    if found >= MAX_RUNS:
                        cut = True
                        break
                day += datetime.timedelta(days=1)
        return sorted(out), cut


# ---------------------------------------------------------------- systemd

_SPAN_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(y|month|w|d|h|min|s|ms|us|\u03bcs|\u00b5s)(?![a-z])")
_SPAN = {"y": 31557600, "month": 2629800, "w": 604800, "d": 86400, "h": 3600, "min": 60, "s": 1, "ms": 1e-3}


def span(text):
    """systemd's "1d 5min 5.6s" -> seconds. "0" -> 0.0. Empty, "infinity" or odd -> None."""
    text = (text or "").strip()
    if text == "0":
        return 0.0
    if not text or _SPAN_RE.sub("", text).strip():
        return None
    return float(sum(float(n) * _SPAN.get(unit, 1e-6) for n, unit in _SPAN_RE.findall(text)))


def parse_units(text):
    """`systemctl show` of several units -> {id: {property: value}}. A property that comes more
    than once (TimersCalendar) keeps every line."""
    units = {}
    for block in re.split(r"\n\s*\n", text or ""):
        props = {}
        for line in block.split("\n"):
            key, sep, value = line.partition("=")
            if sep:
                props[key] = props[key] + "\n" + value if key in props else value
        if props.get("Id"):
            units[props["Id"]] = props
    return units


_CAL_RE = re.compile(r"\{ OnCalendar=(.*?) ; next_elapse=(.*?) \}")
_MONO_RE = re.compile(r"\{ On(\w+?)U?Sec=(.*?) ; next_elapse=(.*?) \}")
_UTC_RE = re.compile(r"(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)(?:\.\d+)? UTC\s*$")


def parse_calendar(text):
    """`systemd-analyze calendar --iterations=N a b` -> {expression: [times]}. A start whose time
    cannot be read makes that expression missing."""
    out = {}
    for block in re.split(r"\n\s*\n", text or ""):
        names, times, waiting, bad = [], [], False, False
        for line in block.split("\n"):
            head, sep, value = line.strip().partition(": ")
            if not sep:
                continue
            if head in ("Original form", "Normalized form"):
                names.append(value.strip())
                continue
            start = head == "Next elapse" or head.startswith("Iteration #")
            if start:
                bad, waiting = bad or waiting, value.strip() != "never"
            if waiting and (start or head == "(in UTC)"):
                m = _UTC_RE.search(value)           # in a zone other than UTC it is on the line after
                if m:
                    times.append(datetime.datetime(*map(int, m.groups()), tzinfo=datetime.timezone.utc).timestamp())
                    waiting = False
        if names and not bad and not waiting:
            for name in names:
                out[name] = times
    return out


class Calendars:
    """The coming starts of systemd calendar expressions, kept between looks."""

    def __init__(self, run):
        self.run = run
        self.kept = {}              # expression -> {"times", "cut", "until", "mark"}

    def load(self, wanted, now, limit):
        """`wanted`: {expression: the next start systemd names, or None}. Asks for what is missing."""
        self.kept = {e: k for e, k in self.kept.items() if e in wanted}
        ask = [e for e, mark in wanted.items() if self._stale(e, mark, now)][:MAX_JOBS]
        more = self._ask(ask, wanted, FIRST_RUNS, now, limit)
        for i in range(0, len(more), 8):
            self._ask(more[i:i + 8], wanted, MAX_RUNS, now, limit)

    def _stale(self, expr, mark, now):
        kept = self.kept.get(expr)
        if kept is None or now >= kept["until"]:
            return True
        # systemd names a start that is not in the list: the clock or the zone was changed
        return (mark is not None and mark > now and mark != kept["mark"]
                and all(abs(t - mark) > 1 for t in kept["times"] or ()))

    def _ask(self, exprs, wanted, count, now, limit):
        """Ask for `count` starts of each. Returns the ones that need more."""
        if not exprs:
            return []
        res = self.run(["systemd-analyze", "calendar", "--iterations=%d" % count, "--"] + exprs, ASK_S)
        found = parse_calendar(res[1]) if res is not None else {}
        more = []
        for expr in exprs:
            times = found.get(expr)
            entry = {"times": times, "cut": False, "until": now + 600, "mark": wanted[expr]}
            if times is not None:
                if len(times) < count:                      # there are no more after these
                    entry["until"] = now + 86400
                elif times[-1] > limit + 3600:
                    entry["until"] = now + min(7 * 86400, times[-1] - limit)
                elif count < MAX_RUNS:
                    more.append(expr)
                    continue
                else:
                    entry["cut"] = True
                    entry["until"] = now + max(600, min(6 * 3600, (times[-1] - now) / 2))
            self.kept[expr] = entry
        return more

    def get(self, expr):
        return self.kept.get(expr) or {"times": None, "cut": False}


def _usec(props, name):
    """A ...TimestampMonotonic property in seconds, None when it never happened."""
    text = props.get(name) or ""
    return int(text) / 1e6 if text.isascii() and text.isdigit() and int(text) > 0 else None


def run_length(props):
    """How long a service's last run took, or None. On the monotonic clock."""
    out = []
    for start, end in (("InactiveExitTimestampMonotonic", "InactiveEnterTimestampMonotonic"),
                       ("ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic")):
        a, b = _usec(props, start), _usec(props, end)
        if a is not None and b is not None and b >= a:
            out.append(b - a)
    return max(out) if out else None


# ---------------------------------------------------------------- cron

_ENV_RE = re.compile(r"""\s*(["']?)([A-Za-z_][A-Za-z0-9_]*)\1\s*=\s*(.*)""")
_CRON_NAME_RE = re.compile(r"[A-Za-z0-9_\-]+")
_COND = r"(?:test\s+(?:(?:!\s+)?-[a-z]\s+[^\s\];|&]+)|\[\s+(?:!\s+)?-[a-z]\s+[^\s\];|&]+\s+\])"
_GUARD_RE = re.compile(r"\s*(%s)\s*(\|\||&&)\s*" % _COND)
# one `if` and nothing else: no other branch, no second `if`, nothing after its `fi`
_IF_RE = re.compile(r"\s*if\s+(%s)\s*;\s*then\b(?:(?!\b(?:if|elif|else|fi)\b).)*\bfi\s*;?\s*" % _COND, re.S)
_GROUP_RE = re.compile(r"\{\s[^{}]*[;\n]\s*\}\s*;?\s*")
_DUP_RE = re.compile(r"&>>?|[<>]&")             # an "&" of a redirection ends no command
_TEST_RE = re.compile(r"(!\s+)?-([a-z])\s+([^\s\];|&]+)")
# A script that leaves where systemd runs. Before that only lines that do no work: comments, `set`,
# a setting with a plain value, and a guard of its own.
_IDLE = (r"[ \t]*(?:#[^\n]*|set[ \t]+[-+\w \t]+|[A-Za-z_]\w*=(?:\"[^\"$`\\\n]*\"|'[^'\n]*'|[\w./:\-]*)[ \t]*"
         r"|%s[ \t]*(?:\|\||&&)[ \t]*exit\b[ \t]*[0-9]*[ \t]*)?\n" % _COND)
_LEAVES_RE = re.compile(r"(?:%s)*[ \t]*(?:if[ \t]+)?(?:test|\[\[?)[ \t]+-[de][ \t]+/run/systemd/system[ \t]*\]*[ \t]*"
                        r"(?:;[ \t]*|\n\s*)?(?:then|&&)(?:\s|#[^\n]*\n)*exit\b" % _IDLE)
_RUN_PARTS = r"(?:\s+(?:--report|--verbose|-v|--exit-on-error|--new-session))*"     # options that pick no other scripts
_PARTS_RE = re.compile(r"\s*(?:\{\s*)?(?:cd\s+/\s*&&\s*)?run-parts%s\s+(/[\w./\-]+)\s*;?\s*(?:\}\s*)?" % _RUN_PARTS)
_REBOOT_RE = re.compile(r"(?mi)^\s*-?@reboot\s")


def _read_text(path):
    """A crontab or a file of settings. None when it cannot be read, or is too long to read to its end."""
    data = read_all(path, MAX_TEXT)
    return None if data is None or len(data) >= MAX_TEXT else data.decode("utf-8", "replace")


def _is_read(name, debian):
    """Does cron (a file in /etc/cron.d) or run-parts (a script) take a file with this name?"""
    if debian:
        return _CRON_NAME_RE.fullmatch(name) is not None
    return not name.startswith(".") and not name.endswith(("~", ".rpmsave", ".rpmorig", ".rpmnew", ".cfsaved"))


def parse_crontab(text, has_user):
    """A crontab -> ([(expression, command, zone or None)], lines Nadi does not understand)."""
    out, bad, zone = [], 0, None
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        env = _ENV_RE.fullmatch(line)
        if env:
            if env.group(2) == "CRON_TZ":
                zone = env.group(3).strip().strip("\"'") or None
            continue
        line = line.lstrip("-")                 # SUSE: do not log this one
        count = 1 if line.startswith("@") else 5
        parts = line.split(None, count + (1 if has_user else 0))
        if len(parts) < count + (2 if has_user else 1):
            bad += 1
            continue
        expr = " ".join(parts[:count])
        if expr.lower() == "@reboot":
            continue
        if Cron.parse(expr) is None:
            bad += 1
            continue
        out.append((expr, parts[-1], zone))
    return out, bad


def _holds(cond, root):
    """Is a `test -x /path` true here? None when Nadi cannot tell."""
    m = _TEST_RE.search(cond)
    if not m or not m.group(3).startswith("/"):
        return None
    try:
        mode = os.stat(root.p(m.group(3))).st_mode
    except FileNotFoundError:
        mode = None
    except OSError:
        return None
    kind = {"e": True, "d": stat.S_ISDIR, "f": stat.S_ISREG, "x": lambda v: v & 0o111}.get(m.group(2))
    if kind is None:
        return None
    true = mode is not None and (kind is True or bool(kind(mode)))
    return true != bool(m.group(1))


def does_nothing(command, root):
    """Does this cron line do nothing on this server? Only said when Nadi understands all of it."""
    for _ in range(4):
        block = _IF_RE.fullmatch(command)
        if block:
            return _holds(block.group(1), root) is False
        m = _GUARD_RE.match(command)
        if not m:
            break
        rest = command[m.end():].strip()
        true = _holds(m.group(1), root)
        if true is None:
            return False
        if true == (m.group(2) == "||"):        # what comes next is skipped, if that is all there is
            # `true || a && b` runs b, `false && a || b` too, and ";", "&" or a new line start anew
            on = r"[;&\n]" if true else r"[;\n]|\|\||(?<!&)&(?!&)"
            return bool(_GROUP_RE.fullmatch(rest) or _IF_RE.fullmatch(rest)
                        or not re.search(on, _DUP_RE.sub(" ", rest)))
        command = rest
    m = _PARTS_RE.fullmatch(command)
    return bool(m) and not _scripts(m.group(1), root)


def _scripts(folder, root):
    """Does run-parts find something to do in this folder? A script that leaves at once when
    systemd is there does not count. What cannot be read counts."""
    try:
        names = os.listdir(root.p(folder))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    systemd, debian = root.exists("/run/systemd/system"), root.exists("/etc/debian_version")
    for name in names:
        if not _is_read(name, debian):
            continue
        path = root.p(folder + "/" + name)
        try:
            st = os.stat(path)
            if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o111:
                continue
            with open(path, "rb") as fh:
                text = fh.read(65536).decode("utf-8", "replace")
        except OSError:
            return True
        if not (systemd and _LEAVES_RE.match(text)):
            return True
    return False


# ---------------------------------------------------------------- the databases of others

def open_db(path):
    """Another program's SQLite file, for reading only.

    In WAL mode a reader never stops the writer, but it may have to make the -shm file. When there
    is no -wal file the program is not running, so nothing is written now: the file is then opened
    as it is (`immutable`), without a lock and without a new file beside it."""
    with open(path, "rb") as fh:
        head = fh.read(20)
    if not head.startswith(b"SQLite format 3\x00"):
        raise sqlite3.DatabaseError("not a database")
    still = head[18:19] == b"\x02" and not os.path.exists(path + "-wal")
    db = sqlite3.connect("file:%s?mode=ro%s" % (urllib.parse.quote(os.path.abspath(path)),
                                                "&immutable=1" if still else ""),
                         uri=True, timeout=0.25, isolation_level=None)
    try:
        db.execute("PRAGMA query_only = 1")
        db.execute("PRAGMA cache_size = -256")
    except sqlite3.Error:
        db.close()
        raise
    return db


def there(path):
    """Is it there? Raises Unread's cause (OSError) when Nadi may not look."""
    try:
        os.stat(path)
        return True
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return False
        raise


def iso(text, zone):
    """An ISO time as Unix seconds, or None. Without an offset it is the server's own time."""
    if not isinstance(text, str) or len(text) > 64:
        return None
    try:
        when = datetime.datetime.fromisoformat(text)
        ts = (when if when.tzinfo else when.replace(tzinfo=zone)).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return ts if math.isfinite(ts) and ts > 0 else None


def _apt_values(texts):
    """The two settings of unattended-upgrades that matter, from apt's files in order."""
    out = {}
    for text in texts:
        text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
        text = re.sub(r"(?m)(^|\s)(//|#).*$", " ", text)
        for name, value, bare in re.findall(r'(?i)(?:^|[\s:;{])(Automatic-Reboot|Automatic-Reboot-Time)\s+'
                                            r'(?:"([^"]*)"|([^\s";{}]+))', text):
            out[name.lower()] = (value or bare).strip()
    return out


def _dead(since, boot, now):
    """Is a row that says "running" since then left over? It began before the last start of the
    server, or so long ago that its program must have died without a word."""
    return since < boot or now - since > STALE_S


# ---------------------------------------------------------------- all of it

class Window:
    """`machine.restart_window` of the snapshot. `look()` runs every 2 minutes."""

    def __init__(self, settings, watch, store, root, run=None):
        self.on = settings is not None
        settings = settings or {}
        self.minutes = settings.get("minutes", 30)
        self.names = bool(settings.get("names"))
        self.folders = {k: os.path.expanduser(settings.get(k) or d)
                        for k, d in (("hermes", "~/.hermes"), ("t3", "~/.t3/userdata"))}
        self.ignore = frozenset(settings.get("ignore") or ())
        self.watched = {(j["scope"], j["unit"]): j["label"] for j in (watch or {}).get("jobs") or ()}
        self.store, self.root = store, root
        self.run = run or (lambda argv, timeout: slow.run(argv, timeout))
        self.has_user = "XDG_RUNTIME_DIR" in slow._env()    # else this account has no service manager of its own
        self.clock = time.time
        self.mono = lambda: time.clock_gettime(time.CLOCK_MONOTONIC)
        self.up = lambda: time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))
        self.zones = _Zones(root)
        self.calendars = {scope: Calendars(lambda argv, t: self.run(argv, t)) for scope in ("system", "user")}
        self.services = {"system": [], "user": []}      # the services the timers start, from the last look
        self.took = None                                # loaded at the first look
        self._units = {}                                # scope -> units of this look
        self._jobs_file = {}                            # path -> (stamp, jobs) of Hermes
        self._personal = (None, None)                   # (stamp of the spool folder, what crontab -l said)
        self._offset = None                             # wall clock minus monotonic, to see a jump
        self._view = None
        if self.on:
            self._view = self._shape(self.clock(), "unknown", None, None, None, [], [
                dict(Look(key, label).view(), state="unread", say="Nadi has not looked yet.")
                for key, label in LABELS])

    @staticmethod
    def _shape(ts, state, start, end, following, busy, sources, before=None):
        return {"ts": round(ts, 1), "state": state, "start": None if start is None else round(start, 1),
                "end": None if end is None else round(end, 1), "before": before, "next": following, "busy": busy,
                "complete": all(s["state"] in ("ok", "absent") for s in sources), "sources": sources}

    def view(self):
        return self._view

    # ---- the look

    def look(self):
        """Work it out. Returns the seconds until the answer changes by itself, when that is soon."""
        if not self.on:
            return None
        now = self.clock()
        offset = now - self.mono()
        zone_changed = safe("window-zone", self.zones.look, False)
        if zone_changed or (self._offset is not None and abs(offset - self._offset) > 30):
            for calendar in self.calendars.values():
                calendar.kept = {}
        self._offset = offset
        self.limit = now + AHEAD_S + self.minutes * 60 + LEAD_S     # a gap that starts inside the 48 hours
        self._load_took()
        self._units = {}
        looks = [self._one(key, label, now) for key, label in LABELS]
        sources = [look.view() for look in looks]
        busy = sorted((b for look in looks for b in look.busy), key=lambda b: (b[2] is None, -(b[2] or 0)))
        if not any(s["state"] in ("ok", "partial") for s in sources):
            state, start, end, following, waits = "unknown", None, None, None, None
        else:
            blocks = [b for look in looks for b in look.blocks]
            state, start, end, following = find(blocks, busy, now, self.minutes)
            waits = first_before(blocks, now, start) if state == "later" else None
        last = self._view
        if state == "now" and last["state"] == "now" and 0 <= now - last["ts"] < 3 * LOOK_S:
            start = last["start"]                   # it has been open since then
        shown = [{"label": label, "source": source, "until": None if until is None else round(until, 1)}
                 for label, source, until in busy[:MAX_BUSY]]
        self._view = self._shape(now, state, start, end, following, shown, sources, waits)
        turns = [until for _l, _s, until in busy if until is not None]
        if state == "later":
            turns.append(start)
        elif state == "now" and end is not None:
            turns.append(end - self.minutes * 60)   # too short from then on
        soon = min(turns) - now + 1 if turns else LOOK_S
        return max(SOON_S, soon) if soon < LOOK_S else None

    def _one(self, key, label, now):
        look = Look(key, label)
        try:
            getattr(self, "_" + key)(look, now)
        except Unread as exc:
            fresh = Look(key, label)
            fresh.busy = look.busy
            fresh.state, fresh.say = "unread", str(exc)
            return fresh
        except Exception as exc:  # noqa: BLE001 - another program's file in a shape nobody foresaw
            log_once("window:" + key, "restart window: %s could not be read (%s)" % (key, type(exc).__name__))
            fresh = Look(key, label)
            fresh.busy = look.busy
            fresh.state, fresh.say = "unread", "%s could not be read." % label
            return fresh
        return look

    def _local(self, look):
        """The server's own zone, for a source whose times hang on it."""
        if not self.zones.sure:
            look.partial("The server's time zone could not be read.")
        return self.zones.local

    # ---- systemd's timers

    def _load_took(self):
        if self.took is not None:
            return
        saved = safe("window-load", lambda: self.store.get(STATE_KEY))
        self.took = {}
        for key, row in ((saved.get("took") or {}).items() if isinstance(saved, dict)
                         and isinstance(saved.get("took"), dict) else ()):
            if isinstance(row, dict) and isinstance(row.get("s"), list) and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) for v in row["s"] + [row.get("end")]):
                self.took[str(key)] = {"end": row["end"], "s": row["s"][-KEEP_TOOK:]}

    def _remember(self, scope, services):
        """Keep how long the last runs took. systemd forgets it at a restart."""
        changed = False
        for unit, props in services.items():
            length, end = run_length(props), slow.unix_ts(props.get("InactiveEnterTimestamp"))
            key = "%s:%s" % (scope, unit)
            if length is None or end is None or (key in self.took and self.took[key]["end"] == end):
                continue
            row = self.took.setdefault(key, {"end": end, "s": []})
            row["end"], row["s"] = end, (row["s"] + [round(length, 1)])[-KEEP_TOOK:]
            changed = True
        gone = [k for k in self.took if k.startswith(scope + ":") and k[len(scope) + 1:] not in services]
        for key in gone:
            del self.took[key]
        if changed or gone:
            safe("window-save", lambda: self.store.set(STATE_KEY, {"v": 1, "took": self.took}))

    def _ask(self, look, patterns, optional=()):
        """`systemctl show`. An error leaves the source partial, unless every line of it is about an
        `optional` unit that this server does not have."""
        scope = look.key
        argv = ["systemctl"] + (["--user"] if scope == "user" else []) + [
            "show", "--timestamp=unix", "--no-pager", "-p", PROPS, "--"] + patterns
        res = self.run(argv, ASK_S)
        if res is None or (res[0] != 0 and not res[1]):
            raise Unread("The %s timers could not be read." % scope)
        units = parse_units(res[1])
        if res[0] != 0:
            gone = [_GONE_RE.search(line) for line in (res[2] or "").splitlines() if line.strip()]
            names = [m.group(1) for m in gone if m and m.group(1) in optional]
            if not gone or len(names) < len(gone):
                look.partial("Not all of the %s timers could be read." % scope)
            for name in names:
                units.setdefault(name, {"Id": name, "LoadState": "not-found", "ActiveState": "inactive"})
        return units

    def _system(self, look, now):
        self._timers(look, now, list(CRON_UNITS) + [UPGRADE_UNIT])

    def _user(self, look, now):
        if not self.has_user:
            look.state = "absent"
            return
        self._timers(look, now, [])

    def _timers(self, look, now, extra):
        scope = look.key
        units = self._ask(look, ["*.timer"] + self.services[scope] + extra, extra)
        timers = {u: p for u, p in units.items() if u.endswith(".timer")}
        starts = {u: p.get("Unit") or u[:-6] + ".service" for u, p in timers.items()}
        wanted = sorted({s for s in starts.values() if s.endswith(".service") and _UNIT_RE.fullmatch(s)})
        missing = [s for s in wanted if s not in units and s not in self.services[scope]]
        if missing:
            units.update(self._ask(look, missing))
        self.services[scope] = wanted[:MAX_JOBS]
        self._units[scope] = units
        services = {s: units.get(s) or {} for s in wanted}
        self._remember(scope, services)
        if len(timers) > MAX_JOBS:
            look.partial("There are more timers than Nadi looks at.")
        if any(s.endswith(".service") and s not in units for s in starts.values()):
            look.partial("Nadi cannot see whether every job of the %s timers runs now." % scope)

        timers = {u: p for u, p in sorted(timers.items())[:MAX_JOBS]
                  if not self.ignore & {u, u[:-6], starts[u]}}
        calendar = {}
        for props in timers.values():
            if props.get("ActiveState") == "active":
                calendar.update((e, slow.unix_ts(m)) for e, m in _CAL_RE.findall(props.get("TimersCalendar") or ""))
        self.calendars[scope].load(calendar, now, self.limit)
        unsure = 0
        running = set()
        for unit, props in timers.items():
            name = starts[unit]
            service = services.get(name) or {}
            label = self.watched.get((scope, unit[:-6])) or clean(service.get("Description"), LABEL_MAX) \
                or clean(props.get("Description"), LABEL_MAX) or clean(unit[:-6], LABEL_MAX)
            guess = guess_s((self.took.get("%s:%s" % (scope, name)) or {"s": []})["s"])
            since = self._running_since(service, now)
            if since is not None and service.get("Type") != "oneshot" and now - since > DAEMON_S:
                # a long job, or a program that a timer started and that stays: nothing here says which
                look.partial("%s has run for more than 6 hours. Nadi cannot tell whether it is a job." % label)
            elif since is not None and name not in running:
                running.add(name)
                until = since + guess
                look.busy.append((label, scope, until if until > now else None))
            if props.get("ActiveState") != "active":
                continue
            runs, often, known = self._timer_runs(scope, props, guess, since, now)
            unsure += not known
            if runs or often:
                look.plan(label, runs, guess, often)
        if unsure:
            look.partial("Nadi knows only the next start of %s." % (
                "one timer" if unsure == 1 else "%d timers" % unsure))

    def _running_since(self, service, now):
        """When the run that is going on started, None when none is."""
        if service.get("ActiveState") not in _RUNNING or service.get("SubState") == "exited":
            return None
        start = _usec(service, "InactiveExitTimestampMonotonic")
        return now if start is None else now - max(0.0, self.mono() - start)

    def _timer_runs(self, scope, props, guess, since, now):
        """The coming starts of one timer: ([(earliest, latest)], too often to count?, all known?)"""
        accuracy = span(props.get("AccuracyUSec")) or 0.0
        spread = accuracy + (span(props.get("RandomizedDelayUSec")) or 0.0) \
            + (span(props.get("RandomizedOffsetUSec")) or 0.0)
        waiting = props.get("SubState") != "running"        # while its service runs, "next" is the old one
        runs, often, known = [], False, True

        calendar = _CAL_RE.findall(props.get("TimersCalendar") or "")
        monotonic = [(kind, span(every)) for kind, every, _n in
                     _MONO_RE.findall(props.get("TimersMonotonic") or "")]
        for name, found in (("TimersCalendar", calendar), ("TimersMonotonic", monotonic)):
            if len(found) < sum(bool(line.strip()) for line in (props.get(name) or "").split("\n")):
                known = False                       # a line in words that Nadi does not know
        if calendar:
            after = now
            following = slow.unix_ts(props.get("NextElapseUSecRealtime")) if waiting else None
            if following is not None:
                after = max(now, following)
                runs.append((after, after + accuracy))
            times = set()
            for expr, _mark in calendar:
                kept = self.calendars[scope].get(expr)
                if kept["times"] is None:
                    known = False
                    continue
                times.update(kept["times"])
                often = often or (kept["cut"] and is_often(kept["times"], True))
                known = known and (often or not kept["cut"])
            every_start = sorted(times)
            times = [t for t in every_start if now < t < self.limit]
            often = often or is_often([t for t in times if t < now + AHEAD_S])
            lost = waiting and following is None and bool(times)    # it has a next start, and Nadi cannot read it
            known = known and not lost
            if lost or not _hopeless(spread, every_start):
                runs += [(t, t + spread) for t in times if t > after]

        if monotonic:
            known = known and all(s is not None for _kind, s in monotonic)
            every = [(s, kind) for kind, s in monotonic if kind in ("UnitActive", "UnitInactive") and s]
            period, kind = min(every) if every else (None, None)
            text = props.get("NextElapseUSecMonotonic") or ""
            following = span(text) if waiting else None
            if waiting and following is None and text not in ("", "infinity"):
                known = False
            if following:
                # systemd gives it on the monotonic clock, also for a timer that wakes the computer
                at = max(now, now + following - self.mono())
            elif not waiting and period:
                at = max(now, (since or now) + period)
            else:
                at = None
            if period is not None and period <= OFTEN_S:
                often = True
            elif at is not None:
                step = 0
                while at < self.limit and step < MAX_RUNS:
                    # each start counts from the one before, so the doubt adds up
                    late = step * spread + (step * guess if kind == "UnitInactive" else 0)
                    if step and period is not None and late >= period / 2:
                        break
                    runs.append((at, at + accuracy + late))
                    if period is None:
                        break
                    at += period
                    step += 1
        return ([] if often else runs), often, known

    # ---- cron

    def _cron(self, look, now):
        root = self.root
        debian = root.exists("/etc/debian_version")
        files = []
        if there(root.p("/etc/crontab")):
            files.append("/etc/crontab")
        folder = there(root.p("/etc/cron.d"))
        if folder:
            try:
                names = sorted(os.listdir(root.p("/etc/cron.d")))
            except OSError:
                names = []
                look.partial("The folder /etc/cron.d could not be read.")
            files += ["/etc/cron.d/" + n for n in names if _is_read(n, debian)]
        units = self._units.get("system") or {}
        daemons = [units.get(u) for u in CRON_UNITS]        # None: systemd said nothing about it
        runs_now = any(d and d.get("ActiveState") in _RUNNING for d in daemons)
        installed = runs_now or any(d and d.get("LoadState") == "loaded" for d in daemons)
        if not installed and (all(daemons) or not (files or folder)):
            look.state, look.say = "absent", None
            return
        if all(daemons) and not runs_now:
            look.state, look.say = "ok", None       # cron is switched off: nothing it plans will run
            return

        entries, bad, unread, boots = [], 0, 0, False
        texts, whole = self._personal_crontabs()
        texts = [(text, False) for text in texts]
        for path in files[:MAX_JOBS]:
            try:
                if not stat.S_ISREG(os.stat(root.p(path)).st_mode):
                    continue                        # a folder: cron passes it by too
            except FileNotFoundError:
                continue                            # a link to nothing, the same
            except OSError:
                unread += 1
                continue
            text = _read_text(root.p(path))
            if text is None:
                unread += 1
            else:
                texts.append((text, True))
        for text, has_user in texts:
            found, odd = parse_crontab(text, has_user)
            entries += found
            bad += odd
            boots = boots or _REBOOT_RE.search(text) is not None
        entries = [e for e in entries if not does_nothing(e[1], root)]
        if len(files) > MAX_JOBS:
            look.partial("There are more files with cron jobs than Nadi looks at.")
        if unread:
            look.partial("A file with cron jobs could not be read.")
        if bad:
            look.partial("%s with cron jobs could not be understood." % (
                "One line" if bad == 1 else "%d lines" % bad))
        if not whole:
            look.partial("Only root can read personal crontabs, so Nadi does not know when their jobs run.")
        if len(entries) > MAX_JOBS:
            look.partial("There are more cron jobs than Nadi looks at.")
        local = self._local(look) if entries else self.zones.local
        lines = []                                  # (expression, the zones it may mean)
        for expr, _command, name in entries[:MAX_JOBS]:
            cron, zones = Cron.parse(expr), [local]
            if name:                                # not every cron listens to CRON_TZ: both times count
                zone = self.zones.get(name)
                if zone is None:
                    look.partial("A cron job has a time zone that this server does not know.")
                else:
                    zones.append(zone)
            lines.append((cron, zones))
            runs, often = set(), True
            for zone in zones:                      # it means one of them: how often it runs is seen in each alone
                some, cut = cron.runs([zone], now - 60, self.limit)
                if is_often([a for a, _b in some if a < now + AHEAD_S], cut):
                    continue
                often = False
                runs.update(some)
                if cut:
                    look.partial("A cron job runs more often than Nadi can plan.")
            look.plan("A cron job", sorted(runs), GUESS_S, often)
        # a crontab that Nadi did not read may have an @reboot line too
        unseen = bool(unread) or not whole or PERSONAL in self.ignore
        running = self._cron_running(now, lines, boots or unseen)
        if running is None:
            if entries or boots or unread or not whole:
                look.partial("Nadi cannot see whether a cron job is running now.")
        else:
            look.busy += [("A cron job", "cron", None)] * running

    def _personal_crontabs(self):
        """(the texts of the personal crontabs Nadi may read, are those all of them?)"""
        root = self.root
        for path in ("/var/spool/cron/crontabs", "/var/spool/cron/tabs", "/var/spool/cron"):
            try:
                st = os.stat(root.p(path))
                break
            except FileNotFoundError:
                continue
            except OSError:
                return [], PERSONAL in self.ignore
        else:
            return [], True
        if PERSONAL in self.ignore:
            return [], True
        try:
            names = [n for n in os.listdir(root.p(path)) if not n.startswith(("tmp.", "."))]
            texts = [_read_text(root.p(path + "/" + n)) for n in names
                     if stat.S_ISREG(os.stat(root.p(path + "/" + n)).st_mode)]
            return [t for t in texts if t is not None], all(t is not None for t in texts)
        except OSError:
            pass
        if path != "/var/spool/cron" and abs(st.st_mtime - os.stat(root.p("/var/spool/cron")).st_mtime) <= 1:
            return [], True                     # as the package made it: nobody ever saved a crontab
        if self._personal[0] != st.st_mtime_ns:
            res = self.run(["crontab", "-l"], ASK_S)
            self._personal = (st.st_mtime_ns, res[1] if res is not None and res[0] == 0 else None)
        mine = self._personal[1]
        return ([mine] if mine else []), False

    def _cron_running(self, now, lines, boots):
        """How many cron jobs run now. None when that cannot be seen.

        cron keeps one copy of itself for each job, until the job and everything that still writes to
        its output has ended. Such a job counts for as long as its copy lives. Two things are programs
        that stay, and count only for their first 6 hours: what a job left behind in cron's cgroup
        when cron no longer waits for it, and what an @reboot line started (`boots`: there is one, or
        there may be). That one begins together with cron (or before it, when cron was started again
        since) and at a moment no line of `lines` was due. Was one due, nobody can tell: it counts."""
        for unit in CRON_UNITS:
            text = self.root.all_text("/sys/fs/cgroup/system.slice/%s/cgroup.procs" % unit)
            if text is None:
                continue
            found = self._processes(text.split())
            copies = {p: v for p, v in (found or {}).items() if v[0] in ("cron", "crond")}
            if not copies:
                return None
            main = ((self._units.get("system") or {}).get(unit) or {}).get("MainPID")
            if main not in copies:
                main = min(copies, key=lambda p: copies[p][2])
            # where PAM gives each job a session, its copy stands in a cgroup of its own
            children = (self.root.all_text("/proc/%s/task/%s/children" % (main, main)) or "").split()
            more = self._processes([p for p in children if p not in found])
            if more is None:
                return None
            found.update(more)
            count, up = 0, self.up()
            for pid, (name, parent, start) in found.items():
                if pid == main or (parent in found and parent != main):
                    continue                        # cron itself, or a part of a job that is counted
                age = up - start
                stays = name not in ("cron", "crond") or (
                    boots and start - found[main][2] <= TOGETHER_S and not any(
                        cron.runs(zones, now - age - 10, now - age + 3)[0] for cron, zones in lines))
                count += age <= DAEMON_S or not stays
            return count
        return None

    def _processes(self, pids):
        """{pid: (name, parent, seconds from the server's start to its own)}. None when there are too many."""
        if len(pids) > MAX_ROWS:
            return None
        out = {}
        for pid in pids:
            line = self.root.all_text("/proc/%s/stat" % pid) if pid.isdigit() else None
            name, _sep, rest = (line or "").rpartition(")")
            fields = rest.split()
            if len(fields) > 19 and fields[0] not in ("Z", "X"):        # not one that has ended
                out[pid] = (name.partition("(")[2].lower(), fields[1], int(fields[19]) / os.sysconf("SC_CLK_TCK"))
        return out

    # ---- Hermes

    def _hermes(self, look, now):
        folder = self.folders["hermes"]
        if not there(folder):
            look.state = "absent"
            return
        places = [folder]
        try:
            profiles = os.path.join(folder, "profiles")
            more = [os.path.join(profiles, n) for n in sorted(os.listdir(profiles))]
            more = [p for p in more if there(os.path.join(p, "cron"))]
            places += more[:MAX_PROFILES]
            if len(more) > MAX_PROFILES:
                look.partial("Hermes has more profiles than Nadi looks at.")
        except (FileNotFoundError, NotADirectoryError):
            pass
        for place in places:
            cron = os.path.join(place, "cron")
            if there(os.path.join(cron, "jobs.json")):
                self._hermes_place(look, now, cron)
            elif there(os.path.join(cron, "executions.db")):
                raise Unread("Hermes's jobs could not be read.")        # it ran jobs, and the list is gone

    def _hermes_jobs(self, path):
        """What Nadi needs of jobs.json, read again only when the file changed."""
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_ino, st.st_size)
        kept = self._jobs_file.get(path)
        if kept is not None and kept[0] == stamp:
            return kept[1]
        if st.st_size > MAX_FILE:
            raise Unread("Hermes's jobs could not be read.")
        try:
            with open(path, "rb") as fh:
                doc = json.loads(fh.read(MAX_FILE))
            rows = doc["jobs"]
            if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("id"), str)
                                                     and isinstance(r.get("schedule"), dict) for r in rows):
                raise ValueError("another shape")
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            raise Unread("Hermes's jobs could not be read.")
        jobs = [{"id": r["id"], "name": clean(r.get("name"), LABEL_MAX) if self.names else "",
                 "on": r.get("enabled", True) is not False and r.get("state") != "completed",
                 "schedule": {k: r["schedule"].get(k) for k in ("kind", "expr", "minutes", "run_at")},
                 "next": r.get("next_run_at"), "zone": r.get("timezone"), "ran": bool(r.get("last_run_at"))}
                for r in rows]
        self._jobs_file[path] = (stamp, jobs)
        return jobs

    def _hermes_place(self, look, now, cron):
        jobs = [j for j in self._hermes_jobs(os.path.join(cron, "jobs.json")) if j["id"] not in self.ignore]
        if len(jobs) > MAX_JOBS:
            look.partial("Hermes has more jobs than Nadi looks at.")
            jobs = jobs[:MAX_JOBS]
        took, running = {}, []
        path = os.path.join(cron, "executions.db")
        try:
            db = open_db(path)
            try:
                running = db.execute("SELECT job_id, claimed_at, started_at FROM executions WHERE status NOT IN "
                                     "('completed', 'failed', 'unknown', 'cancelled', 'missed') "
                                     "AND finished_at IS NULL LIMIT %d" % (MAX_ROWS + 1)).fetchall()
                for job in jobs:
                    took[job["id"]] = db.execute(
                        "SELECT claimed_at, finished_at FROM executions WHERE job_id = ? AND finished_at IS NOT NULL "
                        "AND status NOT IN ('unknown', 'cancelled', 'missed') "
                        "ORDER BY claimed_at DESC, id DESC LIMIT 10", (job["id"],)).fetchall()
            finally:
                db.close()
        except (sqlite3.Error, OSError):
            if jobs or there(path):
                look.partial("Nadi cannot see whether a Hermes job is running now.")
        if len(running) > MAX_ROWS:
            look.partial("Hermes has more running jobs than Nadi looks at.")
        zone = self._local(look) if jobs or running else self.zones.local
        guesses, labels = {}, {}
        for job in jobs:
            ends = [(iso(a, zone), iso(b, zone)) for a, b in took.get(job["id"], ())]
            guesses[job["id"]] = guess_s([b - a for a, b in ends if a is not None and b is not None and b >= a])
            labels[job["id"]] = job["name"] or "A Hermes job"
        boot = now - self.up()
        for job_id, claimed, started in running:
            since = iso(started, zone) or iso(claimed, zone)
            if job_id in self.ignore or (since is not None and _dead(since, boot, now)):
                continue
            # without a time that makes sense it may be running, and nobody knows for how long
            until = None if since is None or since > now else since + guesses.get(job_id, GUESS_S)
            look.busy.append((labels.get(job_id, "A Hermes job"), "hermes",
                              until if until is not None and until > now else None))
        unsure = 0
        for job in jobs:
            if job["on"]:
                unsure += not self._hermes_plan(look, now, job, labels[job["id"]], guesses[job["id"]])
        if unsure:
            look.partial("Nadi does not understand when %s runs." % (
                "one Hermes job" if unsure == 1 else "%d Hermes jobs" % unsure))

    def _hermes_plan(self, look, now, job, label, guess):
        """Plan one job. False when Nadi is not sure of all its starts."""
        how, zone = job["schedule"], self.zones.local
        following = iso(job["next"], zone)
        if how["kind"] == "once":
            at = following or (None if job["ran"] else iso(how["run_at"], zone))
            if at is not None and at > now - OVERDUE_S:
                look.plan(label, [(max(now, at), max(now, at))] if at < self.limit else [], guess)
            return at is not None or (job["ran"] and job["next"] is None)
        if how["kind"] == "interval":
            minutes = how["minutes"]
            good = isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes > 0
            return self._every(look, now, label, guess, following, minutes * 60 if good else None)
        cron = Cron.parse(how["expr"], vixie=False) if how["kind"] == "cron" else None
        if job["zone"]:
            zone = self.zones.get(job["zone"]) if isinstance(job["zone"], str) else None
        return self._clock(look, now, label, guess, following, cron if zone is not None else None, zone)

    def _clock(self, look, now, label, guess, following, cron, zone):
        """Plan a job with a cron expression and a next start that its program worked out. The two
        must agree: when they do not, both count and the answer is False."""
        runs, cut = cron.runs([zone], now - 60, self.limit) if cron is not None else ([], False)
        often = is_often([a for a, _b in runs if a < now + AHEAD_S], cut)
        sure = cron is not None
        if following is not None and now - OVERDUE_S < following < self.limit:
            if following <= now:
                runs = [(now, now)] + runs                  # due: it starts at any moment
            elif not any(a - 61 <= following <= b + 61 for a, b in runs) and not cut:
                runs, sure = [(following, following)] + runs, False
        look.plan(label, runs, guess, often)
        return sure and (often or not cut)

    def _every(self, look, now, label, guess, following, period):
        """Plan a job that runs every `period` seconds."""
        if period is not None and period <= OFTEN_S:
            look.plan(label, [], guess, True)
            return True
        if following is None or following < now - OVERDUE_S:
            look.plan(label, [], guess)
            return False                                    # when it starts again is not known
        runs, at, step = [], max(now, following), 0
        while at < self.limit and step < MAX_RUNS:
            runs.append((at, at + step * (guess + 60)))     # counted from the end of the run before
            if period is None:
                break
            at += period
            step += 1
        look.plan(label, runs, guess)
        return period is not None

    # ---- T3 Code

    def _t3(self, look, now):
        folder = self.folders["t3"]
        if not there(folder):
            look.state = "absent"
            return
        boot = now - self.up()
        tasks = agents = None
        try:
            db = open_db(os.path.join(folder, "statev2.sqlite"))
        except (sqlite3.Error, OSError):
            raise Unread("T3 Code's tasks could not be read.")
        try:
            try:
                tasks = db.execute("SELECT task_id, %s, schedule_json, next_run_at FROM scheduled_tasks "
                                   "WHERE enabled = 1 LIMIT %d" % ("title" if self.names else "NULL",
                                                                   MAX_JOBS + 1)).fetchall()
            except sqlite3.Error:
                pass
            try:
                # The inner query is answered by a small index, so the wide rows are not read.
                agents = db.execute(
                    "SELECT requested_at FROM orchestration_v2_projection_runs WHERE run_id IN ("
                    "SELECT run_id FROM orchestration_v2_projection_runs WHERE status NOT IN "
                    "('completed', 'failed', 'interrupted', 'cancelled', 'rolled_back')) "
                    "AND completed_at IS NULL LIMIT %d" % (MAX_ROWS + 1)).fetchall()
            except sqlite3.Error:
                pass
        finally:
            db.close()
        if tasks is None and agents is None:
            raise Unread("T3 Code's tasks could not be read.")
        zone = self._local(look) if tasks or agents else self.zones.local
        for row in agents or ():
            since = iso(row[0], zone)
            if since is None or not _dead(since, boot, now):
                look.busy.append(("A T3 Code agent", "t3", None))
        if len(look.busy) > 1:
            look.busy = [("%d T3 Code agents" % len(look.busy), "t3", None)]
        if tasks is None:
            look.partial("T3 Code's tasks could not be read.")
        elif len(tasks) > MAX_JOBS:
            look.partial("T3 Code has more tasks than Nadi looks at.")
        if agents is None or len(agents) > MAX_ROWS:
            look.partial("Nadi cannot see whether a T3 Code agent is working now.")
        unsure = 0
        for task_id, title, schedule, following in (tasks or ())[:MAX_JOBS]:
            if task_id not in self.ignore:
                unsure += not self._t3_plan(look, now, clean(title, LABEL_MAX) or "A T3 Code task", schedule,
                                            following, zone)
        if unsure:
            look.partial("Nadi does not understand when %s runs." % (
                "one T3 Code task" if unsure == 1 else "%d T3 Code tasks" % unsure))

    def _t3_plan(self, look, now, label, text, said, zone):
        """Plan one task. `said` is its next start as T3 Code wrote it. False when Nadi is not sure of
        all its starts."""
        following = iso(said, zone)
        try:
            how = json.loads(text)
            kind = how["type"]
        except (ValueError, KeyError, TypeError, RecursionError):
            how, kind = {}, None
        if kind == "webhook":
            return True                         # nobody knows when it is called; it is not planned
        if kind == "interval":
            every = how.get("everyMs")
            good = isinstance(every, (int, float)) and not isinstance(every, bool) and every > 0
            return self._every(look, now, label, GUESS_S, following, every / 1000 if good else None)
        if kind == "once":
            at = iso(how.get("runAt"), zone) if following is None else following
            ahead = at is not None and at > now - OVERDUE_S
            if ahead:
                at = max(now, at)
                look.plan(label, [(at, at)] if at < self.limit else [], GUESS_S)
            # over, when T3 Code names no next start: then it has run. One that cannot be read says nothing.
            return ahead or (at is not None and (said is None or following is not None))
        cron = None
        if kind == "fixed_time":
            m = re.fullmatch(r"(\d\d?):(\d\d)", str(how.get("timeOfDay")))
            days = how.get("weekdays")
            days = list(range(7)) if days in (None, []) else days
            if m and isinstance(days, list) and all(isinstance(d, int) and 0 <= d <= 6 for d in days):
                cron = Cron.parse("%s %s * * %s" % (m.group(2), m.group(1), ",".join(map(str, days))))
        return self._clock(look, now, label, GUESS_S, following, cron, zone)

    # ---- the updates

    def _updates(self, look, now):
        root = self.root
        units = self._units.get("system")
        upgrade = (units or {}).get(UPGRADE_UNIT) or {}
        apt, scheduled = there(root.p("/etc/apt")), "/run/systemd/shutdown/scheduled"
        if not apt and upgrade.get("LoadState") != "loaded" and not there(root.p(scheduled)):
            look.state = "absent"
            return
        since = self._running_since(upgrade, now)
        if since is not None:
            until = since + guess_s([t for t in [run_length(upgrade)] if t is not None])
            look.busy.append(("Installing updates", "updates", until if until > now else None))
        if apt and not upgrade:
            look.partial("Nadi cannot see whether updates are being installed now.")
        planned = root.all_text(scheduled)
        if planned is not None:
            m = re.search(r"(?m)^USEC=(\d{1,17})$", planned)
            at = int(m.group(1)) / 1e6 if m else None
            if at is None:
                look.partial("A shutdown is planned, and Nadi cannot read when.")
            elif at > now - 60:
                reboot = re.search(r"(?m)^MODE=(reboot|kexec|soft-reboot)$", planned)
                look.plan("The automatic restart" if reboot else "A planned shutdown", [(at, at)], GUESS_S)
                return
        elif there(root.p(scheduled)):
            look.partial("A shutdown is planned, and Nadi cannot read when.")
        if not apt or not (there(root.p("/run/reboot-required")) or there(root.p("/var/run/reboot-required"))):
            return
        texts, unread = [], False
        try:
            names = sorted(os.listdir(root.p("/etc/apt/apt.conf.d")))
        except FileNotFoundError:
            names = []
        except OSError:
            names, unread = [], True
        for path in ["/etc/apt/apt.conf.d/" + n for n in names
                     if re.fullmatch(r"[A-Za-z0-9_\-]+|[A-Za-z0-9_.\-]+\.conf", n)] + ["/etc/apt/apt.conf"]:
            if there(root.p(path)) and not os.path.isdir(root.p(path)):
                texts.append(_read_text(root.p(path)))
        if unread or None in texts:
            look.partial("The settings of the automatic updates could not be read.")
            texts = [t for t in texts if t is not None]
        values = _apt_values(texts)
        if values.get("automatic-reboot", "").lower() not in ("true", "1", "yes", "on", "with", "enable"):
            return
        when = values.get("automatic-reboot-time", "now")
        m = re.fullmatch(r"(\d\d?):(\d\d)", when)
        if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
            runs, _cut = Cron.parse("%s %s * * *" % (m.group(2), m.group(1))).runs(
                [self._local(look)], now - 60, self.limit)
            look.plan("The automatic restart", runs[:1], GUESS_S)
        elif not re.fullmatch(r"now|\+\d+", when):
            look.partial("Nadi does not understand when the automatic restart comes.")
        # "now": it restarts when the updates end, and that run is a timer the plan has already
