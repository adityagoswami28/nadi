import os
import shutil
import unittest
from collections import namedtuple

from nadi import collect
from nadi.util import Root, parse_cpu_list, read_small, human_bytes, human_dur

from helpers import FIXTURE_ROOT, copy_root, write


class UtilTests(unittest.TestCase):
    def test_cpu_list(self):
        self.assertEqual(parse_cpu_list("0-3"), [0, 1, 2, 3])
        self.assertEqual(parse_cpu_list("0-1,8,10-11\n"), [0, 1, 8, 10, 11])
        self.assertEqual(parse_cpu_list(""), [])
        self.assertEqual(parse_cpu_list(None), [])
        self.assertEqual(parse_cpu_list("junk"), [])

    def test_missing_and_unreadable_files_are_none(self):
        root = Root(FIXTURE_ROOT)
        self.assertIsNone(root.text("/sys/nope"))
        self.assertIsNone(root.int("/sys/nope"))
        # Exists, opens, but reading fails (like the battery's power_now on some laptops).
        self.assertIsNone(read_small(root.p("/sys/class/power_supply/BAT0/power_now")))
        self.assertIsNone(root.int("/proc/sys/kernel/hostname"))   # not a number

    def test_wording(self):
        self.assertEqual(human_bytes(1932735283), "1.8 GB")
        self.assertEqual(human_bytes(421600804864), "393 GB")
        self.assertEqual(human_bytes(5 * 1024 * 1024), "5 MB")
        self.assertEqual(human_dur(10), "a few seconds")
        self.assertEqual(human_dur(180), "3 minutes")
        self.assertEqual(human_dur(7200), "2 hours")
        self.assertEqual(human_dur(3 * 86400), "3 days")


class CpuTests(unittest.TestCase):
    def test_parse_proc_stat(self):
        text = Root(FIXTURE_ROOT).all_text("/proc/stat")
        stat = collect.parse_proc_stat(text)
        self.assertEqual(sorted(k for k in stat if k != "cpu"), [0, 1, 2, 3])
        self.assertEqual(stat["cpu"], (1500, 9600))      # busy, total (idle + iowait are not busy)
        self.assertEqual(collect.parse_btime(text), 1796800000.0)

    def test_first_sample_has_no_percent_then_deltas(self):
        path = copy_root(self)
        cpu = collect.CpuCollector(Root(path))
        first = cpu.sample()
        self.assertIsNone(first["pct"])
        self.assertEqual(first["threads"], 4)
        self.assertEqual(first["cores"], 3)              # threads 0 and 1 share core 0
        self.assertEqual(first["mhz_max"], 4700)
        self.assertEqual(first["mhz_avg"], 1050)
        self.assertEqual(first["load"], [0.88, 0.36, 0.24])
        self.assertEqual([t["kind"] for t in first["per_thread"]], ["P", "P", "E", "E"])
        self.assertEqual(first["per_thread"][0]["mhz"], 2100)
        # 200 more ticks in total: 50 busy (all on cpu0), 150 idle.
        write(path, "/proc/stat",
              "cpu  1050 0 500 8150 100 0 0 0 0 0\n"
              "cpu0 450 0 200 1300 50 0 0 0 0 0\n"
              "cpu1 300 0 100 1600 25 0 0 0 0 0\n"
              "cpu2 200 0 100 2550 25 0 0 0 0 0\n"
              "cpu3 100 0 100 2700 0 0 0 0 0 0\n"
              "intr 1\nbtime 1796800000\n")
        second = cpu.sample()
        self.assertEqual(second["pct"], 25.0)
        self.assertEqual(second["per_thread"][0]["pct"], 100.0)
        self.assertEqual(second["per_thread"][1]["pct"], 0.0)

    def test_no_p_e_split_gives_null_kind(self):
        path = copy_root(self)
        shutil.rmtree(os.path.join(path, "sys/devices/cpu_core"))
        shutil.rmtree(os.path.join(path, "sys/devices/cpu_atom"))
        cpu = collect.CpuCollector(Root(path))
        self.assertEqual([t["kind"] for t in cpu.sample()["per_thread"]], [None] * 4)

    def test_empty_root_does_not_crash(self):
        cpu = collect.CpuCollector(Root(os.path.join(FIXTURE_ROOT, "nowhere")))
        out = cpu.sample()
        self.assertIsNone(out["pct"])
        self.assertEqual(out["per_thread"], [])


class MemTests(unittest.TestCase):
    def test_meminfo(self):
        mem = collect.read_mem(Root(FIXTURE_ROOT))
        kb = 1024
        self.assertEqual(mem["total"], 16000000 * kb)
        self.assertEqual(mem["available"], 12000000 * kb)
        self.assertEqual(mem["used"], 4000000 * kb)                 # total - available
        self.assertEqual(mem["cache"], (500000 + 7000000 + 900000) * kb)
        self.assertEqual(mem["free"], 2000000 * kb)
        self.assertEqual(mem["pct"], 25.0)
        self.assertEqual(mem["swap_used"], 1000000 * kb)
        self.assertEqual(mem["swap_pct"], 25.0)

    def test_garbage_gives_nulls(self):
        mem = collect.parse_meminfo("nonsense\n")
        self.assertIsNone(mem["total"])
        self.assertIsNone(mem["pct"])

    def test_no_swap_is_zero_percent(self):
        mem = collect.parse_meminfo("MemTotal: 100 kB\nMemAvailable: 50 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
        self.assertEqual(mem["swap_pct"], 0.0)


class TempsTests(unittest.TestCase):
    def test_sensors_by_chip_name(self):
        root = Root(FIXTURE_ROOT)
        temps = collect.TempsCollector(root, {0: "P", 8: "E", 9: "E"})
        out = temps.read(True)
        self.assertEqual(out["cpu_c"], 58.0)
        self.assertEqual(out["cpu_crit_c"], 100.0)
        self.assertEqual(out["sensors"], [
            {"key": "cpu", "label": "CPU", "c": 58.0, "crit_c": 100.0},
            {"key": "ssd", "label": "SSD", "c": 33.9, "crit_c": 83.9},
            {"key": "wifi", "label": "Wi-Fi chip", "c": 42.0, "crit_c": None},
            {"key": "board", "label": "Mainboard", "c": 44.0, "crit_c": None},
        ])
        self.assertEqual(out["cores"], [
            {"label": "Core 0", "kind": "P", "c": 40.0},
            {"label": "Core 8", "kind": "E", "c": 41.0},
            {"label": "Core 9", "kind": "E", "c": 43.0},
        ])
        self.assertEqual(out["fans"], [{"label": "Fan 1", "rpm": 3003}, {"label": "Fan 2", "rpm": 0}])
        self.assertEqual(temps.ssd, {"temp_c": 33.9, "warn_c": 78.9, "crit_c": 83.9})

    def test_quick_read_only_refreshes_the_cpu(self):
        path = copy_root(self)
        temps = collect.TempsCollector(Root(path))
        temps.read(True)
        write(path, "/sys/class/hwmon/hwmon6/temp1_input", "71000\n")
        write(path, "/sys/class/hwmon/hwmon5/fan1_input", "4100\n")
        quick = temps.read(False)
        self.assertEqual(quick["cpu_c"], 71.0)
        self.assertEqual(quick["sensors"][0]["c"], 71.0)
        self.assertEqual(quick["fans"][0]["rpm"], 3003)      # kept from the full read
        self.assertEqual(temps.read(True)["fans"][0]["rpm"], 4100)

    def test_chip_numbers_changing_between_boots(self):
        path = copy_root(self)
        temps = collect.TempsCollector(Root(path))
        self.assertEqual(temps.read(True)["cpu_c"], 58.0)
        os.rename(os.path.join(path, "sys/class/hwmon/hwmon6"), os.path.join(path, "sys/class/hwmon/hwmon9"))
        self.assertEqual(temps.read(True)["cpu_c"], 58.0)    # found again by name

    def test_an_amd_machine_without_fan_sensors(self):
        path = os.path.join(copy_root(self), "amd")
        write(path, "/sys/class/hwmon/hwmon0/name", "k10temp\n")
        write(path, "/sys/class/hwmon/hwmon0/temp1_input", "47250\n")
        write(path, "/sys/class/hwmon/hwmon0/temp1_label", "Tctl\n")
        out = collect.TempsCollector(Root(path)).read(True)
        self.assertEqual(out["cpu_c"], 47.3)
        self.assertIsNone(out["cpu_crit_c"])
        self.assertEqual(out["sensors"], [{"key": "cpu", "label": "CPU", "c": 47.3, "crit_c": None}])
        self.assertEqual((out["cores"], out["fans"]), ([], []))

    def test_no_sensors_at_all(self):
        temps = collect.TempsCollector(Root(os.path.join(FIXTURE_ROOT, "nowhere")))
        out = temps.read(True)
        self.assertIsNone(out["cpu_c"])
        self.assertEqual(out["sensors"], [])
        self.assertEqual(out["fans"], [])

    def test_drive_model(self):
        self.assertEqual(collect.tidy_drive_model("KBG30ZMV256G TOSHIBA                    "), "TOSHIBA KBG30ZMV256G")
        self.assertEqual(collect.tidy_drive_model("AB12CD512G ACME"), "ACME AB12CD512G")    # a maker it never heard of
        for as_it_is in ("Samsung SSD 980 PRO 1TB", "WD Blue SN570 500GB", "INTEL SSDPEKNW512G8", "CT500P3SSD8",
                         "Force MP510", "SN740 NVMe", "512GB SSD"):
            self.assertEqual(collect.tidy_drive_model(as_it_is), as_it_is)
        self.assertIsNone(collect.tidy_drive_model("   "))
        self.assertEqual(collect.read_nvme_model(Root(FIXTURE_ROOT)), "TOSHIBA KBG30ZMV256G")
        self.assertIsNone(collect.read_nvme_model(Root(os.path.join(FIXTURE_ROOT, "nowhere"))))    # no NVMe drive


class BatteryTests(unittest.TestCase):
    def test_full_on_ac_with_unreadable_power_now(self):
        bat = collect.read_battery(Root(FIXTURE_ROOT))
        self.assertEqual(bat, {
            "present": True, "pct": 100, "status": "Full", "on_ac": True, "health_pct": 93.5,
            "cycles": 72, "energy_now_wh": 38.37, "energy_full_wh": 38.37, "design_wh": 41.05,
            "voltage_v": 12.34, "power_w": None, "time_left_s": None,
            "charger": {"online": True, "kind": "USB-C PD", "max_w": 94.0},
        })

    def test_discharging(self):
        path = copy_root(self)
        b = "/sys/class/power_supply/BAT0/"
        shutil.rmtree(os.path.join(path, b.lstrip("/"), "power_now"))
        write(path, b + "power_now", "9500000\n")
        write(path, b + "status", "Discharging\n")
        write(path, b + "capacity", "50\n")
        write(path, b + "energy_now", "19000000\n")
        write(path, "/sys/class/power_supply/ADP1/online", "0\n")
        write(path, "/sys/class/power_supply/ucsi-source-psy-USBC000:001/online", "0\n")
        bat = collect.read_battery(Root(path))
        self.assertIs(bat["on_ac"], False)
        self.assertEqual(bat["power_w"], 9.5)
        self.assertEqual(bat["time_left_s"], 7200)
        self.assertEqual(bat["charger"], {"online": False, "kind": None, "max_w": None})

    def test_quick_plugged_in_check(self):
        path = copy_root(self)
        self.assertIs(collect.read_on_ac(Root(path)), True)
        write(path, "/sys/class/power_supply/ADP1/online", "0\n")
        self.assertIs(collect.read_on_ac(Root(path)), False)
        self.assertIsNone(collect.read_on_ac(Root(os.path.join(path, "nowhere"))))

    def test_no_battery(self):
        bat = collect.read_battery(Root(os.path.join(FIXTURE_ROOT, "nowhere")))
        self.assertFalse(bat["present"])
        self.assertIsNone(bat["on_ac"])
        self.assertIsNone(bat["pct"])

    def test_a_desktop_on_mains_and_a_mouse_with_a_battery(self):
        path = os.path.join(copy_root(self), "desktop")
        write(path, "/sys/class/power_supply/AC/type", "Mains\n")
        write(path, "/sys/class/power_supply/AC/online", "1\n")
        write(path, "/sys/class/power_supply/hidpp_battery_0/type", "Battery\n")
        write(path, "/sys/class/power_supply/hidpp_battery_0/scope", "Device\n")     # it powers a mouse, not the machine
        write(path, "/sys/class/power_supply/hidpp_battery_0/capacity", "35\n")
        bat = collect.read_battery(Root(path))
        self.assertFalse(bat["present"])
        self.assertIsNone(bat["pct"])
        self.assertIs(bat["on_ac"], True)
        self.assertEqual(bat["charger"], {"online": True, "kind": "Power adapter", "max_w": None})
        self.assertIs(collect.read_on_ac(Root(path)), True)


class NetTests(unittest.TestCase):
    def test_default_route_picks_lowest_metric(self):
        text = Root(FIXTURE_ROOT).all_text("/proc/net/route")
        self.assertEqual(collect.parse_default_route(text), ("wlan0", "192.168.1.1"))
        self.assertEqual(collect.parse_default_route("header only\n"), (None, None))

    def test_wireless(self):
        text = Root(FIXTURE_ROOT).all_text("/proc/net/wireless")
        self.assertEqual(collect.parse_wireless(text), {"wlan0": (80, -54)})

    def test_rates(self):
        path = copy_root(self)
        net = collect.NetCollector(Root(path), ip_lookup=lambda name: "192.168.1.20")
        net.refresh_route()
        self.assertEqual(net.iface, "wlan0")
        self.assertEqual(net.gateway, "192.168.1.1")
        self.assertTrue(net.is_wireless())
        self.assertEqual(net.ip(), "192.168.1.20")
        self.assertEqual(net.link(), (80, -54))
        self.assertEqual(net.io(100.0), {"rx_bps": None, "tx_bps": None})   # nothing to compare with yet
        self.assertEqual(net.totals, (1000000, 500000))
        text = Root(path).all_text("/proc/net/dev").replace("1000000 ", "1010000 ").replace(" 500000 ", " 504000 ")
        write(path, "/proc/net/dev", text)
        self.assertEqual(net.io(102.0), {"rx_bps": 5000, "tx_bps": 2000})

    def test_a_wired_machine(self):
        path = os.path.join(copy_root(self), "wired")
        write(path, "/proc/net/route",
              "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
              "enp3s0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n")
        os.makedirs(os.path.join(path, "sys/class/net/enp3s0"))
        net = collect.NetCollector(Root(path), ip_lookup=lambda name: "192.168.1.20")
        net.refresh_route()
        self.assertEqual((net.iface, net.gateway), ("enp3s0", "192.168.1.1"))
        self.assertFalse(net.is_wireless())
        self.assertEqual(net.link(), (None, None))            # no /proc/net/wireless at all

    def test_no_network_at_all(self):
        net = collect.NetCollector(Root(os.path.join(FIXTURE_ROOT, "nowhere")), ip_lookup=lambda name: None)
        net.refresh_route()
        self.assertEqual((net.iface, net.gateway, net.ip()), (None, None, None))
        self.assertFalse(net.is_wireless())
        self.assertEqual(net.io(1.0), {"rx_bps": None, "tx_bps": None})

    def test_listeners(self):
        ports = collect.read_listeners(Root(FIXTURE_ROOT))
        self.assertEqual(ports, {22, 8096, 9090})       # only sockets in LISTEN, v4 and v6
        self.assertIsNone(collect.read_listeners(Root(os.path.join(FIXTURE_ROOT, "nowhere"))))


Stat = namedtuple("Stat", "f_blocks f_bfree f_bavail f_frsize")


class DiskTests(unittest.TestCase):
    def test_mount_points_of_every_kind(self):
        root = copy_root(self)
        write(root, "/proc/mounts",
              "/dev/sdb1 /mnt/my\\040photos fuseblk rw 0 0\n"
              "//box/share /mnt/a\\011b\\134c\\043d cifs rw 0 0\n"
              "systemd-1 /mnt/waiting autofs rw 0 0\n"                # waiting for its drive
              "systemd-1 /mnt/there autofs rw 0 0\n/dev/sdc1 /mnt/there ext4 rw 0 0\n"
              "broken line\n\n")
        self.assertEqual(collect.read_mount_points(Root(root)),
                         {"/mnt/my photos", "/mnt/a\tb\\c#d", "/mnt/there"})
        write(root, "/proc/mounts", "")                         # there is always something mounted: not a reading
        self.assertIsNone(collect.read_mount_points(Root(root)))
        os.remove(os.path.join(root, "proc/mounts"))
        self.assertIsNone(collect.read_mount_points(Root(root)))

    def test_mounts_keep_real_disks_only(self):
        text = Root(FIXTURE_ROOT).all_text("/proc/mounts")
        self.assertEqual(collect.parse_mounts(text), ["/", "/boot", "/boot/efi"])

    def test_usage_counts_like_df(self):
        def statvfs(mount):
            if mount == "/boot/efi":
                raise OSError("gone")
            return Stat(f_blocks=1000, f_bfree=800, f_bavail=700, f_frsize=4096)
        disk = collect.DiskCollector(Root(FIXTURE_ROOT), statvfs=statvfs)
        usage = disk.usage()
        self.assertEqual([d["mount"] for d in usage], ["/", "/boot"])
        self.assertEqual(usage[0], {"mount": "/", "label": "Main disk", "total": 4096000,
                                    "used": 819200, "free": 2867200, "pct": 22.2})
        self.assertEqual(usage[1]["label"], "Boot")

    def test_io_counts_whole_disks_only(self):
        path = copy_root(self)
        disk = collect.DiskCollector(Root(path))
        self.assertEqual(collect.parse_diskstats(Root(path).all_text("/proc/diskstats")), (512000, 1024000))
        self.assertEqual(disk.io(10.0), {"read_bps": None, "write_bps": None})
        text = Root(path).all_text("/proc/diskstats").replace(" 1000 139749", " 1100 139749").replace(
            " 2000 6840918", " 2400 6840918")
        write(path, "/proc/diskstats", text)
        self.assertEqual(disk.io(12.0), {"read_bps": 25600, "write_bps": 102400})


class ProcsTests(unittest.TestCase):
    def test_parse_stat(self):
        text = Root(FIXTURE_ROOT).all_text("/proc/1234/stat")
        self.assertEqual(collect.parse_pid_stat(text), ("media-server", 6000, 5000, 368262))
        odd = Root(FIXTURE_ROOT).all_text("/proc/888/stat")
        self.assertEqual(collect.parse_pid_stat(odd)[0], "evil) name")
        self.assertIsNone(collect.parse_pid_stat("garbage"))

    def test_top_lists_and_never_the_command_line(self):
        path = copy_root(self)
        procs = collect.ProcsCollector(Root(path))
        procs.hz, procs.page = 100, 4096
        first = procs.sample(50.0)
        self.assertEqual(first["count"], 4)                 # the malformed one is skipped
        self.assertEqual(first["by_cpu"], [])               # no rates yet
        self.assertEqual(first["by_mem"][0]["name"], "media-server")
        self.assertEqual(first["by_mem"][0]["mem"], 368262 * 4096)
        text = Root(path).all_text("/proc/1234/stat").replace(" 5000 1000 0 0 20 ", " 5300 1100 0 0 20 ")
        write(path, "/proc/1234/stat", text)
        second = procs.sample(52.0)
        top = second["by_cpu"][0]
        self.assertEqual((top["pid"], top["name"], top["cpu_pct"]), (1234, "media-server", 200.0))
        self.assertEqual(len(second["by_cpu"]), 1)
        self.assertIsInstance(top["user"], str)
        self.assertNotIn("DO-NOT-LEAK", repr(second))

    def test_two_programs_with_one_name_are_told_apart_by_their_service(self):
        path = copy_root(self)
        manager = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
        write(path, "/proc/777/stat", Root(path).all_text("/proc/1234/stat").replace("1234 ", "777 ", 1))
        write(path, "/proc/1234/cgroup", manager + "helper-bot.service\n")
        write(path, "/proc/777/cgroup", manager + "helper-web.service/worker\n")
        services = [{"key": "bot", "scope": "user", "unit": "helper-bot.service"},
                    {"key": "web", "scope": "user", "unit": "helper-web.service"},
                    {"key": "health", "scope": "probe", "url": "http://127.0.0.1/"}]
        rows = {p["pid"]: p for p in collect.ProcsCollector(Root(path), services, uid=1000).sample(50.0)["by_mem"]}
        self.assertEqual(rows[777]["name"], rows[1234]["name"])
        self.assertEqual((rows[1234]["service"], rows[777]["service"]), ("bot", "web"))
        self.assertIsNone(rows[1]["service"])               # no cgroup file to read

    def test_service_key(self):
        watched = {("user", "app.service"): "mine", ("system", "app.service"): "system", ("system", "box.service"): "box"}

        def key(text):
            return collect.service_key(text, 1000, watched)
        self.assertEqual(key("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app.service\n"), "mine")
        self.assertEqual(key("0::/system.slice/app.service\n"), "system")
        self.assertEqual(key("1:name=systemd:/x\n0::/system.slice/box.service/inner\n"), "box")
        for text in (None, "", "garbage", "0::/", "0::/system.slice/docker-1f.scope",
                     "0::/user.slice/user-1000.slice/session-4.scope",
                     "0::/user.slice/user-1001.slice/user@1001.service/app.slice/app.service",     # someone else's
                     "0::/user.slice/user-1000.slice/user@1000.service/app.slice/box.service"):    # not the system's
            self.assertIsNone(key(text), text)

    def test_user_names(self):
        self.assertEqual(collect.parse_passwd("root:x:0:0::/root:/bin/sh\nyou:x:1000:1000::/h:/bin/sh\nbad\n"),
                         {0: "root", 1000: "you"})


class HostTests(unittest.TestCase):
    def test_host(self):
        root = Root(FIXTURE_ROOT)
        host = collect.read_host(root)
        self.assertEqual(host, {
            "name": "homelab", "model": "Laptop 15", "os": "Ubuntu 24.04.2 LTS",
            "kernel": "6.8.0-60-generic", "cpu_model": "12th Gen Intel Core i5-1235U",
            "boot_ts": 1796800000.0, "uptime_s": None, "tz": "Europe/Amsterdam",
        })
        self.assertEqual(collect.read_uptime(root), 329787)
        self.assertEqual(collect.read_boot_id(root), "4c1f0e2a-7b5d-4e83-9a61-0d2f3b6c8e17")

    def test_cpu_model(self):
        self.assertEqual(collect.tidy_cpu_model("Intel(R) Core(TM) i5-8250U CPU @ 1.60GHz"), "Intel Core i5-8250U")
        self.assertIsNone(collect.tidy_cpu_model(""))


if __name__ == "__main__":
    unittest.main()
