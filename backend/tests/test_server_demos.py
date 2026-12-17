"""`POST /api/act/demo`: the request that stops or starts one demo server.

It goes through the same checks as `POST /api/act/agent`, in the same code, so the rows
below are the rows of test_server.ActionTests asked of the other address. The stand-ins
come from test_server.py and test_demos.py, which are imported as modules so that their
own tests are not run a second time from here.
"""

import json
import signal
import socket
import threading
import time

import test_demos as fixtures
import test_server as base
from helpers import trust_serve
from nadi import actions, demos, server, who

PROJECTS = fixtures.PROJECTS
GAME = fixtures.pid_of(PROJECTS + "/midnight-game")
GARDEN = fixtures.uid_of("garden-notes.service")
ITEM = {"id": "u-3f9a1c2b7d", "kind": "unit", "name": "Garden notes", "project": "garden-notes", "ports": [8420],
        "state": "stopped", "since": 1797222662.1, "mem": None, "can_start": True}
HEADERS = {"Content-Type": "application/json", "X-Nadi-Action": "1", "Origin": "https://homelab:10800",
           "Tailscale-User-Login": "you@example.com", "Tailscale-User-Name": "Asha Rao"}


class FakeDemos:
    """Stands in for demos.Demos: remembers what it was asked and gives a fixed answer."""

    def __init__(self):
        self.asked = []
        self.answer = (200, {"ok": True, "demo": dict(ITEM), "say": "Garden notes is stopped."})

    def act(self, demo, do, asker):
        self.asked.append((demo, do, asker))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class DemoRouteTests(base.ServerCase):
    """Every row of the table in API.md "Demos", and the checks the two requests share."""

    ALLOW = {"allow": ["you@example.com"], "serve": True}
    SAYS = {400: "bad-request", 403: "not-allowed"}

    def setUp(self):
        super().setUp()
        self.app.watch = {"actions": actions.check_settings(self.ALLOW)}
        self.app.demos = FakeDemos()
        who.forget()
        self.addCleanup(who.forget)
        trust_serve(self)

    def post(self, body=b'{"demo":"u-3f9a1c2b7d","do":"stop"}', path="/api/act/demo", host="homelab:10800",
             drop=(), **headers):
        """A request as Nadi's own page sends it through Tailscale Serve, with changes."""
        hdrs = dict(HEADERS, Origin="https://" + host)
        hdrs.update({name.replace("_", "-"): value for name, value in headers.items()})
        for name in drop:
            del hdrs[name]
        return self.get(path, method="POST", headers=hdrs, host=host, body=body)

    def refused(self, status, **kwargs):
        resp, raw = self.post(**kwargs)
        self.assertEqual(resp.status, status, kwargs)
        self.assert_json_answer(resp)
        data = json.loads(raw)
        self.assertEqual((data["ok"], data["error"]), (False, self.SAYS[status]), kwargs)
        self.assertTrue(data["say"].endswith("."))
        self.assertNotIn("\u2014", data["say"])
        self.assertEqual(set(data), {"ok", "error", "say"})
        self.assertEqual(self.app.demos.asked, [], kwargs)           # nothing was asked to stop or start
        self.assertEqual(self.app.agent.asked, [], kwargs)
        return data

    def assert_json_answer(self, resp):
        self.assertEqual(resp.getheader("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertEqual(resp.getheader("Connection"), "close")
        self.assert_security_headers(resp)

    def raw_post(self, length_lines, body=b"", path=b"/api/act/demo"):
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
            s.sendall(b"POST " + path + b" HTTP/1.1\r\nHost: homelab:10800\r\nOrigin: https://homelab:10800\r\n"
                      b"Content-Type: application/json\r\nX-Nadi-Action: 1\r\n"
                      b"Tailscale-User-Login: you@example.com\r\n" + length_lines + b"\r\n" + body)
            data = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    return data
                data += chunk

    def test_200_the_id_the_word_and_who_asked_are_handed_on(self):
        resp, raw = self.post()
        self.assertEqual(resp.status, 200)
        self.assert_json_answer(resp)
        self.assertEqual(json.loads(raw), {"ok": True, "demo": ITEM, "say": "Garden notes is stopped."})
        self.assertEqual(self.app.demos.asked, [
            ("u-3f9a1c2b7d", "stop", {"can_act": True, "name": "Asha", "device": None, "why": None})])
        resp, _ = self.post(body=b'{"demo": "p-0a1b2c3d4e", "do": "start"}')
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.app.demos.asked[1][:2], ("p-0a1b2c3d4e", "start"))
        self.assertEqual(self.app.agent.asked, [])                   # the other action never heard of it

    def test_what_the_stopper_answers_is_passed_on(self):
        answers = [
            (200, {"ok": True, "demo": None, "say": "It is not running any more."}),
            (404, {"ok": False, "error": "no-such-demo", "say": "That is not in the list any more."}),
            (409, {"ok": False, "error": "cannot-start", "say": "Nadi can only start a service again."}),
            (429, {"ok": False, "error": "busy", "say": "Try again in a moment."}),
            (502, {"ok": False, "error": "failed", "say": "It did not stop."}),
            (503, {"ok": False, "error": "not-enabled", "say": "This Nadi lists no demos."}),
        ]
        for status, body in answers:
            self.app.demos.answer = (status, body)
            resp, raw = self.post()
            self.assertEqual((resp.status, json.loads(raw)), (status, body))
            self.assert_json_answer(resp)

    def test_the_same_addresses_as_the_other_action(self):
        for host in ("homelab:10800", "homelab.example.ts.net", "100.64.0.10:10800", "127.0.0.1:%d" % self.port):
            for scheme in ("http://", "https://"):
                self.assertEqual(self.post(host=host, Origin=scheme + host)[0].status, 200, (scheme, host))
        self.assertEqual(self.post(Sec_Fetch_Site="same-origin")[0].status, 200)
        self.assertEqual(self.post(Content_Type="application/json; charset=utf-8")[0].status, 200)

    def test_400_a_body_that_is_not_what_it_should_be(self):
        bodies = [b"", b"not json", b"{", b"[]", b'"u-3f9a1c2b7d"', b"null", b"7", b"{}", b"\xff\xfe{}", b"[" * 1000,
                  b'{"demo": "u-3f9a1c2b7d"}', b'{"do": "stop"}', b'{"id": "u-3f9a1c2b7d", "do": "stop"}',
                  b'{"demo": null, "do": "stop"}', b'{"demo": 7, "do": "stop"}', b'{"demo": "", "do": "stop"}',
                  b'{"demo": ["u-3f9a1c2b7d"], "do": "stop"}', b'{"demo": {"id": "u-3f9a1c2b7d"}, "do": "stop"}',
                  b'{"demo": "' + b"x" * 41 + b'", "do": "stop"}', b'{"demo": "u-3f9a1c2b7d", "do": "stop"} trailing']
        for do in (b'"restart"', b'"kill"', b'"STOP"', b'"Stop"', b'"stop "', b'" stop"', b'"stop\\n"', b'"stopstart"',
                   b'""', b"null", b"true", b"1", b'["stop"]', b'{"stop": true}', b'"stop\\u0000"', b'"reload"',
                   b'"disable"'):
            bodies.append(b'{"demo": "u-3f9a1c2b7d", "do": ' + do + b"}")
        for body in bodies:
            self.refused(400, body=body)
        resp, _ = self.post(body=b'{"demo": "' + b"x" * 40 + b'", "do": "stop"}')      # 40 characters is still fine
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.app.demos.asked[0][0], "x" * 40)

    def test_only_the_two_fields_are_used(self):
        body = {"demo": "u-3f9a1c2b7d", "do": "start", "unit": "sshd.service", "pid": 1, "signal": 9,
                "issue": "temp.cpu", "command": "reboot"}
        resp, _ = self.post(body=json.dumps(body).encode())
        self.assertEqual(resp.status, 200)
        (demo, do, _asker), = self.app.demos.asked
        self.assertEqual((demo, do), ("u-3f9a1c2b7d", "start"))
        self.assertEqual(self.app.agent.asked, [])

    def test_the_body_of_one_action_is_no_good_for_the_other(self):
        self.refused(400, body=b'{"issue": "service.photo-library"}')
        self.refused(400, path="/api/act/agent", body=b'{"demo": "u-3f9a1c2b7d", "do": "stop"}')

    def test_400_a_missing_or_wrong_header(self):
        self.refused(400, drop=("X-Nadi-Action",))
        for value in ("0", "true", "", "11", "1, 1"):
            self.refused(400, X_Nadi_Action=value)
        self.refused(400, drop=("Content-Type",))
        for ctype in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", "text/json", ""):
            self.refused(400, Content_Type=ctype)

    def test_400_a_body_that_is_too_long_is_never_read(self):
        self.refused(400, body=b'{"demo": "u-3f9a1c2b7d", "do": "stop", "padding": "' + b"x" * 2000 + b'"}')
        for length in (b"Content-Length: 99999999\r\n", b"Content-Length: -1\r\n", b"Transfer-Encoding: chunked\r\n",
                       b"", b"Content-Length: 5\r\nContent-Length: 6\r\n",
                       b"Content-Length: 5\r\nTransfer-Encoding: chunked\r\n"):
            started = time.monotonic()
            data = self.raw_post(length)
            self.assertTrue(data.startswith(b"HTTP/1.1 400 "), (length, data[:60]))
            self.assertEqual(data.count(b"HTTP/1.1 "), 1, length)
            self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(self.app.demos.asked, [])

    def test_403_a_wrong_or_missing_origin(self):
        self.refused(403, drop=("Origin",))
        for origin in ("https://evil.example", "https://evil.example:10800", "null", "", "https://homelab:10801",
                       "https://homelab:10800.evil.example", "https://evil.example@homelab:10800",
                       "https://homelab:10800/", "https://127.0.0.1:10800"):
            data = self.refused(403, Origin=origin)
            self.assertEqual(data["say"], "That did not come from Nadi's own page.")
        for site in ("cross-site", "same-site", "none", ""):
            self.refused(403, Sec_Fetch_Site=site)

    def test_403_the_caller_may_not_act(self):
        data = self.refused(403, Tailscale_User_Login="guest@example.com")
        self.assertEqual(data["say"], "This device may not stop or start a demo.")
        self.refused(403, drop=("Tailscale-User-Login",))             # this machine itself, without Serve
        self.refused(403, Tailscale_User_Login="tagged-devices")
        # Nobody is allowed, and only an agent keeps actions on: the list may show, the button does nothing.
        self.app.watch = {"actions": actions.check_settings({"allow": [], "agent": base.ActionTests.ALLOW["agent"],
                                                             "demos": {"roots": [PROJECTS]}})}
        self.refused(403)

    def test_a_refusal_arrives_even_though_the_body_was_not_wanted(self):
        for _ in range(10):
            body = b'{"demo": "u-3f9a1c2b7d", "do": "stop", "pad": "' + b"x" * 900 + b'"}'
            self.refused(403, body=body, Tailscale_User_Login="guest@example.com")

    def test_the_checks_run_in_the_same_order_as_for_the_other_action(self):
        # Each request is wrong in two ways; the answer shows which was looked at first.
        resp, raw = self.post(host="evil.example", path="/api/act/demos")       # Host before the path
        self.assertEqual((resp.status, raw), (403, b"Forbidden\n"))
        resp, raw = self.post(path="/api/act/demos", drop=("X-Nadi-Action",))   # the path before the headers
        self.assertEqual(resp.status, 405)
        self.assertEqual(self.raw_post(b"", b"")[:12], b"HTTP/1.1 400")         # the length before the rest
        self.refused(400, Content_Type="text/plain", Origin="https://evil.example")      # the type before Origin
        self.refused(400, drop=("X-Nadi-Action",), Origin="https://evil.example")       # the header before Origin
        self.refused(403, Origin="https://evil.example", body=b"not json")              # Origin before the body
        data = self.refused(403, Origin="https://evil.example", Tailscale_User_Login="guest@example.com")
        self.assertEqual(data["say"], "That did not come from Nadi's own page.")        # Origin before who
        self.refused(403, Tailscale_User_Login="guest@example.com", body=b"not json")   # who before the body
        self.refused(403, Tailscale_User_Login="guest@example.com", body=b'{"demo": "x", "do": "restart"}')

    def test_403_a_host_nadi_does_not_answer_to(self):
        for host in ("evil.example", "evil.example:10800", "192.168.1.20:10800", ""):
            resp, raw = self.post(host=host)
            self.assertEqual((resp.status, raw), (403, b"Forbidden\n"), host)
            self.assert_security_headers(resp)
        self.assertEqual(self.app.demos.asked, [])

    def test_405_when_actions_are_off_however_right_the_request_looks(self):
        # [actions.demos] alone switches no request on: the list shows, and POST is the 405 of 1.0.
        for table in (None, {}, {"allow": []}, {"demos": {"roots": [PROJECTS]}},
                      {"allow": [], "demos": {"roots": [PROJECTS]}}):
            self.app.watch = {"actions": actions.check_settings(table)}
            resp, raw = self.post()
            self.assertEqual((resp.status, raw), (405, b"Method Not Allowed\n"), table)
            self.assertEqual(resp.getheader("Allow"), "GET, HEAD")
            self.assertEqual(resp.getheader("Content-Type"), "text/plain; charset=utf-8")
            self.assertEqual(self.post(host="evil.example")[0].status, 405)
        del self.app.watch                                          # an app that knows nothing of actions
        self.assertEqual(self.post()[0].status, 405)
        self.assertEqual(self.app.demos.asked, [])

    def test_405_everything_near_the_address_stays_closed(self):
        for path in ("/api/act/demo/", "/api/act/demo?x=1", "/api/act/demo#x", "/api/act/demos", "/api/act/Demo",
                     "/api//act/demo", "/api/act/demo/stop", "/api/act/demo/../demo", "/api/act/agent/../demo",
                     "/api/demos", "/api/act/demo%20", "/api/act/%64emo"):
            resp, raw = self.post(path=path)
            self.assertEqual((resp.status, raw), (405, b"Method Not Allowed\n"), path)
            self.assertEqual(resp.getheader("Allow"), "GET, HEAD")
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"):
            resp, _ = self.get("/api/act/demo", method=method, headers=HEADERS, host="homelab:10800",
                               body=b'{"demo":"u-3f9a1c2b7d","do":"stop"}')
            self.assertEqual(resp.status, 405, method)
            self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))
        for method in ("GET", "HEAD"):
            self.assertEqual(self.get("/api/act/demo", method=method)[0].status, 404)
        self.assertEqual(self.app.demos.asked, [])

    def test_503_when_demos_are_not_set_up(self):
        # Actions are on (someone may ask an agent), and this Nadi has no [actions.demos].
        table = actions.check_settings(self.ALLOW)
        self.assertIsNone(table["demos"])
        made = demos.Demos(table, None, None)                        # the real one, as App makes it
        self.assertFalse(made.enabled)
        made.refresh = made._act = self.fail                         # it never looks and never acts
        for stopper in (made, None):
            if stopper is None:
                del self.app.demos                                   # an app that knows nothing of demos
            else:
                self.app.demos = stopper
            resp, raw = self.post()
            self.assert_json_answer(resp)
            self.assertEqual((resp.status, json.loads(raw)), (503, {
                "ok": False, "error": "not-enabled",
                "say": "This Nadi lists no demos. They are switched on in the settings file."}))

    def test_a_bug_in_the_stopper_is_a_502_and_the_server_lives_on(self):
        self.app.demos.answer = RuntimeError("boom")
        resp, raw = self.post()
        self.assert_json_answer(resp)
        self.assertEqual((resp.status, json.loads(raw)), (502, {
            "ok": False, "error": "failed", "say": "That did not work. Nadi's log on the server says why."}))
        self.assertEqual(self.get("/api/health")[0].status, 200)

    def test_what_is_left_on_the_line_is_never_read_as_a_request(self):
        body = b'{"demo":"u-3f9a1c2b7d","do":"stop"}'
        data = self.raw_post(b"Content-Length: %d\r\n" % len(body),
                             body + b"GET /.env HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)
        self.assertTrue(data.startswith(b"HTTP/1.1 200 "))
        self.assertNotIn(base.SECRET.encode(), data)
        self.assertEqual(len(self.app.demos.asked), 1)

    def test_the_other_action_is_as_it_was(self):
        resp, raw = self.post(path="/api/act/agent", body=b'{"issue":"service.photo-library"}')
        self.assertEqual((resp.status, json.loads(raw)["ok"]), (200, True))
        self.assertEqual(self.app.agent.asked[0][0], "service.photo-library")
        data = self.refused_as_agent(Tailscale_User_Login="guest@example.com")
        self.assertEqual(data["say"], "This device may not ask an agent.")
        self.assertEqual(self.app.demos.asked, [])

    def refused_as_agent(self, **headers):
        resp, raw = self.post(path="/api/act/agent", body=b'{"issue":"temp.cpu"}', **headers)
        self.assertEqual(resp.status, 403)
        return json.loads(raw)


class DemoEndToEndTests(base.ServerCase, fixtures.ListCase):
    """The request, the real identity check, the real Demos over a made-up machine, and
    stand-ins for `systemctl` and for the signal."""

    def setUp(self):
        base.ServerCase.setUp(self)
        fixtures.Case.setUp(self)
        who.forget()
        self.addCleanup(who.forget)
        trust_serve(self)
        self.m.nadi()
        self.m.proc(300, PROJECTS + "/garden-notes", [8420], group=fixtures.service("garden-notes.service"))
        self.m.proc(401, PROJECTS + "/midnight-game", [5173])
        self.m.proc(77, "/home/you", [22000])                        # not in a root: never listed
        self.app.demos = self.make()
        self.app.demos.refresh()
        self.app.watch = {"actions": actions.check_settings({"allow": ["you@example.com"], "serve": True,
                                                             "demos": {"roots": [PROJECTS]}})}

    def post(self, demo, do="stop", login="you@example.com"):
        resp, raw = self.get("/api/act/demo", method="POST", host="homelab:10800",
                             body=json.dumps({"demo": demo, "do": do}).encode(),
                             headers=dict(HEADERS, **{"Tailscale-User-Login": login}))
        return resp.status, json.loads(raw)

    def acted(self):
        """Everything Nadi did to the machine: the signals, and the stops and starts it asked systemd for."""
        return self.signals, self.systemd.ran("stop") + self.systemd.ran("start")

    def test_from_the_button_to_a_stopped_process(self):
        status, body = self.post(GAME)
        self.assertEqual((status, body["ok"], body["demo"]), (200, True, None))
        self.assertEqual(self.acted(), ([(401, signal.SIGTERM)], []))
        self.assertFalse(self.m.running(401))
        self.assertTrue(self.m.running(300) and self.m.running(77) and self.m.running(fixtures.NADI))
        (level, kind, title, detail), = self.events()
        self.assertEqual((level, kind, detail), ("info", "action", "Asha asked Nadi to stop it."))
        self.assertIn("was stopped", title)
        self.assertEqual(self.told, [1])
        self.assertEqual(self.names(self.app.demos), [("garden-notes", "running")])

        status, body = self.post(GAME)                               # pressed again: it is gone, and that is fine
        self.assertEqual((status, body["demo"]), (200, None))
        self.assertEqual(len(self.signals), 1)

    def test_from_the_button_to_a_stopped_unit_and_back(self):
        status, body = self.post(GARDEN)
        self.assertEqual((status, body["demo"]["state"], body["demo"]["can_start"]), (200, "stopped", True))
        self.assertEqual(self.acted(), ([], [["systemctl", "--user", "stop", "--", "garden-notes.service"]]))
        status, body = self.post(GARDEN, "start")
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertEqual(self.acted()[1][-1], ["systemctl", "--user", "start", "--", "garden-notes.service"])
        self.assertEqual([(level, kind) for level, kind, _title, _detail in self.events()], [("info", "action")] * 2)
        self.assertEqual(self.post(GAME, "start")[:1], (409,))       # a process cannot be started again

    def test_nothing_from_the_request_reaches_systemd_or_a_signal(self):
        # Ids that are not in the list, each one a try at a unit, a process, a path or a command.
        for demo in ("garden-notes.service", "sshd.service", "nadi.service", "u-garden-notes.service", "401", "1",
                     "-1", "p-401", "p-0000000000", "u-0000000000", GAME.upper(), GAME + " ", GAME + "\n",
                     GAME + "\x00", GAME[:-1], " " + GARDEN, GARDEN + ";reboot", "$(reboot)", "`reboot`", "--now",
                     "-", "../../etc/passwd", PROJECTS + "/midnight-game", "midnight-game", "*", "u-*", "%"):
            for do in ("stop", "start"):
                status, body = self.post(demo, do)
                self.assertEqual((status, body["ok"], body["error"]), (404, False, "no-such-demo"), (demo, do))
        for do in ("kill", "restart", "stop; reboot", "start --now", "disable", "", "STOP"):
            for demo in (GAME, GARDEN):
                self.assertEqual(self.post(demo, do)[0], 400, do)
        self.assertEqual(self.acted(), ([], []))
        self.assertEqual(self.events(), [])
        for argv, _timeout in self.systemd.calls:                    # what was run at all: the reads, with fixed words
            self.assertIn(argv[2], ("show", "is-active"))
            self.assertEqual(argv[-1], "garden-notes.service")

    def test_a_device_that_may_not_act_changes_nothing(self):
        status, body = self.post(GAME, login="guest@example.com")
        self.assertEqual((status, body["error"]), (403, "not-allowed"))
        status, body = self.post(GARDEN, login="guest@example.com")
        self.assertEqual(status, 403)
        self.assertEqual(self.acted(), ([], []))
        self.assertTrue(self.m.running(401) and self.m.running(300))
        self.assertEqual(self.events(), [])

    def test_a_second_press_while_one_is_under_way_is_a_429(self):
        self.addCleanup(setattr, demos, "ACT_WAIT_S", demos.ACT_WAIT_S)
        demos.ACT_WAIT_S = 0.2
        entered, leave = threading.Event(), threading.Event()
        real = self.app.demos.kill

        def slow_kill(pid, sig, handle=None):
            entered.set()
            leave.wait(10)
            return real(pid, sig, handle)

        self.app.demos.kill = slow_kill
        first = []
        thread = threading.Thread(target=lambda: first.append(self.post(GAME)), daemon=True)
        thread.start()
        self.assertTrue(entered.wait(10))
        status, body = self.post(GARDEN)                             # the first is still stopping
        self.assertEqual((status, body["ok"], body["error"]), (429, False, "busy"))
        self.assertEqual(self.systemd.ran("stop"), [])
        leave.set()
        thread.join(10)
        self.assertEqual(first[0][0], 200)
        self.assertEqual(self.post(GARDEN)[0], 200)                  # and afterwards it works


if __name__ == "__main__":
    import unittest
    unittest.main()


class ServiceRouteTests(base.ServerCase):
    """`POST /api/act/service`: the same checks, and then a key and one of three words."""

    BODY = b'{"service":"chess","do":"restart"}'

    def setUp(self):
        super().setUp()
        self.app.watch = {"actions": actions.check_settings(DemoRouteTests.ALLOW)}
        self.asked = []
        self.app.act_service = self.answer
        who.forget()
        self.addCleanup(who.forget)
        trust_serve(self)

    def answer(self, key, do, asker):
        self.asked.append((key, do, asker["name"]))
        return 200, {"ok": True, "service": {"key": key}, "say": "Chess is running again."}

    def post(self, body=BODY, drop=(), **headers):
        hdrs = dict(HEADERS, **{name.replace("_", "-"): value for name, value in headers.items()})
        for name in drop:
            del hdrs[name]
        resp, raw = self.get("/api/act/service", method="POST", headers=hdrs, host="homelab:10800", body=body)
        return resp.status, raw

    def test_the_key_the_word_and_who_asked_are_handed_on(self):
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["service"]), (200, {"key": "chess"}))
        self.assertEqual(self.asked, [("chess", "restart", "Asha")])

    def test_what_is_refused_never_gets_that_far(self):
        for body in (b"", b"[]", b"{}", b'{"service":"chess"}', b'{"service":"chess","do":"kill"}',
                     b'{"service":"chess","do":["stop"]}', b'{"service":7,"do":"stop"}', b'{"service":"","do":"stop"}',
                     b'{"service":"' + b"x" * 65 + b'","do":"stop"}'):
            self.assertEqual(self.post(body=body)[0], 400, body)
        self.assertEqual(self.post(drop=("X-Nadi-Action",))[0], 400)
        self.assertEqual(self.post(Origin="https://evil.example")[0], 403)
        status, raw = self.post(Tailscale_User_Login="sam@example.com")
        self.assertEqual((status, json.loads(raw)["say"]), (403, "This device may not stop or start a service."))
        self.assertEqual(self.asked, [])

    def test_without_actions_it_is_a_405(self):
        self.app.watch = {"actions": actions.check_settings(None)}
        self.assertEqual(self.post()[0], 405)

    def test_a_bug_is_a_502(self):
        def broken(*_args):
            raise RuntimeError("boom")
        self.app.act_service = broken
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["error"]), (502, "failed"))
