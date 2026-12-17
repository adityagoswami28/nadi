"""The heart of Nadi: the 2-second sampler, the slow background workers, the snapshot.

- Sampler thread: every 2 s reads files only (/proc, /sys), works out the
  verdict, feeds history and the event log, and hands a `tick` to the stream.
  Every 5th pass (10 s) it also does the slightly dearer file reads (battery,
  fans, SSD, process list, disk space).
- Two worker threads run everything that needs another program, on slow
  cadences with timeouts: "quick" (30-60 s checks) and "heavy" (hourly ones).
"""

import collections
import json
import math
import os
import threading
import time

from . import VERSION, actions, alerts, collect, config, demos, events, forecast, rules, slow, uptime
from .store import History, SERIES
from .util import safe

TICK_S = 2.0
FULL_EVERY = 5            # every 5th tick is a full one (10 s)
BATTERY_EVERY = 3         # while plugged in, read the battery every 3rd full tick (30 s)
MAX_STREAMS = 24
SINCE_TRUST_S = 900       # after a restart, issues keep their "since" if Nadi was away no longer than this
RECHECK_S = 10            # a first bad reading (service, door, share) is looked at again this soon before it is believed
TICK_KEYS = ("ts", "verdict", "cpu", "mem", "temps", "battery", "net_io", "disk_io")

_NULL_CPU = {"pct": None, "load": None, "cores": None, "threads": None,
             "mhz_avg": None, "mhz_max": None, "per_thread": []}
_NULL_TEMPS = {"cpu_c": None, "cpu_crit_c": None, "sensors": [], "cores": [], "fans": []}
_NULL_BATTERY = {"present": False, "pct": None, "status": None, "on_ac": None, "health_pct": None,
                 "cycles": None, "energy_now_wh": None, "energy_full_wh": None, "design_wh": None,
                 "voltage_v": None, "power_w": None, "time_left_s": None,
                 "charger": {"online": None, "kind": None, "max_w": None}}
_NULL_PING = {"gateway_ms": None, "internet_ms": None, "internet_ok": None}


def _share_view(spec, ok, detail):
    """One share as the snapshot shows it. The folder it needs on the server stays out of it."""
    return {"key": spec["key"], "label": spec["label"], "what": spec["what"], "ok": ok, "detail": detail,
            "user": spec["user"], "share": spec["share"], "host": spec["host"], "address": spec["address"],
            "links": config.share_links(spec)}


def _finite(obj):
    """The same data with every NaN and Infinity turned into None."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {key: _finite(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(value) for value in obj]
    return obj


def dumps(obj):
    """JSON bytes for the API. Never NaN or Infinity: a browser's JSON.parse refuses those,
    and one odd reading would then blank the whole page. An odd number becomes null."""
    try:
        text = json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except ValueError:
        text = json.dumps(_finite(obj), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return text.encode("utf-8", "replace")


class Hub:
    """Hands stream messages from the sampler to the client threads."""

    def __init__(self, limit=MAX_STREAMS):
        self.cond = threading.Condition()
        self.limit = limit
        self.clients = 0
        self.seq = 0
        self.recent = collections.deque(maxlen=8)   # (seq, bytes)
        self.closed = False

    def join(self):
        with self.cond:
            if self.closed or self.clients >= self.limit:
                return False
            self.clients += 1
            return True

    def leave(self):
        with self.cond:
            self.clients = max(0, self.clients - 1)

    def publish(self, event, data):
        payload = b"event: " + event.encode("ascii") + b"\ndata: " + data + b"\n\n"
        with self.cond:
            self.seq += 1
            self.recent.append((self.seq, payload))
            self.cond.notify_all()

    def wait(self, after, timeout):
        """Messages newer than `after`: (last_seq, [bytes]). Empty on timeout; None when closing."""
        with self.cond:
            if not self.closed and self.seq <= after:
                self.cond.wait(timeout)
            if self.closed:
                return None
            fresh = [(s, p) for s, p in self.recent if s > after]
        if not fresh:
            return (after, [])
        return (fresh[-1][0], [p for _s, p in fresh])

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()


class Task:
    def __init__(self, name, every, fn, first_after=0.0):
        self.name = name
        self.every = every
        self.fn = fn
        self.next_at = time.monotonic() + first_after


class App:
    def __init__(self, settings, watch, store, root):
        self.settings = settings
        self.watch = watch
        self.store = store
        self.root = root
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.hub = Hub()
        self.history = History(store)

        self.cpu = collect.CpuCollector(root)
        self.temps = collect.TempsCollector(root, safe("core_kinds", self.cpu.core_kinds, {}))
        self.net = collect.NetCollector(root)
        self.disk = collect.DiskCollector(root)
        self.procs = collect.ProcsCollector(root, watch["services"])

        self.host = safe("host", lambda: collect.read_host(root), {}) or {}
        if getattr(settings, "name", None):
            self.host["name"] = settings.name      # the settings file may give the server a display name
        self.nvme_model = safe("nvme_model", lambda: collect.read_nvme_model(root))
        self.boot_id = safe("boot_id", lambda: collect.read_boot_id(root))

        saved = safe("saved", lambda: store.get("tracker"))
        self.rule_state = {"since": self._saved_since(saved, safe("saved", lambda: store.get("last_seen")))}
        self.tracker = events.Tracker(saved)
        self.max_age_h = {j["key"]: j["max_age_h"] for j in watch["jobs"] if j.get("max_age_h")}
        self.marks = watch.get("thresholds") or rules.check_thresholds(None)
        self.alerter = alerts.Alerter(watch.get("alerts") or alerts.check_settings(None), self.host.get("name"),
                                      memory=store)
        self.agent = actions.Agent(watch.get("actions") or actions.check_settings(None), store,
                                   port=settings.port, name=getattr(settings, "name", None), watch=watch,
                                   on_event=self.reload_events)
        # The list of demo servers and its stop button, and the buttons of the watched services.
        # Without [actions.demos] and without `buttons` nothing of it ever runs.
        self.demos = demos.Demos(watch.get("actions") or actions.check_settings(None), store, root,
                                 port=settings.port, on_event=self.reload_events,
                                 watched=[s["unit"] for s in watch["services"] if s["scope"] == "user"],
                                 services=watch["services"])
        self._services_lock = threading.Lock()      # one services check at a time (_task_services)
        self.events = []
        self.slow_ready = threading.Event()
        self.started_mono = time.monotonic()
        self.last_tick = 0.0
        self.ticks = 0
        self._history_cache = {}

        # The latest of every top-level key of the snapshot.
        self.sec = {
            "ts": None,
            "verdict": {"level": "ok", "headline": rules.HEADLINES["ok"], "summary": "Just getting started.",
                        "issues": []},
            "cpu": dict(_NULL_CPU), "mem": collect.parse_meminfo(""), "temps": dict(_NULL_TEMPS),
            "battery": dict(_NULL_BATTERY),
            "net_io": {"rx_bps": None, "tx_bps": None}, "disk_io": {"read_bps": None, "write_bps": None},
            "disks": [], "procs": {"count": None, "by_cpu": [], "by_mem": []},
            "nvme": {"model": self.nvme_model, "temp_c": None, "warn_c": None, "crit_c": None},
            "uptime_s": None,
            "net_files": {"iface": None, "ip": None, "rx_total": None, "tx_total": None,
                          "wireless": False, "quality_pct": None, "signal_dbm": None},
        }
        # What the workers found (replaced whole, under the lock).
        self.slow = {
            "services": [slow.service_from_props(s, None) if s["scope"] != "probe" else
                         {"key": s["key"], "label": s["label"], "what": s.get("what", ""), "scope": "probe",
                          "state": None, "ok": None, "since": None, "mem": None,
                          "auto_restart": None, "restarts": None, "stopped_by": None, "can": []}
                         for s in watch["services"]],
            "doors": [{"key": d["key"], "label": d["label"], "what": d.get("what", ""), "ok": None, "detail": None}
                      for d in watch["doors"]],
            "shares": [_share_view(s, None, None) for s in watch["shares"]],
            "jobs": [{"key": j["key"], "label": j["label"], "what": j.get("what", ""), "scope": j["scope"],
                      "last_ts": None, "last_ok": None, "next_ts": None, "running": False}
                     for j in watch["jobs"]],
            "failed_units": None,      # not asked yet
            "wifi": None, "ping": dict(_NULL_PING), "tailscale": None,
            "folders": {"ts": None, "base": self._folders_base(), "items": []},
            "updates": {"pending": None, "security": None, "reboot_required": None, "last_run_ts": None},
            "forecast": forecast.empty(),
            "uptime": uptime.empty(),
        }
        self._battery_age = BATTERY_EVERY
        self._plugged = None
        self._misses = {}          # what failed to refresh -> how many times in a row
        self._probe_seen = {}      # probe key -> (state, since)
        self._lan_fails = 0
        self._doubts = set()       # what gave one bad reading after a good one, and is being looked at again
        known = safe("saved", lambda: store.get("jobs"))
        self._job_known = known if isinstance(known, dict) else {}

    def _folders_base(self):
        return os.path.abspath(os.path.expanduser(self.watch["folders"].get("base", "~")))

    # ------------------------------------------------------------ start and stop

    def start(self):
        """Prime the counters, take a first full sample, then start the threads."""
        now = time.time()
        boot_ts = self.host.get("boot_ts")
        # The gap since Nadi last ran goes into the uptime record, before boot_events moves the marks on.
        safe("uptime", lambda: uptime.note_start(self.store, now, self.boot_id, self.store.get("last_seen"),
                                                 self.store.get("boot_id"), boot_ts))
        # Every use of the store is guarded: a full disk or a damaged file costs the history,
        # never the live readings.
        woke = safe("boot_events", lambda: events.boot_events(self.store, self.boot_id, boot_ts, now), [])
        for ev in woke:
            safe("event", lambda ev=ev: self.store.add_event(
                ev["ts"], ev["level"], ev["kind"], ev["title"], ev["detail"]))
        safe("alerter", self.alerter.start)
        if woke:
            safe("alerts", lambda: self.alerter.notify(woke, self.sec["verdict"]))
        self.events = safe("events", lambda: self.store.recent_events(40), None) or []

        mono = time.monotonic()
        safe("cpu", self.cpu.sample)
        safe("net_io", lambda: self.net.io(mono))
        safe("disk_io", lambda: self.disk.io(mono))
        safe("procs", lambda: self.procs.sample(mono))
        if not self.stop.wait(0.5):
            safe("tick", lambda: self.tick(True))

        threading.Thread(target=self._sample_loop, name="nadi-sampler", daemon=True).start()
        folders = self.watch["folders"]
        quick = [
            Task("net", 30, self._task_net),
            Task("tailscale", 30, self._task_tailscale),
            Task("services", 30, self._task_services),
            Task("doors", 30, self._task_doors),
            Task("jobs", 60, self._task_jobs),
        ]
        heavy = [
            Task("updates", 3600, self._task_updates, first_after=20),
            Task("folders", max(300, int(folders.get("every_s", 3600))), self._task_folders,
                 first_after=float(folders.get("first_after_s", 60))),
            Task("outlook", 3600, self._task_outlook, first_after=30),
        ]
        threading.Thread(target=self._work_loop, args=(quick, self.slow_ready), name="nadi-quick",
                         daemon=True).start()
        threading.Thread(target=self._work_loop, args=(heavy, None), name="nadi-heavy", daemon=True).start()

    def shutdown(self):
        self.stop.set()
        self.hub.close()
        safe("alerter", self.alerter.stop)
        safe("flush", self.history.flush)
        safe("save", self._save_state)

    @staticmethod
    def _saved_since(saved, last_seen):
        """Since when each issue has been showing, from before a restart (a deploy, a reboot).

        Only when Nadi was away for a few minutes at most; after a longer silence nobody
        knows what happened in between, so every issue starts its clock again.
        """
        since = saved.get("since") if isinstance(saved, dict) else None
        if not isinstance(since, dict) or not isinstance(last_seen, (int, float)):
            return {}
        if not 0 <= time.time() - last_seen <= SINCE_TRUST_S:
            return {}
        return {str(k): float(v) for k, v in since.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)}

    def _save_state(self):
        state = self.tracker.state()
        state["since"] = dict(self.rule_state.get("since") or {})
        self.store.set("tracker", state)
        self.tracker.dirty = False
        self.store.set("last_seen", time.time())

    # ------------------------------------------------------------ the sampler

    def _sample_loop(self):
        while True:
            # Sample in the middle of each 2-second slot of the clock (odd seconds),
            # so every history bucket gets exactly one sample and none is skipped.
            now = time.time()
            delay = (math.floor((now - TICK_S / 2) / TICK_S) + 1) * TICK_S + TICK_S / 2 - now
            if delay < TICK_S / 4:
                delay += TICK_S
            if self.stop.wait(delay):
                return
            self.ticks += 1
            safe("tick", lambda: self.tick(self.ticks % FULL_EVERY == 0))

    def tick(self, full):
        root = self.root
        now = time.time()
        mono = time.monotonic()
        new = {"ts": round(now, 1)}
        new["cpu"] = safe("cpu", self.cpu.sample, None) or dict(_NULL_CPU)
        new["mem"] = safe("mem", lambda: collect.read_mem(root), None) or collect.parse_meminfo("")
        new["temps"] = safe("temps", lambda: self.temps.read(full), None) or dict(_NULL_TEMPS)
        new["net_io"] = safe("net_io", lambda: self.net.io(mono), None) or {"rx_bps": None, "tx_bps": None}
        new["disk_io"] = safe("disk_io", lambda: self.disk.io(mono), None) or {"read_bps": None, "write_bps": None}
        if full:
            # The battery read is the dearest one (it asks the embedded controller), so
            # while plugged in it runs every 30 s. On battery, or the moment the plug
            # is pulled or put back, it runs on every full tick.
            plugged = safe("on_ac", lambda: collect.read_on_ac(root))
            self._battery_age += 1
            if self._battery_age >= BATTERY_EVERY or plugged is not True or plugged != self._plugged:
                new["battery"] = safe("battery", lambda: collect.read_battery(root), None) or dict(_NULL_BATTERY)
                self._battery_age = 0
            self._plugged = plugged
            new["disks"] = safe("disks", self.disk.usage, None) or []
            new["procs"] = safe("procs", lambda: self.procs.sample(mono), None) or {
                "count": None, "by_cpu": [], "by_mem": []}
            new["uptime_s"] = safe("uptime", lambda: collect.read_uptime(root))
            nvme = {"model": self.nvme_model}
            nvme.update(self.temps.ssd)
            new["nvme"] = nvme
            new["net_files"] = safe("net_files", self._net_files, None) or self.sec["net_files"]

        with self.lock:
            self.sec.update(new)
            view = self._assemble()

        verdict, issues = rules.evaluate(view, self.rule_state, now, self.max_age_h, self.marks)
        if self.agent.enabled:
            # an issue that has an agent thread says so; a thread whose issue is over is forgotten
            for shown in verdict["issues"]:
                shown["thread"] = safe("thread", lambda k=shown["key"]: self.agent.thread_for(k))
            if full:
                # what the rules could not judge this time keeps its thread (the agent checks key by key)
                safe("threads", lambda: self.agent.forget({i["key"] for i in issues}, self.rule_state.get("blind")))
        fresh = []
        if self.slow_ready.is_set() or mono - self.started_mono > 90:
            quiet = self.rule_state.get("quiet")
            fresh = self.tracker.update(issues, now, self.rule_state.get("blind"), quiet)
            if quiet:
                safe("alerts", lambda: self.alerter.forget(quiet))
        for ev in fresh:
            safe("event", lambda ev=ev: self.store.add_event(
                ev["ts"], ev["level"], ev["kind"], ev["title"], ev["detail"]))
        if fresh:
            self.reload_events()
            safe("alerts", lambda: self.alerter.notify(fresh, verdict))
        if self.tracker.dirty and (fresh or full):
            safe("save", self._save_state)

        with self.lock:
            self.sec["verdict"] = verdict
        self.last_tick = now

        if safe("history", lambda: self.history.add(now, self._history_values(view)), False):
            safe("minute", lambda: self._each_minute(now))

        if self.hub.clients > 0:
            view["verdict"] = verdict
            view["events"] = self.events
            self.hub.publish("tick", dumps({k: view[k] for k in TICK_KEYS}))
            if full:
                view.pop("failed_units", None)
                self.hub.publish("snapshot", dumps(view))

    def reload_events(self):
        """Read the journal again after something was written to it."""
        recent = safe("events", lambda: self.store.recent_events(40), None)
        if recent is not None:
            self.events = recent

    def _each_minute(self, now):
        self.store.set("last_seen", now)
        if int(now // 60) % 60 == 0:
            self.store.prune(now)

    def _net_files(self):
        """The file-only parts of `net`: which interface, its address, totals, link quality."""
        self.net.refresh_route()
        quality, signal = self.net.link()
        rx, tx = self.net.totals
        return {"iface": self.net.iface, "ip": self.net.ip(), "rx_total": rx, "tx_total": tx,
                "wireless": self.net.is_wireless(), "quality_pct": quality, "signal_dbm": signal}

    @staticmethod
    def _history_values(view):
        cpu, mem, temps = view["cpu"], view["mem"], view["temps"]
        load = cpu.get("load") or [None]
        root_disk = next((d for d in view["disks"] if d["mount"] == "/"), None)
        rpms = [f["rpm"] for f in temps.get("fans") or [] if f.get("rpm") is not None]
        values = {
            "cpu_pct": cpu.get("pct"), "mem_pct": mem.get("pct"), "swap_pct": mem.get("swap_pct"),
            "temp_c": temps.get("cpu_c"), "load1": load[0],
            "rx_bps": view["net_io"].get("rx_bps"), "tx_bps": view["net_io"].get("tx_bps"),
            "read_bps": view["disk_io"].get("read_bps"), "write_bps": view["disk_io"].get("write_bps"),
            "disk_pct": root_disk["pct"] if root_disk else None,
            "batt_pct": view["battery"].get("pct"),
            "fan_rpm": max(rpms) if rpms else None,
            "ssd_c": view["nvme"].get("temp_c"),
        }
        return tuple(values[name] for name in SERIES)

    # ------------------------------------------------------------ the snapshot

    def _assemble(self):
        """The full snapshot from the latest pieces. Call with the lock held."""
        sec, slw = self.sec, self.slow
        host = dict(self.host)
        host["uptime_s"] = sec["uptime_s"]
        files = sec["net_files"]
        wifi = None
        if files["wireless"]:
            iw = slw["wifi"] or {}
            signal = files["signal_dbm"] if files["signal_dbm"] is not None else iw.get("signal_dbm")
            wifi = {"ssid": iw.get("ssid"), "band": iw.get("band"), "freq_mhz": iw.get("freq_mhz"),
                    "signal_dbm": signal, "quality_pct": files["quality_pct"],
                    "rx_mbps": iw.get("rx_mbps"), "tx_mbps": iw.get("tx_mbps")}
        return {
            "ts": sec["ts"],
            "version": VERSION,
            "host": host,
            "verdict": sec["verdict"],
            "cpu": sec["cpu"],
            "mem": sec["mem"],
            "disks": sec["disks"],
            "disk_io": sec["disk_io"],
            "folders": slw["folders"],
            "nvme": sec["nvme"],
            "battery": sec["battery"],
            "temps": sec["temps"],
            "net_io": sec["net_io"],
            "net": {
                "iface": files["iface"], "ip": files["ip"],
                "rx_total": files["rx_total"], "tx_total": files["tx_total"],
                "wifi": wifi,
                "ping": slw["ping"],
                "tailscale": slw["tailscale"] or {"state": None, "ip": None, "name": None, "peers": []},
            },
            "services": slw["services"],
            "doors": slw["doors"],
            "shares": slw["shares"],
            "jobs": slw["jobs"],
            "updates": slw["updates"],
            "procs": sec["procs"],
            "events": self.events,
            "forecast": slw["forecast"],
            "uptime": slw["uptime"],
            "thresholds": self.marks,
            "actions": {"agent": self.agent.enabled, "demos": self.demos.enabled,
                        "services": bool(self.demos.buttons)},
            "demos": self.demos.view(),
            "failed_units": slw["failed_units"],
        }

    def snapshot(self):
        with self.lock:
            snap = self._assemble()
        snap.pop("failed_units", None)
        return snap

    def snapshot_json(self):
        return dumps(self.snapshot())

    def health(self):
        now = time.time()
        return {"ok": (now - self.last_tick) < 15, "ts": round(now, 1), "version": VERSION}

    def health_json(self):
        return dumps(self.health())

    def history_json(self, range_name):
        ttl = {"live": 1.0, "1h": 5.0}.get(range_name, 30.0)
        mono = time.monotonic()
        cached = self._history_cache.get(range_name)
        if cached and cached[0] > mono:
            return cached[1]
        data = dumps(self.history.query(range_name, time.time()))
        self._history_cache[range_name] = (mono + ttl, data)
        return data

    # ------------------------------------------------------------ the workers

    def _work_loop(self, tasks, ready):
        while not self.stop.is_set():
            mono = time.monotonic()
            for task in tasks:
                if self.stop.is_set():
                    return
                if task.next_at <= mono:
                    again = safe("task:" + task.name, task.fn)     # a task may ask for an early second look
                    early = isinstance(again, (int, float)) and not isinstance(again, bool) and 0 < again < task.every
                    task.next_at = time.monotonic() + (again if early else task.every)
            if ready is not None:
                ready.set()
            wait = min(t.next_at for t in tasks) - time.monotonic()
            if self.stop.wait(max(0.5, wait)):
                return

    def _put(self, key, value):
        with self.lock:
            self.slow[key] = value

    def _missed(self, what, failed, limit=3):
        """Count failures in a row. True once a reading is too old to keep showing."""
        if not failed:
            self._misses.pop(what, None)
            return False
        self._misses[what] = self._misses.get(what, 0) + 1
        return self._misses[what] >= limit

    def _doubt(self, key, ok, was_ok):
        """Should this bad reading wait for a second look? Yes, once, when the one before was good.

        One check can land in the few seconds a service or Tailscale takes to restart during
        its own update; that is not "down". The task keeps the old reading and runs again
        after RECHECK_S; a second bad reading is believed. A real outage shows 10 s later.
        """
        if ok is False and was_ok is True and key not in self._doubts:
            self._doubts.add(key)
            return True
        self._doubts.discard(key)
        return False

    def _task_net(self):
        iface = self.net.iface
        if iface and self.net.is_wireless():
            link = slow.iw_link(iface)
            if link is not None or self._missed("wifi", link is None):
                self._put("wifi", link)
            if link is not None:
                self._missed("wifi", False)
        gateway = self.net.gateway
        gateway_ms = None
        if gateway:
            gateway_ms = slow.ping(gateway)
            if gateway_ms is None and not self.stop.is_set():
                gateway_ms = slow.ping(gateway)
        target = str(self.watch["ping"].get("internet", "1.1.1.1"))
        internet_ms = slow.ping(target)
        if internet_ms is None and not self.stop.is_set():
            internet_ms = slow.ping(target)
        self._put("ping", {"gateway_ms": gateway_ms, "internet_ms": internet_ms,
                           "internet_ok": internet_ms is not None})

    def _task_tailscale(self):
        status = slow.tailscale_status()
        if status is not None:
            was = (self.slow["tailscale"] or {}).get("state")
            if self._doubt("tailscale", status.get("state") == "Running", was == "Running"):
                return RECHECK_S
        if status is not None or self._missed("tailscale", status is None):
            self._put("tailscale", status)      # after three misses in a row: unknown, not a stale "Running"
        if status is not None:
            self._missed("tailscale", False)
        return None

    def act_service(self, key, do, who):
        """A press on a watched service's button: (http_status, body), as in API.md "Service
        buttons". The services are looked at again before the answer goes out, so the answer and
        the next snapshot say the same."""
        status, body = self.demos.act_service(key, do, who)
        if status in (200, 409, 502):
            safe("services", self._task_services)
        if status == 200:
            body["service"] = next((s for s in self.slow["services"] if s["key"] == key), None)
        return status, body

    def _task_services(self):
        # Also called after a press (act_service). One at a time, so that a check which began
        # before the press can never write its older reading over the newer one.
        with self._services_lock:
            return self._look_at_services()

    def _look_at_services(self):
        specs = self.watch["services"]
        props = {}
        gave_up = {}
        look = self.demos.begin_look() if self.demos.on else 0
        for scope in ("system", "user"):
            units = [s["unit"] for s in specs if s["scope"] == scope]
            props[scope] = slow.systemctl_show(units, user=(scope == "user"))
            gave_up[scope] = self._missed("services." + scope, bool(units) and props[scope] is None)
        before = {s["key"]: s for s in self.slow["services"]}
        now = time.time()
        out = []
        again = False
        for spec in specs:
            was = before[spec["key"]]
            if spec["scope"] == "probe":
                ok = slow.probe(spec["url"], spec.get("expect"))
                if self._doubt("service." + spec["key"], ok, was["ok"]):
                    out.append(was)
                    again = True
                    continue
                state = "healthy" if ok else "down"
                seen = self._probe_seen.get(spec["key"])
                if seen is None:
                    seen = (state, None)            # we don't know since when
                elif seen[0] != state:
                    seen = (state, now)             # we saw it change
                self._probe_seen[spec["key"]] = seen
                out.append({"key": spec["key"], "label": spec["label"], "what": spec.get("what", ""),
                            "scope": "probe", "state": state, "ok": ok, "since": seen[1], "mem": None,
                            "auto_restart": None, "restarts": None, "stopped_by": None, "can": []})
            elif props[spec["scope"]] is None:
                # systemctl did not answer: keep what we knew, but not for long.
                out.append(slow.service_from_props(spec, None) if gave_up[spec["scope"]]
                           else before[spec["key"]])
            else:
                found = props[spec["scope"]].get(spec["unit"])
                entry = slow.service_from_props(spec, found)
                if spec["scope"] == "user" and self.demos.on:
                    # Demos are units of the user's own service manager. A system unit may have the same name.
                    entry["stopped_by"], late = self.demos.stopped_by(spec["unit"], found, look)
                    if late and entry["ok"] is False:
                        entry, again = was, True        # read before a stop or a start that is over by now
                    entry["can"] = self.demos.offers(spec, entry)
                if entry["stopped_by"]:
                    self._doubts.discard("service." + spec["key"])      # meant to be down: no second look
                elif self._doubt("service." + spec["key"], entry["ok"], was["ok"]):
                    entry, again = was, True
                out.append(entry)
        self._put("services", out)
        return RECHECK_S if again else None

    def _task_doors(self):
        # One read of the kernel's listening sockets serves the doors, the shares and the demos.
        sockets = collect.read_listen_sockets(self.root)
        listeners = None if sockets is None else {port for port, _uid, _inode in sockets}
        if self.demos.enabled:
            safe("demos", lambda: self.demos.refresh(sockets))
        before = {d["key"]: d for d in self.slow["doors"]}
        with self.lock:
            tailscale = self.slow["tailscale"]
            ping = self.slow["ping"]
            wifi = self.slow["wifi"] or {}
            files = dict(self.sec["net_files"])
        out = []
        again = False
        for spec in self.watch["doors"]:
            ok, detail = None, None
            if spec["check"] == "port":
                if listeners is not None:
                    ok = spec["port"] in listeners
                    detail = ("Listening on port %d" if ok else "Nothing is listening on port %d") % spec["port"]
                    if self._doubt("door." + spec["key"], ok, before[spec["key"]]["ok"]):
                        ok, detail, again = True, before[spec["key"]]["detail"], True
            elif spec["check"] == "tailscale":
                if tailscale is not None:
                    ok = tailscale.get("state") == "Running"
                    if ok:
                        detail = "Connected as %s" % tailscale["ip"] if tailscale.get("ip") else "Connected"
                    else:
                        detail = "Tailscale is not connected"
            elif spec["check"] == "lan":
                ip = files.get("ip")
                gateway = self.net.gateway
                if ip and gateway and ping.get("gateway_ms") is not None:
                    self._lan_fails = 0
                    ok = True
                    ssid = wifi.get("ssid")
                    detail = ("On %s as %s" % (ssid, ip)) if ssid else "On the home network as %s" % ip
                else:
                    # One lost ping is not a closed door; two checks in a row are.
                    self._lan_fails += 1
                    if self._lan_fails >= 2:
                        ok = False
                        if not ip:
                            detail = "The server has no address on the home network"
                        elif not gateway:
                            detail = "The server has lost its route to the home router"
                        else:
                            detail = "The home router is not answering"
                    else:
                        ok, detail = before[spec["key"]]["ok"], before[spec["key"]]["detail"]
            out.append({"key": spec["key"], "label": spec["label"], "what": spec.get("what", ""),
                        "ok": ok, "detail": detail})
        self._put("doors", out)
        again = self._look_at_shares(listeners) or again
        return RECHECK_S if again else None

    def _look_at_shares(self, listeners):
        """Can each network folder be opened? True when one of them wants an early second look.

        Two things must hold: something listens on Samba's port and, when the settings name a
        `path`, a drive is mounted there. Without the drive Samba can still answer, with an empty folder.
        """
        specs = self.watch["shares"]
        if not specs:
            return False
        mounts = collect.read_mount_points(self.root) if any(s["path"] for s in specs) else None
        before = {s["key"]: s for s in self.slow["shares"]}
        out = []
        again = False
        for spec in specs:
            was = before[spec["key"]]
            heard = None if listeners is None else spec["port"] in listeners
            mounted = True if not spec["path"] else None if mounts is None else spec["path"] in mounts
            if heard is False:
                ok, detail = False, "Nothing is listening on port %d" % spec["port"]
            elif mounted is False:
                ok, detail = False, "The drive is not connected to the server"
            elif heard and mounted:
                ok, detail = True, "Ready"
            else:
                ok, detail = None, None             # half of it could not be read: not known
            if self._doubt("share." + spec["key"], ok, was["ok"]):
                ok, detail, again = True, was["detail"], True
            out.append(_share_view(spec, ok, detail))
        self._put("shares", out)
        return again

    def _task_jobs(self):
        specs = self.watch["jobs"]
        before = {j["key"]: j for j in self.slow["jobs"]}
        out = []
        changed = False
        for scope in ("system", "user"):
            mine = [s for s in specs if s["scope"] == scope]
            units = []
            for s in mine:
                units += [s["unit"] + ".timer", s["unit"] + ".service"]
            props = slow.systemctl_show(units, user=(scope == "user"))
            for s in mine:
                if props is None:
                    out.append(before[s["key"]])
                    continue
                known = self._job_known.get(s["key"])
                job = slow.job_from_props(s, props.get(s["unit"] + ".timer"),
                                          props.get(s["unit"] + ".service"), known)
                if job["last_ok"] is not None and [job["last_ts"], job["last_ok"]] != known:
                    self._job_known[s["key"]] = [job["last_ts"], job["last_ok"]]
                    changed = True
                out.append(job)
        order = {s["key"]: i for i, s in enumerate(specs)}
        out.sort(key=lambda j: order.get(j["key"], 0))
        self._put("jobs", out)
        if changed:
            safe("save", lambda: self.store.set("jobs", self._job_known))

        failed = slow.failed_units()
        if failed is not None:
            watched = set(s["unit"] for s in self.watch["services"] if s.get("unit"))
            for s in specs:
                watched.add(s["unit"] + ".service")
                watched.add(s["unit"] + ".timer")
            self._put("failed_units", [u for u in failed if u not in watched][:20])

        # Two cheap file checks that belong with the updates.
        root = self.root
        stamp = None
        try:
            stamp = os.stat(root.p("/var/lib/apt/periodic/unattended-upgrades-stamp")).st_mtime
        except OSError:
            pass
        with self.lock:
            updates = dict(self.slow["updates"])
            updates["reboot_required"] = (root.exists("/var/run/reboot-required")
                                          or root.exists("/run/reboot-required"))
            updates["last_run_ts"] = round(stamp, 1) if stamp is not None else None
            self.slow["updates"] = updates

    def _task_updates(self):
        counts = slow.apt_check()
        if counts is None:
            return
        with self.lock:
            updates = dict(self.slow["updates"])
            updates["pending"], updates["security"] = counts
            self.slow["updates"] = updates

    def _task_outlook(self):
        """Once an hour: where the disk and the battery are heading, and the uptime record.
        Both read rows the history file already has."""
        now = time.time()
        with self.lock:
            view = self._assemble()
        self._put("forecast", safe("forecast", lambda: forecast.compute(self.store, now, view, self.marks), None)
                  or forecast.empty())
        self._put("uptime", safe("uptime", lambda: uptime.compute(self.store, now), None) or uptime.empty())

    def _task_folders(self):
        base = self._folders_base()
        cfg = self.watch["folders"]
        items = slow.folder_sizes(base, int(cfg.get("top", 10)), float(cfg.get("timeout_s", 180)))
        if items is None:
            return          # quietly keep what we had
        self._put("folders", {"ts": round(time.time(), 1), "base": base, "items": items})
