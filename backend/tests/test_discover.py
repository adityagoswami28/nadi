"""Services Nadi finds by itself (discover.py, API.md "Services Nadi found by itself")."""

import json
import unittest

from nadi import app as app_module
from nadi import config, discover, slow
from nadi.store import Store
from nadi.util import Root

from helpers import copy_root, make_watch

HOME = "/home/asha"
MINE = HOME + "/.config/systemd/user/"
DAY = 86400.0
NOW = 1797222662.0


def unit(name, **props):
    """One block of `systemctl --user show` for a unit that qualifies, changed by `props`."""
    base = {"Id": name, "LoadState": "loaded", "ActiveState": "active", "UnitFileState": "enabled",
            "FragmentPath": MINE + name, "Type": "simple", "TriggeredBy": "", "WorkingDirectory": "!" + HOME,
            "Description": "A thing of " + name, "Transient": "no"}
    base.update(props)
    return "\n".join("%s=%s" % kv for kv in base.items())


def show(*blocks):
    return "\n\n".join(blocks) + "\n"


def make(test, settings=None, services=(), roots=None, store=None, own_units=()):
    watch = {"services": list(services), "actions": {"demos": {"roots": roots}} if roots else None}
    if store is None:
        store = Store(":memory:")
        test.addCleanup(store.close)
    return discover.Discover({"never": []} if settings is None else settings, watch, store, uid=1000, home=HOME,
                             own_units=own_units, resolve=lambda p: p)


def answer(test, text, code=0):
    """Make slow.run answer the look with `text`; returns the list of calls."""
    calls = []

    def run(argv, timeout):
        calls.append((argv, timeout))
        return text if text is None else (code, text, "")
    test.addCleanup(setattr, slow, "run", slow.run)
    slow.run = run
    return calls


class RulesTests(unittest.TestCase):
    def listed(self, *blocks, **kw):
        d = make(self, **kw)
        d.apply(slow.parse_show(show(*blocks)), NOW)
        return [item["unit"] for item in d.items]

    def test_a_service_of_your_own_that_runs_is_listed(self):
        self.assertEqual(self.listed(unit("recipe-box.service")), ["recipe-box.service"])

    def test_the_other_user_folder_counts_too(self):
        self.assertEqual(self.listed(unit("garden.service",
                                          FragmentPath=HOME + "/.local/share/systemd/user/garden.service")),
                         ["garden.service"])

    def test_only_files_in_your_own_folders(self):
        for path in ("/usr/lib/systemd/user/x.service",                       # from a package
                     "/etc/systemd/user/x.service",
                     "/run/user/1000/systemd/transient/x.service",              # systemd-run
                     "/run/user/1000/systemd/generator/x.service",              # generated
                     MINE + "sub/x.service",                                    # not right inside
                     HOME + "/.config/systemd/user/../../x.service",
                     "", "relative/x.service"):
            self.assertEqual(self.listed(unit("x.service", FragmentPath=path)), [], path)

    def test_generated_transient_and_masked_are_left_out(self):
        for props in ({"UnitFileState": "generated"}, {"UnitFileState": "transient"}, {"Transient": "yes"},
                      {"UnitFileState": "masked"}, {"LoadState": "not-found"}, {"LoadState": "masked"}):
            self.assertEqual(self.listed(unit("x.service", **props)), [], props)

    def test_enabled_or_running(self):
        self.assertEqual(self.listed(unit("a.service", UnitFileState="disabled", ActiveState="active"),
                                     unit("b.service", UnitFileState="disabled", ActiveState="inactive"),
                                     unit("c.service", UnitFileState="enabled", ActiveState="failed"),
                                     unit("d.service", UnitFileState="static", ActiveState="inactive")),
                         ["a.service", "c.service"])

    def test_a_listed_unit_that_fails_stays_though_not_enabled(self):
        d = make(self)
        d.apply(slow.parse_show(show(unit("hand.service", UnitFileState="disabled"))), NOW)
        self.assertEqual(d.units(), ["hand.service"])
        # started by hand, never enabled, and it crashed: it stays while it is failed
        d.apply(slow.parse_show(show(unit("hand.service", UnitFileState="disabled", ActiveState="failed"))), NOW + 300)
        self.assertEqual(d.units(), ["hand.service"])
        # stopped cleanly, it leaves as before
        d.apply(slow.parse_show(show(unit("hand.service", UnitFileState="disabled", ActiveState="inactive"))),
                NOW + 600)
        self.assertEqual(d.units(), [])
        # one that was never listed is not kept just for failing
        d.apply(slow.parse_show(show(unit("hand.service", UnitFileState="disabled", ActiveState="failed"))), NOW + 900)
        self.assertEqual(d.units(), [])

    def test_own_file_is_a_file_right_inside_the_user_folders(self):
        d = make(self)
        files = {MINE + "mine.service", HOME + "/.local/share/systemd/user/shared.service", MINE + "worker@.service"}
        d.exists = files.__contains__
        d.folders = [HOME + "/.config/systemd/user", HOME + "/.local/share/systemd/user"]
        self.assertTrue(d.own_file("mine.service"))
        self.assertTrue(d.own_file("shared.service"))
        self.assertTrue(d.own_file("worker@blue.service"))
        for name in ("other.service", "../mine.service", "-mine.service", "*.service", "", None):
            self.assertFalse(d.own_file(name), name)
        d.on = False
        self.assertFalse(d.own_file("mine.service"))

    def test_no_oneshot_no_timer_and_not_nadi(self):
        self.assertEqual(self.listed(unit("once.service", Type="oneshot"),
                                     unit("nightly.service", TriggeredBy="nightly.timer"),
                                     unit("sock.service", TriggeredBy="sock.socket"),
                                     unit("nadi.service"), own_units=["nadi.service"]),
                         ["sock.service"])

    def test_not_named_not_never_not_a_demo(self):
        named = [{"key": "recipes", "unit": "recipe-box.service", "scope": "user", "label": "Recipes"},
                 {"key": "sys", "unit": "garden.service", "scope": "system", "label": "System garden"}]
        got = self.listed(unit("recipe-box.service"), unit("garden.service"), unit("skip.service"),
                          unit("demo.service", WorkingDirectory=HOME + "/projects/demo"),
                          unit("tilde.service", WorkingDirectory="-~/projects/tilde"),
                          unit("near.service", WorkingDirectory=HOME + "/projects-old/near"),
                          services=named, settings={"never": ["skip.service"]}, roots=[HOME + "/projects"])
        # a system entry of the same name is another unit; projects-old is not inside projects
        self.assertEqual(got, ["garden.service", "near.service"])

    def test_escapes_and_template_instances_are_listed_by_their_description(self):
        d = make(self)
        d.apply(slow.parse_show(show(unit("my\\x2dapp.service", Description="My app"),
                                     unit("worker@blue.service", Description="Worker blue"),
                                     unit("worker@.service"))), NOW)
        self.assertEqual([(i["unit"], i["key"], i["label"]) for i in d.items],
                         [("my\\x2dapp.service", "auto.my-x2dapp", "My app"),
                          ("worker@blue.service", "auto.worker-blue", "Worker blue")])

    def test_odd_names_are_never_listed(self):
        self.assertEqual(self.listed(unit("-rf.service"), unit("two words.service"), unit("x.socket"),
                                     unit("tab\t.service")), [])

    def test_the_description_is_tidied(self):
        d = make(self)
        d.apply(slow.parse_show(show(unit("long.service", Description="  A very " + "long " * 30),
                                     unit("plain.service", Description=""),
                                     unit("odd.service", Description="Two\u2014parts\x07 here"))), NOW)
        labels = {i["unit"]: i["label"] for i in d.items}
        self.assertLessEqual(len(labels["long.service"]), 60)
        self.assertTrue(labels["long.service"].endswith(" long\u2026"))          # never cut inside a word
        self.assertNotIn("  ", labels["long.service"])
        self.assertEqual(labels["plain.service"], "plain.service")
        self.assertEqual(labels["odd.service"], "Two-parts here")


class WordsTests(unittest.TestCase):
    """`words`: a unit's description as a label for a lamp, and what it does."""

    def both(self, description):
        return discover.words(description, "queue.service")

    def test_a_short_one_is_the_label_as_it_is(self):
        self.assertEqual(self.both("Recipe box: soups first"), ("Recipe box: soups first", ""))
        self.assertEqual(self.both("x" * 60), ("x" * 60, ""))
        self.assertEqual(self.both(""), ("queue.service", ""))

    def test_a_long_one_falls_into_its_name_and_what_it_does(self):
        rest = "big prints wait their turn here so that the small ones stay quick"
        for text in ("Print queue: " + rest, "Print queue - " + rest, "Print queue \u2014 " + rest, "Print queue; " + rest,
                     "Print queue. " + rest, "Print queue (" + rest + ")"):
            self.assertEqual(self.both(text), ("Print queue", "B" + rest[1:]), text)
        rest = "iOS and Android prints wait their turn here, so that small ones stay quick"
        self.assertEqual(self.both("Print queue: " + rest)[1], rest)

    def test_one_without_such_a_place_is_cut_between_words(self):
        text = "Keeps the big prints waiting so that the small ones stay quick, all day long"
        label, what = self.both(text)
        self.assertEqual((label, what), ("Keeps the big prints waiting so that the small ones stay\u2026", text))
        self.assertLessEqual(len(label), 60)

    def test_what_has_an_end_too(self):
        label, what = self.both("Print queue: " + "slow and steady " * 40)
        self.assertEqual(label, "Print queue")
        self.assertLessEqual(len(what), 160)
        self.assertRegex(what, r"(Slow|slow|and|steady)\u2026$")

    def test_one_endless_word_is_cut_where_it_must_be(self):
        label, what = self.both("x" * 400)
        self.assertEqual((len(label), len(what), label[-1]), (60, 160, "\u2026"))

    def test_a_colon_inside_a_word_or_an_address_is_no_end(self):
        label, _what = self.both("Serves http://127.0.0.1:8080/index for all the small screens in the house")
        self.assertTrue(label.startswith("Serves http://127.0.0.1:8080/index for"))


class KeyTests(unittest.TestCase):
    def test_the_key_rules(self):
        self.assertEqual(discover.key_for("recipe-box.service"), "auto.recipe-box")
        self.assertEqual(discover.key_for("a:b@c.service"), "auto.a-b-c")
        long = "x" * 100 + ".service"
        self.assertEqual(discover.key_for(long), "auto." + "x" * 59)
        for key in (discover.key_for(long), discover.key_for("my\\x2dapp.service")):
            self.assertTrue(config._KEY_RE.match(key))
            self.assertTrue(key.startswith(config.FOUND_PREFIX))

    def test_a_clash_gives_the_second_unit_a_hash(self):
        keys = discover.assign_keys(["my\\x2dapp.service", "my-x2dapp.service"])
        self.assertEqual(keys["my-x2dapp.service"], "auto.my-x2dapp")                 # first by name
        self.assertRegex(keys["my\\x2dapp.service"], r"^auto\.my-x2dapp-[0-9a-f]{6}$")

    def test_a_clash_of_long_names_stays_inside_64(self):
        a, b = "y" * 80 + "-a.service", "y" * 80 + "-b.service"
        keys = discover.assign_keys([b, a])
        self.assertEqual(keys[a], "auto." + "y" * 59)
        self.assertEqual(len(keys[b]), 64)
        self.assertNotEqual(keys[a], keys[b])


class ListTests(unittest.TestCase):
    def test_at_most_24_by_label_and_the_rest_counted(self):
        d = make(self)
        d.apply(slow.parse_show(show(*[unit("u%02d.service" % n, Description="App %02d" % (40 - n))
                                       for n in range(30)])), NOW)
        self.assertEqual(len(d.items), 24)
        self.assertEqual(d.more, 6)
        self.assertEqual(d.items[0]["label"], "App 11")
        self.assertEqual(d.view(), {"on": True, "ts": NOW, "more": 6})

    def test_off_without_the_settings(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        d = discover.Discover(None, {"services": []}, store, uid=1000, home=HOME, own_units=())
        calls = answer(self, show(unit("a.service")))
        self.assertFalse(d.look(NOW))
        self.assertEqual(calls, [])
        self.assertEqual((d.items, d.view()), ([], {"on": False, "ts": None, "more": 0}))


class FirstSeenTests(unittest.TestCase):
    def test_the_first_look_marks_everything_as_seen(self):
        d = make(self)
        d.apply(slow.parse_show(show(unit("a.service"), unit("b.service"))), NOW)
        self.assertEqual([(i["first_seen"], i["new"]) for i in d.items], [(NOW, False), (NOW, False)])
        later = NOW + 300
        d.apply(slow.parse_show(show(unit("a.service"), unit("b.service"), unit("c.service"))), later)
        self.assertEqual([(i["unit"], i["first_seen"], i["new"]) for i in d.items],
                         [("a.service", NOW, False), ("b.service", NOW, False), ("c.service", later, True)])
        d.apply(slow.parse_show(show(unit("c.service"))), later + 7 * DAY + 1)
        self.assertEqual([(i["unit"], i["new"]) for i in d.items], [("c.service", False)])

    def test_first_seen_outlives_a_restart_and_a_lost_history_starts_again(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        d = make(self, store=store)
        d.apply(slow.parse_show(show(unit("a.service"))), NOW)
        d.apply(slow.parse_show(show(unit("a.service"), unit("b.service"))), NOW + 60)
        again = make(self, store=store)                                   # Nadi restarted
        again.apply(slow.parse_show(show(unit("a.service"), unit("b.service"), unit("c.service"))), NOW + 600)
        self.assertEqual([(i["unit"], i["first_seen"], i["new"]) for i in again.items],
                         [("a.service", NOW, False), ("b.service", NOW + 60, True), ("c.service", NOW + 600, True)])
        lost = make(self)                                                 # a new, empty history file
        lost.apply(slow.parse_show(show(unit("a.service"), unit("b.service"), unit("c.service"))), NOW + 900)
        self.assertEqual([i["new"] for i in lost.items], [False, False, False])

    def test_a_damaged_record_counts_as_no_record(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        store.set(discover.STATE_KEY, {"v": 1, "seen": ["not", "a", "table"]})
        d = make(self, store=store)
        d.apply(slow.parse_show(show(unit("a.service"))), NOW)
        self.assertFalse(d.items[0]["new"])
        store.set(discover.STATE_KEY, {"v": 1, "seen": {"a.service": {"first": "soon", "last": 1, "old": 0}}})
        e = make(self, store=store)
        e.apply(slow.parse_show(show(unit("a.service"))), NOW)
        self.assertEqual((e.items[0]["first_seen"], e.items[0]["new"]), (NOW, True))   # the odd mark is dropped

    def test_a_unit_that_left_and_was_named_is_not_new_when_it_comes_back(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        named = [{"key": "a", "unit": "a.service", "scope": "user", "label": "A"}]
        d = make(self, store=store, services=named)
        d.apply(slow.parse_show(show(unit("b.service"))), NOW)
        d.apply(slow.parse_show(show(unit("a.service"), unit("b.service"))), NOW + 60)
        self.assertEqual([i["unit"] for i in d.items], ["b.service"])
        unnamed = make(self, store=store)                     # the entry was taken out of the settings
        unnamed.apply(slow.parse_show(show(unit("a.service"), unit("b.service"))), NOW + 120)
        self.assertEqual([(i["unit"], i["new"]) for i in unnamed.items], [("a.service", True), ("b.service", False)])

    def test_a_store_that_fails_costs_nothing_but_the_record(self):
        class Broken:
            def get(self, key):
                raise OSError("disk")

            def set(self, key, value):
                raise OSError("disk")
        d = discover.Discover({"never": []}, {"services": []}, Broken(), uid=1000, home=HOME, own_units=())
        d.apply(slow.parse_show(show(unit("a.service"))), NOW)
        d.apply(slow.parse_show(show(unit("a.service"), unit("b.service"))), NOW + 60)
        self.assertEqual([(i["unit"], i["new"]) for i in d.items], [("a.service", False), ("b.service", True)])


class LookTests(unittest.TestCase):
    def test_one_call_with_a_timeout_and_no_shell(self):
        d = make(self)
        calls = answer(self, show(unit("a.service")))
        self.assertTrue(d.look(NOW))
        (argv, timeout), = calls
        self.assertEqual(argv[:4], ["systemctl", "--user", "show", "--no-pager"])
        self.assertEqual(argv[-2:], ["--", "*.service"])
        self.assertLessEqual(timeout, 10)
        self.assertEqual(d.units(), ["a.service"])

    def test_a_hanging_or_failing_systemctl_keeps_the_list_for_three_looks(self):
        d = make(self)
        answer(self, show(unit("a.service")))
        d.look(NOW)
        answer(self, None)                      # what run() gives when systemctl hangs past its timeout
        self.assertFalse(d.look(NOW + 300))
        self.assertFalse(d.look(NOW + 600))
        self.assertEqual(d.units(), ["a.service"])
        self.assertEqual(d.view()["ts"], NOW)   # when it last looked and got an answer
        self.assertFalse(d.look(NOW + 900))
        self.assertEqual((d.units(), d.more), ([], 0))
        answer(self, "", code=1)                # refused, with nothing said
        self.assertFalse(d.look(NOW + 1200))
        answer(self, show(unit("a.service")))
        self.assertTrue(d.look(NOW + 1500))
        self.assertEqual(d.units(), ["a.service"])

    def test_a_deleted_or_stopped_disabled_unit_leaves_at_the_next_look(self):
        d = make(self)
        answer(self, show(unit("a.service"), unit("b.service", UnitFileState="disabled")))
        d.look(NOW)
        answer(self, show(unit("b.service", UnitFileState="disabled", ActiveState="inactive")))
        d.look(NOW + 300)
        self.assertEqual(d.units(), [])


def make_app(test, watch):
    root_path = copy_root(test)
    store = Store(":memory:")
    test.addCleanup(store.close)
    settings = config.Settings(["127.0.0.1"], 10800, "/nonexistent", "/nonexistent", root_path, set())
    app = app_module.App(settings, watch, store, Root(root_path))
    app.discover.home = HOME
    app.discover.folders = [HOME + "/.config/systemd/user", HOME + "/.local/share/systemd/user"]
    app.discover.own = frozenset(["nadi.service"])
    return app


class AppTests(unittest.TestCase):
    """The found services in the snapshot, through the App."""

    def setUp(self):
        self.states = {}
        for name in ("systemctl_show", "probe", "run"):
            self.addCleanup(setattr, slow, name, getattr(slow, name))
        slow.probe = lambda url, expect, timeout=3: True
        slow.systemctl_show = lambda units, user: {
            u: {"Id": u, "LoadState": "loaded", "ActiveState": self.states.get(u, "active"),
                "ActiveEnterTimestamp": "@1797200000", "MemoryCurrent": "88000000", "Restart": "always",
                "NRestarts": "0"} for u in units}
        self.look = show(unit("recipe-box.service", Description="Recipe box"),
                         unit("media-server.service", Description="Named in the settings"),
                         unit("nadi.service"), unit("garden.service", Description="Garden notes"))
        slow.run = lambda argv, timeout: (0, self.look, "") if argv[:3] == ["systemctl", "--user", "show"] else None

    def watch(self, **tables):
        raw = {"services": [{"key": "media-server", "unit": "media-server.service", "scope": "user",
                             "label": "Media server"}]}
        raw.update(tables)
        return config.check_watch(raw)

    def test_found_services_come_after_the_named_ones(self):
        app = make_app(self, self.watch(discover={}))
        app.tick(True)
        app._task_discover()
        app._task_services()
        snap = json.loads(app.snapshot_json())
        self.assertEqual([(s["key"], s["label"], s["found"]) for s in snap["services"]],
                         [("media-server", "Media server", False), ("auto.garden", "Garden notes", True),
                          ("auto.recipe-box", "Recipe box", True)])
        found = snap["services"][1]
        self.assertEqual({k: found[k] for k in ("what", "scope", "unit", "state", "ok", "mem", "can", "stopped_by",
                                                "first_seen", "new", "open", "auto_restart", "restarts")},
                         {"what": "", "scope": "user", "unit": "garden.service", "state": "active", "ok": True,
                          "mem": 88000000, "can": [], "stopped_by": None, "first_seen": found["first_seen"],
                          "new": False, "open": None, "auto_restart": True, "restarts": 0})
        self.assertEqual(snap["discover"]["on"], True)
        self.assertEqual(snap["discover"]["more"], 0)
        self.assertIsNotNone(snap["discover"]["ts"])
        self.assertEqual(snap["services"][0]["first_seen"], None)
        self.assertEqual(snap["services"][0]["unit"], "media-server.service")
        # a program that runs in a found service is named by it
        self.assertEqual(app.procs.watched[("user", "garden.service")], "auto.garden")

    def test_a_found_service_that_fails_raises_nothing(self):
        app = make_app(self, self.watch(discover={}))
        app.slow_ready.set()
        app.tick(True)
        app._task_discover()
        self.states["garden.service"] = "failed"
        app._task_services()
        app._put("failed_units", ["garden.service"])
        for _ in range(3):
            app.tick(True)
        snap = app.snapshot()
        garden = next(s for s in snap["services"] if s["key"] == "auto.garden")
        self.assertEqual((garden["state"], garden["ok"]), ("failed", False))
        self.assertEqual([i["key"] for i in snap["verdict"]["issues"] if i["key"].startswith(("service.", "unit."))],
                         [])
        self.assertEqual([e for e in app.events if e["kind"] in ("service", "job")], [])

    def failed(self, app, system=(), user=()):
        slow.failed_units_by_scope = lambda: {"system": list(system), "user": list(user)}
        app._task_jobs()

    def test_a_hand_started_unit_that_crashed_raises_nothing(self):
        """Started by hand, never enabled, it crashed before Nadi listed it (or it dropped out):
        its file is the user's own, so `unit.<name>` is never raised for it."""
        self.addCleanup(setattr, slow, "failed_units_by_scope", slow.failed_units_by_scope)
        app = make_app(self, self.watch(discover={}))
        app.discover.exists = {MINE + "hand.service", MINE + "media-server.service"}.__contains__
        app.slow_ready.set()
        app._task_discover()
        app._task_services()
        self.failed(app, system=["disk-check.service"], user=["hand.service", "media-server.service", "pkg.service"])
        for _ in range(3):
            app.tick(True)
        keys = [i["key"] for i in app.snapshot()["verdict"]["issues"]]
        self.assertNotIn("unit.hand.service", keys)
        self.assertNotIn("unit.hand", keys)
        # a system unit, and a user unit from a package, are judged as in 1.4
        self.assertTrue(any("disk-check" in k for k in keys), keys)
        self.assertTrue(any("pkg" in k for k in keys), keys)
        self.assertNotIn("failed_own", app.snapshot())
        self.assertEqual([e for e in app.events if "hand" in json.dumps(e)], [])

    def test_a_system_unit_of_the_same_name_is_still_judged(self):
        self.addCleanup(setattr, slow, "failed_units_by_scope", slow.failed_units_by_scope)
        app = make_app(self, self.watch(discover={}))
        app.discover.exists = {MINE + "both.service"}.__contains__
        app.slow_ready.set()
        self.failed(app, system=["both.service"], user=["both.service"])
        app.tick(True)
        self.assertTrue(any("both" in i["key"] for i in app.snapshot()["verdict"]["issues"]))

    def test_without_discover_a_failed_unit_of_your_own_is_judged_as_before(self):
        self.addCleanup(setattr, slow, "failed_units_by_scope", slow.failed_units_by_scope)
        app = make_app(self, self.watch())
        app.discover.exists = {MINE + "hand.service"}.__contains__
        app.slow_ready.set()
        self.failed(app, user=["hand.service"])
        app.tick(True)
        self.assertTrue(any("hand" in i["key"] for i in app.snapshot()["verdict"]["issues"]))

    def test_a_unit_named_later_moves_over_without_a_second_row(self):
        app = make_app(self, self.watch(discover={}))
        app._task_discover()
        app._task_services()
        self.assertIn("auto.recipe-box", [s["key"] for s in app.snapshot()["services"]])
        named = self.watch(discover={}, services=[
            {"key": "media-server", "unit": "media-server.service", "scope": "user", "label": "Media server"},
            {"key": "recipes", "unit": "recipe-box.service", "scope": "user", "label": "Recipes"}])
        again = make_app(self, named)                       # the settings changed: Nadi restarts
        again._task_discover()
        again._task_services()
        rows = [(s["key"], s["found"]) for s in again.snapshot()["services"] if s["unit"] == "recipe-box.service"]
        self.assertEqual(rows, [("recipes", False)])

    def test_systemctl_that_does_not_answer_keeps_the_found_rows(self):
        app = make_app(self, self.watch(discover={}))
        app._task_discover()
        app._task_services()
        slow.systemctl_show = lambda units, user: None
        app._task_services()
        self.assertEqual([s["state"] for s in app.snapshot()["services"] if s["found"]], ["active", "active"])

    def test_off_without_the_settings(self):
        asked = []
        slow.run = lambda argv, timeout: asked.append(argv)
        app = make_app(self, self.watch())
        app._task_discover()
        app._task_services()
        app._task_open()
        snap = app.snapshot()
        self.assertEqual(snap["discover"], {"on": False, "ts": None, "more": 0, "file": None, "buttons": []})
        self.assertEqual([s["found"] for s in snap["services"]], [False])
        self.assertEqual(asked, [])


if __name__ == "__main__":
    unittest.main()
