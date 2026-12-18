"""Containers inside the App: the doors check reads the helper's file, the snapshot and the
verdict carry it, and the Restart button goes through App.act_container."""

import json
import os
import time
import unittest

from helpers import copy_root, make_watch
from nadi import actions, config, containers
from nadi import app as app_module
from nadi.store import Store
from nadi.util import Root


def box(name, n, state="running", policy="unless-stopped"):
    return {"id": ("%x" % n).rjust(64, "c"), "name": name, "image": "postgres:16", "state": state, "health": None,
            "created": time.time() - 86400, "started": time.time() - 3600,
            "finished": time.time() - 60 if state == "exited" else None, "restarts": 0, "policy": policy, "ports": []}


class AppContainerTests(unittest.TestCase):
    def make(self, table=True, allow=True):
        self.root_path = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        watch = make_watch()
        watch["containers"] = {"restart": True, "what": {"photo-db": "The photo library's database"}} if table else None
        watch["actions"] = actions.check_settings({"allow": ["you@example.com"]} if allow else None)
        settings = config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", self.root_path, set())
        app = app_module.App(settings, watch, store, Root(self.root_path))
        app.net.ip_lookup = lambda name: "192.168.1.20"
        self.store = store
        return app

    def write(self, items, ts=None):
        path = os.path.join(self.root_path, containers.FILE.lstrip("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump({"version": 1, "ts": time.time() if ts is None else ts, "docker": "ok",
                       "containers": items}, fh)

    def snapshot(self, app):
        app.tick(True)
        return json.loads(app.snapshot_json())

    def test_off_without_the_table(self):
        app = self.make(table=False)
        self.write([box("photo-db", 1)])
        app._task_doors()
        snap = self.snapshot(app)
        self.assertEqual(snap["containers"], {"state": "off", "ts": None, "more": 0, "items": []})
        self.assertFalse(snap["actions"]["containers"])

    def test_missing_before_the_helper_is_installed(self):
        app = self.make()
        app._task_doors()
        snap = self.snapshot(app)
        self.assertEqual(snap["containers"]["state"], "missing")
        self.assertTrue(snap["actions"]["containers"])
        self.assertEqual([i for i in snap["verdict"]["issues"] if i["key"].startswith("container.")], [])

    def test_the_doors_check_reads_the_file_and_the_verdict_judges_it(self):
        app = self.make()
        self.write([box("photo-db", 1), box("notes-search", 2, state="exited")])
        app._task_doors()
        snap = self.snapshot(app)
        self.assertEqual(snap["containers"]["state"], "ok")
        self.assertEqual([(i["name"], i["ok"], i["what"]) for i in snap["containers"]["items"]],
                         [("notes-search", False, ""), ("photo-db", True, "The photo library's database")])
        issue = next(i for i in snap["verdict"]["issues"] if i["key"] == "container.notes-search")
        self.assertEqual((issue["level"], issue["title"]), ("warn", "notes-search is not running"))

    def test_a_restart_through_the_app(self):
        app = self.make()
        self.write([box("photo-db", 1)])
        app._task_doors()
        asked = []
        app.containers.run = lambda argv, timeout: asked.append(argv) or (0, "", "")
        app.containers.sleep = lambda _s: None
        app.containers.mono = iter(range(0, 1000)).__next__
        status, body = app.act_container("photo-db", "restart", {"name": "Asha"})
        self.assertEqual((status, body["container"]["name"]), (200, "photo-db"))
        self.assertEqual(asked, [["systemctl", "--no-ask-password", "start", "--",
                                  "nadi-docker-restart@%s.service" % ("1".rjust(64, "c"))]])
        self.assertEqual(self.store.recent_events(1)[0]["title"], "photo-db was restarted")

    def test_one_press_at_a_time_with_the_other_buttons(self):
        app = self.make()
        self.assertIs(app.containers.acting, app.demos._acting)


if __name__ == "__main__":
    unittest.main()
