"""Containers (API.md "Containers"): the helper's file, the list, trouble, and Restart.

Every name here is made up. The file is written into a throwaway root, as NADI_ROOT would point
Nadi at it; the clock is the test's own.
"""

import json
import os
import shutil
import tempfile
import threading
import unittest

from nadi import machine, containers, events, rules
from nadi.util import Root

T0 = 1797222650.0


def cid(n):
    return ("%x" % n).rjust(64, "a")


def box(name, n, state="running", policy="unless-stopped", restarts=0, ports=(), created=T0 - 86400 * 3,
        started=T0 - 3600, finished=None, image="postgres:16", health=None):
    return {"id": cid(n), "name": name, "image": image, "state": state, "health": health, "created": created,
            "started": started, "finished": finished, "restarts": restarts, "policy": policy, "ports": list(ports)}


class FakeStore:
    def __init__(self):
        self.events = []

    def add_event(self, ts, level, kind, title, detail):
        self.events.append((level, kind, title, detail))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.base = tmp
        self.root = Root(tmp)
        self.now = T0
        self.ran = []
        self.answer = (0, "", "")
        self.store = FakeStore()
        self.mono = 1000.0
        self.slept = 0.0

    def path(self):
        return self.root.p(containers.FILE)

    def write(self, items=(), ts=None, docker="ok", raw=None):
        os.makedirs(os.path.dirname(self.path()), exist_ok=True)
        data = raw if raw is not None else json.dumps(
            {"version": 1, "ts": self.now if ts is None else ts, "docker": docker, "containers": list(items)})
        with open(self.path(), "wb") as fh:
            fh.write(data.encode("utf-8") if isinstance(data, str) else data)

    def make(self, settings=None, actions_on=True, **kw):
        settings = {"restart": True, "what": {"photo-db": "The photo library's database"}} \
            if settings is None else settings
        c = containers.Containers(settings, actions_on, self.root, self.store, run=self.fake_run,
                                  clock=lambda: self.now, sleep=self.fake_sleep, **kw)
        c.mono = lambda: self.mono
        return c

    def fake_sleep(self, seconds):
        self.mono += seconds
        self.slept += seconds

    def fake_run(self, argv, timeout):
        self.ran.append((argv, timeout))
        return self.answer

    def memory(self, n, value, path="/sys/fs/cgroup/system.slice/docker-%s.scope/memory.current"):
        full = self.root.p(path % cid(n))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write("%d\n" % value)

    def step(self, c, items, seconds=30, **kw):
        """The helper writes a new file `seconds` later, and Nadi reads it."""
        self.now += seconds
        self.write(items, **kw)
        c.refresh()
        return c.view()


class FileStateTests(Case):
    def test_off_without_the_table(self):
        c = containers.Containers(None, True, self.root)
        self.write([box("photo-db", 1)])
        c.refresh()
        self.assertEqual(c.view(), {"state": "off", "ts": None, "more": 0, "items": []})
        self.assertFalse(c.can_restart)

    def test_missing_when_there_is_no_file(self):
        c = self.make()
        c.refresh()
        self.assertEqual(c.view(), {"state": "missing", "ts": None, "more": 0, "items": []})

    def test_unreadable_files(self):
        c = self.make()
        bad = ["not json", "[]", json.dumps({"version": 2, "ts": T0, "docker": "ok", "containers": []}),
               json.dumps({"version": True, "ts": T0, "docker": "ok", "containers": []}),
               json.dumps({"version": 1, "ts": "now", "docker": "ok", "containers": []}),
               json.dumps({"version": 1, "ts": T0, "docker": "maybe", "containers": []}),
               json.dumps({"version": 1, "ts": T0, "docker": "ok", "containers": {}}),
               b"\xff\xfe", "x" * (containers.FILE_MAX + 1)]
        for raw in bad:
            self.write(raw=raw)
            c.refresh()
            self.assertEqual(c.view()["state"], "unreadable", raw[:40])
            self.assertEqual(c.view()["items"], [])

    def test_a_file_nadi_may_not_open_is_unreadable(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        self.write([box("photo-db", 1)])
        os.chmod(self.path(), 0)
        c = self.make()
        c.refresh()
        self.assertEqual(c.view()["state"], "unreadable")

    def test_docker_down(self):
        c = self.make()
        self.write([], docker="down")
        c.refresh()
        self.assertEqual(c.view(), {"state": "docker-down", "ts": T0, "more": 0, "items": []})

    def test_ok_and_the_shape_of_an_item(self):
        c = self.make()
        self.write([box("photo-db", 1, health="healthy", ports=[5432])])
        self.memory(1, 301989888)
        c.refresh()
        self.assertEqual(c.view(), {"state": "ok", "ts": T0, "more": 0, "items": [
            {"name": "photo-db", "what": "The photo library's database", "image": "postgres:16",
             "state": "running", "health": "healthy", "since": T0 - 3600, "restarts": 0,
             "policy": "unless-stopped", "ports": [5432], "mem": 301989888, "ok": True, "open": None,
             "can": ["restart"]}]})

    def test_stale_after_90_seconds_keeps_the_items_and_offers_no_restart(self):
        c = self.make()
        self.write([box("photo-db", 1)])
        c.refresh()
        self.now += 90
        c.refresh()
        self.assertEqual(c.view()["state"], "ok")
        self.now += 1
        c.refresh()
        view = c.view()
        self.assertEqual((view["state"], view["ts"]), ("stale", T0))
        self.assertEqual([i["name"] for i in view["items"]], ["photo-db"])
        self.assertEqual(view["items"][0]["can"], [])
        # the helper writes again: fresh at once
        view = self.step(c, [box("photo-db", 1)], seconds=5)
        self.assertEqual((view["state"], view["items"][0]["can"]), ("ok", ["restart"]))

    def test_a_file_that_goes_missing_empties_the_list(self):
        c = self.make()
        self.write([box("photo-db", 1)])
        c.refresh()
        os.remove(self.path())
        c.refresh()
        self.assertEqual(c.view(), {"state": "missing", "ts": None, "more": 0, "items": []})

    def test_bad_rows_are_skipped_and_text_is_tidied(self):
        c = self.make()
        rows = [box("photo-db", 1, image="evil\u202e\nimage:" + "x" * 200),
                dict(box("bad name", 2)), dict(box("-dash", 3)), dict(box("ok-two", 4), id="xyz"),
                dict(box("ok-three", 5), state="sleeping"), "nonsense",
                dict(box("photo-db", 6))]                      # a second one of the same name
        self.write(rows)
        c.refresh()
        items = c.view()["items"]
        self.assertEqual([i["name"] for i in items], ["photo-db"])
        self.assertEqual(items[0]["image"], "evil image:" + "x" * 69)
        self.assertEqual(len(items[0]["image"]), 80)

    def test_restart_needs_actions_and_the_setting(self):
        self.write([box("photo-db", 1)])
        for settings, on, can in (({"restart": True, "what": {}}, True, True),
                                  ({"restart": False, "what": {}}, True, False),
                                  ({"restart": True, "what": {}}, False, False)):
            c = self.make(settings, actions_on=on)
            c.refresh()
            self.assertEqual(c.can_restart, can)
            self.assertEqual(c.view()["items"][0]["can"], ["restart"] if can else [])

    def test_can_restart_by_state(self):
        rows = [box("a-%s" % st, n, state=st, policy="no", finished=T0 - 60 if st in ("exited", "dead") else None)
                for n, st in enumerate(containers.STATES, 1)]
        self.write(rows)
        c = self.make()
        c.refresh()
        can = {i["name"]: i["can"] for i in c.view()["items"]}
        self.assertEqual({n for n, v in can.items() if v}, {"a-running", "a-restarting", "a-exited", "a-created"})


class MemoryTests(Case):
    def test_from_the_cgroup_of_either_driver(self):
        c = self.make()
        self.write([box("one", 1), box("two", 2), box("three", 3), box("four", 4)])
        self.memory(1, 1000)
        self.memory(2, 2000, "/sys/fs/cgroup/docker/%s/memory.current")
        self.memory(3, 3000, "/sys/fs/cgroup/memory/docker/%s/memory.usage_in_bytes")
        c.refresh()
        mem = {i["name"]: i["mem"] for i in c.view()["items"]}
        self.assertEqual(mem, {"one": 1000, "two": 2000, "three": 3000, "four": None})

    def test_null_when_not_running_and_read_again_each_check(self):
        c = self.make()
        self.write([box("one", 1), box("gone", 2, state="exited", policy="no", finished=T0 - 60)])
        self.memory(1, 1000)
        self.memory(2, 5000)
        c.refresh()
        mem = {i["name"]: i["mem"] for i in c.view()["items"]}
        self.assertEqual(mem, {"one": 1000, "gone": None})
        self.memory(1, 1500)
        self.now += 10
        c.refresh()                                     # the same file: memory is read again
        self.assertEqual(c.view()["items"][0]["mem"], 1500)


class ListTests(Case):
    def test_a_short_lived_one_is_listed_once_two_files_had_it(self):
        c = self.make()
        self.write([box("photo-db", 1)])
        c.refresh()
        quick = box("one-off", 9, created=T0 + 25, started=T0 + 25, policy="no")
        view = self.step(c, [box("photo-db", 1), quick])
        self.assertEqual([i["name"] for i in view["items"]], ["photo-db"])
        c.refresh()                                     # the same file read again does not count
        self.assertEqual([i["name"] for i in c.view()["items"]], ["photo-db"])
        view = self.step(c, [box("photo-db", 1), quick])
        self.assertEqual([i["name"] for i in view["items"]], ["one-off", "photo-db"])
        view = self.step(c, [box("photo-db", 1)])
        self.assertEqual([i["name"] for i in view["items"]], ["photo-db"])

    def test_the_same_file_after_a_gap_does_not_count_twice(self):
        c = self.make()
        self.write([box("photo-db", 1)])
        c.refresh()
        rows = [box("photo-db", 1), box("one-off", 9, created=T0 + 25, policy="no")]
        self.step(c, rows)
        written = open(self.path(), "rb").read()
        self.write(raw="broken")
        c.refresh()
        self.assertEqual(c.view()["state"], "unreadable")
        self.write(raw=written)                         # the same file as before the gap
        c.refresh()
        self.assertEqual([i["name"] for i in c.view()["items"]], ["photo-db"])

    def test_on_the_first_file_what_was_made_a_while_ago_is_listed_at_once(self):
        c = self.make()
        self.write([box("old", 1), box("brand-new", 2, created=T0 - 5)])
        c.refresh()
        self.assertEqual([i["name"] for i in c.view()["items"]], ["old"])

    def test_an_ended_one_without_a_policy_stays_a_day(self):
        c = self.make()
        self.write([box("job", 1, state="exited", policy="no", finished=T0 - 86400 + 30),
                    box("old-job", 2, state="exited", policy="no", finished=T0 - 86401),
                    box("never-ran", 3, state="created", policy="no", started=None, created=T0 - 86400 * 9)])
        c.refresh()
        self.assertEqual([i["name"] for i in c.view()["items"]], ["job", "never-ran"])
        view = self.step(c, [box("job", 1, state="exited", policy="no", finished=T0 - 86400 + 30)], seconds=60)
        self.assertEqual(view["items"], [])

    def test_at_most_32_with_trouble_first_then_running(self):
        rows = [box("run-%02d" % n, n) for n in range(40)]
        rows += [box("ended-%02d" % n, 100 + n, state="exited", policy="no", finished=T0 - 60) for n in range(3)]
        rows.append(box("zz-down", 200, state="exited", policy="always", finished=T0 - 60))
        c = self.make()
        self.write(rows)
        c.refresh()
        view = c.view()
        self.assertEqual(len(view["items"]), 32)
        self.assertEqual(view["more"], 44 - 32)
        self.assertEqual(view["items"][0]["name"], "zz-down")
        self.assertFalse(view["items"][0]["ok"])
        self.assertEqual(view["items"][1]["name"], "run-00")
        self.assertTrue(all(i["state"] == "running" for i in view["items"][1:]))

    def test_open_comes_from_the_published_port(self):
        links = {8123: {"url": "https://homelab.example.ts.net:8123/", "from": "serve", "public": False}}
        c = self.make(open_for=links.get)
        self.write([box("home-automation", 1, ports=[1883, 8123]), box("photo-db", 2, ports=[5432])])
        c.refresh()
        opened = {i["name"]: i["open"] for i in c.view()["items"]}
        self.assertEqual(opened, {"home-automation": links[8123], "photo-db": None})

    def test_the_first_port_with_a_link_and_links_newer_than_the_file(self):
        page = {"url": "https://homelab.example.ts.net:9999/", "from": "serve", "public": False}
        known = {}
        c = self.make(open_for=known.get)
        self.write([box("garden", 1, ports=[8888, 9999])])
        c.refresh()
        self.assertIsNone(c.view()["items"][0]["open"])
        known[9999] = page                      # no new file: the link shows all the same
        self.assertEqual(c.view()["items"][0]["open"], page)

    def test_siblings_are_the_other_ports_of_the_one_container(self):
        c = self.make()
        self.assertEqual(c.siblings(8888), [])
        self.write([box("garden", 1, ports=[8888, 9999, 9998]), box("notes", 2, ports=[7700, 7701]),
                    box("notes-old", 3, ports=[7700, 7702])])
        c.refresh()
        self.assertEqual(c.siblings(8888), [9998, 9999])
        self.assertEqual(c.siblings(5432), [])
        self.assertEqual(c.siblings(7700), [])              # two containers name it: nothing decides
        self.now += containers.PORTS_KEEP_S + 1             # the helper went quiet
        self.assertEqual(c.siblings(8888), [])

    def test_a_stopped_container_keeps_its_ports_for_the_link_a_while(self):
        c = self.make(open_for=lambda port: {"url": "http://homelab.example.ts.net:%d/" % port})
        self.step(c, [box("garden", 1, ports=[8888, 9999])])
        stopped = box("garden", 1, state="exited", finished=T0)
        self.step(c, [stopped])
        item = c.view()["items"][0]
        self.assertEqual((item["ports"], item["open"]["url"]), ([], "http://homelab.example.ts.net:8888/"))
        self.assertEqual(c.siblings(8888), [9999])
        self.step(c, [stopped, box("garden-new", 2, ports=[8888, 9999])])     # another one has them now
        self.assertIsNone(c.find("garden")["open"])
        self.step(c, [stopped], seconds=containers.PORTS_KEEP_S)
        self.assertIsNone(c.find("garden")["open"])
        self.assertEqual(c.siblings(8888), [])

    def test_a_broken_link_finder_costs_the_link_only(self):
        def broken(_port):
            raise RuntimeError("boom")
        c = self.make(open_for=broken)
        self.write([box("photo-db", 1, ports=[5432])])
        c.refresh()
        self.assertIsNone(c.view()["items"][0]["open"])


class TroubleTests(Case):
    def ok_of(self, view):
        return {i["name"]: i["ok"] for i in view["items"]}

    def test_a_policy_container_that_does_not_run_is_trouble(self):
        c = self.make()
        self.write([box("db", 1, state="exited", finished=T0 - 60),
                    box("cron", 2, state="exited", policy="no", finished=T0 - 60),
                    box("web", 3, policy="always"),
                    box("worker", 4, state="restarting", policy="on-failure", restarts=4)])
        c.refresh()
        self.assertEqual(self.ok_of(c.view()), {"db": False, "cron": True, "web": True, "worker": False})

    def test_one_seen_running_gets_a_second_look_before_it_counts(self):
        c = self.make()
        self.write([box("db", 1)])
        c.refresh()
        down = [box("db", 1, state="exited", finished=T0 + 20)]
        self.assertEqual(self.ok_of(self.step(c, down)), {"db": True})       # one file: not yet
        self.assertEqual(self.ok_of(self.step(c, down)), {"db": False})      # two in a row: trouble
        self.assertEqual(self.ok_of(self.step(c, [box("db", 1)])), {"db": True})   # it came back

    def test_a_blip_inside_a_restart_is_no_trouble(self):
        c = self.make()
        self.write([box("db", 1)])
        c.refresh()
        self.step(c, [box("db", 1, state="restarting")])
        self.assertEqual(self.ok_of(self.step(c, [box("db", 1)])), {"db": True})

    def test_three_restarts_in_ten_minutes(self):
        c = self.make()
        self.write([box("search", 1, restarts=5)])
        c.refresh()
        self.assertEqual(self.ok_of(self.step(c, [box("search", 1, restarts=6)], seconds=120)), {"search": True})
        self.assertEqual(self.ok_of(self.step(c, [box("search", 1, restarts=7)], seconds=120)), {"search": True})
        self.assertEqual(self.ok_of(self.step(c, [box("search", 1, restarts=8)], seconds=120)), {"search": False})
        # no more restarts: once the three fall out of the last 10 minutes, it is fine again
        for _ in range(3):
            self.step(c, [box("search", 1, restarts=8)], seconds=120)
        self.assertEqual(self.ok_of(self.step(c, [box("search", 1, restarts=8)], seconds=120)), {"search": True})

    def test_three_restarts_spread_over_more_than_ten_minutes_are_fine(self):
        c = self.make()
        self.write([box("search", 1, restarts=0)])
        c.refresh()
        for n in (1, 2, 3):
            view = self.step(c, [box("search", 1, restarts=n)], seconds=330)
        self.assertEqual(self.ok_of(view), {"search": True})

    def test_a_start_by_hand_counts_from_zero_again(self):
        c = self.make()
        self.write([box("search", 1, restarts=10)])
        c.refresh()
        view = self.step(c, [box("search", 1, restarts=0)])
        view = self.step(c, [box("search", 1, restarts=1)])
        self.assertEqual(self.ok_of(view), {"search": True})
        view = self.step(c, [box("search", 1, restarts=3)])         # 3 since the start by hand
        self.assertEqual(self.ok_of(view), {"search": False})

    def test_nothing_is_judged_from_an_old_file(self):
        c = self.make()
        self.write([box("db", 1)])
        c.refresh()
        self.now += 200
        self.write([box("db", 1, state="exited", finished=T0)], ts=self.now - 100)   # new, but already old
        c.refresh()
        view = c.view()
        self.assertEqual((view["state"], self.ok_of(view)), ("stale", {"db": True}))


class RuleTests(Case):
    """rules.py turns `ok: false` into the issue `container.<name>`, and the journal follows."""

    def snap(self, cont, uptime=3600):
        return {"host": {"uptime_s": uptime}, "containers": cont}

    def run_rules(self, state, cont, tracker=None, now=None, uptime=3600):
        verdict, issues = rules.evaluate(self.snap(cont, uptime), state, now or self.now)
        fresh = tracker.update(issues, now or self.now, state.get("blind"), state.get("quiet")) if tracker else []
        return verdict, fresh

    def test_issue_and_journal_and_coming_back(self):
        c = self.make()
        state, tracker = {}, events.Tracker()
        self.write([box("db", 1, state="exited", finished=T0 - 60)])
        c.refresh()
        verdict, fresh = self.run_rules(state, c.view(), tracker)
        self.assertEqual(verdict["level"], "warn")
        issue = verdict["issues"][0]
        self.assertEqual((issue["key"], issue["title"], issue["detail"]), ("container.db", "db is not running",
                                                                           "It has ended"))
        self.assertFalse(issue["self_heals"])
        self.assertEqual([(e["kind"], e["level"], e["title"]) for e in fresh], [("container", "warn", "db is not running")])
        self.now += 30
        self.write([box("db", 1)])
        c.refresh()
        verdict, fresh = self.run_rules(state, c.view(), tracker)
        self.assertEqual(verdict["issues"], [])
        self.assertEqual([(e["kind"], e["level"], e["title"]) for e in fresh], [("container", "good", "db is back")])

    def test_keeps_restarting(self):
        item = {"name": "search", "state": "running", "restarts": 12, "ok": False}
        verdict, _ = self.run_rules({}, {"state": "ok", "items": [item]})
        self.assertEqual(verdict["issues"][0]["title"], "search keeps restarting")
        self.assertEqual(verdict["summary"], "search, a container, keeps restarting.")

    def test_while_the_file_is_not_fresh_showing_issues_stay_and_none_starts(self):
        state, tracker = {}, events.Tracker()
        bad = {"name": "db", "state": "exited", "restarts": 0, "ok": False}
        self.run_rules(state, {"state": "ok", "items": [bad]}, tracker)
        for word in ("stale", "unreadable", "docker-down"):
            other = {"name": "web", "state": "exited", "restarts": 0, "ok": False}
            items = [bad, other] if word == "stale" else []
            verdict, fresh = self.run_rules(state, {"state": word, "items": items}, tracker)
            self.assertEqual([i["key"] for i in verdict["issues"]], ["container.db"], word)
            self.assertEqual(fresh, [], word)
        verdict, fresh = self.run_rules(state, {"state": "ok", "items": []}, tracker)
        self.assertEqual((verdict["issues"], [e["title"] for e in fresh]), ([], ["db is back"]))

    def test_kept_issues_end_quietly_when_the_helper_is_gone(self):
        state, tracker = {}, events.Tracker()
        bad = {"name": "db", "state": "exited", "restarts": 0, "ok": False}
        self.run_rules(state, {"state": "ok", "items": [bad]}, tracker)
        self.assertIn("container.db", tracker.active)
        verdict, fresh = self.run_rules(state, {"state": "missing", "items": []}, tracker)
        self.assertEqual((verdict["issues"], fresh), ([], []))          # gone at once, and no "db is back"
        self.assertNotIn("container.db", tracker.active)
        self.assertNotIn("container.db", state["since"])
        self.now += 3600
        verdict, fresh = self.run_rules(state, {"state": "missing", "items": []}, tracker)
        self.assertEqual((verdict["issues"], fresh), ([], []))

    def test_kept_issues_end_quietly_after_ten_minutes_without_a_fresh_file(self):
        for word in ("stale", "unreadable", "docker-down"):
            state, tracker = {}, events.Tracker()
            bad = {"name": "db", "state": "exited", "restarts": 0, "ok": False}
            self.run_rules(state, {"state": "ok", "items": [bad]}, tracker)
            start = self.now
            items = [bad] if word == "stale" else []
            for step in range(0, 601, 30):                                   # 10 minutes: still kept
                verdict, fresh = self.run_rules(state, {"state": word, "items": items}, tracker, now=start + step)
                self.assertEqual([i["key"] for i in verdict["issues"]], ["container.db"], (word, step))
            verdict, fresh = self.run_rules(state, {"state": word, "items": items}, tracker, now=start + 630)
            self.assertEqual((verdict["issues"], fresh), ([], []), word)
            self.assertNotIn("container.db", tracker.active)
            # a fresh file judges again from scratch, and the 10 minutes start over the next time
            verdict, fresh = self.run_rules(state, {"state": "ok", "items": [bad]}, tracker, now=start + 660)
            self.assertEqual([i["key"] for i in verdict["issues"]], ["container.db"], word)
            self.assertEqual([e["title"] for e in fresh], ["db is not running"], word)
            verdict, _ = self.run_rules(state, {"state": word, "items": items}, tracker, now=start + 900)
            self.assertEqual([i["key"] for i in verdict["issues"]], ["container.db"], word)

    def test_an_old_file_with_nothing_showing_starts_nothing(self):
        state = {}
        bad = {"name": "db", "state": "exited", "restarts": 0, "ok": False}
        verdict, _ = self.run_rules(state, {"state": "stale", "items": [bad]})
        self.assertEqual(verdict["issues"], [])
        self.assertTrue(rules.is_blind("container.db", state["blind"]))

    def test_not_judged_right_after_a_boot(self):
        bad = {"name": "db", "state": "exited", "restarts": 0, "ok": False}
        verdict, _ = self.run_rules({}, {"state": "ok", "items": [bad]}, uptime=30)
        self.assertEqual(verdict["issues"], [])

    def test_off_means_nothing(self):
        state = {}
        verdict, _ = self.run_rules(state, {"state": "off", "items": []})
        self.assertEqual(verdict["issues"], [])
        self.assertFalse(rules.is_blind("container.db", state["blind"]))


class RestartTests(Case):
    def setUp(self):
        super().setUp()
        self.write([box("photo-db", 1), box("cron", 2, state="paused", policy="no")])

    def test_a_restart(self):
        c = self.make()
        c.refresh()
        status, body = c.act("photo-db", "restart", {"name": "Asha"})
        self.assertEqual(status, 200)
        self.assertEqual((body["ok"], body["say"], body["container"]["name"]), (True, "photo-db was restarted.",
                                                                                "photo-db"))
        self.assertEqual(self.ran, [(["systemctl", "--no-ask-password", "start", "--",
                                      "nadi-docker-restart@%s.service" % cid(1)], 60)])     # by its full id
        self.assertEqual(self.store.events, [("info", "action", "photo-db was restarted",
                                              "Asha asked Nadi to restart it.")])
        # the helper wrote no new file here: Nadi waited for one 5 seconds, no longer
        self.assertEqual(self.slept, containers.FRESH_WAIT_S)

    def test_a_name_that_now_belongs_to_another_container_restarts_the_one_listed(self):
        """The unit's instance is the id Nadi's own list has for the name at the press, never the
        name: the root side then restarts that id or nothing."""
        self.write([box("photo-db", 7), box("cron", 2, state="paused", policy="no")])
        c = self.make()
        c.refresh()
        self.assertEqual(c.act("photo-db", "restart", {"name": "Asha"})[0], 200)
        unit = self.ran[0][0][-1]
        self.assertEqual(unit, "nadi-docker-restart@%s.service" % cid(7))
        self.assertRegex(unit, machine.CONTAINER_UNIT_RE)
        self.assertNotIn("photo-db", " ".join(self.ran[0][0]))

    def test_the_answer_has_the_new_file(self):
        c = self.make()
        c.refresh()

        def restarted(argv, timeout):
            self.ran.append(argv)
            self.now += 2
            self.write([box("photo-db", 1, started=self.now)])
            return 0, "", ""
        c.run = restarted
        status, body = c.act("photo-db", "restart", {"name": "Asha"})
        self.assertEqual((status, body["container"]["since"], c.view()["ts"]), (200, self.now, self.now))
        self.assertEqual(self.slept, 0)

    def refused(self, c, name, do="restart"):
        status, body = c.act(name, do, {"name": "Asha"})
        return status, body["error"]

    def test_every_refusal(self):
        c = self.make()
        c.refresh()
        self.assertEqual(self.refused(c, "photo-db", "stop"), (400, "bad-request"))
        for name in ("bad name", "-dash", "x" * 129, "photo-db\n", "../../etc", "", None, 7):
            self.assertEqual(self.refused(c, name), (404, "no-such-container"), name)
        self.assertEqual(self.refused(c, "not-listed"), (404, "no-such-container"))
        self.assertEqual(self.refused(c, "cron"), (409, "not-offered"))           # paused
        self.assertEqual(self.ran, [])
        self.assertEqual(self.store.events, [])

    def test_not_enabled(self):
        for settings, on in (({"restart": False, "what": {}}, True), ({"restart": True, "what": {}}, False)):
            c = self.make(settings, actions_on=on)
            c.refresh()
            self.assertEqual(self.refused(c, "photo-db"), (503, "not-enabled"))
        c = containers.Containers(None, True, self.root)
        self.assertEqual(self.refused(c, "photo-db"), (503, "not-enabled"))

    def test_not_offered_while_the_file_is_old_or_missing(self):
        c = self.make()
        self.now += 100
        self.assertEqual(self.refused(c, "photo-db"), (409, "not-offered"))
        os.remove(self.path())
        self.assertEqual(self.refused(c, "photo-db"), (404, "no-such-container"))
        self.assertEqual(self.ran, [])

    def test_the_list_is_read_again_before_a_press(self):
        c = self.make()
        c.refresh()
        self.now += 30
        self.write([box("cron", 2, state="paused", policy="no")])         # photo-db is gone now
        self.assertEqual(self.refused(c, "photo-db"), (404, "no-such-container"))

    def test_one_press_at_a_time(self):
        lock = threading.Lock()
        c = self.make(acting=lock)
        c.refresh()
        lock.acquire()
        try:
            containers.ACT_WAIT_S, wait = 0.05, containers.ACT_WAIT_S
            try:
                self.assertEqual(self.refused(c, "photo-db"), (429, "busy"))
            finally:
                containers.ACT_WAIT_S = wait
        finally:
            lock.release()
        self.assertEqual(self.ran, [])

    def test_no_restart_offered_while_one_is_under_way(self):
        c = self.make()
        c.refresh()
        seen = []

        def slow_restart(argv, timeout):
            seen.append(c.view()["items"][0]["can"])
            return 0, "", ""
        c.run = slow_restart
        self.assertEqual(c.act("photo-db", "restart", {})[0], 200)
        self.assertEqual(seen, [[]])
        self.assertEqual(c.view()["items"][0]["can"], ["restart"])

    def test_polkit_refusal_is_no_permission(self):
        c = self.make()
        c.refresh()
        for err in ("Failed to start nadi-docker-restart@photo-db.service: Access denied\n",
                    "Failed to start nadi-docker-restart@photo-db.service: Interactive authentication required.\n",
                    "Failed to start nadi-docker-restart@photo-db.service: Unit nadi-docker-restart@photo-db.service "
                    "not found.\n"):
            self.answer = (1, "", err)
            status, body = c.act("photo-db", "restart", {"name": "Asha"})
            self.assertEqual((status, body["error"]), (502, "no-permission"), err)
            self.assertIn("./deploy.sh root-setup", body["say"])
        self.assertEqual(self.store.events[-1], ("info", "action", "photo-db was not restarted",
                                                 "Asha asked Nadi to restart it."))

    def test_a_restart_that_fails_or_hangs(self):
        c = self.make()
        c.refresh()
        self.answer = (1, "", "Job for nadi-docker-restart@photo-db.service failed because the control process "
                              "exited with error code.\n")
        self.assertEqual(self.refused(c, "photo-db"), (502, "failed"))
        self.answer = None
        status, body = c.act("photo-db", "restart", {"name": "Asha"})
        self.assertEqual((status, body["error"]), (502, "failed"))
        self.assertIn("longer than a minute", body["say"])
        self.assertEqual([e[2] for e in self.store.events], ["photo-db did not restart", "photo-db did not restart"])

    def test_who_asked_is_tidied(self):
        c = self.make()
        c.refresh()
        c.act("photo-db", "restart", {"name": "Asha\n\u202eRao"})
        c.act("photo-db", "restart", None)
        self.assertEqual([e[3] for e in self.store.events], ["Asha Rao asked Nadi to restart it.",
                                                             "Someone asked Nadi to restart it."])


if __name__ == "__main__":
    unittest.main()
