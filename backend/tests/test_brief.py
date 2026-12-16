"""The brief: what a voice assistant reads out when asked how the server is."""

import collections
import copy
import http.client
import json
import re
import unittest

from nadi import app as app_module
from nadi import brief, config, rules, server
from nadi.store import Store
from nadi.util import Root

from helpers import copy_root, make_watch, write
from test_rules import GB, NOW, healthy
from test_server import free_port

Stat = collections.namedtuple("Stat", "f_blocks f_bfree f_bavail f_frsize")

# Signs a voice reads out wrong, or skips: a degree sign, a percent sign, brackets, dashes, and the like.
STUMBLES = re.compile(r"[°%()\[\]{}<>\u2014\u2013&/|*_#~=+]")


def snapshot(verdict, name="homelab"):
    return {"ts": NOW, "host": {"name": name}, "verdict": verdict}


def issue(key, level, title):
    return {"key": key, "level": level, "title": title, "detail": "A detail (with signs: 92 °C, 91%)",
            "since": NOW - 60, "next": None, "self_heals": None}


class TextTests(unittest.TestCase):
    def test_all_well(self):
        verdict = {"level": "ok", "headline": "At peace", "issues": [],
                   "summary": "Cool at 52 °C, a third of memory in use, plugged in and fully charged."}
        self.assertEqual(brief.text(snapshot(verdict)),
                         "Homelab is at peace. Cool at 52 degrees, a third of memory in use, "
                         "plugged in and fully charged.")

    def test_the_headline_is_said_as_a_state(self):
        for level, said in (("ok", "Homelab is at peace."), ("watch", "Homelab is a little restless."),
                            ("warn", "Homelab needs a look."), ("crit", "Homelab is in distress.")):
            verdict = {"level": level, "headline": rules.HEADLINES[level], "summary": "All is well.", "issues": []}
            self.assertEqual(brief.text(snapshot(verdict)), said + " All is well.")
        self.assertEqual(sorted(brief._STATE), sorted(rules.HEADLINES))        # a state for every headline there is

    def test_one_issue(self):
        verdict = {"level": "warn", "headline": "Needs a look", "summary": "Photo library is not running.",
                   "issues": [issue("service.photo-library", "warn", "Photo library is not running")]}
        self.assertEqual(brief.text(snapshot(verdict)), "Homelab needs a look. Photo library is not running.")

    def test_the_worst_issue_and_how_many_more(self):
        issues = [issue("door.ssh", "crit", "SSH is closed"), issue("temp.cpu", "warn", "CPU is running hot")]
        verdict = {"level": "crit", "headline": "In distress", "issues": issues,
                   "summary": "SSH, a way into the server, is closed. One more thing needs a look."}
        self.assertEqual(brief.text(snapshot(verdict)),
                         "Homelab is in distress. SSH, a way into the server, is closed, "
                         "and one more thing needs a look.")
        issues.append(issue("job.backup", "watch", "Nightly backup failed"))
        verdict["summary"] = "SSH, a way into the server, is closed. 2 more things need a look."
        self.assertEqual(brief.text(snapshot(verdict)),
                         "Homelab is in distress. SSH, a way into the server, is closed, "
                         "and 2 more things need a look.")
        # A summary that does not count them itself: the brief still does.
        verdict["summary"] = "SSH, a way into the server, is closed."
        self.assertTrue(brief.text(snapshot(verdict)).endswith("is closed, and 2 more things need a look."))
        # And with no summary at all, the worst issue's title stands in.
        verdict["summary"] = None
        self.assertEqual(brief.text(snapshot(verdict)),
                         "Homelab is in distress. SSH is closed, and 2 more things need a look.")

    def test_nothing_a_voice_stumbles_over(self):
        self.assertEqual(brief.spoken("The CPU is at 97 °C, close to its limit."),
                         "The CPU is at 97 degrees, close to its limit.")
        self.assertEqual(brief.spoken("now at 1 °C"), "now at 1 degree")
        self.assertEqual(brief.spoken("92°C and 33.5 °C"), "92 degrees and 33.5 degrees")
        self.assertEqual(brief.spoken("Memory is spilling onto the disk, 91% of that space is used."),
                         "Memory is spilling onto the disk, 91 percent of that space is used.")
        self.assertEqual(brief.spoken("Warm at 68 °C, plugged in and charging (82%)."),
                         "Warm at 68 degrees, plugged in and charging, 82 percent.")
        self.assertEqual(brief.spoken("A background task (backup.service) stopped with an error."),
                         "A background task, backup.service, stopped with an error.")
        self.assertEqual(brief.spoken("The main disk has only 1.5 GB left."),
                         "The main disk has only 1.5 gigabytes left.")
        self.assertEqual(brief.spoken("Only 1 GB of 16 GB, 512 MB of memory is free."),
                         "Only 1 gigabyte of 16 gigabytes, 512 megabytes of memory is free.")
        self.assertEqual(brief.spoken("Fine \u2014 really & truly"), "Fine, really and truly")
        self.assertEqual(brief.spoken("Only 1.0 GB of memory is free, 3.0 GB left."),
                         "Only 1 gigabyte of memory is free, 3 gigabytes left.")
        self.assertEqual(brief.spoken("All is well."), "All is well.")

    def test_with_the_real_rules_no_sign_gets_through(self):
        """Every sentence the rules can say today, through the brief: plain words only."""
        hot = healthy()
        hot["temps"]["cpu_c"] = 99.0
        tight = healthy()
        tight["mem"].update(available=1 * GB, swap_pct=91.0)
        full = healthy()
        full["disks"][0].update(pct=96.0, free=3 * GB)
        charging = healthy()
        charging["battery"].update(status="Charging", pct=82)
        unplugged = healthy()
        unplugged["battery"].update(on_ac=False, status="Discharging", pct=12, time_left_s=1500)
        failed = healthy()
        failed["failed_units"] = ["backup.service"]
        failed["services"][0].update(state="failed", ok=False)
        failed["doors"][0]["ok"] = False
        for snap in (healthy(), hot, tight, full, charging, unplugged, failed, {}):
            state = {}
            for step in range(0, 200, 2):                      # long enough for the rules that must hold a while
                verdict, _issues = rules.evaluate(copy.deepcopy(snap), state, NOW + step, {"backup": 36})
            said = brief.text({"ts": NOW, "host": {"name": "homelab"}, "verdict": verdict})
            self.assertIsNone(STUMBLES.search(said), said)
            self.assertTrue(said.startswith("Homelab "), said)
            self.assertTrue(said.endswith("."), said)
            self.assertNotIn("  ", said)
            self.assertNotIn(" ,", said)
            self.assertLessEqual(said.count(". ") + 1, 2, said)      # one or two sentences

    def test_the_name(self):
        verdict = {"level": "ok", "headline": "At peace", "summary": "All is well.", "issues": []}
        self.assertEqual(brief.text(snapshot(verdict, "Family Server")), "Family Server is at peace. All is well.")
        self.assertEqual(brief.text(snapshot(verdict, None)), "The server is at peace. All is well.")
        self.assertEqual(brief.text({"verdict": verdict}), "The server is at peace. All is well.")

    def test_before_there_is_anything_to_say(self):
        self.assertEqual(brief.text({}), "The server has no reading yet.")
        self.assertEqual(brief.text(None), "The server has no reading yet.")
        self.assertEqual(brief.text({"host": {"name": "homelab"}, "verdict": {"level": "odd"}}),
                         "Homelab has no reading yet.")
        # What Nadi holds before its first reading (see App.__init__).
        first = {"level": "ok", "headline": "At peace", "summary": "Just getting started.", "issues": []}
        self.assertEqual(brief.text(snapshot(first)), "Homelab is at peace. Just getting started.")


class JsonTests(unittest.TestCase):
    def test_the_shape(self):
        issues = [issue("door.ssh", "crit", "SSH is closed"), issue("temp.cpu", "warn", "CPU is running hot")]
        verdict = {"level": "crit", "headline": "In distress", "issues": issues,
                   "summary": "SSH, a way into the server, is closed. One more thing needs a look."}
        self.assertEqual(brief.as_json(snapshot(verdict)), {
            "level": "crit", "headline": "In distress",
            "text": "Homelab is in distress. SSH, a way into the server, is closed, and one more thing needs a look.",
            "issues": [{"key": "door.ssh", "level": "crit", "title": "SSH is closed"},
                       {"key": "temp.cpu", "level": "warn", "title": "CPU is running hot"}],
            "ts": NOW})

    def test_all_well_and_nothing_yet(self):
        verdict = {"level": "ok", "headline": "At peace", "summary": "All is well.", "issues": []}
        self.assertEqual(brief.as_json(snapshot(verdict)), {
            "level": "ok", "headline": "At peace", "text": "Homelab is at peace. All is well.", "issues": [], "ts": NOW})
        self.assertEqual(brief.as_json({}), {"level": None, "headline": None, "text": "The server has no reading yet.",
                                             "issues": [], "ts": None})
        self.assertEqual(brief.as_json(None)["issues"], [])


class ThroughTheAppTests(unittest.TestCase):
    """The real App, read from the fixture tree, and the real server in front of it."""

    def setUp(self):
        root = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        self.port = free_port()
        self.settings = config.Settings(["127.0.0.1"], self.port, "/nonexistent", "/nonexistent", root, {"127.0.0.1"})
        self.app = app_module.App(self.settings, make_watch(), store, Root(root))
        self.app.disk.statvfs = lambda mount: Stat(f_blocks=1000, f_bfree=800, f_bavail=700, f_frsize=4096)
        self.app.tick(True)
        self.root = root

    def test_from_a_real_snapshot(self):
        self.assertEqual(brief.text(self.app.snapshot()),
                         "Homelab is at peace. Cool at 58 degrees, a quarter of memory in use, "
                         "plugged in and fully charged.")
        write(self.root, "/sys/class/power_supply/ADP1/online", "0\n")
        write(self.root, "/sys/class/power_supply/ucsi-source-psy-USBC000:001/online", "0\n")
        write(self.root, "/sys/class/power_supply/BAT0/status", "Discharging\n")
        self.app.tick(True)
        said = brief.as_json(self.app.snapshot())
        self.assertEqual(said["level"], "warn")
        self.assertTrue(said["text"].startswith("Homelab needs a look. The server is running on battery, at "),
                        said["text"])
        self.assertIsNone(STUMBLES.search(said["text"]), said["text"])
        self.assertEqual(said["issues"], [{"key": "power.battery", "level": "warn", "title": "Running on battery"}])

    def test_at_its_address(self):
        listener = server.Listener(self.app, self.settings)
        listener.start()
        self.addCleanup(listener.stop)
        self.addCleanup(self.app.hub.close)
        self.assertTrue(server.wait_for_port("127.0.0.1", self.port))

        def get(path):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
            self.addCleanup(conn.close)
            conn.request("GET", path, headers={"Host": "127.0.0.1"})
            resp = conn.getresponse()
            return resp, resp.read().decode("utf-8")

        resp, body = get("/api/brief")
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.getheader("Content-Type").startswith("text/plain"))
        self.assertEqual(body, "Homelab is at peace. Cool at 58 degrees, a quarter of memory in use, "
                               "plugged in and fully charged.\n")
        resp, body = get("/api/brief?format=json")
        self.assertEqual(resp.status, 200)
        said = json.loads(body)
        self.assertEqual(sorted(said), ["headline", "issues", "level", "text", "ts"])
        self.assertEqual((said["level"], said["headline"], said["issues"]), ("ok", "At peace", []))
        self.assertEqual(said["text"] + "\n", get("/api/brief")[1])
        self.assertEqual(said["ts"], self.app.snapshot()["ts"])


if __name__ == "__main__":
    unittest.main()
