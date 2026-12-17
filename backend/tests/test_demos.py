"""Demos: finding the servers left running, and stopping or starting one.

The kernel's side is a made-up /proc and /sys/fs/cgroup in a throwaway folder (`Machine`),
systemctl is a stand-in that remembers every call (`Systemd`), and no signal is ever sent
to a real process except in the one test at the end, which starts its own children.
"""

import hashlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from nadi import actions, collect, demos
from nadi.store import Store
from nadi.util import ConfigError, Root

NOW = 1797222662.1
BOOT = 1796800000
UID = 1000
NADI = 4242                 # Nadi's own process in the made-up machine
NADI_PORT = 10800
HOME = "/home/you"
PROJECTS = HOME + "/projects"
USER = "/user.slice/user-1000.slice/user@1000.service"
SESSION = "/user.slice/user-1000.slice/session-3.scope"       # a terminal someone logged in at
WHO = {"can_act": True, "name": "Asha", "device": "phone", "why": None}


def service(name, slice_="app.slice"):
    return "%s/%s/%s" % (USER, slice_, name)


class Machine:
    """A made-up Linux machine: just the files Nadi reads to find demos."""

    def __init__(self, test):
        self.tmp = tempfile.mkdtemp(prefix="nadi-demos-")
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Root(self.tmp)
        self.inode = 9000
        self.lines = {False: [], True: []}          # IPv6? -> lines of /proc/net/tcp
        self.groups = {}                            # control group path -> [pid]
        self.write("/proc/stat", "cpu  1 2 3 4\nbtime %d\n" % BOOT)
        self._net()

    def path(self, path):
        return os.path.join(self.tmp, path.lstrip("/"))

    def write(self, path, text):
        full = self.path(path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as fh:
            fh.write(text)

    def _net(self):
        self.write("/proc/net/tcp", "  sl  local_address rem_address   st ...\n" + "".join(self.lines[False]))
        self.write("/proc/net/tcp6", "  sl  local_address remote_address st ...\n" + "".join(self.lines[True]))

    def listen(self, port, uid=UID, v6=False, state="0A"):
        """One line in the kernel's list of sockets. Returns the socket's inode."""
        self.inode += 1
        zero = "0" * (32 if v6 else 8)
        self.lines[v6].append("   0: %s:%04X %s:0000 %s 00000000:00000000 00:00000000 00000000  %4d        0 %d "
                              "1 0000000000000000 100 0 0 10 0\n" % (zero, port, zero, state, uid, self.inode))
        self._net()
        return self.inode

    def stat(self, pid, start=5000, rss=1000, state="S", name="node"):
        self.write("/proc/%d/stat" % pid, "%d (%s) %s 1 %d %d 0 -1 4194560 100 0 0 0 50 10 0 0 20 0 9 0 %d "
                   "990000000 %d 18446744073709551615 1 1 0 0 0\n" % (pid, name, state, pid, pid, start, rss))

    def uids(self, pid, uids):
        self.write("/proc/%d/status" % pid, "Name:\tnode\nUmask:\t0022\nState:\tS (sleeping)\nTgid:\t%d\n"
                   "Pid:\t%d\nPPid:\t1\nUid:\t%s\nGid:\t1000\t1000\t1000\t1000\n"
                   % (pid, pid, "\t".join(str(u) for u in uids)))

    def chdir(self, pid, cwd):
        link = self.path("/proc/%d/cwd" % pid)
        if os.path.lexists(link):
            os.remove(link)
        if cwd is not None:
            os.symlink(cwd, link)

    def proc(self, pid, cwd, ports=(), uid=UID, start=5000, rss=1000, group=SESSION, v6=(), sockets=(),
             files=3, state="S"):
        """One process. `ports` are IPv4 ports it listens on, `v6` IPv6 ones, `sockets` inodes of
        sockets it holds that were made elsewhere. `cwd` None: a folder that cannot be read."""
        self.stat(pid, start, rss, state)
        self.uids(pid, (uid,) * 4)
        self.chdir(pid, cwd)
        fd_dir = self.path("/proc/%d/fd" % pid)
        os.makedirs(fd_dir)
        held = [self.listen(port, uid) for port in ports] + [self.listen(port, uid, v6=True) for port in v6]
        links = ["/dev/null"] * files + ["socket:[%d]" % inode for inode in held + list(sockets)]
        links += ["pipe:[77]", "anon_inode:[eventpoll]", "socket:[1]"]            # things that are not ours
        for n, target in enumerate(links):
            os.symlink(target, os.path.join(fd_dir, str(n)))
        self.join(pid, group)
        return held

    def join(self, pid, group):
        """Put a process into a control group (and take it out of the one it was in)."""
        for members in self.groups.values():
            if pid in members:
                members.remove(pid)
        self.groups.setdefault(group, []).append(pid)
        self.write("/proc/%d/cgroup" % pid, "0::%s\n" % group)
        for path, members in self.groups.items():
            self.write("/sys/fs/cgroup%s/cgroup.procs" % path, "".join("%d\n" % p for p in members))

    def end(self, pid):
        """The process ends: it leaves /proc, its control group, and its sockets stop listening."""
        fd_dir = self.path("/proc/%d/fd" % pid)
        mine = set()
        if os.path.isdir(fd_dir):
            mine = {os.readlink(os.path.join(fd_dir, n)) for n in os.listdir(fd_dir)}
        shutil.rmtree(self.path("/proc/%d" % pid), True)
        for path, members in self.groups.items():
            if pid in members:
                members.remove(pid)
                self.write("/sys/fs/cgroup%s/cgroup.procs" % path, "".join("%d\n" % p for p in members))
        for v6 in (False, True):
            self.lines[v6] = [line for line in self.lines[v6] if "socket:[%s]" % line.split()[9] not in mine]
        self._net()

    def running(self, pid):
        return os.path.isdir(self.path("/proc/%d" % pid))

    def nadi(self):
        """Nadi itself: its own unit, its own port."""
        self.proc(NADI, HOME + "/nadi/backend", [NADI_PORT], group=service("nadi.service"), start=100)


class Systemd:
    """Stands in for `systemctl --user`: remembers every call, answers as the real one does."""

    def __init__(self, machine=None, descriptions=None):
        self.calls = []
        self.machine = machine
        self.descriptions = descriptions or {}
        self.active = {}                # unit -> the word `is-active` gives; a unit not named is "active"
        self.loaded = {}                # unit -> LoadState; "loaded" when not named
        self.runs = {}                  # unit -> the id of its latest run; a unit not named is in its first
        self.results = {}               # unit -> systemd's `Result`; "success" when not named
        self.on_stop = None             # called with the unit once it has stopped, before systemctl returns
        self.stops = True               # does a stop work?
        self.leaves = False             # does a stop leave the unit's processes running?
        self.starts = True
        self.on_start = None            # called with the unit when it is started

    def __call__(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        assert isinstance(argv, list) and all(type(part) is str for part in argv), argv
        assert argv[:2] == ["systemctl", "--user"] and argv[-2] == "--", argv
        verb, unit = argv[2], argv[-1]
        if verb == "show" and "Description" in argv:
            return 0, self.descriptions.get(unit, unit) + "\n", ""
        if verb == "show" and "LoadState" in argv:
            return 0, self.loaded.get(unit, "loaded") + "\n", ""
        if verb == "show" and "InvocationID" in argv:
            return 0, self.run_of(unit) + "\n", ""
        if verb == "show" and "ControlGroup" in argv:
            # systemd's own unit of that name: the group directly below this account's manager
            groups = self.machine.groups if self.machine else {}
            mine = [path for path, members in groups.items()
                    if members and path.startswith(USER + "/") and path.endswith("/" + unit)
                    and all(part.endswith(".slice") for part in path[len(USER) + 1:].split("/")[:-1])]
            return 0, (mine[0] if mine else "") + "\n", ""
        if verb == "is-active":
            word = self.active.get(unit, "active")
            return (0 if word == "active" else 3), word + "\n", ""
        if verb == "stop":
            if not self.stops:
                return 1, "", "Failed to stop %s: boom" % unit
            self.active[unit] = "inactive"
            if self.machine and not self.leaves:
                for pid in list(self.machine.groups.get(service(unit), [])):
                    self.machine.end(pid)
            if self.on_stop:
                self.on_stop(unit)
            return 0, "", ""
        if verb == "restart":
            if not self.starts:
                return 1, "", "Failed to restart %s: boom" % unit
            self.begin(unit)
            if self.on_start:
                self.on_start(unit)
            return 0, "", ""
        if verb == "start":
            if not self.starts:
                return 1, "", "Failed to start %s: boom" % unit
            self.begin(unit)
            if self.on_start:
                self.on_start(unit)
            return 0, "", ""
        raise AssertionError("a command Nadi should never run: %r" % (argv,))

    def run_of(self, unit):
        """The id systemd gave the unit's latest run: 32 hex digits, new at every start."""
        return self.runs.get(unit, hashlib.sha256(unit.encode()).hexdigest()[:32])

    def begin(self, unit, state="active", result="success"):
        """The unit starts, whoever asked for it: systemd gives the run an id of its own."""
        self.runs[unit] = hashlib.sha256((self.run_of(unit) + "again").encode()).hexdigest()[:32]
        self.active[unit], self.results[unit] = state, result

    def props(self, unit):
        """What the services check reads of the unit (slow.systemctl_show)."""
        return {"Id": unit, "LoadState": self.loaded.get(unit, "loaded"),
                "ActiveState": self.active.get(unit, "active"), "Result": self.results.get(unit, "success"),
                "InvocationID": self.run_of(unit)}

    def verbs(self):
        return [(argv[2], argv[-1]) for argv, _timeout in self.calls if argv[2] in ("stop", "start", "is-active")]

    def ran(self, verb):
        return [argv for argv, _timeout in self.calls if argv[2] == verb]


class Case(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, demos, "_home", demos._home)
        demos._home = lambda: HOME
        self.logged = []
        self.addCleanup(setattr, demos, "log", demos.log)
        demos.log = self.logged.append
        self.addCleanup(setattr, demos, "log_once", demos.log_once)
        demos.log_once = lambda key, msg: self.logged.append(msg)
        self.m = Machine(self)

    def finder(self, roots=(PROJECTS,), never=(), port=NADI_PORT, resolve=None):
        made = demos.Finder({"roots": list(roots), "never": list(never)}, self.m.root, port=port, uid=UID,
                            pid=NADI, parent=1, resolve=resolve or (lambda path: path))
        made.hz, made.page = 100, 4096
        return made

    def look(self, **kwargs):
        return {demo.id: demo for demo in self.finder(**kwargs).look()}

    def items(self, **kwargs):
        return sorted((demo.item() for demo in self.finder(**kwargs).look()), key=lambda item: item["name"])


def uid_of(unit):
    return "u-" + hashlib.sha256(unit.encode()).hexdigest()[:10]


def pid_of(path):
    return "p-" + hashlib.sha256(path.encode()).hexdigest()[:10]


# ---------------------------------------------------------------- the settings

class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, demos, "_home", demos._home)
        demos._home = lambda: HOME

    def check(self, **table):
        return actions.check_settings({"allow": ["you@example.com"], "demos": table})["demos"]

    def test_roots_are_written_out_in_full(self):
        self.assertEqual(self.check(roots=["~/projects"]), {"roots": [PROJECTS], "never": []})
        got = self.check(roots=["~/projects/", "/srv/demos", "/home/you/projects", "~/a/./b", "/srv//demos/"],
                         never=["wiki.service", "backup@nightly.service", "wiki.service"])
        self.assertEqual(got, {"roots": [PROJECTS, "/srv/demos", HOME + "/a/b"],
                               "never": ["wiki.service", "backup@nightly.service"]})
        self.assertEqual(len(self.check(roots=["/srv/d%d" % n for n in range(8)])["roots"]), 8)
        self.assertEqual(self.check(roots=["/" + "x" * 1023])["roots"], ["/" + "x" * 1023])

    def test_without_the_table_there_are_no_demos(self):
        for table in (None, {}, {"allow": ["you@example.com"]}):
            self.assertIsNone(actions.check_settings(table)["demos"])

    def test_demos_alone_switch_nothing_on(self):
        # `is_on` is as it was: somebody must be allowed, or an agent set up.
        self.assertFalse(actions.is_on(actions.check_settings({"demos": {"roots": ["~/projects"]}})))
        self.assertTrue(actions.is_on(actions.check_settings({"allow": ["you@example.com"],
                                                              "demos": {"roots": ["~/projects"]}})))

    def test_every_refusal(self):
        cases = [
            ("on", "[actions.demos] must be a table"),
            (["~/projects"], "[actions.demos] must be a table"),
            ({}, "needs roots"),
            ({"never": ["wiki.service"]}, "needs roots"),
            ({"roots": "~/projects"}, "needs roots = a list of 1 to 8 folders"),
            ({"roots": []}, "needs roots = a list of 1 to 8 folders"),
            ({"roots": ["/srv/d%d" % n for n in range(9)]}, "needs roots = a list of 1 to 8 folders"),
            ({"roots": ["~/projects"], "root": ["~/more"]}, "unknown key 'root'"),
            ({"roots": ["~/projects"], "always": []}, "unknown key 'always' (known: roots, never)"),
            ({"roots": [7]}, "is not a folder"),
            ({"roots": [""]}, "is not a folder"),
            ({"roots": [["~/projects"]]}, "is not a folder"),
            ({"roots": ["~/pro\njects"]}, "is not a folder"),
            ({"roots": ["~/pro\x00jects"]}, "is not a folder"),
            ({"roots": ["~/pro\x7fjects"]}, "is not a folder"),
            ({"roots": ["/" + "x" * 1024]}, "is not a folder"),
            ({"roots": ["projects"]}, "A folder is written in full"),
            ({"roots": ["./projects"]}, "A folder is written in full"),
            ({"roots": ["~asha/projects"]}, "A folder is written in full"),
            ({"roots": ["$HOME/projects"]}, "A folder is written in full"),
            ({"roots": ["~/projects/../.."]}, "must not hold .."),
            ({"roots": ["/srv/../etc"]}, "must not hold .."),
            ({"roots": [".."]}, "must not hold .."),
            ({"roots": ["/"]}, "must not be /"),
            ({"roots": ["//"]}, "must not be /"),
            ({"roots": ["/./"]}, "must not be /"),
            ({"roots": ["~"]}, "the home folder or a folder above it"),
            ({"roots": ["~/"]}, "the home folder or a folder above it"),
            ({"roots": ["~/."]}, "the home folder or a folder above it"),
            ({"roots": ["/home/you"]}, "the home folder or a folder above it"),
            ({"roots": ["/home/you/"]}, "the home folder or a folder above it"),
            ({"roots": ["/home"]}, "the home folder or a folder above it"),
            ({"roots": ["~/projects", "/"]}, "must not be /"),
            ({"roots": ["~/projects"], "never": "wiki.service"}, "never must be a list"),
            ({"roots": ["~/projects"], "never": ["x.service"] * 65}, "never must be a list"),
            ({"roots": ["~/projects"], "never": ["wiki"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": ["wiki.timer"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": ["wiki.service\n"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": ["my wiki.service"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": ["wiki.service; reboot"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": ["../wiki.service"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": ["w\u00efki.service"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": [".service"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": ["x" * 121 + ".service"]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": [7]}, "not a unit name"),
            ({"roots": ["~/projects"], "never": [["wiki.service"]]}, "not a unit name"),
        ]
        for table, expected in cases:
            with self.assertRaises(ConfigError, msg=table) as caught:
                actions.check_settings({"allow": ["you@example.com"], "demos": table})
            text = str(caught.exception)
            self.assertIn(expected, text, table)
            self.assertIn("[actions.demos]", text)
            self.assertNotIn("\u2014", text)

    def test_a_home_folder_nadi_cannot_tell(self):
        demos._home = lambda: "~"                   # what Python gives when it finds none
        with self.assertRaises(ConfigError) as caught:
            self.check(roots=["~/projects"])
        self.assertIn("cannot tell where the home folder is", str(caught.exception))
        self.assertEqual(self.check(roots=["/srv/demos"])["roots"], ["/srv/demos"])

    def test_the_settings_file_itself(self):
        from nadi import config
        tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "nadi.toml")
        with open(path, "w") as fh:
            fh.write('[actions]\nallow = ["you@example.com"]\n\n[actions.demos]\nroots = ["~/projects"]\n'
                     'never = ["wiki.service"]\n')
        _settings, watch = config.load({"NADI_CONFIG": path})
        self.assertEqual(watch["actions"]["demos"], {"roots": [PROJECTS], "never": ["wiki.service"]})
        with open(path, "w") as fh:
            fh.write('[actions.demos]\nroots = ["/"]\n')
        with self.assertRaises(ConfigError):
            config.load({"NADI_CONFIG": path})

    def test_the_example_files_block_passes_once_uncommented(self):
        from nadi import config
        example = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                               "nadi.example.toml")
        if not os.path.isfile(example):
            self.skipTest("nadi.example.toml is not beside the backend here")
        with open(example, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
        block = []
        for line in lines[lines.index("# [actions]"):]:    # up to the blank line that ends the commented block
            if not line.startswith("#"):
                break
            if line.startswith(("# [", "# allow", "# serve", "# command", "# project", "# per_hour", "# roots",
                                "# never")):
                block.append(line[2:])                     # the settings, without the sentences between them
        self.assertIn("[actions.demos]", block)
        tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "nadi.toml")
        with open(path, "w") as fh:
            fh.write("\n".join(block) + "\n")
        table = config.load({"NADI_CONFIG": path})[1]["actions"]
        self.assertEqual(table["demos"], {"roots": [PROJECTS], "never": ["wiki.service"]})
        self.assertEqual(table["allow"], ["you@example.com"])
        self.assertEqual(table["agent"]["project"], "/home/you/projects/server-care")

    def test_unit_names_nadi_will_use(self):
        for good in ("garden-notes.service", "backup@nightly.service", "a.service", "x:y_z.1@-.service",
                     "x" * 120 + ".service"):
            self.assertTrue(demos.unit_ok(good), good)
        for bad in ("", "garden-notes", "garden-notes.service\n", "garden notes.service", "garden.service ",
                    " garden.service", "garden.service;reboot", "$(reboot).service", "`x`.service", "a/b.service",
                    "../x.service", "x\\x2dy.service", "x.scope", "x.socket", "x.service.d", ".service",
                    "x" * 121 + ".service", "\u00e9.service", "x.service\x00", None, 7, b"x.service",
                    ["x.service"]):
            self.assertFalse(demos.unit_ok(bad), bad)

    def test_inside_goes_by_folders_not_by_letters(self):
        self.assertTrue(demos.inside("/home/you/projects", "/home/you/projects"))
        self.assertTrue(demos.inside("/home/you/projects/a/b", "/home/you/projects"))
        self.assertTrue(demos.inside("/home/you/projects/", "/home/you//projects"))
        self.assertFalse(demos.inside("/home/you/projects-old", "/home/you/projects"))
        self.assertFalse(demos.inside("/home/you/projectsx/a", "/home/you/projects"))
        self.assertFalse(demos.inside("/home/you", "/home/you/projects"))
        self.assertFalse(demos.inside("/srv/home/you/projects", "/home/you/projects"))


# ---------------------------------------------------------------- reading the kernel's lists

class SocketTests(unittest.TestCase):
    TCP = ("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
           "   0: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 9120 1 0 100\n"
           "   1: 0100007F:1FA0 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 9121 1 0 100\n"
           "   2: 1401A8C0:0016 1E01A8C0:D431 01 00000000:00000000 02:000A1B2C 00000000     0        0 9122 4 0 20\n")
    TCP6 = ("  sl  local_address                         remote_address                        st ...\n"
            "   0: 00000000000000000000000000000000:2382 00000000000000000000000000000000:0000 0A 00000000:00000000 "
            "00:00000000 00000000  1000        0 9125 1 0 100\n")

    def test_one_read_gives_the_port_the_owner_and_the_socket(self):
        got = collect.parse_listen_sockets(self.TCP, self.TCP6)
        self.assertEqual(got, [(22, 0, 9120), (8096, 1000, 9121), (9090, 1000, 9125)])
        self.assertEqual(collect.parse_listeners(self.TCP, self.TCP6), {22, 8096, 9090})

    def test_a_line_without_an_owner_still_counts_as_a_port(self):
        short = "header\n   0: 00000000:0016 00000000:0000 0A\n   1: 00000000:0050 00000000:0000 0A a b c x 0 y\n"
        self.assertEqual(collect.parse_listen_sockets(short), [(22, None, None), (80, None, None)])
        self.assertEqual(collect.parse_listen_sockets(None, ""), [])

    def test_the_readers(self):
        self.assertEqual(demos.parse_stat("77 (a b) c) R 1 77 77 0 -1 4194560 1 0 0 0 5 1 0 0 20 0 9 0 5000 9 368 1"),
                         ("R", 5000, 368, "a b) c"))
        self.assertIsNone(demos.parse_stat("77 (x) S 1 2"))
        self.assertIsNone(demos.parse_stat("nonsense"))
        self.assertEqual(demos.parse_uids("Name:\tx\nUid:\t1000\t1000\t1000\t1000\nGid:\t5\t5\t5\t5\n"), (1000,) * 4)
        self.assertEqual(demos.parse_uids("Uid:\t1000\t0\t0\t0\n"), (1000, 0, 0, 0))
        for odd in ("", None, "Name:\tx\n", "Uid:\t1000\t1000\n", "Uid:\tx\t1\t1\t1\n", "Uid:\t-1\t1\t1\t1\n"):
            self.assertIsNone(demos.parse_uids(odd), odd)

    def test_which_control_group_is_a_unit_of_its_own_account(self):
        def unit(path, uid=UID):
            found = demos.unit_of("0::%s\n" % path, uid)
            return found[0] if found else None

        self.assertEqual(demos.unit_of("0::%s\n" % service("garden-notes.service"), UID),
                         ("garden-notes.service", service("garden-notes.service")))
        self.assertEqual(unit(USER + "/garden-notes.service"), "garden-notes.service")
        self.assertEqual(unit(USER + "/app.slice/app-demos.slice/garden@1.service"), "garden@1.service")
        for path in (SESSION,                                                    # a terminal
                     USER + "/app.slice/run-u12.scope",                          # an agent's run
                     USER + "/init.scope",
                     "/system.slice/garden-notes.service",                       # a system service
                     "/user.slice/user-1001.slice/user@1001.service/app.slice/garden-notes.service",
                     service("garden-notes.service") + "/workers",               # a group below a service
                     service("garden-notes.service") + "/x.service/../y.service",
                     service("garden notes.service"), service("garden.service;reboot"),
                     service("garden-notes.service (deleted)"), service("x\\x2dy.service"),
                     USER + "/app.slice/tmux/garden.service",                     # not a slice in between
                     USER, "/", "", "relative/user@1000.service/a.service"):
            self.assertIsNone(unit(path), path)
        self.assertIsNone(unit(service("garden-notes.service"), uid=1001))
        self.assertIsNone(demos.unit_of("12:pids:/x\n1:name=systemd:%s\n" % service("a.service"), UID))
        self.assertIsNone(demos.unit_of(None, UID))

    def test_names_for_showing(self):
        self.assertEqual(demos.clean("Garden notes"), "Garden notes")
        self.assertEqual(demos.clean("  a\nb\tc\x00d\x1b[31m\u202ee  "), "a b c d [31m e")
        self.assertEqual(demos.clean("Garden \u2014 notes \u2013 two"), "Garden - notes - two")
        self.assertEqual(demos.clean("x" * 200), "x" * 60)
        for odd in (None, 7, ["x"], b"x"):
            self.assertEqual(demos.clean(odd), "")


# ---------------------------------------------------------------- finding

class FindTests(Case):
    def street(self):
        """A machine with a bit of everything on it."""
        m = self.m
        m.nadi()
        m.proc(1, "/", [22], uid=0, group="/init.scope")
        # a unit of its own: a server and a helper, both from inside the project
        m.proc(300, PROJECTS + "/garden-notes", [8420], group=service("garden-notes.service"), start=20000, rss=500)
        m.proc(301, PROJECTS + "/garden-notes/workers", group=service("garden-notes.service"), start=20100, rss=250)
        m.write("/sys/fs/cgroup%s/memory.current" % service("garden-notes.service"), "212000000\n")
        # a coding agent in its own service, and the dev server it started
        m.proc(400, HOME, group=service("agent.service"), start=30000)
        m.proc(401, PROJECTS + "/midnight-game", [5173], group=service("agent.service"), start=41900, rss=2000)
        # one program on two ports, IPv4 and IPv6, started in a terminal
        m.proc(500, PROJECTS + "/photo-wall/site", [8090], v6=[8091, 8090], start=50000, rss=100)
        # two programs in one project
        m.proc(600, PROJECTS + "/shop", [3000], start=61000, rss=300)
        m.proc(601, PROJECTS + "/shop/api", [3001], start=60000, rss=700)
        # everything below must never be listed
        m.proc(700, HOME + "/other/site", [7000])                       # outside the roots
        m.proc(701, PROJECTS + "-old/blog", [7001])                     # only shares the first letters
        m.proc(702, PROJECTS + "/theirs", [7002], uid=1001)             # another account
        m.proc(703, None, [7003])                                       # a folder that cannot be read
        m.proc(704, PROJECTS + "/gone (deleted)", [7004])               # a folder that was removed
        m.proc(705, PROJECTS + "/twin", [NADI_PORT])                    # shares Nadi's own port
        m.proc(706, PROJECTS + "/quiet")                                # listens on nothing
        m.proc(707, "/var/lib/docker/overlay2/x", [7007], uid=0)        # a container, as root
        return m

    def test_what_is_found(self):
        self.street()
        items = self.items()
        self.assertEqual([i["name"] for i in items], ["garden-notes", "midnight-game", "photo-wall", "shop"])
        garden, game, wall, shop = items
        self.assertEqual(garden, {"id": uid_of("garden-notes.service"), "kind": "unit", "name": "garden-notes",
                                  "project": "garden-notes", "programs": ["node"], "ports": [8420], "state": "running",
                                  "since": BOOT + 200.0, "mem": 212000000, "can_start": False})
        self.assertEqual(game, {"id": pid_of(PROJECTS + "/midnight-game"), "kind": "process",
                                "name": "midnight-game", "project": "midnight-game", "programs": ["node"], "ports": [5173],
                                "state": "running", "since": BOOT + 419.0, "mem": 2000 * 4096, "can_start": False})
        self.assertEqual((wall["kind"], wall["ports"], wall["project"]), ("process", [8090, 8091], "photo-wall"))
        self.assertEqual((shop["kind"], shop["ports"], shop["mem"], shop["since"]),
                         ("process", [3000, 3001], 1000 * 4096, BOOT + 600.0))       # the oldest of the two

    def test_which_processes_would_get_a_signal(self):
        self.street()
        found = self.look()
        procs = {demo.project: sorted(demo.procs) for demo in found.values()}
        self.assertEqual(procs, {"garden-notes": [(300, 20000)], "midnight-game": [(401, 41900)],
                                 "photo-wall": [(500, 50000)], "shop": [(600, 61000), (601, 60000)]})
        every = {pid for demo in found.values() for pid, _start in demo.procs}
        self.assertFalse(every & {1, NADI, 400, 301, 700, 701, 702, 703, 704, 705, 706, 707})
        self.assertEqual({demo.unit for demo in found.values()}, {"garden-notes.service", None})

    def test_an_id_stays_the_same_and_says_nothing(self):
        self.street()
        first = self.look()
        # the server is started again: a new process, new sockets, the same project
        self.m.end(401)
        self.m.proc(4401, PROJECTS + "/midnight-game/src", [5174], group=service("agent.service"), start=99000)
        second = self.look()
        self.assertEqual(sorted(first), sorted(second))
        for demo_id in first:
            self.assertRegex(demo_id, r"^[up]-[0-9a-f]{10}$")
            self.assertLessEqual(len(demo_id), 40)
        self.assertEqual(second[pid_of(PROJECTS + "/midnight-game")].procs, [(4401, 99000)])
        self.assertEqual(len(set(first)), 4)

    def test_nadi_never_lists_itself(self):
        # Even with Nadi's own folder among the roots.
        self.m.nadi()
        self.m.proc(NADI + 1, HOME + "/nadi/backend", [10900], group=service("nadi.service"))      # a child of Nadi
        self.assertEqual(self.look(roots=[HOME + "/nadi"]), {})
        self.assertEqual(self.finder().own_unit, "nadi.service")
        # Whatever shares Nadi's port is out, and so is the unit it sits in.
        self.m.proc(800, PROJECTS + "/twin", [NADI_PORT], group=service("twin.service"))
        self.m.proc(801, PROJECTS + "/twin", [8800], group=service("twin.service"))
        self.assertEqual(self.look(), {})
        self.assertEqual([i["ports"] for i in self.items(port=1)], [[8800, NADI_PORT]])

    def test_process_one_and_nadis_parent_are_never_looked_at(self):
        self.m.proc(1, PROJECTS + "/init", [8001], group="/init.scope")
        self.m.proc(77, PROJECTS + "/shell", [8002])
        finder = self.finder()
        finder.parent = 77
        self.assertEqual(finder.look(), [])

    def test_a_unit_named_in_never_is_not_offered_in_any_form(self):
        m = self.m
        m.proc(300, PROJECTS + "/wiki", [8300], group=service("wiki.service"))
        m.proc(310, PROJECTS + "/garden", [8310], group=service("garden.service"))
        self.assertEqual(sorted(i["name"] for i in self.items()), ["garden", "wiki"])
        self.assertEqual([i["name"] for i in self.items(never=["wiki.service"])], ["garden"])
        # Not as a loose process either, when a helper of it runs from somewhere else.
        m.proc(301, "/var/lib/wiki", group=service("wiki.service"))
        self.assertEqual([i["kind"] for i in self.items() if i["name"] == "wiki"], ["process"])
        self.assertEqual([i["name"] for i in self.items(never=["wiki.service"])], ["garden"])

    def test_unit_or_process(self):
        m = self.m
        m.proc(300, PROJECTS + "/a", [8300], group=service("a.service"))
        self.assertEqual(self.items()[0]["kind"], "unit")

        def kind_after(change):
            change()
            return self.items()[0]["kind"]

        # one process of the unit runs from outside the project: stopping the unit would stop more than the demo
        self.assertEqual(kind_after(lambda: m.proc(301, HOME, group=service("a.service"))), "process")
        self.assertEqual(kind_after(lambda: m.end(301)), "unit")
        self.assertEqual(kind_after(lambda: m.proc(302, PROJECTS + "/b", group=service("a.service"))), "process")
        self.assertEqual(kind_after(lambda: m.end(302)), "unit")
        self.assertEqual(kind_after(lambda: m.proc(303, None, group=service("a.service"))), "process")
        self.assertEqual(kind_after(lambda: m.end(303)), "unit")
        self.assertEqual(kind_after(lambda: m.proc(304, PROJECTS + "/a", uid=1001, group=service("a.service"))),
                         "process")
        self.assertEqual(kind_after(lambda: m.end(304)), "unit")
        # a process that has ended and waits to be cleared away does not count against the unit
        self.assertEqual(kind_after(lambda: m.proc(305, None, group=service("a.service"), state="Z")), "unit")
        m.end(305)
        # a group below the unit: there may be processes in it that were not looked at
        os.makedirs(m.path("/sys/fs/cgroup%s/workers" % service("a.service")))
        self.assertEqual(self.items()[0]["kind"], "process")
        os.rmdir(m.path("/sys/fs/cgroup%s/workers" % service("a.service")))
        self.assertEqual(self.items()[0]["kind"], "unit")
        # the list of the unit's processes cannot be read
        os.remove(m.path("/sys/fs/cgroup%s/cgroup.procs" % service("a.service")))
        self.assertEqual(self.items()[0]["kind"], "process")

    def test_what_is_not_a_unit_of_its_own_is_a_process(self):
        for group in (SESSION, USER + "/app.slice/run-u12.scope", "/system.slice/a.service",
                      service("a.service") + "/workers", service("a b.service"), service("a.service;reboot"),
                      service("x" * 121 + ".service"),
                      "/user.slice/user-1001.slice/user@1001.service/app.slice/a.service"):
            m = self.m = Machine(self)
            m.proc(300, PROJECTS + "/a", [8300], group=group)
            found = list(self.look().values())
            self.assertEqual([(d.kind, d.unit, d.id) for d in found], [("process", None, pid_of(PROJECTS + "/a"))],
                             group)

    def test_a_unit_spread_over_two_projects_is_two_processes(self):
        m = self.m
        m.proc(300, PROJECTS + "/a", [8300], group=service("both.service"))
        m.proc(301, PROJECTS + "/b", [8301], group=service("both.service"))
        self.assertEqual([(i["kind"], i["name"], i["ports"]) for i in self.items()],
                         [("process", "a", [8300]), ("process", "b", [8301])])

    def test_a_unit_and_a_loose_server_in_one_project_are_two_demos(self):
        m = self.m
        m.proc(300, PROJECTS + "/a", [8300], group=service("a.service"))
        m.proc(301, PROJECTS + "/a", [8301])
        self.assertEqual(sorted((i["kind"], i["ports"]) for i in self.items()),
                         [("process", [8301]), ("unit", [8300])])

    def test_the_memory_of_a_unit_without_a_reading_is_the_sum_of_its_processes(self):
        m = self.m
        m.proc(300, PROJECTS + "/a", [8300], group=service("a.service"), rss=100)
        m.proc(301, PROJECTS + "/a", group=service("a.service"), rss=50)
        self.assertEqual(self.items()[0]["mem"], 150 * 4096)
        m.write("/sys/fs/cgroup%s/memory.current" % service("a.service"), "max\n")
        self.assertEqual(self.items()[0]["mem"], 150 * 4096)
        m.write("/sys/fs/cgroup%s/memory.current" % service("a.service"), "999\n")
        self.assertEqual(self.items()[0]["mem"], 999)

    def test_only_listening_sockets_of_nadis_own_account_count(self):
        m = self.m
        theirs = m.listen(9001, uid=1001)                       # made by another account, inherited
        talking = m.listen(9002, state="01")                    # a connection, not a listener
        m.proc(300, PROJECTS + "/a", sockets=[theirs, talking, 123456])
        self.assertEqual(self.look(), {})
        mine = m.listen(9003)
        m.proc(301, PROJECTS + "/a", sockets=[mine, theirs])
        self.assertEqual([i["ports"] for i in self.items()], [[9003]])
        # two processes that share one socket (a server and its workers) are both listening
        m.proc(302, PROJECTS + "/a", sockets=[mine])
        self.assertEqual(sorted(self.look()[pid_of(PROJECTS + "/a")].procs), [(301, 5000), (302, 5000)])

    def test_a_process_must_be_nadis_account_in_every_one_of_its_ids(self):
        m = self.m
        m.proc(300, PROJECTS + "/a", [8300])
        self.assertEqual(len(self.look()), 1)
        for uids in ((UID, 0, 0, 0), (0, UID, UID, UID), (UID, UID, 0, UID), (UID, UID, UID, 0), (0, 0, 0, 0)):
            m.uids(300, uids)
            self.assertEqual(self.look(), {}, uids)
        os.remove(m.path("/proc/300/status"))
        self.assertEqual(self.look(), {})

    def test_a_process_that_cannot_be_read_is_left_out(self):
        m = self.m
        m.proc(300, PROJECTS + "/a", [8300])
        m.proc(301, PROJECTS + "/b", [8301])
        m.proc(302, PROJECTS + "/c", [8302], state="Z")         # ended, not yet cleared away
        shutil.rmtree(m.path("/proc/300/fd"))
        os.remove(m.path("/proc/301/stat"))
        self.assertEqual(self.look(), {})
        # more open files than Nadi will look through
        m.proc(303, PROJECTS + "/d", [8303], files=demos.MAX_FDS)
        self.assertEqual(self.look(), {})

    def test_working_folders_that_are_no_place(self):
        m = self.m
        # No case for a link that points at nothing: Linux refuses to make one.
        for n, cwd in enumerate(("relative/path", PROJECTS + "/a (deleted)", "/", PROJECTS + "/../etc",
                                 PROJECTS + "/./a", "/proc/1/root" + PROJECTS + "/a")):
            m.proc(300 + n, cwd, [8300 + n])
        self.assertEqual(self.look(), {})

    def test_the_root_itself_and_the_deepest_root(self):
        m = self.m
        m.proc(300, PROJECTS, [8300])                           # started in the root itself: no project, no demo
        m.proc(301, PROJECTS + "/clients/acme/site", [8301])
        m.proc(302, PROJECTS + "//clients/", [8302])
        got = {i["name"]: i["ports"] for i in self.items()}
        self.assertEqual(got, {"clients": [8301, 8302]})
        got = {i["name"]: i["ports"] for i in self.items(roots=[PROJECTS, PROJECTS + "/clients"])}
        self.assertEqual(got, {"acme": [8301], "clients": [8302]})

    def test_roots_are_resolved_once_and_a_root_that_is_too_wide_is_left_out(self):
        m = self.m
        m.proc(300, "/mnt/disk/projects/a", [8300])
        m.proc(301, HOME + "/b", [8301])
        resolved = []

        def resolve(path):
            resolved.append(path)
            return {PROJECTS: "/mnt/disk/projects", "/srv/everything": "/", "/srv/mine": HOME,
                    "/srv/all-homes": "/home"}.get(path, path)

        finder = self.finder(roots=[PROJECTS, "/srv/everything", "/srv/mine", "/srv/all-homes"], resolve=resolve)
        self.assertEqual(finder.roots, ["/mnt/disk/projects"])
        self.assertEqual([d.project for d in finder.look()], ["a"])
        finder.look()
        self.assertEqual(len(resolved), 5)                      # the home folder and the four roots, once each
        self.assertEqual(len([line for line in self.logged if "is left out" in line]), 3)
        self.assertEqual(self.finder(roots=["/srv/everything"], resolve=resolve).look(), [])

    def test_names_from_outside_are_tidied_and_only_shown(self):
        m = self.m
        odd = "my\nsite\x1b[31m; rm -rf ~ \u2014 $(reboot) " + "x" * 80
        m.proc(300, PROJECTS + "/" + odd, [8300])
        m.proc(301, PROJECTS + "/\x01\x02", [8301])
        got = {tuple(i["ports"]): i for i in self.items()}
        name = got[(8300,)]["name"]
        self.assertEqual(name, ("my site [31m; rm -rf ~ - $(reboot) " + "x" * 80)[:60])
        self.assertEqual(got[(8300,)]["project"], name)
        self.assertEqual((got[(8301,)]["name"], got[(8301,)]["project"]), ("demo", "demo"))
        self.assertEqual(got[(8300,)]["id"], pid_of(PROJECTS + "/" + odd))      # the id is made from the path alone
        self.assertRegex(got[(8300,)]["id"], r"^p-[0-9a-f]{10}$")

    def test_no_boot_time_means_no_since(self):
        self.m.proc(300, PROJECTS + "/a", [8300])
        os.remove(self.m.path("/proc/stat"))
        self.assertIsNone(self.items()[0]["since"])

    def test_a_machine_without_proc_gives_nothing(self):
        empty = tempfile.mkdtemp(prefix="nadi-demos-")
        self.addCleanup(shutil.rmtree, empty, True)
        finder = demos.Finder({"roots": [PROJECTS], "never": []}, Root(empty), uid=UID, pid=NADI, parent=1,
                              resolve=lambda path: path)
        self.assertEqual(finder.look(), [])
        self.assertEqual(finder.look([(8300, UID, 9001)]), [])
        self.assertIsNone(finder.own_unit)

    def test_one_look_over_two_hundred_processes_is_quick(self):
        m = self.m
        m.nadi()
        for n in range(200):
            if n % 40 == 0:
                m.proc(1000 + n, PROJECTS + "/demo-%d" % n, [8000 + n], files=40)
            elif n % 3 == 0:
                m.proc(1000 + n, HOME, uid=1001, files=0)       # another account's
            else:
                m.proc(1000 + n, HOME + "/work", files=0)
        finder = self.finder()
        self.assertEqual(len(finder.look()), 5)
        started = time.perf_counter()
        for _ in range(10):
            finder.look()
        each = (time.perf_counter() - started) / 10
        self.assertLess(each, 0.25, "one look took %.1f ms" % (each * 1000))


# ---------------------------------------------------------------- the list

class ListCase(Case):
    def make(self, never=(), store=None, systemd=None, watched=(), **kwargs):
        self.systemd = systemd if systemd is not None else Systemd(self.m)
        self.store = store if store is not None else Store(":memory:")
        self.addCleanup(self.store.close)
        self.told = []
        table = {"allow": ["you@example.com"], "serve": False, "agent": None,
                 "demos": {"roots": [PROJECTS], "never": list(never)}}
        made = demos.Demos(table, self.store, self.m.root, port=NADI_PORT, on_event=lambda: self.told.append(1),
                           run=self.systemd, finder=self.finder(never=never, **kwargs), watched=watched)
        self.clock = [NOW]
        self.signals = []               # (pid, signal) of every signal Nadi would have sent
        self.obeys = {signal.SIGTERM, signal.SIGKILL}           # the signals that end a process here
        self.on_pin = None              # called right before the look that precedes a signal
        made.clock = lambda: self.clock[0]
        made.mono = lambda: self.clock[0]
        made.sleep = self.sleep
        made.pin = self.pin
        made.kill = self.kill
        return made

    def sleep(self, seconds):
        self.clock[0] += seconds

    def pin(self, pid):
        if self.on_pin:
            self.on_pin(pid)
        return None

    def kill(self, pid, sig, handle=None):
        self.signals.append((pid, sig))
        if not self.m.running(pid):
            raise ProcessLookupError(pid)
        if sig in self.obeys:
            self.m.end(pid)

    def names(self, made):
        return [(i["name"], i["state"]) for i in made.view()["items"]]

    def events(self):
        return [(e["level"], e["kind"], e["title"], e["detail"]) for e in self.store.recent_events(20)]


class ListTests(ListCase):
    def test_the_list_as_the_snapshot_carries_it(self):
        m = self.m
        m.proc(300, PROJECTS + "/zebra", [8300])
        m.proc(301, PROJECTS + "/garden-notes", [8420], group=service("garden-notes.service"), start=20000)
        m.proc(302, PROJECTS + "/Apple", [8302])
        made = self.make(systemd=Systemd(m, {"garden-notes.service": "Garden notes"}))
        self.assertEqual(made.view(), {"ts": None, "items": []})        # before the first look
        made.refresh()
        view = made.view()
        self.assertEqual(view["ts"], NOW)
        self.assertEqual([i["name"] for i in view["items"]], ["Apple", "Garden notes", "zebra"])
        self.assertEqual(view["items"][1], {
            "id": uid_of("garden-notes.service"), "kind": "unit", "name": "Garden notes",
            "project": "garden-notes", "programs": ["node"], "ports": [8420], "state": "running",
            "since": BOOT + 200.0, "mem": 4096000, "can_start": False})
        for item in view["items"]:
            self.assertEqual(list(item), ["id", "kind", "name", "project", "programs", "ports", "state", "since",
                                          "mem", "can_start"])
        # the list is replaced whole, never changed: a snapshot being written out stays as it was
        m.end(300)
        made.refresh()
        self.assertEqual(len(view["items"]), 3)
        self.assertEqual(len(made.view()["items"]), 2)

    def test_the_doors_check_hands_over_the_sockets_it_already_read(self):
        self.m.proc(300, PROJECTS + "/a", [8300])
        made = self.make()
        sockets = collect.read_listen_sockets(self.m.root)
        shutil.rmtree(self.m.path("/proc/net"))                 # a second read would find nothing
        made.refresh(sockets)
        self.assertEqual(self.names(made), [("a", "running")])

    def test_a_units_description_is_asked_once(self):
        m = self.m
        m.proc(300, PROJECTS + "/a", [8300], group=service("a.service"))
        m.proc(301, PROJECTS + "/b", [8301], group=service("b.service"))
        m.proc(302, PROJECTS + "/c", [8302])
        made = self.make(systemd=Systemd(m, {"a.service": "  The A\nteam \u2014 demo " + "x" * 80}))
        for _ in range(5):
            made.refresh()
        asked = self.systemd.ran("show")
        self.assertEqual(sorted(asked), [
            ["systemctl", "--user", "show", "-p", "Description", "--value", "--", "a.service"],
            ["systemctl", "--user", "show", "-p", "Description", "--value", "--", "b.service"]])
        self.assertLessEqual(max(timeout for _argv, timeout in self.systemd.calls), 5)
        names = [n for n, _s in self.names(made)]
        self.assertEqual(names, ["b", "c", "The A"])            # one line, and a unit without one goes by its folder
        # a new unit is asked about when it is first seen, and only it
        m.proc(303, PROJECTS + "/d", [8303], group=service("d.service"))
        made.refresh()
        made.refresh()
        self.assertEqual(len(self.systemd.ran("show")), 3)

    def test_a_description_that_cannot_be_had_is_not_asked_for_again(self):
        self.m.proc(300, PROJECTS + "/a", [8300], group=service("a.service"))
        calls = []

        def broken(argv, timeout):
            calls.append(argv)
            return None if len(calls) == 1 else (1, "", "boom")

        made = self.make(systemd=broken)
        for _ in range(4):
            made.refresh()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.names(made), [("a", "running")])

    def test_running_first_then_by_name(self):
        m = self.m
        for n, name in enumerate(("delta", "Alpha", "charlie")):
            m.proc(300 + n, PROJECTS + "/" + name, [8300 + n], group=service(name.lower() + ".service"))
        m.proc(310, PROJECTS + "/bravo", [8310])
        made = self.make()
        made.refresh()
        self.assertEqual(made.act(uid_of("alpha.service"), "stop", WHO)[0], 200)
        self.assertEqual(made.act(uid_of("delta.service"), "stop", WHO)[0], 200)
        self.assertEqual(self.names(made), [("bravo", "running"), ("charlie", "running"),
                                            ("Alpha", "stopped"), ("delta", "stopped")])

    def test_no_more_than_the_list_holds(self):
        for n in range(demos.MAX_ITEMS + 5):
            self.m.proc(300 + n, PROJECTS + "/demo-%03d" % n, [8000 + n])
        made = self.make()
        made.refresh()
        self.assertEqual(len(made.view()["items"]), demos.MAX_ITEMS)
        # one that did not fit is not in the list, so it cannot be stopped either
        self.assertEqual(made.act(pid_of(PROJECTS + "/demo-%03d" % (demos.MAX_ITEMS + 2)), "stop", WHO)[0], 404)
        self.assertEqual(self.signals, [])


class StoppedUnitTests(ListCase):
    def stopped(self, **kwargs):
        self.m.proc(300, PROJECTS + "/photo-wall", [8090, 8091], group=service("photo-wall.service"))
        made = self.make(systemd=Systemd(self.m, {"photo-wall.service": "Photo wall"}), **kwargs)
        made.refresh()
        status, body = made.act(uid_of("photo-wall.service"), "stop", WHO)
        self.assertEqual(status, 200)
        return made, body

    def test_a_stopped_unit_stays_listed(self):
        made, body = self.stopped()
        item = {"id": uid_of("photo-wall.service"), "kind": "unit", "name": "Photo wall", "project": "photo-wall",
                "programs": [], "ports": [8090, 8091], "state": "stopped", "since": NOW, "mem": None, "can_start": True}
        self.assertEqual(body, {"ok": True, "demo": item, "say": "Photo wall is stopped."})
        self.assertEqual(made.view()["items"], [item])
        self.clock[0] += 29 * 86400
        made.refresh()
        self.assertEqual(made.view()["items"], [item])
        self.assertEqual(self.store.get("demos"), {"stopped": {"photo-wall.service": {
            "name": "Photo wall", "project": "photo-wall", "ports": [8090, 8091], "ts": NOW, "who": "Asha",
            "run": self.systemd.run_of("photo-wall.service")}}})

    def test_it_is_forgotten_after_thirty_days(self):
        made, _body = self.stopped()
        self.clock[0] += 30 * 86400 + 60
        made.refresh()
        self.assertEqual(made.view()["items"], [])
        self.assertEqual(self.store.get("demos"), {"stopped": {}})
        self.assertEqual(made.act(uid_of("photo-wall.service"), "start", WHO)[0], 404)
        self.assertEqual(self.systemd.ran("start"), [])

    def test_it_is_forgotten_when_it_is_seen_running_again(self):
        made, _body = self.stopped()
        # someone starts it by hand, on the server
        self.m.proc(350, PROJECTS + "/photo-wall", [8090], group=service("photo-wall.service"), start=90000)
        made.refresh()
        self.assertEqual([(i["state"], i["can_start"], i["ports"], i["id"]) for i in made.view()["items"]],
                         [("running", False, [8090], uid_of("photo-wall.service"))])
        self.assertEqual(self.store.get("demos"), {"stopped": {}})
        self.m.end(350)                                         # and stops it by hand: Nadi did not stop it
        made.refresh()
        self.assertEqual(made.view()["items"], [])

    def test_it_is_still_there_after_nadi_restarts(self):
        made, _body = self.stopped()
        again = self.make(store=self.store, systemd=self.systemd)
        again.refresh()
        self.assertEqual([(i["name"], i["state"], i["can_start"]) for i in again.view()["items"]],
                         [("Photo wall", "stopped", True)])
        status, body = again.act(uid_of("photo-wall.service"), "start", WHO)
        self.assertEqual((status, body["say"]), (200, "Photo wall is running again."))
        self.assertEqual(self.systemd.ran("start"), [["systemctl", "--user", "start", "--", "photo-wall.service"]])

    def test_at_most_thirty_two_are_remembered(self):
        m = self.m
        for n in range(demos.MAX_STOPPED + 3):
            m.proc(300 + n, PROJECTS + "/d%02d" % n, [8000 + n], group=service("d%02d.service" % n))
        made = self.make()
        for n in range(demos.MAX_STOPPED + 3):
            self.clock[0] += 60
            self.assertEqual(made.act(uid_of("d%02d.service" % n), "stop", WHO)[0], 200)
        kept = self.store.get("demos")["stopped"]
        self.assertEqual(len(kept), demos.MAX_STOPPED)
        self.assertEqual(sorted(kept)[0], "d03.service")        # the oldest three made room
        self.assertEqual(len(made.view()["items"]), demos.MAX_STOPPED)

    def test_what_was_saved_is_checked_before_it_is_believed(self):
        store = Store(":memory:")
        good = {"name": "Photo wall", "project": "photo-wall", "ports": [8090], "ts": NOW - 60, "who": "Asha"}
        store.set("demos", {"stopped": {
            "photo-wall.service": good,
            "x.service; rm -rf ~": good,
            "$(reboot).service": good,
            "--help": good,
            "x.service\n": good,
            "../../etc/x.service": good,
            "wiki.service": good,                                               # named in `never`
            "no-time.service": {"name": "x", "project": "x", "ports": [1]},
            "odd-time.service": dict(good, ts="yesterday"),
            "old.service": dict(good, ts=NOW - 31 * 86400),
            "not-a-table.service": "stopped",
            "odd.service": {"name": "A\nB\x00" + "x" * 99, "project": 7, "ports": ["80", 70000, -1, True, 81],
                            "ts": NOW - 30, "who": None},
        }})
        made = self.make(store=store, never=["wiki.service"])
        made.refresh()
        items = made.view()["items"]
        self.assertEqual([(i["name"], i["project"], i["ports"]) for i in items],
                         [(("A B " + "x" * 99)[:60], "demo", [81]), ("Photo wall", "photo-wall", [8090])])
        self.assertEqual(sorted(self.store.get("demos")["stopped"]), ["odd.service", "photo-wall.service"])
        for unit in ("x.service; rm -rf ~", "$(reboot).service", "--help", "x.service\n", "wiki.service",
                     "old.service", "no-time.service"):
            self.assertEqual(made.act(uid_of(unit), "start", WHO)[0], 404, unit)
        self.assertEqual(self.systemd.calls, [])
        for odd in ("text", [1], {"stopped": [1, 2]}, {"stopped": "x"}, None):
            store.set("demos", odd)
            made = self.make(store=store)
            made.refresh()
            self.assertEqual(made.view()["items"], [])

    def test_a_store_that_cannot_be_used_does_not_stop_a_stop(self):
        class Broken:
            def get(self, key, default=None):
                raise RuntimeError("no disk")

            def set(self, key, value):
                raise RuntimeError("no disk")

            def add_event(self, *args):
                raise RuntimeError("no disk")

            def close(self):
                pass

        self.m.proc(300, PROJECTS + "/a", [8300], group=service("a.service"))
        made = self.make(store=Broken())
        status, body = made.act(uid_of("a.service"), "stop", WHO)
        self.assertEqual((status, body["demo"]["state"]), (200, "stopped"))
        self.assertEqual(self.told, [1])


# ---------------------------------------------------------------- stopping and starting a unit

class UnitTests(ListCase):
    def garden(self, **kwargs):
        self.m.nadi()
        self.m.proc(300, PROJECTS + "/garden-notes", [8420], group=service("garden-notes.service"), start=20000)
        self.m.proc(301, PROJECTS + "/garden-notes", group=service("garden-notes.service"))
        made = self.make(systemd=Systemd(self.m, {"garden-notes.service": "Garden notes"}), **kwargs)
        made.refresh()
        return made, uid_of("garden-notes.service")

    def test_a_unit_is_stopped_through_systemd(self):
        made, demo_id = self.garden()
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body["ok"], body["say"]), (200, True, "Garden notes is stopped."))
        self.assertEqual((body["demo"]["state"], body["demo"]["can_start"], body["demo"]["ports"]),
                         ("stopped", True, [8420]))
        self.assertEqual(set(body), {"ok", "demo", "say"})
        calls = [argv for argv, _timeout in self.systemd.calls if argv[2] != "show" or "LoadState" in argv]
        self.assertEqual(calls, [
            ["systemctl", "--user", "stop", "--", "garden-notes.service"],
            ["systemctl", "--user", "is-active", "--", "garden-notes.service"],
            ["systemctl", "--user", "show", "-p", "LoadState", "--value", "--", "garden-notes.service"]])
        self.assertEqual([timeout for argv, timeout in self.systemd.calls if argv[2] == "stop"], [20])
        self.assertEqual(self.signals, [])                      # a unit is never signalled by Nadi itself
        self.assertEqual(self.names(made), [("Garden notes", "stopped")])
        self.assertEqual(self.events(), [("info", "action", "Garden notes was stopped", "Asha asked Nadi to stop it.")])
        self.assertEqual(self.told, [1])

    def test_success_is_the_unit_being_stopped_not_the_exit_code(self):
        # systemctl says "done" but the unit is still up
        made, demo_id = self.garden()
        self.systemd.stops = True
        real = self.systemd.__call__

        def lies(argv, timeout):
            if argv[2] == "stop":
                self.systemd.calls.append((list(argv), timeout))
                return 0, "", ""
            return real(argv, timeout)

        made.run = lies
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body), (502, {"ok": False, "error": "failed",
                                                "say": "It did not stop. Nadi's log on the server says why."}))
        self.assertEqual(self.names(made), [("Garden notes", "running")])
        self.assertEqual(self.store.get("demos"), None)
        self.assertEqual(self.events()[0][2:], ("Garden notes did not stop", "Asha asked Nadi to stop it."))
        self.assertTrue(any("did not stop" in line for line in self.logged))

        # and the other way round: systemctl gave up waiting, yet the unit did stop
        made, demo_id = self.garden_again()
        real = self.systemd.__call__

        def slow_but_done(argv, timeout):
            if argv[2] == "stop":
                real(argv, timeout)
                return None
            return real(argv, timeout)

        made.run = slow_but_done
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 200)

    def garden_again(self):
        self.m = Machine(self)
        return self.garden()

    def test_systemd_refusing_or_not_answering_is_a_502(self):
        for fault in ("refuses", "silent", "deactivating", "odd word"):
            made, demo_id = self.garden_again()
            real = self.systemd.__call__
            if fault == "refuses":
                self.systemd.stops = False
            elif fault == "silent":
                made.run = lambda argv, timeout: None if argv[2] != "show" else real(argv, timeout)
            elif fault == "deactivating":
                self.systemd.stops = False
                self.systemd.active["garden-notes.service"] = "deactivating"
            else:
                made.run = lambda argv, timeout: (0, "inactive; rm -rf ~\n", "") if argv[2] == "is-active" \
                    else real(argv, timeout)
            status, body = made.act(demo_id, "stop", WHO)
            self.assertEqual((status, body["ok"], body["error"]), (502, False, "failed"), fault)
            kept = (self.store.get("demos") or {}).get("stopped", {})
            if fault in ("silent", "deactivating"):
                # systemd may still finish the stop: the unit is kept in mind, not yet shown as stopped
                self.assertEqual(body["say"], demos._STILL_GOING, fault)
                self.assertEqual([entry.get("going") for entry in kept.values()], [True], fault)
                self.assertEqual(self.names(made), [("Garden notes", "running")], fault)
            else:
                self.assertEqual((body["say"], kept), (demos._NOT_STOPPED, {}), fault)

    def test_a_unit_made_for_one_run_is_not_kept(self):
        made, demo_id = self.garden()
        self.systemd.loaded["garden-notes.service"] = "not-found"
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body), (200, {"ok": True, "demo": None, "say": "Garden notes is stopped."}))
        self.assertEqual(made.view()["items"], [])
        self.assertEqual(made.act(demo_id, "start", WHO)[0], 404)       # nothing is left to start
        self.assertEqual(self.systemd.ran("start"), [])

    def test_a_unit_that_leaves_processes_behind_is_not_called_stopped(self):
        made, demo_id = self.garden()
        self.systemd.leaves = True                              # systemd says inactive; the processes stay
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body["error"]), (502, "failed"))
        self.assertEqual(self.names(made), [("Garden notes", "running")])
        self.assertEqual(self.store.get("demos"), {"stopped": {}})

    def test_stopping_what_is_stopped_and_starting_what_runs(self):
        made, demo_id = self.garden()
        status, body = made.act(demo_id, "start", WHO)
        self.assertEqual((status, body["say"], body["demo"]["state"]), (200, "Garden notes is already running.",
                                                                        "running"))
        self.assertEqual(self.systemd.verbs(), [])
        made.act(demo_id, "stop", WHO)
        before = len(self.systemd.calls)
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body["say"], body["demo"]["state"]), (200, "Garden notes is already stopped.",
                                                                        "stopped"))
        self.assertEqual(len(self.systemd.calls), before)
        self.assertEqual(len(self.events()), 1)                 # nothing was done, so nothing was written

    def test_a_stopped_unit_is_started_again(self):
        made, demo_id = self.garden()
        made.act(demo_id, "stop", WHO)
        self.systemd.on_start = lambda unit: self.m.proc(350, PROJECTS + "/garden-notes", [8420],
                                                         group=service(unit), start=95000)
        self.clock[0] += 600
        status, body = made.act(demo_id, "start", {"name": None})
        self.assertEqual((status, body["say"]), (200, "Garden notes is running again."))
        self.assertEqual(body["demo"], {"id": demo_id, "kind": "unit", "name": "Garden notes",
                                        "project": "garden-notes", "programs": ["node"], "ports": [8420], "state": "running",
                                        "since": BOOT + 950.0, "mem": 4096000, "can_start": False})
        self.assertEqual(self.systemd.verbs()[-2:], [("start", "garden-notes.service"),
                                                     ("is-active", "garden-notes.service")])
        self.assertEqual([timeout for argv, timeout in self.systemd.calls if argv[2] == "start"], [20])
        self.assertEqual(self.store.get("demos"), {"stopped": {}})
        self.assertEqual(self.events()[0], ("info", "action", "Garden notes was started",
                                            "Someone asked Nadi to start it."))
        self.assertEqual(self.names(made), [("Garden notes", "running")])

    def test_a_unit_that_is_slow_to_listen_shows_as_running_with_what_it_had(self):
        made, demo_id = self.garden()
        made.act(demo_id, "stop", WHO)
        started = self.clock[0]
        status, body = made.act(demo_id, "start", WHO)          # it is active, but listens on nothing yet
        self.assertEqual(status, 200)
        self.assertEqual((body["demo"]["state"], body["demo"]["can_start"], body["demo"]["ports"],
                          body["demo"]["mem"]), ("running", False, [8420], None))
        self.assertLessEqual(self.clock[0] - started, demos.SEEN_WAIT_S + 1)
        self.assertEqual(self.names(made), [("Garden notes", "running")])
        # pressed again in that state: start is a no-op, stop goes to systemd
        self.assertEqual(made.act(demo_id, "start", WHO)[1]["say"], "Garden notes is already running.")
        self.assertEqual(len(self.systemd.ran("start")), 1)
        # a minute later it still listens on nothing inside a root: it is not a demo any more
        self.clock[0] += 61
        made.refresh()
        self.assertEqual(made.view()["items"], [])

    def test_a_unit_started_a_moment_ago_is_not_stopped_before_it_is_seen_listening(self):
        # Nadi stops only what it has just looked at, and nothing was seen of this one yet.
        made, demo_id = self.garden()
        made.act(demo_id, "stop", WHO)
        made.act(demo_id, "start", WHO)
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body["error"], body["say"]), (429, "busy", demos._JUST_STARTED))
        self.assertEqual(len(self.systemd.ran("stop")), 1)

    def test_a_start_that_fails_is_a_502_and_the_unit_stays_listed(self):
        made, demo_id = self.garden()
        made.act(demo_id, "stop", WHO)
        self.systemd.starts = False
        status, body = made.act(demo_id, "start", WHO)
        self.assertEqual((status, body), (502, {"ok": False, "error": "failed",
                                                "say": "It did not start. Nadi's log on the server says why."}))
        self.assertEqual(self.names(made), [("Garden notes", "stopped")])
        self.assertEqual(self.events()[0][2], "Garden notes did not start")

    def test_only_a_unit_nadi_stopped_can_be_started(self):
        made, demo_id = self.garden()
        self.m.end(300)                                         # it was stopped by hand, on the server
        self.m.end(301)
        status, body = made.act(demo_id, "start", WHO)
        self.assertEqual((status, body["error"]), (404, "no-such-demo"))
        self.assertEqual(self.systemd.verbs(), [])

    def test_the_name_is_checked_again_right_before_systemctl(self):
        made, demo_id = self.garden()
        for bad in ("garden-notes.service; reboot", "--help", "x.service\n", "", None, "nadi.service"):
            status, body = made._stop_unit(self.seen(bad), WHO)
            self.assertEqual((status, body["error"]), (502, "failed"), bad)
            status, body = made._start_unit(bad, {"name": "X"}, WHO)
            self.assertEqual((status, body["error"]), (502, "failed"), bad)
        made.finder.never = frozenset(["garden-notes.service"])           # as if it had been named after the look
        self.assertEqual(made._stop_unit(self.seen("garden-notes.service"), WHO)[0], 502)
        self.assertEqual(self.systemd.verbs(), [])
        self.assertEqual(self.events(), [])

    @staticmethod
    def seen(unit):
        """A demo as the look hands it over, with a unit name the look would never give."""
        demo = demos.Found("unit", "x.service", PROJECTS + "/x")
        demo.unit, demo.group = unit, service("garden-notes.service")
        return demo

    def test_the_unit_systemd_would_stop_must_be_the_one_that_was_seen(self):
        # The kernel named a control group. systemd's unit of that name must sit in that very
        # group: if it sits elsewhere, or does not run, the name means something else to systemd.
        made, demo_id = self.garden()
        real = self.systemd.__call__
        for answer in ("", service("other.service"), service("garden-notes.service") + "/x",
                       " " + service("garden-notes.service"), None, (1, "", "boom")):
            made.run = lambda argv, timeout, answer=answer: (
                (answer if not isinstance(answer, str) else (0, answer + "\n", ""))
                if "ControlGroup" in argv else real(argv, timeout))
            status, body = made.act(demo_id, "stop", WHO)
            self.assertEqual((status, body["error"]), (502, "failed"), answer)
        self.assertEqual(self.systemd.ran("stop"), [])
        self.assertTrue(self.m.running(300))
        made.run = real
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 200)

    def test_a_unit_with_a_hostile_name_never_reaches_systemctl(self):
        # The kernel really does report these names. None passes the check, so each is a loose
        # process, stopped by a signal: its name is never handed to a program.
        names = ["x.service;reboot", "$(reboot).service", "`id`.service", "a b.service", "-x --now.service"[:20],
                 "x\\x2dy.service"]
        for n, name in enumerate(names):
            self.m.proc(300 + n, PROJECTS + "/demo-%d" % n, [8300 + n], group=service(name))
        made = self.make()
        made.refresh()
        self.assertEqual({i["kind"] for i in made.view()["items"]}, {"process"})
        for n in range(len(names)):
            self.assertEqual(made.act(pid_of(PROJECTS + "/demo-%d" % n), "stop", WHO)[0], 200)
        self.assertEqual(self.systemd.calls, [])
        self.assertEqual(sorted(pid for pid, _sig in self.signals), [300 + n for n in range(len(names))])

    def test_every_command_is_a_list_with_the_unit_after_two_dashes(self):
        made, demo_id = self.garden()
        made.act(demo_id, "stop", WHO)
        made.act(demo_id, "start", WHO)
        self.assertGreaterEqual(len(self.systemd.calls), 6)
        for argv, timeout in self.systemd.calls:
            self.assertIsInstance(argv, list)
            self.assertEqual((argv[0], argv[1], argv[-2], argv[-1]), ("systemctl", "--user", "--",
                                                                      "garden-notes.service"))
            self.assertIn(argv[2], ("show", "stop", "start", "is-active"))
            self.assertLessEqual(timeout, 20)
            for part in argv:
                self.assertNotRegex(part, r"[;&|$`<>\s]")


# ---------------------------------------------------------------- stopped on purpose

class OnPurposeTests(ListCase):
    """What the services check is told about a unit: who stopped it through Nadi, as long as it
    has not run again since. The proof is the id systemd gives each run, never a clock."""

    UNIT = "photo-wall.service"
    GONE = ("inactive", "failed")

    def wall(self, **kwargs):
        self.m.nadi()
        self.m.proc(300, PROJECTS + "/photo-wall", [8090], group=service(self.UNIT), start=20000)
        made = self.make(systemd=Systemd(self.m, {self.UNIT: "Photo wall"}), **kwargs)
        made.refresh()
        return made, uid_of(self.UNIT)

    def stopped(self, **kwargs):
        made, demo_id = self.wall(**kwargs)
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 200)
        return made, demo_id

    def ask(self, made, unit=UNIT, look=None, **props):
        return made.stopped_by(unit, dict(self.systemd.props(unit), **props), made.begin_look() if look is None else look)

    def run_kept(self):
        return self.store.get("demos")["stopped"][self.UNIT].get("run")

    def test_a_unit_stopped_through_nadi_says_who(self):
        made, _id = self.stopped()
        for state in self.GONE:                                 # a program that ends with 143 is "failed" for systemd
            self.assertEqual(self.ask(made, ActiveState=state), ("Asha", False))
        # systemd forgets a unit nothing refers to once it is stopped, and after a restart of the server
        self.assertEqual(self.ask(made, ActiveState="inactive", InvocationID=""), ("Asha", False))

    def test_only_that_very_unit(self):
        made, _id = self.stopped()
        for unit in ("photo.service", "photo-wall", "photo-wall@1.service", "Photo-wall.service"):
            self.assertEqual(self.ask(made, unit, ActiveState="failed"), (None, False), unit)

    def test_a_unit_never_stopped_through_nadi(self):
        made, _id = self.wall()
        for state in self.GONE:
            self.assertEqual(self.ask(made, ActiveState=state), (None, False))
        self.assertEqual(made.stopped_by(self.UNIT, None, made.begin_look()), (None, False))

    def test_other_states_are_not_stopped(self):
        made, _id = self.stopped()
        for state in ("activating", "maintenance", None):
            self.assertIsNone(self.ask(made, ActiveState=state)[0], state)
        self.assertIsNone(self.ask(made, LoadState="not-found", ActiveState="inactive")[0])

    def test_started_by_hand_and_crashed_before_any_look_saw_it(self):
        made, _id = self.stopped()
        self.systemd.begin(self.UNIT, "failed", "exit-code")    # no look in between: the row is still "stopped"
        self.assertEqual(self.names(made), [("Photo wall", "stopped")])
        self.assertEqual(self.ask(made), (None, False))
        # From here on the old stop excuses nothing, also when systemd has forgotten the run by the next
        # check (a restart of the server, reset-failed). The row stays, so it can be started.
        self.assertIsNone(self.run_kept())
        self.assertEqual(self.ask(made, ActiveState="inactive", InvocationID=""), (None, False))
        again = self.make(store=self.store, systemd=self.systemd)
        self.assertEqual(self.ask(again, ActiveState="inactive", InvocationID=""), (None, False))
        again.refresh()
        self.assertEqual(self.names(again), [("Photo wall", "stopped")])

    def test_seen_running_by_the_services_check_alone(self):
        # it never listens, so the demos never see it; the services check does
        made, _id = self.stopped()
        self.systemd.begin(self.UNIT)
        self.assertEqual(self.ask(made), (None, False))
        self.assertIsNone(self.run_kept())

    def test_a_try_that_systemd_refused_because_it_crashed_too_often(self):
        made, _id = self.stopped()                              # such a try gets no run of its own
        self.assertEqual(self.ask(made, ActiveState="failed", Result="start-limit-hit"), (None, False))
        self.assertIsNone(self.run_kept())

    def test_a_failed_unit_without_a_run_is_not_excused(self):
        made, _id = self.stopped()
        self.assertIsNone(self.ask(made, ActiveState="failed", InvocationID="")[0])

    def test_started_through_nadi_and_crashed_before_it_listened(self):
        made, demo_id = self.stopped()
        self.assertEqual(made.act(demo_id, "start", WHO)[0], 200)
        self.systemd.active[self.UNIT] = "failed"
        self.assertEqual(self.ask(made), (None, False))

    def test_a_start_through_nadi_that_fails(self):
        for new_run in (False, True):                           # systemd refused it, or the program ended at once
            self.m = Machine(self)
            made, demo_id = self.stopped()
            real = self.systemd.__call__

            def fails(argv, timeout):
                if argv[2] != "start":
                    return real(argv, timeout)
                if new_run:
                    self.systemd.begin(self.UNIT, "failed", "exit-code")
                return 1, "", "boom"

            made.run = fails
            self.assertEqual(made.act(demo_id, "start", WHO)[0], 502)
            self.assertEqual(self.ask(made), (None, False))
            self.assertEqual(self.names(made), [("Photo wall", "stopped")])       # Start is still offered

    def test_a_stop_that_did_not_work(self):
        made, demo_id = self.wall()
        self.systemd.stops = False
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 502)
        self.systemd.active[self.UNIT] = "failed"               # and a minute later it crashes by itself
        self.assertEqual(self.ask(made), (None, False))

        self.m = Machine(self)
        made, demo_id = self.wall()
        self.systemd.leaves = True                              # inactive for systemd, yet still listening
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 502)
        self.assertEqual(self.ask(made), (None, False))

    def test_every_moment_of_a_stop(self):
        # the services check may look at any of them, also before the stop is written down
        made, demo_id = self.wall()
        seen, real = [], self.systemd.__call__

        def watched(argv, timeout):
            res = real(argv, timeout)
            if argv[2] in ("stop", "is-active") or "LoadState" in argv:
                seen.append((argv[2], self.ask(made)))
            return res

        def stopping(unit):
            self.systemd.active[unit] = "deactivating"
            seen.append(("stopping", self.ask(made)))
            self.systemd.active[unit] = "failed"

        self.systemd.on_stop, made.run = stopping, watched
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 200)
        self.assertEqual(seen, [(step, ("Asha", False)) for step in ("stopping", "stop", "is-active", "show")])
        self.assertEqual(self.ask(made), ("Asha", False))

    def test_a_reading_from_before_a_stop_or_a_start_judges_nothing(self):
        made, demo_id = self.wall()
        old = made.begin_look()                                 # systemd was asked, and the answer is still on its way
        made.act(demo_id, "stop", WHO)
        self.systemd.on_start = lambda unit: self.m.proc(350, PROJECTS + "/photo-wall", [8090],
                                                         group=service(unit), start=95000)
        asleep = self.systemd.props(self.UNIT)
        mid = made.begin_look()
        made.act(demo_id, "start", WHO)                         # seen listening: the row is forgotten
        self.assertEqual(self.store.get("demos"), {"stopped": {}})
        self.assertEqual(made.stopped_by(self.UNIT, asleep, mid), (None, True))
        self.assertEqual(made.stopped_by(self.UNIT, asleep, old), (None, True))
        # stopped again, in its second run: what was read of the first one takes nothing away
        made.act(demo_id, "stop", WHO)
        self.assertEqual(made.stopped_by(self.UNIT, asleep, mid), (None, True))
        self.assertEqual(self.ask(made), ("Asha", False))

    def test_a_slow_stop(self):
        made, demo_id = self.wall()
        self.systemd.stops = False
        self.systemd.active[self.UNIT] = "deactivating"
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 502)
        self.assertEqual(self.ask(made), ("Asha", False))
        self.clock[0] += 150
        made.refresh()                                          # it still listens, and systemd is still at it
        self.assertEqual(self.ask(made), ("Asha", False))
        self.m.end(300)
        made.refresh()                                          # the port is closed, the program not yet gone
        self.assertEqual(self.ask(made), ("Asha", False))
        self.assertEqual(self.ask(made, ActiveState="failed", Result="timeout"), ("Asha", False))
        self.clock[0] += 60                                     # over three minutes: that is trouble
        self.assertEqual(self.ask(made), (None, False))
        self.assertEqual(self.ask(made, ActiveState="failed", Result="timeout"), ("Asha", False))

    def test_a_slow_stop_that_never_comes(self):
        made, demo_id = self.wall()
        real = self.systemd.__call__
        made.run = lambda argv, timeout: None if argv[2] in ("stop", "is-active") else real(argv, timeout)
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 502)
        self.assertEqual(self.ask(made, ActiveState="active"), (None, False))
        self.assertIsNotNone(self.run_kept())                   # systemd may not have got to it yet
        self.clock[0] += demos.GOING_S + 1
        made.refresh()                                          # it runs on: the stop did not work
        self.assertEqual(self.ask(made, ActiveState="failed"), (None, False))

    def test_it_is_remembered_across_a_restart_of_nadi(self):
        made, _id = self.stopped()
        again = self.make(store=self.store, systemd=self.systemd)
        self.assertEqual(self.ask(again, ActiveState="failed"), ("Asha", False))
        self.systemd.begin(self.UNIT, "failed")
        self.assertEqual(self.ask(again), (None, False))

    def listed(self, made):
        made.refresh()
        return self.names(made)

    def test_a_watched_unit_is_kept_until_it_runs_again(self):
        made, demo_id = self.stopped(watched=[self.UNIT])
        for _n in range(13):                                    # over a year
            self.clock[0] += 31 * 86400
            self.assertEqual(self.listed(made), [("Photo wall", "stopped")])
            self.assertEqual(self.ask(made, ActiveState="failed"), ("Asha", False))
        # Nadi restarts, the server too (no id any more), and the demos are looked at before the services
        again = self.make(store=self.store, systemd=self.systemd, watched=[self.UNIT])
        again.clock = made.clock = lambda: NOW + 500 * 86400
        self.assertEqual(self.listed(again), [("Photo wall", "stopped")])
        self.assertEqual(self.ask(again, ActiveState="inactive", InvocationID=""), ("Asha", False))
        self.assertEqual(again.act(demo_id, "start", WHO)[0], 200)      # and Start is still offered

    def test_a_clock_that_was_wrong_does_not_forget_a_watched_unit(self):
        made, _id = self.stopped(watched=[self.UNIT])
        self.clock[0] -= 400 * 86400                            # the stop now lies far in the future
        self.assertEqual(self.listed(made), [("Photo wall", "stopped")])
        self.assertEqual(self.ask(made), ("Asha", False))

    def test_a_watched_unit_that_ran_again_is_kept_no_longer_than_any_other(self):
        made, _id = self.stopped(watched=[self.UNIT])
        self.clock[0] += 20 * 86400
        self.systemd.begin(self.UNIT, "failed", "exit-code")
        self.assertEqual(self.ask(made), (None, False))         # the stop has lost its run
        self.assertEqual(self.listed(made), [("Photo wall", "stopped")])
        self.clock[0] += 11 * 86400
        self.assertEqual(self.listed(made), [])
        self.assertEqual(self.store.get("demos"), {"stopped": {}})
        # seen running at any age, the row goes as it always did
        self.m = Machine(self)
        made, _id = self.stopped(watched=[self.UNIT])
        self.clock[0] += 90 * 86400
        self.m.proc(350, PROJECTS + "/photo-wall", [8090], group=service(self.UNIT), start=90000)
        self.assertEqual(self.listed(made), [("Photo wall", "running")])
        self.assertEqual(self.store.get("demos"), {"stopped": {}})

    def test_a_unit_that_is_not_watched_is_forgotten_after_thirty_days(self):
        made, _id = self.stopped(watched=["photo.service", "photo-wall"])
        self.clock[0] += 31 * 86400
        self.assertEqual(self.listed(made), [])
        # nor is one that was taken out of [[services]] since
        self.m = Machine(self)
        self.stopped(watched=[self.UNIT])
        again = self.make(store=self.store, systemd=self.systemd)
        again.clock = lambda: NOW + 31 * 86400
        self.assertEqual(self.listed(again), [])

    def test_a_watched_unit_makes_room_last(self):
        made, _id = self.stopped(watched=[self.UNIT])
        for n in range(demos.MAX_STOPPED + 2):
            self.clock[0] += 60
            self.m.proc(400 + n, PROJECTS + "/d%02d" % n, [8100 + n], group=service("d%02d.service" % n))
            self.assertEqual(made.act(uid_of("d%02d.service" % n), "stop", WHO)[0], 200)
        kept = self.store.get("demos")["stopped"]
        self.assertEqual(len(kept), demos.MAX_STOPPED)
        self.assertEqual(sorted(kept)[0], "d03.service")
        self.assertEqual(self.ask(made), ("Asha", False))

    def test_the_list_never_grows_also_when_every_unit_is_watched(self):
        units = ["d%02d.service" % n for n in range(demos.MAX_STOPPED + 3)]
        made = self.make(watched=units)
        for n, unit in enumerate(units):
            self.clock[0] += 60
            self.m.proc(400 + n, PROJECTS + "/d%02d" % n, [8100 + n], group=service(unit))
            self.assertEqual(made.act(uid_of(unit), "stop", WHO)[0], 200)
        kept = self.store.get("demos")["stopped"]
        self.assertEqual(sorted(kept), units[3:])               # the oldest three made room

    def test_a_stop_without_the_id_of_the_run_excuses_nothing(self):
        # one remembered by an earlier version, one systemd gave no id for, one that was tampered with
        for run in (None, "", "x" * 32, "AB" * 16, 7, ["a" * 32]):
            store = Store(":memory:")
            entry = {"name": "Photo wall", "project": "photo-wall", "ports": [8090], "ts": NOW, "who": "Asha"}
            store.set("demos", {"stopped": {self.UNIT: entry if run is None else dict(entry, run=run)}})
            made = self.make(store=store)
            for found in ("", self.systemd.run_of(self.UNIT)):
                self.assertEqual(self.ask(made, ActiveState="inactive", InvocationID=found), (None, False), run)
            made.refresh()
            self.assertEqual(self.names(made), [("Photo wall", "stopped")])

    def test_the_page_never_gets_the_id_of_a_run(self):
        made, _id = self.stopped()
        self.assertNotIn(self.systemd.run_of(self.UNIT), repr(made.view()))


# ---------------------------------------------------------------- stopping a process

class ServiceButtonTests(ListCase):
    """The buttons of a watched service: `buttons` of a `[[services]]` entry (act_service)."""

    ASHA = {"name": "Asha"}

    def spec(self, key="chess", unit="chess.service", buttons=("start", "stop", "restart"), **more):
        return dict({"key": key, "label": key.capitalize(), "scope": "user", "unit": unit, "buttons": list(buttons)},
                    **more)

    def buttons(self, *specs, roots=None, store=None, own=()):
        self.systemd = Systemd(self.m)
        self.store = store or Store(":memory:")
        self.addCleanup(self.store.close)
        table = {"demos": {"roots": roots, "never": []} if roots else None}
        made = demos.Demos(table, self.store, self.m.root, run=self.systemd, services=specs or (self.spec(),),
                           own=own, finder=self.finder() if roots else None)
        self.clock = [NOW]
        made.clock = made.mono = lambda: self.clock[0]
        made.sleep = self.sleep
        return made

    def excused(self, made, unit="chess.service"):
        return made.stopped_by(unit, self.systemd.props(unit), made.begin_look())[0]

    def test_start(self):
        made = self.buttons()
        self.systemd.active["chess.service"] = "inactive"
        self.assertEqual(made.act_service("chess", "start", self.ASHA),
                         (200, {"ok": True, "say": "Chess is running again."}))
        self.assertEqual(self.systemd.ran("start"), [["systemctl", "--user", "start", "--", "chess.service"]])
        self.assertEqual(self.events()[0][2:], ("Chess was started", "Asha asked Nadi to start it."))

    def test_stop_is_on_purpose_until_it_runs_again(self):
        made = self.buttons()
        self.assertEqual(made.act_service("chess", "stop", self.ASHA), (200, {"ok": True, "say": "Chess is stopped."}))
        self.assertEqual(self.excused(made), "Asha")
        self.assertEqual(made.view()["items"], [])                  # it is no demo, so no row in that list
        self.systemd.begin("chess.service", "failed", "exit-code")  # started by hand, and crashed
        self.assertIsNone(self.excused(made))
        self.assertEqual(made._stopped, {})

    def test_a_stop_is_remembered_across_a_restart_of_nadi(self):
        made = self.buttons()
        made.act_service("chess", "stop", self.ASHA)
        kept = self.systemd
        again = self.buttons(store=self.store)
        self.systemd = again.run = kept
        self.assertEqual(self.excused(again), "Asha")

    def test_a_start_ends_the_excuse_also_when_it_fails(self):
        made = self.buttons()
        made.act_service("chess", "stop", self.ASHA)
        self.systemd.starts = False
        status, body = made.act_service("chess", "start", self.ASHA)
        self.assertEqual((status, body["error"]), (502, "failed"))
        self.assertIsNone(self.excused(made))
        self.assertEqual(self.events()[0][2], "Chess did not start")

    def test_one_that_falls_over_right_after_the_start_is_said_to(self):
        made = self.buttons()
        self.systemd.active["chess.service"] = "inactive"
        made.sleep = lambda seconds: self.systemd.active.update({"chess.service": "failed"})
        status, body = made.act_service("chess", "start", self.ASHA)
        self.assertEqual((status, body["say"]), (502, demos._FELL_OVER))

    def test_restart(self):
        made = self.buttons()
        before = self.systemd.run_of("chess.service")
        self.assertEqual(made.act_service("chess", "restart", self.ASHA)[0], 200)
        self.assertNotEqual(self.systemd.run_of("chess.service"), before)
        self.assertEqual(self.events()[0][2], "Chess was restarted")
        self.systemd.starts = False                                 # refused: the old run simply goes on
        self.assertEqual(made.act_service("chess", "restart", self.ASHA)[0], 502)
        self.systemd.active["chess.service"] = "inactive"
        self.assertEqual(made.act_service("chess", "restart", self.ASHA)[1]["error"], "not-running")

    def test_what_is_done_already_is_fine(self):
        made = self.buttons()
        self.assertEqual(made.act_service("chess", "start", self.ASHA)[1]["say"], "Chess is already running.")
        self.systemd.active["chess.service"] = "inactive"
        self.assertEqual(made.act_service("chess", "stop", self.ASHA)[1]["say"], "Chess is already stopped.")
        self.assertEqual(self.systemd.ran("start") + self.systemd.ran("stop"), [])

    def test_what_is_refused_never_reaches_systemctl(self):
        made = self.buttons(self.spec(buttons=["start"]), self.spec("nadi", "nadi.service"),
                            {"key": "wiki", "label": "Wiki", "scope": "user", "unit": "wiki.service"},
                            own=["nadi.service"])
        for key, do, status, error in (("chess", "stop", 409, "not-offered"), ("nadi", "restart", 409, "not-offered"),
                                       ("wiki", "stop", 404, "no-such-service"), ("ssh.service", "stop", 404, "no-such-service"),
                                       (None, "stop", 404, "no-such-service"), ("chess", "kill", 400, "bad-request"),
                                       ("chess", None, 400, "bad-request")):
            got, body = made.act_service(key, do, self.ASHA)
            self.assertEqual((got, body["error"], body["ok"]), (status, error, False), (key, do))
            self.assertTrue(body["say"].endswith("."))
        self.assertEqual(self.systemd.calls, [])

    def test_without_buttons_nothing_runs(self):
        made = self.buttons({"key": "wiki", "label": "Wiki", "scope": "user", "unit": "wiki.service"})
        self.assertFalse(made.on)
        self.assertEqual(made.act_service("wiki", "stop", self.ASHA)[0], 503)
        self.assertEqual(self.systemd.calls, [])

    def test_only_what_fits_the_state_is_offered(self):
        spec = self.spec()
        made = self.buttons(spec, self.spec("nadi", "nadi.service"), own=["nadi.service"])
        for state, want in (("active", ["restart", "stop"]), ("inactive", ["start"]), ("failed", ["start"]),
                            ("activating", []), ("deactivating", []), ("missing", []), (None, [])):
            self.assertEqual(made.offers(spec, {"state": state}), want, state)
        self.assertEqual(made.offers(dict(spec, buttons=["restart"]), {"state": "active"}), ["restart"])
        self.assertEqual(made.offers(self.spec("nadi", "nadi.service"), {"state": "active"}), [])

    def test_one_press_at_a_time(self):
        made = self.buttons()
        self.addCleanup(setattr, demos, "ACT_WAIT_S", demos.ACT_WAIT_S)
        demos.ACT_WAIT_S = 0.01
        with made._acting:
            self.assertEqual(made.act_service("chess", "stop", self.ASHA)[0], 429)

    def test_a_service_that_is_a_demo_too_keeps_its_row(self):
        self.m.proc(300, PROJECTS + "/chess", [8420], group=service("chess.service"))
        made = self.buttons(roots=[PROJECTS])
        made.refresh()
        self.assertEqual(made.act_service("chess", "stop", self.ASHA)[0], 200)
        self.assertEqual([i["state"] for i in made.view()["items"]], ["stopped"])
        self.assertEqual(self.excused(made), "Asha")
        self.systemd.on_start = lambda unit: self.m.proc(301, PROJECTS + "/chess", [8420], group=service(unit))
        self.assertEqual(made.act_service("chess", "start", self.ASHA)[0], 200)
        self.assertEqual([i["state"] for i in made.view()["items"]], ["running"])


class ProcessTests(ListCase):
    def game(self):
        """A coding agent in its own service, the dev server it started, and a worker that shares the socket."""
        m = self.m
        m.nadi()
        m.proc(400, HOME, group=service("agent.service"), start=30000)                # the agent: the parent
        (inode,) = m.proc(401, PROJECTS + "/midnight-game", [5173], group=service("agent.service"), start=41900)
        m.proc(402, PROJECTS + "/midnight-game/src", sockets=[inode], group=service("agent.service"), start=41950)
        m.proc(403, PROJECTS + "/midnight-game", group=service("agent.service"), start=41960)   # listens on nothing
        m.proc(500, PROJECTS + "/other", [5000])
        made = self.make()
        made.refresh()
        return made, pid_of(PROJECTS + "/midnight-game")

    def test_the_listening_processes_get_sigterm_and_nothing_else_does(self):
        made, demo_id = self.game()
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body), (200, {"ok": True, "demo": None, "say": "midnight-game is stopped."}))
        self.assertEqual(sorted(self.signals), [(401, signal.SIGTERM), (402, signal.SIGTERM)])
        for pid in (400, 403, 500, NADI):                       # the parent, a sibling, another demo, Nadi
            self.assertTrue(self.m.running(pid), pid)
        self.assertEqual(self.systemd.calls, [])                # the agent's unit is never touched
        self.assertEqual(self.names(made), [("other", "running")])
        self.assertEqual(self.events(), [("info", "action", "midnight-game was stopped",
                                          "Asha asked Nadi to stop it.")])
        self.assertEqual(self.told, [1])

    def test_sigkill_goes_to_what_is_left_after_five_seconds(self):
        made, demo_id = self.game()
        self.obeys = {signal.SIGKILL}                           # it ignores a polite request
        started = self.clock[0]
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual(status, 200)
        self.assertEqual(self.signals, [(401, signal.SIGTERM), (402, signal.SIGTERM),
                                        (401, signal.SIGKILL), (402, signal.SIGKILL)])
        self.assertTrue(5.0 <= self.clock[0] - started < 5.5, self.clock[0] - started)
        self.assertTrue(self.m.running(400))

    def test_only_the_one_that_is_left_gets_sigkill(self):
        made, demo_id = self.game()

        def kill(pid, sig, handle=None):
            self.signals.append((pid, sig))
            if sig == signal.SIGKILL or pid == 401:
                self.m.end(pid)

        made.kill = kill
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 200)
        self.assertEqual(self.signals, [(401, signal.SIGTERM), (402, signal.SIGTERM), (402, signal.SIGKILL)])

    def test_one_that_will_not_end_is_a_502(self):
        made, demo_id = self.game()
        self.obeys = set()
        started = self.clock[0]
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body), (502, {"ok": False, "error": "failed",
                                                "say": "It did not stop. Nadi's log on the server says why."}))
        self.assertTrue(7.0 <= self.clock[0] - started < 7.6, self.clock[0] - started)
        self.assertEqual(len(self.signals), 4)
        self.assertEqual(self.events()[0][2], "midnight-game did not stop")
        self.assertIn(("midnight-game", "running"), self.names(made))

    def test_one_that_comes_back_at_once_is_said_to(self):
        made, demo_id = self.game()

        def kill(pid, sig, handle=None):
            self.signals.append((pid, sig))
            self.m.end(pid)
            if pid == 402:                                      # something on the server starts it again
                self.m.proc(450, PROJECTS + "/midnight-game", [5173], group=service("agent.service"), start=99000)

        made.kill = kill
        status, body = made.act(demo_id, "stop", WHO)
        self.assertEqual((status, body["error"]), (502, "failed"))
        self.assertEqual(body["say"], "It stopped and came back. Something on the server starts it again.")
        self.assertEqual(self.events()[0][2], "midnight-game was stopped and came back")
        self.assertNotIn(450, [pid for pid, _sig in self.signals])       # the new one was not in the list

    def test_a_process_that_ended_by_itself_is_fine(self):
        made, demo_id = self.game()
        self.on_pin = lambda pid: self.m.end(401) if pid == 401 else None
        status, _body = made.act(demo_id, "stop", WHO)
        self.assertEqual(status, 200)
        self.assertEqual(self.signals, [(402, signal.SIGTERM)])

        made, demo_id = self.again()
        made.kill = lambda pid, sig, handle=None: (self.m.end(pid), self.raise_gone())    # gone between look and signal
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 200)

    def again(self):
        self.m = Machine(self)
        return self.game()

    @staticmethod
    def raise_gone():
        raise ProcessLookupError()

    def test_a_number_given_to_a_new_process_gets_no_signal(self):
        made, demo_id = self.game()

        def reused(pid):
            if pid == 401:                                      # 401 ended, and the number went to something else
                self.m.stat(401, start=77777)
        self.on_pin = reused
        status, _body = made.act(demo_id, "stop", WHO)
        self.assertEqual(status, 200)                           # the demo's own process is gone, after all
        self.assertEqual(self.signals, [(402, signal.SIGTERM)])
        self.assertTrue(self.m.running(401))

    def test_a_process_that_moved_out_of_the_project_gets_no_signal(self):
        for cwd in (HOME, PROJECTS + "/other", PROJECTS + "-old/midnight-game", None,
                    PROJECTS + "/midnight-game (deleted)"):
            made, demo_id = self.again()
            self.on_pin = lambda pid, cwd=cwd: self.m.chdir(401, cwd) if pid == 401 else None
            status, body = made.act(demo_id, "stop", WHO)
            self.assertEqual((status, body["error"]), (502, "failed"), cwd)          # it still runs: not a success
            self.assertEqual(self.signals, [(402, signal.SIGTERM)], cwd)
            self.assertTrue(self.m.running(401))

    def test_a_process_that_changed_account_gets_no_signal(self):
        for uids in ((0, 0, 0, 0), (UID, 0, 0, 0), (1001,) * 4, (UID, UID, UID, 0)):
            made, demo_id = self.again()
            self.on_pin = lambda pid, uids=uids: self.m.uids(401, uids) if pid == 401 else None
            self.assertEqual(made.act(demo_id, "stop", WHO)[0], 502, uids)
            self.assertEqual(self.signals, [(402, signal.SIGTERM)], uids)

    def test_the_look_is_taken_again_before_sigkill_too(self):
        made, demo_id = self.game()
        self.obeys = {signal.SIGKILL}
        pins = []

        def moved(pid):
            pins.append(pid)
            if pins.count(401) == 2:                            # the second time: right before SIGKILL
                self.m.chdir(401, HOME)
        self.on_pin = moved
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 502)
        self.assertEqual(self.signals, [(401, signal.SIGTERM), (402, signal.SIGTERM), (402, signal.SIGKILL)])

    def test_nadi_and_process_one_are_never_signalled_whatever_the_list_says(self):
        made, _demo_id = self.game()
        self.m.proc(1, PROJECTS + "/midnight-game", [5174], group="/init.scope")
        made.finder.parent = 400
        for pid, start in ((NADI, 100), (1, 5000), (400, 30000), (0, 0), (-1, 0), (-401, 41900), (True, 0)):
            self.assertFalse(made.finder.still(pid, start, PROJECTS + "/midnight-game"), pid)
            self.assertFalse(made._signal(pid, start, PROJECTS + "/midnight-game", signal.SIGTERM) and self.signals,
                             pid)
        self.assertEqual(self.signals, [])
        self.assertTrue(made.finder.still(401, 41900, PROJECTS + "/midnight-game"))

    def test_a_signal_is_for_one_process_never_for_a_group(self):
        sent = []
        self.addCleanup(setattr, os, "kill", os.kill)
        os.kill = lambda pid, sig: sent.append((pid, sig))
        for pid in (0, -1, 1, -4242, True, "401", 4.0, None):
            with self.assertRaises(ValueError, msg=pid):
                demos.send_signal(pid, signal.SIGTERM)
        self.assertEqual(sent, [])
        demos.send_signal(401, signal.SIGTERM)
        self.assertEqual(sent, [(401, signal.SIGTERM)])

    def test_a_signal_that_cannot_be_sent_is_a_502(self):
        made, demo_id = self.game()

        def refused(pid, sig, handle=None):
            raise PermissionError(1, "Operation not permitted")
        made.kill = refused
        self.assertEqual(made.act(demo_id, "stop", WHO)[0], 502)
        self.assertTrue(self.m.running(401))

    def test_a_process_cannot_be_started_again(self):
        made, demo_id = self.game()
        status, body = made.act(demo_id, "start", WHO)
        self.assertEqual((status, body), (409, {"ok": False, "error": "cannot-start", "say":
                                                "Nadi can only start a service again. This one was started by hand."}))
        made.act(demo_id, "stop", WHO)
        self.assertEqual(made.act(demo_id, "start", WHO)[0], 409)        # also once it is gone
        self.assertEqual(self.systemd.calls, [])


# ---------------------------------------------------------------- the request

class ActTests(ListCase):
    def street(self):
        self.m.nadi()
        self.m.proc(300, PROJECTS + "/garden-notes", [8420], group=service("garden-notes.service"))
        self.m.proc(401, PROJECTS + "/midnight-game", [5173])
        made = self.make()
        made.refresh()
        return made

    def test_a_press_stops_only_what_the_list_showed(self):
        made = self.street()
        # Since the list was made: the game was started again, as other processes. They were
        # on no row, so the first press stops nothing and the list is made anew.
        self.m.end(401)
        self.m.proc(411, PROJECTS + "/midnight-game", [5173], start=88000)
        self.m.proc(412, PROJECTS + "/midnight-game", [5174], start=88100)
        status, body = made.act(pid_of(PROJECTS + "/midnight-game"), "stop", WHO)
        self.assertEqual((status, body["error"]), (409, "changed"))
        self.assertEqual((self.signals, self.events()), ([], []))
        game = [item for item in made.view()["items"] if item["name"] == "midnight-game"][0]
        self.assertEqual(game["ports"], [5173, 5174])
        # The next press is for what the list shows now.
        self.assertEqual(made.act(pid_of(PROJECTS + "/midnight-game"), "stop", WHO)[0], 200)
        self.assertEqual(sorted(pid for pid, _sig in self.signals), [411, 412])

    def test_a_helper_that_began_to_listen_since_the_list_is_left_alone(self):
        made = self.street()
        self.m.proc(450, PROJECTS + "/midnight-game", [9229], start=88000)      # an agent's helper, a moment ago
        status, body = made.act(pid_of(PROJECTS + "/midnight-game"), "stop", WHO)
        self.assertEqual((status, body["error"]), (409, "changed"))
        self.assertEqual(self.signals, [])
        self.assertTrue(self.m.running(401) and self.m.running(450))
        # One that went away since the list is no reason to stop nothing.
        self.m.end(450)
        self.assertEqual(made.act(pid_of(PROJECTS + "/midnight-game"), "stop", WHO)[0], 200)
        self.assertEqual([pid for pid, _sig in self.signals], [401])

    def test_stopping_what_has_gone_since_the_page_was_drawn_is_fine(self):
        made = self.street()
        self.m.end(401)
        self.m.end(300)
        for demo_id in (pid_of(PROJECTS + "/midnight-game"), uid_of("garden-notes.service")):
            status, body = made.act(demo_id, "stop", WHO)
            self.assertEqual((status, body), (200, {"ok": True, "demo": None, "say": "It is not running any more."}))
        self.assertEqual((self.signals, self.systemd.verbs(), self.events()), ([], [], []))
        # much later the id is not known any more
        self.clock[0] += demos.SEEN_S + 60
        made.refresh()
        self.assertEqual(made.act(pid_of(PROJECTS + "/midnight-game"), "stop", WHO)[0], 404)

    def test_an_id_that_is_not_in_the_list(self):
        made = self.street()
        real = pid_of(PROJECTS + "/midnight-game")
        for demo_id in ("", "p-0000000000", "u-0000000000", real.upper(), real + " ", " " + real, real + "\n",
                        real[:-1], "garden-notes.service", "midnight-game", PROJECTS + "/midnight-game", "401",
                        "../../etc/passwd", "$(reboot)", "; rm -rf ~", "--help", None, 7, [real], {"id": real}):
            for do in ("stop", "start"):
                status, body = made.act(demo_id, do, WHO)
                self.assertEqual((status, body["ok"], body["error"]), (404, False, "no-such-demo"), demo_id)
                self.assertTrue(body["say"])
        self.assertEqual((self.signals, self.systemd.verbs(), self.events()), ([], [], []))

    def test_a_word_that_is_neither_stop_nor_start(self):
        made = self.street()
        for do in ("", "STOP", "stop ", "restart", "kill", "stop; start", None, 1, True, ["stop"]):
            status, body = made.act(uid_of("garden-notes.service"), do, WHO)
            self.assertEqual((status, body["error"]), (400, "bad-request"), do)
        self.assertEqual((self.signals, self.systemd.verbs()), ([], []))

    def test_the_id_from_the_request_is_only_ever_compared(self):
        class Marked(str):
            """An id that would show up if it were ever put into a text or handed on."""

            def __str__(self):
                raise AssertionError("the request's id was turned into text")

            def __format__(self, spec):
                raise AssertionError("the request's id was put into a text")

        made = self.street()
        for demo_id, do in ((uid_of("garden-notes.service"), "stop"), (uid_of("garden-notes.service"), "start"),
                            (pid_of(PROJECTS + "/midnight-game"), "stop"), ("p-ffffffffff", "stop")):
            status, body = made.act(Marked(demo_id), Marked(do), WHO)
            self.assertIn(status, (200, 404))
            if body.get("demo"):
                self.assertIs(type(body["demo"]["id"]), str)
        every = [part for argv, _timeout in self.systemd.calls for part in argv]
        self.assertTrue(all(type(part) is str for part in every))
        self.assertTrue(all(type(pid) is int for pid, _sig in self.signals))
        self.assertTrue(all(type(key) is str for key in self.store.get("demos")["stopped"]))
        self.assertTrue(all(type(key) is str for key in made._seen))

    def test_one_stop_or_start_at_a_time(self):
        made = self.street()
        self.addCleanup(setattr, demos, "ACT_WAIT_S", demos.ACT_WAIT_S)
        demos.ACT_WAIT_S = 0.05
        made._acting.acquire()                                  # another press is still at work
        try:
            status, body = made.act(uid_of("garden-notes.service"), "stop", WHO)
        finally:
            made._acting.release()
        self.assertEqual((status, body), (429, {"ok": False, "error": "busy", "say":
                                                "Nadi is still stopping or starting something else. "
                                                "Try again in a moment."}))
        self.assertEqual(self.systemd.verbs(), [])

    def test_two_presses_at_the_same_moment_stop_it_once(self):
        made = self.street()
        made.sleep = lambda seconds: time.sleep(0.01)
        real = self.systemd.__call__

        def slow(argv, timeout):
            if argv[2] == "stop":
                time.sleep(0.2)
            return real(argv, timeout)

        made.run = slow
        answers = []
        hands = [threading.Thread(target=lambda: answers.append(made.act(uid_of("garden-notes.service"), "stop", WHO)))
                 for _ in range(3)]
        for hand in hands:
            hand.start()
        for hand in hands:
            hand.join(10)
        self.assertEqual([status for status, _body in answers], [200, 200, 200])
        self.assertEqual(sorted(body["say"] for _status, body in answers),
                         ["garden-notes is already stopped."] * 2 + ["garden-notes is stopped."])
        self.assertEqual(len(self.systemd.ran("stop")), 1)
        self.assertEqual(len(self.events()), 1)

    def test_who_asked_is_in_the_journal(self):
        for who, expected in ((WHO, "Asha"), ({"name": None, "device": "phone"}, "Someone"), ({}, "Someone"),
                              (None, "Someone"), ({"name": 7}, "Someone"),
                              ({"name": "A\nB\x00C \u2014 " + "x" * 100}, ("A B C - " + "x" * 100)[:40])):
            self.m = Machine(self)
            made = self.street()
            made.act(pid_of(PROJECTS + "/midnight-game"), "stop", who)
            level, kind, title, detail = self.events()[0]
            self.assertEqual((level, kind, title), ("info", "action", "midnight-game was stopped"))
            self.assertEqual(detail, "%s asked Nadi to stop it." % expected)
            self.assertIsNone(self.store.recent_events(1)[0]["link"])

    def test_every_sentence_is_plain(self):
        made = self.street()
        said = [made.act(uid_of("garden-notes.service"), "start", WHO), made.act("nope", "stop", WHO),
                made.act(pid_of(PROJECTS + "/midnight-game"), "start", WHO),
                made.act(pid_of(PROJECTS + "/midnight-game"), "stop", WHO),
                made.act(pid_of(PROJECTS + "/midnight-game"), "stop", WHO),
                made.act(uid_of("garden-notes.service"), "stop", WHO),
                made.act(uid_of("garden-notes.service"), "stop", WHO),
                made.act(uid_of("garden-notes.service"), "start", WHO),
                made.act(uid_of("garden-notes.service"), "wave", WHO)]
        self.assertEqual([status for status, _body in said], [200, 404, 409, 200, 200, 200, 200, 200, 400])
        texts = [body["say"] for _status, body in said] + list(demos._SAY.values()) + [
            demos._NOT_STOPPED, demos._NOT_STARTED, demos._CAME_BACK, demos._STILL_GOING, demos._JUST_STARTED]
        texts += [text for event in self.events() for text in event[2:]]
        for text in texts:
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\n", text)
            self.assertLess(len(text), 100, text)
        for text in [body["say"] for _status, body in said] + list(demos._SAY.values()):
            self.assertTrue(text.endswith("."), text)
        for _status, body in said:
            self.assertEqual(set(body), {"ok", "demo", "say"} if body["ok"] else {"ok", "error", "say"})

    def test_a_name_from_outside_is_tidied_before_it_is_said_or_written(self):
        odd = "evil\n\x1b[31m \u2014 <script>alert(1)<script> " + "y" * 80
        self.m.proc(300, PROJECTS + "/" + odd, [8300])
        made = self.make()
        made.refresh()
        status, body = made.act(pid_of(PROJECTS + "/" + odd), "stop", WHO)
        self.assertEqual(status, 200)
        title = self.events()[0][2]
        for text in (body["say"], title):
            self.assertNotIn("\n", text)
            self.assertNotIn("\x1b", text)
            self.assertNotIn("\u2014", text)
            self.assertLess(len(text), 80)
        self.assertTrue(title.startswith("evil [31m - <script>"))          # shown as text; the page never runs it

    def test_without_the_table_nothing_runs_and_the_answer_is_503(self):
        class Never:
            def __getattr__(self, name):
                raise AssertionError("the store was used for %s" % name)

        self.addCleanup(setattr, demos, "Finder", demos.Finder)

        class NoFinder:
            def __init__(self, *args, **kwargs):
                raise AssertionError("a finder was made")

        demos.Finder = NoFinder
        ran = []
        for table in (None, {}, actions.check_settings(None), actions.check_settings({"allow": ["you@example.com"]}),
                      {"demos": None}, {"demos": {}}):
            made = demos.Demos(table, Never(), self.m.root, port=NADI_PORT, run=lambda *a: ran.append(a))
            self.assertFalse(made.enabled)
            self.assertIsNone(made.finder)
            self.assertIsNone(made.refresh())
            self.assertIsNone(made.refresh([(8300, UID, 9001)]))
            self.assertEqual(made.view(), {"ts": None, "items": []})
            for do in ("stop", "start", "wave"):
                status, body = made.act("p-0000000000", do, WHO)
                self.assertEqual((status, body["ok"], body["error"]), (503, False, "not-enabled"))
                self.assertTrue(body["say"].endswith("."))
        self.assertEqual(ran, [])


# ---------------------------------------------------------------- real processes (Linux only)

@unittest.skipUnless(sys.platform.startswith("linux") and os.path.exists("/proc/self/cwd")
                     and os.path.exists("/proc/net/tcp"), "needs a real /proc: Linux only")
class RealProcessTests(unittest.TestCase):
    """Two real children that listen on a port, each from its own folder. Nadi must end the one
    it was asked to end, with a real signal, and leave the other and this very process alone."""

    CHILD = ("import socket, sys, time\n"
             "s = socket.socket()\n"
             "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
             "s.bind(('127.0.0.1', 0))\n"
             "s.listen(1)\n"
             "print(s.getsockname()[1], flush=True)\n"
             "time.sleep(120)\n")

    def start(self, folder):
        os.makedirs(folder)
        child = subprocess.Popen([sys.executable, "-c", self.CHILD], cwd=folder, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, close_fds=True)
        self.addCleanup(self.reap, child)
        port = int(child.stdout.readline().decode().strip())
        return child, port

    @staticmethod
    def reap(child):
        if child.poll() is None:
            child.kill()
        child.wait(10)
        child.stdout.close()

    def setUp(self):
        self.addCleanup(setattr, demos, "log", demos.log)
        demos.log = lambda msg: None
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="nadi-demos-real-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.projects = os.path.join(self.tmp, "projects")
        self.alpha, self.alpha_port = self.start(os.path.join(self.projects, "alpha"))
        self.beta, self.beta_port = self.start(os.path.join(self.projects, "beta"))
        self.outside, self.outside_port = self.start(os.path.join(self.tmp, "elsewhere"))
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.ran = []
        table = {"allow": ["you@example.com"], "demos": {"roots": [self.projects], "never": []}}
        # Unit descriptions may be asked for when the tests themselves run inside a service;
        # nothing else may be run, and no answer is needed.
        self.demos = demos.Demos(table, self.store, Root("/"), port=None, run=self.systemctl)

    def systemctl(self, argv, timeout):
        self.ran.append(argv)
        return None

    def by_project(self):
        self.demos.refresh()
        return {item["project"]: item for item in self.demos.view()["items"]}

    def test_the_right_one_ends_and_the_others_live(self):
        listed = self.by_project()
        self.assertEqual(sorted(listed), ["alpha", "beta"])                 # not the one outside the root
        self.assertEqual(listed["alpha"]["ports"], [self.alpha_port])
        self.assertEqual(listed["beta"]["ports"], [self.beta_port])
        self.assertEqual(listed["alpha"]["kind"], "process")
        self.assertGreater(listed["alpha"]["mem"], 0)
        self.assertLess(abs(listed["alpha"]["since"] - time.time()), 120)

        status, body = self.demos.act(listed["alpha"]["id"], "stop", WHO)
        self.assertEqual((status, body["ok"], body["demo"]), (200, True, None))
        self.assertEqual(self.alpha.wait(10), -signal.SIGTERM)
        self.assertIsNone(self.beta.poll())
        self.assertIsNone(self.outside.poll())
        self.assertEqual(sorted(self.by_project()), ["beta"])
        with socket.socket() as probe:                                      # beta still answers
            probe.settimeout(5)
            probe.connect(("127.0.0.1", self.beta_port))
        self.assertEqual([argv for argv in self.ran if argv[2] in ("stop", "start")], [])
        entry = self.store.recent_events(1)[0]
        self.assertEqual((entry["kind"], entry["level"], entry["title"]), ("action", "info", "alpha was stopped"))

    def test_this_process_is_never_a_demo_even_from_inside_a_root(self):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(os.path.join(self.projects, "alpha"))
        with socket.socket() as mine:
            mine.bind(("127.0.0.1", 0))
            mine.listen(1)
            listed = self.by_project()
            self.assertEqual(listed["alpha"]["ports"], [self.alpha_port])   # the child's port, not this one
            found = self.demos._found[listed["alpha"]["id"]]
            self.assertEqual([pid for pid, _start in found.procs], [self.alpha.pid])

    def test_a_child_that_ignores_sigterm_gets_sigkill(self):
        stubborn = os.path.join(self.projects, "stubborn")
        os.makedirs(stubborn)
        code = "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n" + self.CHILD
        child = subprocess.Popen([sys.executable, "-c", code], cwd=stubborn, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, close_fds=True)
        self.addCleanup(self.reap, child)
        child.stdout.readline()
        self.addCleanup(setattr, demos, "TERM_WAIT_S", demos.TERM_WAIT_S)
        demos.TERM_WAIT_S = 0.5
        # This test is the child's parent, so the child stays as a zombie until it is reaped:
        # Nadi must count that as ended.
        status, _body = self.demos.act(self.by_project()["stubborn"]["id"], "stop", WHO)
        self.assertEqual(status, 200)
        self.assertEqual(child.wait(10), -signal.SIGKILL)
        self.assertIsNone(self.alpha.poll())


if __name__ == "__main__":
    unittest.main()
