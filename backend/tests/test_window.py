"""The next quiet time for a restart (window.py): cron expressions, the clock changes, each source
from files and answers of the real shape, the gap, and the whole look."""

import datetime
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import unittest
import zoneinfo
from unittest import mock

from helpers import write
from nadi import config, window
from nadi.store import Store
from nadi.util import Root

NEW_YORK = zoneinfo.ZoneInfo("America/New_York")
UTC = datetime.timezone.utc
MIN, HOUR, DAY = 60, 3600, 86400


def at(text, zone=NEW_YORK, fold=0):
    return datetime.datetime.fromisoformat(text).replace(tzinfo=zone, fold=fold).timestamp()


NOW = at("2026-12-18T10:00:00")
UP = 5 * DAY                        # the fake server has been up this long


def words(ts, zone=NEW_YORK):
    return datetime.datetime.fromtimestamp(ts, zone).strftime("%a %Y-%m-%d %H:%M:%S ") + (
        "UTC" if zone is UTC else "EST")


# What systemd 259 really prints (the second one has a zone of its own).
CALENDAR_TEXT = """  Original form: Mon..Fri *-*-* 10:00
Normalized form: Mon..Fri *-*-* 10:00:00
    Next elapse: Fri 2026-12-18 10:00:00 EST
       (in UTC): Fri 2026-12-18 15:00:00 UTC
       From now: 3min 28s left
   Iteration #2: Mon 2026-12-21 10:00:00 EST
       (in UTC): Mon 2026-12-21 15:00:00 UTC
       From now: 3 days left

Normalized form: 2020-01-01 00:00:00
    Next elapse: never
"""


class Systemd:
    """Answers systemctl show and systemd-analyze calendar the way systemd 259 does."""

    def __init__(self):
        self.units = {"system": {}, "user": {}}
        self.calls = []
        self.dead = set()               # "system", "user", "analyze", "crontab"
        self.now = NOW
        self.zone = NEW_YORK
        self.crontab = (1, "", "crontabs/asha/: fopen: Permission denied")
        self.failed = {}                # unit -> what systemctl says about it instead of its properties

    def timer(self, name, calendar=(), monotonic=(), next_ts=None, next_mono="0", scope="system", delay="0",
              accuracy="1min", sub="waiting", active="active", service=None, service_props=None, **more):
        props = [("Unit", service or name + ".service"), ("LoadState", "loaded"), ("ActiveState", active),
                 ("SubState", sub), ("Description", more.pop("describe", "Timer of " + name))]
        props += [("TimersCalendar", "{ OnCalendar=%s ; next_elapse=@%d }" % (e, n)) for e, n in calendar]
        props += [("TimersMonotonic", "{ %s=%s ; next_elapse=%s }" % m) for m in monotonic]
        props += [("NextElapseUSecRealtime", "@%d" % next_ts if next_ts else ""),
                  ("NextElapseUSecMonotonic", next_mono), ("AccuracyUSec", accuracy),
                  ("RandomizedDelayUSec", delay)] + list(more.items())
        self.units[scope][name + ".timer"] = props
        self.service(service or name + ".service", scope, **(service_props or {}))

    def service(self, unit, scope="system", **props):
        base = {"Type": "oneshot", "LoadState": "loaded", "ActiveState": "inactive", "SubState": "dead",
                "Description": "Job " + unit.split(".")[0], "InactiveExitTimestampMonotonic": "0",
                "InactiveEnterTimestampMonotonic": "0", "InactiveEnterTimestamp": ""}
        base.update(props)
        self.units[scope][unit] = list(base.items())

    def ran(self, unit, took, ended_ago, scope="system"):
        """Its last run took `took` seconds and ended `ended_ago` seconds before NOW."""
        self.service(unit, scope, InactiveExitTimestampMonotonic="%d" % ((UP - ended_ago - took) * 1e6),
                     InactiveEnterTimestampMonotonic="%d" % ((UP - ended_ago) * 1e6),
                     InactiveEnterTimestamp="@%d" % (NOW - ended_ago))

    def starts(self, expr, count):
        """Enough of systemd's calendar words for these tests."""
        zone, text = self.zone, expr
        if text.endswith(" UTC"):
            zone, text = UTC, text[:-4]
        day, _sep, clock = text.rpartition(" ")
        hour, minute, _second = clock.split(":")
        cron = window.Cron.parse("%s %s * * %s" % (
            minute.replace("00/", "*/"), hour.replace("00/", "*/"), day[:3].lower() if day[0].isalpha() else "*"))
        out, t = [], self.now
        while len(out) < count:
            runs, _cut = cron.runs([zone], t, t + 3 * DAY)
            out += [a for a, _b in runs if a > self.now]
            t += 3 * DAY
        return sorted(set(out))[:count]

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        if argv[0] == "crontab":
            return self.crontab
        if argv[0] == "systemd-analyze":
            if "analyze" in self.dead:
                return None
            count = int(argv[2].split("=")[1])
            blocks = []
            for expr in argv[argv.index("--") + 1:]:
                lines = ["Normalized form: " + expr]
                for i, ts in enumerate(self.starts(expr, count), 1):
                    lines.append("%15s: %s" % ("Next elapse" if i == 1 else "Iteration #%d" % i, words(ts)))
                    lines.append("       (in UTC): " + words(ts, UTC))
                blocks.append("\n".join(lines))
            return 0, "\n\n".join(blocks) + "\n", ""
        scope = "user" if "--user" in argv else "system"
        if scope in self.dead:
            return 1, "", "Failed to connect to bus"
        out, said, units = [], [], self.units[scope]
        for pattern in argv[argv.index("--") + 1:]:
            names = [u for u in units if u.endswith(".timer")] if pattern == "*.timer" else [pattern]
            for unit in names:
                if unit in self.failed:
                    said.append(self.failed[unit])
                    continue
                props = units.get(unit) or [("LoadState", "not-found"), ("ActiveState", "inactive")]
                out.append("\n".join("%s=%s" % p for p in [("Id", unit)] + props))
        return int(bool(said)), "\n\n".join(out) + "\n", "\n".join(said) + "\n" if said else ""


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nadi-window-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = os.path.join(self.dir, "root")
        self.home = os.path.join(self.dir, "home")
        os.makedirs(self.root + "/etc")
        os.makedirs(self.home)
        self.use_zone("America/New_York")
        self.systemd = Systemd()
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        quiet = mock.patch.object(window, "log_once", lambda *a: None)
        quiet.start()
        self.addCleanup(quiet.stop)

    def use_zone(self, name):
        for folder in zoneinfo.TZPATH:
            if os.path.isfile(os.path.join(folder, name)):
                shutil.copyfile(os.path.join(folder, name), self.root + "/etc/localtime")
                return
        self.skipTest("this computer has no time zone files")

    def make(self, jobs=(), **table):
        table.setdefault("hermes", self.home + "/hermes")
        table.setdefault("t3", self.home + "/t3")
        watch = config.check_watch({"restart_window": table, "jobs": list(jobs)})
        win = window.Window(watch["restart_window"], watch, self.store, Root(self.root), run=self.systemd)
        self.now = NOW
        win.clock = lambda: self.now
        win.mono = win.up = lambda: UP + self.now - NOW
        win.has_user = True
        return win

    def source(self, view, key):
        return next(s for s in view["sources"] if s["key"] == key)

    def looked(self, win=None, **table):
        win = win or self.make(**table)
        win.look()
        return win.view()

    def file(self, path, text, mode=0o644):
        write(self.root, path, text)
        os.chmod(self.root + path, mode)

    def unreadable(self, path):
        if os.getuid() == 0:
            self.skipTest("root can read everything")
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, 0o700)


# ------------------------------------------------------------------ cron expressions and clock changes

class CronTests(unittest.TestCase):
    def starts(self, expr, after, until, zone=UTC, **how):
        runs, cut = window.Cron.parse(expr, **how).runs([zone], at(after, zone), at(until, zone))
        self.assertFalse(cut)
        return [datetime.datetime.fromtimestamp(a, zone).strftime("%d %H:%M") for a, _b in runs]

    def test_lists_ranges_steps_and_names(self):
        day = ("2026-12-18T00:00:00", "2026-12-19T00:00:00")
        self.assertEqual(self.starts("0 1,4,22 * * *", *day), ["18 01:00", "18 04:00", "18 22:00"])
        self.assertEqual(self.starts("30 9-11 * * *", *day), ["18 09:30", "18 10:30", "18 11:30"])
        self.assertEqual(self.starts("*/20 5 * * *", *day), ["18 05:00", "18 05:20", "18 05:40"])
        self.assertEqual(self.starts("5-45/20 5 * * *", *day), ["18 05:05", "18 05:25", "18 05:45"])
        self.assertEqual(self.starts("40/10 5 * * *", *day), ["18 05:40", "18 05:50"])
        self.assertEqual(self.starts("0 6 * DEC Fri", *day), ["18 06:00"])
        self.assertEqual(self.starts("0 6 * jan-nov *", *day), [])
        self.assertEqual(self.starts("@daily", "2026-12-17T12:00:00", "2026-12-19T12:00:00"), ["18 00:00", "19 00:00"])

    def test_sunday_is_0_and_7_and_a_range_may_go_round(self):
        week = ("2026-12-14T00:00:00", "2026-12-21T00:00:00")         # Monday to Sunday the 20th
        self.assertEqual(self.starts("0 5 * * 0", *week), ["20 05:00"])
        self.assertEqual(self.starts("0 5 * * 7", *week), ["20 05:00"])
        self.assertEqual(self.starts("0 5 * * 5-7", *week), ["18 05:00", "19 05:00", "20 05:00"])
        self.assertEqual(self.starts("0 5 * * sat-mon", *week), ["14 05:00", "19 05:00", "20 05:00"])

    def test_day_of_month_with_day_of_week_means_either(self):
        week = ("2026-12-14T00:00:00", "2026-12-21T00:00:00")
        self.assertEqual(self.starts("0 5 16 * fri", *week), ["16 05:00", "18 05:00"])
        self.assertEqual(self.starts("0 5 16 * *", *week), ["16 05:00"])
        self.assertEqual(self.starts("0 5 * * fri", *week), ["18 05:00"])
        # a step over every day: cron takes both fields together, croniter either of them
        self.assertEqual(self.starts("0 5 */2 * fri", *week), [])
        self.assertEqual(self.starts("0 5 */2 * fri", *week, vixie=False),
                         ["15 05:00", "17 05:00", "18 05:00", "19 05:00"])

    def test_what_is_not_understood_is_refused(self):
        for bad in ("", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *",
                    "* * * * 8", "*/0 * * * *", "0~30 * * * *", "0 0 L * *", "0 0 * * fri#2", "a * * * *",
                    "30-10 * * * *", "* * * * xyz", "@every 5m", "1,,2 * * * *", "*-5 * * * *", None, 7, "1" * 300):
            self.assertIsNone(window.Cron.parse(bad), bad)

    def test_a_range_of_one(self):
        self.assertEqual(self.starts("0 5-5 18-18 * *", "2026-12-18T00:00:00", "2026-12-19T00:00:00"), ["18 05:00"])
        self.assertIsNone(window.Cron.parse("0 5 * 6-6 *", vixie=False))         # croniter takes it for every month
        self.assertIsNotNone(window.Cron.parse("5 1-11 6-16 * *", vixie=False))

    def test_the_spring_change_the_hour_that_never_comes(self):
        # 2027-03-14 in New York: 02:00 becomes 03:00. A job at 02:30 runs at the change, an hour later, or not.
        runs, _cut = window.Cron.parse("30 2 * * *").runs([NEW_YORK], at("2027-03-13T12:00:00"), at("2027-03-15T12:00:00"))
        self.assertEqual(runs[0], (at("2027-03-14T03:00:00"), at("2027-03-14T03:30:00")))
        self.assertEqual(runs[1], (at("2027-03-15T02:30:00"),) * 2)
        runs, _cut = window.Cron.parse("0 9 * * *").runs([NEW_YORK], at("2027-03-13T12:00:00"), at("2027-03-14T12:00:00"))
        self.assertEqual(runs[0][0] - at("2027-03-13T09:00:00"), 23 * HOUR)

    def test_the_autumn_change_the_hour_that_comes_twice(self):
        # 2027-11-07 in New York: 02:00 becomes 01:00 again. Both count.
        runs, _cut = window.Cron.parse("30 1 * * *").runs([NEW_YORK], at("2027-11-06T12:00:00"), at("2027-11-07T12:00:00"))
        self.assertEqual([a for a, _b in runs], [at("2027-11-07T01:30:00", fold=0), at("2027-11-07T01:30:00", fold=1)])
        self.assertEqual(runs[1][0] - runs[0][0], HOUR)
        runs, _cut = window.Cron.parse("0 9 * * *").runs([NEW_YORK], at("2027-11-06T12:00:00"), at("2027-11-07T12:00:00"))
        self.assertEqual(runs[0][0] - at("2027-11-06T09:00:00"), 25 * HOUR)

    def test_a_change_of_half_an_hour(self):
        lord_howe = zoneinfo.ZoneInfo("Australia/Lord_Howe")
        runs, _cut = window.Cron.parse("15 2 * * *").runs([lord_howe], at("2026-10-03T12:00:00", lord_howe),
                                                          at("2026-10-04T12:00:00", lord_howe))
        self.assertEqual(runs, [(at("2026-10-04T02:30:00", lord_howe), at("2026-10-04T02:45:00", lord_howe))])

    def test_the_number_of_starts_is_bounded(self):
        runs, cut = window.Cron.parse("* * * * *").runs([UTC], NOW, NOW + 48 * HOUR)
        self.assertTrue(cut)
        self.assertLessEqual(len(runs), window.MAX_RUNS + 1)

    def test_often(self):
        def often(expr):
            runs, cut = window.Cron.parse(expr).runs([NEW_YORK], NOW, NOW + 48 * HOUR)
            return window.is_often([a for a, _b in runs], cut)
        for expr in ("* * * * *", "*/15 * * * *", "*/30 * * * *", "0,30 * * * *", "*/15 7-21 * * *"):
            self.assertTrue(often(expr), expr)
        for expr in ("0 * * * *", "*/31 3 * * *", "0,10,20 3 * * *", "*/15 3 * * *", "0 3 * * *", "0 5 1 1 *"):
            self.assertFalse(often(expr), expr)


# ------------------------------------------------------------------ the gap

class FirstBeforeTests(unittest.TestCase):
    def test_the_first_run_still_ahead_of_the_window(self):
        def block(start, end, label):
            return (NOW + start * MIN - window.LEAD_S, NOW + end * MIN, NOW + start * MIN, label, "system")
        blocks = [block(40, 45, "second"), block(-3, 12, "runs already"), block(10, 15, "first"), block(120, 130, "after")]
        self.assertEqual(window.first_before(blocks, NOW, NOW + 45 * MIN),
                         {"label": "first", "source": "system", "ts": NOW + 10 * MIN})
        self.assertIsNone(window.first_before(blocks[1:2] + blocks[3:], NOW, NOW + 12 * MIN))
        self.assertIsNone(window.first_before([], NOW, NOW + 5 * MIN))


class FindTests(unittest.TestCase):
    def find(self, runs, busy=(), minutes=30):
        """`runs` in minutes from now: (begin, end)."""
        blocks = [(NOW + a * MIN, NOW + b * MIN, NOW + a * MIN + 300, "job%d" % i, "system")
                  for i, (a, b) in enumerate(runs)]
        state, start, end, after = window.find(blocks, [("x", "system", u) for u in busy], NOW, minutes)
        rel = lambda t: None if t is None else (t - NOW) / MIN      # noqa: E731
        return state, rel(start), rel(end), after and after["label"]

    def test_open_now(self):
        self.assertEqual(self.find([(30, 40)]), ("now", 0, 30, "job0"))
        self.assertEqual(self.find([]), ("now", 0, None, None))

    def test_too_short_goes_on_to_the_next_gap(self):
        self.assertEqual(self.find([(29.9, 40), (60, 65), (95, 100)]), ("later", 65, 95, "job2"))
        self.assertEqual(self.find([(29.9, 40), (60, 65)], minutes=20), ("now", 0, 29.9, "job0"))

    def test_overlaps_are_one_block(self):
        self.assertEqual(self.find([(-5, 100), (10, 20), (90, 120), (160, 170)]), ("later", 120, 160, "job3"))

    def test_the_order_does_not_matter(self):
        self.assertEqual(self.find([(160, 170), (90, 120), (-5, 100)]), ("later", 120, 160, "job0"))

    def test_what_runs_now_counts(self):
        self.assertEqual(self.find([(60, 70)], [NOW + 6 * MIN]), ("later", 6, 60, "job0"))
        self.assertEqual(self.find([(60, 70)], [None]), ("later", 10, 60, "job0"))
        self.assertEqual(self.find([(35, 45)], [None]), ("later", 45, None, None))

    def test_the_edge_of_48_hours(self):
        edge = 48 * 60
        self.assertEqual(self.find([(0, edge - 10)]), ("later", edge - 10, None, None))         # it starts inside
        self.assertEqual(self.find([(0, edge - 10), (edge + 25, edge + 30)]), ("later", edge - 10, None, None))
        self.assertEqual(self.find([(0, edge - 10), (edge + 5, edge + 30)]), ("none", None, None, None))
        self.assertEqual(self.find([(0, edge)]), ("none", None, None, None))
        self.assertEqual(self.find([(edge - 1, edge)]), ("now", 0, edge - 1, "job0"))
        self.assertEqual(self.find([(edge, edge + 5)]), ("now", 0, None, None))

    def test_no_gap_at_all(self):
        self.assertEqual(self.find([(i * 30, i * 30 + 5) for i in range(100)]), ("none", None, None, None))


# ------------------------------------------------------------------ systemd

class SystemdTests(Case):
    def daily(self, name="backup", hour=3, **more):
        start = at("2026-12-19T%02d:00:00" % hour)
        expr = "*-*-* %02d:00:00" % hour
        self.systemd.timer(name, calendar=[(expr, start)], next_ts=more.pop("next_ts", start), **more)
        return start

    def blocks(self, win, key="system"):
        look = window.Look(key, key)
        getattr(win, "_" + key)(look, self.now)
        return sorted((b[0], b[1]) for b in look.blocks)

    def test_the_words_of_systemd(self):
        self.assertEqual(window.parse_calendar(CALENDAR_TEXT), {
            "Mon..Fri *-*-* 10:00": [NOW, NOW + 3 * DAY], "Mon..Fri *-*-* 10:00:00": [NOW, NOW + 3 * DAY],
            "2020-01-01 00:00:00": []})
        utc = "Normalized form: *-*-* 10:00:00\n    Next elapse: Fri 2026-12-18 10:00:00 UTC\n       From now: 3min left\n"
        self.assertEqual(window.parse_calendar(utc), {"*-*-* 10:00:00": [at("2026-12-18T10:00:00", UTC)]})
        odd = "Normalized form: x\n    Next elapse: Vendredi 18 EST\n   Iteration #2: Fri 2026-12-18 10:00:00 UTC\n"
        self.assertEqual(window.parse_calendar(odd), {})
        self.assertEqual(window.parse_calendar("Normalized form: x\n    Next elapse: some day\n"), {})
        self.assertEqual(window.parse_calendar("Failed to parse"), {})
        for text, seconds in (("1d 5min 5.5s", DAY + 305.5), ("0", 0.0), ("12h", 12 * HOUR), ("1month 2w", 2629800 + 14 * DAY),
                              ("500ms", 0.5), ("250us", 0.00025), ("", None), ("infinity", None), ("5 parsecs", None)):
            self.assertEqual(window.span(text), seconds, text)

    def test_a_timer_ends_the_window(self):
        start = self.daily()
        view = self.looked()
        self.assertEqual((view["state"], view["start"], view["end"]), ("now", NOW, start - 300))
        self.assertEqual(view["next"], {"label": "Job backup", "source": "system", "ts": start})
        self.assertTrue(view["complete"])
        self.assertEqual(self.source(view, "system"), {"key": "system", "label": "System timers", "state": "ok",
                                                       "jobs": 1, "frequent": 0, "say": None})

    def test_every_start_in_48_hours_is_worked_out(self):
        self.systemd.timer("sync", calendar=[("*-*-* 00/4:00:00", NOW + 2 * HOUR)], next_ts=NOW + 2 * HOUR)
        found = self.blocks(self.prepared())
        self.assertEqual([a + 300 for a, _b in found], [NOW + h * HOUR for h in range(2, 49, 4)])

    def prepared(self, **table):
        win = self.make(**table)
        win.zones.look()
        win._load_took()
        win.limit = NOW + 48 * HOUR + 35 * MIN
        return win

    def test_later_starts_are_as_wide_as_the_random_delay(self):
        base = at("2026-12-19T03:00:00")
        self.daily(next_ts=base + 700, delay="20min")
        found = self.blocks(self.prepared())
        # the next one is systemd's own and has the delay in it; the accuracy of a minute comes on top
        self.assertEqual(found[0], (base + 700 - 300, base + 700 + 60 + window.GUESS_S))
        self.assertEqual(found[1], (base + DAY - 300, base + DAY + 21 * MIN + window.GUESS_S))

    def test_a_delay_as_long_as_the_interval_plans_only_the_next_start(self):
        self.systemd.timer("apt-daily", calendar=[("*-*-* *:00:00", NOW)], next_ts=NOW + 46 * MIN, delay="1h")
        win = self.prepared()
        self.assertEqual([a + 300 for a, _b in self.blocks(win)], [NOW + 46 * MIN])
        view = self.looked()
        self.assertEqual((view["state"], view["end"]), ("now", NOW + 41 * MIN))       # and that one always counts
        self.assertEqual(self.source(view, "system")["jobs"], 1)

    def test_a_timer_that_is_off_is_not_planned(self):
        self.daily(active="inactive", sub="dead")
        view = self.looked()
        self.assertEqual((view["state"], view["end"], self.source(view, "system")["jobs"]), ("now", None, 0))

    def test_frequent_timers_do_not_count(self):
        self.systemd.timer("check", calendar=[("*-*-* *:00/10:00", NOW + 600)], next_ts=NOW + 600)
        self.systemd.timer("beat", monotonic=[("OnUnitActiveUSec", "15min", "0")], next_mono="5d 5min")
        self.systemd.timer("minute", calendar=[("*-*-* *:*:00", NOW + 60)], next_ts=NOW + 60)
        view = self.looked()
        self.assertEqual((view["state"], view["end"]), ("now", None))
        self.assertEqual((self.source(view, "system")["jobs"], self.source(view, "system")["frequent"]), (0, 3))
        self.assertEqual(self.source(view, "system")["state"], "ok")

    def test_a_frequent_job_is_busy_while_it_runs(self):
        self.systemd.timer("check", calendar=[("*-*-* *:00/10:00", NOW)], next_ts=NOW, sub="running", service_props={
            "ActiveState": "activating", "SubState": "start",
            "InactiveExitTimestampMonotonic": "%d" % ((UP - 60) * 1e6)})
        view = self.looked()
        self.assertEqual(view["busy"], [{"label": "Job check", "source": "system", "until": NOW - 60 + window.GUESS_S}])
        self.assertEqual((view["state"], view["start"], view["end"]), ("later", NOW + 540, None))

    def test_monotonic_timers_repeat_and_the_doubt_adds_up(self):
        self.systemd.timer("clean", monotonic=[("OnUnitActiveUSec", "1d", "5d 2h"), ("OnStartupUSec", "5min", "5min 2s")],
                           next_mono="5d 2h")
        found = self.blocks(self.prepared())
        first = NOW + 2 * HOUR
        self.assertEqual(found, [(first - 300, first + 60 + 600), (first + DAY - 300, first + DAY + 120 + 600)])

    def test_a_timer_after_boot_only_comes_once(self):
        self.systemd.timer("once", monotonic=[("OnBootUSec", "6d", "6d")], next_mono="6d")
        self.assertEqual([a + 300 for a, _b in self.blocks(self.prepared())], [NOW + DAY])

    def test_while_its_service_runs_the_old_next_start_is_not_used(self):
        self.systemd.timer("sync", calendar=[("*-*-* 00/4:00:00", NOW - 2 * HOUR)], next_ts=NOW - 2 * HOUR, sub="running")
        self.assertEqual(self.blocks(self.prepared())[0][0] + 300, NOW + 2 * HOUR)

    def test_the_guess_comes_from_the_last_runs_and_is_remembered(self):
        start = self.daily()
        self.systemd.ran("backup.service", took=1020, ended_ago=7 * HOUR)
        self.assertEqual(self.blocks(self.prepared())[0], (start - 300, start + 60 + 1020 * 1.5 + 60))
        self.assertEqual(self.store.get("window")["took"], {"system:backup.service": {"end": NOW - 7 * HOUR, "s": [1020.0]}})
        # after a restart systemd has forgotten the run, Nadi has not
        self.systemd.service("backup.service")
        self.assertEqual(self.blocks(self.prepared())[0][1], start + 60 + 1590)
        # a short run later: the longest of the last ones counts, and a run is kept once
        self.systemd.ran("backup.service", took=5, ended_ago=HOUR)
        win = self.prepared()
        self.blocks(win)
        self.assertEqual(self.blocks(win)[0][1], start + 60 + 1590)
        self.assertEqual(self.store.get("window")["took"]["system:backup.service"]["s"], [1020.0, 5.0])

    def test_a_damaged_memory_is_dropped(self):
        for bad in ("x", {"took": 3}, {"took": {"a": 1, "b": {"end": "x", "s": [1]}, "c": {"end": 1, "s": ["x"]}}}):
            self.store.set("window", bad)
            win = self.make()
            win._load_took()
            self.assertEqual(win.took, {})

    def test_the_guess(self):
        self.assertEqual(window.guess_s([]), 600)
        self.assertEqual(window.guess_s([2]), 120)
        self.assertEqual(window.guess_s([100, 1000, 10]), 1560)
        self.assertEqual(window.guess_s([80000]), 12 * HOUR)

    def test_a_run_longer_than_ever_has_no_end(self):
        self.daily(service_props={"ActiveState": "activating", "InactiveExitTimestampMonotonic": "%d" % ((UP - 900) * 1e6)})
        view = self.looked()
        self.assertEqual(view["busy"][0]["until"], None)
        self.assertEqual((view["state"], view["start"]), ("later", NOW + 600))

    def test_a_service_that_stays_is_no_job(self):
        long_ago = "%d" % ((UP - 4 * DAY) * 1e6)
        self.daily("a", service_props={"Type": "simple", "ActiveState": "active", "SubState": "running",
                                       "InactiveExitTimestampMonotonic": long_ago})
        self.daily("b", service_props={"ActiveState": "active", "SubState": "exited",
                                       "InactiveExitTimestampMonotonic": long_ago})
        self.assertEqual(self.looked()["busy"], [])

    def test_a_long_run_of_a_service_that_is_no_one_shot_is_a_doubt(self):
        self.daily("a", service_props={"Type": "simple", "ActiveState": "active", "SubState": "running",
                                       "InactiveExitTimestampMonotonic": "%d" % ((UP - 7 * HOUR) * 1e6)})
        view = self.looked()
        self.assertEqual((self.source(view, "system")["state"], view["complete"]), ("partial", False))
        self.assertEqual(self.source(view, "system")["say"],
                         "Job a has run for more than 6 hours. Nadi cannot tell whether it is a job.")
        self.assertTrue(self.looked(ignore=["a"])["complete"])
        self.daily("a", service_props={"ActiveState": "activating",             # a one-shot is a job, however long
                                       "InactiveExitTimestampMonotonic": "%d" % ((UP - 7 * HOUR) * 1e6)})
        view = self.looked()
        self.assertEqual((len(view["busy"]), view["complete"]), (1, True))

    def test_a_next_start_that_cannot_be_read(self):
        start = self.daily(delay="12h")
        props = dict(self.systemd.units["system"]["backup.timer"], NextElapseUSecRealtime="Sat 03:00")
        self.systemd.units["system"]["backup.timer"] = list(props.items())
        view = self.looked()
        self.assertEqual((view["end"], self.source(view, "system")["state"]), (start - 300, "partial"))
        for odd in ({"TimersCalendar": "every night"}, {"TimersMonotonic": "later"}):
            self.systemd.units["system"]["backup.timer"] = list(dict(props, **odd).items())
            self.assertEqual(self.source(self.looked(), "system")["state"], "partial", odd)
        self.systemd.units["system"].clear()
        self.systemd.timer("sync", monotonic=[("OnUnitActiveUSec", "1d", "soon")], next_mono="soon")
        self.assertEqual(self.source(self.looked(), "system")["state"], "partial")
        self.systemd.timer("sync", monotonic=[("OnUnitActiveUSec", "1d", "infinity")], next_mono="infinity")
        self.assertEqual(self.source(self.looked(), "system")["state"], "ok")   # its service never ran: no next start

    def test_a_timer_that_wakes_the_computer_after_the_computer_slept(self):
        # systemd gives the next start on the monotonic clock, which stood still for these 3 hours
        self.systemd.timer("sync", monotonic=[("OnUnitActiveUSec", "1d", "5d 2h")], next_mono="5d 2h", WakeSystem="yes")
        win = self.make()
        win.up = lambda: UP + 3 * HOUR
        self.assertEqual(self.looked(win)["next"]["ts"], NOW + 2 * HOUR)

    def test_systemctl_does_not_answer(self):
        self.daily()
        self.systemd.dead = {"system"}
        view = self.looked()
        self.assertEqual(self.source(view, "system")["state"], "unread")
        self.assertEqual(self.source(view, "system")["say"], "The system timers could not be read.")
        self.assertFalse(view["complete"])

    def test_systemctl_answers_in_part(self):
        self.daily()
        self.systemd.failed = {"backup.service": "Failed to get properties: Connection timed out"}
        view = self.looked()
        self.assertEqual((self.source(view, "system")["state"], view["complete"]), ("partial", False))
        self.assertEqual(self.source(view, "system")["say"], "Not all of the system timers could be read.")
        self.assertEqual(self.source(view, "system")["jobs"], 1)                # what was read still counts
        # a unit Nadi asks for and needs is no "optional" one, also when it is not there
        self.systemd.failed = {"backup.service": "Unit backup.service could not be found."}
        self.assertEqual(self.source(self.looked(), "system")["state"], "partial")

    def test_an_optional_unit_that_is_not_there_is_no_failure(self):
        self.daily()
        self.systemd.failed = {"crond.service": "Unit crond.service could not be found.",
                               "cronie.service": "Failed to get properties: Unit cronie.service not found."}
        view = self.looked()
        self.assertEqual((self.source(view, "system")["state"], view["complete"]), ("ok", True))
        self.systemd.failed["cron.service"] = "Failed to get properties: Access denied"
        self.file("/etc/cron.d/mine", "0 2 * * * root /bin/a\n")
        view = self.looked()
        self.assertEqual(self.source(view, "system")["state"], "partial")
        self.assertEqual(self.source(view, "cron")["jobs"], 1)                  # cron may be there: its lines count

    def test_a_service_missing_from_the_answer(self):
        self.daily()
        self.systemd.units["system"]["backup.service"] = [("Id", "")]
        self.assertEqual(self.source(self.looked(), "system")["state"], "partial")

    def test_no_user_manager_is_absent(self):
        win = self.make()
        win.has_user = False
        view = self.looked(win)
        self.assertEqual(self.source(view, "user")["state"], "absent")
        self.assertTrue(view["complete"])

    def test_without_systemd_analyze_only_the_next_start_is_known(self):
        start = self.daily()
        self.systemd.dead = {"analyze"}
        view = self.looked()
        self.assertEqual(view["end"], start - 300)
        self.assertEqual((self.source(view, "system")["state"], view["complete"]), ("partial", False))
        self.assertEqual(self.source(view, "system")["say"], "Nadi knows only the next start of one timer.")

    def analyzed(self):
        return sum(c[0] == "systemd-analyze" for c in self.systemd.calls)

    def later(self, win, seconds, jump=0):
        self.now += seconds
        self.systemd.now = self.now
        if jump:
            win.mono = win.up = lambda: UP + self.now - NOW - jump
        win.look()

    def test_the_calendar_is_asked_once_and_again_after_a_change(self):
        self.daily()
        win = self.make()
        win.look()
        self.assertEqual(self.analyzed(), 1)
        self.later(win, 120)
        self.assertEqual(self.analyzed(), 1)
        self.later(win, HOUR, jump=HOUR)                        # the clock jumped
        self.assertEqual(self.analyzed(), 2)
        self.use_zone("Europe/Berlin")
        self.later(win, 120)
        self.assertEqual(self.analyzed(), 3)
        self.daily(hour=4)                                      # another time in the timer
        self.later(win, 120)
        self.assertEqual(self.analyzed(), 4)

    def test_one_call_for_each_manager_once_the_services_are_known(self):
        self.daily()
        win = self.make()
        win.look()
        self.systemd.calls.clear()
        self.later(win, 120)
        self.assertEqual([c[0] for c in self.systemd.calls], ["systemctl", "systemctl"])

    def test_labels_and_ignore(self):
        self.daily("backup")
        self.daily("other", hour=2, service="real.service")
        job = {"key": "b", "label": "Nightly backup", "unit": "backup", "scope": "system"}
        for name in ("other", "other.timer", "real.service"):
            view = self.looked(self.make(jobs=[job], ignore=[name]))
            self.assertEqual(view["next"]["label"], "Nightly backup")
            self.assertEqual(self.source(view, "system")["jobs"], 1)
        self.daily("backup", service_props={"Description": "a\tb\x1b[31m\u202e" + "x" * 200})
        label = self.looked(self.make(ignore=["other"]))["next"]["label"]
        self.assertTrue(label.isprintable() and len(label) <= 60, label)

    def test_user_timers_are_a_source_of_their_own(self):
        start = self.daily(scope="user")
        view = self.looked()
        self.assertEqual((view["next"]["source"], view["next"]["ts"]), ("user", start))


# ------------------------------------------------------------------ the server's zone

class ZoneTests(Case):
    def setUp(self):
        super().setUp()
        self.systemd.service("cron.service", Type="simple", ActiveState="active", SubState="running")
        self.file("/proc/100/stat", "100 (cron) S 1 %s 0 0" % " ".join(["0"] * 17))
        self.file("/sys/fs/cgroup/system.slice/cron.service/cgroup.procs", "100\n")
        self.file("/etc/cron.d/mine", "0 2 * * * root /bin/a\n")
        self.say = "The server's time zone could not be read."

    def test_missing_is_utc_for_every_program(self):
        os.unlink(self.root + "/etc/localtime")
        view = self.looked()
        self.assertEqual((view["complete"], view["next"]["ts"]), (True, at("2026-12-19T02:00:00", UTC)))

    def test_there_and_not_readable_is_a_doubt(self):
        path = self.root + "/etc/localtime"
        with open(path, "wb") as fh:
            fh.write(b"TZif2")                                          # cut off
        self.assertEqual(self.source(self.looked(), "cron")["say"], self.say)
        with open(path, "w") as fh:
            fh.write("Mars/Base")
        self.assertEqual(self.source(self.looked(), "cron")["say"], self.say)
        os.unlink(path)
        os.symlink("../usr/share/zoneinfo/Mars/Base", path)
        self.assertEqual(self.source(self.looked(), "cron")["state"], "partial")
        os.unlink(path)
        self.use_zone("America/New_York")
        self.unreadable(path)
        view = self.looked()
        self.assertEqual((self.source(view, "cron")["say"], view["complete"]), (self.say, False))
        self.assertEqual(self.source(view, "system")["state"], "ok")    # systemd works its starts out itself

    def test_the_last_known_zone_stays_until_it_can_be_read_again(self):
        path = self.root + "/etc/localtime"
        win = self.make()
        win.look()
        os.unlink(path)
        write(self.root, "/etc/localtime", "nonsense")
        view = self.looked(win)
        self.assertEqual((view["next"]["ts"], view["complete"]), (at("2026-12-19T02:00:00"), False))
        os.unlink(path)
        self.use_zone("Europe/Berlin")
        view = self.looked(win)
        self.assertEqual((view["next"]["ts"], view["complete"]),
                         (at("2026-12-19T02:00:00", zoneinfo.ZoneInfo("Europe/Berlin")), True))

    def test_the_other_sources_that_need_it(self):
        self.file("/etc/localtime", "nonsense")
        os.makedirs(self.home + "/hermes/cron")
        with open(self.home + "/hermes/cron/jobs.json", "w") as fh:
            json.dump({"jobs": [{"id": "a", "schedule": {"kind": "once"}, "next_run_at": "2026-12-19T09:00:00"}]}, fh)
        self.file("/etc/apt/apt.conf.d/50unattended-upgrades", UpdatesTests.CONF)
        self.file("/run/reboot-required", "")
        view = self.looked()
        for key in ("hermes", "updates"):
            self.assertEqual(self.source(view, key)["state"], "partial", key)
        self.assertEqual(self.source(view, "updates")["say"], self.say)


# ------------------------------------------------------------------ cron

CRONTAB = """# m h dom mon dow user command
SHELL=/bin/sh
PATH=/usr/sbin:/usr/bin
17 *	* * *	root	cd / && run-parts --report /etc/cron.hourly
25 6	* * *	root	test -x /usr/sbin/anacron || { cd / && run-parts --report /etc/cron.daily; }
47 6	* * 7	root	test -x /usr/sbin/anacron || { cd / && run-parts --report /etc/cron.weekly; }
52 6	1 * *	root	test -x /usr/sbin/anacron || { cd / && run-parts --report /etc/cron.monthly; }
"""
LEAVES = "#!/bin/sh\nset -e\n# Skip if systemd is running.\nif [ -d /run/systemd/system ]; then\n  # a timer does it\n  exit 0\nfi\nwork\n"


class CronSourceTests(Case):
    def setUp(self):
        super().setUp()
        self.systemd.service("cron.service", Type="simple", ActiveState="active", SubState="running")
        self.file("/etc/debian_version", "forky/sid\n")
        self.file("/etc/crontab", CRONTAB)
        for name in ("cron.d", "cron.hourly", "cron.daily", "cron.weekly", "cron.monthly"):
            os.makedirs(self.root + "/etc/" + name)
            self.file("/etc/%s/.placeholder" % name, "")
        os.makedirs(self.root + "/run/systemd/system")
        self.spool = self.root + "/var/spool/cron/crontabs"
        os.makedirs(self.spool)
        self.age(self.spool, 1000)
        self.cron(1)

    def age(self, path, mtime):
        os.utime(path, (mtime, mtime))
        os.utime(os.path.dirname(path), (1000, 1000))

    def cron(self, n, age=60, main_age=4 * DAY):
        """cron and `n` - 1 copies of itself, each with the shell of a job."""
        self.processes([(100, "cron", 1, main_age)] + [row for i in range(1, n) for row in (
            (100 + i, "cron", 100, age), (200 + i, "sh", 100 + i, age))])

    def processes(self, rows, state="S"):
        """Rows of (pid, name, parent, age) in cron's cgroup."""
        for pid, name, parent, age in rows:
            self.file("/proc/%d/stat" % pid, "%d (%s) %s %d %s %d 0" % (
                pid, name, state if pid != 100 else "S", parent, " ".join(["0"] * 17),
                int((UP - age) * os.sysconf("SC_CLK_TCK"))))
        self.file("/sys/fs/cgroup/system.slice/cron.service/cgroup.procs", "".join("%d\n" % r[0] for r in rows))

    def cronlook(self, **table):
        view = self.looked(**table)
        return self.source(view, "cron"), view

    def test_a_stock_server_plans_nothing_and_is_complete(self):
        self.file("/etc/cron.daily/logrotate", LEAVES, 0o755)
        self.file("/etc/cron.daily/off", "#!/bin/sh\nwork\n", 0o644)                 # not executable
        self.file("/etc/cron.daily/old.dpkg-old", "#!/bin/sh\nwork\n", 0o755)        # run-parts passes it by
        self.file("/etc/cron.d/e2scrub_all", "30 3 * * 0 root test -e /run/systemd/system || SERVICE_MODE=1 /usr/libexec/x\n"
                                             "10 3 * * * root test -e /run/systemd/system || SERVICE_MODE=1 /sbin/x -A -r\n")
        source, view = self.cronlook()
        self.assertEqual((source["state"], source["jobs"], source["say"]), ("ok", 0, None))
        self.assertTrue(view["complete"])

    def test_a_script_that_works_makes_its_line_a_job(self):
        self.file("/etc/cron.daily/apport", "#!/bin/sh -e\nfind /var/crash -delete\n", 0o755)
        source, view = self.cronlook()
        self.assertEqual(source["jobs"], 1)
        self.assertEqual(view["next"], {"label": "A cron job", "source": "cron", "ts": at("2026-12-19T06:25:00")})
        self.file("/usr/sbin/anacron", "", 0o755)                   # then anacron does the folder
        self.assertEqual(self.cronlook()[0]["jobs"], 0)

    def test_the_guards(self):
        root = Root(self.root)
        self.file("/usr/bin/there", "", 0o755)
        self.file("/usr/bin/data", "", 0o644)
        for command, nothing in (
                ("test -x /usr/bin/there || work", True), ("test -x /usr/bin/data || work", False),
                ("[ -x /usr/bin/there ] || work", True), ("[ -x /usr/bin/gone ] && work", True),
                ("[ -x /usr/bin/there ] && work", False), ("test ! -e /usr/bin/gone || work", True),
                ("test -e /usr/bin/data || work; more", False), ("[ -x /usr/bin/gone ] && work || more", False),
                ("[ -x /usr/bin/gone ] && work && more", True), ("test -x /usr/bin/there || { a; b; }", True),
                ("if [ ! -d /run/systemd/system ]; then work; fi", True),
                ("if [ -d /run/systemd/system ]; then work; fi", False),
                ("if [ ! -d /run/systemd/system ]; then work; else more; fi", False),
                ("[ -x /usr/bin/there ] && if [ ! -d /run/systemd/system ]; then work >/dev/null; fi", True),
                ("[ -x /usr/bin/gone ] && if [ ! -d /run/systemd/system ]; then work >/dev/null; fi", True),
                # a guard covers its own command and no more
                ("if [ -x /usr/bin/gone ]; then a; fi; if [ -x /usr/bin/there ]; then b; fi", False),
                ("if [ -x /usr/bin/gone ]; then a; fi; b", False), ("if [ -x /usr/bin/gone ]; then a; fi && b", False),
                ("if [ -x /usr/bin/gone ]; then a; fi || b; fi", False), ("if [ -x /usr/bin/gone ]; then a; fi\nb; fi", False),
                ("if [ -x /usr/bin/gone ]; then a; elif b; then c; fi", False),
                ("if [ -x /usr/bin/gone ]; then a; b; fi;", True),
                ("[ -x /usr/bin/gone ] && if [ -d /run/systemd/system ]; then a; fi; if b; then c; fi", False),
                ("[ -x /usr/bin/gone ] && { a; }; { b; }", False), ("[ -x /usr/bin/gone ] && { a; } || { b; }", False),
                ("[ -x /usr/bin/gone ] && { a; }; echo }", False), ("[ -x /usr/bin/gone ] && { a; b; }", True),
                ("[ -x /usr/bin/gone ] && work & more", False), ("[ -x /usr/bin/gone ] && work\nmore", False),
                ("[ -x /usr/bin/gone ] && work >/dev/null 2>&1", True), ("[ -x /usr/bin/gone ] && work &>/dev/null", True),
                ("test -x /usr/bin/there || work && more", False), ("test -x /usr/bin/there || work & more", False),
                ("test -x /usr/bin/there || work\nmore", False), ("test -x /usr/bin/there || work >/dev/null 2>&1", True),
                ("run-parts --regex=x /etc/cron.hourly", False),
                ("test -x $HOME/x || work", False), ("test -n /usr/bin/there || work", False),
                ("command -v x > /dev/null && work", False), ("run-parts /etc/cron.hourly", True),
                ("cd / && run-parts --report /etc/cron.hourly && work", False), ("work", False)):
            self.assertEqual(window.does_nothing(command, root), nothing, command)

    def test_a_script_is_read_for_the_systemd_guard(self):
        root = Root(self.root)
        for text, works in ((LEAVES, False), ("#!/bin/sh\n[ -d /run/systemd/system ] && exit 0\nwork\n", False),
                            ("#!/bin/sh\nif [ -d /run/systemd/system ]\nthen\n exit 0\nfi\n", False),
                            ("#!/bin/sh\nif [ -d /run/systemd/system ]; then\n work\n exit 0\nfi\n", True),
                            ("#!/bin/sh\nA=\"b c\"\nset -eu\n[ -x /usr/bin/x ] || exit 0\n"
                             "[ -d /run/systemd/system ] && exit 0\nwork\n", False),
                            ("#!/bin/sh\nif [ ! -d /run/systemd/system ]; then exit 0; fi\nwork\n", True),
                            ("#!/bin/sh\nwork\n[ -d /run/systemd/system ] && exit 0\n", True),
                            ("#!/bin/sh\nA=$(work)\n[ -d /run/systemd/system ] && exit 0\n", True),
                            ("#!/bin/sh\n# [ -d /run/systemd/system ] && exit 0\nwork\n", True),
                            ("#!/bin/sh\nif [ -n \"$A\" ] && [ -d /run/systemd/system ]; then exit 0; fi\nwork\n", True),
                            ("#!/bin/sh\nls /run/systemd/system\nexit 0\n", True)):
            self.file("/etc/cron.daily/one", text, 0o755)
            self.assertEqual(window._scripts("/etc/cron.daily", root), works, text)
        self.unreadable(self.root + "/etc/cron.daily/one")
        os.chmod(self.root + "/etc/cron.daily/one", 0o111)
        self.assertTrue(window._scripts("/etc/cron.daily", root))            # what cannot be read counts

    def test_the_lines_of_cron_d(self):
        self.file("/etc/cron.d/mine", 'MAILTO=""\n\n0 2 * * * asha /usr/bin/copy --all\n@reboot root /bin/x\n'
                                      "@daily root /bin/y\n-*/5 * * * * root /bin/z\n")
        self.file("/etc/cron.d/not.read", "0 1 * * * root /bin/no\n")
        source, view = self.cronlook()
        self.assertEqual((source["state"], source["jobs"], source["frequent"]), ("ok", 2, 1))
        self.assertEqual(view["next"]["ts"], at("2026-12-19T00:00:00"))
        self.assertNotIn("copy", json.dumps(view))

    def test_lines_that_are_not_understood(self):
        self.file("/etc/cron.d/odd", "0~30 2 * * * root /bin/a\n5 * *\n")
        source, view = self.cronlook()
        self.assertEqual((source["state"], source["say"]), ("partial", "2 lines with cron jobs could not be understood."))
        self.assertFalse(view["complete"])

    def test_a_zone_of_its_own_counts_twice(self):
        self.file("/etc/cron.d/zone", "CRON_TZ=UTC\n0 23 * * * root /bin/a\n")
        _source, view = self.cronlook()
        self.assertEqual(view["next"]["ts"], at("2026-12-18T23:00:00", UTC))
        win = self.make()
        self.file("/etc/cron.d/zone", "CRON_TZ=Mars/Base\n0 23 * * * root /bin/a\n")
        self.assertEqual(self.source(self.looked(win), "cron")["state"], "partial")

    def test_an_unreadable_file(self):
        self.file("/etc/cron.d/secret", "0 2 * * * root /bin/a\n")
        self.unreadable(self.root + "/etc/cron.d/secret")
        source, _view = self.cronlook()
        self.assertEqual((source["state"], source["say"]), ("partial", "A file with cron jobs could not be read."))

    def test_nobody_ever_saved_a_personal_crontab(self):
        self.unreadable(self.spool)                                     # as on a real server: no listing
        source, view = self.cronlook()
        self.assertEqual((source["state"], view["complete"]), ("ok", True))
        self.assertNotIn(["crontab", "-l"], self.systemd.calls)

    def test_somebody_may_have_a_personal_crontab(self):
        self.age(self.spool, 2000)
        self.unreadable(self.spool)
        source, view = self.cronlook()
        self.assertEqual((source["state"], view["complete"]), ("partial", False))
        self.assertIn("Only root can read personal crontabs", source["say"])
        source, view = self.cronlook(ignore=["personal-crontabs"])      # looked at by hand, as root
        self.assertEqual((source["state"], view["complete"]), ("ok", True))

    def test_the_own_crontab_where_it_can_be_asked(self):
        self.age(self.spool, 2000)
        self.unreadable(self.spool)
        self.systemd.crontab = (0, "0 2 * * * /home/asha/copy\n", "")
        win = self.make()
        for _ in range(2):
            view = self.looked(win)
        self.assertEqual((self.source(view, "cron")["jobs"], self.source(view, "cron")["state"]), (1, "partial"))
        self.assertEqual(self.systemd.calls.count(["crontab", "-l"]), 1)        # only again when one was saved

    def test_personal_crontabs_that_can_be_read(self):
        self.file("/var/spool/cron/crontabs/asha", "0 2 * * * /home/asha/copy\n")
        source, _view = self.cronlook()
        self.assertEqual((source["state"], source["jobs"]), ("ok", 1))

    def test_a_cron_job_that_runs(self):
        self.cron(3)
        _source, view = self.cronlook()
        self.assertEqual(view["busy"], [{"label": "A cron job", "source": "cron", "until": None}] * 2)
        self.assertEqual((view["state"], view["start"]), ("later", NOW + 600))
        self.cron(2, age=30 * HOUR)                     # cron waits for it: it counts, however long it takes
        self.assertEqual(len(self.cronlook()[1]["busy"]), 1)
        self.cron(1, main_age=HOUR)                     # cron itself is no job, also soon after the start
        self.assertEqual(self.cronlook()[1]["busy"], [])

    def busy(self, **table):
        return len(self.cronlook(**table)[1]["busy"])

    def test_what_an_reboot_line_started_is_a_program_that_stays(self):
        # NOW is 10:00:00, so cron began at 9:59:40, 4 days ago
        began = 4 * DAY + 20
        self.cron(2, age=began - 1, main_age=began)
        self.assertEqual(self.busy(), 1)                # no @reboot line: it is a job, however strange
        self.file("/etc/cron.d/mine", "@reboot asha /home/asha/app\n0 2 * * * root /bin/a\n")
        self.assertEqual(self.busy(), 0)
        self.cron(2, age=began - 40, main_age=began)    # it began later than cron: a job
        self.assertEqual(self.busy(), 1)
        self.cron(2, age=5 * HOUR - 1, main_age=5 * HOUR)
        self.assertEqual(self.busy(), 1)                # it may be a job that ends: 6 hours
        # cron was started again since, and systemd says which one is cron
        self.processes([(100, "cron", 1, HOUR), (90, "cron", 1, began - 1), (91, "app", 90, began - 1)])
        self.systemd.service("cron.service", Type="simple", ActiveState="active", SubState="running", MainPID="100")
        self.assertEqual(self.busy(), 0)
        # a line was due at the moment it began: nobody can tell, so it counts
        self.cron(2, age=4 * DAY - 1, main_age=4 * DAY + 5)
        self.assertEqual(self.busy(), 0)
        self.file("/etc/cron.d/more", "0 10 * * * root /bin/long\n")
        self.assertEqual(self.busy(), 1)

    def test_an_reboot_line_in_a_crontab_nadi_cannot_read(self):
        self.age(self.spool, 2000)
        self.unreadable(self.spool)
        self.cron(2, age=4 * DAY + 19, main_age=4 * DAY + 20)
        self.assertEqual(self.busy(), 0)
        self.assertEqual(self.busy(ignore=["personal-crontabs"]), 0)
        self.assertFalse(self.cronlook()[1]["complete"])

    def test_a_program_that_a_job_left_behind(self):
        main = (100, "cron", 1, 4 * DAY)
        self.processes([main, (300, "copy", 1, HOUR), (301, "gzip", 300, HOUR)])     # "copy &": cron does not wait
        self.assertEqual(self.busy(), 1)
        self.processes([main, (300, "app", 1, 7 * HOUR), (301, "app", 300, 60)])
        self.assertEqual(self.busy(), 0)                # it stays

    def test_the_processes_of_cron(self):
        self.processes([(100, "cron", 1, 4 * DAY), (101, "cron", 100, 50)], state="Z")
        self.assertEqual(self.busy(), 0)                # it has ended, and cron has not looked yet
        # systemd knows which one is cron: a job of the cron before it is older
        self.processes([(100, "cron", 1, HOUR), (90, "cron", 1, 9 * HOUR), (91, "sh", 90, 9 * HOUR)])
        self.systemd.service("cron.service", Type="simple", ActiveState="active", SubState="running", MainPID="100")
        self.assertEqual(self.busy(), 1)
        # with a session for each job, its copy is not in cron's cgroup
        self.processes([(102, "cron", 100, 60)])
        self.processes([(100, "cron", 1, HOUR)])
        self.file("/proc/100/task/100/children", "102 ")
        self.assertEqual(self.busy(), 1)
        self.file("/sys/fs/cgroup/system.slice/cron.service/cgroup.procs", "100\n" * (window.MAX_ROWS + 1))
        self.file("/etc/cron.d/mine", "0 2 * * * root /bin/a\n")
        self.assertEqual(self.cronlook()[0]["state"], "partial")

    def test_two_zones_half_an_hour_apart(self):
        self.use_zone("Asia/Kolkata")
        self.file("/etc/cron.d/zone", "CRON_TZ=UTC\n17 * * * * root /bin/a\n")
        source, view = self.cronlook()
        self.assertEqual((source["state"], source["jobs"], source["frequent"]), ("ok", 1, 0))
        self.assertEqual(view["state"], "none")         # it may come twice an hour: no 30 minutes are free
        self.file("/etc/cron.d/zone", "CRON_TZ=UTC\n*/10 * * * * root /bin/a\n")
        self.assertEqual(self.cronlook()[0]["frequent"], 1)

    def test_more_files_than_nadi_reads(self):
        for i in range(window.MAX_JOBS + 1):
            self.file("/etc/cron.d/a%03d" % i, "")
        source, view = self.cronlook()
        self.assertEqual((source["state"], view["complete"]), ("partial", False))
        self.assertEqual(source["say"], "There are more files with cron jobs than Nadi looks at.")

    def test_a_crontab_too_long_to_read_to_its_end(self):
        self.file("/etc/cron.d/long", "# x\n" * 100 + "0 2 * * * root /bin/a\n")
        with mock.patch.object(window, "MAX_TEXT", 300):
            self.assertEqual(self.cronlook()[0]["say"], "A file with cron jobs could not be read.")

    def test_a_folder_whose_files_cannot_be_looked_at(self):
        self.file("/etc/cron.d/mine", "0 2 * * * root /bin/a\n")
        if os.getuid() == 0:
            self.skipTest("root can read everything")
        os.chmod(self.root + "/etc/cron.d", 0o400)
        self.addCleanup(os.chmod, self.root + "/etc/cron.d", 0o700)
        self.assertEqual(self.cronlook()[0]["state"], "partial")

    def test_personal_crontabs_without_a_single_system_file(self):
        shutil.rmtree(self.root + "/etc/cron.d")
        os.unlink(self.root + "/etc/crontab")
        self.file("/var/spool/cron/crontabs/asha", "0 2 * * * /home/asha/copy\n")
        source, _view = self.cronlook()
        self.assertEqual((source["state"], source["jobs"]), ("ok", 1))

    def test_the_names_another_run_parts_takes(self):
        self.file("/etc/cron.daily/backup.sh", "#!/bin/sh\nwork\n", 0o755)
        self.assertEqual(self.cronlook()[0]["jobs"], 0)                 # Debian's passes a name with a dot by
        os.unlink(self.root + "/etc/debian_version")
        self.assertEqual(self.cronlook()[0]["jobs"], 1)

    def test_whether_one_runs_cannot_be_seen(self):
        shutil.rmtree(self.root + "/sys")
        self.assertEqual(self.cronlook()[0]["state"], "ok")             # nothing is planned: nothing runs
        self.file("/etc/cron.d/mine", "0 2 * * * root /bin/a\n")
        self.assertEqual(self.cronlook()[0]["state"], "partial")

    def test_cron_is_off_or_not_there(self):
        self.file("/etc/cron.d/mine", "0 2 * * * root /bin/a\n")
        self.systemd.service("cron.service", ActiveState="inactive")
        source, view = self.cronlook()
        self.assertEqual((source["state"], source["jobs"], view["end"]), ("ok", 0, None))
        del self.systemd.units["system"]["cron.service"]
        self.assertEqual(self.cronlook()[0]["state"], "absent")
        self.systemd.dead = {"system"}                  # then Nadi cannot tell, and counts the lines
        self.assertEqual(self.cronlook()[0]["jobs"], 1)


# ------------------------------------------------------------------ Hermes

EXECUTIONS = """CREATE TABLE executions (id TEXT PRIMARY KEY, job_id TEXT NOT NULL, source TEXT NOT NULL,
 process_id TEXT NOT NULL, pid INTEGER NOT NULL, status TEXT NOT NULL, claimed_at TEXT NOT NULL, started_at TEXT,
 finished_at TEXT, error TEXT);
CREATE INDEX idx_executions_job_claimed ON executions(job_id, claimed_at DESC, id DESC)"""


def iso(ts, zone=NEW_YORK):
    return datetime.datetime.fromtimestamp(ts, zone).isoformat()


class HermesTests(Case):
    def setUp(self):
        super().setUp()
        self.cron = self.home + "/hermes/cron"
        os.makedirs(self.cron)
        self.db = sqlite3.connect(self.cron + "/executions.db")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(EXECUTIONS)
        self.n = 0

    def job(self, key, schedule, next_ts=None, **more):
        return dict({"id": key, "name": "Secret plan of Asha", "enabled": True, "state": "scheduled", "schedule": schedule,
                     "prompt": "PROMPT", "next_run_at": iso(next_ts) if next_ts else None,
                     "timezone": "America/New_York"}, **more)

    def jobs(self, *jobs):
        with open(self.cron + "/jobs.json", "w") as fh:
            json.dump({"jobs": list(jobs), "updated_at": iso(NOW)}, fh)

    def cronjob(self, expr, next_ts, key="j1", **more):
        return self.job(key, {"kind": "cron", "expr": expr, "display": expr}, next_ts, **more)

    def run_of(self, job, start, took=None, status="completed"):
        self.n += 1
        self.db.execute("INSERT INTO executions VALUES (?, ?, 'cron', 'p', 1, ?, ?, ?, ?, NULL)", (
            "e%d" % self.n, job, status, iso(start), iso(start + 1), iso(start + took) if took is not None else None))
        self.db.commit()

    def hermes(self, **table):
        view = self.looked(**table)
        return self.source(view, "hermes"), view

    def test_a_cron_job(self):
        self.jobs(self.cronjob("0 1,4,13 * * *", NOW + 3 * HOUR))
        for i in range(12):
            self.run_of("j1", NOW - (12 - i) * HOUR, 80 if i == 5 else 3)
        source, view = self.hermes()
        self.assertEqual((source["state"], source["jobs"], source["frequent"]), ("ok", 1, 0))
        self.assertEqual((view["state"], view["end"]), ("now", NOW + 3 * HOUR - 300))
        self.assertEqual(view["next"], {"label": "A Hermes job", "source": "hermes", "ts": NOW + 3 * HOUR})
        self.assertNotIn("Asha", json.dumps(view))
        self.assertNotIn("PROMPT", json.dumps(view))
        self.assertEqual(self.hermes(names=True)[1]["next"]["label"], "Secret plan of Asha")

    def test_the_guess_is_the_longest_recent_run(self):
        self.jobs(self.cronjob("10 10 * * *", NOW + 600))
        self.run_of("j1", NOW - DAY, 80)
        self.run_of("j1", NOW - 2 * DAY, 2)
        self.assertEqual(self.hermes()[1]["start"], NOW + 600 + 80 * 1.5 + 60)

    def test_once_and_paused_and_done(self):
        once = {"kind": "once", "run_at": iso(NOW + HOUR)}
        self.jobs(self.job("a", once, NOW + HOUR), self.cronjob("30 10 * * *", NOW + 1800, "b", enabled=False),
                  self.cronjob("30 10 * * *", NOW + 1800, "c", state="completed"),
                  self.job("d", {"kind": "once", "run_at": iso(NOW - DAY)}, None, last_run_at=iso(NOW - DAY)),
                  self.job("e", {"kind": "once", "run_at": iso(NOW + 30 * DAY)}, NOW + 30 * DAY))
        source, view = self.hermes()
        self.assertEqual((source["state"], source["jobs"], view["end"]), ("ok", 2, NOW + HOUR - 300))

    def test_intervals(self):
        self.jobs(self.job("a", {"kind": "interval", "minutes": 15}, NOW + 60),
                  self.job("b", {"kind": "interval", "minutes": 360}, NOW + 2 * HOUR))
        source, view = self.hermes()
        self.assertEqual((source["state"], source["jobs"], source["frequent"]), ("ok", 1, 1))
        self.assertEqual(view["end"], NOW + 2 * HOUR - 300)

    def test_a_kind_nadi_does_not_know(self):
        self.jobs(self.job("a", {"kind": "moon", "phase": "full"}, NOW + 2 * HOUR))
        source, view = self.hermes()
        self.assertEqual((source["state"], source["jobs"], view["complete"]), ("partial", 1, False))
        self.assertEqual(source["say"], "Nadi does not understand when one Hermes job runs.")
        self.assertEqual(view["end"], NOW + 2 * HOUR - 300)             # its next start is known all the same
        self.jobs(self.cronjob("0 0 L * *", NOW + 2 * HOUR))
        self.assertEqual(self.hermes()[0]["state"], "partial")

    def test_the_zone_of_the_job(self):
        self.jobs(self.cronjob("0 9 * * *", at("2026-12-19T09:00:00", UTC), timezone="UTC"))
        source, view = self.hermes()
        self.assertEqual((source["state"], view["next"]["ts"]), ("ok", at("2026-12-19T09:00:00", UTC)))
        self.jobs(self.cronjob("0 9 * * *", at("2026-12-19T09:00:00", UTC), timezone=None))
        self.assertEqual(self.hermes()[0]["state"], "partial")          # Hermes and Nadi do not agree on the zone
        self.jobs(self.cronjob("0 9 * * *", at("2026-12-19T09:00:00", UTC), timezone="Mars/Base"))
        self.assertEqual(self.hermes()[0]["state"], "partial")

    def test_the_night_the_clock_changes(self):
        self.now = at("2027-03-13T22:00:00")
        self.jobs(self.cronjob("30 2 * * *", at("2027-03-14T03:30:00")))
        win = self.make()
        self.now = at("2027-03-13T22:00:00")
        view = self.looked(win)
        self.assertEqual((self.source(view, "hermes")["state"], view["end"]), ("ok", at("2027-03-14T03:00:00") - 300))

    def test_a_job_that_runs_now(self):
        self.jobs(self.cronjob("0 22 * * *", NOW + 12 * HOUR))
        self.run_of("j1", NOW - DAY, 60)
        self.run_of("j1", NOW - 10, status="running")
        _source, view = self.hermes()
        self.assertEqual(view["busy"], [{"label": "A Hermes job", "source": "hermes", "until": NOW - 9 + 150}])
        self.assertEqual((view["state"], view["start"]), ("later", NOW + 141))

    def test_old_running_rows_are_dead(self):
        self.jobs(self.cronjob("0 22 * * *", NOW + 12 * HOUR))
        self.run_of("j1", NOW - UP - 60, status="running")              # before the last start of the server
        self.run_of("j1", NOW - 25 * HOUR, status="claimed")
        self.run_of("j1", NOW - 60, status="unknown")
        self.assertEqual(self.hermes()[1]["busy"], [])
        self.run_of("j1", NOW - HOUR, status="running")
        self.assertEqual(len(self.hermes()[1]["busy"]), 1)
        win = self.make()
        win.up = lambda: 10 * MIN                                       # the server started 10 minutes ago
        self.assertEqual(self.looked(win)["busy"], [])

    def test_a_running_row_without_a_time_that_makes_sense(self):
        self.jobs(self.cronjob("0 22 * * *", NOW + 12 * HOUR))
        self.db.execute("INSERT INTO executions VALUES ('x', 'j1', 'cron', 'p', 1, 'running', 'soon', '', NULL, NULL)")
        self.db.commit()
        view = self.hermes()[1]
        self.assertEqual(view["busy"], [{"label": "A Hermes job", "source": "hermes", "until": None}])
        self.assertEqual(view["state"], "later")
        self.db.execute("DELETE FROM executions")
        self.run_of("j1", NOW + 5 * DAY, status="running")              # the clock was set back
        self.assertEqual(self.hermes()[1]["busy"][0]["until"], None)
        self.db.execute("DELETE FROM executions")
        self.run_of("j1", NOW - 60, status="a-new-word")
        self.assertEqual(len(self.hermes()[1]["busy"]), 1)
        self.db.execute("UPDATE executions SET status = 'cancelled'")
        self.db.commit()
        self.assertEqual(self.hermes()[1]["busy"], [])

    def test_more_running_rows_than_nadi_reads(self):
        self.jobs(self.cronjob("0 22 * * *", NOW + 12 * HOUR))
        self.db.executemany("INSERT INTO executions VALUES (?, 'j1', 'cron', 'p', 1, 'running', ?, NULL, NULL, NULL)",
                            [("d%d" % i, iso(NOW - 30 * HOUR)) for i in range(window.MAX_ROWS + 1)])
        self.db.commit()
        self.assertEqual(self.hermes()[0]["state"], "partial")

    def test_a_missed_run_says_nothing_about_the_length(self):
        self.jobs(self.cronjob("10 10 * * *", NOW + 600))
        self.run_of("j1", NOW - 30 * HOUR, 3600)
        for i in range(10):
            self.run_of("j1", NOW - (10 + i) * HOUR, 0, status="missed")
        self.assertEqual(self.hermes()[1]["start"], NOW + 600 + 3600 * 1.5 + 60)

    def test_once_with_a_next_start_that_cannot_be_read(self):
        once = {"kind": "once", "run_at": iso(NOW + HOUR)}
        self.jobs(self.job("a", once, next_run_at="soon"))
        source, view = self.hermes()
        self.assertEqual((source["state"], view["end"]), ("ok", NOW + HOUR - 300))
        self.jobs(self.job("a", once, next_run_at="soon", last_run_at=iso(NOW - DAY)))
        self.assertEqual(self.hermes()[0]["state"], "partial")

    def test_more_profiles_than_nadi_reads(self):
        self.jobs()
        for i in range(window.MAX_PROFILES + 1):
            os.makedirs(self.home + "/hermes/profiles/a%02d" % i)
        self.assertEqual(self.hermes()[0]["state"], "ok")               # none of them has a plan
        for i in range(window.MAX_PROFILES + 1):
            os.makedirs(self.home + "/hermes/profiles/a%02d/cron" % i)
        source, view = self.hermes()
        self.assertEqual((source["state"], source["say"], view["complete"]),
                         ("partial", "Hermes has more profiles than Nadi looks at.", False))

    def test_runs_that_cannot_be_read_without_a_job(self):
        self.jobs()
        self.assertEqual(self.hermes()[0]["state"], "ok")
        self.db.execute("DROP TABLE executions")
        self.db.commit()
        self.assertEqual(self.hermes()[0]["state"], "partial")          # a job that was deleted may still run

    def test_ignored_by_id(self):
        self.jobs(self.cronjob("30 10 * * *", NOW + 1800))
        self.run_of("j1", NOW - 10, status="running")
        source, view = self.hermes(ignore=["j1"])
        self.assertEqual((source["jobs"], view["busy"], view["state"]), (0, [], "now"))

    def test_a_start_that_was_missed(self):
        self.jobs(self.cronjob("0 22 * * *", NOW - 120))                # due two minutes ago: any moment now
        source, view = self.hermes()
        self.assertEqual((source["state"], view["state"], view["start"]), ("ok", "later", NOW + 600))
        self.jobs(self.cronjob("0 22 * * *", NOW - 3 * DAY))            # Hermes was off for days
        self.assertEqual(self.hermes()[1]["state"], "now")
        self.jobs(self.job("a", {"kind": "interval", "minutes": 360}, NOW - 3 * DAY))
        self.assertEqual(self.hermes()[0]["state"], "partial")

    def test_absent_empty_and_unreadable(self):
        self.assertEqual(self.hermes(hermes=self.home + "/nothing")[0]["state"], "absent")
        source, view = self.hermes()                                    # runs are there and the list is gone
        self.assertEqual((source["state"], view["complete"]), ("unread", False))
        os.unlink(self.cron + "/executions.db")
        self.assertEqual(self.hermes()[0]["state"], "ok")               # Hermes without a single job
        self.jobs()
        self.unreadable(self.cron + "/jobs.json")
        self.assertEqual(self.hermes()[0]["state"], "unread")

    def test_another_shape_is_unread(self):
        for text in ("", "[]", "{}", '{"jobs": {}}', '{"jobs": [1]}', '{"jobs": [{"id": 5, "schedule": {}}]}',
                     '{"jobs": [{"id": "a", "schedule": "daily"}]}', "[" * 100000, "\xff"):
            with open(self.cron + "/jobs.json", "w", encoding="latin-1") as fh:
                fh.write(text)
            source, view = self.hermes()
            self.assertEqual((source["state"], source["say"], view["complete"]),
                             ("unread", "Hermes's jobs could not be read.", False), text[:40])

    def test_odd_values_in_a_job_never_crash(self):
        for odd in ({"schedule": {"kind": "cron", "expr": 5}}, {"schedule": {"kind": "interval", "minutes": "x"}},
                    {"schedule": {"kind": "once", "run_at": 7}}, {"next_run_at": 12}, {"next_run_at": "soon"},
                    {"timezone": ["x"]}, {"name": {"a": 1}}, {"schedule": {"kind": ["x"]}},
                    {"schedule": {"kind": "interval", "minutes": -5}}):
            self.jobs(dict(self.cronjob("0 22 * * *", NOW + HOUR), **odd))
            self.assertIn(self.hermes(names=True)[0]["state"], ("ok", "partial"), odd)

    def test_changed_or_damaged_executions(self):
        self.jobs(self.cronjob("0 22 * * *", NOW + 12 * HOUR))
        self.db.execute("ALTER TABLE executions RENAME COLUMN status TO phase")
        self.db.commit()
        source, view = self.hermes()
        self.assertEqual((source["state"], source["jobs"], view["complete"]), ("partial", 1, False))
        with open(self.cron + "/executions.db", "wb") as fh:
            fh.write(b"nonsense" * 100)
        self.assertEqual(self.hermes()[0]["state"], "partial")

    def test_jobs_json_is_read_again_only_when_it_changed(self):
        self.jobs(self.cronjob("0 22 * * *", NOW + 12 * HOUR))
        win = self.make()
        win.look()
        with mock.patch.object(window.json, "loads", side_effect=AssertionError("read again")):
            self.assertEqual(self.source(self.looked(win), "hermes")["state"], "ok")
        self.jobs()
        self.assertEqual(self.source(self.looked(win), "hermes")["jobs"], 0)

    def test_profiles_count_too(self):
        self.jobs()
        other = self.home + "/hermes/profiles/work/cron"
        os.makedirs(other)
        shutil.copy(self.cron + "/jobs.json", self.home + "/keep")
        self.jobs(self.cronjob("0 13 * * *", NOW + 3 * HOUR))
        os.rename(self.cron + "/jobs.json", other + "/jobs.json")
        os.rename(self.home + "/keep", self.cron + "/jobs.json")
        source, view = self.hermes()
        self.assertEqual((source["jobs"], view["end"]), (1, NOW + 3 * HOUR - 300))
        self.assertEqual(source["state"], "partial")                    # this profile has no record of its runs


# ------------------------------------------------------------------ T3 Code

class T3Tests(Case):
    def setUp(self):
        super().setUp()
        os.makedirs(self.home + "/t3")
        self.path = self.home + "/t3/statev2.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript("""
            CREATE TABLE scheduled_tasks (task_id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL,
              enabled INTEGER NOT NULL, schedule_json TEXT NOT NULL, next_run_at TEXT, last_run_at TEXT,
              last_run_status TEXT NOT NULL, webhook_token TEXT);
            CREATE TABLE orchestration_v2_projection_runs (run_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL,
              status TEXT NOT NULL, requested_at TEXT NOT NULL, completed_at TEXT, payload_json TEXT NOT NULL);""")

    def task(self, key, schedule, next_ts=None, enabled=1):
        self.db.execute("INSERT INTO scheduled_tasks VALUES (?, 'Secret title', 'PROMPT', ?, ?, ?, NULL, 'idle', 'TOKEN')",
                        (key, enabled, schedule if isinstance(schedule, str) else json.dumps(schedule),
                         iso(next_ts, UTC) if next_ts else None))
        self.db.commit()

    def agent(self, key, status, requested, completed=None):
        self.db.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?, 't', ?, ?, ?, 'PAYLOAD')",
                        (key, status, iso(requested, UTC).replace("+00:00", "Z"), completed and iso(completed, UTC)))
        self.db.commit()

    def t3(self, **table):
        view = self.looked(**table)
        return self.source(view, "t3"), view

    def test_every_kind_of_schedule(self):
        self.task("a", {"type": "once", "runAt": iso(NOW + 5 * HOUR)}, NOW + 5 * HOUR)
        self.task("b", {"type": "interval", "everyMs": 60000}, NOW + 60)
        self.task("c", {"type": "interval", "everyMs": 6 * HOUR * 1000}, NOW + 4 * HOUR)
        self.task("d", {"type": "fixed_time", "timeOfDay": "13:00", "weekdays": [5]}, NOW + 3 * HOUR)
        self.task("e", {"type": "webhook"})
        self.task("f", {"type": "fixed_time", "timeOfDay": "10:30"}, NOW + 1800, enabled=0)
        source, view = self.t3()
        self.assertEqual((source["state"], source["jobs"], source["frequent"]), ("ok", 3, 1))
        self.assertEqual(view["next"], {"label": "A T3 Code task", "source": "t3", "ts": NOW + 3 * HOUR})
        self.assertEqual(self.t3(names=True)[1]["next"]["label"], "Secret title")
        self.assertEqual(self.t3(ignore=["d"])[1]["next"]["ts"], NOW + 4 * HOUR)

    def test_a_schedule_nadi_does_not_know(self):
        for odd in ({"type": "lunar"}, {"kind": "interval"}, "not json", "[]", {"type": "interval"},
                    {"type": "fixed_time", "timeOfDay": "noon"}, {"type": "fixed_time", "timeOfDay": "25:00"},
                    {"type": "fixed_time", "timeOfDay": "13:00", "weekdays": "all"}):
            self.db.execute("DELETE FROM scheduled_tasks")
            self.task("a", odd, NOW + 3 * HOUR)
            source, view = self.t3()
            self.assertEqual((source["state"], source["jobs"], view["complete"]), ("partial", 1, False), odd)
            self.assertEqual(view["end"], NOW + 3 * HOUR - 300, odd)

    def test_once_falls_back_to_its_own_time(self):
        def once(said, run_at):
            self.db.execute("DELETE FROM scheduled_tasks")
            self.task("a", {"type": "once", "runAt": run_at})
            self.db.execute("UPDATE scheduled_tasks SET next_run_at = ?", (said,))
            self.db.commit()
            source, view = self.t3()
            return source["state"], source["jobs"], view["end"]
        ahead, past = iso(NOW + 2 * HOUR), iso(NOW - DAY)
        self.assertEqual(once("soon", ahead), ("ok", 1, NOW + 2 * HOUR - 300))
        self.assertEqual(once(None, ahead), ("ok", 1, NOW + 2 * HOUR - 300))
        self.assertEqual(once(None, past), ("ok", 0, None))             # it has run
        self.assertEqual(once("soon", past)[0], "partial")              # nobody knows
        self.assertEqual(once("soon", "soon")[0], "partial")
        self.assertEqual(once(None, None)[0], "partial")

    def test_an_agent_without_a_time_that_makes_sense(self):
        self.agent("a", "running", NOW - 100)
        self.db.execute("UPDATE orchestration_v2_projection_runs SET requested_at = 'soon'")
        self.db.commit()
        self.assertEqual(self.t3()[1]["busy"], [{"label": "A T3 Code agent", "source": "t3", "until": None}])

    def test_more_agents_than_nadi_reads(self):
        self.db.executemany("INSERT INTO orchestration_v2_projection_runs VALUES (?, 't', 'running', ?, NULL, 'PAYLOAD')",
                            [("r%d" % i, iso(NOW - 30 * HOUR)) for i in range(window.MAX_ROWS + 1)])
        self.db.commit()
        self.assertEqual(self.t3()[0]["state"], "partial")

    def test_agents_at_work(self):
        self.agent("a", "completed", NOW - 100, NOW - 50)
        self.agent("b", "failed", NOW - 100, NOW - 50)
        self.agent("c", "interrupted", NOW - 100)
        self.agent("d", "running", NOW - UP - 60)                       # before the last start of the server
        self.agent("e", "running", NOW - 25 * HOUR)                     # never ended
        self.assertEqual(self.t3()[1]["busy"], [])
        self.agent("f", "running", NOW - 100)
        win = self.make()
        win.up = lambda: 50.0                                           # the server started after it
        self.assertEqual(self.looked(win)["busy"], [])
        view = self.t3()[1]
        self.assertEqual(view["busy"], [{"label": "A T3 Code agent", "source": "t3", "until": None}])
        self.assertEqual((view["state"], view["start"]), ("later", NOW + 600))
        self.agent("g", "a-new-word", NOW - 10)
        self.assertEqual(self.t3()[1]["busy"], [{"label": "2 T3 Code agents", "source": "t3", "until": None}])

    def test_private_columns_are_never_asked_for(self):
        self.task("a", {"type": "once"}, NOW + HOUR)
        self.agent("f", "running", NOW - 100)
        asked = []
        real = window.open_db

        def watched(path):
            db = real(path)
            db.set_trace_callback(asked.append)
            return db
        with mock.patch.object(window, "open_db", watched):
            view = self.t3()[1]
        self.assertTrue(asked)
        for word in ("prompt", "payload", "webhook", "title", "*"):
            self.assertNotIn(word, " ".join(asked).lower())
        for word in ("PROMPT", "PAYLOAD", "TOKEN", "Secret"):
            self.assertNotIn(word, json.dumps(view))

    def test_a_changed_schema(self):
        self.db.execute("ALTER TABLE scheduled_tasks RENAME COLUMN next_run_at TO due")
        self.db.commit()
        self.assertEqual(self.t3()[0]["state"], "partial")
        self.db.execute("DROP TABLE orchestration_v2_projection_runs")
        self.db.commit()
        source, view = self.t3()
        self.assertEqual((source["state"], source["say"]), ("unread", "T3 Code's tasks could not be read."))
        self.assertFalse(view["complete"])

    def test_absent_gone_and_unreadable(self):
        self.assertEqual(self.t3(t3=self.home + "/nothing")[0]["state"], "absent")
        os.makedirs(self.home + "/empty")
        self.assertEqual(self.t3(t3=self.home + "/empty")[0]["state"], "unread")
        self.unreadable(self.path)
        self.assertEqual(self.t3()[0]["state"], "unread")

    def test_nothing_is_written_and_a_writer_is_not_stopped(self):
        self.db.execute("PRAGMA busy_timeout = 0")
        db = window.open_db(self.path)
        self.addCleanup(db.close)
        with self.assertRaises(sqlite3.OperationalError):
            db.execute("DELETE FROM scheduled_tasks")
        db.execute("SELECT count(*) FROM scheduled_tasks").fetchall()
        self.task("a", {"type": "webhook"})                             # the owner writes while it is open
        db.close()

    def test_a_program_that_is_off_gets_no_new_files(self):
        self.db.close()
        self.assertEqual(os.listdir(self.home + "/t3"), ["statev2.sqlite"])
        self.assertEqual(self.t3()[0]["state"], "ok")
        self.assertEqual(os.listdir(self.home + "/t3"), ["statev2.sqlite"])

    def test_a_locked_file_is_unread_soon(self):
        self.db.execute("PRAGMA journal_mode = DELETE")
        self.db.execute("BEGIN EXCLUSIVE")
        source, _view = self.t3()
        self.assertEqual(source["state"], "unread")


# ------------------------------------------------------------------ the updates

class UpdatesTests(Case):
    CONF = ('Unattended-Upgrade::Allowed-Origins {\n  "${distro_id}:${distro_codename}";\n};\n'
            '//Unattended-Upgrade::Automatic-Reboot "false";\nUnattended-Upgrade::Automatic-Reboot "true";\n'
            '// Automatically reboot even if there are users\nUnattended-Upgrade::Automatic-Reboot-WithUsers "true";\n'
            'Unattended-Upgrade::Automatic-Reboot-Time "04:00"; // at night\n')

    def setUp(self):
        super().setUp()
        self.file("/etc/apt/apt.conf.d/50unattended-upgrades", self.CONF)

    def updates(self):
        view = self.looked()
        return self.source(view, "updates"), view

    def test_only_while_a_restart_is_waiting(self):
        source, view = self.updates()
        self.assertEqual((source["state"], source["jobs"], view["end"]), ("ok", 0, None))
        self.file("/run/reboot-required", "")
        source, view = self.updates()
        self.assertEqual((source["jobs"], view["end"]), (1, at("2026-12-19T03:55:00")))
        self.assertEqual(view["next"], {"label": "The automatic restart", "source": "updates", "ts": at("2026-12-19T04:00:00")})

    def test_the_settings_of_apt(self):
        self.file("/run/reboot-required", "")
        self.file("/etc/apt/apt.conf.d/60old.dpkg-old", 'Unattended-Upgrade::Automatic-Reboot "false";\n')
        self.assertEqual(self.updates()[0]["jobs"], 1)                  # apt does not read that name
        self.file("/etc/apt/apt.conf.d/60mine", 'Unattended-Upgrade { Automatic-Reboot-Time "05:30"; };\n')
        self.assertEqual(self.updates()[1]["next"]["ts"], at("2026-12-19T05:30:00"))
        self.file("/etc/apt/apt.conf.d/61mine", '/* Unattended-Upgrade::Automatic-Reboot-Time "06:00"; */\n'
                                                '# Automatic-Reboot "true"\nUnattended-Upgrade::Automatic-Reboot "false";\n')
        self.assertEqual(self.updates()[0]["jobs"], 0)
        self.file("/etc/apt/apt.conf.d/61mine", 'Unattended-Upgrade::Automatic-Reboot-Time "now";\n')
        self.assertEqual(self.updates()[0]["jobs"], 0)                  # at the end of a timer that is planned
        self.unreadable(self.root + "/etc/apt/apt.conf.d/61mine")
        self.assertEqual(self.updates()[0]["state"], "partial")

    def test_a_folder_of_settings_that_cannot_be_listed(self):
        self.unreadable(self.root + "/etc/apt/apt.conf.d")
        self.assertEqual(self.updates()[0]["state"], "ok")              # no restart waits: nothing hangs on it
        self.file("/run/reboot-required", "")
        source, view = self.updates()
        self.assertEqual((source["state"], source["say"], view["complete"]),
                         ("partial", "The settings of the automatic updates could not be read.", False))

    def test_every_way_apt_lets_one_write_it(self):
        self.file("/run/reboot-required", "")
        self.file("/etc/apt/apt.conf.d/90my.own.conf", 'Unattended-Upgrade { Automatic-Reboot-Time 05:30; };\n')
        os.makedirs(self.root + "/etc/apt/apt.conf.d/folder")
        source, view = self.updates()
        self.assertEqual((source["state"], view["next"]["ts"]), ("ok", at("2026-12-19T05:30:00")))
        self.file("/etc/apt/apt.conf.d/95mine", "Unattended-Upgrade::Automatic-Reboot false;\n")
        self.assertEqual(self.updates()[0]["jobs"], 0)
        self.file("/etc/apt/apt.conf.d/95mine", 'Unattended-Upgrade::Automatic-Reboot-Time "at night";\n')
        self.assertEqual(self.updates()[0]["state"], "partial")
        self.file("/etc/apt/apt.conf.d/95mine", 'Unattended-Upgrade::Automatic-Reboot-Time "+15";\n')
        self.assertEqual(self.updates()[0]["state"], "ok")              # minutes after the updates, like "now"

    def test_a_shutdown_that_is_planned_without_apt(self):
        shutil.rmtree(self.root + "/etc/apt")
        self.file("/run/systemd/shutdown/scheduled", "USEC=%d\nMODE=poweroff\n" % ((NOW + 2 * HOUR) * 1e6))
        source, view = self.updates()
        self.assertEqual((source["state"], view["end"]), ("ok", NOW + 2 * HOUR - 300))

    def test_a_shutdown_that_is_planned(self):
        self.file("/run/systemd/shutdown/scheduled", "USEC=%d\nWARN_WALL=1\nMODE=reboot\n" % ((NOW + 2 * HOUR) * 1e6))
        view = self.updates()[1]
        self.assertEqual(view["next"], {"label": "The automatic restart", "source": "updates", "ts": NOW + 2 * HOUR})
        self.file("/run/systemd/shutdown/scheduled", "USEC=%d\nMODE=poweroff\n" % ((NOW + 2 * HOUR) * 1e6))
        self.assertEqual(self.updates()[1]["next"]["label"], "A planned shutdown")
        self.file("/run/systemd/shutdown/scheduled", "what\n")
        self.assertEqual(self.updates()[0]["state"], "partial")

    def test_nadis_own_updates_are_busy(self):
        self.systemd.service("nadi-upgrade.service", ActiveState="activating",
                             InactiveExitTimestampMonotonic="%d" % ((UP - 60) * 1e6))
        view = self.updates()[1]
        self.assertEqual(view["busy"], [{"label": "Installing updates", "source": "updates", "until": NOW + 540}])
        self.systemd.dead = {"system"}
        self.assertEqual(self.updates()[0]["state"], "partial")

    def test_a_server_without_apt(self):
        shutil.rmtree(self.root + "/etc/apt")
        self.assertEqual(self.updates()[0]["state"], "absent")


# ------------------------------------------------------------------ the whole

class WholeTests(Case):
    KEYS = ["system", "user", "cron", "hermes", "t3", "updates"]

    def test_the_shape(self):
        view = self.looked()
        self.assertEqual(list(view), ["ts", "state", "start", "end", "before", "next", "busy", "complete", "sources"])
        self.assertIsNone(view["before"])
        self.assertEqual([s["key"] for s in view["sources"]], self.KEYS)
        self.assertEqual([s["state"] for s in view["sources"]], ["ok", "ok", "absent", "absent", "absent", "absent"])
        self.assertEqual((view["state"], view["start"], view["end"], view["complete"]), ("now", NOW, None, True))

    def test_off_and_before_the_first_look(self):
        off = window.Window(None, {}, self.store, Root(self.root), run=self.systemd)
        self.assertIsNone(off.view())
        self.assertIsNone(off.look())
        self.assertEqual(self.systemd.calls, [])
        view = self.make().view()
        self.assertEqual((view["state"], view["complete"], view["start"]), ("unknown", False, None))
        self.assertEqual([s["key"] for s in view["sources"]], self.KEYS)

    def test_nothing_could_be_read(self):
        self.systemd.dead = {"system", "user"}
        view = self.looked()
        self.assertEqual((view["state"], view["start"], view["end"], view["next"], view["complete"]),
                         ("unknown", None, None, None, False))

    def test_a_source_that_breaks_costs_only_itself(self):
        win = self.make()
        win._t3 = mock.Mock(side_effect=RuntimeError("secret words"))
        view = self.looked(win)
        self.assertEqual(self.source(view, "t3"), {"key": "t3", "label": "T3 Code", "state": "unread", "jobs": 0,
                                                   "frequent": 0, "say": "T3 Code could not be read."})
        self.assertEqual((view["state"], view["complete"]), ("now", False))

    def test_a_source_that_breaks_keeps_what_it_saw_running(self):
        win = self.make()

        def breaks(look, now):
            look.busy.append(("A T3 Code agent", "t3", None))
            raise RuntimeError("secret words")
        win._t3 = breaks
        self.assertEqual(self.looked(win)["state"], "later")

    def test_at_most_five_are_busy_and_all_of_them_count(self):
        for i in range(7):
            self.systemd.timer("job%d" % i, service_props={
                "ActiveState": "activating", "InactiveExitTimestampMonotonic": "%d" % ((UP - 10 * i) * 1e6)})
        view = self.looked()
        self.assertEqual(len(view["busy"]), 5)
        self.assertEqual(view["start"], NOW + 600)

    def test_it_looks_again_when_the_answer_changes(self):
        start = NOW + 31 * MIN + 300
        self.systemd.timer("sync", calendar=[("*-*-* 00/4:00:00", start)], next_ts=start)
        win = self.make()
        self.assertEqual(win.look(), MIN + 1)               # in a minute the window is too short
        self.assertEqual(win.view()["state"], "now")
        self.now += 61
        self.assertIsNone(win.look())
        view = win.view()
        self.assertEqual((view["state"], view["start"]), ("later", start + 60 + 600))
        self.now = start + 600
        self.systemd.timer("sync", calendar=[("*-*-* 00/4:00:00", start + 4 * HOUR)], next_ts=start + 4 * HOUR)
        self.assertIsNone(win.look())
        self.assertEqual(win.view()["state"], "now")

    def test_an_open_window_keeps_its_start(self):
        win = self.make()
        win.look()
        self.now += 120
        win.look()
        self.assertEqual((win.view()["start"], win.view()["ts"]), (NOW, NOW + 120))
        self.now += HOUR                                    # Nadi did not look for an hour
        win.look()
        self.assertEqual(win.view()["start"], self.now)


if __name__ == "__main__":
    unittest.main()
