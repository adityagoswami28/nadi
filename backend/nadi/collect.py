"""Readings that come from files only (/proc and /sys). No subprocess in here.

Everything takes a `Root`, so the tests can point it at a small fixture tree.
A reading that can't be had is None; nothing in here raises on a missing file.
"""

import math
import os
import re
import socket
import struct

from .util import parse_cpu_list, pct

# ---------------------------------------------------------------- CPU


def parse_proc_stat(text):
    """/proc/stat -> {"cpu": (busy, total), 0: (busy, total), ...} in clock ticks."""
    out = {}
    for line in text.split("\n"):
        if not line.startswith("cpu"):
            if out:
                break
            continue
        parts = line.split()
        try:
            nums = [int(x) for x in parts[1:9]]
        except ValueError:
            continue
        if len(nums) < 4:
            continue
        nums += [0] * (8 - len(nums))
        total = sum(nums)                 # user nice system idle iowait irq softirq steal
        idle = nums[3] + nums[4]
        name = parts[0]
        key = "cpu" if name == "cpu" else int(name[3:])
        out[key] = (total - idle, total)
    return out


def parse_btime(text):
    m = re.search(r"^btime\s+(\d+)", text or "", re.M)
    return float(m.group(1)) if m else None


def parse_loadavg(text):
    try:
        parts = text.split()
        return [round(float(parts[0]), 2), round(float(parts[1]), 2), round(float(parts[2]), 2)]
    except (AttributeError, IndexError, ValueError):
        return None


class CpuCollector:
    def __init__(self, root):
        self.root = root
        self.prev = None
        self.kinds = {}
        self.mhz_max = None
        self.cores = None
        self._topology()

    def _topology(self):
        r = self.root
        for cpu in parse_cpu_list(r.text("/sys/devices/cpu_core/cpus")):
            self.kinds[cpu] = "P"
        for cpu in parse_cpu_list(r.text("/sys/devices/cpu_atom/cpus")):
            self.kinds[cpu] = "E"
        core_ids = set()
        best = None
        for name in r.listdir("/sys/devices/system/cpu"):
            if not re.match(r"^cpu\d+$", name):
                continue
            base = "/sys/devices/system/cpu/" + name
            core = r.int(base + "/topology/core_id")
            pkg = r.int(base + "/topology/physical_package_id")
            if core is not None:
                core_ids.add((pkg or 0, core))
            khz = r.int(base + "/cpufreq/cpuinfo_max_freq")
            if khz and (best is None or khz > best):
                best = khz
        self.cores = len(core_ids) or None
        self.mhz_max = int(round(best / 1000.0)) if best else None

    def core_kinds(self):
        """core_id -> 'P' or 'E', for labelling the per-core temperatures."""
        out = {}
        for cpu, kind in self.kinds.items():
            core = self.root.int("/sys/devices/system/cpu/cpu%d/topology/core_id" % cpu)
            if core is not None:
                out[core] = kind
        return out

    def sample(self):
        r = self.root
        text = r.all_text("/proc/stat")
        cur = parse_proc_stat(text) if text else {}
        prev, self.prev = self.prev, cur

        def busy_pct(key):
            if not prev or key not in prev or key not in cur:
                return None
            d_total = cur[key][1] - prev[key][1]
            d_busy = cur[key][0] - prev[key][0]
            if d_total <= 0:
                return None
            return round(max(0.0, min(100.0, 100.0 * d_busy / d_total)), 1)

        threads = sorted(k for k in cur if k != "cpu")
        per_thread = []
        mhz_sum = 0
        mhz_n = 0
        for cpu in threads:
            khz = r.int("/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq" % cpu)
            mhz = int(round(khz / 1000.0)) if khz else None
            if mhz is not None:
                mhz_sum += mhz
                mhz_n += 1
            per_thread.append({"id": cpu, "kind": self.kinds.get(cpu), "pct": busy_pct(cpu), "mhz": mhz})
        return {
            "pct": busy_pct("cpu"),
            "load": parse_loadavg(r.text("/proc/loadavg")),
            "cores": self.cores or (len(threads) or None),
            "threads": len(threads) or None,
            "mhz_avg": int(round(mhz_sum / mhz_n)) if mhz_n else None,
            "mhz_max": self.mhz_max,
            "per_thread": per_thread,
        }


# ---------------------------------------------------------------- memory


def parse_meminfo(text):
    """/proc/meminfo -> the API's `mem` section (bytes)."""
    kb = {}
    for line in (text or "").split("\n"):
        name, sep, rest = line.partition(":")
        if not sep:
            continue
        try:
            kb[name] = int(rest.split()[0])
        except (IndexError, ValueError):
            continue

    def b(name):
        return kb[name] * 1024 if name in kb else None

    total = b("MemTotal")
    free = b("MemFree")
    available = b("MemAvailable")
    if available is None and free is not None:
        available = free + (b("Buffers") or 0) + (b("Cached") or 0)
    used = total - available if total is not None and available is not None else None
    cache = None
    if "Cached" in kb or "Buffers" in kb:
        cache = (b("Buffers") or 0) + (b("Cached") or 0) + (b("SReclaimable") or 0)
    swap_total = b("SwapTotal")
    swap_free = b("SwapFree")
    swap_used = swap_total - swap_free if swap_total is not None and swap_free is not None else None
    swap_pct = pct(swap_used, swap_total)
    if swap_total == 0:
        swap_pct = 0.0
    return {
        "total": total, "used": used, "available": available, "cache": cache, "free": free,
        "pct": pct(used, total),
        "swap_total": swap_total, "swap_used": swap_used, "swap_pct": swap_pct,
    }


def read_mem(root):
    return parse_meminfo(root.all_text("/proc/meminfo"))


# ---------------------------------------------------------------- temperatures and fans

_CPU_CHIPS = ("coretemp", "k10temp", "zenpower")
_WIFI_CHIP = re.compile(r"^(mt\d|iwlwifi|ath\d|rtw|brcm)")


def _milli(value):
    """Millidegrees to degrees with one decimal, halves rounded up (83850 -> 83.9)."""
    if value is None:
        return None
    return math.floor(value / 100.0 + 0.5) / 10.0


class TempsCollector:
    """hwmon sensors, found by chip name (the hwmonN numbers change between boots)."""

    RESCAN_EVERY = 150  # full reads, so about every 25 minutes

    def __init__(self, root, core_kinds=None):
        self.root = root
        self.core_kinds = core_kinds or {}
        self.chips = None
        self.cpu_input = None
        self.cpu_crit = None
        self.core_inputs = []   # (label, kind, path)
        self.fan_inputs = []    # (label, path)
        self.last = None
        self.ssd = {"temp_c": None, "warn_c": None, "crit_c": None}
        self._full_reads = 0

    def scan(self):
        r = self.root
        chips = {}
        for name in r.listdir("/sys/class/hwmon"):
            base = "/sys/class/hwmon/" + name
            chip = r.text(base + "/name")
            if chip and chip not in chips:
                chips[chip] = base
        self.chips = chips
        self.cpu_input = None
        self.cpu_crit = None
        self.core_inputs = []
        self.fan_inputs = []

        cpu_base = next((chips[c] for c in _CPU_CHIPS if c in chips), None)
        if cpu_base:
            inputs = [f for f in r.listdir(cpu_base) if re.match(r"^temp\d+_input$", f)]
            pkg = None
            for f in sorted(inputs, key=lambda x: int(re.findall(r"\d+", x)[0])):
                n = re.findall(r"\d+", f)[0]
                label = r.text("%s/temp%s_label" % (cpu_base, n)) or ""
                path = "%s/%s" % (cpu_base, f)
                m = re.match(r"^Core (\d+)$", label)
                if m:
                    core = int(m.group(1))
                    self.core_inputs.append((core, label, self.core_kinds.get(core), path))
                elif pkg is None and (label.startswith("Package") or label in ("Tctl", "Tdie", "")):
                    pkg = (n, path)
            if pkg is None and inputs:
                n = re.findall(r"\d+", sorted(inputs)[0])[0]
                pkg = (n, "%s/temp%s_input" % (cpu_base, n))
            if pkg:
                self.cpu_input = pkg[1]
                self.cpu_crit = _milli(r.int("%s/temp%s_crit" % (cpu_base, pkg[0])))
            self.core_inputs.sort()

        fan_n = 0
        for chip in sorted(chips):
            base = chips[chip]
            for f in r.listdir(base):
                if re.match(r"^fan\d+_input$", f):
                    fan_n += 1
                    self.fan_inputs.append(("Fan %d" % fan_n, "%s/%s" % (base, f)))

    def _chip_temp(self, test):
        """(temp, crit, max) of the first chip whose name passes `test`."""
        for chip, base in (self.chips or {}).items():
            if test(chip):
                c = _milli(self.root.int(base + "/temp1_input"))
                if c is not None:
                    return (c, _milli(self.root.int(base + "/temp1_crit")),
                            _milli(self.root.int(base + "/temp1_max")))
        return (None, None, None)

    def read(self, full=True):
        """`full=False` re-reads only the CPU temperature (cheap); the rest is kept."""
        r = self.root
        if self.chips is None or (full and self._full_reads % self.RESCAN_EVERY == 0):
            self.scan()
        cpu_c = _milli(r.int(self.cpu_input)) if self.cpu_input else None
        if cpu_c is None and self.cpu_input and full:
            self.scan()  # the chip may have moved
            cpu_c = _milli(r.int(self.cpu_input)) if self.cpu_input else None

        if not full and self.last is not None:
            out = dict(self.last)
            out["cpu_c"] = cpu_c
            sensors = [dict(s) for s in out["sensors"]]
            for s in sensors:
                if s["key"] == "cpu":
                    s["c"] = cpu_c
            out["sensors"] = sensors
            self.last = out
            return out

        self._full_reads += 1
        ssd_c, ssd_crit, ssd_warn = self._chip_temp(lambda c: c == "nvme")
        wifi_c, wifi_crit, _ = self._chip_temp(lambda c: bool(_WIFI_CHIP.match(c)))
        board_c, board_crit, _ = self._chip_temp(lambda c: c == "acpitz")
        sensors = []
        if self.cpu_input:
            sensors.append({"key": "cpu", "label": "CPU", "c": cpu_c, "crit_c": self.cpu_crit})
        if ssd_c is not None:
            sensors.append({"key": "ssd", "label": "SSD", "c": ssd_c, "crit_c": ssd_crit})
        if wifi_c is not None:
            sensors.append({"key": "wifi", "label": "Wi-Fi chip", "c": wifi_c, "crit_c": wifi_crit})
        if board_c is not None:
            sensors.append({"key": "board", "label": "Mainboard", "c": board_c, "crit_c": board_crit})
        cores = [{"label": label, "kind": kind, "c": _milli(r.int(path))}
                 for _core, label, kind, path in self.core_inputs]
        fans = [{"label": label, "rpm": r.int(path)} for label, path in self.fan_inputs]
        out = {
            "cpu_c": cpu_c, "cpu_crit_c": self.cpu_crit,
            "sensors": sensors, "cores": cores, "fans": fans,
        }
        self.last = out
        self.ssd = {"temp_c": ssd_c, "warn_c": ssd_warn, "crit_c": ssd_crit}
        return out


_DRIVE_VENDORS = {"SAMSUNG", "WDC", "MICRON", "INTEL", "TOSHIBA", "CRUCIAL", "KINGSTON",
                  "SEAGATE", "ADATA", "SANDISK", "HYNIX", "PHISON", "LEXAR", "SOLIDIGM"}
_MODEL_CODE = re.compile(r"^(?=.*\d)[A-Z0-9\-]{6,}$")     # a part number: capitals with digits in it
_MAKER_WORD = re.compile(r"^[A-Z]{3,}$")


def tidy_drive_model(text):
    """'KBG30ZMV256G TOSHIBA   ' -> 'TOSHIBA KBG30ZMV256G' (maker first, no padding).

    Some drives put the maker's name last. It is moved to the front when it is a maker
    we know, or when the model is just two words: a part number, then a name in capitals.
    """
    if not text:
        return None
    words = text.split()
    maker_last = len(words) > 1 and words[-1].upper() in _DRIVE_VENDORS
    if not maker_last and len(words) == 2:
        maker_last = bool(_MODEL_CODE.match(words[0]) and _MAKER_WORD.match(words[1]))
    if maker_last:
        words = [words[-1]] + words[:-1]
    return " ".join(words) or None


def read_nvme_model(root):
    for name in root.listdir("/sys/class/nvme"):
        model = tidy_drive_model(root.text("/sys/class/nvme/%s/model" % name))
        if model:
            return model
    return None


# ---------------------------------------------------------------- battery and charger


def _usb_kind(usb_type):
    """'C [PD] PD_PPS' -> 'USB-C PD' (the word in brackets is the one in use)."""
    if not usb_type:
        return "USB"
    m = re.search(r"\[([^\]]+)\]", usb_type)
    active = (m.group(1) if m else usb_type.split()[0] if usb_type.split() else "").upper()
    if active.startswith("PD"):
        return "USB-C PD"
    if active == "C":
        return "USB-C"
    return "USB"


def read_on_ac(root):
    """Just "is it plugged in?", from the mains adapter alone. One cheap read.

    The full battery read asks a laptop's embedded controller and can take several
    milliseconds, so the sampler does that less often and uses this to notice a pulled plug.
    """
    base = "/sys/class/power_supply"
    answer = None
    for name in root.listdir(base):
        d = "%s/%s" % (base, name)
        if root.text(d + "/type") == "Mains":
            online = root.int(d + "/online")
            if online == 1:
                return True
            if online == 0:
                answer = False
    return answer


def read_battery(root):
    r = root
    base = "/sys/class/power_supply"
    battery = None
    mains = []
    usb = []
    for name in r.listdir(base):
        d = "%s/%s" % (base, name)
        kind = r.text(d + "/type")
        if kind == "Battery":
            if battery is None and r.text(d + "/scope") != "Device":
                battery = d
        elif kind == "Mains":
            mains.append(d)
        elif kind and kind.startswith("USB"):
            usb.append(d)

    def micro(path, digits=2):
        v = r.int(path)
        return round(v / 1e6, digits) if v is not None else None

    out = {
        "present": False, "pct": None, "status": None, "on_ac": None, "health_pct": None,
        "cycles": None, "energy_now_wh": None, "energy_full_wh": None, "design_wh": None,
        "voltage_v": None, "power_w": None, "time_left_s": None,
        "charger": {"online": None, "kind": None, "max_w": None},
    }

    if battery:
        present = r.int(battery + "/present")
        out["present"] = present != 0
        out["pct"] = r.int(battery + "/capacity")
        out["status"] = r.text(battery + "/status")
        out["cycles"] = r.int(battery + "/cycle_count")
        volts = micro(battery + "/voltage_now")
        out["voltage_v"] = volts
        now_wh = micro(battery + "/energy_now")
        full_wh = micro(battery + "/energy_full")
        design_wh = micro(battery + "/energy_full_design")
        if full_wh is None and r.exists(battery + "/charge_full"):
            # Some batteries count charge (Ah) instead of energy (Wh).
            ref = micro(battery + "/voltage_min_design") or volts
            if ref:
                def ah(name):
                    v = micro("%s/%s" % (battery, name), 4)
                    return round(v * ref, 2) if v is not None else None
                now_wh, full_wh, design_wh = ah("charge_now"), ah("charge_full"), ah("charge_full_design")
        out["energy_now_wh"], out["energy_full_wh"], out["design_wh"] = now_wh, full_wh, design_wh
        if full_wh is not None and design_wh:
            out["health_pct"] = round(100.0 * full_wh / design_wh, 1)
        # On some laptops power_now exists but answers "No such device" while full on AC.
        power = micro(battery + "/power_now")
        if power is None:
            amps = micro(battery + "/current_now", 4)
            if amps is not None and volts is not None:
                power = round(abs(amps) * volts, 2)
        out["power_w"] = abs(power) if power is not None else None
        if out["status"] == "Discharging" and power and now_wh is not None:
            out["time_left_s"] = int(now_wh / abs(power) * 3600)

    mains_online = [r.int(d + "/online") for d in mains]
    usb_online = [(d, r.int(d + "/online")) for d in usb]
    known = [v for v in mains_online if v is not None] + [v for _d, v in usb_online if v is not None]
    if known:
        out["on_ac"] = any(v == 1 for v in known)
    elif out["status"]:
        out["on_ac"] = out["status"] != "Discharging"

    charger = out["charger"]
    live_usb = next((d for d, v in usb_online if v == 1), None)
    if live_usb:
        charger["online"] = True
        charger["kind"] = _usb_kind(r.text(live_usb + "/usb_type"))
        volts = r.int(live_usb + "/voltage_now") or r.int(live_usb + "/voltage_max")
        amps = r.int(live_usb + "/current_max")
        if volts and amps:
            charger["max_w"] = round(volts / 1e6 * amps / 1e6, 1)
    elif any(v == 1 for v in mains_online):
        charger["online"] = True
        charger["kind"] = "Power adapter"
    elif known:
        charger["online"] = False
    return out


# ---------------------------------------------------------------- network


def _hex_ip(text):
    """Little-endian hex from /proc/net/route ('0101A8C0') -> '192.168.1.1'."""
    return socket.inet_ntoa(struct.pack("<L", int(text, 16)))


def parse_default_route(text):
    """/proc/net/route -> (iface, gateway) of the default route with the lowest metric."""
    best = None
    for line in (text or "").split("\n")[1:]:
        parts = line.split()
        if len(parts) < 8:
            continue
        try:
            flags = int(parts[3], 16)
            metric = int(parts[6])
            if parts[1] != "00000000" or parts[7] != "00000000":
                continue
            if not flags & 0x1 or not flags & 0x2:   # up + gateway
                continue
            gateway = _hex_ip(parts[2])
        except (ValueError, struct.error, OSError):
            continue
        if best is None or metric < best[0]:
            best = (metric, parts[0], gateway)
    return (best[1], best[2]) if best else (None, None)


def parse_net_dev(text):
    """/proc/net/dev -> {iface: (rx_bytes, tx_bytes)}."""
    out = {}
    for line in (text or "").split("\n")[2:]:
        name, sep, rest = line.partition(":")
        if not sep:
            continue
        parts = rest.split()
        try:
            out[name.strip()] = (int(parts[0]), int(parts[8]))
        except (IndexError, ValueError):
            continue
    return out


def parse_wireless(text):
    """/proc/net/wireless -> {iface: (quality_pct, signal_dbm)}. Link quality is out of 70."""
    out = {}
    for line in (text or "").split("\n")[2:]:
        name, sep, rest = line.partition(":")
        if not sep:
            continue
        parts = rest.split()
        try:
            link = float(parts[1].rstrip("."))
            level = float(parts[2].rstrip("."))
        except (IndexError, ValueError):
            continue
        quality = int(round(max(0.0, min(100.0, link / 70.0 * 100.0))))
        out[name.strip()] = (quality, int(level) if level < 0 else None)
    return out


def iface_ipv4(name):
    """The IPv4 address of an interface, asked from the kernel. None if it has none."""
    try:
        import fcntl
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            packed = struct.pack("256s", name[:15].encode("utf-8"))
            return socket.inet_ntoa(fcntl.ioctl(s.fileno(), 0x8915, packed)[20:24])  # SIOCGIFADDR
    except Exception:  # noqa: BLE001 - no address, no such interface, or not Linux
        return None


_VIRTUAL_IFACE = re.compile(r"^(lo|docker|br-|veth|tailscale|virbr|tun|tap|wg)")


class NetCollector:
    def __init__(self, root, ip_lookup=iface_ipv4):
        self.root = root
        self.ip_lookup = ip_lookup
        self.iface = None
        self.gateway = None
        self.prev = None     # (monotonic, rx, tx)
        self.totals = (None, None)

    def refresh_route(self):
        """Find the interface that carries the default route (every 10 s is plenty)."""
        r = self.root
        iface, gateway = parse_default_route(r.all_text("/proc/net/route"))
        if iface is None:
            # No default route (Wi-Fi down?): stay on the one we knew, or guess.
            self.gateway = None
            if self.iface is None:
                names = [n for n in r.listdir("/sys/class/net") if not _VIRTUAL_IFACE.match(n)]
                wireless = [n for n in names if r.exists("/sys/class/net/%s/wireless" % n)]
                self.iface = (wireless or names or [None])[0]
            return
        if iface != self.iface:
            self.prev = None
        self.iface = iface
        self.gateway = gateway

    def io(self, mono):
        """net_io: bytes per second on the main interface since the last call."""
        if self.iface is None:
            self.refresh_route()
        counters = parse_net_dev(self.root.all_text("/proc/net/dev")).get(self.iface)
        if counters is None:
            self.prev = None
            self.totals = (None, None)
            return {"rx_bps": None, "tx_bps": None}
        rx, tx = counters
        self.totals = (rx, tx)
        prev, self.prev = self.prev, (mono, rx, tx)
        if prev is None or mono <= prev[0] or rx < prev[1] or tx < prev[2]:
            return {"rx_bps": None, "tx_bps": None}
        dt = mono - prev[0]
        return {"rx_bps": int((rx - prev[1]) / dt), "tx_bps": int((tx - prev[2]) / dt)}

    def is_wireless(self):
        return bool(self.iface) and self.root.exists("/sys/class/net/%s/wireless" % self.iface)

    def link(self):
        """(quality_pct, signal_dbm) from /proc/net/wireless, or (None, None)."""
        if not self.iface:
            return (None, None)
        return parse_wireless(self.root.all_text("/proc/net/wireless")).get(self.iface, (None, None))

    def ip(self):
        return self.ip_lookup(self.iface) if self.iface else None


def parse_listen_sockets(*texts):
    """/proc/net/tcp and tcp6 -> every listening TCP socket as (port, uid, inode).

    `uid` is the account the socket belongs to and `inode` the number the kernel gives the
    socket itself: a process that holds it shows it as `socket:[inode]` among its open
    files. Either is None when the line does not carry it. The doors only need the ports;
    the demos (demos.py) need all three, and one read serves both.
    """
    found = []
    for text in texts:
        for line in (text or "").split("\n")[1:]:
            parts = line.split()
            if len(parts) < 4 or parts[3] != "0A":   # 0A = LISTEN
                continue
            try:
                port = int(parts[1].rsplit(":", 1)[1], 16)
            except (IndexError, ValueError):
                continue
            uid = inode = None
            if len(parts) > 9 and _plain_number(parts[7]) and _plain_number(parts[9]):
                uid, inode = int(parts[7]), int(parts[9])
            found.append((port, uid, inode))
    return found


def _plain_number(text):
    # isdigit alone would let through digits of other scripts, which int() also reads.
    return text.isascii() and text.isdigit() and len(text) <= 20


def parse_listeners(*texts):
    """/proc/net/tcp and tcp6 -> the set of TCP ports something is listening on."""
    return {port for port, _uid, _inode in parse_listen_sockets(*texts)}


def read_listen_sockets(root):
    """Every listening TCP socket as (port, uid, inode), or None when the kernel's lists can't be read."""
    tcp = root.all_text("/proc/net/tcp")
    tcp6 = root.all_text("/proc/net/tcp6")
    if tcp is None and tcp6 is None:
        return None
    return parse_listen_sockets(tcp, tcp6)


def read_listeners(root):
    sockets = read_listen_sockets(root)
    return None if sockets is None else {port for port, _uid, _inode in sockets}


# ---------------------------------------------------------------- disks

_WHOLE_DISK = re.compile(r"^(nvme\d+n\d+|sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|mmcblk\d+)$")
_REAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "vfat", "exfat", "f2fs", "zfs", "ntfs", "ntfs3"}
_MOUNT_LABELS = {"/": "Main disk", "/boot": "Boot", "/boot/efi": "EFI", "/home": "Home"}


def parse_diskstats(text):
    """/proc/diskstats -> (bytes_read, bytes_written) summed over whole physical disks."""
    read = written = 0
    seen = False
    for line in (text or "").split("\n"):
        parts = line.split()
        if len(parts) < 10 or not _WHOLE_DISK.match(parts[2]):
            continue
        try:
            read += int(parts[5]) * 512
            written += int(parts[9]) * 512
            seen = True
        except ValueError:
            continue
    return (read, written) if seen else None


def parse_mounts(text):
    """/proc/mounts -> mount points of real disks, in a sensible order."""
    out = []
    for line in (text or "").split("\n"):
        parts = line.split()
        if len(parts) < 3:
            continue
        dev, mount, fstype = parts[0], parts[1], parts[2]
        if not dev.startswith("/dev/") or fstype not in _REAL_FS:
            continue
        mount = mount.replace("\\040", " ")
        if mount.startswith(("/snap/", "/var/lib/docker/", "/run/")):
            continue
        if mount not in out:
            out.append(mount)
    out.sort(key=lambda m: (m != "/", m))
    return out


def _unescape_mount(text):
    # The kernel writes a space, tab, line end, backslash or # in a path as a backslash and three octal digits.
    return re.sub(r"\\([0-3][0-7]{2})", lambda m: chr(int(m.group(1), 8)), text)


def read_mount_points(root):
    """Every folder something is mounted on, of any kind, or None when the kernel's list can't be read.

    An "autofs" line is left out: it is systemd waiting to mount a drive there, and it is there
    whether or not the drive is.
    """
    text = root.all_text("/proc/mounts")
    if not text:
        return None
    lines = (line.split(" ") for line in text.split("\n"))
    return {_unescape_mount(parts[1]) for parts in lines if len(parts) > 2 and parts[2] != "autofs"}


class DiskCollector:
    def __init__(self, root, statvfs=os.statvfs):
        self.root = root
        self.statvfs = statvfs
        self.prev = None

    def io(self, mono):
        counters = parse_diskstats(self.root.all_text("/proc/diskstats"))
        if counters is None:
            self.prev = None
            return {"read_bps": None, "write_bps": None}
        prev, self.prev = self.prev, (mono,) + counters
        if prev is None or mono <= prev[0] or counters[0] < prev[1] or counters[1] < prev[2]:
            return {"read_bps": None, "write_bps": None}
        dt = mono - prev[0]
        return {"read_bps": int((counters[0] - prev[1]) / dt),
                "write_bps": int((counters[1] - prev[2]) / dt)}

    def usage(self):
        out = []
        for mount in parse_mounts(self.root.all_text("/proc/mounts")):
            try:
                st = self.statvfs(mount)
            except OSError:
                continue
            total = st.f_blocks * st.f_frsize
            if total <= 0:
                continue
            used = (st.f_blocks - st.f_bfree) * st.f_frsize
            free = st.f_bavail * st.f_frsize      # what a normal user can still write
            out.append({
                "mount": mount,
                "label": _MOUNT_LABELS.get(mount, mount),
                "total": total, "used": used, "free": free,
                "pct": pct(used, used + free),   # the way `df` counts it
            })
        return out


# ---------------------------------------------------------------- processes


def parse_pid_stat(text):
    """/proc/<pid>/stat -> (name, cpu_ticks, start_ticks, rss_pages). None if malformed.

    The name is the short program name the kernel keeps (at most 15 letters).
    Nadi never reads cmdline or environ: those can hold secrets.
    """
    try:
        left = text.index("(")
        right = text.rindex(")")
        name = text[left + 1:right]
        rest = text[right + 2:].split()
        return (name, int(rest[11]) + int(rest[12]), int(rest[19]), int(rest[21]))
    except (ValueError, IndexError):
        return None


def parse_passwd(text):
    out = {}
    for line in (text or "").split("\n"):
        parts = line.split(":")
        if len(parts) >= 3:
            try:
                out[int(parts[2])] = parts[0]
            except ValueError:
                continue
    return out


def service_key(text, uid, watched):
    """/proc/<pid>/cgroup -> the key of the watched service a process runs in, else None.

    `watched` is {(scope, unit name): key}. Only the unified hierarchy (the `0::` line) is read.
    A "user" unit counts only below the service manager of `uid`, Nadi's own account, because
    that is the one Nadi's settings speak of. The file holds group names and nothing private.
    """
    for line in (text or "").split("\n"):
        if line.startswith("0::/"):
            parts = line[4:].split("/")
            break
    else:
        return None
    scope = "system"
    if parts[0] == "user.slice":
        if parts[1:3] != ["user-%d.slice" % uid, "user@%d.service" % uid]:
            return None
        scope, parts = "user", parts[3:]
    return next((watched[scope, part] for part in parts if (scope, part) in watched), None)


def port_services(root, sockets, ports, uid, watched, max_fds=4096):
    """Which watched or found service listens on each of `ports` -> {port: service key}.

    `sockets` is read_listen_sockets' list, `watched` is {(scope, unit name): key} as for
    service_key. Only sockets of `uid` (Nadi's own account) count: a process of that account
    holds the socket as `socket:[inode]` among its open files, and its `/proc/<pid>/cgroup` names
    the service. Listeners of other accounts (root's docker-proxy, say) are never traced. Reads
    files only; a process whose files cannot be read is passed over.
    """
    want = {inode: port for port, owner, inode in sockets or () if owner == uid and inode and port in ports}
    if not want or not watched:
        return {}
    goal = set(want.values())
    out = {}
    for name in root.listdir("/proc"):
        if not (name.isascii() and name.isdigit()):
            continue
        base = "/proc/" + name
        try:
            if os.stat(root.p(base)).st_uid != uid:
                continue
            fds = os.listdir(root.p(base + "/fd"))
        except OSError:
            continue
        if len(fds) > max_fds:
            continue
        held = set()
        for fd in fds:
            try:
                link = os.readlink(root.p(base + "/fd/" + fd))
            except (OSError, ValueError):
                continue
            if link.startswith("socket:[") and link.endswith("]") and _plain_number(link[8:-1]):
                port = want.get(int(link[8:-1]))
                if port is not None:
                    held.add(port)
        if not held:
            continue
        key = service_key(root.all_text(base + "/cgroup"), uid, watched)
        if key:
            for port in held:
                out.setdefault(port, key)
            if goal <= set(out):
                break
    return out


class ProcsCollector:
    TOP = 8

    def __init__(self, root, services=(), uid=None):
        """`services` is the checked `[[services]]` list. `uid` is there for the tests; left out,
        it is Nadi's own account."""
        self.root = root
        self.uid = os.getuid() if uid is None else uid
        self.watched = {(s["scope"], s["unit"]): s["key"] for s in services if s["scope"] != "probe"}
        self.prev = {}        # pid -> (start_ticks, cpu_ticks)
        self.prev_mono = None
        self.owner = {}       # pid -> (start_ticks, user name)
        self.users = None
        try:
            self.hz = os.sysconf("SC_CLK_TCK")
            self.page = os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError, AttributeError):
            self.hz, self.page = 100, 4096

    def _user(self, pid, start):
        cached = self.owner.get(pid)
        if cached and cached[0] == start:
            return cached[1]
        if self.users is None:
            self.users = parse_passwd(self.root.all_text("/etc/passwd"))
        try:
            uid = os.stat(self.root.p("/proc/%d" % pid)).st_uid
        except OSError:
            return None
        name = self.users.get(uid, str(uid))
        self.owner[pid] = (start, name)
        return name

    def _service(self, pid):
        if not self.watched:
            return None
        return service_key(self.root.all_text("/proc/%d/cgroup" % pid), self.uid, self.watched)

    def sample(self, mono):
        r = self.root
        pids = [int(n) for n in r.listdir("/proc") if n.isdigit()]
        dt = (mono - self.prev_mono) if self.prev_mono is not None else None
        cur = {}
        rows = []
        for pid in pids:
            data = r.small("/proc/%d/stat" % pid)
            if not data:
                continue
            parsed = parse_pid_stat(data.decode("utf-8", "replace"))
            if parsed is None:
                continue
            name, ticks, start, rss = parsed
            cur[pid] = (start, ticks)
            cpu = None
            before = self.prev.get(pid)
            if dt and dt > 0 and before and before[0] == start:
                cpu = round(max(0.0, (ticks - before[1]) / float(self.hz) / dt * 100.0), 1)
            rows.append((pid, name, cpu, rss * self.page, start))
        self.prev = cur
        self.prev_mono = mono
        for pid in list(self.owner):
            if pid not in cur:
                del self.owner[pid]

        def item(row):
            pid, name, cpu, mem, start = row
            return {"pid": pid, "name": name, "user": self._user(pid, start), "service": self._service(pid),
                    "cpu_pct": cpu, "mem": mem}

        by_cpu = sorted((x for x in rows if x[2]), key=lambda x: -x[2])[:self.TOP]
        by_mem = sorted((x for x in rows if x[3] > 0), key=lambda x: -x[3])[:self.TOP]
        return {"count": len(rows), "by_cpu": [item(x) for x in by_cpu], "by_mem": [item(x) for x in by_mem]}


# ---------------------------------------------------------------- host


def tidy_cpu_model(text):
    """'Intel(R) Core(TM) i5-8250U CPU @ 1.60GHz' -> 'Intel Core i5-8250U'."""
    if not text:
        return None
    text = re.sub(r"\((R|TM|r|tm)\)", "", text)
    text = re.sub(r"\s+@\s+[\d.]+\s*GHz", "", text)
    text = re.sub(r"\bCPU\b", "", text)
    return " ".join(text.split()) or None


def read_timezone(root):
    try:
        target = os.readlink(root.p("/etc/localtime"))
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return root.text("/etc/timezone")


def read_host(root):
    """The parts of `host` that don't change while the machine is up."""
    r = root
    os_name = None
    for line in (r.all_text("/etc/os-release") or "").split("\n"):
        if line.startswith("PRETTY_NAME="):
            os_name = line.split("=", 1)[1].strip().strip('"')
            break
    cpu_model = None
    m = re.search(r"^model name\s*:\s*(.+)$", r.all_text("/proc/cpuinfo") or "", re.M)
    if m:
        cpu_model = tidy_cpu_model(m.group(1))
    return {
        "name": r.text("/proc/sys/kernel/hostname"),
        "model": r.text("/sys/class/dmi/id/product_name"),
        "os": os_name,
        "kernel": r.text("/proc/sys/kernel/osrelease"),
        "cpu_model": cpu_model,
        "boot_ts": parse_btime(r.all_text("/proc/stat")),
        "uptime_s": None,
        "tz": read_timezone(r),
    }


def read_uptime(root):
    text = root.text("/proc/uptime")
    try:
        return int(float(text.split()[0]))
    except (AttributeError, IndexError, ValueError):
        return None


def read_boot_id(root):
    return root.text("/proc/sys/kernel/random/boot_id")
