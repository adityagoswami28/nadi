import collections
import io
import json
import os
import sys
import unittest

from nadi import app as app_module
from nadi import config, util
from nadi.store import Store
from nadi.util import Root

import shutil

from helpers import FIXTURE_ROOT, WATCH, copy_root, make_watch, write

Stat = collections.namedtuple("Stat", "f_blocks f_bfree f_bavail f_frsize")
SNAPSHOT_KEYS = ["ts", "version", "host", "verdict", "cpu", "mem", "disks", "disk_io", "folders", "nvme",
                 "battery", "temps", "net_io", "net", "services", "discover", "doors", "shares", "jobs", "machine", "updates",
                 "procs",
                 "events",
                 "forecast", "uptime", "thresholds", "actions", "demos", "containers", "rewind"]


def make_app(test, root_path=None):
    root_path = root_path or copy_root(test)
    store = Store(":memory:")
    test.addCleanup(store.close)
    settings = config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root_path, set())
    watch = make_watch()
    app = app_module.App(settings, watch, store, Root(root_path))
    app.net.ip_lookup = lambda name: "192.168.1.20"
    app.disk.statvfs = lambda mount: Stat(f_blocks=1000, f_bfree=800, f_bavail=700, f_frsize=4096)
    return app, root_path


class SnapshotTests(unittest.TestCase):
    def test_snapshot_has_the_contract_shape(self):
        app, root = make_app(self)
        app.tick(True)
        write(root, "/proc/stat",
              "cpu  1050 0 500 8150 100 0 0 0 0 0\ncpu0 450 0 200 1300 50 0 0 0 0 0\n"
              "cpu1 300 0 100 1600 25 0 0 0 0 0\ncpu2 200 0 100 2550 25 0 0 0 0 0\n"
              "cpu3 100 0 100 2700 0 0 0 0 0 0\nbtime 1796800000\n")
        app.tick(True)
        snap = json.loads(app.snapshot_json())
        self.assertEqual(list(snap), SNAPSHOT_KEYS)
        self.assertEqual(snap["version"], "1.5.0")
        self.assertEqual(snap["host"]["name"], "homelab")
        self.assertEqual(snap["host"]["uptime_s"], 329787)
        self.assertEqual(snap["cpu"]["pct"], 25.0)
        self.assertEqual(snap["cpu"]["threads"], 4)
        self.assertEqual(snap["mem"]["pct"], 25.0)
        self.assertEqual(snap["temps"]["cpu_c"], 58.0)
        self.assertEqual(snap["nvme"], {"model": "TOSHIBA KBG30ZMV256G", "temp_c": 33.9, "warn_c": 78.9, "crit_c": 83.9})
        self.assertEqual(snap["battery"]["status"], "Full")
        self.assertIsNone(snap["battery"]["power_w"])
        self.assertEqual(snap["net"]["iface"], "wlan0")
        self.assertEqual(snap["net"]["ip"], "192.168.1.20")
        self.assertEqual(snap["net"]["rx_total"], 1000000)
        self.assertEqual(snap["net"]["wifi"]["quality_pct"], 80)
        self.assertEqual(snap["net"]["wifi"]["signal_dbm"], -54)
        self.assertIsNone(snap["net"]["wifi"]["ssid"])              # the worker has not run
        self.assertEqual(snap["net"]["tailscale"], {"state": None, "ip": None, "name": None, "peers": []})
        self.assertEqual(snap["procs"]["count"], 4)
        self.assertEqual([d["mount"] for d in snap["disks"]], ["/", "/boot", "/boot/efi"])
        self.assertEqual(snap["disks"][0]["pct"], 22.2)
        self.assertEqual(snap["verdict"]["level"], "ok")
        self.assertEqual(snap["verdict"]["summary"],
                         "Cool at 58 °C, a quarter of memory in use, plugged in and fully charged.")
        self.assertEqual([s["key"] for s in snap["services"]], [s["key"] for s in WATCH["services"]])
        self.assertEqual([d["key"] for d in snap["doors"]], ["ssh", "cockpit", "tailscale", "lan"])
        self.assertEqual([j["key"] for j in snap["jobs"]], ["backup", "offsite-copy", "apt-daily-upgrade"])
        self.assertEqual(snap["folders"]["items"], [])
        self.assertNotIn("failed_units", snap)

    def test_no_secrets_and_no_command_lines(self):
        app, _root = make_app(self)
        app.tick(True)
        app.tick(True)
        text = app.snapshot_json().decode()
        self.assertNotIn("DO-NOT-LEAK", text)
        self.assertIn("media-server", text)
        self.assertNotIn("—", text)

    def test_tick_is_a_subset_with_complete_keys(self):
        app, _root = make_app(self)
        self.assertTrue(app.hub.join())
        app.tick(False)
        app.tick(True)
        seq, payloads = app.hub.wait(0, 0.1)
        kinds = [p.split(b"\n", 1)[0] for p in payloads]
        self.assertEqual(kinds, [b"event: tick", b"event: tick", b"event: snapshot"])
        tick = json.loads(payloads[1].split(b"data: ", 1)[1])
        self.assertEqual(list(tick), ["ts", "verdict", "cpu", "mem", "temps", "battery", "net_io", "disk_io"])
        snap = json.loads(payloads[2].split(b"data: ", 1)[1])
        self.assertEqual(list(snap), SNAPSHOT_KEYS)
        for key in tick:
            if key != "ts":
                self.assertEqual(sorted(tick[key]), sorted(snap[key]), key)
        for payload in payloads:
            self.assertTrue(payload.endswith(b"\n\n"))
            self.assertEqual(payload.count(b"\n"), 3)            # one line of data: no raw newlines

    def test_nothing_is_published_when_nobody_listens(self):
        app, _root = make_app(self)
        app.tick(True)
        self.assertEqual(app.hub.seq, 0)

    def test_history_gets_a_sample_per_tick(self):
        app, _root = make_app(self)
        app.tick(True)
        app.tick(False)
        self.assertEqual(len(app.history.ring), 2)
        out = json.loads(app.history_json("live"))
        self.assertEqual(out["range"], "live")
        self.assertEqual(out["series"]["mem_pct"][-1], 25.0)
        self.assertEqual(out["series"]["temp_c"][-1], 58.0)
        self.assertEqual(out["series"]["fan_rpm"][-1], 3003)
        self.assertEqual(out["series"]["batt_pct"][-1], 100)
        self.assertEqual(out["series"]["ssd_c"][-1], 33.9)

    def test_health(self):
        app, _root = make_app(self)
        self.assertFalse(app.health()["ok"])                    # no sample yet
        app.tick(True)
        health = json.loads(app.health_json())
        self.assertEqual(sorted(health), ["ok", "ts", "version"])
        self.assertTrue(health["ok"])


def strict_json(data):
    """Parse the way a browser does: NaN and Infinity are errors."""
    def refuse(name):
        raise ValueError("%s is not JSON" % name)
    return json.loads(data, parse_constant=refuse)


class NeverNaNTests(unittest.TestCase):
    def test_odd_numbers_become_null(self):
        nan, inf = float("nan"), float("inf")
        data = app_module.dumps({"a": nan, "b": [inf, 1.5, (-inf, 2)], "c": {"d": -inf, "e": "NaN", "f": None, "g": 3}})
        self.assertEqual(data, b'{"a":null,"b":[null,1.5,[null,2]],"c":{"d":null,"e":"NaN","f":null,"g":3}}')
        self.assertEqual(app_module.dumps({"a": 1.0, "b": "caf\u00e9"}), '{"a":1.0,"b":"caf\u00e9"}'.encode("utf-8"))

    def test_an_odd_reading_does_not_reach_the_browser(self):
        app, root = make_app(self)
        self.assertTrue(app.hub.join())
        write(root, "/proc/loadavg", "nan inf 0.24 1/312 12345\n")       # the kernel never says this; a bug might
        app.tick(True)
        with app.lock:
            app.slow["jobs"][0]["next_ts"] = float("inf")
            app.sec["net_io"] = {"rx_bps": float("nan"), "tx_bps": 5}
        app.tick(True)
        snap = strict_json(app.snapshot_json())
        self.assertEqual(snap["cpu"]["load"], [None, None, 0.24])
        self.assertIsNone(snap["jobs"][0]["next_ts"])
        for name in ("live", "1h", "24h"):
            strict_json(app.history_json(name))
        _seq, payloads = app.hub.wait(0, 0.1)
        for payload in payloads:
            strict_json(payload.split(b"data: ", 1)[1])


class RobustnessTests(unittest.TestCase):
    def test_an_empty_machine_still_gives_a_snapshot(self):
        root = os.path.join(copy_root(self), "nowhere")
        os.makedirs(root)
        app, _ = make_app(self, root)
        app.tick(True)
        app.tick(True)
        snap = json.loads(app.snapshot_json())
        self.assertEqual(list(snap), SNAPSHOT_KEYS)
        self.assertIsNone(snap["cpu"]["pct"])
        self.assertIsNone(snap["mem"]["total"])
        self.assertIsNone(snap["temps"]["cpu_c"])
        self.assertFalse(snap["battery"]["present"])
        self.assertEqual(snap["disks"], [])
        self.assertEqual(snap["procs"]["count"], 0)
        self.assertIsNone(snap["net"]["wifi"])
        self.assertEqual(snap["verdict"]["level"], "ok")

    def test_a_collector_that_throws_is_logged_once_and_skipped(self):
        app, _root = make_app(self)

        def boom():
            raise RuntimeError("sensor exploded")
        app.cpu.sample = boom
        util._logged_once.discard("collector:cpu")
        captured = io.StringIO()
        old = sys.stderr
        sys.stderr = captured
        try:
            for _ in range(5):
                app.tick(True)
        finally:
            sys.stderr = old
        self.assertEqual(captured.getvalue().count("sensor exploded"), 1)
        snap = json.loads(app.snapshot_json())
        self.assertIsNone(snap["cpu"]["pct"])
        self.assertEqual(snap["mem"]["pct"], 25.0)              # everything else carries on

    def test_events_from_the_first_run_and_no_repeat_after_a_restart(self):
        root = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        settings = config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root, set())
        watch = make_watch()

        def boot(app):
            from nadi import events
            for ev in events.boot_events(store, app.boot_id, app.host.get("boot_ts"), 1797222662.0):
                store.add_event(ev["ts"], ev["level"], ev["kind"], ev["title"], ev["detail"])
            return store.recent_events(40)

        first = app_module.App(settings, watch, store, Root(root))
        got = boot(first)
        self.assertEqual([(e["kind"], e["title"]) for e in got], [("nadi", "Nadi is watching"), ("boot", "Woke up")])
        self.assertEqual(got[1]["ts"], 1796800000.0)
        second = app_module.App(settings, watch, store, Root(root))       # Nadi restarted, same boot
        self.assertEqual(len(boot(second)), 2)
        write(root, "/proc/sys/kernel/random/boot_id", "another-boot\n")
        third = app_module.App(settings, watch, store, Root(root))
        got = boot(third)
        self.assertEqual(sorted(e["title"] for e in got),
                         ["Nadi is watching", "Woke up", "Woke up after a restart"])

    def test_a_store_that_cannot_write_costs_the_history_not_the_live_readings(self):
        from test_store import BrokenStore
        root = copy_root(self)
        util._logged_once.add("history-read")                     # keep the test output quiet
        store = BrokenStore()
        self.addCleanup(store.close)
        store.break_it()                                          # full disk from the very start
        settings = config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root, set())
        watch = make_watch()
        old, sys.stderr = sys.stderr, io.StringIO()
        try:
            app = app_module.App(settings, watch, store, Root(root))
            app.net.ip_lookup = lambda name: "192.168.1.20"
            app.disk.statvfs = lambda mount: Stat(f_blocks=1000, f_bfree=800, f_bavail=700, f_frsize=4096)
            app.stop.set()                                        # start() then does everything but the loops
            app.start()                                           # used to raise: Nadi could not come up
            write(root, "/sys/class/power_supply/ADP1/online", "0\n")
            write(root, "/sys/class/power_supply/ucsi-source-psy-USBC000:001/online", "0\n")
            write(root, "/sys/class/power_supply/BAT0/status", "Discharging\n")
            app.slow_ready.set()
            for _ in range(40):                                   # more than a minute of history, an event too
                app.tick(True)
            app.shutdown()
        finally:
            sys.stderr = old
        self.assertTrue(app.health()["ok"])
        snap = json.loads(app.snapshot_json())
        self.assertEqual(snap["mem"]["pct"], 25.0)
        self.assertEqual(snap["verdict"]["issues"][0]["title"], "Running on battery")
        self.assertEqual(len(app.history.ring), 40)
        for name in ("live", "1h", "24h", "30d"):
            self.assertEqual(json.loads(app.history_json(name))["range"], name)

    def test_an_issue_keeps_its_since_time_across_a_restart_of_nadi(self):
        root = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        settings = config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root, set())
        watch = make_watch()

        def start():
            app = app_module.App(settings, watch, store, Root(root))
            app.net.ip_lookup = lambda name: "192.168.1.20"
            app.disk.statvfs = lambda mount: Stat(f_blocks=1000, f_bfree=800, f_bavail=700, f_frsize=4096)
            app.slow_ready.set()
            return app

        def battery_issue(app):
            return next(i for i in app.snapshot()["verdict"]["issues"] if i["key"] == "power.battery")

        write(root, "/sys/class/power_supply/ADP1/online", "0\n")
        write(root, "/sys/class/power_supply/ucsi-source-psy-USBC000:001/online", "0\n")
        write(root, "/sys/class/power_supply/BAT0/status", "Discharging\n")
        first = start()
        first.tick(True)
        since = battery_issue(first)["since"]
        first.rule_state["since"]["power.battery"] = since - 3600        # as if it began an hour ago
        first.tracker.dirty = True
        first.shutdown()

        second = start()                                                  # a deploy, or the weekly reboot
        second.tick(True)
        self.assertEqual(battery_issue(second)["since"], since - 3600)    # used to say "since the restart"
        self.assertEqual([e["title"] for e in store.recent_events()].count("Running on battery"), 1)
        # Fixed while Nadi keeps running: gone, and a later one starts its own clock.
        write(root, "/sys/class/power_supply/ADP1/online", "1\n")
        write(root, "/sys/class/power_supply/BAT0/status", "Full\n")
        second.tick(True)
        self.assertNotIn("power.battery", second.rule_state["since"])
        second.shutdown()

        # After a long silence (Nadi was off for more than a few minutes) old times are not trusted.
        write(root, "/sys/class/power_supply/ADP1/online", "0\n")
        write(root, "/sys/class/power_supply/BAT0/status", "Discharging\n")
        third = start()
        third.tick(True)
        third.rule_state["since"]["power.battery"] = 1000.0
        third.tracker.dirty = True
        third.shutdown()
        store.set("last_seen", battery_issue(third)["since"] - 7200)      # last seen two hours ago
        fourth = start()
        fourth.tick(True)
        self.assertGreater(battery_issue(fourth)["since"], 1000.0)


class OtherMachinesTests(unittest.TestCase):
    """Nadi grew up on one laptop. A machine that lacks what that laptop had must still get a
    sensible page: nulls and empty lists where there is nothing to read, and no false alarm."""

    def test_the_settings_file_can_name_the_server(self):
        root = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        settings = config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root, set(), name="Homelab")
        app = app_module.App(settings, make_watch(), store, Root(root))
        app.tick(True)
        self.assertEqual(app.snapshot()["host"]["name"], "Homelab")
        self.assertEqual(app.snapshot()["host"]["model"], "Laptop 15")       # the rest of `host` is as read

    def test_nothing_configured_watches_ssh_only(self):
        root = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        settings, watch = config.load({"NADI_ROOT": root})
        app = app_module.App(settings, watch, store, Root(root))
        app.net.ip_lookup = lambda name: "192.168.1.20"
        app.disk.statvfs = lambda mount: Stat(f_blocks=1000, f_bfree=800, f_bavail=700, f_frsize=4096)
        app.tick(True)
        app._task_doors()
        app.tick(True)
        snap = json.loads(app.snapshot_json())
        self.assertEqual(list(snap), SNAPSHOT_KEYS)
        self.assertEqual((snap["services"], snap["jobs"]), ([], []))
        self.assertEqual(snap["doors"], [{"key": "ssh", "label": "SSH", "what": "Terminal login", "ok": True,
                                          "detail": "Listening on port 22", "open": None}])
        self.assertEqual(snap["host"]["name"], "homelab")                    # the machine's own name
        self.assertEqual(snap["verdict"]["level"], "ok")

    def test_a_desktop_with_no_battery_no_fans_no_nvme(self):
        root = copy_root(self)
        shutil.rmtree(os.path.join(root, "sys/class/power_supply"))
        shutil.rmtree(os.path.join(root, "sys/class/nvme"))
        for chip in ("hwmon0", "hwmon2", "hwmon3", "hwmon5", "hwmon7"):      # charger, battery, SSD, fans, Wi-Fi chip
            shutil.rmtree(os.path.join(root, "sys/class/hwmon", chip))
        app, _ = make_app(self, root)
        app.slow_ready.set()
        for _ in range(4):
            app.tick(True)
        snap = json.loads(app.snapshot_json())
        self.assertEqual(list(snap), SNAPSHOT_KEYS)
        self.assertEqual(snap["battery"], {
            "present": False, "pct": None, "status": None, "on_ac": None, "health_pct": None, "cycles": None,
            "energy_now_wh": None, "energy_full_wh": None, "design_wh": None, "voltage_v": None, "power_w": None,
            "time_left_s": None, "charger": {"online": None, "kind": None, "max_w": None}})
        self.assertEqual(snap["temps"]["fans"], [])
        self.assertEqual([s["key"] for s in snap["temps"]["sensors"]], ["cpu", "board"])
        self.assertEqual(snap["nvme"], {"model": None, "temp_c": None, "warn_c": None, "crit_c": None})
        self.assertEqual(snap["verdict"]["level"], "ok")
        self.assertEqual(snap["verdict"]["summary"], "Cool at 58 \u00b0C, a quarter of memory in use.")
        last = {name: values[-1] for name, values in json.loads(app.history_json("live"))["series"].items()}
        self.assertEqual((last["batt_pct"], last["fan_rpm"], last["ssd_c"]), (None, None, None))
        self.assertEqual(last["temp_c"], 58.0)

    def test_a_wired_machine_has_no_wifi_section_and_an_open_home_network_door(self):
        root = copy_root(self)
        shutil.rmtree(os.path.join(root, "sys/class/net/wlan0"))
        os.remove(os.path.join(root, "proc/net/wireless"))
        os.makedirs(os.path.join(root, "sys/class/net/enp3s0"))
        write(root, "/proc/net/route",
              "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
              "enp3s0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n")
        write(root, "/proc/net/dev", "Inter-|   Receive  |  Transmit\n face |bytes  |bytes\n"
              "enp3s0: 7000 10 0 0 0 0 0 0 3000 10 0 0 0 0 0 0\n")
        app, _ = make_app(self, root)
        app.tick(True)
        app._put("ping", {"gateway_ms": 0.4, "internet_ms": 9.0, "internet_ok": True})
        app._task_doors()
        snap = json.loads(app.snapshot_json())
        self.assertEqual((snap["net"]["iface"], snap["net"]["ip"]), ("enp3s0", "192.168.1.20"))
        self.assertEqual((snap["net"]["rx_total"], snap["net"]["tx_total"]), (7000, 3000))
        self.assertIsNone(snap["net"]["wifi"])
        lan = next(d for d in snap["doors"] if d["key"] == "lan")
        self.assertEqual((lan["ok"], lan["detail"]), (True, "On the home network as 192.168.1.20"))
        self.assertEqual(app.net.gateway, "192.168.1.1")

    def test_no_tailscale_no_systemd_no_apt_means_unknown_not_broken(self):
        from nadi import slow
        self.addCleanup(setattr, slow, "run", slow.run)
        self.addCleanup(setattr, slow, "APT_CHECK", slow.APT_CHECK)
        slow.run = lambda argv, timeout: None                 # what run() gives when the program is not installed
        slow.APT_CHECK = "/nonexistent/apt-check"
        self.addCleanup(setattr, slow, "probe", slow.probe)
        slow.probe = lambda url, expect, timeout=3: True
        app, root = make_app(self)
        os.remove(os.path.join(root, "var/lib/apt/periodic/unattended-upgrades-stamp"))
        app.slow_ready.set()
        app.tick(True)
        app._put("ping", {"gateway_ms": 0.4, "internet_ms": 9.0, "internet_ok": True})
        for _ in range(4):                                    # more rounds than any "give up after three misses"
            for task in (app._task_tailscale, app._task_services, app._task_doors, app._task_jobs,
                         app._task_updates, app._task_folders):
                task()
            app.tick(True)
        snap = json.loads(app.snapshot_json())
        self.assertEqual(snap["net"]["tailscale"], {"state": None, "ip": None, "name": None, "peers": []})
        doors = {d["key"]: (d["ok"], d["detail"]) for d in snap["doors"]}
        self.assertEqual(doors["tailscale"], (None, None))    # not known: no alarm, and no false "open" either
        self.assertEqual(doors["ssh"], (True, "Listening on port 22"))       # read from /proc, no program needed
        units = [s for s in snap["services"] if s["scope"] != "probe"]
        self.assertEqual([(s["state"], s["ok"]) for s in units], [(None, None)] * len(units))
        self.assertEqual([(j["last_ts"], j["last_ok"], j["next_ts"]) for j in snap["jobs"]], [(None, None, None)] * 3)
        self.assertEqual(snap["updates"], {"pending": None, "security": None, "reboot_required": False,
                                           "last_run_ts": None})
        self.assertEqual(snap["folders"]["items"], [])
        self.assertEqual(snap["verdict"]["level"], "ok")
        self.assertEqual(app.events, [])


class BatteryCadenceTests(unittest.TestCase):
    def test_plugged_in_it_is_read_every_third_full_tick(self):
        app, root = make_app(self)
        app.tick(True)
        self.assertEqual(app.snapshot()["battery"]["pct"], 100)
        write(root, "/sys/class/power_supply/BAT0/capacity", "99\n")
        app.tick(True)
        app.tick(True)
        self.assertEqual(app.snapshot()["battery"]["pct"], 100)     # not looked at yet
        app.tick(True)
        self.assertEqual(app.snapshot()["battery"]["pct"], 99)

    def test_pulling_the_plug_is_seen_on_the_next_full_tick(self):
        app, root = make_app(self)
        app.tick(True)
        self.assertIs(app.snapshot()["battery"]["on_ac"], True)
        write(root, "/sys/class/power_supply/ADP1/online", "0\n")
        write(root, "/sys/class/power_supply/ucsi-source-psy-USBC000:001/online", "0\n")
        write(root, "/sys/class/power_supply/BAT0/status", "Discharging\n")
        write(root, "/sys/class/power_supply/BAT0/capacity", "97\n")
        app.tick(False)
        self.assertIs(app.snapshot()["battery"]["on_ac"], True)     # quick ticks don't look
        app.tick(True)
        snap = app.snapshot()
        self.assertIs(snap["battery"]["on_ac"], False)
        self.assertEqual(snap["verdict"]["level"], "warn")
        self.assertEqual(snap["verdict"]["issues"][0]["title"], "Running on battery")
        # On battery every full tick reads it, so the level stays current.
        write(root, "/sys/class/power_supply/BAT0/capacity", "96\n")
        app.tick(True)
        self.assertEqual(app.snapshot()["battery"]["pct"], 96)
        # Plug back in: seen at once too.
        write(root, "/sys/class/power_supply/ADP1/online", "1\n")
        write(root, "/sys/class/power_supply/BAT0/status", "Charging\n")
        app.tick(True)
        snap = app.snapshot()
        self.assertIs(snap["battery"]["on_ac"], True)
        self.assertEqual(snap["verdict"]["level"], "ok")
        self.assertEqual(snap["verdict"]["summary"],
                         "Cool at 58 \u00b0C, a quarter of memory in use, plugged in and charging (96%).")


class DoorTests(unittest.TestCase):
    def test_doors_from_what_is_known(self):
        app, _root = make_app(self)
        app.tick(True)
        app.net.gateway = "192.168.1.1"
        app._put("tailscale", {"state": "Running", "ip": "100.64.0.10", "name": "x", "peers": []})
        app._put("ping", {"gateway_ms": 2.5, "internet_ms": 14.0, "internet_ok": True})
        app._put("wifi", {"ssid": "Home Wi-Fi"})
        app._task_doors()
        doors = {d["key"]: d for d in app.snapshot()["doors"]}
        self.assertEqual(doors["ssh"], {"key": "ssh", "label": "SSH", "what": "Terminal login",
                                        "ok": True, "detail": "Listening on port 22", "open": None})
        self.assertEqual((doors["cockpit"]["ok"], doors["cockpit"]["detail"]), (True, "Listening on port 9090"))
        self.assertEqual((doors["tailscale"]["ok"], doors["tailscale"]["detail"]), (True, "Connected as 100.64.0.10"))
        self.assertEqual((doors["lan"]["ok"], doors["lan"]["detail"]), (True, "On Home Wi-Fi as 192.168.1.20"))

    def test_closed_doors(self):
        app, root = make_app(self)
        write(root, "/proc/net/tcp", "header\n")
        write(root, "/proc/net/tcp6", "header\n")
        app.tick(True)
        app.net.gateway = "192.168.1.1"
        app._put("tailscale", {"state": "Stopped", "ip": None, "name": None, "peers": []})
        app._put("ping", {"gateway_ms": None, "internet_ms": None, "internet_ok": False})
        app._task_doors()
        doors = {d["key"]: d for d in app.snapshot()["doors"]}
        self.assertEqual((doors["ssh"]["ok"], doors["ssh"]["detail"]), (False, "Nothing is listening on port 22"))
        self.assertIs(doors["cockpit"]["ok"], False)
        self.assertEqual((doors["tailscale"]["ok"], doors["tailscale"]["detail"]), (False, "Tailscale is not connected"))
        self.assertIsNone(doors["lan"]["ok"])                   # one lost ping is not yet a closed door
        app._task_doors()
        doors = {d["key"]: d for d in app.snapshot()["doors"]}
        self.assertEqual((doors["lan"]["ok"], doors["lan"]["detail"]), (False, "The home router is not answering"))
        app.tick(True)
        verdict = app.snapshot()["verdict"]
        self.assertEqual(verdict["level"], "crit")
        self.assertEqual(verdict["headline"], "In distress")
        self.assertEqual([i["key"] for i in verdict["issues"]][:4],
                         ["door.cockpit", "door.lan", "door.ssh", "door.tailscale"])


class ShareTests(unittest.TestCase):
    SHARE = {"key": "photo-drive", "label": "Photo drive", "what": "8 TB of photos, read-only", "share": "Family photos",
             "host": "homeserver.example.ts.net", "address": "100.101.102.103", "user": "sam", "path": "/mnt/my photos"}
    CLOSED = "Nothing is listening on port 445"
    GONE = "The drive is not connected to the server"

    def setUp(self):
        self.root = copy_root(self)
        self.put(open_port=True, drive=True)

    def put(self, open_port=None, drive=None):
        if open_port is not None:
            line = "   0: 00000000:%s 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 900 1\n"
            ports = ("0016", "2382", "01BD") if open_port else ("0016", "2382")        # 22, 9090 and Samba's 445
            write(self.root, "/proc/net/tcp", "header\n" + "".join(line % p for p in ports))
            write(self.root, "/proc/net/tcp6", "header\n")
        if drive is not None:
            write(self.root, "/proc/mounts", "/dev/nvme0n1p2 / ext4 rw 0 0\n"
                  + ("/dev/sdb1 /mnt/my\\040photos fuseblk ro 0 0\n" if drive else ""))

    def make(self, *shares):
        app, _root = make_app(self, self.root)
        watch = dict(app.watch, shares=config.check_watch({"shares": [dict(s) for s in shares]})["shares"])
        app = app_module.App(app.settings, watch, app.store, Root(self.root))
        app.net.ip_lookup = lambda name: "192.168.1.20"
        app.disk.statvfs = lambda mount: Stat(f_blocks=1000, f_bfree=800, f_bavail=700, f_frsize=4096)
        app.slow_ready.set()
        app.tick(True)
        return app

    def state(self, app):
        return [(s["ok"], s["detail"]) for s in app.snapshot()["shares"]]

    def test_the_shape_before_and_after_the_first_look(self):
        app = self.make(self.SHARE)
        want = {"key": "photo-drive", "label": "Photo drive", "what": "8 TB of photos, read-only", "ok": None,
                "detail": None, "user": "sam", "share": "Family photos", "host": "homeserver.example.ts.net",
                "address": "100.101.102.103",
                "links": {"computer": "smb://sam@homeserver.example.ts.net/Family%20photos",
                          "phone": "smb://100.101.102.103"}}
        self.assertEqual(json.loads(app.snapshot_json())["shares"], [want])
        self.assertIsNone(app._task_doors())
        self.assertEqual(json.loads(app.snapshot_json())["shares"], [dict(want, ok=True, detail="Ready")])

    def test_what_can_be_missing(self):
        bare = {k: self.SHARE[k] for k in ("label", "share", "host")}
        shares = [self.SHARE, dict(bare, key="no-path"), dict(bare, key="other-port", port=1445)]
        for open_port, drive, want in (
                (True, True, [(True, "Ready"), (True, "Ready")]),
                (True, False, [(False, self.GONE), (True, "Ready")]),
                (False, True, [(False, self.CLOSED), (False, self.CLOSED)]),
                (False, False, [(False, self.CLOSED), (False, self.CLOSED)])):
            self.put(open_port, drive)
            app = self.make(*shares)                                      # bad from the first look: shown at once
            app._task_doors()
            self.assertEqual(self.state(app), want + [(False, "Nothing is listening on port 1445")], (open_port, drive))

    def test_what_cannot_be_read_is_not_known(self):
        app = self.make(self.SHARE, dict(self.SHARE, key="no-path", path="/"))
        os.remove(os.path.join(self.root, "proc/mounts"))
        app._task_doors()
        self.assertEqual(self.state(app), [(None, None)] * 2)
        self.put(drive=True)
        os.remove(os.path.join(self.root, "proc/net/tcp"))
        os.remove(os.path.join(self.root, "proc/net/tcp6"))
        app._task_doors()
        self.assertEqual(self.state(app), [(None, None)] * 2)
        self.put(drive=False)                                             # one half is known to be missing: enough
        app._task_doors()
        self.assertEqual(self.state(app)[0], (False, self.GONE))

    def test_no_shares_means_nothing_is_read_for_them(self):
        app = self.make()
        real = app_module.collect.read_mount_points
        self.addCleanup(setattr, app_module.collect, "read_mount_points", real)
        app_module.collect.read_mount_points = lambda root: self.fail("nobody asked for the mounts")
        app._task_doors()
        self.assertEqual(app.snapshot()["shares"], [])

    def test_one_bad_reading_is_looked_at_again_and_the_issue_comes_and_goes(self):
        app = self.make(self.SHARE)

        def look():
            asked = app._task_doors()
            app.tick(True)
            found = [i for i in app.snapshot()["verdict"]["issues"] if i["key"].startswith("share.")]
            return asked, self.state(app)[0], found

        def logged():
            return [(e["level"], e["title"], e["detail"]) for e in app.events if e["kind"] == "share"]

        self.assertEqual(look(), (None, (True, "Ready"), []))
        self.put(drive=False)
        self.assertEqual(look(), (app_module.RECHECK_S, (True, "Ready"), []))      # a blip shows nothing
        self.put(drive=True)
        self.assertEqual(look(), (None, (True, "Ready"), []))
        self.put(drive=False)
        self.assertEqual(look(), (app_module.RECHECK_S, (True, "Ready"), []))
        asked, state, found = look()                                               # still gone: believed
        self.assertEqual((asked, state), (None, (False, self.GONE)))
        self.assertEqual([(i["key"], i["level"], i["title"], i["detail"]) for i in found],
                         [("share.photo-drive", "warn", "Photo drive cannot be opened", self.GONE)])
        self.assertEqual(logged(), [("warn", "Photo drive cannot be opened", self.GONE + ".")])
        self.put(drive=True)
        self.assertEqual(look(), (None, (True, "Ready"), []))                      # good news needs no second look
        self.assertEqual(sorted(logged()), [
            ("good", "Photo drive can be opened again", "This network folder is ready again."),
            ("warn", "Photo drive cannot be opened", self.GONE + ".")])


class SecondLookTests(unittest.TestCase):
    """One bad reading right after a good one (a restart during an update) is looked at again first."""

    RUNNING = {"state": "Running", "ip": "100.64.0.10", "name": "x", "peers": []}
    STARTING = {"state": "Starting", "ip": None, "name": None, "peers": []}

    def setUp(self):
        from nadi import slow
        self.app, self.root = make_app(self)
        self.answers = {"probe": True, "tailscale": self.RUNNING, "states": {}}
        for name in ("probe", "systemctl_show", "tailscale_status"):
            self.addCleanup(setattr, slow, name, getattr(slow, name))
        slow.probe = lambda url, expect, timeout=3: self.answers["probe"]
        slow.systemctl_show = lambda units, user: {
            u: {"Id": u, "LoadState": "loaded", "ActiveState": self.answers["states"].get(u, "active")} for u in units}
        slow.tailscale_status = lambda: self.answers["tailscale"]
        self.app.tick(True)
        self.app.slow_ready.set()

    def check(self):
        """One round of the three checks; returns what each asked for (None, or seconds to an early second look)."""
        app = self.app
        asked = (app._task_tailscale(), app._task_services(), app._task_doors())
        app.tick(True)
        return asked

    def seen(self):
        snap = self.app.snapshot()
        return ({s["key"]: s["ok"] for s in snap["services"]}, {d["key"]: d["ok"] for d in snap["doors"]},
                [i["key"] for i in snap["verdict"]["issues"] if i["key"] != "door.lan"],
                [e["title"] for e in self.app.events
                 if e["kind"] in ("service", "door") and "Home network" not in e["title"]])

    def test_a_blip_of_one_check_is_not_an_alarm(self):
        self.assertEqual(self.check(), (None, None, None))
        self.answers.update(probe=False, tailscale=self.STARTING, states={"media-server.service": "inactive"})
        write(self.root, "/proc/net/tcp", "header\n")
        write(self.root, "/proc/net/tcp6", "header\n")
        self.assertEqual(self.check(), (app_module.RECHECK_S,) * 3)       # each asks for a second look in 10 s
        services, doors, issues, logged = self.seen()
        self.assertTrue(services["notes-sync"] and services["media-server"] and doors["ssh"] and doors["tailscale"])
        self.assertEqual((issues, logged), ([], []))
        # The second look finds everything back: nothing was ever shown or logged.
        self.answers.update(probe=True, tailscale=self.RUNNING, states={})
        os.remove(os.path.join(self.root, "proc/net/tcp"))
        os.remove(os.path.join(self.root, "proc/net/tcp6"))
        shutil.copytree(os.path.join(FIXTURE_ROOT, "proc/net"), os.path.join(self.root, "proc/net"), dirs_exist_ok=True)
        self.assertEqual(self.check(), (None, None, None))
        self.assertEqual(self.seen()[2:], ([], []))
        self.assertIsNone(self.app.snapshot()["services"][2]["since"])    # the probe never "changed"

    def test_a_second_bad_reading_is_believed(self):
        self.check()
        self.answers.update(probe=False, tailscale=self.STARTING, states={"media-server.service": "failed"})
        write(self.root, "/proc/net/tcp", "header\n")
        write(self.root, "/proc/net/tcp6", "header\n")
        self.assertEqual(self.check(), (app_module.RECHECK_S,) * 3)
        self.assertEqual(self.check(), (None, None, None))                # 10 s later: still bad, so it is real
        self.check()                                                      # (the door reads Tailscale's state a round later)
        services, doors, issues, logged = self.seen()
        self.assertEqual((services["notes-sync"], services["media-server"], doors["ssh"], doors["tailscale"]),
                         (False, False, False, False))
        self.assertEqual(sorted(issues), ["door.cockpit", "door.ssh", "door.tailscale",
                                          "service.media-server", "service.notes-sync"])
        self.assertEqual(sorted(logged), ["Cockpit is closed", "Media server stopped", "Notes sync stopped",
                                          "SSH is closed", "Tailscale is closed"])
        # Back again: shown at once, no second look for good news.
        self.answers.update(probe=True, tailscale=self.RUNNING, states={})
        self.assertEqual(self.check()[:2], (None, None))
        self.assertTrue(self.seen()[0]["notes-sync"])

    def test_bad_from_the_very_first_reading_is_shown_at_once(self):
        app, _root = make_app(self)                                       # a fresh start: nothing known yet
        self.answers.update(probe=False, tailscale=self.STARTING, states={"media-server.service": "failed"})
        self.assertEqual((app._task_tailscale(), app._task_services()), (None, None))
        services = {s["key"]: s["ok"] for s in app.snapshot()["services"]}
        self.assertEqual((services["notes-sync"], services["media-server"]), (False, False))
        self.assertEqual(app.snapshot()["net"]["tailscale"]["state"], "Starting")

    def test_the_worker_runs_a_task_again_early_when_it_asks(self):
        import time as time_module
        app = self.app

        def asks():
            app.stop.set()                                                # one pass, then the loop ends
            return app_module.RECHECK_S

        def does_not():
            return None
        tasks = [app_module.Task("a", 30, asks), app_module.Task("b", 30, does_not), app_module.Task("c", 5, lambda: 10)]
        tasks.reverse()                                                   # "asks" last: it stops the loop
        app._work_loop(tasks, None)
        left = {t.name: t.next_at - time_module.monotonic() for t in tasks}
        self.assertTrue(9 < left["a"] <= 10, left)
        self.assertTrue(29 < left["b"] <= 30, left)
        self.assertTrue(4 < left["c"] <= 5, left)                         # never later than its own rhythm


if __name__ == "__main__":
    unittest.main()
