"""Rewind (API.md "Rewind"): the moments kept beside the minute rows, the strip and one moment."""

import http.client
import json
import os
import shutil
import socket
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

from helpers import copy_root, make_watch
from nadi import app as app_module
from nadi import config, rewind, server
from nadi.app import Hub
from nadi.rewind import FORMAT, Rewind
from nadi.store import SERIES, History, Store
from nadi.util import Root

from test_app import Stat

NOW = 1797222662.0                       # a Thursday afternoon, made up
MINUTE = int(NOW // 60) * 60
KEEP = {"keep_days": 7}
VALUES = [12.0, 30.0, 0.2, 55.0, 0.5, 1000.0, 2000.0, 0.0, 4096.0, 22.2, 100.0, 1800.0, 34.0]


def view(level="ok", services=None, threads=(10.0, 20.0)):
    """A snapshot as the sampler assembles it, with made-up names."""
    issues = [] if level == "ok" else [{"key": "temp.cpu", "level": level, "title": "CPU is running hot",
                                        "detail": "92 °C", "since": NOW - 300, "next": "It cools down.",
                                        "self_heals": True, "thread": None}]
    return {
        "cpu": {"pct": 15.0, "per_thread": [{"id": i, "kind": "P", "pct": p, "mhz": 2000}
                                            for i, p in enumerate(threads)]},
        "verdict": {"level": level, "headline": "x", "summary": "A summary.", "issues": issues},
        "services": services if services is not None else [
            {"key": "media-server", "label": "Media server", "what": "Films", "state": "active", "ok": True,
             "mem": 500000000, "since": NOW - 9000, "can": ["restart"], "found": False},
            {"key": "auto.recipe-box", "label": "Recipe box", "what": "", "state": "active", "ok": True,
             "mem": 88000000, "found": True}],
        "doors": [{"key": "ssh", "label": "SSH", "ok": True, "detail": "Listening on port 22"}],
        "shares": [],
        "jobs": [{"key": "backup", "label": "Nightly backup", "last_ts": NOW - 40000, "last_ok": True,
                  "next_ts": NOW + 9000, "running": False}],
        "procs": {"count": 200, "by_cpu": [{"pid": i, "name": "prog%d" % i, "user": "asha", "service": None,
                                            "cpu_pct": 1.0, "mem": 1000} for i in range(8)],
                  "by_mem": []},
        "logs": "SECRET-TOKEN-IN-A-LOG",
    }


def verdict_of(v):
    return v["verdict"]


def put_moment(store, ts, level=0, data=None, fmt=FORMAT, blob=None, values=VALUES):
    data = data if data is not None else {"verdict": {"level": rewind._NAMES[level], "headline": "h",
                                                      "summary": "s", "issues": []}}
    store.write_minute(ts, 30, values, [values[0], values[3]],
                       moment=(fmt, level, blob if blob is not None else rewind.encode(data)))


class RewindCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.rw = Rewind(self.store, KEEP)


class KeepingTests(RewindCase):
    def test_a_moment_is_written_with_its_minute_row(self):
        history = History(self.store)
        rw = Rewind(self.store, KEEP, history)
        for i in range(30):                                # one minute of 2-second samples
            now = MINUTE + 1 + 2 * i
            rw.add(now, view(threads=(10.0 + i, 20.0)), {"level": "ok"})
            history.add(now, VALUES)
        rw.add(MINUTE + 61, view(), {"level": "ok"})
        self.assertTrue(history.add(MINUTE + 61, VALUES))
        row = self.store.moment(MINUTE)
        self.assertEqual(row[0], FORMAT)
        data = rewind.decode(row[2])
        self.assertEqual(data["threads"], [[0, 24.5], [1, 20.0]])         # averaged over the minute
        self.assertEqual([s["key"] for s in data["services"]], ["media-server", "auto.recipe-box"])
        self.assertIsNone(data["services"][0]["label"])                   # the settings name it
        self.assertEqual(data["services"][1]["label"], "Recipe box")
        self.assertEqual(len(data["procs"]["by_cpu"]), 6)
        self.assertNotIn("pid", data["procs"]["by_cpu"][0])
        text = rewind._open(row[2], rewind.ZDICTS[FORMAT]).decode()
        self.assertNotIn("SECRET", text)                                  # what the table does not name stays out
        self.assertNotIn("Films", text)
        self.assertNotIn("asha", text)
        self.assertIn('"mem":[500000000,88000000]', text)                # kept by column

    def test_the_worst_verdict_of_the_minute_is_kept(self):
        self.rw.add(MINUTE + 1, view("ok"), {"level": "ok"})
        self.rw.add(MINUTE + 3, view("crit"), {"level": "crit", "headline": "In distress", "summary": "Hot.",
                                               "issues": [{"key": "temp.cpu", "level": "crit", "title": "Hot"}]})
        self.rw.add(MINUTE + 5, view("ok"), {"level": "ok"})
        fmt, level, blob = self.rw.take(MINUTE)            # the minute in progress, as at shutdown
        self.assertEqual((fmt, level), (FORMAT, 3))
        self.assertEqual(rewind.decode(blob)["verdict"]["issues"], [{"key": "temp.cpu", "level": "crit",
                                                                     "title": "Hot"}])

    def test_a_busy_minute_stays_under_a_kilobyte(self):
        names = ["media-server", "photo-library", "notes-sync", "home-automation", "recipe-box", "garden-notes",
                 "music-library", "backup-agent", "print-server", "dns-cache", "mail-relay", "wiki"]
        heavy = view("crit", services=[
            {"key": n, "label": n.title(), "state": "active" if i % 4 else "failed", "ok": bool(i % 4),
             "mem": 37000000 * (i + 1) + 123457, "found": i > 9} for i, n in enumerate(names)],
            threads=[3.0 + i for i in range(12)])
        heavy["doors"] = [{"key": k, "ok": k != "cockpit"} for k in ("ssh", "cockpit", "tailscale", "lan")]
        heavy["shares"] = [{"key": "photo-drive", "ok": False}]
        heavy["jobs"] = [{"key": k, "last_ts": NOW - 3600 * i - 17.3, "last_ok": i != 2, "running": False}
                         for i, k in enumerate(("backup", "offsite-copy", "backup-check", "photo-index", "updates"))]
        heavy["containers"] = {"state": "ok", "items": [{"name": n, "state": "running", "mem": 301218565 + i,
                                                         "ok": True} for i, n in enumerate(
                                                             ("photo-db", "notes-search", "home-hub", "resize"))]}
        heavy["procs"]["by_mem"] = heavy["procs"]["by_cpu"]
        verdict = {"level": "crit", "headline": "In distress",
                   "summary": "Cockpit, a way into the server, is closed. 6 more things need a look.",
                   "issues": [{"key": "service.%s" % n, "level": "warn", "title": "%s is not running" % n.title()}
                              for n in names[:6]] + [{"key": "door.cockpit", "level": "crit",
                                                      "title": "Cockpit is closed"}]}
        for i in range(30):
            self.rw.add(MINUTE + 1 + 2 * i, heavy, verdict)
        _fmt, _level, blob = self.rw.take(MINUTE)
        self.assertLess(len(blob), 1024)

    def test_off_keeps_nothing(self):
        history = History(self.store)
        rw = Rewind(self.store, None, history)
        self.assertIsNone(history.extra)
        rw.add(MINUTE + 1, view(), {"level": "ok"})
        history.add(MINUTE + 1, VALUES)
        history.add(MINUTE + 61, VALUES)
        self.assertIsNone(self.store.moment(MINUTE))
        self.assertEqual(rw.state(), {"on": False, "keep_days": None, "since": None})

    def test_a_failure_to_build_costs_the_moment_not_the_minute(self):
        history = History(self.store)
        history.extra = mock.Mock(side_effect=RuntimeError("boom"))
        history.add(MINUTE + 1, VALUES)
        history.add(MINUTE + 61, VALUES)
        self.assertEqual(len(self.store.minute_rows(MINUTE, MINUTE + 1)), 1)
        self.assertIsNone(self.store.moment(MINUTE))


class StoreTests(RewindCase):
    def test_an_old_history_file_gains_the_table(self):
        tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "nadi.db")
        db = sqlite3.connect(path)                          # the file as 1.4 left it
        cols = ", ".join("%s REAL" % name for name in SERIES)
        db.execute("CREATE TABLE minute (ts INTEGER PRIMARY KEY, n INTEGER NOT NULL, %s, cpu_pct_max REAL, "
                   "temp_c_max REAL)" % cols)
        db.execute("INSERT INTO minute VALUES (%s)" % ", ".join("?" * (len(SERIES) + 4)),
                   [MINUTE - 60, 30] + VALUES + [20.0, 60.0])
        db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
                   "level TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL, link TEXT)")
        db.commit()
        db.close()
        store = Store(path)
        self.addCleanup(store.close)
        self.assertEqual(len(store.minute_rows(MINUTE - 60, MINUTE)), 1)        # nothing lost
        put_moment(store, MINUTE, level=2)
        self.assertEqual(store.moment(MINUTE)[:2], (FORMAT, 2))
        status, body = Rewind(store, KEEP).moment(MINUTE - 60 + 10, NOW, {"ts": NOW})
        self.assertEqual((status, body["kept"]), (200, "vitals"))               # the old minute still answers

    def test_moments_older_than_keep_days_go_in_the_clean_up(self):
        for days in (8, 6.9, 0):
            put_moment(self.store, int((NOW - days * 86400) // 60) * 60)
        self.store.prune(NOW, self.rw.prune_before(NOW))
        kept = self.store.kept_minutes(0, NOW, 0)
        self.assertEqual(sorted(kept.values()), [False, True, True])            # the 8-day vitals stay
        # without [rewind], what is left goes after the longest keep (30 days)
        old = int((NOW - 31 * 86400) // 60) * 60
        put_moment(self.store, old)
        self.store.prune(NOW, Rewind(self.store, None).prune_before(NOW))
        self.assertIsNone(self.store.moment(old))
        self.assertIsNotNone(self.store.moment(MINUTE))

    def test_a_minute_written_twice_keeps_the_newer_moment(self):
        put_moment(self.store, MINUTE, level=0)
        put_moment(self.store, MINUTE, level=2, data={"verdict": {"level": "warn", "headline": "Needs a look",
                                                                   "summary": "Later.", "issues": []}})
        self.assertEqual(self.store.moment(MINUTE)[1], 2)
        status, body = self.rw.moment(MINUTE, NOW, {"verdict": None})
        self.assertEqual(body["verdict"]["summary"], "Later.")
        self.assertEqual(len(self.store.minute_rows(MINUTE, MINUTE + 1)), 1)


class MomentTests(RewindCase):
    def live(self):
        return {"ts": NOW, "verdict": {"level": "ok"}, "cpu": {"pct": 1.0, "per_thread": []},
                "services": [], "containers": {"state": "ok", "ts": NOW, "more": 0, "items": []}}

    def test_a_damaged_row_costs_that_moment_only(self):
        put_moment(self.store, MINUTE - 120, level=1)
        put_moment(self.store, MINUTE - 60, level=3, blob=b"not zlib at all")
        put_moment(self.store, MINUTE, level=0)
        status, body = self.rw.moment(MINUTE - 60 + 5, NOW, self.live())
        self.assertEqual((status, body["kept"], body["at"]), (200, "vitals", MINUTE - 60.0))
        self.assertEqual(body["verdict"]["level"], None)
        self.assertEqual(body["cpu"]["pct"], 12.0)                              # the vitals are still there
        self.assertEqual(self.rw.moment(MINUTE - 120, NOW, self.live())[1]["kept"], "full")
        self.assertEqual(self.rw.moment(MINUTE, NOW, self.live())[1]["kept"], "full")
        strip = self.rw.strip("1h", NOW)
        self.assertEqual(strip["level"][-3:], ["watch", "crit", "ok"])          # the strip never opens a row

    def test_a_row_of_another_format_is_read_for_what_it_has(self):
        data = {"verdict": {"level": "warn", "headline": "Needs a look", "summary": "s", "issues": []},
                "threads": [[0, 5.0]], "satellites": [{"orbit": 7}]}
        put_moment(self.store, MINUTE, level=2, data=data, fmt=99)
        status, body = self.rw.moment(MINUTE, NOW, self.live())
        self.assertEqual((status, body["kept"], body["format"]), (200, "full", 99))
        self.assertEqual(body["verdict"]["level"], "warn")
        self.assertEqual(body["services"], [])
        self.assertEqual(body["containers"]["state"], "off")
        self.assertNotIn("satellites", body)

    def test_no_row_near_answers_404_with_the_nearest_minutes(self):
        put_moment(self.store, MINUTE - 3600)
        put_moment(self.store, MINUTE)
        status, body = self.rw.moment(MINUTE - 1800, NOW, self.live())
        self.assertEqual((status, body), (404, {"error": "no-moment", "before": MINUTE - 3600.0,
                                                "after": float(MINUTE)}))
        status, body = self.rw.moment(MINUTE + 3600, NOW, self.live())
        self.assertEqual(body, {"error": "no-moment", "before": float(MINUTE), "after": None})
        status, body = self.rw.moment(1e300, NOW, self.live())
        self.assertEqual(body["before"], float(MINUTE))
        # within 2 minutes: the nearest minute answers
        self.assertEqual(self.rw.moment(MINUTE - 100, NOW, self.live())[1]["at"], float(MINUTE))
        self.assertEqual(self.rw.moment(MINUTE + 60 + 119, NOW, self.live())[1]["at"], float(MINUTE))
        self.assertEqual(self.rw.moment(MINUTE + 60 + 121, NOW, self.live())[0], 404)

    def test_the_journal_up_to_the_moment(self):
        put_moment(self.store, MINUTE - 600)
        for offset in (-700, -590, -500):
            self.store.add_event(MINUTE + offset, "info", "boot", "Event %d" % offset, "")
        status, body = self.rw.moment(MINUTE - 600, NOW, {"events": []})
        self.assertEqual([e["title"] for e in body["events"]], ["Event -590", "Event -700"])


class StripTests(RewindCase):
    def test_levels_and_gaps_of_each_kind(self):
        now = float(MINUTE + 30)
        start = MINUTE - 59 * 60                            # the 1h strip's first mark
        written = set()
        for m in range(start - 3600, MINUTE):              # moments, with holes
            if MINUTE - 50 * 60 <= m < MINUTE - 40 * 60 or MINUTE - 30 * 60 <= m < MINUTE - 25 * 60:
                continue
            if MINUTE - 20 * 60 <= m < MINUTE - 15 * 60:
                self.store.write_minute(m, 30, VALUES, [1, 1])      # vitals only: Rewind was off
                continue
            if m % 60 == 0:
                put_moment(self.store, m, level=2 if m == MINUTE - 5 * 60 else 0)
                written.add(m)
        self.store.add_outages([(MINUTE - 50 * 60 + 5, MINUTE - 40 * 60 - 3, "off"),
                                (MINUTE - 30 * 60 + 2, MINUTE - 25 * 60, "blind")])
        strip = self.rw.strip("1h", now)
        self.assertEqual(strip["t"][0], start)
        self.assertEqual(len(strip["t"]), 60)
        self.assertEqual(strip["level"][-6], "warn")
        self.assertEqual(strip["level"][-2], "ok")
        self.assertIsNone(strip["level"][-1])                   # the minute in progress is not written yet
        self.assertIsNone(strip["level"][15])                   # inside the off gap
        kinds = [(g["kind"], g["start"], g["end"]) for g in strip["gaps"]]
        self.assertEqual(kinds, [("off", MINUTE - 50 * 60.0, MINUTE - 40 * 60.0),
                                 ("blind", MINUTE - 30 * 60.0, MINUTE - 25 * 60.0),
                                 ("unkept", MINUTE - 20 * 60.0, MINUTE - 15 * 60.0)])

    def test_before_the_first_moment_is_unkept_only_where_the_minutes_are(self):
        start = MINUTE - 59 * 60
        for m in range(start, MINUTE - 40 * 60, 60):
            self.store.write_minute(m, 30, VALUES, [1, 1])          # vitals only: Rewind was off
        self.store.add_outages([(MINUTE - 30 * 60, MINUTE - 20 * 60, "off")])
        put_moment(self.store, MINUTE - 600)
        put_moment(self.store, MINUTE - 540)
        strip = self.rw.strip("1h", float(MINUTE))
        self.assertEqual(strip["since"], MINUTE - 600.0)
        self.assertEqual([(g["kind"], g["start"], g["end"]) for g in strip["gaps"]],
                         [("unkept", float(start), MINUTE - 40 * 60.0),      # the minutes are there
                          ("blind", MINUTE - 40 * 60.0, MINUTE - 30 * 60.0),  # no minutes: Nadi was not there
                          ("off", MINUTE - 30 * 60.0, MINUTE - 20 * 60.0),    # the server was off
                          ("blind", MINUTE - 20 * 60.0, MINUTE - 600.0),
                          ("blind", MINUTE - 480.0, float(MINUTE))])

    def test_no_moment_at_all(self):
        strip = self.rw.strip("24h", NOW)
        self.assertIsNone(strip["since"])
        self.assertEqual(len(strip["t"]), 288)
        self.assertEqual(set(strip["level"]), {None})
        self.assertEqual([g["kind"] for g in strip["gaps"]], ["blind"])         # no minutes either
        for m in range(MINUTE - 3600, MINUTE, 60):
            self.store.write_minute(m, 30, VALUES, [1, 1])
        strip = self.rw.strip("24h", NOW)
        self.assertEqual([g["kind"] for g in strip["gaps"]], ["blind", "unkept"])
        self.assertEqual(strip["gaps"][1]["start"], MINUTE - 3600.0)

    def test_older_than_keep_days_is_unkept(self):
        rw = Rewind(self.store, {"keep_days": 1})
        for m in range(MINUTE - 3 * 86400, MINUTE, 60):
            if m % 600 == 0:
                put_moment(self.store, m)
            else:
                self.store.write_minute(m, 30, VALUES, [1, 1])
        strip = rw.strip("7d", NOW)
        self.assertEqual(strip["keep_from"], NOW - 86400)
        # before the history began Nadi was not there; then only the vitals are kept
        self.assertEqual((strip["gaps"][0]["kind"], strip["gaps"][0]["end"]), ("blind", MINUTE - 3 * 86400.0))
        self.assertEqual((strip["gaps"][1]["kind"], strip["gaps"][1]["start"]), ("unkept", MINUTE - 3 * 86400.0))
        self.assertGreaterEqual(strip["gaps"][1]["end"], NOW - 86400)
        self.assertIsNone(strip["level"][0])

    def test_seven_days_is_cheap(self):
        rows = [(m, FORMAT, m % 4, rewind.encode({"verdict": {"level": "ok"}}))
                for m in range(MINUTE - 7 * 86400, MINUTE, 60)]
        self.assertEqual(len(rows), 10080)
        with self.store.lock:
            self.store.db.executemany("INSERT INTO moment VALUES (?, ?, ?, ?)", rows)
            self.store.db.commit()
        began = time.perf_counter()
        strip = self.rw.strip("7d", NOW)
        took = time.perf_counter() - began
        self.assertEqual(len(strip["level"]), 336)
        self.assertLess(took, 0.5)


class AnswerTests(RewindCase):
    def ask(self, rw, path, query):
        status, body = rewind.answer(rw, path, query, lambda: {"ts": NOW})
        return status, json.loads(body)

    def test_off_without_the_setting(self):
        for rw in (None, Rewind(self.store, None)):
            self.assertEqual(self.ask(rw, "/api/rewind", {}), (404, {"error": "not-enabled"}))
            self.assertEqual(self.ask(rw, "/api/moment", {"ts": [str(NOW)]}), (404, {"error": "not-enabled"}))

    def test_bad_requests(self):
        self.assertEqual(self.ask(self.rw, "/api/rewind", {"range": ["30d"]})[0], 400)
        for ts in ([], [""], ["soon"], ["nan"], ["inf"], ["-Infinity"]):
            self.assertEqual(self.ask(self.rw, "/api/moment", {"ts": ts} if ts else {})[0], 400, ts)
        status, body = self.ask(self.rw, "/api/rewind", {})
        self.assertEqual((status, body["range"], body["step_s"]), (200, "24h", 300))

    def test_the_strip_is_built_once_a_minute(self):
        first = rewind.answer(self.rw, "/api/rewind", {"range": ["1h"]}, dict)[1]
        put_moment(self.store, MINUTE)
        self.assertIs(rewind.answer(self.rw, "/api/rewind", {"range": ["1h"]}, dict)[1], first)

    def test_a_moment_asked_again_is_answered_from_memory(self):
        put_moment(self.store, MINUTE)
        opened = []
        real = self.store.moment
        self.store.moment = lambda at: opened.append(at) or real(at)
        self.addCleanup(setattr, self.store, "moment", real)
        query = {"ts": [str(MINUTE + 10)]}
        with mock.patch.object(rewind.time, "time", return_value=NOW):
            first = rewind.answer(self.rw, "/api/moment", query, lambda: {"ts": NOW})
            again = rewind.answer(self.rw, "/api/moment", {"ts": [str(MINUTE + 50)]}, lambda: {"ts": NOW})
        self.assertEqual(first[0], 200)
        self.assertIs(again[1], first[1])                   # the same minute: the same bytes
        self.assertEqual(opened, [MINUTE])                  # one row opened for both
        self.assertEqual(json.loads(first[1])["at"], float(MINUTE))

    def test_the_kept_moments_are_few_and_the_oldest_go_first(self):
        self.addCleanup(setattr, rewind, "MOMENTS_KEPT", rewind.MOMENTS_KEPT)
        rewind.MOMENTS_KEPT = 3
        for n in range(5):
            put_moment(self.store, MINUTE - 60 * n)
        with mock.patch.object(rewind.time, "time", return_value=NOW):
            for n in range(5):
                rewind.answer(self.rw, "/api/moment", {"ts": [str(MINUTE - 60 * n + 30)]}, lambda: {"ts": NOW})
        self.assertEqual(list(self.rw._moments), [MINUTE - 120, MINUTE - 180, MINUTE - 240])

    def test_at_most_two_built_at_once_then_busy(self):
        import threading
        put_moment(self.store, MINUTE)
        self.addCleanup(setattr, rewind, "WAIT_S", rewind.WAIT_S)
        rewind.WAIT_S = 0.2
        go, inside = threading.Event(), threading.Semaphore(0)

        def slow_live():
            inside.release()
            go.wait(5)
            return {"ts": NOW}

        results = []
        threads = [threading.Thread(target=lambda r=r: results.append(
            rewind.answer(self.rw, "/api/moment", {"ts": [str(MINUTE - r)]}, slow_live)[0])) for r in (0, 61)]
        put_moment(self.store, MINUTE - 120)
        with mock.patch.object(rewind.time, "time", return_value=NOW):
            for t in threads:
                t.start()
            self.assertTrue(inside.acquire(timeout=5) and inside.acquire(timeout=5))
            self.assertEqual(self.ask(self.rw, "/api/moment", {"ts": [str(MINUTE - 150)]}), (503, {"error": "busy"}))
            self.rw._strips.clear()
            self.assertEqual(self.ask(self.rw, "/api/rewind", {"range": ["1h"]}), (503, {"error": "busy"}))
            go.set()
            for t in threads:
                t.join(5)
        self.assertEqual(sorted(results), [200, 200])
        self.assertEqual(self.ask(self.rw, "/api/rewind", {"range": ["1h"]})[0], 200)     # a free turn again

    def test_one_strip_build_for_each_range_at_a_time(self):
        import threading
        built, go, inside = [], threading.Event(), threading.Semaphore(0)
        real = self.rw.strip

        def slow_strip(range_name, now):
            built.append(range_name)
            inside.release()
            go.wait(5)
            return real(range_name, now)

        self.rw.strip = slow_strip
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(
            rewind.answer(self.rw, "/api/rewind", {"range": ["24h"]}, dict))) for _ in range(4)]
        for t in threads:
            t.start()
        self.assertTrue(inside.acquire(timeout=5))
        time.sleep(0.1)                                     # the other three are waiting for it now
        go.set()
        for t in threads:
            t.join(5)
        self.assertEqual(built, ["24h"])                    # built once; the others took its answer
        self.assertEqual([a[0] for a in answers], [200] * 4)
        self.assertEqual(len({id(a[1]) for a in answers}), 1)

    def test_a_broken_history_file_says_unavailable(self):
        self.store.db.close()
        self.assertEqual(self.ask(self.rw, "/api/rewind", {"range": ["7d"]}), (503, {"error": "unavailable"}))
        self.assertEqual(self.ask(self.rw, "/api/moment", {"ts": [str(NOW)]}), (503, {"error": "unavailable"}))


class HttpTests(RewindCase):
    """The two routes through the real server, with a stand-in for the App."""

    def setUp(self):
        super().setUp()
        tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.app = mock.Mock(spec=["hub", "snapshot", "rewind", "watch"])
        self.app.watch = None
        self.app.hub = Hub(2)
        self.addCleanup(self.app.hub.close)
        self.app.snapshot = lambda: {"ts": NOW, "verdict": {"level": "ok"}, "rewind": self.rw.state()}
        self.app.rewind = self.rw
        listener = server.Listener(self.app, config.Settings(["127.0.0.1"], self.port, tmp, tmp, "/", {"127.0.0.1"}))
        listener.start()
        self.addCleanup(listener.stop)
        self.assertTrue(server.wait_for_port("127.0.0.1", self.port))

    def get(self, path, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request(method, path, headers={"Host": "127.0.0.1"})
        resp = conn.getresponse()
        return resp, resp.read()

    def test_the_routes(self):
        put_moment(self.store, int(time.time() // 60) * 60 - 120, level=2)
        resp, body = self.get("/api/rewind?range=1h")
        self.assertEqual((resp.status, resp.getheader("Cache-Control")), (200, "no-store"))
        self.assertEqual(json.loads(body)["level"][-3], "warn")
        resp, body = self.get("/api/moment?ts=%d" % (time.time() - 100))
        moment = json.loads(body)
        self.assertEqual((resp.status, moment["rewound"], moment["kept"]), (200, True, "full"))
        self.assertEqual(self.get("/api/moment?ts=1000")[0].status, 404)

    def test_a_moment_says_which_logs_can_be_read(self):
        """`logs` on a moment's services and jobs, as on /api/now (logs.mark). A service Nadi found
        by itself that is gone from the live list gets none: /api/logs only knows live keys."""
        data = {"verdict": {"level": "ok", "headline": "h", "summary": "s", "issues": []},
                "services": [{"key": "auto.garden", "state": "active", "ok": True, "mem": 1000,
                              "found": True, "label": "Garden"},
                             {"key": "auto.recipe-box", "state": "active", "ok": True, "mem": 1000,
                              "found": True, "label": "Recipe box"}],
                "jobs": [{"key": "backup", "last_ts": NOW - 4000, "last_ok": True, "running": False}]}
        at = int(time.time() // 60) * 60 - 120
        put_moment(self.store, at, data=data)
        self.app.snapshot = lambda: {
            "ts": NOW, "verdict": {"level": "ok"}, "rewind": self.rw.state(),
            "services": [{"key": "auto.garden", "label": "Garden", "scope": "user", "unit": "garden.service",
                          "found": True, "logs": True}],
            "jobs": [{"key": "backup", "label": "Nightly backup", "last_ts": NOW, "last_ok": True, "running": False,
                      "logs": True}],
            "actions": {"agent": True, "logs": True}}
        for watch, on in ((None, False), ({"actions": {"logs": {"lines": 80}}}, True)):
            self.app.watch = watch
            self.rw.forget_answers()                    # settings change only with a restart of Nadi
            moment = json.loads(self.get("/api/moment?ts=%d" % (at + 30))[1])
            self.assertEqual([s["key"] for s in moment["services"]], ["auto.garden", "auto.recipe-box"])
            self.assertIs(moment["services"][0]["logs"], on, watch)         # still in the live list
            self.assertIs(moment["services"][1]["logs"], False, watch)      # gone: /api/logs would not know it
            self.assertIs(moment["jobs"][0]["logs"], on, watch)
            self.assertEqual(moment["actions"], {"agent": False, "logs": on})
        self.assertEqual(self.get("/api/moment?ts=x")[0].status, 400)
        self.assertEqual(self.get("/api/rewind?range=30d")[0].status, 400)
        resp, body = self.get("/api/rewind", method="HEAD")
        self.assertEqual((resp.status, body), (200, b""))

    def test_off(self):
        self.app.rewind = Rewind(self.store, None)
        for path in ("/api/rewind", "/api/moment?ts=1"):
            resp, body = self.get(path)
            self.assertEqual((resp.status, json.loads(body)), (404, {"error": "not-enabled"}))


def make_app(test, rewind_on=True):
    root = copy_root(test)
    store = Store(":memory:")
    test.addCleanup(store.close)
    settings = config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root, set())
    watch = make_watch()
    watch["rewind"] = dict(KEEP) if rewind_on else None
    app = app_module.App(settings, watch, store, Root(root))
    app.net.ip_lookup = lambda name: "192.168.1.20"
    app.disk.statvfs = lambda mount: Stat(f_blocks=1000, f_bfree=800, f_bavail=700, f_frsize=4096)
    return app, store


class AppTests(unittest.TestCase):
    def run_minute(self, app, start):
        """Ticks from `start` to past the next minute, on a made-up clock."""
        clock = [start]
        with mock.patch.object(app_module.time, "time", lambda: clock[0]):
            for i in range(32):
                clock[0] = start + 2 * i
                app.tick(i % 5 == 0)

    def test_a_moment_has_the_keys_of_the_live_snapshot(self):
        app, store = make_app(self)
        self.run_minute(app, MINUTE + 1)
        app.window.view = lambda: {"state": "now"}
        live = app.snapshot()
        self.assertEqual(live["rewind"]["on"], True)
        self.assertEqual(live["machine"]["restart_window"], {"state": "now"})
        with mock.patch.object(rewind.time, "time", lambda: MINUTE + 90.0):
            status, body = rewind.answer(app.rewind, "/api/moment", {"ts": [str(MINUTE + 30)]}, app.snapshot)
        moment = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(moment["kept"], "full")
        self.assertEqual(list(moment), list(live) + ["at", "rewound", "kept", "format"])
        for name in ("services", "doors", "jobs"):
            self.assertEqual([x["key"] for x in moment[name]], [x["key"] for x in live[name]], name)
            for kept, now in zip(moment[name], live[name]):
                self.assertEqual(set(kept), set(now), name)
        self.assertEqual(set(moment["cpu"]), set(live["cpu"]))
        self.assertEqual(len(moment["cpu"]["per_thread"]), len(live["cpu"]["per_thread"]))
        for name in ("mem", "temps", "battery", "host"):
            self.assertEqual(set(moment[name]), set(live[name]), name)
        self.assertEqual(moment["host"]["name"], live["host"]["name"])
        self.assertIsNone(moment["host"]["boot_ts"])
        self.assertEqual(moment["actions"], {k: False for k in live["actions"]})
        self.assertEqual(list(moment["machine"]), list(live["machine"]))
        self.assertIsNone(moment["machine"]["restart_window"])          # it says nothing of the past
        self.assertIsNone(moment["forecast"])
        self.assertEqual(moment["net"]["tailscale"], {"state": None, "ip": None, "name": None, "peers": []})
        self.assertEqual(moment["disks"][0]["mount"], "/")
        self.assertEqual(len(moment["disks"]), 1)
        self.assertNotIn("rewound", live)

    def test_off_writes_no_moment(self):
        app, store = make_app(self, rewind_on=False)
        self.run_minute(app, MINUTE + 1)
        self.assertEqual(app.snapshot()["rewind"], {"on": False, "keep_days": None, "since": None})
        self.assertEqual(len(store.minute_rows(MINUTE, MINUTE + 1)), 1)
        self.assertIsNone(store.moment(MINUTE))

    def test_a_store_failure_leaves_the_live_snapshot_untouched(self):
        app, store = make_app(self)
        self.run_minute(app, MINUTE - 120 + 1)
        before = app.snapshot()
        with mock.patch.object(store, "write_minute", side_effect=sqlite3.OperationalError("database or disk is full")), \
                mock.patch.object(store, "oldest_moment", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.run_minute(app, MINUTE + 1)
        after = app.snapshot()
        self.assertEqual(list(after), list(before))
        self.assertEqual(after["services"], before["services"])
        self.assertIsNotNone(after["ts"])
        self.assertIsNone(store.moment(MINUTE))
        # and a moment that can't be saved costs only itself: the vitals of the minute are written
        with mock.patch.object(app.rewind, "_finish", side_effect=ValueError("odd")):
            self.run_minute(app, MINUTE + 121)
        self.assertEqual(len(store.minute_rows(MINUTE + 120, MINUTE + 121)), 1)


if __name__ == "__main__":
    unittest.main()
