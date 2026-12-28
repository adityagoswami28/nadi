"""The "Watch it" button (watching.py, API.md "Watch it"), through a whole App: its settings file is a
real one in a folder made for the test, and systemd is a table of made-up units."""

import os
import shutil
import stat
import tempfile
import threading
import unittest
from unittest import mock

import test_discover as found
from helpers import copy_root
from nadi import app as app_module
from nadi import config, demos, settings_file, slow, watching
from nadi.store import Store
from nadi.util import ConfigError, Root

SETTINGS = '''# what I watch
[server]
hosts = ["homelab"]

[[services]]
key   = "media-server"
label = "Media server"        # films
scope = "user"
unit  = "media-server.service"

# ---- the rest

[discover]

[actions]
allow = ["you@example.com"]

[actions.watch]
buttons = ["start", "stop", "restart"]
'''
WHO = {"name": "Asha", "login": "you@example.com"}
LONG = "Print queue: big prints wait their turn here so that the small ones stay quick"


class WatchCase(unittest.TestCase):
    TEXT = SETTINGS

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nadi-watching-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "nadi.toml")
        self.save(self.TEXT)
        self.states = {}
        for name in ("systemctl_show", "run", "failed_units_by_scope"):
            self.addCleanup(setattr, slow, name, getattr(slow, name))
        slow.systemctl_show = lambda units, user: {
            u: {"Id": u, "LoadState": "loaded", "ActiveState": self.states.get(u, "active"), "MemoryCurrent": "88000000",
                "ActiveEnterTimestamp": "@1797200000", "Restart": "always", "NRestarts": "0"} for u in units}
        self.units = {"recipe-box.service": "Recipe box", "print-queue.service": LONG, "media-server.service": "Media"}
        slow.run = self.systemctl
        self.logged = []
        for module in (watching, settings_file):
            if hasattr(module, "log"):
                patch = mock.patch.object(module, "log", self.logged.append)
                patch.start()
                self.addCleanup(patch.stop)
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.app = self.start()

    def systemctl(self, argv, timeout):
        if argv[:3] != ["systemctl", "--user", "show"]:
            return None
        return 0, found.show(*(found.unit(name, Description=text, ActiveState=self.states.get(name, "active"))
                               for name, text in self.units.items())), ""

    def save(self, text):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(self.path, 0o600)

    def text(self):
        with open(self.path, encoding="utf-8") as fh:
            return fh.read()

    def start(self):
        """A Nadi that has just started, on the file as it is and the history as it is."""
        with open(self.path, "rb") as fh:
            checked = config.check_bytes(fh.read(), self.path)
        root = copy_root(self)
        settings = config.Settings(["127.0.0.1"], 10800, "/nonexistent", "/nonexistent", root, set(), file=self.path)
        app = app_module.App(settings, checked["watch"], self.store, Root(root))
        app.discover.home = found.HOME
        app.discover.folders = [found.HOME + "/.config/systemd/user"]
        app.discover.own = frozenset(["nadi.service"])
        app.slow_ready.set()
        app._task_discover()
        app._task_services()
        app.tick(True)
        return app

    def rows(self, app=None):
        return {s["key"]: s for s in (app or self.app).snapshot()["services"]}

    def add(self, key="auto.recipe-box"):
        return self.app.act_watch(key, "add", WHO)

    def remove(self, key="recipe-box"):
        return self.app.act_watch(key, "remove", WHO)

    def refused(self, answer, status, error):
        self.assertEqual((answer[0], answer[1]["ok"], answer[1]["error"]), (status, False, error))
        self.assertTrue(answer[1]["say"].endswith("."))

    def titles(self):
        return [e["title"] for e in self.store.recent_events(20)]


class AddTests(WatchCase):
    def test_one_press_and_it_is_watched_without_a_restart(self):
        self.assertEqual(self.rows()["auto.recipe-box"]["watch"], "add")
        status, body = self.add()
        self.assertEqual((status, body["ok"], body["existing"], body["say"]), (200, True, False, "Nadi watches Recipe box now."))
        svc = body["service"]
        self.assertEqual({k: svc[k] for k in ("key", "label", "found", "new", "first_seen", "watch", "ok", "can")},
                         {"key": "recipe-box", "label": "Recipe box", "found": False, "new": False, "first_seen": None,
                          "watch": "remove", "ok": True, "can": ["restart", "stop"]})
        rows = self.rows()
        self.assertEqual(list(rows), ["media-server", "recipe-box", "auto.print-queue"])
        self.assertIsNone(rows["media-server"]["watch"])             # written by hand: only a hand takes it out
        self.assertEqual(self.app.procs.watched[("user", "recipe-box.service")], "recipe-box")
        self.app._task_discover()                                    # and the next look does not find it anew
        self.assertNotIn("auto.recipe-box", self.rows())
        self.assertEqual(self.titles(), ["Recipe box is watched now"])
        self.assertEqual(self.store.recent_events(1)[0]["detail"], "Asha asked Nadi to watch it. It is in the settings file.")

    def test_the_file_has_one_block_more_and_nothing_else_changed(self):
        self.add()
        text = self.text()
        block = text[text.index("# Added from Nadi's page, "):text.index("# ---- the rest")]
        self.assertEqual(text.replace("\n" + block.rstrip("\n") + "\n", "", 1), SETTINGS)
        self.assertIn('[[services]]\nkey     = "recipe-box"\nlabel   = "Recipe box"\nscope   = "user"\n'
                      'unit    = "recipe-box.service"\nbuttons = ["start", "stop", "restart"]\n', block)
        self.assertNotIn("Asha", text)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(os.listdir(self.dir), ["nadi.toml"])

    def test_a_long_description_becomes_a_name_and_what_it_does(self):
        _status, body = self.add("auto.print-queue")
        self.assertEqual((body["service"]["label"], body["service"]["what"]), ("Print queue", "Big prints wait their turn here so that the small ones stay quick"))
        self.assertIn('what    = "Big prints wait their turn here so that the small ones stay quick"', self.text())

    def test_a_restart_changes_nothing(self):
        self.add()
        before = self.rows()
        self.app = self.start()
        after = self.rows()
        self.assertEqual(list(after), list(before))
        self.assertEqual({k: v for k, v in after["recipe-box"].items() if k != "since"},
                         {k: v for k, v in before["recipe-box"].items() if k != "since"})
        self.assertEqual(self.remove()[0], 200)                      # the way back is remembered
        self.assertEqual(self.text(), SETTINGS)

    def test_twice(self):
        first, second = self.add(), self.add()
        self.assertEqual((first[1]["existing"], second[0], second[1]["existing"]), (False, 200, True))
        self.assertEqual(second[1]["service"]["key"], "recipe-box")
        self.assertEqual(self.text().count("recipe-box.service"), 1)
        self.assertEqual(self.titles(), ["Recipe box is watched now"])

    def test_many_devices_at_once(self):
        answers = []
        keys = ["auto.recipe-box", "auto.print-queue"] * 4
        threads = [threading.Thread(target=lambda key=key: answers.append(self.add(key))) for key in keys]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([a[0] for a in answers], [200] * 8)
        self.assertEqual(sum(not a[1]["existing"] for a in answers), 2)
        text = self.text()
        self.assertEqual((text.count("recipe-box.service"), text.count("print-queue.service")), (1, 1))
        self.assertEqual(list(self.rows()), ["media-server", "recipe-box", "print-queue"]
                         if text.index("recipe-box") < text.index("print-queue") else ["media-server", "print-queue", "recipe-box"])

    def test_a_hand_edit_that_nadi_has_not_read_yet_stays(self):
        mine = SETTINGS.replace("# ---- the rest", '[[services]]\nkey   = "recipes"\nlabel = "Soups"\nscope = "user"\n'
                                'unit  = "recipe-box.service"\n\n# ---- the rest')
        self.save(mine)
        status, body = self.add()                                    # named by hand already: that entry counts
        self.assertEqual((status, body["existing"], body["service"]["key"], body["service"]["label"], body["service"]["watch"]),
                         (200, True, "recipes", "Soups", None))
        self.assertEqual(self.text(), mine)
        self.add("auto.print-queue")
        self.assertIn('label = "Soups"', self.text())
        self.assertEqual(self.text().count("[[services]]"), 3)

    def test_a_key_that_is_taken(self):
        self.save(SETTINGS.replace('"media-server"\n', '"recipe-box"\n'))
        self.assertEqual(self.add()[1]["service"]["key"], "recipe-box-2")

    def test_only_a_service_nadi_found_itself(self):
        for key in ("auto.sshd", "auto.media-server", "media-server", "recipe-box", "recipe-box.service", "auto.../x", "auto."):
            with self.subTest(key=key):
                answer = self.add(key)
                if key == "auto.media-server":                       # watched already, by hand
                    self.assertEqual((answer[0], answer[1]["existing"]), (200, True))
                else:
                    self.refused(answer, 404, "no-such-service")
        self.assertEqual(self.text(), SETTINGS)

    def test_a_description_with_toml_in_it_is_only_words(self):
        evil = 'x"\n[actions]\nallow = ["eve@example.com"]\n#'
        self.units["odd.service"] = evil.replace("\n", "\\n")
        with mock.patch.object(slow, "parse_show", lambda text: {"odd.service": dict(
                p.split("=", 1) for p in found.unit("odd.service", Description="-").split("\n")) | {"Description": evil}}):
            self.app._task_discover()
        self.assertEqual(self.add("auto.odd")[0], 200)
        with open(self.path, "rb") as fh:
            checked = config.check_bytes(fh.read(), "it")
        self.assertEqual(checked["watch"]["actions"]["allow"], ["you@example.com"])
        self.assertEqual(len(checked["watch"]["services"]), 2)

    def test_when_it_is_down_nadi_says_so_from_now_on(self):
        self.states["recipe-box.service"] = "failed"
        self.app._task_services()
        self.app.tick(True)
        self.assertEqual([i["key"] for i in self.app.snapshot()["verdict"]["issues"] if "recipe" in i["key"]], [])
        self.assertEqual(self.add()[1]["service"]["state"], "failed")
        for _ in range(3):
            self.app.tick(True)
        self.assertIn("service.recipe-box", [i["key"] for i in self.app.snapshot()["verdict"]["issues"]])


class RefusalTests(WatchCase):
    """After each of these the file is as it was, and so is what Nadi watches."""

    def unchanged(self, text=SETTINGS):
        self.assertEqual(self.text(), text)
        self.assertEqual(os.listdir(self.dir), ["nadi.toml"])
        self.assertEqual(list(self.rows()), ["media-server", "auto.print-queue", "auto.recipe-box"])
        self.assertEqual((self.titles(), self.app.watching.added), ([], {}))

    def test_a_file_with_a_mistake(self):
        for text in (SETTINGS + "[server\n", SETTINGS.replace('"user"', '"nobody"')):
            self.save(text)
            self.refused(self.add(), 409, "bad-settings")
            self.unchanged(text)

    def test_no_file_any_more(self):
        os.unlink(self.path)
        self.refused(self.add(), 409, "bad-settings")
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_disk_that_is_full_or_read_only(self):
        for name in ("fsync", "replace"):
            with mock.patch.object(settings_file.os, name, side_effect=OSError(28, "No space left on device")):
                self.refused(self.add(), 502, "failed")
            self.unchanged()
        self.assertIn("No space left", self.logged[-1])

    def test_someone_holds_the_file(self):
        self.app.watching.file.wait = 0.1
        with settings_file.locked(self.dir):
            self.refused(self.add(), 429, "busy")
        self.unchanged()

    def test_someone_saves_it_at_that_moment(self):
        real = settings_file.add_service

        def slow_hand(text, entry, note):
            self.save(SETTINGS + "# mine\n")
            return real(text, entry, note)
        with mock.patch.object(settings_file, "add_service", slow_hand):
            self.refused(self.add(), 409, "changed")
        self.unchanged(SETTINGS + "# mine\n")

    def test_a_form_that_cannot_be_added_to(self):
        with mock.patch.object(settings_file, "_place", lambda text: text.index("[actions.watch]")):
            with mock.patch.object(settings_file, "service_block", lambda entry, note: "x = 1\n"):
                self.refused(self.add(), 409, "no-place")
        self.unchanged()


class OffTests(WatchCase):
    TEXT = SETTINGS.replace("[actions.watch]\n", "").replace('buttons = ["start", "stop", "restart"]\n', "")

    def test_off_without_the_table(self):
        self.refused(self.add(), 503, "not-enabled")
        self.refused(self.remove("media-server"), 503, "not-enabled")
        self.assertEqual(self.text(), self.TEXT)
        self.assertEqual({s["watch"] for s in self.rows().values()}, {None})
        snap = self.app.snapshot()
        self.assertIs(snap["actions"]["watch"], False)
        self.assertEqual((snap["discover"]["file"], snap["discover"]["buttons"]), (self.path, []))


class RemoveTests(WatchCase):
    def test_a_mistaken_press_is_taken_back(self):
        self.add()
        status, body = self.remove()
        self.assertEqual((status, body["ok"], body["say"]), (200, True, "Nadi does not watch Recipe box any more."))
        self.assertEqual((body["service"]["key"], body["service"]["found"], body["service"]["watch"], body["service"]["can"]),
                         ("auto.recipe-box", True, "add", []))
        self.assertEqual(self.text(), SETTINGS)
        self.assertEqual(list(self.rows()), ["media-server", "auto.print-queue", "auto.recipe-box"])
        self.assertEqual(sorted(self.titles()), ["Recipe box is not watched any more", "Recipe box is watched now"])
        self.assertEqual(self.add()[0], 200)                         # and once more
        self.assertEqual(self.remove()[0], 200)
        self.assertEqual(self.text(), SETTINGS)

    def test_one_that_is_down_goes_without_a_word_that_it_is_back(self):
        self.add()
        self.states["recipe-box.service"] = "failed"
        for _ in range(2):
            self.app._task_services()
            self.app.tick(True)
        self.assertIn("service.recipe-box", [i["key"] for i in self.app.snapshot()["verdict"]["issues"]])
        before = sorted(self.titles())
        status, body = self.remove()
        self.assertEqual((status, body["service"]["state"]), (200, "failed"))        # still on the list, though it failed
        for _ in range(3):
            self.app.tick(True)
        self.assertEqual([i["key"] for i in self.app.snapshot()["verdict"]["issues"] if "recipe" in i["key"]], [])
        # compared without their order: here all of them are written within one instant
        self.assertEqual(sorted(self.titles()), sorted(before + ["Recipe box is not watched any more"]))

    def test_only_what_the_button_added(self):
        self.refused(self.remove("media-server"), 404, "not-added")
        self.refused(self.remove("nothing"), 404, "no-such-service")
        self.refused(self.remove("auto.recipe-box"), 404, "no-such-service")
        self.assertEqual(self.text(), SETTINGS)

    def test_not_once_a_person_has_edited_it(self):
        self.add()
        edited = self.text().replace('"Recipe box"', '"Soups"')
        self.save(edited)
        self.refused(self.remove(), 409, "edited")
        self.assertEqual(self.text(), edited)
        self.app = self.start()                                      # after a restart it is that person's
        self.assertIsNone(self.rows()["recipe-box"]["watch"])

    def test_already_gone_from_the_file(self):
        self.add()
        self.save(SETTINGS)
        self.assertEqual(self.remove()[0], 200)
        self.assertIn("auto.recipe-box", self.rows())

    def test_a_disk_that_fails(self):
        self.add()
        text = self.text()
        with mock.patch.object(settings_file.os, "replace", side_effect=OSError(30, "Read-only file system")):
            self.refused(self.remove(), 502, "failed")
        self.assertEqual((self.text(), self.rows()["recipe-box"]["watch"]), (text, "remove"))

    def test_after_a_deploy_that_brought_it_home(self):
        """deploy.sh merges the block into the computer's own file, with other changes: Undo still works."""
        self.add()
        mine = SETTINGS.replace("# films", "# films and shows")
        done = settings_file.merge(mine, self.text(), SETTINGS)
        self.save(done.text)
        self.app = self.start()
        self.assertEqual(self.rows()["recipe-box"]["watch"], "remove")
        self.assertEqual(self.remove()[0], 200)
        self.assertEqual(self.text(), mine)


class PartsTests(unittest.TestCase):
    def test_the_path_as_the_page_may_say_it(self):
        with mock.patch.dict(os.environ, {"HOME": "/home/asha"}):
            for path, shown in (("/home/asha/nadi/nadi.toml", "~/nadi/nadi.toml"), ("/etc/nadi.toml", "/etc/nadi.toml"),
                                ("/home/ashali/nadi.toml", "/home/ashali/nadi.toml"), (None, None)):
                self.assertEqual(watching.shown_path(path), shown)

    def test_a_key_is_one_the_settings_take(self):
        for unit, taken, key in (("a.service", (), "a"), ("a.service", ("a", "a-2"), "a-3"),
                                 ("auto.x.service", (), "found-auto.x"), ("my\\x2dapp.service", (), "my-x2dapp")):
            self.assertEqual(watching.key_in_settings(unit, taken), key)
        long = watching.key_in_settings("x" * 100 + ".service", ("x" * 59,))
        self.assertLessEqual(len(long), 64)
        self.assertTrue(config._KEY_RE.match(long))

    def test_no_buttons_on_a_name_systemctl_would_not_get_as_it_is(self):
        item = {"unit": "my\\x2dapp.service", "label": "My app", "what": ""}
        self.assertFalse(demos.unit_ok(item["unit"]))
        self.assertEqual(watching.entry_for(item, ["start"], ()),
                         {"key": "my-x2dapp", "label": "My app", "scope": "user", "unit": "my\\x2dapp.service"})

    def test_the_settings(self):
        check = lambda table: config.check_watch({"actions": dict({"allow": ["you@example.com"]}, watch=table)})   # noqa: E731
        self.assertEqual(check({})["actions"]["watch"], {"buttons": []})
        self.assertEqual(check({"buttons": ["start", "stop"]})["actions"]["watch"], {"buttons": ["start", "stop"]})
        for bad in (True, {"buttons": "start"}, {"buttons": ["stop"]}, {"buttons": ["start", "start"]}, {"buttons": ["kill"]},
                    {"button": ["start"]}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, r"actions\.watch"):
                check(bad)


if __name__ == "__main__":
    unittest.main()
