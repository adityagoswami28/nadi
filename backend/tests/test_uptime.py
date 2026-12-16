import calendar
import os
import time
import unittest

from nadi import uptime, util
from nadi.store import Store, KEEP_MINUTES_S

from test_store import BrokenStore

DAY = 86400
MIDNIGHT = 1797206400        # a midnight, UTC
NOW = MIDNIGHT + 16200.0     # 04:30 that day
NOTHING = {"since_ts": None, "pct_30d": None, "days": [], "outages": []}


def use_tz(test, name):
    """Give the test a server clock in the time zone `name`, and put the real one back after."""
    was = os.environ.get("TZ")

    def back():
        if was is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = was
        time.tzset()

    os.environ["TZ"] = name
    time.tzset()
    test.addCleanup(back)


def utc(*parts):
    return float(calendar.timegm(parts + (0,) * (6 - len(parts))))


def rows(store, *stamps):
    """Minute rows at the given times: all the uptime record wants to know is that they are there."""
    with store.lock:
        store.db.executemany("INSERT INTO minute (ts, n, cpu_pct) VALUES (?, 30, 1.0)", [(int(t),) for t in stamps])
        store.db.commit()


def saved(store):
    return store.outages(-1e18, 1e18)


class Base(unittest.TestCase):
    def setUp(self):
        use_tz(self, "UTC")
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)


class NoteStartTests(Base):
    def test_the_first_start_ever_records_nothing(self):
        uptime.note_start(self.store, NOW, "boot-1", None, None, NOW - 40)
        self.assertEqual(saved(self.store), [])
        self.assertEqual(uptime.compute(self.store, NOW), uptime.empty())

    def test_a_quick_restart_is_not_an_outage(self):
        uptime.note_start(self.store, NOW, "boot-1", NOW - 179, "boot-1", NOW - 5000)
        uptime.note_start(self.store, NOW, "boot-2", NOW - 70, "boot-1", NOW - 25)      # a clean reboot
        self.assertEqual(saved(self.store), [])

    def test_the_same_boot_means_only_nadi_was_away(self):
        uptime.note_start(self.store, NOW, "boot-1", NOW - 180, "boot-1", NOW - 5000)   # three minutes: it counts
        self.assertEqual(saved(self.store), [(NOW - 180, NOW, "blind")])

    def test_a_new_boot_means_the_server_was_off_until_it_booted(self):
        # A power cut of two hours. The server booted, and Nadi was back 30 seconds later.
        uptime.note_start(self.store, NOW, "boot-2", NOW - 7230, "boot-1", NOW - 30)
        self.assertEqual(saved(self.store), [(NOW - 7230, NOW - 30, "off")])

    def test_a_long_wait_after_the_boot_is_time_unwatched(self):
        # Off for ten minutes, then up for an hour before Nadi was started.
        uptime.note_start(self.store, NOW, "boot-2", NOW - 4200, "boot-1", NOW - 3600)
        self.assertEqual(saved(self.store), [(NOW - 4200, NOW - 3600, "off"), (NOW - 3600, NOW, "blind")])

    def test_a_quick_reboot_inside_a_long_gap_leaves_only_the_unwatched_time(self):
        uptime.note_start(self.store, NOW, "boot-2", NOW - 4000, "boot-1", NOW - 3940)
        self.assertEqual(saved(self.store), [(NOW - 3940, NOW, "blind")])

    def test_two_short_halves_count_as_one_outage(self):
        # 100 s off and 100 s before Nadi was back: neither is an outage alone, the gap is.
        uptime.note_start(self.store, NOW, "boot-2", NOW - 200, "boot-1", NOW - 100)
        self.assertEqual(saved(self.store), [(NOW - 200, NOW, "off")])

    def test_a_new_boot_without_a_usable_boot_time_is_off_for_the_whole_gap(self):
        for boot_ts in (None, NOW - 9000, NOW + 50, "soon"):          # unknown, before the gap, after it, nonsense
            store = Store(":memory:")
            self.addCleanup(store.close)
            uptime.note_start(store, NOW, "boot-2", NOW - 600, "boot-1", boot_ts)
            self.assertEqual(saved(store), [(NOW - 600, NOW, "off")], boot_ts)
        store = Store(":memory:")
        self.addCleanup(store.close)
        uptime.note_start(store, NOW, "boot-2", NOW - 600, "boot-1")  # the old five-argument call still works
        self.assertEqual(saved(store), [(NOW - 600, NOW, "off")])

    def test_without_boot_ids_the_boot_time_decides(self):
        uptime.note_start(self.store, NOW, None, NOW - 900, None, NOW - 300)            # booted inside the gap
        self.assertEqual(saved(self.store), [(NOW - 900, NOW - 300, "off"), (NOW - 300, NOW, "blind")])
        other = Store(":memory:")
        self.addCleanup(other.close)
        uptime.note_start(other, NOW, None, NOW - 900, "boot-1", NOW - 50000)           # booted long before
        uptime.note_start(other, NOW + 5000, "boot-1", NOW + 4000, None, None)
        self.assertEqual(saved(other), [(NOW - 900, NOW, "blind"), (NOW + 4000, NOW + 5000, "blind")])

    def test_a_clock_set_backwards_records_nothing(self):
        uptime.note_start(self.store, NOW, "boot-2", NOW + 86400, "boot-1", NOW - 30)
        uptime.note_start(self.store, NOW, "boot-1", NOW + 5, "boot-1", NOW - 30)
        self.assertEqual(saved(self.store), [])

    def test_nonsense_from_the_state_table_records_nothing(self):
        for last_seen in ("yesterday", True, 0, -5.0, float("nan"), {"ts": 1}):
            uptime.note_start(self.store, NOW, "boot-2", last_seen, "boot-1", NOW - 30)
        self.assertEqual(saved(self.store), [])

    def test_noting_the_same_start_twice_keeps_one_outage(self):
        for _ in range(2):
            uptime.note_start(self.store, NOW, "boot-2", NOW - 7230, "boot-1", NOW - 30)
        self.assertEqual(len(saved(self.store)), 1)

    def test_a_store_that_fails_does_not_stop_the_start(self):
        for key in ("uptime-backfill", "uptime-note", "uptime"):
            util._logged_once.add(key)                                # keep the test output quiet
        store = BrokenStore()
        self.addCleanup(store.close)
        store.break_it()
        uptime.note_start(store, NOW, "boot-2", NOW - 7230, "boot-1", NOW - 30)         # must not raise
        self.assertEqual(uptime.compute(store, NOW), NOTHING)


class ComputeTests(Base):
    def test_a_brand_new_database_is_the_empty_shape(self):
        self.assertEqual(uptime.compute(self.store, NOW), NOTHING)
        self.assertIsNot(uptime.compute(self.store, NOW)["days"], uptime.EMPTY["days"])   # a copy each time

    def test_a_record_with_no_outage_is_a_hundred_percent(self):
        rows(self.store, MIDNIGHT - DAY + 3600, NOW - 60)
        out = uptime.compute(self.store, NOW)
        self.assertEqual(out, {"since_ts": MIDNIGHT - DAY + 3600.0, "pct_30d": 100.0, "outages": [],
                               "days": [{"day": MIDNIGHT - DAY, "down_s": 0, "blind_s": 0},
                                        {"day": MIDNIGHT, "down_s": 0, "blind_s": 0}]})
        self.assertIsInstance(out["since_ts"], float)
        self.assertIsInstance(out["days"][0]["day"], int)

    def test_days_split_an_outage_at_midnight_and_only_off_counts(self):
        store = self.store
        rows(store, MIDNIGHT - 2 * DAY + 3600)                        # the record began two days ago at 01:00
        store.add_outages([(MIDNIGHT - 1800, MIDNIGHT + 1200, "off"),             # across midnight
                           (MIDNIGHT - 40000, MIDNIGHT - 39400, "blind")])        # a deploy yesterday
        out = uptime.compute(store, NOW)
        self.assertEqual(out["days"], [{"day": MIDNIGHT - 2 * DAY, "down_s": 0, "blind_s": 0},
                                       {"day": MIDNIGHT - DAY, "down_s": 1800, "blind_s": 600},
                                       {"day": MIDNIGHT, "down_s": 1200, "blind_s": 0}])
        recorded = NOW - (MIDNIGHT - 2 * DAY + 3600)
        self.assertEqual(out["pct_30d"], round(100 * (1 - 3000 / recorded), 2))   # blind time is not held against it
        self.assertEqual(out["pct_30d"], 98.38)
        self.assertEqual(out["outages"], [{"start": MIDNIGHT - 1800.0, "end": MIDNIGHT + 1200.0, "kind": "off"},
                                          {"start": MIDNIGHT - 40000.0, "end": MIDNIGHT - 39400.0, "kind": "blind"}])

    def test_thirty_days_oldest_first_and_older_outages_only_listed(self):
        store = self.store
        rows(store, MIDNIGHT - 45 * DAY)
        first_day = MIDNIGHT - 29 * DAY
        store.add_outages([(MIDNIGHT - 40 * DAY, MIDNIGHT - 40 * DAY + 7200, "off"),   # before the 30 days
                           (first_day - 600, first_day + 300, "off"),                  # reaches into the first day
                           (MIDNIGHT - 10 * DAY + 50, MIDNIGHT - 8 * DAY + 50, "off")])    # two whole days long
        out = uptime.compute(store, NOW)
        days = out["days"]
        self.assertEqual(len(days), 30)
        self.assertEqual([d["day"] for d in days], [first_day + i * DAY for i in range(30)])
        self.assertEqual(days[0], {"day": first_day, "down_s": 300, "blind_s": 0})
        self.assertEqual([d["down_s"] for d in days[19:22]], [DAY - 50, DAY, 50])
        self.assertEqual(sum(d["down_s"] for d in days), 300 + 2 * DAY)
        self.assertEqual(out["pct_30d"], round(100 * (1 - (300 + 2 * DAY) / (NOW - first_day)), 2))
        self.assertEqual([o["start"] for o in out["outages"]],
                         [MIDNIGHT - 10 * DAY + 50, first_day - 600, MIDNIGHT - 40 * DAY])

    def test_time_before_the_record_began_is_not_counted(self):
        store = self.store
        since = MIDNIGHT - DAY + 7200
        rows(store, since)
        store.add_outages([(since - 1000, since + 500, "off")])       # written by a clock that had been wrong
        out = uptime.compute(store, NOW)
        self.assertEqual(out["days"][0], {"day": MIDNIGHT - DAY, "down_s": 500, "blind_s": 0})
        self.assertEqual(out["pct_30d"], round(100 * (1 - 500 / (NOW - since)), 2))

    def test_the_list_is_the_newest_twenty_of_ninety_days(self):
        store = self.store
        rows(store, MIDNIGHT - 80 * DAY)
        store.add_outages([(NOW - i * 3 * DAY - 900, NOW - i * 3 * DAY - 300, "blind") for i in range(1, 26)])
        store.add_outages([(NOW - 100 * DAY, NOW - 100 * DAY + 600, "off")])      # not pruned yet, but too old
        out = uptime.compute(store, NOW)
        self.assertEqual(len(out["outages"]), 20)
        self.assertEqual(out["outages"][0],
                         {"start": NOW - 3 * DAY - 900, "end": NOW - 3 * DAY - 300, "kind": "blind"})
        starts = [o["start"] for o in out["outages"]]
        self.assertEqual(starts, sorted(starts, reverse=True))
        self.assertGreater(NOW - 100 * DAY + 600, NOW - KEEP_MINUTES_S - 11 * DAY)     # (it really was kept)
        self.assertEqual(out["pct_30d"], 100.0)

    def test_nothing_is_open_while_nadi_runs(self):
        store = self.store
        rows(store, MIDNIGHT - DAY)
        uptime.note_start(store, NOW, "boot-2", NOW - 3630, "boot-1", NOW - 30)
        for later in (NOW, NOW + 3600, NOW + 7200):                   # the hourly runs after that start
            out = uptime.compute(store, later)
            self.assertEqual(out["outages"], [{"start": NOW - 3630, "end": NOW - 30, "kind": "off"}])
            self.assertEqual(sum(d["down_s"] for d in out["days"]), 3600)
            self.assertTrue(all(o["end"] <= later for o in out["outages"]))

    def test_a_clock_set_backwards_never_counts_twice_or_ahead_of_time(self):
        store = self.store
        rows(store, MIDNIGHT - DAY)
        store.add_outages([(NOW - 9000, NOW - 8000, "off"), (NOW - 8500, NOW - 7500, "off"),   # the same stretch twice
                           (NOW - 600, NOW + 600, "off"),             # still going on by this clock
                           (NOW + 1000, NOW + 2000, "off")])          # not happened yet by this clock
        out = uptime.compute(store, NOW)
        self.assertEqual(sum(d["down_s"] for d in out["days"]), 1500 + 600)
        self.assertEqual(out["outages"], [{"start": NOW - 600, "end": NOW, "kind": "off"},
                                          {"start": NOW - 8500, "end": NOW - 7500, "kind": "off"},
                                          {"start": NOW - 9000, "end": NOW - 8000, "kind": "off"}])
        self.assertTrue(0 <= out["pct_30d"] <= 100)

    def test_a_record_that_begins_in_the_future_has_no_days(self):
        rows(self.store, NOW + 5 * DAY)                               # the clock was set back past the first row
        self.store.add_outages([(NOW + 6 * DAY, NOW + 6 * DAY + 600, "off")])
        self.assertEqual(uptime.compute(self.store, NOW),
                         {"since_ts": NOW + 5 * DAY, "pct_30d": None, "days": [], "outages": []})

    def test_more_downtime_than_time_is_still_a_percentage(self):
        rows(self.store, NOW - 600)
        self.store.add_outages([(NOW - 5000, NOW, "off")])
        out = uptime.compute(self.store, NOW)
        self.assertEqual((out["pct_30d"], out["days"]), (0.0, [{"day": MIDNIGHT, "down_s": 600, "blind_s": 0}]))

    def test_an_unknown_kind_is_not_held_against_the_server(self):
        rows(self.store, MIDNIGHT - DAY)
        self.store.add_outages([(NOW - 900, NOW - 300, "asleep")])
        out = uptime.compute(self.store, NOW)
        self.assertEqual(out["days"][-1], {"day": MIDNIGHT, "down_s": 0, "blind_s": 600})
        self.assertEqual(out["pct_30d"], 100.0)


class DaylightSavingTests(unittest.TestCase):
    """The days are those of the server's own clock: one a year is 23 hours long and one 25."""

    def setUp(self):
        use_tz(self, "Europe/Amsterdam")
        if time.localtime(utc(2026, 7, 1, 12)).tm_hour != 14:
            self.skipTest("this machine has no time zone data")
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_the_day_the_clocks_go_forward_has_23_hours(self):
        store = self.store
        now = utc(2026, 3, 31, 10)                                    # Tuesday noon in Amsterdam
        rows(store, utc(2026, 3, 1))
        short_day = utc(2026, 3, 28, 23)                              # Sunday 29 March, midnight (still winter time)
        next_day = utc(2026, 3, 29, 22)                               # Monday 30 March, midnight (summer time)
        store.add_outages([(short_day - 3600, next_day + 3600, "off")])           # off all Sunday and an hour each side
        out = uptime.compute(store, now)
        days = {d["day"]: d for d in out["days"]}
        self.assertEqual(len(out["days"]), 30)
        self.assertEqual(out["days"][-1]["day"], utc(2026, 3, 30, 22))            # today's midnight
        self.assertEqual(days[short_day]["down_s"], 23 * 3600)
        self.assertEqual(days[short_day - DAY]["down_s"], 3600)
        self.assertEqual(days[next_day]["down_s"], 3600)
        self.assertEqual(sum(d["down_s"] for d in out["days"]), 25 * 3600)
        stamps = [d["day"] for d in out["days"]]
        self.assertEqual(sorted(set(b - a for a, b in zip(stamps, stamps[1:]))), [23 * 3600, DAY])
        self.assertEqual(out["pct_30d"], round(100 * (1 - 25 * 3600 / (now - stamps[0])), 2))

    def test_the_day_the_clocks_go_back_has_25_hours(self):
        store = self.store
        now = utc(2026, 10, 27, 11)                                   # Tuesday noon in Amsterdam
        rows(store, utc(2026, 10, 20))                                # the record began a week ago, at 02:00 there
        long_day = utc(2026, 10, 24, 22)                              # Sunday 25 October, midnight (summer time)
        next_day = utc(2026, 10, 25, 23)                              # Monday 26 October, midnight (winter time)
        store.add_outages([(long_day, next_day, "off"), (next_day + 600, next_day + 900, "blind")])
        out = uptime.compute(store, now)
        days = {d["day"]: d for d in out["days"]}
        self.assertEqual(len(out["days"]), 8)                         # the 20th to the 27th
        self.assertEqual(out["days"][0]["day"], utc(2026, 10, 19, 22))
        self.assertEqual(days[long_day], {"day": int(long_day), "down_s": 25 * 3600, "blind_s": 0})
        self.assertEqual(days[next_day], {"day": int(next_day), "down_s": 0, "blind_s": 300})
        self.assertEqual(sum(d["down_s"] for d in out["days"]), 25 * 3600)
        self.assertEqual(out["pct_30d"], round(100 * (1 - 25 * 3600 / (now - utc(2026, 10, 20))), 2))


class BackfillTests(Base):
    """History written before the outages table existed is searched once for its holes."""

    def old_history(self):
        store = self.store
        t0 = MIDNIGHT - 3 * DAY
        self.t0 = t0
        stamps = list(range(t0, t0 + 600, 60))                        # ten minutes of watching...
        stamps += list(range(t0 + 600 + 120, t0 + 1800, 60))          # ...two minutes missing (a deploy)...
        stamps += list(range(t0 + 1800 + 180, t0 + 7200, 60))         # ...three missing: an outage...
        stamps += list(range(t0 + 4 * 3600, t0 + 5 * 3600, 60))       # ...two hours gone, with a boot in them...
        stamps += list(range(t0 + 8 * 3600, t0 + 9 * 3600, 60))       # ...and three more, the boot noted just after
        rows(store, *stamps)
        store.add_event(t0 - 50000.0, "info", "boot", "Woke up", "The server started.")         # before the record
        store.add_event(t0 + 4 * 3600 - 45.0, "info", "boot", "Woke up after a restart", "x")
        store.add_event(t0 + 4 * 3600 - 40.0, "watch", "service", "Media server stopped", "x")  # not a boot
        store.add_event(t0 + 8 * 3600 + 20.0, "info", "boot", "Woke up after a restart", "x")
        return t0

    def test_holes_in_the_old_history_become_outages(self):
        t0 = self.old_history()
        uptime.note_start(self.store, NOW, "boot-3", None, None, NOW - 30)
        self.assertEqual(saved(self.store), [
            (t0 + 1800.0, t0 + 1980.0, "blind"),                              # three minutes, the same boot
            (t0 + 7200.0, t0 + 4 * 3600 - 45.0, "off"),                       # off until the boot the journal has
            (t0 + 5 * 3600.0, t0 + 8 * 3600.0, "off")])                       # the boot was noted after the hole
        out = uptime.compute(self.store, NOW)
        self.assertEqual(out["since_ts"], float(t0))
        self.assertEqual(out["days"][0], {"day": t0, "down_s": 7200 - 45 + 3 * 3600, "blind_s": 180})

    def test_it_runs_once(self):
        t0 = self.old_history()
        uptime.note_start(self.store, NOW, "boot-3", NOW - 20, "boot-3", NOW - 9000)
        self.assertEqual(len(saved(self.store)), 3)
        self.assertEqual(self.store.get("uptime_backfill"), {"until": NOW, "done": True})
        with self.store.lock:
            self.store.db.execute("DELETE FROM outages")
        rows(self.store, t0 + 20 * 3600)                              # one more hole, were it searched again
        self.store.minute_gaps = lambda *a: self.fail("searched the history a second time")
        uptime.note_start(self.store, NOW + 60, "boot-3", NOW + 40, "boot-3", NOW - 9000)
        self.assertEqual(saved(self.store), [])

    def test_a_first_start_after_a_gap_notes_that_gap_too(self):
        t0 = self.old_history()
        last = t0 + 9 * 3600.0                                        # 1.0 stopped here; 1.1 starts days later
        uptime.note_start(self.store, NOW, "boot-3", last, "boot-3", t0 - 50000.0)
        self.assertEqual(saved(self.store)[-1], (last, NOW, "blind"))
        self.assertEqual(len(saved(self.store)), 4)

    def test_a_search_that_fails_is_tried_again_and_stops_where_it_first_would_have(self):
        t0 = self.old_history()
        util._logged_once.add("uptime-backfill")                      # keep the test output quiet
        store = self.store
        real = store.minute_gaps
        store.minute_gaps = lambda *a: (_ for _ in ()).throw(RuntimeError("database is locked"))
        uptime.note_start(store, NOW, "boot-3", NOW - 7230, "boot-2", NOW - 30)
        self.assertEqual(saved(store), [(NOW - 7230, NOW - 30, "off")])           # today's gap is noted all the same
        self.assertEqual(store.get("uptime_backfill"), {"until": NOW, "done": False})
        store.minute_gaps = real
        rows(store, NOW + 60, NOW + 3600)                             # written by this version: a hole of its own
        uptime.note_start(store, NOW + 3700, "boot-3", NOW + 3690, "boot-3", NOW - 30)
        self.assertEqual([o for o in saved(store) if o[0] < NOW - DAY],
                         [(t0 + 1800.0, t0 + 1980.0, "blind"), (t0 + 7200.0, t0 + 4 * 3600 - 45.0, "off"),
                          (t0 + 5 * 3600.0, t0 + 8 * 3600.0, "off")])
        self.assertEqual(len(saved(store)), 4)                        # the hole after NOW is not this search's to find
        self.assertTrue(store.get("uptime_backfill")["done"])

    def test_several_boots_in_one_hole_end_it_at_the_last(self):
        store = self.store
        t0 = MIDNIGHT - DAY
        rows(store, t0, t0 + 7200)
        store.add_event(t0 + 600.0, "info", "boot", "Woke up after a restart", "x")
        store.add_event(t0 + 3000.0, "info", "boot", "Woke up after a restart", "x")
        uptime.note_start(store, NOW, "boot-3", None, None, None)
        self.assertEqual(saved(store), [(t0 + 60.0, t0 + 3000.0, "off"), (t0 + 3000.0, t0 + 7200.0, "blind")])


class WiringTests(unittest.TestCase):
    """The two places app.py calls: the gap is noted at the start, the hourly task fills the snapshot."""

    def test_a_start_after_a_power_cut_shows_in_the_snapshot(self):
        from helpers import copy_root, write
        from test_app import make_app
        root = copy_root(self)
        now = time.time()
        booted = int(now) - 30                                        # this boot began half a minute ago
        with open(os.path.join(root, "proc/stat")) as fh:
            stat = fh.read()
        write(root, "/proc/stat", stat.replace("btime 1796800000", "btime %d" % booted))
        app, _root = make_app(self, root)
        store = app.store
        self.assertEqual(app.host["boot_ts"], float(booted))
        first = int(now) // 60 * 60 - 5 * DAY
        with store.lock:                                              # five days of history, the disk filling slowly
            store.db.executemany("INSERT INTO minute (ts, n, disk_pct) VALUES (?, 30, ?)",
                                 [(ts, 20.0 + (ts - first) / DAY) for ts in range(first, int(now) - 7200, 60)])
            store.db.commit()
        store.set("last_seen", now - 7200.0)                          # the last run ended two hours ago...
        store.set("boot_id", "an-older-boot")                         # ...in another boot
        app.stop.set()                                                # start() then does everything but the loops
        app.start()
        self.assertEqual(saved(store), [(now - 7200.0, float(booted), "off")])
        app.tick(True)                                                # a first reading: the disks and the battery
        app._task_outlook()
        snap = app.snapshot()
        record = snap["uptime"]
        self.assertEqual(record["since_ts"], float(first))
        self.assertEqual(record["outages"], [{"start": round(now - 7200.0, 1), "end": float(booted), "kind": "off"}])
        self.assertAlmostEqual(sum(d["down_s"] for d in record["days"]), 7170, delta=2)
        self.assertLess(record["pct_30d"], 100.0)
        outlook = snap["forecast"]
        self.assertAlmostEqual(outlook["ts"], now, delta=60)
        self.assertEqual((outlook["disk"]["state"], outlook["disk"]["pct_per_day"]), ("ok", 1.0))
        self.assertGreater(outlook["disk"]["per_day"], 0)             # the main disk's size came from the snapshot
        self.assertEqual(outlook["battery"]["state"], "learning")     # the fixture machine has a battery
        self.assertEqual(len(store.battery_days(0, now)), 1)          # and today's health was written down


if __name__ == "__main__":
    unittest.main()
