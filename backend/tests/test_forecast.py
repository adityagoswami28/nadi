import random
import sqlite3
import unittest

from nadi import forecast, util
from nadi.store import Store

from test_store import BrokenStore

DAY = 86400
NOW = 1797222600.0
TODAY = int(NOW // DAY) * DAY
SIZE = 400 * 10 ** 9         # what the main disk can hold: used + free
MARKS = {"battery_health": 70, "disk_days": 14}
NO_BATTERY = {"present": False, "health_pct": None, "cycles": None}

LEARNING_DISK = {"state": "learning", "days_to_full": None, "full_ts": None, "per_day": None,
                 "pct_per_day": None, "basis_days": 0.0}
LEARNING_BATTERY = {"state": "learning", "per_year_pct": None, "months_to_limit": None, "basis_days": 0.0}
NONE_BATTERY = dict(LEARNING_BATTERY, state="none")


def snap(pct=50.0, battery=None):
    """The parts of a snapshot the outlook reads: the disks and the battery."""
    used = int(SIZE * pct / 100.0)
    return {
        "disks": [{"mount": "/boot", "label": "Boot", "total": 2 * 10 ** 9, "used": 10 ** 8, "free": 10 ** 9,
                   "pct": 9.1},
                  {"mount": "/", "label": "Main disk", "total": SIZE + 20 * 10 ** 9, "used": used, "free": SIZE - used,
                   "pct": pct}],
        "battery": dict(battery or NO_BATTERY),
    }


def disk_history(store, days, pct_at, step=1800, now=NOW):
    """Minute rows over the last `days` days, one every `step` seconds. `pct_at(age in days)` is the disk's fill."""
    stamps = range(int(now) - 30, int(now - days * DAY), -step)
    with store.lock:
        store.db.executemany("INSERT INTO minute (ts, n, disk_pct) VALUES (?, 30, ?)",
                             [(ts, pct_at((now - ts) / DAY)) for ts in stamps])
        store.db.commit()


def battery_history(store, days, health_at, today=TODAY):
    """One battery row for each of the `days` days before today. `health_at(days ago)` is the health."""
    for back in range(1, days + 1):
        store.note_battery(today - back * DAY, health_at(back), 70)


class Base(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def disk(self, pct=50.0):
        return forecast.compute(self.store, NOW, snap(pct), MARKS)["disk"]

    def battery(self, health=93.8, marks=MARKS, now=NOW):
        battery = {"present": True, "health_pct": health, "cycles": 72}
        return forecast.compute(self.store, now, snap(battery=battery), marks)["battery"]


class DiskTests(Base):
    def test_a_first_start_is_learning(self):
        out = forecast.compute(self.store, NOW, snap(), MARKS)
        self.assertEqual(out, {"ts": NOW, "disk": LEARNING_DISK, "battery": NONE_BATTERY})
        self.assertEqual(list(out["disk"]),
                         ["state", "days_to_full", "full_ts", "per_day", "pct_per_day", "basis_days"])
        self.assertEqual(forecast.empty(), {"ts": None, "disk": LEARNING_DISK, "battery": LEARNING_BATTERY})

    def test_less_than_three_days_is_learning_but_says_how_far_it_is(self):
        disk_history(self.store, 2, lambda age: 50.0 - age * 5.0)            # growing fast: still no guess
        self.assertEqual(self.disk(), dict(LEARNING_DISK, basis_days=2.0))
        disk_history(self.store, 0.5, lambda age: 50.0, now=NOW - 2 * DAY)   # half a day more
        self.assertEqual(self.disk(), dict(LEARNING_DISK, basis_days=2.5))

    def test_a_growing_disk_gets_a_date(self):
        disk_history(self.store, 10, lambda age: 50.0 - age * 1.0)           # one percent a day, 50 % today
        out = self.disk(50.0)
        self.assertEqual(out, {"state": "ok", "days_to_full": 50.0, "full_ts": NOW + 50 * DAY,
                               "per_day": SIZE // 100, "pct_per_day": 1.0, "basis_days": 10.0})
        self.assertIsInstance(out["per_day"], int)

    def test_three_days_are_enough(self):
        disk_history(self.store, 3, lambda age: 50.0 - age * 2.0)
        out = self.disk(50.0)
        self.assertEqual((out["state"], out["days_to_full"], out["pct_per_day"], out["basis_days"]),
                         ("ok", 25.0, 2.0, 3.0))

    def test_the_date_starts_from_todays_reading(self):
        disk_history(self.store, 10, lambda age: 50.0 - age * 1.0)
        out = self.disk(80.0)                                 # a big download an hour ago: the line has not caught up
        self.assertEqual((out["state"], out["days_to_full"], out["full_ts"]), ("ok", 20.0, NOW + 20 * DAY))

    def test_a_disk_that_does_not_grow_is_steady(self):
        disk_history(self.store, 30, lambda age: 12.1)
        self.assertEqual(self.disk(12.1), {"state": "steady", "days_to_full": None, "full_ts": None,
                                           "per_day": 0, "pct_per_day": 0.0, "basis_days": 30.0})

    def test_more_than_ten_years_away_is_steady(self):
        disk_history(self.store, 30, lambda age: 50.0 - age * 0.01)          # 5000 days to go
        out = self.disk(50.0)
        self.assertEqual((out["state"], out["days_to_full"], out["full_ts"]), ("steady", None, None))
        self.assertEqual((out["per_day"], out["pct_per_day"]), (SIZE // 10000, 0.01))    # the growth is still told
        with self.store.lock:
            self.store.db.execute("DELETE FROM minute")
        disk_history(self.store, 30, lambda age: 50.0 - age * 0.02)          # 2500 days: just a date worth giving
        out = self.disk(50.0)
        self.assertEqual((out["state"], out["days_to_full"]), ("ok", 2500.0))

    def test_a_falling_disk_is_shrinking(self):
        disk_history(self.store, 12, lambda age: 50.0 + age * 0.5)
        self.assertEqual(self.disk(50.0), {"state": "shrinking", "days_to_full": None, "full_ts": None,
                                           "per_day": -SIZE // 200, "pct_per_day": -0.5, "basis_days": 12.0})

    def test_a_fall_too_slow_to_matter_is_steady(self):
        disk_history(self.store, 30, lambda age: 50.0 + age * 0.01)
        self.assertEqual(self.disk(50.0)["state"], "steady")

    def test_a_full_disk_is_full_today(self):
        disk_history(self.store, 10, lambda age: 100.0 - age * 1.0)
        for pct in (100.0, 100.4):                            # a rounding slip past 100 is still "today"
            out = self.disk(pct)
            self.assertEqual((out["state"], out["days_to_full"], out["full_ts"]), ("ok", 0.0, NOW))

    def test_only_the_last_thirty_days_count(self):
        # Grew fast two months ago, has stood still for the last 30 days.
        disk_history(self.store, 60, lambda age: 50.0 if age <= 30 else 50.0 - (age - 30) * 1.0)
        out = self.disk(50.0)
        self.assertEqual((out["state"], out["pct_per_day"], out["basis_days"]), ("steady", 0.0, 30.0))

    def test_days_without_readings_are_not_counted_as_history(self):
        # The server ran for an hour ten days ago and for an hour today: two days of readings.
        disk_history(self.store, 1 / 24.0, lambda age: 40.0, now=NOW - 10 * DAY)
        disk_history(self.store, 1 / 24.0, lambda age: 50.0)
        self.assertEqual(self.disk(), dict(LEARNING_DISK, basis_days=2.0))
        for back in (3, 6):                                   # two more such days: four in all
            disk_history(self.store, 1 / 24.0, lambda age, back=back: 50.0 - back, now=NOW - back * DAY)
        out = self.disk(50.0)
        self.assertEqual((out["state"], out["pct_per_day"], out["days_to_full"], out["basis_days"]),
                         ("ok", 1.0, 50.0, 4.0))

    def test_a_reading_that_is_missing_is_left_out(self):
        disk_history(self.store, 10, lambda age: None if int(age * 48) % 3 == 0 else 50.0 - age * 1.0)
        out = self.disk(50.0)
        self.assertEqual((out["state"], out["pct_per_day"], out["days_to_full"]), ("ok", 1.0, 50.0))
        with self.store.lock:
            self.store.db.execute("UPDATE minute SET disk_pct = NULL")
        self.assertEqual(self.disk(50.0), LEARNING_DISK)      # a machine whose disk can't be read

    def test_without_a_main_disk_in_the_snapshot_the_history_stands_in(self):
        disk_history(self.store, 10, lambda age: 50.0 - age * 1.0)
        for view in ({"disks": [], "battery": NO_BATTERY}, {"battery": NO_BATTERY}, {},
                     {"disks": [{"mount": "/", "used": None, "free": None, "pct": None}]}):
            out = forecast.compute(self.store, NOW, view, MARKS)["disk"]
            self.assertEqual((out["state"], out["per_day"], out["pct_per_day"]), ("ok", None, 1.0))
            self.assertAlmostEqual(out["days_to_full"], 50.5, delta=0.1)     # from the newest day's average

    def test_a_noisy_or_tiny_history_never_gives_a_negative_or_absurd_date(self):
        rng = random.Random(7)
        shapes = (lambda age: 12.1 + rng.choice((0.0, 0.1)),                 # the last digit flickering
                  lambda age: round(rng.uniform(5, 95), 1),                  # nonsense
                  lambda age: 99.9 + rng.choice((0.0, 0.1)),                 # all but full
                  lambda age: 40.0 if age > 0.3 else 70.0,                   # one big step just now
                  lambda age: 70.0 if age > 0.3 else 40.0)                   # a big clean-up just now
        for days in (0.01, 1, 3, 3.2, 8, 30, 45):
            for shape in shapes:
                store = Store(":memory:")
                disk_history(store, days, shape)
                for pct in (0.0, 12.1, 100.0, None):
                    view = snap(pct or 0.0)
                    view["disks"][1]["pct"] = pct
                    out = forecast.compute(store, NOW, view, MARKS)["disk"]
                    self.assertIn(out["state"], ("learning", "steady", "shrinking", "ok"))
                    if out["state"] == "ok":
                        self.assertTrue(0 <= out["days_to_full"] <= 3650, out)
                        self.assertAlmostEqual(out["full_ts"], NOW + out["days_to_full"] * DAY, delta=DAY / 10)
                        self.assertGreater(out["pct_per_day"] + 0.005, 0)
                    else:
                        self.assertIsNone(out["days_to_full"])
                        self.assertIsNone(out["full_ts"])
                    if out["state"] == "learning":
                        self.assertEqual((out["per_day"], out["pct_per_day"]), (None, None))
                        self.assertLess(out["basis_days"], 3)
                    else:
                        self.assertTrue(3 <= out["basis_days"] <= 30, out)
                store.close()


class BatteryTests(Base):
    def test_no_battery(self):
        out = forecast.compute(self.store, NOW, snap(), MARKS)
        self.assertEqual(out["battery"], NONE_BATTERY)
        self.assertEqual(list(out["battery"]), ["state", "per_year_pct", "months_to_limit", "basis_days"])
        self.assertEqual(self.store.battery_days(0, TODAY), [])              # and nothing is written down

    def test_each_run_keeps_todays_row(self):
        self.assertEqual(self.battery(93.0), LEARNING_BATTERY)
        self.assertEqual(self.battery(94.0, now=NOW + 3600), LEARNING_BATTERY)          # an hour later, the same day
        self.assertEqual(self.store.battery_days(0, TODAY), [(TODAY, 93.5, 72, 2)])
        self.assertEqual(self.battery(93.0, now=NOW + DAY), dict(LEARNING_BATTERY, basis_days=1.0))
        self.assertEqual([row[0] for row in self.store.battery_days(0, TODAY + DAY)], [TODAY, TODAY + DAY])

    def test_less_than_fourteen_days_is_learning(self):
        battery_history(self.store, 13, lambda back: 93.8 + back * 0.5)      # falling fast: still no guess
        self.assertEqual(self.battery(93.8), dict(LEARNING_BATTERY, basis_days=13.0))
        self.store.note_battery(TODAY - 14 * DAY, 100.8, 70)
        self.assertEqual(self.battery(93.8)["state"], "ok")

    def test_a_wearing_battery(self):
        battery_history(self.store, 60, lambda back: 93.8 + back * 0.02)
        out = self.battery(93.8)
        self.assertEqual(out, {"state": "ok", "per_year_pct": -7.3, "months_to_limit": 39, "basis_days": 60.0})
        self.assertIsInstance(out["months_to_limit"], int)

    def test_the_limit_comes_from_the_thresholds(self):
        battery_history(self.store, 60, lambda back: 93.8 + back * 0.02)
        self.assertEqual(self.battery(93.8, {"battery_health": 85})["months_to_limit"], 14)
        self.assertEqual(self.battery(93.8, {"battery_health": 93.8})["months_to_limit"], 0)
        self.assertEqual(self.battery(93.8, {"battery_health": 99})["months_to_limit"], 0)      # already past it
        for marks in (None, {}, {"battery_health": None}, {"battery_health": "low"}, [70]):
            out = self.battery(93.8, marks)
            self.assertEqual((out["state"], out["per_year_pct"], out["months_to_limit"]), ("ok", -7.3, None))

    def test_a_battery_that_holds_is_steady(self):
        battery_history(self.store, 90, lambda back: 93.5)
        self.assertEqual(self.battery(93.5), {"state": "steady", "per_year_pct": 0.0, "months_to_limit": None,
                                              "basis_days": 90.0})

    def test_a_wobbling_reading_is_not_wear(self):
        battery_history(self.store, 14, lambda back: 93.5 if back > 7 else 93.2)       # one small step down
        out = self.battery(93.2)
        self.assertEqual((out["state"], out["months_to_limit"]), ("steady", None))
        self.assertLess(out["per_year_pct"], 0)               # the number is told, the alarm is not raised

    def test_a_rising_reading_is_steady(self):
        battery_history(self.store, 40, lambda back: 93.0 - back * 0.05)
        out = self.battery(93.0)
        self.assertEqual((out["state"], out["months_to_limit"]), ("steady", None))
        self.assertGreater(out["per_year_pct"], 0)

    def test_more_than_ten_years_to_the_limit_is_no_date(self):
        battery_history(self.store, 180, lambda back: 99.0 + back * 0.004)
        out = self.battery(99.0)                              # 29 points to lose at 1.5 a year
        self.assertEqual(out, {"state": "ok", "per_year_pct": -1.5, "months_to_limit": None, "basis_days": 180.0})

    def test_only_the_last_180_days_count(self):
        # Wore fast last year, has held for the last 180 days.
        battery_history(self.store, 300, lambda back: 90.0 if back <= 180 else 90.0 + (back - 180) * 0.1)
        self.assertEqual(self.battery(90.0), {"state": "steady", "per_year_pct": 0.0, "months_to_limit": None,
                                              "basis_days": 180.0})
        self.assertEqual(len(self.store.battery_days(0, TODAY)), 301)        # the older days are kept, just not used

    def test_days_without_readings_are_not_counted_as_history(self):
        for back in (40, 25, 3):                              # the server was mostly off
            self.store.note_battery(TODAY - back * DAY, 95.0, 70)
        self.assertEqual(self.battery(93.0), dict(LEARNING_BATTERY, basis_days=4.0))

    def test_rows_from_a_clock_that_ran_ahead_are_ignored(self):
        battery_history(self.store, 30, lambda back: 93.5)
        for ahead in range(1, 40):
            self.store.note_battery(TODAY + ahead * DAY, 60.0 - ahead, 99)
        self.assertEqual(self.battery(93.5), {"state": "steady", "per_year_pct": 0.0, "months_to_limit": None,
                                              "basis_days": 30.0})

    def test_a_health_reading_that_is_missing_now(self):
        battery_history(self.store, 60, lambda back: 93.8 + back * 0.02)
        view = snap(battery={"present": True, "health_pct": None, "cycles": None})
        out = forecast.compute(self.store, NOW, view, MARKS)["battery"]
        self.assertEqual(out, {"state": "ok", "per_year_pct": -7.3, "months_to_limit": 39, "basis_days": 59.0})
        self.assertEqual(self.store.battery_days(TODAY, TODAY), [])          # nothing made up for today

    def test_a_battery_that_never_tells_its_health_has_no_outlook(self):
        for battery in ({"present": True, "health_pct": None, "cycles": None}, {"present": True},
                        {"present": True, "health_pct": "good"}, {"present": True, "health_pct": True}):
            out = forecast.compute(self.store, NOW, snap(battery=battery), MARKS)["battery"]
            self.assertEqual(out, NONE_BATTERY)

    def test_a_noisy_history_never_gives_a_negative_date(self):
        rng = random.Random(11)
        for days in (1, 13, 14, 15, 60, 180, 250):
            for shape in (lambda back: round(rng.uniform(60, 100), 1), lambda back: 93.0 + rng.choice((0.0, 0.1)),
                          lambda back: 71.0 + back * 0.3, lambda back: 60.0 + back * 0.3):
                store = Store(":memory:")
                battery_history(store, days, shape)
                view = snap(battery={"present": True, "health_pct": shape(0), "cycles": 5})
                out = forecast.compute(store, NOW, view, MARKS)["battery"]
                self.assertIn(out["state"], ("learning", "steady", "ok"))
                if out["state"] == "learning":
                    self.assertEqual((out["per_year_pct"], out["months_to_limit"]), (None, None))
                    self.assertLess(out["basis_days"], 14)
                if out["state"] != "ok":
                    self.assertIsNone(out["months_to_limit"])
                elif out["months_to_limit"] is not None:
                    self.assertTrue(0 <= out["months_to_limit"] <= 120, out)
                    self.assertLess(out["per_year_pct"], 0)
                store.close()


class BrokenTests(Base):
    def setUp(self):
        super().setUp()
        for key in ("forecast-disk", "forecast-battery", "forecast-battery-save"):
            util._logged_once.add(key)                        # keep the test output quiet

    def test_a_store_that_fails_gives_the_empty_shape(self):
        store = BrokenStore()
        self.addCleanup(store.close)
        store.break_it()
        battery = {"present": True, "health_pct": 93.5, "cycles": 72}
        self.assertEqual(forecast.compute(store, NOW, snap(battery=battery), MARKS), forecast.empty())
        # No battery is known without the history file, so that half still has its answer.
        self.assertEqual(forecast.compute(store, NOW, snap(), MARKS),
                         {"ts": NOW, "disk": LEARNING_DISK, "battery": NONE_BATTERY})

    def test_one_half_failing_leaves_the_other(self):
        store = self.store
        disk_history(store, 10, lambda age: 50.0 - age * 1.0)
        battery_history(store, 60, lambda back: 93.8 + back * 0.02)
        store.battery_days = lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error"))
        out = forecast.compute(store, NOW, snap(battery={"present": True, "health_pct": 93.8, "cycles": 72}), MARKS)
        self.assertEqual((out["ts"], out["disk"]["state"], out["battery"]), (NOW, "ok", LEARNING_BATTERY))

    def test_a_full_disk_still_tells_the_battery_trend_from_the_days_it_has(self):
        store = self.store
        battery_history(store, 60, lambda back: 93.8 + back * 0.02)
        store.note_battery = lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("database or disk is full"))
        self.assertEqual(self.battery(93.8), {"state": "ok", "per_year_pct": -7.3, "months_to_limit": 39,
                                              "basis_days": 59.0})

    def test_a_snapshot_of_nonsense_never_raises(self):
        disk_history(self.store, 10, lambda age: 50.0 - age * 1.0)
        for view in (None, "snapshot", [], {"disks": 5, "battery": 5}, {"disks": ["/", None], "battery": []},
                     {"disks": [{"mount": "/", "used": "a lot", "free": float("nan"), "pct": float("nan")}],
                      "battery": {"present": True, "health_pct": float("nan"), "cycles": "many"}}):
            out = forecast.compute(self.store, NOW, view, MARKS)
            self.assertEqual(sorted(out), ["battery", "disk", "ts"])
            self.assertIn(out["disk"]["state"], ("learning", "ok"))
            self.assertIn(out["battery"]["state"], ("none", "learning"))


if __name__ == "__main__":
    unittest.main()
