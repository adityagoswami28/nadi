"""Demos inside the App: the doors check fills the list, the snapshot carries it, and a
Nadi without `[actions.demos]` runs none of that code."""

import json
import signal
import time
import unittest
from unittest import mock

import test_demos as fixtures
from helpers import make_watch
from nadi import actions, alerts, brief, collect, config, demos, slow
from nadi import app as app_module
from nadi.store import Store

PROJECTS = fixtures.PROJECTS
TASKS = ["net", "tailscale", "services", "doors", "jobs", "updates", "folders", "outlook"]
THREADS = ["nadi-sampler", "nadi-quick", "nadi-heavy"]


class AppCase(fixtures.Case):
    def watch(self):
        return make_watch()

    def app(self, table, store=None):
        """An App over the made-up machine, with this `[actions]` table in its settings. `store`
        is the history of the Nadi that ran before it, when there was one."""
        self.store = store or Store(":memory:")
        self.addCleanup(self.store.close)
        watch = self.watch()
        watch["actions"] = actions.check_settings(table)
        settings = config.Settings(["127.0.0.1"], fixtures.NADI_PORT, "/nonexistent", "/nonexistent", self.m.tmp, set())
        return app_module.App(settings, watch, self.store, self.m.root)

    def snapshot(self, app):
        app.tick(True)
        return json.loads(app.snapshot_json())

    def started(self, app):
        """Start the app without letting anything run: the names of its tasks and of its threads."""
        tasks, threads = [], []
        real = app_module.Task

        def task(name, *args, **kwargs):
            tasks.append(name)
            return real(name, *args, **kwargs)

        app.stop.set()
        with mock.patch.object(app_module, "Task", task), \
                mock.patch.object(app_module.threading, "Thread",
                                  lambda **kwargs: threads.append(kwargs["name"]) or mock.Mock()):
            app.start()
        return tasks, threads


class WithoutDemosTests(AppCase):
    """No `[actions.demos]`: the snapshot says so and nothing of demos.py runs."""

    TABLES = (None, {}, {"allow": ["you@example.com"], "serve": True},
              {"allow": ["you@example.com"], "agent": {"command": "/home/you/.local/bin/t3",
                                                       "project": "/home/you/projects/server-care"}})

    def test_no_finding_code_runs(self):
        self.m.nadi()
        self.m.proc(401, PROJECTS + "/midnight-game", [5173])           # it is there, and nobody looks
        # Every way into the finding and the stopping: none may be entered.
        for name in ("Finder", "send_signal", "pin", "unit_of", "parse_stat", "parse_uids"):
            self.addCleanup(setattr, demos, name, getattr(demos, name))
            setattr(demos, name, self.fail)
        for name in ("refresh", "_act", "_load", "_save", "_publish", "_describe"):
            self.addCleanup(setattr, demos.Demos, name, getattr(demos.Demos, name))
            setattr(demos.Demos, name, self.fail)
        for table in self.TABLES:
            app = self.app(table)
            self.assertFalse(app.demos.enabled)
            self.assertIsNone(app.demos.finder)
            app.demos.run = app.demos.kill = self.fail                   # no program, no signal
            app._task_doors()
            app._task_doors()
            snap = self.snapshot(app)
            self.assertEqual(snap["demos"], {"ts": None, "items": []})
            self.assertEqual(snap["actions"]["demos"], False)
            self.assertEqual(app.demos.act("p-0000000000", "stop", fixtures.WHO)[0], 503)
            self.assertIsNone(self.store.get(demos.STATE_KEY))           # nothing was written down either
            self.assertEqual(self.store.recent_events(5), [])
        self.assertEqual(self.logged, [])

    def test_the_doors_are_read_as_before(self):
        self.m.listen(22, uid=0)
        app = self.app(None)
        app._task_doors()
        doors = {door["key"]: door for door in self.snapshot(app)["doors"]}
        self.assertEqual((doors["ssh"]["ok"], doors["ssh"]["detail"]), (True, "Listening on port 22"))
        self.assertIs(doors["cockpit"]["ok"], False)

    def test_the_same_tasks_and_threads_with_and_without(self):
        self.assertEqual(self.started(self.app(None)), (TASKS, THREADS))
        ready = self.finder()
        with mock.patch.object(demos, "Finder", lambda table, root, port: ready):
            app = self.app({"allow": ["you@example.com"], "demos": {"roots": [PROJECTS]}})
        self.assertTrue(app.demos.enabled)
        self.assertEqual(self.started(app), (TASKS, THREADS))            # no new task, no new thread


class ServiceButtonTests(AppCase):
    """A press on a watched service's button, through the App (API.md "Service buttons")."""

    def test_the_answer_and_the_next_snapshot_agree(self):
        systemd = fixtures.Systemd(self.m)
        services = {"services": [
            {"key": "chess", "label": "Chess", "scope": "user", "unit": "chess.service", "buttons": ["start", "stop"]},
            {"key": "docker", "label": "Docker", "scope": "system", "unit": "docker.service"}]}
        self.watch = lambda: config.check_watch(services)
        app = self.app({"allow": ["you@example.com"]})
        app.demos.run, app.demos.sleep = systemd, lambda seconds: None
        show = lambda units, user: {unit: systemd.props(unit) for unit in units}        # noqa: E731
        with mock.patch.object(app_module.slow, "systemctl_show", show):
            app._task_services()
            snap = self.snapshot(app)
            self.assertEqual([s["can"] for s in snap["services"]], [["stop"], []])      # no restart: it was not asked for
            self.assertEqual(snap["actions"], {"agent": False, "demos": False, "services": True, "logs": False, "containers": False, "jobs": False, "machine": False, "watch": False})
            status, body = app.act_service("chess", "stop", fixtures.WHO)
            chess = self.snapshot(app)["services"][0]
            self.assertEqual((status, body["service"]), (200, chess))
            self.assertEqual((chess["state"], chess["can"]), ("inactive", ["start"]))
            self.assertTrue(chess["stopped_by"])
            self.assertEqual(app.act_service("chess", "start", fixtures.WHO)[1]["service"]["can"], ["stop"])
            self.assertEqual(app.act_service("docker", "stop", fixtures.WHO)[0], 404)


class DemosCase(AppCase):
    def app(self, table=None, store=None):
        """As above with `[actions.demos]`. The Finder is the real one, made with the machine's
        made-up account and process number instead of the ones this test runs as."""
        made, ready = [], self.finder(never=["backup.service"])

        def finder(table, root, port):
            made.append((table, root, port))
            return ready

        table = table or {"allow": ["you@example.com"], "demos": {"roots": [PROJECTS], "never": ["backup.service"]}}
        with mock.patch.object(demos, "Finder", finder):
            app = super().app(table, store)
        # What the App hands the Finder: the checked table, its own root and its own port.
        self.assertEqual(made, [({"roots": [PROJECTS], "never": ["backup.service"]}, self.m.root, fixtures.NADI_PORT)])
        if store is None:
            self.systemd = fixtures.Systemd(self.m)
        app.demos.run = self.systemd
        self.signals = []
        app.demos.pin = lambda pid: None
        app.demos.kill = lambda pid, sig, handle=None: (self.signals.append((pid, sig)), self.m.end(pid))
        app.demos.sleep = lambda seconds: None
        return app

    def street(self):
        self.m.nadi()
        self.m.listen(22, uid=0)
        self.m.proc(300, PROJECTS + "/garden-notes", [8420], group=fixtures.service("garden-notes.service"))
        self.m.proc(401, PROJECTS + "/midnight-game", [5173, 5174])


class WithDemosTests(DemosCase):
    def test_the_doors_check_fills_the_list_and_the_snapshot_carries_it(self):
        self.street()
        app = self.app()
        snap = self.snapshot(app)
        self.assertEqual((snap["actions"], snap["demos"]), ({"agent": False, "demos": True, "services": False, "logs": False, "containers": False, "jobs": False, "machine": False, "watch": False}, {"ts": None, "items": []}))
        app._task_doors()
        snap = self.snapshot(app)
        self.assertEqual(snap["actions"], {"agent": False, "demos": True, "services": False, "logs": False, "containers": False, "jobs": False, "machine": False, "watch": False})
        self.assertIsInstance(snap["demos"]["ts"], float)
        items = snap["demos"]["items"]
        self.assertEqual([(i["kind"], i["project"], i["ports"], i["state"], i["can_start"]) for i in items], [
            ("unit", "garden-notes", [8420], "running", False),
            ("process", "midnight-game", [5173, 5174], "running", False)])
        for item in items:
            self.assertEqual(list(item), ["id", "kind", "name", "project", "programs", "ports", "state", "since", "mem",
                                          "can_start"])
        doors = {door["key"]: door for door in snap["doors"]}            # the doors, from the same read
        self.assertEqual((doors["ssh"]["ok"], doors["cockpit"]["ok"]), (True, False))

    def test_one_read_of_the_listening_sockets_serves_both(self):
        self.street()
        app = self.app()
        reads, real = [], collect.read_listen_sockets
        with mock.patch.object(collect, "read_listen_sockets", lambda root: reads.append(root) or real(root)), \
                mock.patch.object(collect, "read_listeners", self.fail):
            app._task_doors()
        self.assertEqual(reads, [self.m.root])
        self.assertEqual(len(app.demos.view()["items"]), 2)
        self.assertEqual(self.systemd.verbs(), [])                       # looking stops and starts nothing

    def test_a_finder_that_breaks_costs_the_list_and_not_the_doors(self):
        self.street()
        app = self.app()
        app.demos.finder.look = lambda sockets=None: 1 / 0
        app._task_doors()                                                # logged once, and the check goes on
        snap = self.snapshot(app)
        self.assertEqual(snap["demos"], {"ts": None, "items": []})
        self.assertIs({door["key"]: door for door in snap["doors"]}["ssh"]["ok"], True)

    def test_a_stop_is_in_the_journal_of_the_next_snapshot_and_no_message_goes_out(self):
        self.street()
        app = self.app()
        app._task_doors()
        before = self.snapshot(app)["verdict"]
        sent = []
        app.alerter = alerts.Alerter(alerts.check_settings({"to": [{
            "kind": "ntfy", "url": "https://ntfy.example/a-long-name-nobody-guesses"}], "min_level": "watch"}),
            "homelab", send=sent.append)
        game = fixtures.pid_of(PROJECTS + "/midnight-game")
        status, body = app.demos.act(game, "stop", fixtures.WHO)
        self.assertEqual((status, body["demo"]), (200, None))
        self.assertEqual(self.signals, [(401, signal.SIGTERM)])
        snap = self.snapshot(app)
        self.assertEqual([i["project"] for i in snap["demos"]["items"]], ["garden-notes"])
        entry = snap["events"][0]
        self.assertEqual((entry["level"], entry["kind"], entry["detail"]),
                         ("info", "action", "Asha asked Nadi to stop it."))
        self.assertEqual(snap["verdict"], before)                        # the verdict is not about demos
        self.assertEqual(app.alerter._queue.qsize(), 0)
        self.assertEqual(sent, [])

    def test_the_brief_says_nothing_of_demos(self):
        self.street()
        app = self.app()
        app._task_doors()
        before = brief.text(self.snapshot(app))
        app.demos.act(fixtures.uid_of("garden-notes.service"), "stop", fixtures.WHO)
        snap = self.snapshot(app)
        self.assertEqual(snap["events"][0]["kind"], "action")
        self.assertEqual({i["project"]: i["state"] for i in snap["demos"]["items"]},
                         {"garden-notes": "stopped", "midnight-game": "running"})
        self.assertEqual(brief.text(snap), before)
        self.assertEqual(sorted(brief.as_json(snap)), ["headline", "issues", "level", "text", "ts"])


class WatchedServiceTests(DemosCase):
    """A service Nadi watches that is also a demo. Stopped with Nadi's own button it is shown as
    stopped on purpose: no issue, no journal entry of trouble, no message. Anything else that
    takes it down is a problem as before."""

    UNIT, KEY = "photo-wall.service", "service.photo-wall"
    ID = fixtures.uid_of(UNIT)

    def setUp(self):
        super().setUp()
        self.system = "active"                  # the state of the system unit that has the same name
        self.silent = False                     # does systemctl answer the services check?
        self.on_show = None                     # called once systemd has answered, before Nadi has read it
        self.addCleanup(setattr, slow, "systemctl_show", slow.systemctl_show)
        slow.systemctl_show = self.show
        self.addCleanup(setattr, slow, "probe", slow.probe)
        slow.probe = lambda url, expect, timeout=3: True

    def show(self, units, user):
        if self.silent:
            return None
        out = {}
        for unit in units:
            out[unit] = self.systemd.props(unit) if user and unit == self.UNIT else {
                "Id": unit, "LoadState": "loaded", "InvocationID": "0" * 31 + "1",
                "ActiveState": self.system if unit == self.UNIT else "active"}
        if user and self.on_show:
            self.on_show()
        return out

    def watch(self):
        watch = make_watch()
        for key, scope in (("photo-wall", "user"), ("other-wall", "system")):
            watch["services"].append({"key": key, "unit": self.UNIT, "scope": scope, "label": "Photo wall",
                                      "what": ""})
        watch["doors"] = []
        watch["alerts"] = alerts.check_settings({"min_level": "warn", "to": [{
            "kind": "ntfy", "url": "https://ntfy.example/a-long-name-nobody-guesses"}]})
        return watch

    def app(self, table=None, store=None):
        app = super().app(table, store)
        app.slow_ready.set()
        return app

    def running(self):
        self.m.nadi()
        self.m.proc(300, PROJECTS + "/photo-wall", [8090], group=fixtures.service(self.UNIT))
        app = self.app()
        self.round(app)
        self.assertEqual(self.trouble(app), [])
        return app

    def round(self, app):
        """One round of the worker's checks, and the readings that follow it. Returns what the
        services check asked for: None, or seconds to an early second look."""
        app._task_doors()
        again = app._task_services()
        app.tick(True)
        app.tick(False)
        return again

    def row(self, app, key="photo-wall"):
        return next(s for s in app.snapshot()["services"] if s["key"] == key)

    def trouble(self, app):
        """Every trace of trouble: issues, journal entries about a service, messages waiting."""
        app.tick(True)
        return ([i["key"] for i in app.snapshot()["verdict"]["issues"] if i["key"].startswith("service.")]
                + [e["title"] for e in self.store.recent_events(50) if e["kind"] == "service"]
                + ["a message"] * app.alerter._queue.qsize())

    def press(self, app, do="stop", status=200):
        self.assertEqual(app.demos.act(self.ID, do, fixtures.WHO)[0], status)

    def test_stopped_through_nadi_is_calm(self):
        app = self.running()
        before = app.snapshot()["verdict"]
        for state in ("inactive", "failed"):
            self.press(app)
            self.systemd.active[self.UNIT] = state
            for _n in range(3):
                self.assertIsNone(self.round(app))              # sure at once: nothing to look at again
                self.assertEqual(self.trouble(app), [])
                row = self.row(app)
                self.assertEqual((row["state"], row["ok"], row["stopped_by"]), (state, False, "Asha"))
            snap = app.snapshot()
            self.assertEqual(snap["verdict"], before)
            self.assertIn("is at peace", brief.text(snap))
            self.assertIsNone(self.row(app, "other-wall")["stopped_by"])
            self.systemd.on_start = lambda unit: self.m.proc(350, PROJECTS + "/photo-wall", [8090],
                                                             group=fixtures.service(unit), start=95000)
            self.press(app, "start")
            self.round(app)
            row = self.row(app)
            self.assertEqual((row["state"], row["ok"], row["stopped_by"]), ("active", True, None))
            self.assertEqual(self.trouble(app), [])             # and no "is back": it was never called down

    def test_a_system_unit_of_the_same_name_is_not_excused(self):
        app = self.running()
        self.press(app)
        self.system = "failed"
        self.round(app)
        self.round(app)
        self.assertIsNone(self.row(app, "other-wall")["stopped_by"])
        self.assertEqual([i["key"] for i in app.snapshot()["verdict"]["issues"]], ["service.other-wall"])

    def test_never_stopped_through_nadi(self):
        app = self.running()
        self.systemd.active[self.UNIT] = "failed"
        self.assertEqual(self.round(app), app_module.RECHECK_S)
        self.round(app)
        self.assertEqual(self.trouble(app), [self.KEY, "Photo wall stopped", "a message"])

    def test_started_by_hand_and_crashed_before_any_check(self):
        app = self.running()
        self.press(app)
        self.round(app)
        self.systemd.begin(self.UNIT, "failed", "exit-code")
        self.round(app)
        self.assertIsNone(self.row(app)["stopped_by"])
        self.assertEqual(self.trouble(app), [self.KEY, "Photo wall stopped", "a message"])

    def test_a_start_that_fails(self):
        app = self.running()
        self.press(app)
        self.round(app)
        self.systemd.starts = False
        self.press(app, "start", 502)
        self.round(app)
        self.assertEqual(self.trouble(app), [self.KEY, "Photo wall stopped", "a message"])

    def test_missing(self):
        app = self.running()
        self.press(app)
        self.round(app)
        self.systemd.loaded[self.UNIT], self.systemd.active[self.UNIT] = "not-found", "inactive"
        self.round(app)
        self.assertEqual((self.row(app)["state"], self.row(app)["stopped_by"]), ("missing", None))
        self.assertEqual(self.trouble(app)[0], self.KEY)

    def test_a_check_in_the_middle_of_the_stop(self):
        app = self.running()

        def check(unit):
            for state in ("deactivating", "inactive", "failed"):
                self.systemd.active[unit] = state
                app._task_services()
                self.assertEqual(self.trouble(app), [], state)
                self.assertEqual(self.row(app)["stopped_by"], "Asha", state)

        self.systemd.on_stop = check                            # the stop is not written down yet
        self.press(app)
        self.round(app)
        self.assertEqual(self.trouble(app), [])

    def test_a_check_that_read_systemd_before_the_start_and_judges_after_it(self):
        app = self.running()
        self.press(app)
        self.round(app)
        self.systemd.on_start = lambda unit: self.m.proc(350, PROJECTS + "/photo-wall", [8090],
                                                         group=fixtures.service(unit), start=95000)

        def start():
            self.on_show = None
            self.press(app, "start")

        self.on_show = start
        self.assertEqual(app._task_services(), app_module.RECHECK_S)     # too old to say: looked at again, the row stays
        self.assertEqual(self.row(app)["stopped_by"], "Asha")
        self.assertEqual(self.trouble(app), [])
        self.round(app)
        self.assertIs(self.row(app)["ok"], True)
        self.assertEqual(self.trouble(app), [])

    def test_a_slow_stop(self):
        app = self.running()
        clock = [time.time()]
        app.demos.clock = lambda: clock[0]
        self.systemd.stops = False
        self.systemd.active[self.UNIT] = "deactivating"
        self.press(app, status=502)
        with mock.patch.object(app_module.time, "time", lambda: clock[0]):
            for _n in range(5):                                 # two and a half minutes: more than a service
                self.round(app)                                 # that is stopping by itself would get
                self.assertEqual(self.trouble(app), [])
                clock[0] += 30
            self.systemd.active[self.UNIT] = "failed"
            self.m.end(300)
            self.round(app)
            self.assertEqual((self.trouble(app), self.row(app)["stopped_by"]), ([], "Asha"))

    def test_a_slow_stop_that_hangs_is_trouble_after_all(self):
        app = self.running()
        clock = [time.time()]
        app.demos.clock = lambda: clock[0]
        self.systemd.stops = False
        self.systemd.active[self.UNIT] = "deactivating"
        self.press(app, status=502)
        with mock.patch.object(app_module.time, "time", lambda: clock[0]):
            for _n in range(8):
                self.round(app)
                clock[0] += 30
            self.assertEqual(self.trouble(app)[0], self.KEY)

    def test_after_a_restart_of_nadi(self):
        app = self.running()
        self.press(app)
        self.systemd.active[self.UNIT] = "failed"
        self.round(app)
        app._save_state()
        again = self.app(store=self.store)
        self.assertEqual(self.trouble(again), [])               # before its first check
        self.round(again)
        self.assertEqual((self.trouble(again), self.row(again)["stopped_by"]), ([], "Asha"))

    def test_a_stop_of_forty_days_ago_after_a_restart_of_nadi(self):
        app = self.running()
        self.press(app)
        self.systemd.active[self.UNIT] = "failed"
        self.round(app)
        saved = self.store.get(demos.STATE_KEY)
        saved["stopped"][self.UNIT]["ts"] -= 40 * 86400
        self.store.set(demos.STATE_KEY, saved)
        again = self.app(store=self.store)
        again._task_doors()                                     # the first look at the demos, before any services check
        for _n in range(2):
            self.round(again)
            self.assertEqual((self.trouble(again), self.row(again)["stopped_by"]), ([], "Asha"))
        # it ran again since: trouble as before, and the old row is no longer kept for it
        self.systemd.begin(self.UNIT, "failed", "exit-code")
        self.round(again)
        self.assertEqual(self.trouble(again), [self.KEY, "Photo wall stopped", "a message"])
        self.round(again)
        self.assertEqual(again.demos.view()["items"], [])

    def test_the_demos_are_told_the_watched_user_units_and_no_others(self):
        watch = self.watch()
        watch["services"] += [{"key": "wiki", "unit": "wiki.service", "scope": "system", "label": "Wiki", "what": ""},
                              {"key": "page", "url": "http://127.0.0.1:8090/", "scope": "probe", "label": "Page",
                               "what": "", "expect": {}}]
        with mock.patch.object(self, "watch", lambda: watch):
            told = self.app().demos.watched
        self.assertEqual(told, {s["unit"] for s in watch["services"] if s["scope"] == "user"})
        self.assertIn(self.UNIT, told)
        self.assertNotIn("wiki.service", told)

    def test_an_issue_that_was_showing_ends_without_a_word(self):
        app = self.running()
        self.systemd.active[self.UNIT] = "failed"
        self.round(app)
        self.round(app)
        self.assertEqual(self.trouble(app), [self.KEY, "Photo wall stopped", "a message"])
        self.assertIn(self.KEY, app.alerter._told)
        # started by hand, and stopped from the page before Nadi's next services check
        self.systemd.begin(self.UNIT)
        self.press(app)
        self.round(app)
        self.assertEqual(self.trouble(app), ["Photo wall stopped", "a message"])      # the old ones, no new one
        self.assertEqual(app.snapshot()["verdict"]["level"], "ok")
        self.assertNotIn(self.KEY, app.alerter._told)
        self.assertNotIn(self.KEY, app.tracker.active)

    def test_systemd_not_answering_keeps_the_calm_row(self):
        app = self.running()
        self.press(app)
        self.round(app)
        self.silent = True
        for expected in ("Asha", "Asha", None, None):           # after three times, nothing is known any more
            self.round(app)
            self.assertEqual(self.row(app)["stopped_by"], expected)
            self.assertEqual(self.trouble(app), [])

    def test_without_the_table_a_remembered_stop_excuses_nothing(self):
        app = self.running()
        self.press(app)
        self.systemd.active[self.UNIT] = "failed"
        # the same history and the same server, and `[actions.demos]` taken out of the settings
        app = AppCase.app(self, {"allow": ["you@example.com"]}, self.store)
        self.round(app)
        self.assertIsNone(self.row(app)["stopped_by"])
        self.assertEqual([i["key"] for i in app.snapshot()["verdict"]["issues"]], [self.KEY])


class QuietTests(unittest.TestCase):
    """A stop or a start is written down for the page. It is never a message to a phone and
    never a word in the brief."""

    TITLES = ("Midnight game was stopped", "Garden notes was started", "Garden notes did not stop",
              "Garden notes did not start", "Midnight game was stopped and came back")

    def entries(self):
        return [{"ts": fixtures.NOW, "level": "info", "kind": "action", "title": title,
                 "detail": "Asha asked Nadi to stop it."} for title in self.TITLES]

    def test_alerts_send_nothing_for_it(self):
        target = {"kind": "ntfy", "url": "https://ntfy.example/a-long-name-nobody-guesses"}
        for table in ({"to": [target]}, {"to": [target], "min_level": "watch"},
                      {"to": [target], "min_level": "watch", "restarts": True, "recoveries": True}):
            alerter = alerts.Alerter(alerts.check_settings(table), "homelab", send=self.fail)
            verdict = {"level": "ok", "issues": []}
            self.assertEqual(alerter._choose(self.entries(), verdict), [], table)
            alerter.notify(self.entries(), verdict)
            self.assertEqual(alerter._queue.qsize(), 0, table)

    def test_the_brief_reads_the_verdict_and_nothing_else(self):
        verdict = {"level": "ok", "headline": "At peace", "summary": "All is well.", "issues": []}
        plain = {"ts": fixtures.NOW, "host": {"name": "homelab"}, "verdict": verdict}
        busy = dict(plain, events=self.entries(), actions={"agent": False, "demos": True}, demos={
            "ts": fixtures.NOW, "items": [{"id": "p-0a1b2c3d4e", "kind": "process", "name": "midnight-game",
                                           "project": "midnight-game", "programs": ["node"], "ports": [5173], "state": "running",
                                           "since": fixtures.NOW, "mem": None, "can_start": False}]})
        self.assertEqual(brief.text(busy), brief.text(plain))
        self.assertEqual(brief.as_json(busy), brief.as_json(plain))


if __name__ == "__main__":
    unittest.main()
