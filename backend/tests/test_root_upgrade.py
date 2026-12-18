"""root/nadi-upgrade.py, the program behind "Install updates". apt is stood in for: each test
says what apt-get prints and how it ends. Nothing here installs anything."""

import importlib.util
import json
import os
import shutil
import stat
import tempfile
import unittest

from helpers import REPO

PATH = os.path.join(REPO, "root", "nadi-upgrade.py")
UNIT = os.path.join(REPO, "root", "nadi-upgrade.service")


def load():
    spec = importlib.util.spec_from_file_location("nadi_upgrade", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SUMMARY = "Reading package lists...\n14 upgraded, 0 newly installed, 0 to remove and 2 not upgraded.\n"
LOCKED = "E: Could not get lock /var/lib/dpkg/lock-frontend. It is held by process 812 (unattended-upgr)\n"


class Apt:
    """Answers apt-get from a list of (exit code, text), one per call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        return self.answers.pop(0)


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        if not os.path.isfile(PATH):
            self.skipTest("root/ is not beside the backend here")
        self.mod = load()
        self.tmp = tempfile.mkdtemp(prefix="nadi-upgrade-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.now = [1797163020.0]
        self.slept = []

    def clock(self):
        return self.now[0]

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now[0] += seconds

    def go(self, apt, reboot=False):
        flag = os.path.join(self.tmp, "reboot-required")
        if reboot:
            open(flag, "w").close()
        return list(self.mod.upgrade(runner=apt, clock=self.clock, sleep=self.sleep, reboot_file=flag))

    def test_the_commands_never_remove_or_dist_upgrade(self):
        argv = self.mod.upgrade_argv(300)
        self.assertEqual(argv[:3], ["apt-get", "-q", "-y"])
        self.assertEqual(argv[-1], "upgrade")
        for needed in ("--no-remove", "Dpkg::Options::=--force-confdef", "Dpkg::Options::=--force-confold",
                       "APT::Get::Upgrade-Allow-New=false", "DPkg::Lock::Timeout=300"):
            self.assertIn(needed, argv)
        text = " ".join(argv + self.mod.update_argv(300))
        for never in ("dist-upgrade", "full-upgrade", "autoremove", "remove ", "purge", "install"):
            self.assertNotIn(never, text.replace("--no-remove", ""))
        self.assertEqual(self.mod.ENV["DEBIAN_FRONTEND"], "noninteractive")
        self.assertEqual(self.mod.update_argv(-5)[3], "DPkg::Lock::Timeout=0")

    def test_done_with_the_count_and_the_reboot_flag(self):
        apt = Apt((0, "Hit:1 http://archive.ubuntu.com\n"), (0, SUMMARY))
        first, last = self.go(apt, reboot=True)
        self.assertEqual(first, {"version": 1, "started": 1797163020.0, "ended": None, "result": "running",
                                 "packages": None, "reboot_required": True})
        self.assertEqual((last["result"], last["packages"], last["reboot_required"]), ("done", 14, True))
        self.assertEqual([c[-1] for c in apt.calls], ["update", "upgrade"])

    def test_busy_waits_five_minutes_then_gives_up(self):
        apt = Apt(*[(100, LOCKED)] * 100)
        _first, last = self.go(apt)
        self.assertEqual((last["result"], last["packages"]), ("busy", None))
        self.assertEqual(sum(self.slept), 300)
        self.assertTrue(all(c[-1] == "update" for c in apt.calls))   # it never got as far as upgrading

    def test_the_lock_frees_up_in_time(self):
        apt = Apt((100, LOCKED), (100, LOCKED), (0, ""), (0, SUMMARY))
        last = self.go(apt)[-1]
        self.assertEqual(last["result"], "done")
        self.assertLess(int(apt.calls[-1][4].split("=")[1]), 300)      # the upgrade waits only what is left

    def test_busy_during_the_upgrade(self):
        last = self.go(Apt((0, ""), (100, "E: Unable to acquire the dpkg frontend lock\n")))[-1]
        self.assertEqual(last["result"], "busy")

    def test_failed(self):
        self.assertEqual(self.go(Apt((100, "E: Failed to fetch\n")))[-1]["result"], "failed")
        self.assertEqual(self.go(Apt((0, ""), (100, "E: Sub-process /usr/bin/dpkg returned an error\n")))[-1]["result"],
                         "failed")

    def test_the_file_is_written_whole_and_readable_by_all(self):
        path = os.path.join(self.tmp, "state", "upgrade.json")
        self.mod.write_state({"version": 1, "result": "done"}, path)
        with open(path) as fh:
            self.assertEqual(json.load(fh), {"version": 1, "result": "done"})
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        self.assertEqual(os.listdir(os.path.dirname(path)), ["upgrade.json"])     # no half-written file left

    def test_the_unit_is_a_oneshot_started_only_on_demand(self):
        with open(UNIT) as fh:
            text = fh.read()
        self.assertIn("Type=oneshot", text)
        self.assertIn("ExecStart=/usr/bin/python3 -I /usr/local/lib/nadi/nadi-upgrade.py", text)
        self.assertIn("StateDirectory=nadi", text)
        self.assertNotIn("\n[Install]", text)


if __name__ == "__main__":
    unittest.main()
