import unittest

from nadi import slow

SHOW = """Id=docker.service
LoadState=loaded
ActiveState=active
SubState=running
ActiveEnterTimestamp=@1797218812
StateChangeTimestamp=@1797218812
Result=success
ExecMainExitTimestamp=
ExecMainStatus=0
MemoryCurrent=43331584
Restart=always
NRestarts=0

Id=ufw.service
LoadState=loaded
ActiveState=active
SubState=exited
ActiveEnterTimestamp=@1796800006
Result=success
ExecMainExitTimestamp=@1796800006
ExecMainStatus=0
MemoryCurrent=[not set]
Restart=no
NRestarts=0

Id=broken.service
LoadState=loaded
ActiveState=failed
SubState=failed
ActiveEnterTimestamp=@1797000000
StateChangeTimestamp=@1797100000
Result=exit-code
ExecMainStatus=1
MemoryCurrent=[not set]
Restart=on-failure
NRestarts=5

Id=gone.service
LoadState=not-found
ActiveState=inactive
SubState=dead
ActiveEnterTimestamp=
Result=success
MemoryCurrent=[not set]
Restart=no
NRestarts=0
"""

SPEC = {"key": "docker", "unit": "docker.service", "scope": "system", "label": "Docker", "what": "Runs things"}


class SystemdTests(unittest.TestCase):
    def test_parse_show_splits_units(self):
        units = slow.parse_show(SHOW)
        self.assertEqual(sorted(units), ["broken.service", "docker.service", "gone.service", "ufw.service"])
        self.assertEqual(units["docker.service"]["MemoryCurrent"], "43331584")
        self.assertEqual(slow.parse_show(""), {})

    def test_unix_ts(self):
        self.assertEqual(slow.unix_ts("@1797148904"), 1797148904.0)
        self.assertIsNone(slow.unix_ts(""))
        self.assertIsNone(slow.unix_ts(None))
        self.assertIsNone(slow.unix_ts("Sun 2026-12-13 22:26:52 UTC"))
        self.assertIsNone(slow.unix_ts("@0"))

    def test_service_states(self):
        units = slow.parse_show(SHOW)
        ok = slow.service_from_props(SPEC, units["docker.service"])
        self.assertEqual(ok, {"key": "docker", "label": "Docker", "what": "Runs things", "scope": "system",
                              "unit": "docker.service",
                              "state": "active", "ok": True, "since": 1797218812.0, "mem": 43331584,
                              "auto_restart": True, "restarts": 0, "stopped_by": None, "can": [],
                              "found": False, "first_seen": None, "new": False, "open": None})
        ufw = slow.service_from_props(SPEC, units["ufw.service"])
        self.assertTrue(ufw["ok"])
        self.assertIsNone(ufw["mem"])                       # "[not set]"
        bad = slow.service_from_props(SPEC, units["broken.service"])
        self.assertEqual((bad["state"], bad["ok"], bad["since"]), ("failed", False, 1797100000.0))
        gone = slow.service_from_props(SPEC, units["gone.service"])
        self.assertEqual((gone["state"], gone["ok"]), ("missing", False))
        unknown = slow.service_from_props(SPEC, None)
        self.assertEqual((unknown["state"], unknown["ok"]), (None, None))

    def test_whether_systemd_starts_it_again(self):
        units = slow.parse_show(SHOW)
        found = {name: slow.service_from_props(SPEC, props) for name, props in units.items()}
        self.assertEqual((found["docker.service"]["auto_restart"], found["docker.service"]["restarts"]), (True, 0))
        self.assertEqual((found["ufw.service"]["auto_restart"], found["ufw.service"]["restarts"]), (False, 0))
        # It crashed, systemd started it again five times, and then gave up.
        self.assertEqual((found["broken.service"]["auto_restart"], found["broken.service"]["restarts"]), (True, 5))
        # A unit that is not there has nothing to start again, whatever systemd prints for it.
        self.assertEqual((found["gone.service"]["auto_restart"], found["gone.service"]["restarts"]), (None, None))
        unknown = slow.service_from_props(SPEC, None)           # systemctl did not answer
        self.assertEqual((unknown["auto_restart"], unknown["restarts"]), (None, None))

    def test_every_restart_setting(self):
        for setting, expected in (("always", True), ("on-failure", True), ("no", False),
                                  # These bring it back after some endings and not after others: not a yes or a no.
                                  ("on-success", None), ("on-abnormal", None), ("on-abort", None),
                                  ("on-watchdog", None), ("", None), ("something-new", None)):
            self.assertIs(slow.auto_restart({"LoadState": "loaded", "Restart": setting}), expected, setting)
        self.assertIsNone(slow.auto_restart({"LoadState": "loaded"}))            # an old systemd without the property
        self.assertIsNone(slow.auto_restart({}))
        self.assertIsNone(slow.auto_restart(None))

    def test_the_restart_count_is_a_plain_number_or_nothing(self):
        for text, expected in (("0", 0), ("5", 5), ("1203", 1203), ("", None), ("[not set]", None), ("-1", None),
                               ("5.5", None), ("1e3", None), ("٣", None), ("9" * 30, None)):
            self.assertEqual(slow.restart_count({"LoadState": "loaded", "NRestarts": text}), expected, text)
        self.assertIsNone(slow.restart_count({"LoadState": "loaded"}))
        self.assertIsNone(slow.restart_count({"LoadState": "not-found", "NRestarts": "3"}))
        self.assertIsNone(slow.restart_count(None))

    def test_the_restart_settings_ride_along_in_the_one_call(self):
        calls = []

        def fake_run(argv, timeout):
            calls.append(argv)
            return (0, SHOW, "")

        self.addCleanup(setattr, slow, "run", slow.run)
        slow.run = fake_run
        units = slow.systemctl_show(["docker.service", "broken.service"], user=True)
        self.assertEqual(len(calls), 1)                         # no second program run for the new readings
        argv = calls[0]
        self.assertEqual(argv[:2], ["systemctl", "--user"])
        self.assertEqual(argv[-2:], ["docker.service", "broken.service"])
        props = argv[argv.index("-p") + 1].split(",")
        self.assertIn("Restart", props)
        self.assertIn("NRestarts", props)
        self.assertEqual(len(props), len(set(props)))
        self.assertEqual(units["broken.service"]["Restart"], "on-failure")
        self.assertEqual(slow.systemctl_show([], user=False), {})
        self.assertEqual(len(calls), 1)                         # nothing to ask: nothing is run

    def test_failed_list(self):
        text = "foo.service loaded failed failed Foo thing\n● bar.timer loaded failed failed Bar\n\n"
        self.assertEqual(slow.parse_failed(text), ["foo.service", "bar.timer"])
        self.assertEqual(slow.parse_failed(""), [])


JOB = {"key": "backup", "unit": "backup", "scope": "system", "label": "Nightly backup", "what": "x"}
TIMER = {"NextElapseUSecRealtime": "@1797235256", "LastTriggerUSec": "@1797148904"}


class JobTests(unittest.TestCase):
    def test_finished_well(self):
        service = {"ActiveState": "inactive", "Result": "success", "ExecMainStatus": "0",
                   "ExecMainExitTimestamp": "@1797148979"}
        job = slow.job_from_props(JOB, TIMER, service)
        self.assertEqual(job, {"key": "backup", "label": "Nightly backup", "what": "x", "scope": "system",
                               "last_ts": 1797148979.0, "last_ok": True, "next_ts": 1797235256.0,
                               "running": False})

    def test_failed(self):
        service = {"ActiveState": "failed", "Result": "exit-code", "ExecMainStatus": "1",
                   "ExecMainExitTimestamp": "@1797148979"}
        job = slow.job_from_props(JOB, TIMER, service)
        self.assertEqual((job["last_ts"], job["last_ok"]), (1797148979.0, False))

    def test_never_ran(self):
        job = slow.job_from_props(JOB, {"NextElapseUSecRealtime": "@1797235256", "LastTriggerUSec": ""},
                                  {"ActiveState": "inactive", "Result": "success", "ExecMainExitTimestamp": ""})
        self.assertEqual((job["last_ts"], job["last_ok"], job["next_ts"]), (None, None, 1797235256.0))

    def test_after_a_reboot_systemd_forgot_the_result(self):
        service = {"ActiveState": "inactive", "Result": "success", "ExecMainExitTimestamp": ""}
        # Nothing remembered: we know when, not how it went.
        job = slow.job_from_props(JOB, TIMER, service)
        self.assertEqual((job["last_ts"], job["last_ok"]), (1797148904.0, None))
        # Remembered from before the reboot.
        job = slow.job_from_props(JOB, TIMER, service, known=[1797148979.0, True])
        self.assertEqual((job["last_ts"], job["last_ok"]), (1797148979.0, True))
        # Remembered, but it has run again since, while Nadi was not looking.
        newer = {"NextElapseUSecRealtime": "", "LastTriggerUSec": "@1797235300"}
        job = slow.job_from_props(JOB, newer, service, known=[1797148979.0, True])
        self.assertEqual((job["last_ts"], job["last_ok"]), (1797235300.0, None))

    def test_running_now_keeps_the_last_result(self):
        service = {"ActiveState": "activating", "Result": "success", "ExecMainExitTimestamp": ""}
        newer = {"NextElapseUSecRealtime": "", "LastTriggerUSec": "@1797235300"}
        job = slow.job_from_props(JOB, newer, service, known=[1797148979.0, False])
        self.assertEqual((job["last_ts"], job["last_ok"], job["running"]), (1797148979.0, False, True))
        job = slow.job_from_props(JOB, newer, service)
        self.assertEqual((job["last_ts"], job["last_ok"], job["running"]), (None, None, True))

    def test_missing_units(self):
        job = slow.job_from_props(JOB, None, None)
        self.assertEqual((job["last_ts"], job["last_ok"], job["next_ts"]), (None, None, None))


IW = """Connected to 02:00:00:aa:bb:cc (on wlp1s0)
\tSSID: Home Wi-Fi
\tfreq: 5785.0
\tRX: 48635386 bytes (81730 packets)
\tTX: 18849581 bytes (50901 packets)
\tsignal: -54 dBm
\trx bitrate: 1080.6 MBit/s 80MHz HE-MCS 10 HE-NSS 2 HE-GI 0 HE-DCM 0
\ttx bitrate: 720.6 MBit/s 80MHz HE-MCS 7 HE-NSS 2 HE-GI 0 HE-DCM 0
\tbss flags: short-slot-time
"""


class WifiAndPingTests(unittest.TestCase):
    def test_iw_link(self):
        self.assertEqual(slow.parse_iw_link(IW), {
            "ssid": "Home Wi-Fi", "band": "5 GHz", "freq_mhz": 5785, "signal_dbm": -54,
            "rx_mbps": 1080.6, "tx_mbps": 720.6})

    def test_iw_not_connected(self):
        out = slow.parse_iw_link("Not connected.\n")
        self.assertTrue(all(v is None for v in out.values()))

    def test_bands(self):
        self.assertEqual(slow.band_of(2437), "2.4 GHz")
        self.assertEqual(slow.band_of(5180), "5 GHz")
        self.assertEqual(slow.band_of(6115), "6 GHz")
        self.assertIsNone(slow.band_of(None))

    def test_ping(self):
        ok = ("PING 192.168.1.1 (192.168.1.1) 56(84) bytes of data.\n"
              "64 bytes from 192.168.1.1: icmp_seq=1 ttl=64 time=2.74 ms\n\n"
              "--- 192.168.1.1 ping statistics ---\n1 packets transmitted, 1 received, 0% packet loss, time 0ms\n")
        self.assertEqual(slow.parse_ping(ok), 2.7)
        lost = ("PING 10.255.255.1 (10.255.255.1) 56(84) bytes of data.\n\n--- 10.255.255.1 ping statistics ---\n"
                "1 packets transmitted, 0 received, 100% packet loss, time 0ms\n")
        self.assertIsNone(slow.parse_ping(lost))

    def test_ping_refuses_anything_but_an_address(self):
        self.assertIsNone(slow.ping("-f"))
        self.assertIsNone(slow.ping("example.com; rm -rf /"))

    def test_iw_refuses_odd_interface_names(self):
        self.assertIsNone(slow.iw_link("wlan0; reboot"))
        self.assertIsNone(slow.iw_link(None))


TAILSCALE = {
    "BackendState": "Running",
    "Self": {"HostName": "homelab", "DNSName": "homelab.example.ts.net.", "OS": "linux", "Online": True,
             "TailscaleIPs": ["100.64.0.10", "fd7a:115c:a1e0::10"]},
    "Peer": {
        "k1": {"HostName": "localhost", "DNSName": "iphone-12.example.ts.net.", "OS": "iOS", "Online": True,
               "LastSeen": "0001-01-01T00:00:00Z", "CurAddr": "", "Relay": "ams"},
        "k2": {"HostName": "Sam’s MacBook Pro", "DNSName": "sams-macbook-pro.example.ts.net.",
               "OS": "macOS", "Online": True, "LastSeen": "0001-01-01T00:00:00Z", "CurAddr": "192.168.1.30:41641"},
        "k3": {"HostName": "localhost", "DNSName": "ipad-air-wifi.example.ts.net.", "OS": "iOS",
               "Online": False, "LastSeen": "2026-12-14T00:54:53.1Z", "CurAddr": ""},
    },
}


class TailscaleTests(unittest.TestCase):
    def test_status(self):
        out = slow.parse_tailscale(TAILSCALE)
        self.assertEqual(out["state"], "Running")
        self.assertEqual(out["ip"], "100.64.0.10")
        self.assertEqual(out["name"], "homelab.example.ts.net")
        self.assertEqual(out["peers"], [
            {"name": "iPhone", "os": "iOS", "online": True, "direct": False, "last_seen": None},
            {"name": "Sam’s MacBook Pro", "os": "macOS", "online": True, "direct": True, "last_seen": None},
            {"name": "iPad", "os": "iPadOS", "online": False, "direct": False, "last_seen": 1797209693.0},
        ])

    def test_stopped_and_empty(self):
        out = slow.parse_tailscale({"BackendState": "Stopped"})
        self.assertEqual(out, {"state": "Stopped", "ip": None, "name": None, "peers": []})

    def test_two_phones_get_different_names(self):
        data = {"Peer": {"a": {"HostName": "localhost", "DNSName": "iphone-15.x.ts.net."},
                         "b": {"HostName": "localhost", "DNSName": "iphone-12.x.ts.net."}}}
        self.assertEqual(sorted(p["name"] for p in slow.parse_tailscale(data)["peers"]), ["iPhone", "iPhone 2"])

    def test_times(self):
        self.assertEqual(slow.iso_ts("2026-12-14T00:54:53.1Z"), 1797209693.0)
        self.assertEqual(slow.iso_ts("2026-12-14T01:54:53+01:00"), 1797209693.0)
        self.assertIsNone(slow.iso_ts("0001-01-01T00:00:00Z"))
        self.assertIsNone(slow.iso_ts("yesterday"))
        self.assertIsNone(slow.iso_ts(None))

    def test_names(self):
        self.assertEqual(slow.peer_name({"HostName": "localhost", "DNSName": "pixel-9.x.ts.net."}), "pixel 9")
        self.assertEqual(slow.peer_name({"HostName": "", "DNSName": ""}), "Unknown device")
        self.assertEqual(slow.peer_name({"HostName": "nas"}), "nas")


class FoldersAndUpdatesTests(unittest.TestCase):
    def test_du(self):
        text = ("3739123712\t/home/you/.cache\n5836525568\t/home/you/projects\n"
                "7254093824\t/home/you/photos\n4096\t/home/you/empty\n25451315200\t/home/you\n"
                "junk line\n")
        self.assertEqual(slow.parse_du(text, "/home/you", top=3), [
            {"path": "~/photos", "bytes": 7254093824},
            {"path": "~/projects", "bytes": 5836525568},
            {"path": "~/.cache", "bytes": 3739123712},
        ])
        self.assertEqual(slow.parse_du("", "/home/you"), [])

    def test_apt_check(self):
        self.assertEqual(slow.parse_apt_check("0;0"), (0, 0))
        self.assertEqual(slow.parse_apt_check("12;3\n"), (12, 3))
        self.assertIsNone(slow.parse_apt_check("E: something broke"))

    def test_a_program_that_is_not_there(self):
        self.assertIsNone(slow.run(["/nonexistent/nadi-test-program"], 2))

    def test_probe_of_a_closed_port_is_false(self):
        self.assertFalse(slow.probe("http://127.0.0.1:9/health", {"status": "healthy"}, timeout=1))
        self.assertFalse(slow.probe("file:///etc/passwd", None))


class JunkOutputTests(unittest.TestCase):
    """A tool that prints something odd must cost one reading, not a whole round of checks."""

    def test_odd_numbers_are_not_read_instead_of_raising(self):
        for text in ("time=. ms", "time=1.2.3 ms", "64 bytes from 1.1.1.1: time=nan ms", "time=inf ms"):
            self.assertIn(slow.parse_ping(text), (None, 1.2), text)
        self.assertEqual(slow.parse_ping("64 bytes from 192.168.1.1: icmp_seq=1 ttl=64 time=2.74 ms"), 2.7)
        self.assertEqual(slow.parse_ping("64 bytes from 192.168.1.1: icmp_seq=1 ttl=64 time<1 ms"), 1.0)
        self.assertEqual(slow.parse_ping("64 bytes from 192.168.1.1: icmp_seq=1 ttl=64 time=12 ms"), 12.0)
        out = slow.parse_iw_link("Connected to aa (on wlan0)\n\tSSID: x\n\tfreq: .\n\tsignal: - dBm\n"
                                 "\trx bitrate: . MBit/s\n\ttx bitrate: 1.2.3.4 MBit/s\n")
        self.assertEqual(out["ssid"], "x")
        self.assertIsNone(out["freq_mhz"])
        self.assertIsNone(out["rx_mbps"])
        self.assertEqual(slow.parse_iw_link("\tfreq: 5785\n")["freq_mhz"], 5785)
        self.assertEqual(slow.parse_iw_link("\tfreq: 5785.0\n")["band"], "5 GHz")

    def test_timestamps_are_always_finite(self):
        for text in ("@inf", "@nan", "@-inf", "@1e999", "@-5", "@"):
            self.assertIsNone(slow.unix_ts(text), text)

    def test_a_tailscale_answer_in_an_unknown_shape_counts_as_no_answer(self):
        real_run = slow.run
        self.addCleanup(setattr, slow, "run", real_run)
        for odd in ('{"Self": {"TailscaleIPs": [1, 2]}}', '{"Peer": [1, 2]}',
                    '{"Peer": {"a": {"HostName": 5, "OS": 3}}}', '{"Self": {"DNSName": 5}}'):
            slow.run = lambda argv, timeout, odd=odd: (0, odd, "")
            self.assertIsNone(slow.tailscale_status(), odd)          # used to raise, leaving a stale "Running"
        slow.run = lambda argv, timeout: (1, "", "failed to connect to local tailscaled")
        self.assertEqual(slow.tailscale_status()["state"], "Stopped")
        slow.run = lambda argv, timeout: (0, '{"BackendState": "Running", "Self": {"TailscaleIPs": ["100.1.2.3"]}}', "")
        self.assertEqual(slow.tailscale_status()["ip"], "100.1.2.3")


if __name__ == "__main__":
    unittest.main()
