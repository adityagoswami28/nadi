"""`GET /api/logs` (API.md "Logs"): who may read, the checks in their order, what reaches journalctl,
and how its output is made safe to show. journalctl itself is stood in for, the way the other
tests stand in for systemctl; `run_journal` is also run for real against a small Python script."""

import gzip
import http.client
import json
import sys
import threading
import time
import unittest

from helpers import make_watch, trust_serve
from nadi import actions, logs, server, slow, who
from test_server import ServerCase

CUR = "s=%s;i=%x;b=%s;m=1f2e3d;t=63f0a1b2c3d4e;x=8c41"
SEQ = "6a1f" * 8
BOOT = "93ce" * 8


def cursor(n):
    return CUR % (SEQ, n, BOOT)


def entry(n, message="line %d", priority="6", **extra):
    data = {"__CURSOR": cursor(n), "__REALTIME_TIMESTAMP": str(1797222600123000 + n * 1000000),
            "__MONOTONIC_TIMESTAMP": "642442444313", "_BOOT_ID": BOOT, "PRIORITY": priority,
            "MESSAGE": (message % n) if isinstance(message, str) and "%d" in message else message}
    data.update(extra)
    return data


def journal(*entries):
    return b"".join(json.dumps(e).encode() + b"\n" for e in entries)


class StandIn:
    """Stands in for journalctl: remembers every command line, answers from a list."""

    def __init__(self, *answers):
        self.argvs = []
        self.answers = list(answers) or [(0, journal(entry(1), entry(2)), "", False)]

    def __call__(self, argv, timeout):
        self.argvs.append(list(argv))
        self.timeouts = getattr(self, "timeouts", []) + [timeout]
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return answer


LOGS_ON = {"allow": ["you@example.com"], "serve": True, "logs": {"lines": 80},
           "machine": {"upgrade": True, "restart": False}}


def watch_with(table=LOGS_ON):
    watch = make_watch()
    watch["actions"] = actions.check_settings(table)
    return watch


def snapshot_of(watch):
    """The parts of a snapshot logs.py reads: the services as App lists them (with a found one)."""
    services = [{"key": s["key"], "scope": s["scope"], "unit": s.get("unit"), "found": False}
                for s in watch["services"]]
    services.append({"key": "auto.recipe-box", "scope": "user", "unit": "recipe-box.service", "found": True})
    return {"services": services, "jobs": [{"key": j["key"], "scope": j["scope"]} for j in watch["jobs"]],
            "actions": {"agent": False}}


# ---------------------------------------------------------------- the pieces


class QueryTests(unittest.TestCase):
    def test_good_requests(self):
        self.assertEqual(logs.parse_query("kind=service&key=photo-library"),
                         {"kind": "service", "key": "photo-library", "after": None, "until": None})
        self.assertEqual(logs.parse_query("kind=upgrade"), {"kind": "upgrade", "key": None, "after": None, "until": None})
        self.assertEqual(logs.parse_query("kind=job&key=backup&until=1797200000")["until"], 1797200000.0)
        self.assertEqual(logs.parse_query("kind=job&key=backup&until=1797200000.25")["until"], 1797200000.25)
        self.assertEqual(logs.parse_query("kind=job&key=backup&after=" + cursor(5))["after"], cursor(5))
        self.assertEqual(logs.parse_query("kind=job&key=backup&after=" + cursor(5).replace("=", "%3D").replace(";", "%3B"))
                         ["after"], cursor(5))
        self.assertEqual(logs.parse_query("kind=job&key=backup&_=12345")["key"], "backup")     # others are ignored

    def test_bad_requests(self):
        bad = [
            "", "kind=", "kind=container&key=photo-db", "kind=probe&key=x", "kind=SERVICE&key=x",
            "kind=service", "kind=service&key=", "kind=service&key=" + "k" * 129,
            "kind=upgrade&key=x", "kind=upgrade&key=",
            "kind=service&key=a&key=b", "kind=service&kind=job&key=a",
            "kind=service&key=a&after=" + cursor(1) + "&until=1797200000",
            "kind=service&key=a&until=", "kind=service&key=a&until=nan", "kind=service&key=a&until=inf",
            "kind=service&key=a&until=-1", "kind=service&key=a&until=1e9", "kind=service&key=a&until=%201",
            "kind=service&key=a&until=1797200000%0A", "kind=service&key=a&until=\u0661\u0662",
            "kind=service&key=a&until=99999999999", "kind=service&key=a&until=1.2345678",
            "&".join("x%d=1" % i for i in range(9)) + "&kind=upgrade",
        ]
        bad_cursors = [
            "", "x", cursor(1).upper(), cursor(1) + ";", cursor(1) + "\n", " " + cursor(1),
            cursor(1).replace("s=", "S="), cursor(1).replace(";x=8c41", ""), cursor(1) + ";y=1",
            cursor(1).replace("i=1", "i=" + "1" * 17), cursor(1).replace(SEQ, SEQ[:31]),
            cursor(1).replace(SEQ, SEQ[:31] + "g"), "--output=export", "-n 100000", "s=$(reboot)",
            cursor(1).replace(";i=", ";;i="), cursor(1).replace("x=8c41", "x="), cursor(1) + "%00",
        ]
        bad += ["kind=service&key=a&after=" + c for c in bad_cursors]
        for query in bad:
            self.assertIsNone(logs.parse_query(query), query)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.watch = watch_with()
        self.snap = snapshot_of(self.watch)

    def src(self, kind, key=None, snap=None, watch=None):
        return logs.source({"kind": kind, "key": key}, self.snap if snap is None else snap,
                           self.watch if watch is None else watch)

    def test_units_come_from_nadis_own_lists(self):
        self.assertEqual(self.src("service", "photo-library"), ("photo-library.service", "user"))
        self.assertEqual(self.src("service", "docker"), ("docker.service", "system"))
        self.assertEqual(self.src("service", "auto.recipe-box"), ("recipe-box.service", "user"))   # found by Nadi
        self.assertEqual(self.src("job", "backup"), ("backup.service", "system"))
        self.assertEqual(self.src("upgrade"), ("nadi-upgrade.service", "system"))

    def test_an_entry_without_its_unit_takes_it_from_the_settings(self):
        snap = {"services": [{"key": "photo-library", "scope": "user"}]}       # a 1.4-shaped entry
        self.assertEqual(self.src("service", "photo-library", snap=snap), ("photo-library.service", "user"))

    def test_no_log(self):
        self.assertIsNone(self.src("service", "notes-sync"))                 # a probe
        self.assertIsNone(self.src("service", "nobody"))
        self.assertIsNone(self.src("service", "backup"))                     # a job's key is no service
        self.assertIsNone(self.src("job", "photo-library"))
        self.assertIsNone(self.src("job", "nobody"))
        self.assertIsNone(self.src("service", "photo-db"))                   # a container
        snap = {"services": [{"key": "odd", "scope": "user", "unit": "-n100.service"},
                             {"key": "glob", "scope": "user", "unit": "*.service"},
                             {"key": "space", "scope": "user", "unit": "a b.service"},
                             {"key": "other", "scope": "probe", "unit": "x.service"}]}
        for key in ("odd", "glob", "space", "other"):
            self.assertIsNone(self.src("service", key, snap=snap), key)
        self.assertEqual(self.src("service", "x", snap={"services": [
            {"key": "x", "scope": "user", "unit": "name\\x2dwith\\x2descapes.service"}]}),
            ("name\\x2dwith\\x2descapes.service", "user"))

    def test_upgrade_needs_install_updates(self):
        self.assertIsNone(self.src("upgrade", watch=watch_with(dict(LOGS_ON, machine={"upgrade": False}))))
        self.assertIsNone(self.src("upgrade", watch=watch_with({k: v for k, v in LOGS_ON.items() if k != "machine"})))
        snap = dict(self.snap, machine={"upgrade": {"offered": False, "why_not": "no-helper"}})
        self.assertIsNone(self.src("upgrade", snap=snap))
        snap = dict(self.snap, machine={"upgrade": {"offered": True, "why_not": None}})
        self.assertEqual(self.src("upgrade", snap=snap), ("nadi-upgrade.service", "system"))


class CleanTests(unittest.TestCase):
    def test_colours_and_control_characters_go(self):
        cases = {
            "\x1b[31;1mred\x1b[0m and plain": "red and plain",
            "\x1b]0;a title\x07after": "after",
            "\x1b]8;;https://example.com\x1b\\a link\x1b]8;;\x1b\\": "a link",
            "\x1b(Bcharset": "charset",
            "\x9b31mC1 CSI": "C1 CSI",
            "tab\there\nnew line\rreturn": "tab here new line return",
            "bell\x07 nul\x00 del\x7f": "bell nul del",
            "\u202edesrever\u202c": "desrever",
            "naïve café ✓": "naïve café ✓",
            "  padded  ": "padded",
        }
        for raw, want in cases.items():
            self.assertEqual(logs.clean(raw), want, repr(raw))

    def test_cut_at_500_characters(self):
        self.assertEqual(len(logs.clean("x" * 100000)), 500)
        self.assertEqual(len(logs.clean("é" * 1000)), 500)

    def test_lone_surrogates_are_replaced(self):
        text = logs.clean("a\ud800b")
        text.encode("utf-8")                                    # would raise if one were left
        self.assertTrue(text.startswith("a") and text.endswith("b") and "\ufffd" in text)


class ParseTests(unittest.TestCase):
    def test_lines_times_priorities_and_cursors(self):
        got = logs.parse(journal(entry(1, "started", "6"), entry(2, "could not open the folder", "3"),
                                 entry(3, "no priority", priority=None)))
        self.assertEqual([(e["ts"], e["priority"], e["text"]) for e in got],
                         [(1797222601.123, 6, "started"), (1797222602.123, 3, "could not open the folder"),
                          (1797222603.123, None, "no priority")])
        self.assertEqual(got[-1]["cursor"], cursor(3))

    def test_priorities_outside_journalds_eight_are_none(self):
        for value in ("8", "-1", "03", "", "x", 3, ["3", "4"]):
            self.assertIsNone(logs.parse(journal(entry(1, priority=value)))[0]["priority"], value)

    def test_binary_and_invalid_utf8(self):
        raw = list("ok \xff\xfe ".encode("latin-1")) + [27, 91, 51, 49, 109] + list(b"red\x00end")
        got = logs.parse(journal(entry(1, raw)))
        self.assertEqual(got[0]["text"], "ok \ufffd\ufffd red" + "end")
        got = logs.parse(journal(entry(1, [300, 1])) + journal(entry(2, [True])) + journal(entry(3, {"a": 1})))
        self.assertEqual([e["text"] for e in got], ["", "", ""])
        # Bytes that are not UTF-8 straight in the output (journalctl never writes them, but still)
        got = logs.parse(b'{"__CURSOR":"%s","__REALTIME_TIMESTAMP":"1","MESSAGE":"a\xff\xfeb"}\n' % cursor(1).encode())
        self.assertEqual(got[0]["text"], "a\ufffd\ufffdb")

    def test_a_field_written_twice_shows_the_first(self):
        self.assertEqual(logs.parse(journal(entry(1, ["first", "second"])))[0]["text"], "first")
        self.assertEqual(logs.parse(journal(entry(1, [[104, 105], "x"])))[0]["text"], "hi")

    def test_a_line_over_4_kb_is_named_not_shown(self):
        self.assertEqual(logs.parse(journal(entry(1, None)))[0]["text"], logs.SAY["too-long"])

    def test_huge_lines_and_junk_never_crash(self):
        out = (journal(entry(1, "y" * 200000)) + b"not json\n[1,2]\n\"text\"\n{}\n" + b"{" * 5000 + b"\n"
               + b'{"__REALTIME_TIMESTAMP":"12x"}\n' + b'{"__REALTIME_TIMESTAMP":"' + b"9" * 30 + b'"}\n'
               + journal(entry(2, "last")) + b'{"__CURSOR":"half a li')
        got = logs.parse(out)
        self.assertEqual([len(e["text"]) for e in got], [500, 4])

    def test_a_cursor_that_is_not_journalds_is_not_handed_out(self):
        got = logs.parse(journal(entry(1, __CURSOR="s=1;--output=export")))
        self.assertIsNone(got[0]["cursor"])


class MarkTests(unittest.TestCase):
    def test_logs_on_services_and_jobs(self):
        services = [{"key": "a", "scope": "user"}, {"key": "b", "scope": "system"}, {"key": "c", "scope": "probe"}]
        jobs = [{"key": "backup", "scope": "system"}]
        snap = logs.mark({"services": services, "jobs": jobs, "actions": {"agent": False}}, watch_with())
        self.assertEqual([s["logs"] for s in snap["services"]], [True, True, False])
        self.assertEqual([j["logs"] for j in snap["jobs"]], [True])
        self.assertEqual(snap["actions"], {"agent": False, "logs": True})
        self.assertNotIn("logs", services[0])                    # the app's own lists are not changed
        off = logs.mark({"services": services, "jobs": jobs, "actions": {}}, watch_with({"allow": ["you@example.com"]}))
        self.assertEqual([s["logs"] for s in off["services"]] + [j["logs"] for j in off["jobs"]], [False] * 4)
        self.assertIs(off["actions"]["logs"], False)
        self.assertIs(logs.mark({"actions": {}}, {})["actions"]["logs"], False)

    def test_the_apps_snapshot_carries_them(self):
        from test_app import make_app
        app, _root = make_app(self)
        app.watch["actions"] = actions.check_settings(LOGS_ON)
        snap = json.loads(app.snapshot_json())
        self.assertEqual({s["key"]: s["logs"] for s in snap["services"]},
                         {"media-server": True, "photo-library": True, "notes-sync": False, "docker": True,
                          "tailscaled": True})
        self.assertTrue(all(j["logs"] for j in snap["jobs"]))
        self.assertIs(snap["actions"]["logs"], True)
        self.assertNotIn("logs", app.slow["services"][0])

    def test_me(self):
        yes = {"can_act": True, "name": "Asha", "device": "phone", "why": None}
        self.assertEqual(logs.me(yes, LOGS_ON), dict(yes, may_read_logs=True))
        self.assertEqual(list(logs.me(yes, LOGS_ON)), ["can_act", "may_read_logs", "name", "device", "why"])
        self.assertIs(logs.me(yes, {"allow": ["you@example.com"], "logs": None})["may_read_logs"], False)
        self.assertIs(logs.me(dict(yes, can_act=False, why="not-allowed"), LOGS_ON)["may_read_logs"], False)


class RunJournalTests(unittest.TestCase):
    """run_journal for real, with a small Python program standing in for journalctl."""

    def test_output_and_exit_code(self):
        code, out, err, late = logs.run_journal(
            [sys.executable, "-c", "import sys; sys.stdout.write('a\\n'); sys.stderr.write('Hint: x'); sys.exit(3)"], 5)
        self.assertEqual((code, out, err, late), (3, b"a\n", "Hint: x", False))

    def test_too_slow_keeps_what_came(self):
        started = time.monotonic()
        code, out, _err, late = logs.run_journal(
            [sys.executable, "-c", "import sys, time; sys.stdout.write('first\\n'); sys.stdout.flush(); time.sleep(30)"],
            1.0)
        self.assertTrue(late)
        self.assertEqual(out, b"first\n")
        self.assertLess(time.monotonic() - started, 5)

    def test_a_program_that_is_not_there(self):
        self.assertIsNone(logs.run_journal(["/nonexistent/journalctl"], 1))

    def test_too_much_output_stops_it_and_keeps_only_the_cap(self):
        """More than OUT_MAX on its output: reading stops, the program is killed and reaped, and
        what came, up to the cap, is answered as cut short."""
        self.addCleanup(setattr, logs, "OUT_MAX", logs.OUT_MAX)
        logs.OUT_MAX = 64 * 1024
        started = time.monotonic()
        code, out, _err, late = logs.run_journal(
            [sys.executable, "-c", "import sys, time\n"
                                   "for _ in range(80): sys.stdout.write('x' * 65535 + '\\n')\n"
                                   "sys.stdout.flush(); time.sleep(30)"], 10)
        self.assertEqual(late, "big")
        self.assertLessEqual(len(out), logs.OUT_MAX)
        self.assertIsNotNone(code)                              # reaped: it has an exit status
        self.assertLess(time.monotonic() - started, 5)          # it did not wait for the timeout

    def test_too_much_error_output_stops_it_too(self):
        self.addCleanup(setattr, logs, "ERR_MAX", logs.ERR_MAX)
        logs.ERR_MAX = 8 * 1024
        code, _out, err, late = logs.run_journal(
            [sys.executable, "-c", "import sys, time\n"
                                   "for _ in range(80): sys.stderr.write('e' * 65535)\n"
                                   "sys.stderr.flush(); time.sleep(30)"], 10)
        self.assertEqual(late, "big")
        self.assertLessEqual(len(err), logs.STDERR_MAX)
        self.assertIsNotNone(code)


class ReaderTests(unittest.TestCase):
    ASK = {"kind": "service", "key": "photo-library", "after": None, "until": None}
    SRC = ("photo-library.service", "user")

    def reader(self, *answers, readable=True, clock=None):
        self.journal = StandIn(*answers)
        return logs.Reader(run=self.journal, clock=clock, readable=lambda: readable)

    def test_the_newest_lines(self):
        status, body = self.reader().read("asha", self.SRC, self.ASK, 80)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"kind": "service", "key": "photo-library", "unit": "photo-library.service",
                                "scope": "user", "lines": [{"ts": 1797222601.123, "priority": 6, "text": "line 1"},
                                                           {"ts": 1797222602.123, "priority": 6, "text": "line 2"}],
                                "cursor": cursor(2), "follow": True, "skipped": False, "state": "ok", "say": None})
        self.assertEqual(self.journal.argvs, [["journalctl", "--user", "-u", "photo-library.service", "-o", "json",
                                               "--output-fields=MESSAGE,PRIORITY", "--no-pager", "-n", "80"]])
        self.assertEqual(self.journal.timeouts, [5.0])

    def test_a_system_unit(self):
        self.reader().read("asha", ("docker.service", "system"), self.ASK, 30)
        self.assertEqual(self.journal.argvs[0][:3], ["journalctl", "-u", "docker.service"])
        self.assertNotIn("--user", self.journal.argvs[0])
        self.assertEqual(self.journal.argvs[0][-2:], ["-n", "30"])

    def test_after_gives_only_newer_lines(self):
        ask = dict(self.ASK, after=cursor(1))
        status, body = self.reader((0, journal(entry(2), entry(3)), "", False)).read("asha", self.SRC, ask, 80)
        self.assertEqual(self.journal.argvs[0][-4:], ["-n", "81", "--after-cursor", cursor(1)])
        self.assertEqual(([line["text"] for line in body["lines"]], body["cursor"], body["skipped"], body["follow"]),
                         (["line 2", "line 3"], cursor(3), False, True))

    def test_after_with_nothing_new(self):
        ask = dict(self.ASK, after=cursor(7))
        status, body = self.reader((0, b"", "", False)).read("asha", self.SRC, ask, 80)
        self.assertEqual((status, body["lines"], body["cursor"], body["state"], body["say"]),
                         (200, [], cursor(7), "ok", None))

    def test_after_with_more_than_fit_gives_the_newest_and_says_so(self):
        many = journal(*[entry(n) for n in range(2, 13)])               # 11 lines after the cursor, 10 fit
        newest = journal(*[entry(n) for n in range(20, 30)])
        ask = dict(self.ASK, after=cursor(1))
        status, body = self.reader((0, many, "", False), (0, newest, "", False)).read("asha", self.SRC, ask, 10)
        self.assertEqual(self.journal.argvs[1][-2:], ["-n", "10"])
        self.assertNotIn("--after-cursor", self.journal.argvs[1])
        self.assertTrue(body["skipped"])
        self.assertEqual([line["text"] for line in body["lines"]], ["line %d" % n for n in range(20, 30)])
        self.assertLessEqual(self.journal.timeouts[1], 5.0)

    def test_until_gives_the_lines_up_to_then_and_no_following(self):
        ask = dict(self.ASK, until=1797200000.5)
        status, body = self.reader().read("asha", self.SRC, ask, 80)
        self.assertEqual(self.journal.argvs[0][-4:], ["-n", "80", "--until", "@1797200000.500"])
        self.assertEqual((body["follow"], body["skipped"], body["cursor"]), (False, False, cursor(2)))
        status, body = self.reader((0, b"", "", False)).read("asha", self.SRC, ask, 80)
        self.assertEqual((body["state"], body["say"]), ("empty", logs.SAY["empty-until"]))

    def test_nothing_written(self):
        status, body = self.reader((0, b"", "", False)).read("asha", self.SRC, self.ASK, 80)
        self.assertEqual((status, body["lines"], body["cursor"], body["state"]), (200, [], None, "empty"))
        self.assertEqual(body["say"], logs.SAY["empty"])

    def test_only_the_newest_that_fit(self):
        status, body = self.reader((0, journal(*[entry(n) for n in range(1, 20)]), "", False)).read(
            "asha", self.SRC, self.ASK, 10)
        self.assertEqual(len(body["lines"]), 10)
        self.assertEqual(body["lines"][-1]["text"], "line 19")

    def test_a_system_journal_nadi_cannot_read(self):
        hint = ("Hint: You are currently not seeing messages from other users and the system.\n"
                "      Users in groups 'adm', 'systemd-journal' can see all messages.\n")
        src = ("docker.service", "system")
        for answer, readable in (((0, b"", hint, False), True),
                                 ((0, b"", "", False), False),          # no hint, but the account is in no such group
                                 ((0, b"", "No journal files were opened due to insufficient permissions.", False), True),
                                 ((0, b"", hint.replace("other users and ", ""), False), True)):
            status, body = self.reader(answer, readable=readable).read("asha", src, self.ASK, 80)
            self.assertEqual((status, body["state"], body["lines"]), (200, "no-access", []), answer)
            self.assertEqual(body["say"], logs.SAY["no-access"])
        # Its own user journal it can always read: nothing there is "nothing written".
        status, body = self.reader((0, b"", "", False), readable=False).read("asha", self.SRC, self.ASK, 80)
        self.assertEqual(body["state"], "empty")
        # Following with a cursor and nothing new is nothing new, whatever the groups say.
        ask = dict(self.ASK, after=cursor(3))
        status, body = self.reader((0, b"", "", False), readable=False).read("asha", src, ask, 80)
        self.assertEqual((body["state"], body["cursor"]), ("ok", cursor(3)))
        # A hint about other users only is no reason: the system's messages are there.
        status, body = self.reader((0, journal(entry(1)), "not seeing messages from other users.", False)).read(
            "asha", src, self.ASK, 80)
        self.assertEqual(body["state"], "ok")

    def test_too_slow(self):
        status, body = self.reader((None, journal(entry(1)) + b'{"__CURS', "", True)).read("asha", self.SRC, self.ASK, 80)
        self.assertEqual((status, body["state"], len(body["lines"]), body["cursor"]), (200, "slow", 1, cursor(1)))
        self.assertEqual(body["say"], logs.SAY["slow"])
        status, body = self.reader((None, b"", "", True)).read("asha", self.SRC, self.ASK, 80)
        self.assertEqual((body["state"], body["say"], body["lines"]), ("slow", logs.SAY["slow-none"], []))

    def test_journalctl_that_cannot_run_or_refuses(self):
        self.assertEqual(self.reader(None).read("asha", self.SRC, self.ASK, 80),
                         (502, {"ok": False, "error": "failed", "say": logs.REFUSE["failed"]}))
        status, body = self.reader((1, b"", "Failed to seek to cursor: Invalid argument", False)).read(
            "asha", self.SRC, self.ASK, 80)
        self.assertEqual((status, body["error"]), (502, "failed"))
        self.assertNotIn("seek", body["say"])                   # its words stay on the server

    def test_a_log_too_long_to_read_says_so(self):
        status, body = self.reader((0, journal(entry(1), entry(2)) + b'{"__REALTIME', "", "big")).read(
            "asha", self.SRC, self.ASK, 80)
        self.assertEqual(status, 200)
        self.assertEqual((body["state"], body["say"]), ("slow", logs.SAY["big"]))
        self.assertEqual([line["text"] for line in body["lines"]], ["line 1", "line 2"])   # half a line left out

    def test_one_a_second_for_each_person(self):
        now = [100.0]
        reader = self.reader(clock=lambda: now[0])
        self.assertEqual(reader.read("asha", self.SRC, self.ASK, 80)[0], 200)
        now[0] = 100.5
        status, body = reader.read("asha", self.SRC, self.ASK, 80)
        self.assertEqual((status, body["error"]), (429, "too-many"))
        self.assertEqual(reader.read("sam", self.SRC, self.ASK, 80)[0], 200)    # someone else
        now[0] = 101.01
        self.assertEqual(reader.read("asha", self.SRC, self.ASK, 80)[0], 200)
        self.assertEqual(len(self.journal.argvs), 3)                            # a refusal runs nothing

    def test_at_most_two_at_once(self):
        go, inside = threading.Event(), threading.Semaphore(0)

        def slow_journal(argv, timeout):
            inside.release()
            go.wait(5)
            return 0, journal(entry(1)), "", False

        reader = logs.Reader(run=slow_journal, readable=lambda: True)
        results = []
        threads = [threading.Thread(target=lambda p=p: results.append(reader.read(p, self.SRC, self.ASK, 80)[0]))
                   for p in ("asha", "sam")]
        for t in threads:
            t.start()
        self.assertTrue(inside.acquire(timeout=5) and inside.acquire(timeout=5))
        status, body = reader.read("kiran", self.SRC, self.ASK, 80)
        self.assertEqual((status, body["error"], body["say"]), (429, "too-many", logs.REFUSE["busy"]))
        go.set()
        for t in threads:
            t.join(5)
        self.assertEqual(results, [200, 200])
        self.assertEqual(reader.read("kiran", self.SRC, self.ASK, 80)[0], 200)   # a free slot again, and no wait

    def test_a_bug_in_the_stand_in_still_frees_the_slot(self):
        def broken(argv, timeout):
            raise RuntimeError("bug")
        reader = logs.Reader(run=broken, readable=lambda: True)
        for person in ("a", "b", "c"):
            with self.assertRaises(RuntimeError):
                reader.read(person, self.SRC, self.ASK, 80)


# ---------------------------------------------------------------- the request, end to end


class EndpointTests(ServerCase):
    """`GET /api/logs` through the real server, with journalctl stood in for."""

    def setUp(self):
        super().setUp()
        self.app.watch = watch_with()
        self.app.snapshot = lambda: snapshot_of(self.app.watch)
        who.forget()
        self.addCleanup(who.forget)
        trust_serve(self)
        self.journal = StandIn()
        self.addCleanup(setattr, logs, "run_journal", logs.run_journal)
        logs.run_journal = self.journal
        self.listener.logs._readable_fn = lambda: True
        self.clock = [1000.0]
        self.listener.logs._clock = lambda: self.clock[0]

    def ask(self, query="kind=service&key=photo-library", drop=(), method="GET", **headers):
        """A request as Nadi's own page sends it through Tailscale Serve, with changes."""
        hdrs = {"X-Nadi-Action": "1", "Tailscale-User-Login": "you@example.com", "Tailscale-User-Name": "Asha Rao"}
        hdrs.update({name.replace("_", "-"): value for name, value in headers.items()})
        for name in drop:
            del hdrs[name]
        self.clock[0] += 2                                      # never the limit of one a second, unless meant
        resp, raw = self.get("/api/logs" + ("?" + query if query is not None else ""), method=method, headers=hdrs,
                             host="homelab:10800")
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertEqual(resp.getheader("Content-Type"), "application/json; charset=utf-8")
        self.assert_security_headers(resp)
        return resp, (json.loads(raw) if raw else None)

    def refused(self, status, error, **kwargs):
        resp, body = self.ask(**kwargs)
        self.assertEqual((resp.status, body["ok"], body["error"]), (status, False, error), kwargs)
        self.assertEqual(set(body), {"ok", "error", "say"})
        self.assertTrue(body["say"].endswith("."))
        return resp, body

    def test_200(self):
        resp, body = self.ask()
        self.assertEqual(resp.status, 200)
        self.assertEqual(body["unit"], "photo-library.service")
        self.assertEqual([line["text"] for line in body["lines"]], ["line 1", "line 2"])
        self.assertEqual(self.journal.argvs, [["journalctl", "--user", "-u", "photo-library.service", "-o", "json",
                                               "--output-fields=MESSAGE,PRIORITY", "--no-pager", "-n", "80"]])

    def test_a_long_answer_is_packed_and_still_not_stored(self):
        self.journal.answers = [(0, journal(*[entry(n, "x" * 400 + " %d") for n in range(1, 40)]), "", False)]
        self.clock[0] += 2
        resp, raw = self.get("/api/logs?kind=service&key=photo-library", host="homelab:10800", headers={
            "X-Nadi-Action": "1", "Tailscale-User-Login": "you@example.com", "Accept-Encoding": "gzip"})
        self.assertEqual((resp.status, resp.getheader("Content-Encoding")), (200, "gzip"))
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertEqual(len(json.loads(gzip.decompress(raw))["lines"]), 39)

    def test_the_settings_say_how_many_lines(self):
        self.app.watch = watch_with(dict(LOGS_ON, logs={"lines": 25}))
        self.ask()
        self.assertEqual(self.journal.argvs[-1][-2:], ["-n", "25"])

    def test_a_found_service_a_job_and_the_upgrade(self):
        self.assertEqual(self.ask("kind=service&key=auto.recipe-box")[1]["unit"], "recipe-box.service")
        _resp, body = self.ask("kind=job&key=backup")
        self.assertEqual((body["kind"], body["key"], body["unit"], body["scope"]), ("job", "backup", "backup.service", "system"))
        _resp, body = self.ask("kind=upgrade")
        self.assertEqual((body["key"], body["unit"]), (None, "nadi-upgrade.service"))
        self.assertEqual(self.journal.argvs[-1][:3], ["journalctl", "-u", "nadi-upgrade.service"])

    def test_only_the_cursor_and_the_time_reach_the_command_line(self):
        self.ask("kind=service&key=photo-library&after=" + cursor(9))
        self.ask("kind=service&key=photo-library&until=1797200000")
        self.assertEqual(self.journal.argvs[0][-2:], ["--after-cursor", cursor(9)])
        self.assertEqual(self.journal.argvs[1][-2:], ["--until", "@1797200000.000"])
        for argv in self.journal.argvs:
            self.assertNotIn("photo-library", " ".join(a for a in argv if a != "photo-library.service"))

    def test_head_answers_the_same_without_a_body(self):
        resp, body = self.ask(method="HEAD")
        self.assertEqual((resp.status, body), (200, None))

    def test_400_without_the_header_comes_first(self):
        self.refused(400, "bad-request", drop=("X-Nadi-Action",))
        self.refused(400, "bad-request", X_Nadi_Action="0")
        self.refused(400, "bad-request", X_Nadi_Action="true")
        self.app.watch = watch_with({"allow": ["you@example.com"], "serve": True})         # off, and still 400
        self.refused(400, "bad-request", drop=("X-Nadi-Action",))
        self.assertEqual(self.journal.argvs, [])

    def test_503_without_the_setting(self):
        self.app.watch = watch_with({"allow": ["you@example.com"], "serve": True})
        _resp, body = self.refused(503, "not-enabled")
        self.assertEqual(body["say"], logs.REFUSE["not-enabled"])
        self.app.watch = watch_with(None)                                                  # no [actions] at all
        self.refused(503, "not-enabled", query="kind=nonsense")                             # before the query
        del self.app.watch
        self.refused(503, "not-enabled")
        self.assertEqual(self.journal.argvs, [])

    def test_403_for_anyone_not_in_allow(self):
        self.refused(403, "not-allowed", Tailscale_User_Login="guest@example.com")          # a person not on the list
        self.refused(403, "not-allowed", Tailscale_User_Login="tagged-devices")              # a device with a tag
        self.refused(403, "not-allowed", drop=("Tailscale-User-Login",))                     # nobody said who
        # 403 comes before the rest of 400 and before 404: someone who may not read learns nothing.
        self.refused(403, "not-allowed", Tailscale_User_Login="guest@example.com", query="kind=nonsense")
        self.refused(403, "not-allowed", Tailscale_User_Login="guest@example.com", query="kind=service&key=nobody")
        self.assertEqual(self.journal.argvs, [])

    def test_403_when_serve_is_not_switched_on(self):
        self.app.watch = watch_with(dict(LOGS_ON, serve=False))
        self.refused(403, "not-allowed")
        self.app.watch = watch_with({"logs": {"lines": 80}})                                  # logs, but nobody allowed
        self.refused(403, "not-allowed")
        self.assertEqual(self.journal.argvs, [])

    def test_403_a_login_header_from_another_program_on_this_machine(self):
        trust_serve(self, owner=1000)                                                           # not root: not Serve
        self.refused(403, "not-allowed")
        trust_serve(self, sender=None)                                                          # Serve named no other device
        self.refused(403, "not-allowed")

    def test_403_a_tagged_device_on_the_tailnet(self):
        def from_the_tailnet(peer_ip, headers, actions_settings, conn=None):
            return real(json_peer, headers, actions_settings, None)
        real, json_peer = who.identify, "100.64.0.99"
        self.addCleanup(setattr, who, "identify", real)
        self.addCleanup(setattr, slow, "run", slow.run)
        who.identify = from_the_tailnet
        slow.run = lambda argv, timeout: (0, json.dumps({"Node": {"ComputedName": "builder", "Tags": ["tag:ci"]},
                                                          "UserProfile": {"LoginName": "tagged-devices"}}), "")
        self.refused(403, "not-allowed")
        who.forget()
        slow.run = lambda argv, timeout: (0, json.dumps({"Node": {"ComputedName": "phone"},
                                                          "UserProfile": {"LoginName": "you@example.com",
                                                                          "DisplayName": "Asha Rao"}}), "")
        self.assertEqual(self.ask(drop=("Tailscale-User-Login",))[0].status, 200)

    def test_400_a_bad_query(self):
        for query in (None, "kind=nonsense&key=photo-library", "key=photo-library", "kind=service",
                      "kind=upgrade&key=photo-library", "kind=service&key=photo-library&after=nonsense",
                      "kind=service&key=photo-library&after=" + cursor(1) + "%0A--output=export",
                      "kind=service&key=photo-library&until=soon",
                      "kind=service&key=photo-library&until=1797200000&after=" + cursor(1)):
            self.refused(400, "bad-request", query=query)
        self.assertEqual(self.journal.argvs, [])

    def test_404_no_such_log(self):
        for query in ("kind=service&key=nobody", "kind=service&key=notes-sync", "kind=job&key=photo-library",
                      "kind=service&key=photo-db"):
            self.refused(404, "no-such-log", query=query)
        self.app.watch = watch_with({k: v for k, v in LOGS_ON.items() if k != "machine"})
        self.refused(404, "no-such-log", query="kind=upgrade")
        self.assertEqual(self.journal.argvs, [])

    def test_429_one_a_second(self):
        self.assertEqual(self.ask()[0].status, 200)
        self.clock[0] -= 1.5                                    # the next ask adds 2: half a second later
        resp, body = self.refused(429, "too-many")
        self.assertEqual(resp.getheader("Retry-After"), "1")
        self.assertEqual(len(self.journal.argvs), 1)
        # 404 and 400 come before it, and are not counted
        self.clock[0] -= 2
        self.refused(404, "no-such-log", query="kind=service&key=nobody")

    def test_the_limit_follows_the_login_tailscale_vouched_for(self):
        """Two people who share a display name are two people; one person under two names is one."""
        self.app.watch = watch_with(dict(LOGS_ON, allow=["you@example.com", "asha.other@example.com"]))
        self.assertEqual(self.ask()[0].status, 200)
        self.clock[0] -= 1.5                                    # half a second later
        resp, _body = self.ask(Tailscale_User_Login="asha.other@example.com")     # also "Asha Rao"
        self.assertEqual(resp.status, 200)
        self.clock[0] -= 1.9                                    # a tenth of a second later
        self.refused(429, "too-many", Tailscale_User_Name="Someone Else")          # the first login again
        self.assertEqual(len(self.journal.argvs), 2)

    def test_429_two_already_running(self):
        go, inside = threading.Event(), threading.Semaphore(0)

        def slow_journal(argv, timeout):
            inside.release()
            go.wait(5)
            return 0, journal(entry(1)), "", False

        logs.run_journal = slow_journal
        self.addCleanup(go.set)

        def background(login):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("GET", "/api/logs?kind=job&key=backup", headers={
                "Host": "homelab:10800", "X-Nadi-Action": "1", "Tailscale-User-Login": login})
            statuses.append(conn.getresponse().status)
            conn.close()

        self.app.watch = watch_with(dict(LOGS_ON, allow=["you@example.com", "sam@example.com", "kiran@example.com"]))
        statuses = []
        threads = [threading.Thread(target=background, args=(login,)) for login in ("you@example.com", "sam@example.com")]
        for t in threads:
            t.start()
        self.assertTrue(inside.acquire(timeout=5) and inside.acquire(timeout=5))
        resp, body = self.refused(429, "too-many", Tailscale_User_Login="kiran@example.com")
        self.assertEqual(resp.getheader("Retry-After"), "1")
        go.set()
        for t in threads:
            t.join(10)
        self.assertEqual(statuses, [200, 200])

    def test_502_when_journalctl_cannot_run(self):
        logs.run_journal = lambda argv, timeout: None
        self.refused(502, "failed")

    def test_a_bug_is_a_502_and_never_a_log_line_in_nadis_log(self):
        def broken(argv, timeout):
            raise RuntimeError("token=SECRET-IN-A-LOG")
        logs.run_journal = broken
        seen = []
        self.addCleanup(setattr, server, "log_once", server.log_once)
        server.log_once = lambda key, text: seen.append(text)
        self.refused(502, "failed")
        self.assertNotIn("SECRET", " ".join(seen))

    def test_slow_and_no_access_are_answers_not_errors(self):
        self.journal.answers = [(None, journal(entry(1)), "", True)]
        resp, body = self.ask()
        self.assertEqual((resp.status, body["state"], len(body["lines"])), (200, "slow", 1))
        self.journal.answers = [(0, b"", "Hint: You are currently not seeing messages from other users and the system.",
                                 False)]
        resp, body = self.ask("kind=service&key=docker")
        self.assertEqual((resp.status, body["state"], body["lines"]), (200, "no-access", []))

    def test_me_says_whether_logs_may_be_read(self):
        resp, raw = self.get("/api/me", headers={"Tailscale-User-Login": "you@example.com",
                                                 "Tailscale-User-Name": "Asha Rao"})
        self.assertEqual(json.loads(raw), {"can_act": True, "may_read_logs": True, "name": "Asha", "device": None,
                                           "why": None})
        resp, raw = self.get("/api/me", headers={"Tailscale-User-Login": "guest@example.com"})
        self.assertEqual(json.loads(raw)["may_read_logs"], False)
        self.app.watch = watch_with({"allow": ["you@example.com"], "serve": True})
        resp, raw = self.get("/api/me", headers={"Tailscale-User-Login": "you@example.com"})
        self.assertEqual((json.loads(raw)["can_act"], json.loads(raw)["may_read_logs"]), (True, False))

    def test_logs_are_not_a_post(self):
        resp, _raw = self.get("/api/logs?kind=upgrade", method="POST",
                              headers={"X-Nadi-Action": "1", "Content-Type": "application/json",
                                       "Content-Length": "2"}, host="homelab:10800", body=b"{}")
        self.assertEqual(resp.status, 405)


if __name__ == "__main__":
    unittest.main()
