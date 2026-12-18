"""The root helper for Docker (root/nadi-containers.py), run against a stand-in Docker socket.

The stand-in answers Docker's API over a unix socket with the made-up containers in
fixtures/docker: the list (`GET /containers/json?all=1`), each container's own page
(`GET /containers/<id>/json`) and a restart (`POST /containers/<id>/restart`). What the helper
writes is then read by Nadi's own reader (containers.parse), so both ends of the file are tested
against each other.
"""

import importlib.util
import json
import os
import shutil
import signal
import socketserver
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler

from helpers import REPO, HERE
from nadi import containers

_spec = importlib.util.spec_from_file_location("nadi_containers_helper", os.path.join(REPO, "root", "nadi-containers.py"))
helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(helper)

FIXTURES = os.path.join(HERE, "fixtures", "docker")
with open(os.path.join(FIXTURES, "list.json")) as _fh:
    LIST = json.load(_fh)
with open(os.path.join(FIXTURES, "inspect.json")) as _fh:
    INSPECT = json.load(_fh)
PHOTO_DB = LIST[0]["Id"]
NOTES = LIST[1]["Id"]
HOME = LIST[2]["Id"]


class FakeDocker(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def __init__(self, path):
        self.asked = []
        self.mode = "ok"            # ok, slow, error, nonsense
        self.restart_status = 204
        super().__init__(path, Handler)

    def handle_error(self, request, client_address):
        pass                        # a helper that gave up on an answer closes the connection: expected


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def address_string(self):
        return "unix"

    def reply(self, status, body=None):
        data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        srv = self.server
        srv.asked.append(("GET", self.path))
        if srv.mode == "slow":
            time.sleep(1.0)
        if srv.mode == "error":
            return self.reply(500, {"message": "boom"})
        if srv.mode == "nonsense":
            return self.reply(200, b"<html>")
        if self.path == "/containers/json?all=1":
            return self.reply(200, LIST)
        parts = self.path.split("/")
        if len(parts) == 4 and parts[1] == "containers" and parts[3] == "json" and parts[2] in INSPECT:
            return self.reply(200, INSPECT[parts[2]])
        return self.reply(404, {"message": "No such container"})

    def do_POST(self):
        srv = self.server
        srv.asked.append(("POST", self.path))
        if srv.restart_status != 204:
            return self.reply(srv.restart_status, {"message": "Cannot restart container: it is \u202ebroken\n"})
        return self.reply(204)


class HelperCase(unittest.TestCase):
    def setUp(self):
        # A unix socket's path must be short (about 100 bytes), so not under a deep folder.
        self.tmp = tempfile.mkdtemp(prefix="nd-", dir="/tmp" if os.path.isdir("/tmp") else None)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sock = os.path.join(self.tmp, "d.sock")
        self.out = os.path.join(self.tmp, "containers.json")
        self.docker = FakeDocker(self.sock)
        threading.Thread(target=self.docker.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.docker.server_close)
        self.addCleanup(self.docker.shutdown)
        self.said = []
        helper.say, self._say = self.said.append, helper.say
        self.addCleanup(setattr, helper, "say", self._say)


class ParseTests(HelperCase):
    def test_dockers_json_becomes_the_file(self):
        doc = helper.document(self.sock, now=1797478230.04)
        self.assertEqual((doc["version"], doc["ts"], doc["docker"]), (1, 1797478230.0, "ok"))
        by_name = {c["name"]: c for c in doc["containers"]}
        self.assertEqual(list(by_name), ["home-automation", "notes-search", "photo-db"])     # sorted, bad ones skipped
        self.assertEqual(by_name["photo-db"], {
            "id": PHOTO_DB, "name": "photo-db", "image": "postgres:16", "state": "running", "health": "healthy",
            "created": 1796000000.0, "started": 1797150120.5, "finished": None, "restarts": 0,
            "policy": "unless-stopped", "ports": []})
        notes = by_name["notes-search"]
        self.assertEqual((notes["state"], notes["restarts"], notes["policy"], notes["health"]),
                         ("restarting", 7, "always", None))
        self.assertEqual(notes["ports"], [7700])                 # TCP only, IPv4 and IPv6 once
        self.assertEqual(notes["started"], 1797478200.0)        # 09:00 at +05:30 is 03:30 UTC
        self.assertEqual(notes["finished"], 1797478205.2)
        home = by_name["home-automation"]
        self.assertEqual((home["policy"], home["ports"], home["finished"]), ("no", [1883, 8123], 1797472801.0))

    def test_what_nadi_reads_back(self):
        data = helper.encode(helper.document(self.sock, now=1797478230.0))
        parsed = containers.parse(data)
        self.assertEqual([c["name"] for c in parsed["containers"]], ["home-automation", "notes-search", "photo-db"])
        self.assertEqual(parsed["containers"][2]["id"], PHOTO_DB)

    def test_times(self):
        self.assertIsNone(helper.unix_time("0001-01-01T00:00:00Z"))
        self.assertIsNone(helper.unix_time("yesterday"))
        self.assertIsNone(helper.unix_time(None))
        self.assertEqual(helper.unix_time("1970-01-02T00:00:00Z"), None)
        self.assertEqual(helper.unix_time("2026-12-17T03:30:00Z"), 1797478200.0)
        self.assertEqual(helper.unix_time("2026-12-17T04:30:00+01:00"), 1797478200.0)
        self.assertEqual(helper.unix_time("2026-12-17T03:30:00.123456789Z"), 1797478200.1)

    def test_names(self):
        self.assertEqual(helper.name_of({"Names": ["/a/link", "/real"]}), "real")
        self.assertIsNone(helper.name_of({"Names": ["no-slash"]}))
        self.assertIsNone(helper.name_of({}))

    def test_docker_down(self):
        self.docker.server_close()
        os.remove(self.sock)
        doc = helper.document(self.sock, now=1797478230.0)
        self.assertEqual((doc["docker"], doc["containers"]), ("down", []))
        for mode in ("error", "nonsense"):
            self.docker = FakeDocker(self.sock)
            self.docker.mode = mode
            threading.Thread(target=self.docker.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
            self.addCleanup(self.docker.server_close)
            self.addCleanup(self.docker.shutdown)
            self.assertEqual(helper.document(self.sock)["docker"], "down", mode)
            self.docker.shutdown()
            self.docker.server_close()
            os.remove(self.sock)

    def test_a_slow_docker_is_down(self):
        self.docker.mode = "slow"
        helper.ASK_S, was = 0.2, helper.ASK_S
        try:
            self.assertEqual(helper.document(self.sock)["docker"], "down")
        finally:
            helper.ASK_S = was

    def test_the_file_stays_under_256_kb(self):
        many = [dict(helper.container(LIST[0], INSPECT[PHOTO_DB]), name="c%04d" % n, image="i" * 200)
                for n in range(2000)]
        data = helper.encode({"version": 1, "ts": 1.0, "docker": "ok", "containers": many})
        self.assertLessEqual(len(data), helper.MAX_BYTES)
        self.assertGreater(len(json.loads(data)["containers"]), 100)


class WriteTests(HelperCase):
    def test_written_atomically_and_0640(self):
        self.assertTrue(helper.write_once(self.sock, self.out))
        self.assertEqual(os.stat(self.out).st_mode & 0o777, 0o640)
        self.assertEqual(containers.parse(open(self.out, "rb").read())["docker"], "ok")
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith(".containers-")], [])

    def test_watch_writes_now_and_again(self):
        stop = threading.Event()
        t = threading.Thread(target=helper.watch, args=(self.sock, self.out), kwargs={"every": 0.1, "stop": stop},
                             daemon=True)
        t.start()
        deadline = time.monotonic() + 5
        lists = 0
        while time.monotonic() < deadline and lists < 2:
            lists = sum(1 for a in list(self.docker.asked) if a == ("GET", "/containers/json?all=1"))
            time.sleep(0.02)
        stop.set()
        t.join(2)
        self.assertGreaterEqual(lists, 2)
        self.assertFalse(t.is_alive())
        self.assertTrue(os.path.exists(self.out))

    @unittest.skipUnless(hasattr(signal, "SIGUSR1"), "needs SIGUSR1")
    def test_sigusr1_writes_at_once(self):
        """The restart unit sends SIGUSR1: the file is written again without waiting 30 seconds."""
        for sig in (signal.SIGUSR1, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        stop = threading.Event()

        def lists():
            return sum(1 for a in list(self.docker.asked) if a == ("GET", "/containers/json?all=1"))

        def poke():
            deadline = time.monotonic() + 5
            while lists() < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            os.kill(os.getpid(), signal.SIGUSR1)
            while lists() < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            stop.set()
            os.kill(os.getpid(), signal.SIGUSR1)
        threading.Thread(target=poke, daemon=True).start()
        started = time.monotonic()
        helper.watch(self.sock, self.out, every=60, stop=stop)          # in the main thread, as systemd runs it
        self.assertLess(time.monotonic() - started, 10)
        self.assertGreaterEqual(lists(), 2)

    def test_a_refresh_that_takes_too_long_keeps_the_old_file(self):
        """One deadline for the whole refresh: past it, nothing is written, so the file's own
        time says how old it is."""
        with open(self.out, "wb") as fh:
            fh.write(b"the old file")
        self.docker.mode = "slow"                                   # each answer takes a second
        self.addCleanup(setattr, helper, "REFRESH_S", helper.REFRESH_S)
        helper.REFRESH_S = 1.5
        started = time.monotonic()
        self.assertFalse(helper.write_once(self.sock, self.out))
        self.assertLess(time.monotonic() - started, 3.5)            # not the list and three pages, 4 s
        with open(self.out, "rb") as fh:
            self.assertEqual(fh.read(), b"the old file")
        self.assertTrue(any("longer than" in s for s in self.said), self.said)
        self.assertEqual([n for n in os.listdir(self.tmp) if n.startswith(".containers-")], [])

    def test_a_slow_answer_inside_the_deadline_is_written(self):
        self.docker.mode = "slow"
        self.assertTrue(helper.write_once(self.sock, self.out, limit=10))
        with open(self.out, "rb") as fh:
            self.assertEqual(containers.parse(fh.read())["docker"], "ok")

    @unittest.skipUnless(hasattr(signal, "SIGUSR1"), "needs SIGUSR1")
    def test_the_signal_handlers_take_no_lock(self):
        """A handler runs between two steps of the main thread, which may hold a lock right then:
        a handler that takes one (an Event's set) can wait for ever. They only set a flag."""
        import sys
        for sig in (signal.SIGUSR1, signal.SIGTERM):
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        stop = threading.Event()
        handlers = {}

        def grab():
            deadline = time.monotonic() + 5
            while not os.path.exists(self.out) and time.monotonic() < deadline:
                time.sleep(0.02)
            handlers.update(usr1=signal.getsignal(signal.SIGUSR1), term=signal.getsignal(signal.SIGTERM))
            stop.set()
            os.kill(os.getpid(), signal.SIGUSR1)
        threading.Thread(target=grab, daemon=True).start()
        helper.watch(self.sock, self.out, every=60, stop=stop)
        self.assertEqual(set(handlers), {"usr1", "term"})
        for name, handler in handlers.items():
            self.assertTrue(callable(handler), name)
            seen = []

            def profile(frame, event, arg):
                if event == "call":
                    seen.append(frame.f_code.co_name)
                elif event == "c_call":
                    seen.append(getattr(arg, "__name__", "?"))
            sys.setprofile(profile)
            try:
                handler(signal.SIGUSR1, None)
            finally:
                sys.setprofile(None)
            for word in ("set", "acquire", "__enter__", "notify", "notify_all", "wait"):
                self.assertNotIn(word, seen, (name, seen))

    def test_a_folder_it_cannot_write_is_said_not_raised(self):
        self.assertFalse(helper.write_once(self.sock, os.path.join(self.tmp, "nope", "containers.json")))
        self.assertTrue(any("could not write" in s for s in self.said))


class RestartTests(HelperCase):
    def test_restarts_by_id_after_checking_the_list(self):
        self.assertEqual(helper.restart(self.sock, PHOTO_DB), 0)
        self.assertEqual(self.docker.asked, [("GET", "/containers/json?all=1"),
                                             ("POST", "/containers/%s/restart?t=10" % PHOTO_DB)])
        self.assertIn("photo-db was restarted", self.said)

    def test_refusals(self):
        for cid in ("photo-db", "bad name; rm -rf", "-x", "", "../x", PHOTO_DB + "\n", PHOTO_DB[:12],
                    PHOTO_DB.upper(), PHOTO_DB + "0", "a/b", "f" * 64, None):
            self.assertEqual(helper.restart(self.sock, cid), 1, cid)
        self.assertNotIn("POST", [a[0] for a in self.docker.asked])

    def test_a_name_is_never_enough(self):
        """Nadi sends the id it read: a name (even a container's real one) is refused before Docker
        is asked, so a container made since under that name is never the one restarted."""
        for name in ("photo-db", "ha", "notes-search"):
            self.assertEqual(helper.restart(self.sock, name), 1)
        self.assertEqual(self.docker.asked, [])

    def test_an_id_that_has_gone_is_refused(self):
        gone = "0123456789abcdef" * 4
        self.assertEqual(helper.restart(self.sock, gone), 1)
        self.assertEqual(self.docker.asked, [("GET", "/containers/json?all=1")])
        self.assertTrue(any("no container with the id 0123456789ab" in s for s in self.said), self.said)

    def test_docker_says_no(self):
        self.docker.restart_status = 500
        self.assertEqual(helper.restart(self.sock, PHOTO_DB), 1)
        self.assertTrue(any("Cannot restart container: it is broken" in s for s in self.said), self.said)

    def test_docker_down(self):
        self.docker.mode = "error"
        self.assertEqual(helper.restart(self.sock, PHOTO_DB), 1)

    def test_the_command_line(self):
        self.assertEqual(helper.main(["--socket", self.sock, "restart", PHOTO_DB]), 0)
        self.assertEqual(helper.main(["--socket", self.sock, "restart", "photo-db"]), 1)
        self.assertEqual(helper.main(["--socket", self.sock, "restart"]), 2)
        self.assertEqual(helper.main(["--socket", self.sock, "rm", PHOTO_DB]), 2)


class UnitFileTests(unittest.TestCase):
    """The two root units say what API.md and the plan ask of them."""

    def read(self, name):
        with open(os.path.join(REPO, "root", name)) as fh:
            return fh.read()

    def test_the_helper_is_hardened(self):
        text = self.read("nadi-containers.service")
        for line in ("ProtectSystem=strict", "ReadWritePaths=/run/nadi", "PrivateTmp=yes", "NoNewPrivileges=yes",
                     "Group=@NADI_GROUP@", "RuntimeDirectoryMode=0750", "PrivateNetwork=yes",
                     "RestrictAddressFamilies=AF_UNIX", "CapabilityBoundingSet=\n",
                     "ExecStart=/usr/bin/python3 -I /usr/local/lib/nadi/nadi-containers.py watch"):
            self.assertIn(line, text)

    def test_the_restart_unit_uses_the_raw_instance(self):
        text = self.read("nadi-docker-restart@.service")
        self.assertIn("ExecStart=/usr/bin/python3 -I /usr/local/lib/nadi/nadi-containers.py restart %i\n", text)
        self.assertIn("ExecStopPost=-/usr/bin/systemctl kill --signal=SIGUSR1 nadi-containers.service", text)
        self.assertIn("Type=oneshot", text)
        self.assertNotIn("%I", text.split("[Unit]", 1)[1])

    def test_the_name_rules_agree(self):
        for name in ("photo-db", "a", "A.b_c-9", "x" * 128, "-x", ".x", "x" * 129, "a b", "a/b", "a\n"):
            self.assertEqual(bool(helper.NAME_RE.fullmatch(name)), bool(containers.CONTAINER_NAME_RE.fullmatch(name)),
                             name)


if __name__ == "__main__":
    unittest.main()
