import copy
import unittest

from nadi import rules

NOW = 1797222662.0
GB = 1024 ** 3


def healthy():
    """A snapshot of a machine with nothing wrong."""
    return {
        "host": {"uptime_s": 329383},
        "cpu": {"pct": 6.2, "load": [0.88, 0.36, 0.24], "threads": 12},
        "mem": {"total": 16 * GB, "available": 11 * GB, "used": 5 * GB, "pct": 31.3,
                "swap_total": 4 * GB, "swap_used": 0, "swap_pct": 0.2},
        "disks": [{"mount": "/", "label": "Main disk", "total": 500 * GB, "used": 58 * GB,
                   "free": 420 * GB, "pct": 12.1}],
        "nvme": {"temp_c": 33.9},
        "battery": {"present": True, "pct": 100, "status": "Full", "on_ac": True, "health_pct": 93.5,
                    "time_left_s": None},
        "temps": {"cpu_c": 58.0, "sensors": [{"key": "ssd", "c": 33.9}]},
        "net": {"ping": {"gateway_ms": 2.7, "internet_ms": 14.2, "internet_ok": True}},
        "services": [{"key": "media-server", "label": "Media server", "state": "active", "ok": True},
                     {"key": "notes-sync", "label": "Notes sync", "state": "healthy", "ok": True}],
        "doors": [{"key": "ssh", "label": "SSH", "ok": True, "detail": "Listening on port 22"}],
        "jobs": [{"key": "backup", "label": "Nightly backup", "last_ts": NOW - 20 * 3600, "last_ok": True}],
        "updates": {"pending": 0, "security": 0, "reboot_required": False},
        "failed_units": [],
    }


def run(snap, state=None, now=NOW, max_age_h=None):
    return rules.evaluate(snap, {} if state is None else state, now, max_age_h)[0]


def keys(verdict):
    return [(i["key"], i["level"]) for i in verdict["issues"]]


class OkTests(unittest.TestCase):
    def test_all_well(self):
        verdict = run(healthy())
        self.assertEqual(verdict["level"], "ok")
        self.assertEqual(verdict["headline"], "At peace")
        self.assertEqual(verdict["issues"], [])
        self.assertEqual(verdict["summary"],
                         "Cool at 58 °C, a third of memory in use, plugged in and fully charged.")

    def test_summary_variants(self):
        snap = healthy()
        snap["temps"]["cpu_c"] = 68.2
        snap["mem"]["pct"] = 52.0
        snap["battery"].update(status="Charging", pct=82)
        self.assertEqual(run(snap)["summary"], "Warm at 68 °C, half of memory in use, plugged in and charging (82%).")

    def test_empty_snapshot_does_not_crash(self):
        verdict = run({})
        self.assertEqual(verdict["level"], "ok")
        self.assertEqual(verdict["summary"], "All is well.")
        nulls = {"cpu": {"load": None, "threads": None}, "mem": {"total": None}, "temps": {"cpu_c": None},
                 "battery": {"present": True, "pct": None, "on_ac": None}, "disks": [],
                 "services": [{"key": "x", "label": "X", "state": None, "ok": None}],
                 "doors": [{"key": "ssh", "label": "SSH", "ok": None, "detail": None}],
                 "jobs": [{"key": "j", "label": "J", "last_ts": None, "last_ok": None}],
                 "net": {"ping": {"internet_ok": None}}, "updates": {"reboot_required": None}}
        self.assertEqual(run(nulls)["issues"], [])

    def test_no_em_dashes_anywhere(self):
        snap = healthy()
        snap["temps"]["cpu_c"] = 98
        self.addCleanup(setattr, rules, "CPU_CRIT_HOLD_S", rules.CPU_CRIT_HOLD_S)
        rules.CPU_CRIT_HOLD_S = 0
        snap["nvme"]["temp_c"] = 84
        snap["mem"].update(available=0.5 * GB, swap_pct=85.0)
        snap["disks"][0]["pct"] = 96.0
        snap["cpu"]["load"] = [30.0, 30.0, 30.0]
        snap["battery"].update(on_ac=False, pct=12, health_pct=60.0, status="Discharging", time_left_s=900)
        snap["services"][0].update(state="failed", ok=False)
        snap["services"][1].update(state="down", ok=False)
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
        snap["jobs"][0].update(last_ok=False, last_ts=NOW - 50 * 3600)
        snap["updates"]["reboot_required"] = True
        snap["failed_units"] = ["foo.service"]
        state = {}
        rules.evaluate(snap, state, NOW - 300, {"backup": 36})
        snap["net"]["ping"]["internet_ok"] = False
        rules.evaluate(snap, state, NOW - 200, {"backup": 36})
        verdict, issues = rules.evaluate(snap, state, NOW, {"backup": 36})
        self.assertGreaterEqual(len(issues), 14)
        text = repr(verdict) + repr(issues)
        self.assertNotIn("—", text)
        self.assertNotIn("–", text)
        for issue in verdict["issues"]:
            self.assertEqual(sorted(issue), ["detail", "key", "level", "since", "title"])


class ThresholdTests(unittest.TestCase):
    def test_cpu_temperature_must_hold_two_minutes(self):
        snap = healthy()
        state = {}
        snap["temps"]["cpu_c"] = 92.0
        self.assertEqual(keys(run(snap, state, NOW)), [])                  # just started
        self.assertEqual(keys(run(snap, state, NOW + 118)), [])
        verdict = run(snap, state, NOW + 122)
        self.assertEqual(keys(verdict), [("temp.cpu", "warn")])
        self.assertEqual(verdict["issues"][0]["title"], "CPU is running hot")
        self.assertEqual(verdict["issues"][0]["detail"], "92 °C for the last 2 minutes")
        self.assertEqual(verdict["issues"][0]["since"], NOW)
        self.assertEqual(verdict["level"], "warn")
        self.assertEqual(verdict["headline"], "Needs a look")
        # A dip below 90 breaks the warn streak, but it has still been over 80 the whole time.
        snap["temps"]["cpu_c"] = 85.0
        self.assertEqual(keys(run(snap, state, NOW + 124)), [("temp.cpu", "watch")])
        snap["temps"]["cpu_c"] = 92.0
        self.assertEqual(keys(run(snap, state, NOW + 126)), [("temp.cpu", "watch")])
        # Cooling off clears everything.
        snap["temps"]["cpu_c"] = 60.0
        self.assertEqual(keys(run(snap, state, NOW + 128)), [])
        snap["temps"]["cpu_c"] = 85.0
        self.assertEqual(keys(run(snap, state, NOW + 130)), [])

    def test_cpu_crit_needs_ten_seconds_not_one_spike(self):
        snap = healthy()
        state = {}
        snap["temps"]["cpu_c"] = 98.0
        self.assertEqual(keys(run(snap, state, NOW)), [])              # one hot sample: a burst
        snap["temps"]["cpu_c"] = 55.0
        self.assertEqual(keys(run(snap, state, NOW + 2)), [])
        snap["temps"]["cpu_c"] = 97.0
        for step in (4, 6, 8, 10, 12):
            self.assertEqual(keys(run(snap, state, NOW + step)), [], step)
        verdict = run(snap, state, NOW + 14)                           # 10 s in a row
        self.assertEqual(keys(verdict), [("temp.cpu", "crit")])
        self.assertEqual(verdict["headline"], "In distress")
        self.assertEqual(verdict["issues"][0]["since"], NOW + 4)
        snap["temps"]["cpu_c"] = 96.9
        self.assertEqual(keys(run(snap, state, NOW + 16)), [])

    def test_cpu_crit_at_once_when_the_hold_is_zero(self):
        old = rules.CPU_CRIT_HOLD_S
        rules.CPU_CRIT_HOLD_S = 0
        self.addCleanup(setattr, rules, "CPU_CRIT_HOLD_S", old)
        snap = healthy()
        snap["temps"]["cpu_c"] = 97.0
        self.assertEqual(keys(run(snap)), [("temp.cpu", "crit")])

    def test_ssd(self):
        snap = healthy()
        for temp, level in ((69.9, None), (70.0, "watch"), (78.0, "warn"), (83.0, "crit")):
            snap["nvme"]["temp_c"] = temp
            self.assertEqual(keys(run(snap)), [("temp.ssd", level)] if level else [], temp)

    def test_memory_available(self):
        snap = healthy()
        for avail_pct, level in ((15.1, None), (14.9, "watch"), (8.1, "watch"), (7.9, "warn"), (3.9, "crit")):
            snap["mem"]["available"] = 16 * GB * avail_pct / 100.0
            self.assertEqual(keys(run(snap)), [("mem.low", level)] if level else [], avail_pct)

    def test_swap(self):
        snap = healthy()
        for used, level in ((49.9, None), (50.0, "watch"), (80.0, "warn"), (100.0, "warn")):
            snap["mem"]["swap_pct"] = used
            self.assertEqual(keys(run(snap)), [("mem.swap", level)] if level else [], used)

    def test_main_disk(self):
        snap = healthy()
        for used, level in ((79.9, None), (80.0, "watch"), (90.0, "warn"), (95.0, "crit")):
            snap["disks"][0]["pct"] = used
            self.assertEqual(keys(run(snap)), [("disk.main", level)] if level else [], used)

    def test_load_uses_the_five_minute_figure(self):
        snap = healthy()
        snap["cpu"]["load"] = [40.0, 12.0, 40.0]
        self.assertEqual(keys(run(snap)), [])                   # equal to threads is not over
        snap["cpu"]["load"] = [0.1, 12.1, 0.1]
        self.assertEqual(keys(run(snap)), [("cpu.load", "watch")])
        snap["cpu"]["load"] = [0.1, 24.1, 0.1]
        self.assertEqual(keys(run(snap)), [("cpu.load", "warn")])

    def test_power(self):
        snap = healthy()
        snap["battery"]["health_pct"] = 69.9
        self.assertEqual(keys(run(snap)), [("power.health", "watch")])
        snap["battery"].update(health_pct=93.5, on_ac=False, pct=86, status="Discharging", time_left_s=7200)
        verdict = run(snap)
        self.assertEqual(keys(verdict), [("power.battery", "warn")])
        self.assertEqual(verdict["issues"][0]["title"], "Running on battery")
        self.assertEqual(verdict["issues"][0]["detail"], "At 86%, about 2 hours left")
        snap["battery"]["pct"] = 19
        self.assertEqual(keys(run(snap)), [("power.battery", "crit")])
        snap["battery"]["pct"] = 20
        self.assertEqual(keys(run(snap)), [("power.battery", "warn")])

    def test_service_down_is_warn(self):
        snap = healthy()
        snap["services"][0].update(state="failed", ok=False)
        verdict = run(snap)
        self.assertEqual(keys(verdict), [("service.media-server", "warn")])
        self.assertEqual(verdict["issues"][0]["title"], "Media server is not running")
        self.assertEqual(verdict["summary"], "Media server is not running.")
        snap["services"][1].update(state="down", ok=False)
        verdict = run(snap)
        self.assertEqual(len(verdict["issues"]), 2)
        self.assertTrue(verdict["summary"].endswith("One more thing needs a look."))

    def test_a_service_that_is_starting_gets_two_minutes(self):
        snap = healthy()
        state = {}
        snap["services"][0].update(state="activating", ok=False)
        self.assertEqual(keys(run(snap, state, NOW)), [])
        self.assertEqual(keys(run(snap, state, NOW + 121)), [("service.media-server", "warn")])

    def test_closed_door_is_crit(self):
        snap = healthy()
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
        verdict = run(snap)
        self.assertEqual(keys(verdict), [("door.ssh", "crit")])
        self.assertEqual(verdict["issues"][0]["title"], "SSH is closed")
        self.assertEqual(verdict["issues"][0]["detail"], "Nothing is listening on port 22")

    def test_internet_must_be_gone_two_minutes(self):
        snap = healthy()
        state = {}
        snap["net"]["ping"]["internet_ok"] = False
        self.assertEqual(keys(run(snap, state, NOW)), [])
        self.assertEqual(keys(run(snap, state, NOW + 119)), [])
        self.assertEqual(keys(run(snap, state, NOW + 120)), [("net.internet", "warn")])
        snap["net"]["ping"]["internet_ok"] = True
        self.assertEqual(keys(run(snap, state, NOW + 122)), [])

    def test_failed_job_and_failed_unit_are_watch(self):
        snap = healthy()
        snap["jobs"][0]["last_ok"] = False
        snap["failed_units"] = ["foo.service"]
        verdict = run(snap)
        self.assertEqual(sorted(keys(verdict)), [("job.backup", "watch"), ("unit.foo.service", "watch")])
        self.assertEqual(verdict["headline"], "A little restless")

    def test_backup_older_than_36_hours(self):
        snap = healthy()
        limits = {"backup": 36}
        snap["jobs"][0]["last_ts"] = NOW - 35.9 * 3600
        self.assertEqual(keys(run(snap, max_age_h=limits)), [])
        snap["jobs"][0]["last_ts"] = NOW - 36.1 * 3600
        verdict = run(snap, max_age_h=limits)
        self.assertEqual(keys(verdict), [("job.backup.stale", "watch")])
        self.assertEqual(verdict["issues"][0]["title"], "Nightly backup is overdue")
        self.assertEqual(keys(run(snap)), [])                   # only jobs that have the rule

    def test_restart_needed(self):
        snap = healthy()
        snap["updates"]["reboot_required"] = True
        verdict = run(snap)
        self.assertEqual(keys(verdict), [("update.reboot", "watch")])
        self.assertEqual(verdict["issues"][0]["title"], "A restart is needed to finish updates")


class OrderingTests(unittest.TestCase):
    def test_worst_first_and_level_is_the_highest(self):
        snap = healthy()
        snap["updates"]["reboot_required"] = True                    # watch
        snap["services"][0].update(state="inactive", ok=False)        # warn
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")   # crit
        verdict = run(snap)
        self.assertEqual([i["level"] for i in verdict["issues"]], ["crit", "warn", "watch"])
        self.assertEqual(verdict["level"], "crit")
        self.assertTrue(verdict["summary"].startswith("SSH, a way into the server, is closed."))
        self.assertTrue(verdict["summary"].endswith("2 more things need a look."))

    def test_since_is_kept_while_an_issue_lasts(self):
        snap = healthy()
        state = {}
        snap["updates"]["reboot_required"] = True
        first = run(snap, state, NOW)
        later = run(snap, state, NOW + 500)
        self.assertEqual(first["issues"][0]["since"], NOW)
        self.assertEqual(later["issues"][0]["since"], NOW)
        snap["updates"]["reboot_required"] = False
        run(snap, state, NOW + 600)
        snap["updates"]["reboot_required"] = True
        self.assertEqual(run(snap, state, NOW + 700)["issues"][0]["since"], NOW + 700)

    def test_right_after_boot_services_get_time_to_start(self):
        snap = healthy()
        snap["host"]["uptime_s"] = 40
        snap["services"][0].update(state="inactive", ok=False)
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
        self.assertEqual(keys(run(snap)), [])
        snap["host"]["uptime_s"] = 130
        self.assertEqual(len(run(snap)["issues"]), 2)

    def test_the_snapshot_is_not_changed(self):
        snap = healthy()
        snap["services"][0].update(state="failed", ok=False)
        before = copy.deepcopy(snap)
        run(snap)
        self.assertEqual(snap, before)


if __name__ == "__main__":
    unittest.main()
