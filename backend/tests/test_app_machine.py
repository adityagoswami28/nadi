"""Run now and the server card inside the App: the jobs check carries the new fields, a press
answers with the job as the next snapshot shows it, and a Nadi without the settings runs none
of it."""

import json
import unittest
from unittest import mock

import test_machine as fixtures
from helpers import copy_root
from nadi import actions, config
from nadi import app as app_module
from nadi.store import Store
from nadi.util import Root

ASHA = fixtures.ASHA


class AppMachineCase(unittest.TestCase):
    def app(self, upgrade=False, restart=False, run=True, window=None):
        root = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        jobs = [{"key": "backup", "unit": "backup", "scope": "system", "label": "Nightly backup", "run": run},
                {"key": "photo-index", "unit": "photo-index", "scope": "system", "label": "Photo index"}]
        raw = {"jobs": jobs, "actions": {"allow": ["you@example.com"]}}
        if upgrade or restart:
            raw["actions"]["machine"] = {"upgrade": upgrade, "restart": restart}
        if window is not None:
            raw["restart_window"] = window
        watch = config.check_watch(raw)
        settings = config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root, set())
        app = app_module.App(settings, watch, store, Root(root))
        self.systemd = fixtures.Systemd()
        self.systemd.unit("backup.service", InvocationID=fixtures.RUN_A)
        self.systemd.unit("backup.timer")
        app.machine.run = self.systemd
        app.machine.sleep = lambda s: None
        app.machine.clock = lambda: fixtures.NOW
        quiet = mock.patch.object(fixtures.machine, "log", lambda msg: None)
        quiet.start()
        self.addCleanup(quiet.stop)
        show = lambda units, user: {u: dict(self.systemd.units[(user, u)]) for u in units        # noqa: E731
                                    if (user, u) in self.systemd.units}
        patcher = mock.patch.object(app_module.slow, "systemctl_show", show)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in (("failed_units", []), ("failed_units_by_scope", {"system": [], "user": []})):
            p = mock.patch.object(app_module.slow, name, lambda value=value: value)
            p.start()
            self.addCleanup(p.stop)
        return app

    def snapshot(self, app):
        app.tick(True)
        return json.loads(app.snapshot_json())


class RunNowInTheAppTests(AppMachineCase):
    def test_the_jobs_carry_the_fields_and_the_press_the_job(self):
        app = self.app()
        app._task_jobs()
        snap = self.snapshot(app)
        self.assertEqual(snap["actions"]["jobs"], True)
        self.assertEqual(snap["actions"]["machine"], False)
        backup, index = snap["jobs"]
        self.assertEqual((backup["can_run"], backup["running_since"], backup["started_by"]), (True, None, None))
        self.assertFalse(index["can_run"])
        status, body = app.act_job("backup", ASHA)
        self.assertEqual(status, 200)
        after = self.snapshot(app)["jobs"][0]
        self.assertEqual(body["job"], after)
        self.assertEqual((after["running"], after["running_since"], after["started_by"], after["can_run"]),
                         (True, fixtures.NOW, "Asha Rao", False))
        self.assertEqual(app.act_job("photo-index", ASHA)[0], 404)

    def test_before_the_first_look_every_job_has_the_fields(self):
        snap = self.snapshot(self.app())
        for job in snap["jobs"]:
            self.assertEqual((job["running_since"], job["started_by"], job["can_run"]), (None, None, False))


class ServerCardInTheAppTests(AppMachineCase):
    def started_tasks(self, app):
        names = []
        real = app_module.Task
        app.stop.set()
        with mock.patch.object(app_module, "Task", lambda name, *a, **k: names.append(name) or real(name, *a, **k)), \
                mock.patch.object(app_module.threading, "Thread", lambda **kwargs: mock.Mock()):
            app.start()
        return names

    def test_without_the_table(self):
        app = self.app(run=False)
        snap = self.snapshot(app)
        self.assertEqual(snap["machine"]["upgrade"]["why_not"], "off")
        self.assertEqual(snap["machine"]["restart"]["why_not"], "off")
        self.assertEqual((snap["actions"]["jobs"], snap["actions"]["machine"]), (False, False))
        self.assertNotIn("machine", self.started_tasks(app))
        self.assertEqual(app.act_machine("restart", ASHA)[0], 503)
        self.assertEqual(app.act_job("backup", ASHA)[0], 503)
        self.assertEqual(self.systemd.calls, [])

    def test_with_the_table_the_card_is_looked_at_every_30_seconds(self):
        app = self.app(upgrade=True, restart=True)
        self.assertIn("machine", self.started_tasks(app))
        self.systemd.unit("nadi-upgrade.service")
        app.machine.look()
        snap = self.snapshot(app)
        self.assertTrue(snap["actions"]["machine"])
        self.assertTrue(snap["machine"]["upgrade"]["offered"])
        self.assertEqual(list(snap["machine"]), ["upgrade", "restart", "restart_window"])
        self.assertIsNone(snap["machine"]["restart_window"])             # without [restart_window]

    def test_the_quiet_time_for_a_restart(self):
        app = self.app(restart=True, window={"hermes": "/nonexistent", "t3": "/nonexistent"})
        self.assertIn("window", self.started_tasks(app))
        self.assertEqual(self.snapshot(app)["machine"]["restart_window"]["state"], "unknown")       # not looked yet
        app.window.run = lambda argv, timeout: (0, "", "")
        app.window.has_user = True
        app.window.look()
        card = self.snapshot(app)["machine"]
        self.assertEqual((card["restart_window"]["state"], card["restart_window"]["complete"]), ("now", True))
        self.assertIsNone(card["restart"]["last_ts"])
        # the answer to a press carries the same card as the snapshot
        self.systemd.unit("nadi-upgrade.service", ActiveState="activating")
        app.machine.upgrade_on = True
        status, body = app.act_machine("upgrade", ASHA)
        self.assertEqual((status, list(body["machine"])), (200, ["upgrade", "restart", "restart_window"]))

    def test_the_quiet_time_works_without_the_buttons(self):
        app = self.app(run=False, window={})
        names = self.started_tasks(app)
        self.assertIn("window", names)
        self.assertNotIn("machine", names)
        self.assertNotIn("window", self.started_tasks(self.app(restart=True)))


if __name__ == "__main__":
    unittest.main()
