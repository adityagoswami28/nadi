import copy
import re
import unittest

from nadi import rules
from nadi.util import ConfigError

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
        "shares": [{"key": "photo-drive", "label": "Photo drive", "ok": True, "detail": "Ready"}],
        "jobs": [{"key": "backup", "label": "Nightly backup", "last_ts": NOW - 20 * 3600, "last_ok": True}],
        "updates": {"pending": 0, "security": 0, "reboot_required": False},
        "failed_units": [],
    }


def run(snap, state=None, now=NOW, max_age_h=None, marks=None):
    return rules.evaluate(snap, {} if state is None else state, now, max_age_h, marks)[0]


def keys(verdict):
    return [(i["key"], i["level"]) for i in verdict["issues"]]


def said(verdict, key=None):
    """(next, self_heals) of one issue: the one with this key, or the only one there is."""
    issues = [i for i in verdict["issues"] if key is None or i["key"] == key]
    assert len(issues) == 1, verdict["issues"]
    return issues[0]["next"], issues[0]["self_heals"]


def outlook(days=None, state="ok", **more):
    """The `forecast` part of a snapshot, with the main disk on course to be full in `days`."""
    known = isinstance(days, (int, float)) and not isinstance(days, bool)
    disk = {"state": state, "days_to_full": days, "full_ts": NOW + days * 86400 if known else None,
            "per_day": None, "pct_per_day": None, "basis_days": 12.4}
    disk.update(more)
    return {"ts": NOW - 1500, "disk": disk,
            "battery": {"state": "learning", "per_year_pct": None, "months_to_limit": None, "basis_days": 2.0}}


def everything_wrong():
    """A machine where every rule has something to say -> (verdict, issues)."""
    snap = healthy()
    snap["temps"].update(cpu_c=98, cpu_crit_c=100.0)
    snap["nvme"].update(temp_c=84, warn_c=78.9)
    snap["mem"].update(available=0.5 * GB, swap_pct=85.0)
    snap["disks"][0]["pct"] = 96.0
    snap["cpu"]["load"] = [30.0, 30.0, 30.0]
    snap["battery"].update(on_ac=False, pct=12, health_pct=60.0, status="Discharging", time_left_s=900)
    snap["services"][0].update(state="failed", ok=False, auto_restart=True, restarts=5)
    snap["services"][1].update(state="down", ok=False, auto_restart=None, restarts=None)
    snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
    snap["shares"][0].update(ok=False, detail="The drive is not connected to the server")
    snap["jobs"][0].update(last_ok=False, last_ts=NOW - 50 * 3600, next_ts=NOW + 5 * 3600)
    snap["updates"]["reboot_required"] = True
    snap["failed_units"] = ["foo.service"]
    snap["forecast"] = outlook(6.4, per_day=6.1 * GB)
    snap["forecast"]["battery"] = {"state": "ok", "per_year_pct": -6.2, "months_to_limit": None, "basis_days": 61.0}
    state = {}
    rules.evaluate(snap, state, NOW - 300, {"backup": 36})
    snap["net"]["ping"]["internet_ok"] = False
    rules.evaluate(snap, state, NOW - 200, {"backup": 36})
    return rules.evaluate(snap, state, NOW, {"backup": 36})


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
        verdict, issues = everything_wrong()
        self.assertGreaterEqual(len(issues), 16)
        # The outlook's own issue only shows while the disk is not yet an issue itself.
        calm = healthy()
        calm["forecast"] = outlook(6.4, per_day=6.1 * GB)
        early, early_issues = rules.evaluate(calm, {}, NOW)
        self.assertEqual(keys(early), [("disk.forecast", "watch")])
        text = repr(verdict) + repr(issues) + repr(early) + repr(early_issues)
        self.assertNotIn("—", text)
        self.assertNotIn("–", text)
        for issue in verdict["issues"] + early["issues"]:
            self.assertEqual(sorted(issue), ["detail", "key", "level", "next", "self_heals", "since", "title"])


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

    def test_a_service_stopped_on_purpose_is_no_issue(self):
        snap, state = healthy(), {}
        calm = run(snap)
        for word in ("inactive", "failed", "deactivating"):
            snap["services"][0].update(state=word, ok=False, stopped_by="Asha")
            for later in (0, 121, 600):
                self.assertEqual(run(snap, state, NOW + later), calm, word)
                self.assertEqual(state["quiet"], {"service.media-server"})
        # only those: whatever else is wrong with it is wrong
        for word in ("missing", "maintenance", "down"):
            snap["services"][0].update(state=word)
            self.assertEqual(keys(run(snap, state)), [("service.media-server", "warn")], word)
            self.assertEqual(state["quiet"], set())
        snap["services"][0].update(state="failed", stopped_by=None)
        self.assertEqual(keys(run(snap, state)), [("service.media-server", "warn")])
        snap["services"][0].update(state="active", ok=True)
        self.assertEqual((run(snap, state), state["quiet"]), (calm, set()))

    def test_a_share_that_cannot_be_opened_is_warn(self):
        snap = healthy()
        snap["shares"][0].update(ok=False, detail="Nothing is listening on port 445")
        verdict = run(snap)
        self.assertEqual(keys(verdict), [("share.photo-drive", "warn")])
        self.assertEqual(verdict["summary"], "Photo drive, a network folder, cannot be opened.")
        snap["host"]["uptime_s"] = 60                           # just started: Samba may still be on its way
        state = {}
        self.assertEqual(keys(run(snap, state)), [])
        self.assertTrue(rules.is_blind("share.photo-drive", state["blind"]))
        snap["host"]["uptime_s"] = 5000
        snap["shares"][0].update(ok=None, detail=None)          # not known: no issue, and no end of one either
        self.assertEqual(keys(run(snap, state)), [])
        self.assertTrue(rules.is_blind("share.photo-drive", state["blind"]))
        del snap["shares"]
        self.assertEqual(keys(run(snap, state)), [])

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


class MarksTests(unittest.TestCase):
    """The marks of the settings file's `[thresholds]` move every rule that has one."""

    def test_no_marks_and_the_defaults_are_the_same(self):
        snap = healthy()
        snap["disks"][0]["pct"] = 85.0
        for marks in (None, {}, rules.check_thresholds(None), rules.DEFAULT_THRESHOLDS):
            self.assertEqual(keys(run(snap, marks=marks)), [("disk.main", "watch")])

    def test_a_mark_left_out_keeps_its_default(self):
        snap = healthy()
        snap["disks"][0]["pct"] = 85.0
        snap["nvme"]["temp_c"] = 72.0
        self.assertEqual(sorted(keys(run(snap, marks={"disk_used": [60, 70, 84]}))),
                         [("disk.main", "crit"), ("temp.ssd", "watch")])

    def test_cpu_temperature_marks(self):
        snap = healthy()
        marks = rules.check_thresholds({"cpu_temp": [60, 70, 75]})
        for temp, level in ((59.9, None), (60.0, "watch"), (70.0, "warn"), (75.0, "crit")):
            snap["temps"]["cpu_c"] = temp
            state = {}
            run(snap, state, NOW, marks=marks)
            verdict = run(snap, state, NOW + 121, marks=marks)          # the holding times stay as they are
            self.assertEqual(keys(verdict), [("temp.cpu", level)] if level else [], temp)
        snap["temps"]["cpu_c"] = 95.0                                    # a hot laptop that is told it may be
        state = {}
        marks = rules.check_thresholds({"cpu_temp": [96, 99, 105]})
        run(snap, state, NOW, marks=marks)
        self.assertEqual(keys(run(snap, state, NOW + 300, marks=marks)), [])

    def test_ssd_marks(self):
        snap = healthy()
        marks = rules.check_thresholds({"ssd_temp": [50, 60, 65]})
        for temp, level in ((49.9, None), (50.0, "watch"), (60.0, "warn"), (65.0, "crit")):
            snap["nvme"]["temp_c"] = temp
            self.assertEqual(keys(run(snap, marks=marks)), [("temp.ssd", level)] if level else [], temp)

    def test_memory_marks(self):
        snap = healthy()
        marks = rules.check_thresholds({"mem_available": [30, 20, 10]})
        for avail_pct, level in ((30.1, None), (29.9, "watch"), (19.9, "warn"), (9.9, "crit")):
            snap["mem"]["available"] = 16 * GB * avail_pct / 100.0
            self.assertEqual(keys(run(snap, marks=marks)), [("mem.low", level)] if level else [], avail_pct)

    def test_swap_marks(self):
        snap = healthy()
        marks = rules.check_thresholds({"swap_used": [10, 95]})
        for used, level in ((9.9, None), (10.0, "watch"), (94.9, "watch"), (95.0, "warn")):
            snap["mem"]["swap_pct"] = used
            self.assertEqual(keys(run(snap, marks=marks)), [("mem.swap", level)] if level else [], used)

    def test_disk_marks(self):
        snap = healthy()
        marks = rules.check_thresholds({"disk_used": [50, 60, 70]})
        for used, level in ((49.9, None), (50.0, "watch"), (60.0, "warn"), (70.0, "crit")):
            snap["disks"][0]["pct"] = used
            self.assertEqual(keys(run(snap, marks=marks)), [("disk.main", level)] if level else [], used)

    def test_battery_marks(self):
        snap = healthy()
        marks = rules.check_thresholds({"battery_health": 95, "battery_low": 50})
        self.assertEqual(keys(run(snap, marks=marks)), [("power.health", "watch")])      # 93.5 % is under 95
        marks = rules.check_thresholds({"battery_health": 50, "battery_low": 50})
        snap["battery"].update(on_ac=False, pct=49, status="Discharging")
        self.assertEqual(keys(run(snap, marks=marks)), [("power.battery", "crit")])
        snap["battery"]["pct"] = 50
        self.assertEqual(keys(run(snap, marks=marks)), [("power.battery", "warn")])

    def test_the_marks_are_not_changed(self):
        marks = rules.check_thresholds({"disk_days": 30})
        before = copy.deepcopy(marks)
        snap = healthy()
        snap["forecast"] = outlook(20)
        run(snap, marks=marks)
        self.assertEqual(marks, before)
        self.assertEqual(rules.DEFAULT_THRESHOLDS["disk_days"], 14.0)


class CheckThresholdsTests(unittest.TestCase):
    """The `[thresholds]` table as the settings file gives it, before any rule sees it."""

    def refused(self, table):
        with self.assertRaises(ConfigError, msg=table) as caught:
            rules.check_thresholds(table)
        return str(caught.exception)

    def test_no_table_gives_the_defaults(self):
        marks = rules.check_thresholds(None)
        self.assertEqual(marks, {"cpu_temp": [80, 90, 97], "ssd_temp": [70, 78, 83], "mem_available": [15, 8, 4],
                                 "swap_used": [50, 80], "disk_used": [80, 90, 95], "battery_health": 70,
                                 "battery_low": 20, "disk_days": 14})
        self.assertEqual(rules.check_thresholds({}), marks)
        marks["cpu_temp"][0] = 1                            # a caller's changes never reach the defaults
        marks["disk_days"] = 99
        self.assertEqual(rules.check_thresholds(None)["cpu_temp"], [80, 90, 97])
        self.assertEqual(rules.DEFAULT_THRESHOLDS["cpu_temp"], [80, 90, 97])

    def test_the_constants_are_the_defaults(self):
        marks = rules.check_thresholds(None)
        self.assertEqual(tuple(marks["cpu_temp"]), rules.CPU_TEMP)
        self.assertEqual(tuple(marks["ssd_temp"]), rules.SSD_TEMP)
        self.assertEqual(tuple(marks["mem_available"]), rules.MEM_AVAILABLE)
        self.assertEqual(tuple(marks["swap_used"]), rules.SWAP_USED)
        self.assertEqual(tuple(marks["disk_used"]), rules.DISK_USED)
        self.assertEqual((marks["battery_health"], marks["battery_low"], marks["disk_days"]),
                         (rules.BATTERY_HEALTH, rules.BATTERY_LOW, rules.DISK_DAYS))

    def test_only_the_keys_given_change(self):
        marks = rules.check_thresholds({"cpu_temp": [75, 85, 95], "disk_days": 30})
        self.assertEqual(marks["cpu_temp"], [75, 85, 95])
        self.assertEqual(marks["disk_days"], 30)
        self.assertEqual(marks["ssd_temp"], [70, 78, 83])
        self.assertEqual(marks["battery_low"], 20)
        everything = {"cpu_temp": [70.5, 80, 90], "ssd_temp": [60, 65, 70], "mem_available": [20, 10, 5.5],
                      "swap_used": [25, 75], "disk_used": [70, 85, 92], "battery_health": 60, "battery_low": 15,
                      "disk_days": 0}
        self.assertEqual(rules.check_thresholds(everything), everything)

    def test_the_edges_of_what_is_allowed(self):
        fine = [{"cpu_temp": [0, 1, 150]}, {"ssd_temp": [0, 149.5, 150]}, {"mem_available": [100, 50, 0]},
                {"swap_used": [0, 100]}, {"disk_used": [0, 50, 100]}, {"battery_health": 1}, {"battery_health": 100},
                {"battery_low": 1}, {"battery_low": 100}, {"disk_days": 0}, {"disk_days": 0.5}, {"disk_days": 3650}]
        for table in fine:
            key = next(iter(table))
            self.assertEqual(rules.check_thresholds(table)[key], table[key], table)

    def test_what_is_refused_and_how_it_is_said(self):
        cases = [
            ("the marks", "[thresholds] must be a table"),
            ([80, 90, 97], "[thresholds] must be a table"),
            ({"cpu_tmp": [80, 90, 97]}, "unknown key 'cpu_tmp'"),
            ({"load": [1, 2]}, "unknown key 'load'"),
            ({"cpu_temp": 90}, "cpu_temp must be a list of three numbers, like [80, 90, 97]"),
            ({"cpu_temp": [80, 90]}, "cpu_temp must be a list of three numbers"),
            ({"cpu_temp": [80, 90, 97, 99]}, "cpu_temp must be a list of three numbers"),
            ({"cpu_temp": ["80", "90", "97"]}, "cpu_temp must be a list of three numbers"),
            ({"cpu_temp": [80, True, 97]}, "cpu_temp must be a list of three numbers"),
            ({"cpu_temp": [80, float("nan"), 97]}, "cpu_temp must be a list of three numbers"),
            ({"cpu_temp": [80, 90, float("inf")]}, "cpu_temp must be a list of three numbers"),
            ({"cpu_temp": [80, 90, 151]}, "cpu_temp has 151, which is outside 0 to 150"),
            ({"cpu_temp": [-5, 90, 97]}, "cpu_temp has -5, which is outside 0 to 150"),
            ({"cpu_temp": [97, 90, 80]}, "cpu_temp must be rising, like [80, 90, 97] (it is [97, 90, 80])"),
            ({"cpu_temp": [80, 80, 97]}, "cpu_temp must be rising"),
            ({"ssd_temp": [70, 78]}, "ssd_temp must be a list of three numbers, like [70, 78, 83]"),
            ({"ssd_temp": [70, 90, 85]}, "ssd_temp must be rising"),
            ({"ssd_temp": [70, 78, 200]}, "ssd_temp has 200, which is outside 0 to 150"),
            ({"mem_available": [4, 8, 15]}, "mem_available must be falling, like [15, 8, 4] (it is [4, 8, 15])"),
            ({"mem_available": [15, 8, 8]}, "mem_available must be falling"),
            ({"mem_available": [150, 8, 4]}, "mem_available has 150, which is outside 0 to 100"),
            ({"mem_available": [15, 8]}, "mem_available must be a list of three numbers"),
            ({"swap_used": [50, 80, 90]}, "swap_used must be a list of two numbers, like [50, 80]"),
            ({"swap_used": [80, 50]}, "swap_used must be rising"),
            ({"swap_used": [50, 100.5]}, "swap_used has 100.5, which is outside 0 to 100"),
            ({"disk_used": [80, 90, 101]}, "disk_used has 101, which is outside 0 to 100"),
            ({"disk_used": [95, 90, 80]}, "disk_used must be rising"),
            ({"disk_used": "full"}, "disk_used must be a list of three numbers, like [80, 90, 95]"),
            ({"battery_health": 0}, "battery_health must be a number between 1 and 100, not 0"),
            ({"battery_health": 101}, "battery_health must be a number between 1 and 100, not 101"),
            ({"battery_health": [70]}, "battery_health must be a number between 1 and 100, not [70]"),
            ({"battery_health": "70"}, "battery_health must be a number between 1 and 100, not '70'"),
            ({"battery_low": 0.5}, "battery_low must be a number between 1 and 100, not 0.5"),
            ({"battery_low": True}, "battery_low must be a number between 1 and 100, not True"),
            ({"battery_low": float("nan")}, "battery_low must be a number between 1 and 100"),
            ({"disk_days": -1}, "disk_days must be a number of days, 0 or more"),
            ({"disk_days": "14"}, "disk_days must be a number of days, 0 or more"),
            ({"disk_days": [14]}, "disk_days must be a number of days, 0 or more"),
            ({"disk_days": False}, "disk_days must be a number of days, 0 or more"),
            ({"disk_days": float("inf")}, "disk_days must be a number of days, 0 or more"),
        ]
        for table, expected in cases:
            message = self.refused(table)
            self.assertIn(expected, message, table)
            self.assertTrue(message.startswith("[thresholds]"), message)     # it says where to look
            self.assertNotIn("—", message)

    def test_a_refused_table_changes_nothing(self):
        self.refused({"disk_days": 30, "cpu_temp": [1]})
        self.assertEqual(rules.check_thresholds(None)["disk_days"], 14)


class DiskOutlookTests(unittest.TestCase):
    """`disk.forecast`: the disk is not full yet, but the outlook says it will be soon."""

    def test_on_course_to_fill_up_is_watch(self):
        snap = healthy()
        snap["forecast"] = outlook(6.4, per_day=6.1 * GB)
        verdict = run(snap)
        self.assertEqual(keys(verdict), [("disk.forecast", "watch")])
        issue = verdict["issues"][0]
        self.assertEqual(issue["title"], "Main disk is on course to fill up")
        self.assertEqual(issue["detail"], "Full in about 6 days at this rate, growing by 6.1 GB a day")
        self.assertEqual(issue["since"], NOW)
        self.assertEqual((issue["next"], issue["self_heals"]),
                         ("Nothing frees space by itself. A full disk stops programs from saving their work.", False))
        self.assertEqual(verdict["summary"], "The main disk is on course to be full in about 6 days.")
        self.assertEqual(verdict["headline"], "A little restless")
        snap["forecast"] = outlook(6.4)                         # the growth is not always known
        self.assertEqual(run(snap)["issues"][0]["detail"], "Full in about 6 days at this rate")

    def test_the_mark_is_disk_days(self):
        snap = healthy()
        for days, shows in ((14.1, False), (14.0, True), (0.2, True), (0, True), (412.0, False)):
            snap["forecast"] = outlook(days)
            self.assertEqual(keys(run(snap)), [("disk.forecast", "watch")] if shows else [], days)
        snap["forecast"] = outlook(25)
        self.assertEqual(keys(run(snap, marks={"disk_days": 30})), [("disk.forecast", "watch")])
        self.assertEqual(keys(run(snap, marks=rules.check_thresholds({"disk_days": 20}))), [])

    def test_zero_days_switches_it_off(self):
        snap = healthy()
        for days in (0.5, 0):                                   # off is off, even for a disk that is full today
            snap["forecast"] = outlook(days)
            self.assertEqual(keys(run(snap, marks={"disk_days": 0})), [], days)
            self.assertEqual(keys(run(snap, marks=rules.check_thresholds({"disk_days": 0}))), [], days)

    def test_no_outlook_says_nothing(self):
        snap = healthy()
        quiet = [None, {}, {"ts": None, "disk": None}, outlook(None, state="learning"),
                 outlook(None, state="steady"), outlook(None, state="shrinking"),
                 outlook(None), outlook("6"), outlook(True), outlook(float("nan")), outlook(-3)]
        for forecast in quiet:
            snap["forecast"] = forecast
            self.assertEqual(keys(run(snap)), [], forecast)
        del snap["forecast"]                                    # a snapshot from before the outlook existed
        self.assertEqual(keys(run(snap)), [])

    def test_the_time_ahead_is_always_relative(self):
        snap = healthy()
        cases = ((0.2, "in about 5 hours"), (1.0, "in about 24 hours"), (2.6, "in about 3 days"), (13.6, "in about 14 days"))
        for days, text in cases:
            snap["forecast"] = outlook(days)
            self.assertEqual(run(snap)["issues"][0]["detail"], "Full %s at this rate" % text, days)
        snap["forecast"] = outlook(90)
        marks = {"disk_days": 4000}
        self.assertEqual(run(snap, marks=marks)["issues"][0]["detail"], "Full in about 3 months at this rate")
        snap["forecast"] = outlook(1100)
        self.assertEqual(run(snap, marks=marks)["issues"][0]["detail"], "Full in about 3 years at this rate")

    def test_a_disk_issue_carries_the_outlook_instead_of_a_second_issue(self):
        snap = healthy()
        snap["disks"][0]["pct"] = 91.0
        snap["forecast"] = outlook(6.4)
        verdict = run(snap)
        self.assertEqual(keys(verdict), [("disk.main", "warn")])
        self.assertEqual(said(verdict),
                         ("At this rate the disk is full in about 6 days. Nothing frees space by itself.", False))
        # Far off is still worth saying once the disk is an issue: the mark is for the outlook's own issue.
        snap["forecast"] = outlook(200)
        self.assertEqual(said(run(snap))[0],
                         "At this rate the disk is full in about 7 months. Nothing frees space by itself.")

    def test_a_disk_issue_without_a_date_says_nothing_about_dates(self):
        snap = healthy()
        snap["disks"][0]["pct"] = 91.0
        plain = ("Nothing frees space by itself. A full disk stops programs from saving their work.", False)
        self.assertEqual(said(run(snap)), plain)                # no outlook at all
        snap["forecast"] = outlook(None, state="learning")
        self.assertEqual(said(run(snap)), plain)
        snap["forecast"] = outlook(None, state="steady")
        self.assertEqual(said(run(snap)), ("It has stopped growing for now. Nothing frees space by itself.", False))
        snap["forecast"] = outlook(None, state="shrinking")
        self.assertEqual(said(run(snap)),
                         ("It has been getting emptier lately. If that goes on, this clears by itself.", None))

    def test_the_outlook_issue_is_not_over_while_the_disk_issue_shows(self):
        snap = healthy()
        state = {}
        snap["forecast"] = outlook(6.4)
        self.assertEqual(keys(run(snap, state, NOW)), [("disk.forecast", "watch")])
        self.assertNotIn("disk.forecast", state["blind"])
        snap["disks"][0]["pct"] = 81.0                          # the disk crossed its own mark
        self.assertEqual(keys(run(snap, state, NOW + 3600)), [("disk.main", "watch")])
        self.assertIn("disk.forecast", state["blind"])          # hidden, not solved: no "good news" in the journal
        snap["disks"][0]["pct"] = 60.0                          # space was freed, but it is still growing
        verdict = run(snap, state, NOW + 7200)
        self.assertEqual(keys(verdict), [("disk.forecast", "watch")])
        self.assertEqual(verdict["issues"][0]["since"], NOW)    # it never went away
        snap["forecast"] = outlook(None, state="steady")
        self.assertEqual(keys(run(snap, state, NOW + 10800)), [])
        self.assertNotIn("disk.forecast", state["blind"])       # now it really is over

    def test_an_outlook_that_is_not_ready_does_not_end_the_issue(self):
        snap = healthy()
        state = {}
        snap["forecast"] = outlook(6.4)
        run(snap, state, NOW)
        for forecast in (outlook(None, state="learning"), None):         # Nadi restarted: the first hour has no outlook
            snap["forecast"] = forecast
            self.assertEqual(keys(run(snap, state, NOW + 60)), [])
            self.assertIn("disk.forecast", state["blind"])
        snap["forecast"] = outlook(6.3)
        self.assertEqual(run(snap, state, NOW + 3700)["issues"][0]["since"], NOW)
        snap["disks"] = []                                      # the disk itself cannot be read: say nothing new
        self.assertEqual(keys(run(snap, state, NOW + 3800)), [])
        self.assertIn("disk.forecast", state["blind"])

    def test_the_journal_gets_one_line_and_no_good_news_when_the_disk_issue_takes_over(self):
        from nadi import events
        tracker = events.Tracker()
        snap = healthy()
        state = {}
        snap["forecast"] = outlook(6.4, per_day=6.1 * GB)

        def step(now):
            _verdict, issues = rules.evaluate(snap, state, now)
            return [(e["level"], e["title"]) for e in tracker.update(issues, now, state["blind"])]

        self.assertEqual(step(NOW), [])                         # it must show for ten seconds first
        self.assertEqual(step(NOW + 10), [("watch", "Main disk is on course to fill up")])
        snap["forecast"] = outlook(14.2)                        # an hour later the figure sways over the mark
        self.assertEqual(step(NOW + 3600), [])
        snap["forecast"] = outlook(13.9)
        self.assertEqual(step(NOW + 7200), [])                  # and back: not a second line
        snap["disks"][0]["pct"] = 80.5
        self.assertEqual(step(NOW + 9000), [])
        self.assertEqual(step(NOW + 9010), [("watch", "Main disk is filling up")])
        self.assertEqual(step(NOW + 9000 + 7 * 3600), [])       # nothing claims the outlook got better
        snap["disks"][0]["pct"] = 40.0
        snap["forecast"] = outlook(None, state="steady")
        self.assertEqual(step(NOW + 40000), [])
        self.assertEqual(step(NOW + 40300), [("good", "Main disk has room again")])
        self.assertEqual(step(NOW + 40000 + 6 * 3600), [("good", "Main disk has more time again")])


class NextTests(unittest.TestCase):
    """What happens next: true sentences from Nadi's own readings, and whether it mends itself."""

    def test_every_issue_says_something_and_never_names_a_clock_time(self):
        verdict, _issues = everything_wrong()
        seen = {i["key"] for i in verdict["issues"]}
        self.assertEqual(seen, {
            "temp.cpu", "temp.ssd", "mem.low", "mem.swap", "disk.main", "cpu.load", "power.battery", "power.health",
            "service.media-server", "service.notes-sync", "door.ssh", "share.photo-drive", "net.internet",
            "job.backup", "job.backup.stale", "unit.foo.service", "update.reboot"})
        for issue in verdict["issues"]:
            text = issue["next"]
            self.assertIsInstance(text, str, issue["key"])
            self.assertTrue(text[0].isupper() or text.startswith("systemd"), text)
            self.assertTrue(text.endswith("."), text)
            self.assertLessEqual(text.count(". ") + 1, 2, text)          # two short sentences at most
            self.assertLess(len(text), 170, text)
            self.assertIsNone(re.search(r"\d:\d\d|\b(AM|PM|today|tonight|tomorrow|yesterday)\b", text), text)
            self.assertIn(issue["self_heals"], (True, False, None))

    def test_a_hot_cpu(self):
        snap = healthy()
        snap["temps"].update(cpu_c=92.0, cpu_crit_c=100.0)
        state = {}
        run(snap, state, NOW)
        self.assertEqual(said(run(snap, state, NOW + 122)), (
            "It cools down by itself when the work eases. At 100 °C the CPU slows itself down to stay safe.", True))
        snap["temps"]["cpu_crit_c"] = 105.0                     # the CPU's own limit, not a number of ours
        self.assertIn("At 105 °C the CPU", said(run(snap, state, NOW + 124))[0])
        snap["temps"]["cpu_c"] = 85.0                           # every level says the same
        self.assertIn("At 105 °C the CPU", said(run(snap, state, NOW + 126))[0])
        for unknown in (None, 0, float("nan")):                 # no limit known: nothing is made up
            snap["temps"]["cpu_crit_c"] = unknown
            self.assertEqual(said(run(snap, state, NOW + 128)),
                             ("It cools down by itself when the work eases.", True))
        del snap["temps"]["cpu_crit_c"]
        self.assertEqual(said(run(snap, state, NOW + 130))[0], "It cools down by itself when the work eases.")

    def test_a_cpu_already_at_its_limit(self):
        self.addCleanup(setattr, rules, "CPU_CRIT_HOLD_S", rules.CPU_CRIT_HOLD_S)
        rules.CPU_CRIT_HOLD_S = 0
        snap = healthy()
        snap["temps"].update(cpu_c=100.0, cpu_crit_c=100.0)
        self.assertEqual(said(run(snap)), (
            "It cools down by itself when the work eases. "
            "It is at the heat where the CPU slows itself down to stay safe.", True))

    def test_a_hot_ssd(self):
        snap = healthy()
        snap["nvme"].update(temp_c=72.0, warn_c=78.9)
        self.assertEqual(said(run(snap)), (
            "It cools down by itself when the drive has less to do. "
            "At 79 °C the drive slows itself down to stay safe.", True))
        snap["nvme"]["temp_c"] = 80.0
        self.assertEqual(said(run(snap))[0], "It cools down by itself when the drive has less to do. "
                                             "It is at the heat where the drive slows itself down to stay safe.")
        snap["nvme"]["warn_c"] = None
        self.assertEqual(said(run(snap)), ("It cools down by itself when the drive has less to do.", True))

    def test_memory_swap_and_load(self):
        snap = healthy()
        snap["mem"]["available"] = 1 * GB
        self.assertEqual(said(run(snap)), (
            "It eases by itself when the programs need less. If memory runs out, Linux stops a program to make room.",
            None))
        snap = healthy()
        snap["mem"]["swap_pct"] = 60.0
        self.assertEqual(said(run(snap)), (
            "Everything answers more slowly while memory spills onto the disk. "
            "It eases as programs finish or give their memory back.", None))
        snap = healthy()
        snap["cpu"]["load"] = [0.1, 13.0, 0.1]
        self.assertEqual(said(run(snap)), (
            "It settles by itself when the work is done. Until then everything answers more slowly.", True))

    def test_on_battery(self):
        snap = healthy()
        snap["battery"].update(on_ac=False, pct=86, status="Discharging", time_left_s=7200)
        self.assertEqual(said(run(snap)), (
            "At this rate the battery is empty in about 2 hours, and then the server switches off. "
            "It charges by itself when the power is back.", None))
        snap["battery"].update(pct=12, time_left_s=600)          # almost empty: the same sentence, a shorter time
        self.assertIn("empty in about 10 minutes", said(run(snap))[0])
        for unknown in (None, 0, float("inf")):                 # the time left is not always known
            snap["battery"]["time_left_s"] = unknown
            self.assertEqual(said(run(snap)), (
                "It runs until the battery is empty, and then the server switches off. "
                "It charges by itself when the power is back.", None))

    def test_a_worn_battery(self):
        snap = healthy()
        snap["battery"]["health_pct"] = 62.0
        plain = "A worn battery does not get better. It still works, only for a shorter time without mains power."
        self.assertEqual(said(run(snap)), (plain, False))
        snap["forecast"] = outlook(None, state="steady")
        self.assertEqual(said(run(snap))[0], plain)             # the battery's outlook is still learning
        snap["forecast"]["battery"] = {"state": "ok", "per_year_pct": -6.2, "months_to_limit": None, "basis_days": 61.0}
        self.assertEqual(said(run(snap)), (
            "A worn battery does not get better, and at this rate it holds about 6% less each year. "
            "It still works, only for a shorter time without mains power.", False))
        for odd in (-0.2, 3.0, None, "fast"):                   # too slow to name, or not wearing at all
            snap["forecast"]["battery"]["per_year_pct"] = odd
            self.assertEqual(said(run(snap))[0], plain, odd)

    def test_a_failed_service_that_systemd_gave_up_on(self):
        snap = healthy()
        snap["services"][0].update(state="failed", ok=False, auto_restart=True, restarts=5)
        stays = "It stays down until someone starts it."
        self.assertEqual(said(run(snap)), ("systemd started it again 5 times and then gave up. " + stays, False))
        snap["services"][0]["restarts"] = 1
        self.assertEqual(said(run(snap))[0], "systemd started it again once and then gave up. " + stays)
        snap["services"][0]["restarts"] = 2
        self.assertEqual(said(run(snap))[0], "systemd started it again twice and then gave up. " + stays)
        for unknown in (0, None):                               # it never tried, or the count is not known
            snap["services"][0]["restarts"] = unknown
            self.assertEqual(said(run(snap)), ("systemd is not starting it again. " + stays, False))

    def test_a_failed_service_that_nothing_restarts(self):
        snap = healthy()
        snap["services"][0].update(state="failed", ok=False, auto_restart=False, restarts=0)
        self.assertEqual(said(run(snap)), (
            "systemd is not set to start it again by itself. It stays down until someone starts it.", False))
        snap["services"][0].update(auto_restart=None, restarts=None)
        self.assertEqual(said(run(snap)), ("It stays down until someone starts it.", False))
        del snap["services"][0]["auto_restart"], snap["services"][0]["restarts"]       # an entry from before 1.1
        self.assertEqual(said(run(snap)), ("It stays down until someone starts it.", False))

    def test_a_service_that_systemd_is_starting_again(self):
        snap = healthy()
        state = {}
        snap["services"][0].update(state="activating", ok=False, auto_restart=True, restarts=12)
        run(snap, state, NOW)
        verdict = run(snap, state, NOW + 121)
        self.assertEqual(verdict["issues"][0]["detail"], "It has been trying to start for a while")
        self.assertEqual(said(verdict), (
            "systemd keeps starting it again by itself, 12 times so far. This clears as soon as it stays up.", True))
        snap["services"][0]["restarts"] = 0                     # one long start, not a loop
        self.assertEqual(said(run(snap, state, NOW + 123)), (
            "It is still starting. If this try fails, systemd starts it again by itself.", True))
        snap["services"][0]["auto_restart"] = False
        self.assertEqual(said(run(snap, state, NOW + 125)), (
            "It is still starting. If this try fails, it stays down until someone starts it.", None))
        snap["services"][0]["auto_restart"] = None
        self.assertEqual(said(run(snap, state, NOW + 127)), (None, None))        # nothing true to say

    def test_a_service_that_is_stopped_gone_or_stuck_stopping(self):
        snap = healthy()
        snap["services"][0].update(state="inactive", ok=False, auto_restart=True, restarts=0)
        self.assertEqual(said(run(snap)), (
            "It ended or was stopped, and systemd is not starting it again. It stays down until someone starts it.",
            False))
        snap["services"][0].update(state="missing", auto_restart=None, restarts=None)
        self.assertEqual(said(run(snap)), (
            "Nothing brings it back by itself. It has to be installed again, or taken off Nadi's list in the settings.",
            False))
        snap["services"][0].update(state="maintenance")         # a state Nadi has no sentence for
        self.assertEqual(said(run(snap)), (None, None))
        state = {}
        snap["services"][0].update(state="deactivating", auto_restart=True)
        run(snap, state, NOW)
        verdict = run(snap, state, NOW + 121)
        self.assertEqual(verdict["issues"][0]["detail"], "It has been stopping for a while")
        self.assertEqual(said(verdict), (None, None))           # a stop may be half of a restart: not known

    def test_a_probe_that_does_not_answer(self):
        snap = healthy()
        snap["services"][1].update(state="down", ok=False, auto_restart=None, restarts=None)
        self.assertEqual(said(run(snap)), (
            "Nadi only asks it for an answer, so it cannot tell whether anything starts it again. "
            "This clears as soon as it answers.", None))

    def test_a_closed_door(self):
        snap = healthy()
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
        self.assertEqual(said(run(snap)), (
            "It stays closed until the program behind it runs again. "
            "Nadi cannot tell whether anything starts that program by itself.", None))
        # The other kinds of door are not a program's port: only what is true of every door is said.
        for detail in ("Tailscale is not connected", "The home router is not answering", None):
            snap["doors"][0].update(ok=False, detail=detail)
            self.assertEqual(said(run(snap)), (
                "Nadi keeps checking. This clears by itself as soon as this way in works again.", None), detail)

    def test_a_share_that_is_not_ready(self):
        snap = healthy()
        snap["shares"][0].update(ok=False, detail="Nothing is listening on port 445")
        self.assertEqual(said(run(snap)), (
            "It cannot be opened until Samba, the program that shares it, runs again. "
            "Nadi cannot tell whether anything starts Samba by itself.", None))
        snap["shares"][0].update(detail="The drive is not connected to the server")
        self.assertEqual(said(run(snap)), (
            "This clears once the drive is connected and mounted on the server again. "
            "Nadi cannot tell whether that happens by itself.", None))

    def test_no_internet(self):
        snap = healthy()
        state = {}
        snap["net"]["ping"].update(internet_ok=False, internet_ms=None)
        run(snap, state, NOW)
        self.assertEqual(said(run(snap, state, NOW + 120)), (
            "The home router still answers, so the break is beyond the home network. "
            "It usually comes back by itself.", True))
        snap["net"]["ping"]["gateway_ms"] = None
        self.assertEqual(said(run(snap, state, NOW + 122)), (
            "The home router does not answer either. Nadi keeps trying, "
            "and this clears as soon as something outside answers.", None))

    def test_a_failed_job_says_when_it_runs_again(self):
        snap = healthy()
        snap["jobs"][0].update(last_ok=False, next_ts=NOW + 5 * 3600, running=False)
        self.assertEqual(said(run(snap)), (
            "It runs again in about 5 hours. If that run goes well, this clears by itself.", True))
        for ahead, text in ((20, "in a few seconds"), (70, "in about a minute"), (12 * 60, "in about 12 minutes"),
                            (3700, "in about an hour"), (3 * 86400, "in about 3 days")):
            snap["jobs"][0]["next_ts"] = NOW + ahead
            self.assertEqual(said(run(snap))[0],
                             "It runs again %s. If that run goes well, this clears by itself." % text)
        snap["jobs"][0]["next_ts"] = NOW - 30                   # the reading is a little old
        self.assertEqual(said(run(snap)), (
            "It is due to run again now. If that run goes well, this clears by itself.", True))
        snap["jobs"][0]["running"] = True
        self.assertEqual(said(run(snap)), (
            "It is running again right now. If this run goes well, this clears by itself.", True))

    def test_a_failed_job_with_no_next_run(self):
        snap = healthy()
        snap["jobs"][0]["last_ok"] = False                      # no "next_ts" key at all
        nothing = ("No next run is set. This stays until it is run by hand and goes well.", False)
        self.assertEqual(said(run(snap)), nothing)
        for unknown in (None, float("inf"), float("nan"), "soon"):
            snap["jobs"][0].update(next_ts=unknown, running=False)
            self.assertEqual(said(run(snap)), nothing, unknown)

    def test_the_time_in_a_sentence_follows_the_clock(self):
        snap = healthy()
        snap["jobs"][0].update(last_ok=False, next_ts=NOW + 5 * 3600)
        state = {}
        self.assertIn("in about 5 hours", said(run(snap, state, NOW))[0])
        self.assertIn("in about 2 hours", said(run(snap, state, NOW + 3 * 3600))[0])       # built again each reading
        self.assertIn("in about 10 minutes", said(run(snap, state, NOW + 5 * 3600 - 600))[0])

    def test_an_overdue_job(self):
        snap = healthy()
        limits = {"backup": 36}
        snap["jobs"][0].update(last_ts=NOW - 40 * 3600, next_ts=NOW + 2 * 3600, running=False)
        self.assertEqual(said(run(snap, max_age_h=limits)), (
            "It runs again in about 2 hours. This clears when that run finishes.", True))
        snap["jobs"][0]["running"] = True
        self.assertEqual(said(run(snap, max_age_h=limits)), (
            "It is running again right now. This clears when this run finishes.", True))
        snap["jobs"][0].update(next_ts=None, running=False)
        self.assertEqual(said(run(snap, max_age_h=limits)), (
            "No next run is set. It stays overdue until it is run by hand.", False))

    def test_a_failed_unit_and_a_restart_that_is_needed(self):
        snap = healthy()
        snap["failed_units"] = ["foo.service"]
        self.assertEqual(said(run(snap)), (
            "Nadi does not know whether anything runs it again. "
            "It stays marked as failed until it runs well or someone clears it.", None))
        snap = healthy()
        snap["updates"]["reboot_required"] = True
        self.assertEqual(said(run(snap)), (
            "Nothing changes until the server is restarted. Until then it runs on as before, without those updates.",
            False))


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
