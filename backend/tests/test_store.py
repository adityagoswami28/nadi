import os
import tempfile
import shutil
import unittest

import sqlite3

from nadi.store import History, Store, Buckets, SERIES, OUTPUT, RANGES, KEEP_EVENTS, open_store

N = len(SERIES)
BASE = 1797222600          # a whole minute, and a whole 10 s, 5 min, 30 min and 2 h mark? see below


def sample(cpu=None, temp=None, **other):
    values = {name: None for name in SERIES}
    values["cpu_pct"] = cpu
    values["temp_c"] = temp
    values.update(other)
    return tuple(values[name] for name in SERIES)


class BucketTests(unittest.TestCase):
    def test_shape_of_every_range(self):
        expect = {"live": (2, 150), "1h": (10, 360), "24h": (300, 288), "7d": (1800, 336), "30d": (7200, 360)}
        self.assertEqual(RANGES, expect)
        for name, (step, count) in expect.items():
            out = Buckets(name, BASE + 7).result()
            self.assertEqual(out["range"], name)
            self.assertEqual(out["step_s"], step)
            self.assertEqual(len(out["t"]), count)
            self.assertEqual(list(out["series"]), list(OUTPUT))
            for series in out["series"].values():
                self.assertEqual(len(series), count)
                self.assertTrue(all(v is None for v in series))
            self.assertEqual(out["t"][1] - out["t"][0], step)
            self.assertEqual(out["t"][0] % step, 0)                 # bucket starts sit on the grid
            self.assertLessEqual(out["t"][-1], BASE + 7)            # the last bucket holds "now"
            self.assertGreater(out["t"][-1] + step, BASE + 7)

    def test_average_max_and_gaps(self):
        b = Buckets("live", BASE + 9)            # buckets ... BASE+4, BASE+6, BASE+8
        last = b.index(BASE + 8.5)
        self.assertEqual(last, 149)
        b.add(last, sample(cpu=10.0, temp=50.0, rx_bps=1000))
        b.add(last, sample(cpu=30.0, temp=None, rx_bps=2001))
        b.add(b.index(BASE + 4), sample(cpu=5.04))
        self.assertIsNone(b.index(BASE + 10))    # the future
        self.assertIsNone(b.index(BASE - 400))   # too old
        out = b.result()["series"]
        self.assertEqual(out["cpu_pct"][-3:], [5.0, None, 20.0])
        self.assertEqual(out["cpu_pct_max"][-3:], [5.0, None, 30.0])
        self.assertEqual(out["temp_c"][-3:], [None, None, 50.0])     # a missing reading doesn't drag it down
        self.assertEqual(out["temp_c_max"][-1], 50.0)
        self.assertEqual(out["rx_bps"][-1], 1500)                    # rates are whole numbers
        self.assertIsNone(out["mem_pct"][-1])


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.history = History(self.store)

    def test_live_and_1h_from_the_ring_with_a_gap(self):
        h = self.history
        # 20 s of samples, a 40 s hole (Nadi was not running), then 10 s more.
        for i in range(10):
            h.add(BASE + i * 2, sample(cpu=10.0 + i, temp=40.0, load1=0.5))
        for i in range(5):
            h.add(BASE + 60 + i * 2, sample(cpu=50.0, temp=60.0, load1=1.5))
        now = BASE + 69
        live = h.query("live", now)
        self.assertEqual(live["step_s"], 2)
        at = {t: i for i, t in enumerate(live["t"])}
        self.assertEqual(live["series"]["cpu_pct"][at[BASE]], 10.0)
        self.assertEqual(live["series"]["cpu_pct"][at[BASE + 18]], 19.0)
        for t in range(BASE + 20, BASE + 60, 2):
            for name in OUTPUT:
                self.assertIsNone(live["series"][name][at[t]], (name, t))
        self.assertEqual(live["series"]["cpu_pct"][at[BASE + 68]], 50.0)

        hour = h.query("1h", now)
        at = {t: i for i, t in enumerate(hour["t"])}
        self.assertEqual(hour["series"]["cpu_pct"][at[BASE]], 12.0)          # mean of 10..14
        self.assertEqual(hour["series"]["cpu_pct_max"][at[BASE]], 14.0)
        self.assertEqual(hour["series"]["cpu_pct"][at[BASE + 10]], 17.0)
        self.assertIsNone(hour["series"]["cpu_pct"][at[BASE + 20]])
        self.assertIsNone(hour["series"]["temp_c_max"][at[BASE + 50]])
        self.assertEqual(hour["series"]["temp_c"][at[BASE + 60]], 60.0)
        self.assertEqual(hour["series"]["load1"][at[BASE + 60]], 1.5)

    def test_the_last_bucket_is_the_newest_sample_not_an_empty_slot(self):
        h = self.history
        h.add(BASE + 1.0, sample(cpu=7.0))
        # Asked at BASE+2.4: the slot starting at BASE+2 has no sample yet.
        live = h.query("live", BASE + 2.4)
        self.assertEqual(live["t"][-1], BASE)
        self.assertEqual(live["series"]["cpu_pct"][-1], 7.0)
        hour = h.query("1h", BASE + 11.0)
        self.assertEqual(hour["t"][-1], BASE)
        self.assertEqual(hour["series"]["cpu_pct"][-1], 7.0)
        # Long after the last sample (Nadi stalled): the end follows the clock and shows the hole.
        stale = h.query("live", BASE + 60)
        self.assertEqual(stale["t"][-1], BASE + 60)
        self.assertIsNone(stale["series"]["cpu_pct"][-1])

    def test_minutes_are_rolled_up_and_stored(self):
        h = self.history
        for i in range(30):                                   # one full minute
            flushed = h.add(BASE + i * 2, sample(cpu=float(i), temp=50.0 + (i % 3)))
            self.assertFalse(flushed)
        self.assertTrue(h.add(BASE + 60, sample(cpu=100.0, temp=70.0)))     # the next minute starts
        rows = self.store.minute_rows(BASE, BASE + 60)
        self.assertEqual(len(rows), 1)
        ts, values, maxes = rows[0]
        self.assertEqual(ts, BASE)
        self.assertAlmostEqual(values[SERIES.index("cpu_pct")], 14.5)
        self.assertEqual(list(maxes), [29.0, 52.0])
        self.assertIsNone(values[SERIES.index("mem_pct")])

    def test_long_ranges_come_from_minute_rows_with_gaps_as_null(self):
        store = self.store
        day = Buckets("24h", BASE)
        t0 = day.start
        # Bucket 0: two minutes. Bucket 1: nothing (the server was off). Bucket 2: one minute.
        store.write_minute(t0, 30, sample(cpu=10.0, temp=50.0), [40.0, 55.0])
        store.write_minute(t0 + 60, 30, sample(cpu=20.0, temp=52.0), [90.0, 61.0])
        store.write_minute(t0 + 600, 30, sample(cpu=7.0, temp=None), [9.0, None])
        out = self.history.query("24h", BASE)
        self.assertEqual(out["t"][0], t0)
        self.assertEqual(out["series"]["cpu_pct"][:4], [15.0, None, 7.0, None])
        self.assertEqual(out["series"]["cpu_pct_max"][:4], [90.0, None, 9.0, None])
        self.assertEqual(out["series"]["temp_c"][:4], [51.0, None, None, None])
        self.assertEqual(out["series"]["temp_c_max"][:4], [61.0, None, None, None])
        for name in OUTPUT:
            self.assertIsNone(out["series"][name][1])

        week = self.history.query("7d", BASE)
        self.assertEqual(len(week["t"]), 336)
        i = int((t0 - week["t"][0]) // 1800)
        self.assertEqual(week["series"]["cpu_pct_max"][i], 90.0)
        month = self.history.query("30d", BASE)
        self.assertEqual(len(month["t"]), 360)
        self.assertEqual(sum(1 for v in month["series"]["cpu_pct"] if v is not None), 1)

    def test_the_minute_in_progress_shows_in_long_ranges(self):
        h = self.history
        h.add(BASE + 2, sample(cpu=40.0, temp=45.0))
        out = h.query("24h", BASE + 4)
        self.assertEqual(out["series"]["cpu_pct"][-1], 40.0)
        self.assertEqual(out["series"]["cpu_pct_max"][-1], 40.0)

    def test_1h_backfills_from_minute_rows_after_a_restart(self):
        store = self.store
        store.write_minute(BASE - 600, 30, sample(cpu=11.0, temp=44.0), [35.0, 48.0])
        h = History(store)                                    # a fresh start: the ring is empty
        h.add(BASE, sample(cpu=3.0, temp=41.0))
        out = h.query("1h", BASE + 1)
        at = {t: i for i, t in enumerate(out["t"])}
        for offset in range(0, 60, 10):                       # the stored minute fills its six buckets
            self.assertEqual(out["series"]["cpu_pct"][at[BASE - 600 + offset]], 11.0)
            self.assertEqual(out["series"]["cpu_pct_max"][at[BASE - 600 + offset]], 35.0)
        self.assertIsNone(out["series"]["cpu_pct"][at[BASE - 540]])
        self.assertEqual(out["series"]["cpu_pct"][at[BASE]], 3.0)

    def test_flush_keeps_the_part_minute(self):
        h = self.history
        h.add(BASE + 2, sample(cpu=8.0))
        h.flush()
        self.assertEqual(len(self.store.minute_rows(BASE, BASE + 60)), 1)
        h.flush()                                             # nothing left: harmless

    def test_a_restart_inside_a_minute_keeps_both_halves(self):
        h = self.history
        h.add(BASE + 2, sample(cpu=10.0, temp=50.0, load1=1.0))
        h.add(BASE + 4, sample(cpu=20.0, temp=70.0))
        h.flush()                                             # Nadi stops (a deploy)...
        again = History(self.store)                           # ...and is back within the same minute
        again.add(BASE + 30, sample(cpu=40.0, temp=40.0, ssd_c=33.0))
        again.add(BASE + 62, sample(cpu=1.0))                 # the minute is over: its row is written
        rows = self.store.minute_rows(BASE, BASE + 60)
        self.assertEqual(len(rows), 1)
        _ts, values, maxes = rows[0]
        at = {name: values[i] for i, name in enumerate(SERIES)}
        self.assertAlmostEqual(at["cpu_pct"], (10 + 20 + 40) / 3.0)      # used to be 40: the first half was lost
        self.assertAlmostEqual(at["temp_c"], (50 + 70 + 40) / 3.0)
        self.assertEqual((at["load1"], at["ssd_c"]), (1.0, 33.0))        # a reading only one half had
        self.assertIsNone(at["fan_rpm"])
        self.assertEqual(list(maxes), [40.0, 70.0])
        self.assertEqual(self.store.db.execute("SELECT n FROM minute WHERE ts = ?", (BASE,)).fetchone()[0], 3)

    def test_ring_holds_one_hour(self):
        h = self.history
        for i in range(2000):
            h.add(BASE + i * 2, sample(cpu=1.0))
        self.assertEqual(len(h.ring), 1800)


class StoreTests(unittest.TestCase):
    def test_persists_in_a_file(self):
        tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "nadi.db")
        store = Store(path)
        store.set("boot_id", "abc")
        store.add_event(100.0, "info", "boot", "Woke up", "The server started.")
        store.write_minute(BASE, 30, sample(cpu=5.0), [9.0, None])
        store.close()
        again = Store(path)
        self.addCleanup(again.close)
        self.assertEqual(again.get("boot_id"), "abc")
        self.assertIsNone(again.get("missing"))
        self.assertEqual(again.recent_events(), [{"ts": 100.0, "level": "info", "kind": "boot",
                                                  "title": "Woke up", "detail": "The server started.", "link": None}])
        self.assertEqual(len(again.minute_rows(BASE, BASE + 60)), 1)
        mode = again.db.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertEqual(mode, "wal")

    def test_events_newest_first_and_capped(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        with store.lock:
            store.db.executemany(
                "INSERT INTO events (ts, level, kind, title, detail) VALUES (?, 'info', 'nadi', ?, '')",
                [(float(i), "event %d" % i) for i in range(KEEP_EVENTS + 50)])
        store.add_event(1e9, "warn", "power", "Running on battery", "x")
        self.assertEqual(store.event_count(), KEEP_EVENTS)
        recent = store.recent_events(40)
        self.assertEqual(len(recent), 40)
        self.assertEqual(recent[0]["title"], "Running on battery")
        self.assertEqual(recent[1]["title"], "event %d" % (KEEP_EVENTS + 49))
        self.assertTrue(all(recent[i]["ts"] >= recent[i + 1]["ts"] for i in range(39)))

    def test_prune_drops_minutes_older_than_90_days(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        store.write_minute(BASE - 91 * 86400, 30, sample(cpu=1.0), [1.0, None])
        store.write_minute(BASE - 89 * 86400, 30, sample(cpu=2.0), [2.0, None])
        store.prune(BASE)
        rows = store.minute_rows(0, BASE + 60)
        self.assertEqual([r[0] for r in rows], [BASE - 89 * 86400])

    def test_prune_drops_outages_older_than_the_history(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        store.add_outages([(BASE - 95 * 86400, BASE - 91 * 86400, "off"),        # over before the history begins
                           (BASE - 92 * 86400, BASE - 89 * 86400, "off"),        # ends inside it: kept
                           (BASE - 3600, BASE - 3000, "blind")])
        store.prune(BASE)
        self.assertEqual(store.outages(0, BASE), [(BASE - 92 * 86400, BASE - 89 * 86400, "off"),
                                                  (BASE - 3600, BASE - 3000, "blind")])


class OutlookRowsTests(unittest.TestCase):
    """The rows the outlook and the uptime record read and write (forecast.py, uptime.py)."""

    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_outages_are_known_by_their_start(self):
        store = self.store
        self.assertEqual(store.outages(0, BASE), [])
        self.assertIsNone(store.first_minute())               # no minute row yet
        store.add_outages([(BASE - 900, BASE - 600, "blind"), (BASE - 5000, BASE - 4000, "off")])
        store.add_outages([(BASE - 900, BASE - 500, "off")])                    # the same one, noted again
        self.assertEqual(store.outages(0, BASE), [(BASE - 5000, BASE - 4000, "off"), (BASE - 900, BASE - 500, "off")])
        self.assertEqual(store.outages(0, BASE, newest=1), [(BASE - 900, BASE - 500, "off")])
        self.assertEqual(store.outages(BASE - 4000, BASE), [(BASE - 900, BASE - 500, "off")])   # over by then
        self.assertEqual(store.outages(0, BASE - 5000), [])                                     # not begun yet

    def test_outages_and_their_mark_are_saved_together(self):
        store = self.store
        store.add_outages([(1.0, 500.0, "off")], state=("searched", {"done": True}))
        self.assertEqual(store.get("searched"), {"done": True})
        with self.assertRaises(Exception):
            store.add_outages([(2.0, 600.0, "off"), (3.0, None, "off")], state=("searched", "twice"))
        self.assertEqual(store.outages(0, BASE), [(1.0, 500.0, "off")])         # nothing of the failed step stays
        self.assertEqual(store.get("searched"), {"done": True})

    def test_the_battery_keeps_one_row_a_day(self):
        store = self.store
        day = BASE // 86400 * 86400
        store.note_battery(day, 93.0, 70)
        store.note_battery(day, 94.0, None)                   # a second reading the same day: the mean
        store.note_battery(day, 95.0, 71)
        store.note_battery(day - 86400, 96.5, 69)
        self.assertEqual(store.battery_days(day - 86400, day), [(day - 86400, 96.5, 69, 1), (day, 94.0, 71, 3)])
        self.assertEqual(store.battery_days(day, day + 86400), [(day, 94.0, 71, 3)])

    def test_holes_between_minute_rows_are_found_in_sql(self):
        store = self.store
        for ts in (BASE, BASE + 60, BASE + 240, BASE + 300, BASE + 3600, BASE + 3780, BASE + 9000):
            store.write_minute(ts, 30, sample(cpu=1.0), [1.0, None])
        self.assertEqual(store.first_minute(), BASE)
        self.assertEqual(store.minute_gaps(240, BASE + 9000),
                         [(BASE + 300, BASE + 3600), (BASE + 3780, BASE + 9000)])
        self.assertEqual(store.minute_gaps(180, BASE + 8000),                    # rows after `until` are not looked at
                         [(BASE + 60, BASE + 240), (BASE + 300, BASE + 3600), (BASE + 3600, BASE + 3780)])

    def test_the_disk_is_averaged_by_day_in_sql(self):
        store = self.store
        now = BASE + 30
        for ts, pct in ((BASE, 12.0), (BASE - 60, 14.0),                         # the last 24 hours
                        (BASE - 86400, 10.0), (BASE - 86400 - 120, None),        # the 24 hours before: one reading
                        (BASE - 5 * 86400, 8.0), (BASE - 40 * 86400, 1.0)):      # five days back, and too old
            store.write_minute(ts, 30, sample(disk_pct=pct), [None, None])
        self.assertEqual(store.disk_days(now, 30), [
            (1, BASE - 5 * 86400, BASE - 5 * 86400, BASE - 5 * 86400, 8.0),
            (1, BASE - 86400, BASE - 86400, BASE - 86400, 10.0),
            (2, BASE - 60, BASE, BASE - 30, 13.0)])
        self.assertEqual(store.event_times("boot"), [])
        store.add_event(200.0, "info", "boot", "Woke up", "x")
        store.add_event(100.0, "info", "boot", "Woke up", "x")
        store.add_event(150.0, "info", "nadi", "Nadi is watching", "x")
        self.assertEqual(store.event_times("boot"), [100.0, 200.0])

    def test_a_history_file_from_1_0_gains_the_new_tables(self):
        tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "nadi.db")
        old = Store(path)
        old.write_minute(BASE, 30, sample(cpu=5.0), [9.0, None])
        with old.lock:
            old.db.execute("DROP TABLE outages")              # what a file written by 1.0 looks like
            old.db.execute("DROP TABLE battery_day")
        old.close()
        again = Store(path)
        self.addCleanup(again.close)
        again.add_outages([(BASE - 900, BASE - 600, "blind")])
        again.note_battery(BASE // 86400 * 86400, 93.0, 70)
        self.assertEqual(len(again.outages(0, BASE)), 1)
        self.assertEqual(len(again.minute_rows(BASE, BASE + 60)), 1)


class BrokenStore(Store):
    """A store on a full disk or a damaged file: every write and every read of saved rows fails."""

    def __init__(self):
        super().__init__(":memory:")
        self.broken = False

    def _fail(self, *args, **kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    def break_it(self):
        self.broken = True
        for name in ("set", "add_event", "write_minute", "prune", "minute_rows", "fill", "recent_events", "get",
                     "first_minute", "disk_days", "note_battery", "battery_days", "minute_gaps", "event_times",
                     "add_outages", "outages"):
            setattr(self, name, self._fail)


class UnusableDataFolderTests(unittest.TestCase):
    """Nadi must come up and show live readings whatever state its data folder is in."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_good_folder_has_no_problem(self):
        store, problem = open_store(os.path.join(self.tmp, "nadi.db"))
        self.addCleanup(store.close)
        self.assertIsNone(problem)
        store.set("x", 1)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "nadi.db")))

    def test_a_damaged_file_is_set_aside_and_a_new_one_started(self):
        path = os.path.join(self.tmp, "nadi.db")
        for suffix, junk in (("", b"this is not a database " * 400), ("-wal", b"old wal"), ("-shm", b"old shm")):
            with open(path + suffix, "wb") as fh:
                fh.write(junk)
        with self.assertRaises(sqlite3.DatabaseError):
            Store(path)                                       # what used to stop Nadi from starting
        store, problem = open_store(path)
        self.assertEqual(problem[0], "History started again")
        self.assertIn("nadi.db.broken", problem[1])
        self.assertNotIn("\u2014", problem[1])
        store.set("boot_id", "abc")
        store.write_minute(BASE, 30, sample(cpu=5.0), [9.0, None])
        store.close()
        with open(path + ".broken", "rb") as fh:              # the damaged file is kept, not deleted
            self.assertTrue(fh.read().startswith(b"this is not a database"))
        with open(path + ".broken-wal", "rb") as fh:          # and its journal went with it
            self.assertEqual(fh.read(), b"old wal")
        again, problem = open_store(path)                     # the new file is a real one
        self.addCleanup(again.close)
        self.assertIsNone(problem)
        self.assertEqual(again.get("boot_id"), "abc")

    def test_a_folder_that_cannot_be_used_falls_back_to_memory(self):
        store, problem = open_store(os.path.join(self.tmp, "no", "such", "folder", "nadi.db"))
        self.addCleanup(store.close)
        self.assertEqual(problem[0], "History is not being saved")
        self.assertIn("unable to open database file", problem[1])
        store.add_event(1.0, "watch", "nadi", problem[0], problem[1])    # it works, in memory
        self.assertEqual(store.event_count(), 1)

    def test_charts_fall_back_to_memory_when_the_file_cannot_be_read(self):
        from nadi import util
        util._logged_once.add("history-read")                 # keep the test output quiet
        store = BrokenStore()
        self.addCleanup(store.close)
        h = History(store)
        h.add(BASE + 1, sample(cpu=4.0))
        store.break_it()
        self.assertEqual(h.query("1h", BASE + 2)["series"]["cpu_pct"][-1], 4.0)
        self.assertEqual(h.query("24h", BASE + 2)["series"]["cpu_pct"][-1], 4.0)   # the minute in progress
        with self.assertRaises(sqlite3.OperationalError):
            h.add(BASE + 61, sample(cpu=6.0))                 # the caller guards this one
        self.assertEqual(h.query("live", BASE + 62)["series"]["cpu_pct"][-1], 6.0)  # but the sample is kept


if __name__ == "__main__":
    unittest.main()
