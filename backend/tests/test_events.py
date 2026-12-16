import json
import unittest

from nadi import events, rules
from nadi.store import Store

from test_rules import NOW, healthy


def issues_for(snap, state, now):
    return rules.evaluate(snap, state, now, {"backup": 36})[1]


class TrackerTests(unittest.TestCase):
    def test_one_event_when_it_appears_and_one_when_it_clears(self):
        tracker = events.Tracker()
        state = {}
        snap = healthy()
        self.assertEqual(tracker.update(issues_for(snap, state, NOW), NOW), [])

        snap["services"][0].update(state="failed", ok=False)
        got = tracker.update(issues_for(snap, state, NOW + 2), NOW + 2)
        self.assertEqual(got, [{"ts": NOW + 2, "level": "warn", "kind": "service",
                                "title": "Media server stopped", "detail": "It crashed or could not start."}])
        for step in range(4, 60, 2):          # still down: nothing new
            self.assertEqual(tracker.update(issues_for(snap, state, NOW + step), NOW + step), [])

        snap["services"][0].update(state="active", ok=True)
        got = tracker.update(issues_for(snap, state, NOW + 60), NOW + 60)
        self.assertEqual(got, [{"ts": NOW + 60, "level": "good", "kind": "service",
                                "title": "Media server is back", "detail": "It is running again."}])
        self.assertEqual(tracker.update(issues_for(snap, state, NOW + 62), NOW + 62), [])

    def test_power(self):
        tracker = events.Tracker()
        state = {}
        snap = healthy()
        snap["battery"].update(on_ac=False, status="Discharging", pct=97)
        got = tracker.update(issues_for(snap, state, NOW), NOW)
        self.assertEqual([(e["level"], e["kind"], e["title"]) for e in got], [("warn", "power", "Running on battery")])
        snap["battery"]["pct"] = 15               # worse: one more line
        got = tracker.update(issues_for(snap, state, NOW + 10), NOW + 10)
        self.assertEqual([(e["level"], e["title"]) for e in got], [("crit", "Battery is almost empty")])
        snap["battery"].update(on_ac=True, status="Charging")
        got = tracker.update(issues_for(snap, state, NOW + 20), NOW + 20)
        self.assertEqual([(e["level"], e["kind"], e["title"]) for e in got], [("good", "power", "Power is back")])

    def test_flapping_threshold_is_damped(self):
        tracker = events.Tracker()
        state = {}
        snap = healthy()
        total = 16 * 1024 ** 3
        logged = []
        # Memory hovers around the 15 % line, flipping every 2 seconds for 5 minutes.
        for i in range(150):
            now = NOW + i * 2
            snap["mem"]["available"] = total * (0.14 if i % 2 else 0.16)
            logged += tracker.update(issues_for(snap, state, now), now)
        self.assertEqual(logged, [])              # never lasted 10 s in one go: not worth a line
        # Now it stays low.
        snap["mem"]["available"] = total * 0.14
        for i in range(150, 160):
            now = NOW + i * 2
            logged += tracker.update(issues_for(snap, state, now), now)
        self.assertEqual([e["title"] for e in logged], ["Memory is getting tight"])
        # Then it wobbles again: no "cleared" until it has been fine for a good while.
        for i in range(160, 220):
            now = NOW + i * 2
            snap["mem"]["available"] = total * (0.14 if i % 4 else 0.16)
            logged += tracker.update(issues_for(snap, state, now), now)
        self.assertEqual(len(logged), 1)
        snap["mem"]["available"] = total * 0.5
        for i in range(220, 400):
            now = NOW + i * 2
            logged += tracker.update(issues_for(snap, state, now), now)
        self.assertEqual([(e["level"], e["title"]) for e in logged],
                         [("watch", "Memory is getting tight"), ("good", "Memory has room again")])

    def test_brief_hot_spikes_are_not_events(self):
        tracker = events.Tracker()
        state = {}
        snap = healthy()
        logged = []
        for i in range(300):                      # ten minutes, a 2-second spike every minute
            now = NOW + i * 2
            snap["temps"]["cpu_c"] = 98.0 if i % 30 == 0 else 55.0
            logged += tracker.update(issues_for(snap, state, now), now)
        self.assertEqual(logged, [])

    def test_repeated_real_overheating_logs_once(self):
        tracker = events.Tracker()
        state = {}
        snap = healthy()
        logged = []
        for i in range(300):                      # ten minutes: 20 s at 98 degrees, 40 s cooler, again and again
            now = NOW + i * 2
            snap["temps"]["cpu_c"] = 98.0 if i % 30 < 10 else 70.0
            logged += tracker.update(issues_for(snap, state, now), now)
        self.assertEqual([(e["level"], e["kind"], e["title"]) for e in logged],
                         [("crit", "temp", "CPU is dangerously hot")])

    def test_restart_needed_has_no_all_clear(self):
        tracker = events.Tracker()
        state = {}
        snap = healthy()
        snap["updates"]["reboot_required"] = True
        got = tracker.update(issues_for(snap, state, NOW), NOW)
        self.assertEqual([(e["level"], e["kind"], e["title"]) for e in got],
                         [("watch", "update", "A restart is needed to finish updates")])
        snap["updates"]["reboot_required"] = False
        self.assertEqual(tracker.update(issues_for(snap, state, NOW + 5), NOW + 5), [])
        self.assertEqual(tracker.active, {})

    def test_internet_and_job_and_door(self):
        tracker = events.Tracker()
        state = {}
        snap = healthy()
        snap["net"]["ping"]["internet_ok"] = False
        logged = []
        for step in range(0, 200, 2):
            logged += tracker.update(issues_for(snap, state, NOW + step), NOW + step)
        self.assertEqual([(e["kind"], e["title"]) for e in logged], [("net", "Internet is unreachable")])
        snap["net"]["ping"]["internet_ok"] = True
        snap["jobs"][0]["last_ok"] = False
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
        got = tracker.update(issues_for(snap, state, NOW + 200), NOW + 200)
        self.assertEqual(sorted((e["level"], e["kind"], e["title"]) for e in got), [
            ("crit", "door", "SSH is closed"),
            ("good", "net", "Internet is back"),
            ("watch", "job", "Nightly backup failed"),
        ])

    def test_state_survives_a_restart_of_nadi(self):
        tracker = events.Tracker()
        state = {}
        snap = healthy()
        snap["services"][0].update(state="failed", ok=False)
        self.assertEqual(len(tracker.update(issues_for(snap, state, NOW), NOW)), 1)
        saved = json.loads(json.dumps(tracker.state()))        # what goes to the database and back

        again = events.Tracker(saved)
        self.assertEqual(again.update(issues_for(snap, {}, NOW + 30), NOW + 30), [])    # no repeat
        snap["services"][0].update(state="active", ok=True)
        got = again.update(issues_for(snap, {}, NOW + 60), NOW + 60)
        self.assertEqual([e["title"] for e in got], ["Media server is back"])

    def test_bad_saved_state_is_ignored(self):
        self.assertEqual(events.Tracker("junk").active, {})
        self.assertEqual(events.Tracker(None).active, {})


def step(tracker, snap, state, now):
    """One pass the way the app does it: the rules, then the tracker with what they could not judge."""
    found = issues_for(snap, state, now)
    return tracker.update(found, now, state.get("blind"), state.get("quiet"))


class NotKnownIsNotSolvedTests(unittest.TestCase):
    """An issue that is missing only because Nadi cannot judge it right now is not "over"."""

    def restarted(self, tracker):
        return events.Tracker(json.loads(json.dumps(tracker.state()))), {}

    def test_a_reboot_does_not_call_a_failed_job_solved_and_then_failed_again(self):
        tracker, state = events.Tracker(), {}
        snap = healthy()
        snap["jobs"][0]["last_ok"] = False
        logged = step(tracker, snap, state, NOW)
        self.assertEqual([e["title"] for e in logged], ["Nightly backup failed"])
        # The weekly reboot. Nadi is back 20 s after the boot, the job's result is remembered,
        # and for the first two minutes the rules say nothing about jobs, services and doors.
        tracker, state = self.restarted(tracker)
        logged = []
        for i, uptime in enumerate(range(20, 300, 10)):
            snap["host"]["uptime_s"] = uptime
            logged += step(tracker, snap, state, NOW + 600 + i * 10)
        self.assertEqual(logged, [])
        self.assertIn("job.backup", tracker.active)
        snap["jobs"][0].update(last_ok=True, last_ts=NOW + 89000)   # the next night it works
        logged = step(tracker, snap, state, NOW + 90000)
        self.assertEqual([e["title"] for e in logged], ["Nightly backup worked again"])

    def test_a_service_that_was_down_before_the_reboot_and_still_is(self):
        tracker, state = events.Tracker(), {}
        snap = healthy()
        snap["services"][0].update(state="failed", ok=False)
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
        self.assertEqual(len(step(tracker, snap, state, NOW)), 2)
        tracker, state = self.restarted(tracker)
        logged = []
        for i, uptime in enumerate(range(20, 300, 10)):
            snap["host"]["uptime_s"] = uptime
            logged += step(tracker, snap, state, NOW + 600 + i * 10)
        self.assertEqual(logged, [])
        # ...and one that did come back with the reboot is reported once the two minutes are over.
        tracker, state = self.restarted(tracker)
        snap["services"][0].update(state="active", ok=True)
        snap["host"]["uptime_s"] = 60
        self.assertEqual(step(tracker, snap, state, NOW + 2000), [])
        snap["host"]["uptime_s"] = 130
        self.assertEqual([e["title"] for e in step(tracker, snap, state, NOW + 2070)], ["Media server is back"])

    def test_restarting_nadi_while_the_internet_is_out(self):
        tracker, state = events.Tracker(), {}
        snap = healthy()
        snap["net"]["ping"]["internet_ok"] = False
        logged = []
        for t in range(0, 200, 2):
            logged += step(tracker, snap, state, NOW + t)
        self.assertEqual([e["title"] for e in logged], ["Internet is unreachable"])
        tracker, state = self.restarted(tracker)                 # the two-minute timer starts again
        logged = []
        snap["net"]["ping"]["internet_ok"] = None                # before the first ping
        logged += step(tracker, snap, state, NOW + 204)
        snap["net"]["ping"]["internet_ok"] = False
        for t in range(206, 400, 2):
            logged += step(tracker, snap, state, NOW + t)
        self.assertEqual(logged, [])
        snap["net"]["ping"]["internet_ok"] = True
        self.assertEqual([e["title"] for e in step(tracker, snap, state, NOW + 400)], ["Internet is back"])

    def test_a_reading_that_is_not_known_keeps_the_issue_open(self):
        tracker, state = events.Tracker(), {}
        snap = healthy()
        snap["services"][0].update(state="failed", ok=False)
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
        snap["updates"]["reboot_required"] = True
        snap["failed_units"] = ["foo.service"]
        self.assertEqual(len(step(tracker, snap, state, NOW)), 4)
        since = {i["key"]: i["since"] for i in issues_for(snap, state, NOW + 2)}
        # systemctl stops answering, the door check has nothing to go on, the file check is unknown.
        snap["services"][0].update(state=None, ok=None)
        snap["doors"][0].update(ok=None, detail=None)
        snap["updates"]["reboot_required"] = None
        snap["failed_units"] = None
        for t in range(10, 300, 10):
            self.assertEqual(step(tracker, snap, state, NOW + t), [])
        self.assertEqual(sorted(tracker.active),
                         ["door.ssh", "service.media-server", "unit.foo.service", "update.reboot"])
        # Known again and still wrong: no second "stopped" line, and "since" is the first time.
        snap["services"][0].update(state="failed", ok=False)
        snap["doors"][0].update(ok=False, detail="Nothing is listening on port 22")
        self.assertEqual(step(tracker, snap, state, NOW + 300), [])
        again = {i["key"]: i["since"] for i in issues_for(snap, state, NOW + 302)}
        self.assertEqual(again["service.media-server"], since["service.media-server"])
        self.assertEqual(again["door.ssh"], since["door.ssh"])

    def test_a_service_on_its_way_back_up_is_not_back_yet(self):
        tracker, state = events.Tracker(), {}
        snap = healthy()
        snap["services"][0].update(state="failed", ok=False)
        self.assertEqual(len(step(tracker, snap, state, NOW)), 1)
        snap["services"][0].update(state="activating", ok=False)     # systemd is starting it again
        self.assertEqual(step(tracker, snap, state, NOW + 30), [])
        snap["services"][0].update(state="failed", ok=False)         # and it fell over again
        self.assertEqual(step(tracker, snap, state, NOW + 60), [])
        snap["services"][0].update(state="active", ok=True)
        self.assertEqual([e["title"] for e in step(tracker, snap, state, NOW + 90)], ["Media server is back"])

    def test_a_service_stopped_on_purpose_is_over_without_being_back(self):
        for clearing in ("failed", "deactivating"):                  # the second is one the rules also wait for
            tracker, state = events.Tracker(), {}
            snap = healthy()
            snap["services"][0].update(state="failed", ok=False)
            self.assertEqual(len(step(tracker, snap, state, NOW)), 1)
            snap["services"][0].update(state=clearing, stopped_by="Asha")
            tracker.dirty = False
            self.assertEqual(step(tracker, snap, state, NOW + 30), [])
            self.assertEqual((tracker.state(), tracker.dirty), ({"active": {}, "pending": {}, "gone": {}}, True))
            self.assertEqual(state["since"], {})
            snap["services"][0].update(state="active", ok=True, stopped_by=None)
            self.assertEqual(step(tracker, snap, state, NOW + 60), [])       # it was not called down, so it is not "back"
            snap["services"][0].update(state="failed", ok=False)             # a crash after that is news again
            self.assertEqual([e["title"] for e in step(tracker, snap, state, NOW + 90)], ["Media server stopped"])

    def test_what_can_be_judged_still_clears(self):
        tracker, state = events.Tracker(), {}
        snap = healthy()
        snap["battery"].update(on_ac=False, status="Discharging", pct=80)
        snap["services"][0].update(state="failed", ok=False)
        self.assertEqual(len(step(tracker, snap, state, NOW)), 2)
        snap["host"]["uptime_s"] = 30                                # a reboot: services are not judged yet
        snap["battery"].update(on_ac=True, status="Charging")        # but the plug is
        self.assertEqual([e["title"] for e in step(tracker, snap, state, NOW + 100)], ["Power is back"])


class BootTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)

    def test_first_run_seeds_one_boot_event_from_the_boot_time(self):
        got = events.boot_events(self.store, "boot-a", 1796800000.0, NOW)
        self.assertEqual(got[0], {"ts": 1796800000.0, "level": "info", "kind": "boot",
                                  "title": "Woke up", "detail": "The server started."})
        self.assertEqual([(e["kind"], e["ts"]) for e in got], [("boot", 1796800000.0), ("nadi", NOW)])

    def test_nadi_restarting_is_not_an_event(self):
        events.boot_events(self.store, "boot-a", 1796800000.0, NOW)
        self.assertEqual(events.boot_events(self.store, "boot-a", 1796800000.0, NOW + 500), [])

    def test_new_boot(self):
        events.boot_events(self.store, "boot-a", 1796800000.0, NOW)
        self.store.set("last_seen", NOW + 1000)
        got = events.boot_events(self.store, "boot-b", NOW + 1180, NOW + 1200)
        self.assertEqual(got, [{"ts": NOW + 1180, "level": "info", "kind": "boot",
                                "title": "Woke up after a restart",
                                "detail": "The server started again. It was off for 3 minutes."}])
        self.assertEqual(events.boot_events(self.store, "boot-b", NOW + 1180, NOW + 1300), [])

    def test_no_boot_id_no_event(self):
        self.assertEqual(events.boot_events(self.store, None, None, NOW), [])


if __name__ == "__main__":
    unittest.main()
