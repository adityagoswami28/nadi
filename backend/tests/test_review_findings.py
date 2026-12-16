"""Findings of the security review of "Ask an agent", as tests that fail until each is fixed.

Each test shows one thing that happens today and should not. None of them prescribes how to
fix it: a 400, a closed connection or a warning all make them pass.

Why the first two matter although they need a second failure: through Tailscale Serve every
request reaches Nadi from this machine itself, and the login header is believed from there.
If whatever stands in front of Nadi ever frames a request differently from Python's header
parser, the bytes it took for a body are read by Nadi as a new request, with any login header
their author liked. Serve (Go) does not pass such requests on, as far as its documented
parsing goes; these tests are about Nadi not depending on that.
"""

import socket

import test_deploy
import test_server
from helpers import trust_serve
from nadi import actions, who

# A request that is right in every way and would be believed if Nadi ever read it.
HIDDEN = (b"POST /api/act/agent HTTP/1.1\r\nHost: homelab:10800\r\nOrigin: https://homelab:10800\r\n"
          b"Content-Type: application/json\r\nX-Nadi-Action: 1\r\n"
          b"Tailscale-User-Login: you@example.com\r\nContent-Length: 20\r\n\r\n"
          b'{"issue":"temp.cpu"}')


class HiddenRequestTests(test_server.ServerCase):
    """A request hidden in what the sender calls the body of a GET must never be read."""

    def setUp(self):
        super().setUp()
        self.app.watch = {"actions": actions.check_settings({
            "allow": ["you@example.com"], "serve": True,
            "agent": {"command": "/home/you/.local/bin/t3", "project": "/home/you/projects/server-care"}})}
        who.forget()
        self.addCleanup(who.forget)
        trust_serve(self)                              # as if Serve stood in front: the hidden request would be believed

    def answers(self, raw):
        """Send bytes, read until Nadi hangs up (or says nothing for 3 seconds)."""
        data = b""
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(raw)
            s.settimeout(3)
            try:
                while True:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    data += chunk
            except socket.timeout:
                pass
        return data

    def assert_never_read(self, framing):
        for method in (b"GET", b"HEAD"):
            self.app.agent.asked.clear()
            data = self.answers(method + b" /api/health HTTP/1.1\r\nHost: homelab:10800\r\n"
                                + framing + b"\r\n" + HIDDEN)
            # only the issue keys: the whole snapshot in a failure message helps nobody
            self.assertEqual([asked[0] for asked in self.app.agent.asked], [], (method, framing))
            self.assertEqual(data.count(b"HTTP/1.1 "), 1, (method, framing))

    def test_two_content_lengths_of_which_the_first_is_zero(self):
        # Nadi looks at the first Content-Length only. "0" there, and the real length in a
        # second one, keeps the connection open with the body still on it.
        self.assert_never_read(b"Content-Length: 0\r\nContent-Length: %d\r\n" % len(HIDDEN))

    def test_a_line_that_is_no_header_hides_the_headers_after_it(self):
        # Python's header parser stops at the first line that is not "name: value" and takes
        # everything after it for the body of a mail. The Content-Length or Transfer-Encoding
        # behind such a line is never seen, so the body stays on the connection.
        for bad in (b"X Y: 1\r\n", b"no colon here\r\n"):
            for framing in (b"Content-Length: %d\r\n" % len(HIDDEN), b"Transfer-Encoding: chunked\r\n"):
                self.assert_never_read(bad + framing)
        # The same from a name with a blank before the colon: the framing header itself is the bad line.
        self.assert_never_read(b"Content-Length : %d\r\n" % len(HIDDEN))
        self.assert_never_read(b"Transfer-Encoding : chunked\r\n")


class ServeForwarderTests(test_deploy.ShellCase):
    """`tailscale serve --tcp` (a raw forwarder) pointed at Nadi's port.

    A forwarder passes bytes on untouched, so nothing removes a `Tailscale-User-Login` header:
    every device that can reach the forwarder arrives at Nadi from 127.0.0.1 and may claim any
    login. With Funnel on it, that is everyone on the internet. deploy.sh only looks at the
    "Web" part of the Serve settings, so neither is noticed today.
    """

    FORWARDERS = ({"TCPForward": "127.0.0.1:10800"},
                  {"TCPForward": "127.0.0.1:10800", "TerminateTLS": "homelab.example.ts.net"})

    def conf(self, forwarder, funnel=False):
        conf = dict(test_deploy.NADI_SERVED)
        conf["TCP"] = dict(conf["TCP"], **{"8443": forwarder})
        if funnel:
            conf["AllowFunnel"] = {"homelab.example.ts.net:8443": True}
        return conf

    def test_a_raw_forwarder_to_nadi_is_reported(self):
        for forwarder in self.FORWARDERS:
            self.serve(self.conf(forwarder))
            out = self.run_shell("check_https 5", test_deploy.WITH_HTTPS)
            self.assertIn("8443", out, forwarder)
            self.assertIn("HTTPS_FAILED=1", out, forwarder)

    def test_funnel_on_a_raw_forwarder_to_nadi_is_a_failure(self):
        for forwarder in self.FORWARDERS:
            self.serve(self.conf(forwarder, funnel=True))
            out = self.run_shell("check_https 5", test_deploy.WITH_HTTPS)
            self.assertIn("Funnel", out, forwarder)
            self.assertIn("HTTPS_FAILED=2", out, forwarder)            # the forwarder, and Funnel on it

    def test_another_app_at_a_path_beside_nadi_is_reported(self):
        conf = dict(test_deploy.NADI_SERVED)
        conf["Web"] = {"homelab.example.ts.net:10443": {"Handlers": {
            "/": {"Proxy": "http://127.0.0.1:10800"}, "/notes": {"Proxy": "http://127.0.0.1:3000"}}}}
        self.serve(conf)
        out = self.run_shell("check_https 5", test_deploy.WITH_HTTPS)
        self.assertIn("homelab.example.ts.net:10443/notes", out)
        self.assertIn("HTTPS_FAILED=1", out)

    def test_nadi_alone_on_its_address_is_fine(self):
        self.serve(test_deploy.NADI_SERVED)
        out = self.run_shell("check_https 5", test_deploy.WITH_HTTPS)
        self.assertIn("HTTPS_FAILED=0", out)
        self.assertNotIn("forwards port", out)
        self.assertNotIn("beside Nadi", out)
