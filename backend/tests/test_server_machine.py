"""`POST /api/act/job`, `POST /api/act/machine` and `POST /api/act/watch`: Run now, the server card's
two buttons, and "Watch it".

They go through the same checks as every other press (test_server_demos.py has those in full);
here is what each of these addresses adds: its body, its refusals, and that a refused request
never reaches the App.
"""

import json

import test_server as base
from helpers import trust_serve
from nadi import actions, who

HEADERS = {"Content-Type": "application/json", "X-Nadi-Action": "1", "Origin": "https://homelab:10800",
           "Tailscale-User-Login": "you@example.com", "Tailscale-User-Name": "Asha Rao"}
ALLOW = {"allow": ["you@example.com"], "serve": True}


class MachineRouteCase(base.ServerCase):
    PATH = "/api/act/job"
    BODY = b'{"job":"backup","do":"run"}'

    def setUp(self):
        super().setUp()
        self.app.watch = {"actions": actions.check_settings(ALLOW)}
        self.asked = []
        self.answer = (200, {"ok": True, "job": {"key": "backup"}, "say": "Nightly backup is running."})
        self.app.act_job = lambda key, asker: self.asked.append(("job", key, asker["name"])) or self.answer
        self.app.act_machine = lambda do, asker: self.asked.append(("machine", do, asker["name"])) or self.answer
        self.app.act_watch = lambda key, do, asker: self.asked.append(("watch", key, do, asker["name"])) or self.answer
        who.forget()
        self.addCleanup(who.forget)
        trust_serve(self)

    def post(self, body=None, path=None, drop=(), **headers):
        hdrs = dict(HEADERS, **{name.replace("_", "-"): value for name, value in headers.items()})
        for name in drop:
            del hdrs[name]
        resp, raw = self.get(path or self.PATH, method="POST", headers=hdrs, host="homelab:10800",
                             body=self.BODY if body is None else body)
        return resp.status, raw

    def refused(self, status, error, **kwargs):
        got, raw = self.post(**kwargs)
        data = json.loads(raw)
        self.assertEqual((got, data["ok"], data["error"]), (status, False, error), kwargs)
        self.assertTrue(data["say"].endswith("."))
        self.assertEqual(self.asked, [], kwargs)
        return data


class JobRouteTests(MachineRouteCase):
    def test_the_key_and_who_asked_are_handed_on(self):
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["job"]), (200, {"key": "backup"}))
        self.assertEqual(self.asked, [("job", "backup", "Asha")])

    def test_400_a_body_that_is_not_what_it_should_be(self):
        for body in (b"", b"[]", b"{}", b'{"job":"backup"}', b'{"job":"backup","do":"stop"}',
                     b'{"job":"backup","do":["run"]}', b'{"job":7,"do":"run"}', b'{"job":"","do":"run"}',
                     b'{"job":"' + b"x" * 65 + b'","do":"run"}', b'{"do":"run"}', b'{"do":"upgrade"}'):
            self.refused(400, "bad-request", body=body)

    def test_400_403_the_shared_checks(self):
        self.refused(400, "bad-request", drop=("X-Nadi-Action",))
        self.refused(400, "bad-request", Content_Type="text/plain")
        self.refused(403, "not-allowed", Origin="https://evil.example")
        data = self.refused(403, "not-allowed", Tailscale_User_Login="sam@example.com")
        self.assertEqual(data["say"], "This device may not start a job.")

    def test_405_without_actions(self):
        self.app.watch = {"actions": actions.check_settings(None)}
        self.assertEqual(self.post()[0], 405)
        self.assertEqual(self.post(path="/api/act/machine", body=b'{"do":"restart"}')[0], 405)
        self.assertEqual(self.asked, [])

    def test_what_the_app_answers_is_passed_on(self):
        for answer in ((404, {"ok": False, "error": "no-such-job", "say": "No job of that name can be started here."}),
                       (429, {"ok": False, "error": "busy", "say": "Another press is still under way."}),
                       (502, {"ok": False, "error": "no-permission", "say": "Run ./deploy.sh root-setup."}),
                       (503, {"ok": False, "error": "not-enabled", "say": "No job here can be started."})):
            self.answer = answer
            status, raw = self.post()
            self.assertEqual((status, json.loads(raw)), answer)

    def test_a_bug_is_a_502(self):
        def broken(*_args):
            raise RuntimeError("boom")
        self.app.act_job = broken
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["error"]), (502, "failed"))


class MachineRouteTests(MachineRouteCase):
    PATH = "/api/act/machine"
    BODY = b'{"do":"restart"}'

    def test_the_word_and_who_asked_are_handed_on(self):
        self.assertEqual(self.post()[0], 200)
        self.assertEqual(self.post(body=b'{"do":"upgrade","job":"ignored"}')[0], 200)
        self.assertEqual(self.asked, [("machine", "restart", "Asha"), ("machine", "upgrade", "Asha")])

    def test_400_a_body_that_is_not_what_it_should_be(self):
        for body in (b"", b"{}", b'{"do":"reboot"}', b'{"do":"Restart"}', b'{"do":["restart"]}', b'{"do":"run"}',
                     b'{"do":"poweroff"}', b'"restart"'):
            self.refused(400, "bad-request", body=body)

    def test_403_and_its_words(self):
        data = self.refused(403, "not-allowed", Tailscale_User_Login="sam@example.com")
        self.assertEqual(data["say"], "This device may not install updates or restart the server.")

    def test_409_carries_why_not(self):
        self.answer = (409, {"ok": False, "error": "not-offered", "why_not": "too-soon", "say": "Wait."})
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["why_not"]), (409, "too-soon"))

    def test_a_bug_is_a_502(self):
        def broken(*_args):
            raise RuntimeError("boom")
        self.app.act_machine = broken
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["error"]), (502, "failed"))


class WatchRouteTests(MachineRouteCase):
    PATH = "/api/act/watch"
    BODY = b'{"service":"auto.recipe-box","do":"add"}'

    def test_the_key_the_word_and_who_asked_are_handed_on_and_nothing_else(self):
        self.assertEqual(self.post()[0], 200)
        self.assertEqual(self.post(body=b'{"service":"recipe-box","do":"remove","unit":"ssh.service","label":"x",'
                                        b'"path":"/etc/passwd","toml":"[actions]"}')[0], 200)
        self.assertEqual(self.asked, [("watch", "auto.recipe-box", "add", "Asha"), ("watch", "recipe-box", "remove", "Asha")])

    def test_400_a_body_that_is_not_what_it_should_be(self):
        for body in (b"", b"[]", b"{}", b'{"service":"auto.x"}', b'{"service":"auto.x","do":"start"}', b'{"service":7,"do":"add"}',
                     b'{"service":"auto.x","do":["add"]}', b'{"service":"","do":"add"}', b'{"do":"add"}',
                     b'{"service":"' + b"x" * 300 + b'","do":"add"}', b'{"service":"auto.x","do":"add","x":"' + b"x" * 1100 + b'"}'):
            self.refused(400, "bad-request", body=body)

    def test_400_403_405_the_shared_checks(self):
        self.refused(400, "bad-request", drop=("X-Nadi-Action",))
        self.refused(400, "bad-request", Content_Type="text/plain")
        self.refused(403, "not-allowed", Origin="https://evil.example")
        self.refused(403, "not-allowed", drop=("Origin",))
        data = self.refused(403, "not-allowed", Tailscale_User_Login="sam@example.com")
        self.assertEqual(data["say"], "This device may not change what Nadi watches.")
        self.app.watch = {"actions": actions.check_settings(None)}
        self.assertEqual(self.post()[0], 405)
        self.assertEqual(self.asked, [])

    def test_what_the_app_answers_is_passed_on(self):
        self.answer = (409, {"ok": False, "error": "bad-settings", "say": "The settings file has a mistake in it."})
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)), self.answer)

    def test_a_bug_is_a_502(self):
        def broken(*_args):
            raise RuntimeError("boom")
        self.app.act_watch = broken
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["error"]), (502, "failed"))


if __name__ == "__main__":
    import unittest
    unittest.main()
