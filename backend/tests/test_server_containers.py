"""`POST /api/act/container`: the same checks as every other button, then a name and "restart"."""

import json

import test_server as base
from helpers import trust_serve
from nadi import actions, who

HEADERS = {"Content-Type": "application/json", "X-Nadi-Action": "1", "Origin": "https://homelab:10800",
           "Tailscale-User-Login": "you@example.com", "Tailscale-User-Name": "Asha Rao"}
BODY = b'{"container":"photo-db","do":"restart"}'


class ContainerRouteTests(base.ServerCase):
    def setUp(self):
        super().setUp()
        self.app.watch = {"actions": actions.check_settings({"allow": ["you@example.com"], "serve": True})}
        self.asked = []
        self.reply = (200, {"ok": True, "container": {"name": "photo-db"}, "say": "photo-db was restarted."})
        self.app.act_container = self.answer
        who.forget()
        self.addCleanup(who.forget)
        trust_serve(self)

    def answer(self, name, do, asker):
        self.asked.append((name, do, asker["name"]))
        return self.reply

    def post(self, body=BODY, drop=(), **headers):
        hdrs = dict(HEADERS, **{name.replace("_", "-"): value for name, value in headers.items()})
        for name in drop:
            del hdrs[name]
        resp, raw = self.get("/api/act/container", method="POST", headers=hdrs, host="homelab:10800", body=body)
        return resp.status, raw

    def test_the_name_the_word_and_who_asked_are_handed_on(self):
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["container"]), (200, {"name": "photo-db"}))
        self.assertEqual(self.asked, [("photo-db", "restart", "Asha")])

    def test_the_answers_of_the_app_go_out_as_they_are(self):
        for status, error in ((404, "no-such-container"), (409, "not-offered"), (429, "busy"),
                              (502, "no-permission"), (502, "failed"), (503, "not-enabled")):
            self.reply = (status, {"ok": False, "error": error, "say": "…"})
            got, raw = self.post()
            self.assertEqual((got, json.loads(raw)["error"]), (status, error))

    def test_what_is_refused_never_gets_that_far(self):
        for body in (b"", b"[]", b"{}", b'{"container":"photo-db"}', b'{"container":"photo-db","do":"stop"}',
                     b'{"container":"photo-db","do":["restart"]}', b'{"container":7,"do":"restart"}',
                     b'{"container":"","do":"restart"}', b'{"container":"' + b"x" * 129 + b'","do":"restart"}'):
            self.assertEqual(self.post(body=body)[0], 400, body)
        self.assertEqual(self.post(drop=("X-Nadi-Action",))[0], 400)
        self.assertEqual(self.post(Content_Type="text/plain")[0], 400)
        self.assertEqual(self.post(Origin="https://evil.example")[0], 403)
        status, raw = self.post(Tailscale_User_Login="sam@example.com")
        self.assertEqual((status, json.loads(raw)["say"]), (403, "This device may not restart a container."))
        self.assertEqual(self.asked, [])

    def test_without_actions_it_is_a_405(self):
        self.app.watch = {"actions": actions.check_settings(None)}
        self.assertEqual(self.post()[0], 405)

    def test_a_bug_is_a_502(self):
        def broken(*_args):
            raise RuntimeError("boom")
        self.app.act_container = broken
        status, raw = self.post()
        self.assertEqual((status, json.loads(raw)["error"]), (502, "failed"))
