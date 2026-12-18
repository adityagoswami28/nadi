"""Open links (links.py, API.md "Open"), the check behind them, and tracing a port to its service
(collect.port_services)."""

import contextlib
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from nadi import app as app_module
from nadi import collect, config, containers, links, slow
from nadi.store import Store
from nadi.util import Root

from helpers import copy_root, write

HOST = "homelab.example.ts.net"

# `tailscale serve status --json` in today's format, with made-up names and ports.
SERVE = {
    "TCP": {
        "443": {"HTTPS": True},
        "8443": {"HTTPS": True},
        "8420": {"HTTP": True},
        "10443": {"HTTPS": True},
        "9001": {"HTTPS": True},
        "9002": {"HTTP": True},
        "9003": {"HTTPS": True},
    },
    "Web": {
        HOST + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}},
        HOST + ":8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8443"}}},
        HOST + ":8420": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8420"}}},
        HOST + ":10443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:10800"}}},       # Nadi itself
        HOST + ":9001": {"Handlers": {"/": {"Proxy": "http://localhost:7000"}}},
        HOST + ":9002": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:7000"}}},
        HOST + ":9003": {"Handlers": {"/notes": {"Proxy": "http://127.0.0.1:7100/notes"},
                                      "/files": {"Path": "/srv/files"},
                                      "/hello": {"Text": "hello"}}},
    },
}


def link(url, public=False):
    return {"url": url, "from": "serve", "public": public}


def best(data, own_port=None):
    """The link of each local port when every one of them has a page."""
    out = {}
    for target in links.parse_serve(data, own_port):
        out.setdefault(target.port, target.link)
    return out


class ParseTests(unittest.TestCase):
    def test_todays_format(self):
        ports = best(SERVE, own_port=10800)
        self.assertEqual(ports, {
            3000: link("https://homelab.example.ts.net/"),
            8443: link("https://homelab.example.ts.net:8443/"),
            8420: link("http://homelab.example.ts.net:8420/"),
            7000: link("https://homelab.example.ts.net:9001/"),         # https before http for one port
            7100: link("https://homelab.example.ts.net:9003/notes"),    # the handler's own path
        })

    def test_nadis_own_entry_is_never_offered(self):
        self.assertNotIn(10800, best(SERVE, own_port=10800))
        self.assertIn(10800, best(SERVE, own_port=None))

    def test_https_is_preferred_whatever_the_order(self):
        data = {"TCP": {"80": {"HTTP": True}, "8443": {"HTTPS": True}},
                "Web": {HOST + ":80": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8420"}}},
                        HOST + ":8443": {"Handlers": {"/app": {"Proxy": "http://127.0.0.1:8420"}}}}}
        self.assertEqual(best(data), {8420: link("https://homelab.example.ts.net:8443/app")})
        data["TCP"]["8443"] = {"HTTP": True}
        self.assertEqual(best(data), {8420: link("http://homelab.example.ts.net/")})   # "/" first

    def test_funnel_is_public(self):
        data = {"TCP": {"443": {"HTTPS": True}},
                "Web": {HOST + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8420"}}}},
                "AllowFunnel": {HOST + ":443": True}}
        self.assertEqual(best(data), {8420: link("https://homelab.example.ts.net/", public=True)})

    def test_a_foreground_serve_counts_too(self):
        data = {"Foreground": {"session-1": {
            "TCP": {"8443": {"HTTPS": True}},
            "Web": {HOST + ":8443": {"Handlers": {"/": {"Proxy": "http://localhost:8420"}}}}}}}
        self.assertEqual(best(data), {8420: link("https://homelab.example.ts.net:8443/")})

    def test_what_is_not_a_local_web_page_is_left_out(self):
        for proxy in ("http://100.64.0.10:8420", "http://192.168.1.20:8420", "https://100.64.0.10:8420",
                      "https+insecure://192.168.1.20:8420", "tcp://127.0.0.1:8420", "localhost:8420", "8420",
                      "http://user:pw@127.0.0.1:8420", "https://user:pw@127.0.0.1:8420", "http://127.0.0.1:99999",
                      "https+insecure://127.0.0.1:0", "ftp://127.0.0.1:8420", "https+other://127.0.0.1:8420",
                      8420, None):
            data = {"TCP": {"443": {"HTTPS": True}},
                    "Web": {HOST + ":443": {"Handlers": {"/": {"Proxy": proxy}}}}}
            self.assertEqual(best(data), {}, proxy)

    def test_an_app_that_serves_https_itself_counts_too(self):
        for proxy, port in (("https://127.0.0.1:8420", 8420), ("https://localhost:8420/", 8420),
                            ("https+insecure://127.0.0.1:8420", 8420), ("https+insecure://localhost:9443/x", 9443),
                            ("https://127.0.0.1", 443), ("https+insecure://localhost", 443),
                            ("http://127.0.0.1", 80)):
            data = {"TCP": {"8443": {"HTTPS": True}},
                    "Web": {HOST + ":8443": {"Handlers": {"/": {"Proxy": proxy}}}}}
            self.assertEqual(best(data), {port: link("https://homelab.example.ts.net:8443/")}, proxy)
            self.assertEqual(links.local_port(proxy), port, proxy)

    def test_odd_names_ports_and_paths_are_left_out(self):
        for hostport, path in (("svc:recipes:443", "/"), (HOST + ":0", "/"), (HOST + ":x", "/"),
                               ("bad host:443", "/"), (HOST + ":443", "/a b"), (HOST + ":443", "/<script>"),
                               (HOST + ":443", "no-slash"), (HOST, "/")):
            data = {"TCP": {"443": {"HTTPS": True}, "0": {"HTTPS": True}, "x": {"HTTPS": True}},
                    "Web": {hostport: {"Handlers": {path: {"Proxy": "http://127.0.0.1:8420"}}}}}
            self.assertEqual(best(data), {}, (hostport, path))

    def test_a_port_serve_does_not_say_how_to_reach_is_left_out(self):
        data = {"TCP": {"443": {"TCPForward": "127.0.0.1:22"}},
                "Web": {HOST + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8420"}}}}}
        self.assertEqual(best(data), {})

    def test_empty_and_unknown_keys(self):
        self.assertEqual(best({}), {})
        self.assertEqual(best(None), {})
        data = json.loads(json.dumps(SERVE))
        data["SomethingNew"] = {"x": [1, 2]}
        data["Web"][HOST + ":443"]["Extra"] = "fine"
        self.assertEqual(len(best(data)), 6)

    def test_a_shape_nadi_does_not_know_raises(self):
        for data in ([], "text", 3, {"Web": []}, {"TCP": "x"}, {"Web": {HOST + ":443": "x"}},
                     {"Web": {HOST + ":443": {"Handlers": []}}}, {"Web": {HOST + ":443": {"Handlers": {"/": 3}}}},
                     {"AllowFunnel": []}, {"Foreground": {"a": 1}}, {"Services": []}):
            with self.assertRaises(links.Unexpected, msg=repr(data)):
                links.parse_serve(data)


class ReadTests(unittest.TestCase):
    def answer(self, res):
        calls = []
        self.addCleanup(setattr, slow, "run", slow.run)
        slow.run = lambda argv, timeout: calls.append((argv, timeout)) or res
        return calls

    def test_todays_answer(self):
        calls = self.answer((0, json.dumps(SERVE, indent=2), ""))
        self.assertEqual({t.port for t in links.read_serve(10800)}, {3000, 7000, 7100, 8420, 8443})
        (argv, timeout), = calls
        self.assertEqual(argv, ["tailscale", "serve", "status", "--json"])
        self.assertLessEqual(timeout, 10)

    def test_tailscale_missing_refusing_or_odd_gives_no_links(self):
        for res in (None,                                   # not installed, or too slow
                    (1, "", "not logged in"),               # logged out
                    (0, "{not json", ""), (0, "[1, 2]", ""), (0, '{"Web": 7}', ""),
                    (0, "[" * 100000 + "]" * 100000, "")):  # deeper than json can go
            self.answer(res)
            self.assertIsNone(links.read_serve(10800), res if res is None else res[1][:20])

    def test_nothing_served(self):
        for out in ("", "\n", "{}\n"):
            self.answer((0, out, ""))
            self.assertEqual(links.read_serve(10800), [])


class LinksTests(unittest.TestCase):
    WATCH = {
        "services": [
            {"key": "recipes", "label": "Recipes", "scope": "user", "unit": "recipes.service"},
            {"key": "photos", "label": "Photos", "scope": "user", "unit": "photos.service",
             "open": "http://100.64.0.10:8090/"},
            {"key": "notes", "label": "Notes", "scope": "probe", "url": "http://127.0.0.1:8443/health"},
            {"key": "plain", "label": "Plain", "scope": "probe", "url": "http://127.0.0.1/health"},
        ],
        "doors": [
            {"key": "cockpit", "label": "Cockpit", "check": "port", "port": 9090,
             "open": "https://homelab.example.ts.net:9090"},
            {"key": "ssh", "label": "SSH", "check": "port", "port": 22},
        ],
    }

    def make(self, serve=True):
        raw = json.loads(json.dumps(self.WATCH))
        if serve is not None:
            raw["open"] = {"serve": serve}
        watch = config.check_watch(raw)
        made = links.Links(watch, own_port=10800)
        made.refresh(best(SERVE, 10800), {3000: "recipes", 8420: "auto.garden", 9999: "recipes"})
        return made

    def test_the_settings_come_first(self):
        made = self.make()
        self.assertEqual(made.for_service({"key": "photos", "scope": "user"}),
                         {"url": "http://100.64.0.10:8090/", "from": "settings", "public": None})
        self.assertEqual(made.for_door({"key": "cockpit"}),
                         {"url": "https://homelab.example.ts.net:9090", "from": "settings", "public": None})

    def test_serve_links_go_to_the_service_the_probe_and_a_found_service(self):
        made = self.make()
        self.assertEqual(made.for_service({"key": "recipes", "scope": "user"}),
                         link("https://homelab.example.ts.net/"))
        self.assertEqual(made.for_service({"key": "notes", "scope": "probe"}),
                         link("https://homelab.example.ts.net:8443/"))
        self.assertEqual(made.for_service({"key": "auto.garden", "scope": "user", "found": True}),
                         link("http://homelab.example.ts.net:8420/"))
        self.assertIsNone(made.for_service({"key": "plain", "scope": "probe"}))       # port 80: not served
        self.assertIsNone(made.for_service({"key": "other", "scope": "user"}))

    def test_a_door_links_only_through_the_settings(self):
        made = self.make()
        self.assertIsNone(made.for_door({"key": "ssh"}))

    def test_off_without_the_table(self):
        for serve in (None, False):
            made = self.make(serve=serve)
            self.assertFalse(made.serve_on)
            self.assertIsNone(made.for_service({"key": "recipes", "scope": "user"}))
            self.assertEqual(made.for_service({"key": "photos", "scope": "user"})["from"], "settings")

    def test_no_answer_from_serve_means_no_serve_links(self):
        made = self.make()
        made.refresh(None, {3000: "recipes"})
        self.assertEqual(made.state, links.EMPTY)
        self.assertIsNone(made.for_service({"key": "recipes", "scope": "user"}))
        self.assertEqual(made.for_service({"key": "photos", "scope": "user"})["from"], "settings")

    def test_link_for_port_for_the_containers(self):
        made = self.make()
        got = links.link_for_port(made.state, 8420)
        self.assertEqual(got, link("http://homelab.example.ts.net:8420/"))
        got["url"] = "changed"
        self.assertEqual(links.link_for_port(made.state, 8420)["url"], "http://homelab.example.ts.net:8420/")
        self.assertIsNone(links.link_for_port(made.state, 5432))
        for state in (None, {}, links.EMPTY, {"ports": None}, "x"):
            self.assertIsNone(links.link_for_port(state, 8420))


class PortServicesTests(unittest.TestCase):
    """A listening port traced to the service its process runs in, from /proc only."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="nadi-links-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.uid = os.getuid()

    def proc(self, pid, cgroup, sockets=()):
        write(self.root, "/proc/%d/cgroup" % pid, "0::%s\n" % cgroup)
        os.makedirs(os.path.join(self.root, "proc/%d/fd" % pid))
        os.symlink("/dev/null", os.path.join(self.root, "proc/%d/fd/0" % pid))
        for n, inode in enumerate(sockets, start=3):
            os.symlink("socket:[%d]" % inode, os.path.join(self.root, "proc/%d/fd/%d" % (pid, n)))

    def test_a_process_of_its_own_account_names_its_service(self):
        manager = "/user.slice/user-%d.slice/user@%d.service" % (self.uid, self.uid)
        self.proc(100, manager + "/app.slice/recipes.service", [5001])
        self.proc(101, manager + "/app.slice/garden.service", [5002, 5003])
        self.proc(102, "/system.slice/docker.service", [5004])
        self.proc(103, manager + "/app.slice/unwatched.service", [5005])
        sockets = [(3000, self.uid, 5001), (8420, self.uid, 5002), (8420, self.uid, 5003),
                   (9000, self.uid, 5004), (7000, self.uid, 5005), (5432, 0, 5006), (22, 0, 9)]
        watched = {("user", "recipes.service"): "recipes", ("user", "garden.service"): "auto.garden",
                   ("system", "docker.service"): "docker"}
        got = collect.port_services(Root(self.root), sockets, {3000, 8420, 9000, 7000, 5432}, self.uid, watched)
        self.assertEqual(got, {3000: "recipes", 8420: "auto.garden", 9000: "docker"})

    def test_another_accounts_socket_is_never_traced(self):
        self.proc(100, "/system.slice/docker.service", [5001])
        got = collect.port_services(Root(self.root), [(5432, self.uid + 1, 5001)], {5432}, self.uid,
                                    {("system", "docker.service"): "docker"})
        self.assertEqual(got, {})

    def test_nothing_asked_reads_nothing(self):
        self.assertEqual(collect.port_services(Root(self.root), [], {3000}, self.uid, {("user", "a"): "a"}), {})
        self.assertEqual(collect.port_services(Root(self.root), None, {3000}, self.uid, {}), {})
        self.assertEqual(collect.port_services(Root("/nonexistent-nadi"), [(3000, self.uid, 1)], {3000},
                                               self.uid, {("user", "a.service"): "a"}), {})


class AppTests(unittest.TestCase):
    """The Open links in the snapshot, through the App."""

    def setUp(self):
        for name in ("systemctl_show", "probe", "run"):
            self.addCleanup(setattr, slow, name, getattr(slow, name))
        self.addCleanup(setattr, links, "page_at", links.page_at)
        links.page_at = lambda target: True
        slow.probe = lambda url, expect, timeout=3: True
        slow.systemctl_show = lambda units, user: {u: {"Id": u, "LoadState": "loaded", "ActiveState": "active"}
                                                   for u in units}
        self.serve = (0, json.dumps(SERVE), "")
        slow.run = lambda argv, timeout: self.serve if argv[:2] == ["tailscale", "serve"] else None

    def make(self, **tables):
        raw = {"services": [{"key": "notes", "label": "Notes", "scope": "probe", "url": "http://127.0.0.1:8443/"},
                            {"key": "photos", "label": "Photos", "scope": "user", "unit": "photos.service",
                             "open": "http://100.64.0.10:8090/"},
                            {"key": "docker", "label": "Docker", "scope": "system", "unit": "docker.service"}],
               "doors": [{"key": "cockpit", "label": "Cockpit", "check": "port", "port": 9090,
                          "open": "https://homelab.example.ts.net:9090"}]}
        raw.update(tables)
        root_path = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        settings = config.Settings(["127.0.0.1"], 10800, "/nonexistent", "/nonexistent", root_path, set())
        return app_module.App(settings, config.check_watch(raw), store, Root(root_path))

    def test_open_on_services_and_doors(self):
        app = self.make(open={})
        app._task_services()
        app._task_doors()
        app._task_open()
        snap = json.loads(app.snapshot_json())
        opens = {s["key"]: s["open"] for s in snap["services"]}
        self.assertEqual(opens, {"notes": link("https://homelab.example.ts.net:8443/"),
                                 "photos": {"url": "http://100.64.0.10:8090/", "from": "settings", "public": None},
                                 "docker": None})
        self.assertEqual(snap["doors"][0]["open"]["from"], "settings")
        app._task_services()                                    # the next services check keeps the links
        self.assertEqual(app.snapshot()["services"][0]["open"]["from"], "serve")
        links.page_at = lambda target: None                     # nothing answers any more
        for expected in ("serve", "serve"):                     # an app that restarts keeps its link
            app._task_open()
            self.assertEqual(app.snapshot()["services"][0]["open"]["from"], expected)
        app._task_open()
        snap = app.snapshot()
        self.assertIsNone(snap["services"][0]["open"])
        self.assertEqual(snap["services"][1]["open"]["from"], "settings")       # never checked away
        self.assertEqual(snap["doors"][0]["open"]["from"], "settings")
        links.page_at = lambda target: True
        app._task_open()
        self.assertEqual(app.snapshot()["services"][0]["open"]["from"], "serve")
        self.serve = None                                       # tailscale went away
        app._task_open()
        opens = {s["key"]: s["open"] for s in app.snapshot()["services"]}
        self.assertIsNone(opens["notes"])
        self.assertEqual(opens["photos"]["from"], "settings")

    def test_settings_links_work_without_the_table(self):
        app = self.make()
        app._task_services()
        app._task_open()
        opens = {s["key"]: s["open"] for s in app.snapshot()["services"]}
        self.assertEqual(opens, {"notes": None, "docker": None,
                                 "photos": {"url": "http://100.64.0.10:8090/", "from": "settings", "public": None}})


HTML = {"Content-Type": "text/html; charset=utf-8"}
JSON = {"Content-Type": "application/json"}
LOGIN = (200, HTML, b"<h1>Sign in</h1>")
API = (404, JSON, b'{"detail":"Not Found"}')


class AppServer:
    """A small app on 127.0.0.1. `routes` is {path: (status, headers, body)}; any other path is a JSON 404."""

    def __init__(self, test, routes, context=None):
        self.asked = asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, dict(self.headers)))
                status, headers, body = routes.get(self.path, API)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass                        # Nadi hung up once it had read enough

            def log_message(self, *_args):
                pass

        self.routes = routes
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *_args: None      # Nadi hangs up early, or speaks the wrong kind of http
        if context:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True,
                                                     do_handshake_on_connect=False)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)

    @property
    def paths(self):
        return [path for path, _headers in self.asked]


def raw_server(test, talk):
    """A listening port whose every connection is handed to `talk(connection)`."""
    listener = socket.create_server(("127.0.0.1", 0))
    test.addCleanup(listener.close)

    def run():
        while True:
            try:
                conn, _peer = listener.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(conn,), daemon=True).start()

    def one(conn):
        with conn, contextlib.suppress(OSError):
            talk(conn)

    threading.Thread(target=run, daemon=True).start()
    return listener.getsockname()[1]


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as sock:
        return sock.getsockname()[1]


def target(port, url="https://homelab.example.ts.net:8443/", scheme="http", host="127.0.0.1", path=""):
    return links.Target(port, url, False, scheme, host, path)


class PageTests(unittest.TestCase):
    """links.page_at against a real app on this machine."""

    def page(self, routes, **kw):
        self.app = AppServer(self, routes)
        return links.page_at(target(self.app.port, **kw))

    def test_html_is_a_page_and_anything_else_is_not(self):
        for answer, expected in ((LOGIN, True),
                                 ((200, {"Content-Type": "Application/XHTML+xml"}, b""), True),
                                 ((206, HTML, b""), True),
                                 ((200, JSON, b"{}"), False),
                                 ((200, {"Content-Type": "text/plain"}, b"<html>"), False),
                                 ((200, {}, b"<html>"), False),
                                 ((204, {}, b""), False),
                                 (API, False),
                                 ((404, HTML, b"<h1>Not found</h1>"), False),
                                 ((500, HTML, b""), None),
                                 ((503, HTML, b"Starting"), None)):
            self.assertIs(self.page({"/": answer}), expected, answer)

    def test_a_redirect_to_the_login_page_is_followed(self):
        self.assertTrue(self.page({"/": (307, {"Location": "/login?returnTo=%2F"}, b""),
                                   "/login?returnTo=%2F": LOGIN}))
        self.assertEqual(self.app.paths, ["/", "/login?returnTo=%2F"])

    def test_every_redirect_status_and_a_relative_address(self):
        for status in (301, 302, 303, 307, 308):
            self.assertTrue(self.page({"/": (status, {"Location": "login#top"}, b""), "/login": LOGIN}), status)
        self.assertFalse(self.page({"/": (300, {"Location": "/login"}, b""), "/login": LOGIN}))
        self.assertFalse(self.page({"/": (302, {}, b"")}))

    def test_a_redirect_to_the_links_own_address_stays(self):
        self.assertTrue(self.page({"/": (302, {"Location": "https://homelab.example.ts.net:8443/login"}, b""),
                                   "/login": LOGIN}))

    def test_a_redirect_away_is_never_followed(self):
        other = AppServer(self, {"/": LOGIN, "/login": LOGIN})
        for away in ("http://127.0.0.1:%d/login" % other.port, "//127.0.0.1:%d/login" % other.port,
                     "http://localhost:%d/" % other.port, "https://homelab.example.ts.net/login",
                     "https://homelab.example.ts.net:%d/login" % other.port,
                     "http://homelab.example.ts.net:8443/login", "https://elsewhere.example.com/",
                     "https://asha@homelab.example.ts.net:8443/login", "file:///etc/passwd", "mailto:a@example.com"):
            self.assertFalse(self.page({"/": (302, {"Location": away}, b""), "/login": LOGIN}), away)
            self.assertEqual(self.app.paths, ["/"], away)
        self.assertEqual(other.asked, [])

    def test_a_redirect_to_127_0_0_1_in_full_is_a_dead_end_for_a_visitor(self):
        routes = {"/login": LOGIN}
        app = AppServer(self, routes)
        routes["/"] = (302, {"Location": "http://127.0.0.1:%d/login" % app.port}, b"")
        self.assertFalse(links.page_at(target(app.port)))

    def test_a_redirect_loop_ends(self):
        self.assertFalse(self.page({"/": (302, {"Location": "/"}, b"")}))
        self.assertEqual(len(self.app.asked), links.HOPS_MAX + 1)

    def test_an_odd_redirect_is_no_page_and_never_raises(self):
        for odd in ("https://[bad", "/a b", "/caf\u00e9", "https://homelab.example.ts.net:99999/", "/" + "a" * 3000):
            self.assertFalse(self.page({"/": (302, {"Location": odd}, b"")}), odd)
            self.assertEqual(self.app.paths, ["/"])

    def test_401_and_403_count_when_the_browser_can_get_in(self):
        ask = dict(JSON, **{"WWW-Authenticate": 'Basic realm="Garden"'})
        form = b'<form><input name="pw" type="password"></form>'
        onward = b"<meta http-equiv='refresh' content='1;url=/login?from=%2F&amp;x=1'/>"
        for status in (401, 403):
            for answer, expected in (((status, ask, b"{}"), True),
                                     ((status, {"WWW-Authenticate": 'Bearer, Digest realm="x"'}, b""), True),
                                     ((status, {"WWW-Authenticate": "Bearer"}, b""), False),
                                     ((status, HTML, form), True),
                                     ((status, JSON, form), False),
                                     ((status, HTML, b"<h1>Forbidden</h1>"), False),
                                     ((status, HTML, onward), True),
                                     ((status, HTML, onward.replace(b"/login", b"/gone")), False),
                                     ((status, HTML, onward.replace(b"/login", b"https://example.com/")), False)):
                self.assertIs(self.page({"/": answer, "/login?from=%2F&x=1": LOGIN}), expected, answer)

    def test_the_request_is_serves_without_cookies_or_a_login(self):
        self.page({"/": (302, {"Location": "/login", "Set-Cookie": "session=abc"}, b""), "/login": LOGIN})
        self.assertEqual(len(self.app.asked), 2)
        for _path, headers in self.app.asked:
            self.assertEqual(set(headers), {"Host", "X-Forwarded-Host", "X-Forwarded-Proto", "Accept",
                                            "Accept-Encoding", "User-Agent", "Connection"})
            self.assertEqual(headers["Host"], "homelab.example.ts.net:8443")
            self.assertEqual(headers["X-Forwarded-Proto"], "https")

    def test_paths_go_the_way_serve_sends_them(self):
        base = "https://homelab.example.ts.net"
        for url, path, where, expected in (
                (base + "/", "", base + "/", "/"),
                (base + "/", "/app", base + "/", "/app/"),
                (base + "/notes", "/notes", base + "/notes", "/notes"),
                (base + "/notes", "", base + "/notes", "/"),
                (base + "/notes", "", base + "/notes/login?a=1", "/login?a=1"),
                (base + "/notes", "/x/", base + "/notes/login", "/x/login"),
                (base + "/notes", "", base + ":443/notes", "/"),
                (base + "/notes", "", base + "/notes/a/%2e%2E/login", "/login"),
                (base + "/notes", "", base + "/notes/./a%2e/..b", "/a%2e/..b"),     # no dot segments
                (base + "/notes", "", base + "/notes/a/..", "/"),
                (base + "/", "", base, "/"),
                (base + ":8443/notes", "", base + ":8443/notes", "/"),
                (base + "/notes", "", base + ":/notes", "/"),           # an empty port is none
                (base + "/notes", "", base + ":0/notes", None),         # a port that was written counts
                (base + "/notes", "", base + ":8443/notes", None),
                (base + "/notes", "", base + "/notes/../login", None),
                (base + "/notes", "", base + "/notes/%2e%2e/login", None),
                (base + "/notes", "", base + "/notes/.%2E/login", None),
                (base + "/notes", "", base + "/notes/a/%2e%2e/%2e%2e/login", None),
                (base + "/notes", "", base + "/notes/..\\login", None),
                (base + "/notes", "", base + "/login", None),           # another handler's, or nobody's
                (base + "/notes", "", base + "/notes2", None)):
            self.assertEqual(links._behind(target(1, url=url, path=path), where), expected, (url, path, where))

    def test_a_redirect_out_of_the_handlers_path_is_no_page(self):
        url = "https://homelab.example.ts.net/notes"
        self.assertFalse(self.page({"/": (302, {"Location": "/login"}, b""), "/login": LOGIN}, url=url))
        self.assertTrue(self.page({"/": (302, {"Location": "/notes/login"}, b""), "/login": LOGIN}, url=url))
        home = "https://homelab.example.ts.net"
        every = {path: LOGIN for path in ("/login", "/%2e%2e/login", "/../login", "//login", "/a/../login")}
        for to in ("/notes/%2e%2e/login", home + "/notes/%2E%2E/login", home + "/notes/../login", "%2e%2e/login",
                   "/notes/a/%2e%2e/../../login", "/notes\\..\\login", "/\\other.example/notes/login",
                   "///other.example/notes/login", home + ":0/notes/login"):
            self.assertFalse(self.page(dict(every, **{"/": (302, {"Location": to}, b"")}), url=url), to)
        for to in ("/notes/a/%2e%2e/login", home + "/notes/./login", home + ":443/notes/login", "/notes/a/../login"):
            self.assertTrue(self.page({"/": (302, {"Location": to}, b""), "/login": LOGIN}, url=url), to)

    def test_the_next_step_starts_from_the_address_a_browser_is_at(self):
        url = "https://homelab.example.ts.net/notes"
        answers = {"/": (302, {"Location": url + "/a/%2e%2e/one"}, b""), "/one": (302, {"Location": "login"}, b""),
                   "/login": LOGIN}
        self.assertTrue(self.page(answers, url=url))

    def test_localhost_is_connected_to_by_number(self):
        app = AppServer(self, {"/": LOGIN})
        with mock.patch.object(socket, "create_connection", wraps=socket.create_connection) as connect:
            self.assertTrue(links.page_at(target(app.port, host="localhost")))
            links.page_at(target(free_port(), host="localhost"))
        self.assertLessEqual({call.args[0][0] for call in connect.call_args_list}, {"127.0.0.1", "::1"})

    def test_no_answer(self):
        self.assertIsNone(links.page_at(target(free_port())))
        for said in (b"", b"SSH-2.0-OpenSSH\r\n\r\n", b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n",
                     b"HTTP/1.1 abc\r\n\r\n"):
            port = raw_server(self, lambda conn, said=said: (conn.recv(4096), conn.sendall(said)))
            self.assertIsNone(links.page_at(target(port)), said)

    def test_a_hanging_or_dripping_port_ends_in_time(self):
        gone = threading.Event()
        self.addCleanup(gone.set)

        def drip(conn):
            conn.sendall(b"HTTP/1.1 200 OK\r\n")
            while not gone.wait(0.05):
                conn.sendall(b"X: y\r\n")

        for talk in (lambda conn: gone.wait(30), drip):
            port = raw_server(self, talk)
            for scheme in ("http", "https+insecure"):
                began = time.monotonic()
                self.assertIsNone(links.page_at(target(port, scheme=scheme), timeout=0.4))
                self.assertLess(time.monotonic() - began, 3)

    def test_little_is_read_of_an_endless_answer(self):
        sent = []

        def flood(start):
            def talk(conn):
                conn.recv(4096)
                conn.sendall(start)
                conn.settimeout(5)
                while True:
                    sent.append(conn.send(b"a" * 1024))
            return talk

        took = []
        real = socket.socket.recv

        class Counted(socket.socket):
            def recv(self, size):
                data = real(self, size)
                took.append(len(data))
                return data

        def counted(address, timeout):
            sock = Counted(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(address)
            return sock

        for start, expected in ((b"HTTP/1.1 200 OK\r\nX-Long: ", None),                           # headers
                                (b"HTTP/1.1 403 No\r\nContent-Type: text/html\r\n\r\n", False)):   # body
            took.clear()
            port = raw_server(self, flood(start))
            with mock.patch.object(socket, "create_connection", counted):
                self.assertIs(links.page_at(target(port)), expected)
            self.assertLessEqual(sum(took), links.READ_MAX)

    def test_a_whole_answer_is_not_waited_for_any_longer(self):
        gone = threading.Event()
        self.addCleanup(gone.set)
        form = b'<input type="password">'
        for body, expected in ((form, True), (b"No", False)):
            said = b"HTTP/1.1 401 No\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
            port = raw_server(self, lambda conn, said=said: (conn.recv(4096), conn.sendall(said), gone.wait(30)))
            began = time.monotonic()
            self.assertIs(links.page_at(target(port)), expected)
            self.assertLess(time.monotonic() - began, 2)

    def test_an_early_hint_before_the_answer(self):
        port = raw_server(self, lambda conn: (conn.recv(4096), conn.sendall(
            b"HTTP/1.1 103 Early Hints\r\nLink: </a.css>\r\n\r\nHTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n")))
        self.assertTrue(links.page_at(target(port)))

    def test_nothing_of_an_answer_is_logged(self):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.page({"/": (302, {"Location": "https://[secret-token"}, b"secret-token")})
            with mock.patch.object(links, "_ask", side_effect=RuntimeError("secret-token")):
                self.assertIsNone(links.page_at(target(1)))
        self.assertNotIn("secret-token", said.getvalue())

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
    def test_an_app_with_its_own_certificate(self):
        tmp = tempfile.mkdtemp(prefix="nadi-cert-")
        self.addCleanup(shutil.rmtree, tmp, True)
        cert, key = os.path.join(tmp, "cert.pem"), os.path.join(tmp, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", key,
                        "-out", cert, "-subj", "/CN=homelab"], check=True, capture_output=True, timeout=60)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        app = AppServer(self, {"/": (302, {"Location": "/login"}, b""), "/login": LOGIN}, context)
        self.assertTrue(links.page_at(target(app.port, scheme="https+insecure")))
        self.assertIsNone(links.page_at(target(app.port, scheme="https")))      # Serve refuses it as well
        self.assertIsNone(links.page_at(target(app.port)))                      # plain http to an https port


class CheckTests(unittest.TestCase):
    """Links.check: many links, the good ones kept for a few looks."""

    def setUp(self):
        self.addCleanup(setattr, links, "page_at", links.page_at)
        self.says = {}
        links.page_at = lambda t: self.says.get(t.url)
        self.links = links.Links(config.check_watch({"open": {}}), own_port=10800)
        self.a = target(8420, "https://homelab.example.ts.net:8420/")
        self.b = target(8420, "http://homelab.example.ts.net:8421/")

    def test_a_good_link_survives_two_misses(self):
        for miss in (None, False):
            self.says[self.a.url] = True
            self.assertEqual(self.links.check([self.a]), {8420: self.a.link})
            self.says[self.a.url] = miss
            self.assertIn(8420, self.links.check([self.a]))
            self.assertIn(8420, self.links.check([self.a]))
            self.assertEqual(self.links.check([self.a]), {})
            self.assertEqual(self.links.check([self.a]), {})

    def test_one_good_look_starts_the_count_again(self):
        for says in (True, None, None, True, None, None):
            self.says[self.a.url] = says
            self.assertIn(8420, self.links.check([self.a]))

    def test_a_port_that_never_had_a_page_gets_no_link(self):
        self.assertEqual(self.links.check([self.a]), {})
        self.assertTrue(self.links.waiting)             # no answer yet: worth an early look
        self.says[self.a.url] = False
        self.assertEqual(self.links.check([self.a]), {})
        self.assertFalse(self.links.waiting)

    def test_the_next_best_handler_of_a_port_when_the_best_has_no_page(self):
        self.says = {self.a.url: False, self.b.url: True}
        self.assertEqual(self.links.check([self.a, self.b]), {8420: self.b.link})

    def test_a_link_serve_dropped_is_gone_at_once(self):
        self.says[self.a.url] = True
        self.links.check([self.a])
        self.assertEqual(self.links.check([]), {})
        self.says[self.a.url] = None
        self.assertEqual(self.links.check([self.a]), {})

    def test_a_hanging_port_holds_up_no_other_check(self):
        go = threading.Event()
        others = [target(9000 + n, "https://homelab.example.ts.net:%d/" % (9000 + n)) for n in range(12)]
        done = []

        def page_at(t):
            if t == self.a:
                return go.wait(10)
            done.append(t)
            if len(done) == len(others):
                go.set()                        # only when all the others got through beside it
            return True

        links.page_at = page_at
        self.assertEqual(len(self.links.check([self.a] + others)), 13)

    def test_no_more_than_the_limit(self):
        asked = []
        links.page_at = lambda t: asked.append(t) or True
        many = [target(2000 + n, "https://homelab.example.ts.net:%d/" % (2000 + n)) for n in range(100)]
        self.assertEqual(len(self.links.check(many)), links.TARGETS_MAX)
        self.assertEqual(len(asked), links.TARGETS_MAX)


class SiblingTests(unittest.TestCase):
    """A service whose own port has no page, and the other ports of its container."""

    def make(self, pages, kin):
        watch = config.check_watch({"open": {}, "services": [
            {"key": "garden", "label": "Garden", "scope": "probe", "url": "http://127.0.0.1:8888/health"},
            {"key": "recipes", "label": "Recipes", "scope": "user", "unit": "recipes.service"}]})
        made = links.Links(watch, siblings=lambda port: kin.get(port, ()))
        made.refresh({p: link("https://homelab.example.ts.net:%d/" % p) for p in pages}, {8888: "recipes"})
        return [(made.for_service({"key": key, "scope": scope}) or {}).get("url")
                for key, scope in (("garden", "probe"), ("recipes", "user"))]

    def test_the_one_sibling_with_a_page(self):
        url = "https://homelab.example.ts.net:9999/"
        self.assertEqual(self.make([9999], {8888: [9999, 9998]}), [url, url])

    def test_its_own_page_comes_first(self):
        url = "https://homelab.example.ts.net:8888/"
        self.assertEqual(self.make([8888, 9999], {8888: [9999]}), [url, url])

    def test_two_siblings_with_a_page_decide_nothing(self):
        self.assertEqual(self.make([9998, 9999], {8888: [9999, 9998]}), [None, None])

    def test_a_port_that_is_no_sibling_is_never_taken(self):
        self.assertEqual(self.make([9999], {}), [None, None])
        self.assertEqual(self.make([7000], {8888: [9999]}), [None, None])


class TwoPortsTests(unittest.TestCase):
    """One container with two ports, its JSON API and its web page, through the App."""

    def setUp(self):
        for name in ("systemctl_show", "probe", "run"):
            self.addCleanup(setattr, slow, name, getattr(slow, name))
        slow.probe = lambda url, expect, timeout=3: True
        slow.systemctl_show = lambda units, user: {}
        apps = [AppServer(self, {}), AppServer(self, {})]
        self.api, self.web = sorted(apps, key=lambda app: app.port)     # the API has the lower port, so it is first
        self.api.routes.update({"/health": (200, JSON, b"{}")})
        self.web.routes.update({"/": (307, {"Location": "/login?returnTo=%2F"}, b""),
                                "/login?returnTo=%2F": LOGIN})
        ports = (self.api.port, self.web.port)
        self.serve = {"TCP": {str(p): {"HTTPS": True} for p in ports},
                      "Web": {"%s:%d" % (HOST, p): {"Handlers": {"/": {"Proxy": "http://127.0.0.1:%d" % p}}}
                              for p in ports}}
        slow.run = lambda argv, timeout: ((0, json.dumps(self.serve), "") if argv[:2] == ["tailscale", "serve"]
                                          else None)
        self.page = link("https://%s:%d/" % (HOST, self.web.port))

    def make(self, **service):
        raw = {"services": [dict({"key": "garden", "label": "Garden", "scope": "probe",
                                  "url": "http://127.0.0.1:%d/health" % self.api.port}, **service)],
               "open": {}, "containers": {}}
        self.root_path = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        settings = config.Settings(["127.0.0.1"], 10800, "/nonexistent", "/nonexistent", self.root_path, set())
        app = app_module.App(settings, config.check_watch(raw), store, Root(self.root_path))
        app.net.ip_lookup = lambda name: "192.168.1.20"
        return app

    def write(self, ports=None, state="running", ago=0.0):
        now = time.time() - ago
        ports = [self.api.port, self.web.port] if ports is None else ports
        write(self.root_path, containers.FILE, json.dumps({"version": 1, "ts": now, "docker": "ok", "containers": [
            {"id": "%064x" % 1, "name": "garden", "image": "garden:1", "state": state, "health": None,
             "created": now - 9000, "started": now - 9000, "finished": None, "restarts": 0,
             "policy": "unless-stopped", "ports": ports}]}))

    def opens(self, app):
        snap = json.loads(app.snapshot_json())
        return snap["services"][0]["open"], [c["open"] for c in snap["containers"]["items"]]

    def test_both_get_the_page_and_not_the_api(self):
        app = self.make()
        app._task_services()
        self.write()
        app._task_doors()
        app._task_open()
        self.assertEqual(self.opens(app), (self.page, [self.page]))

    def test_the_containers_may_be_read_after_the_links(self):
        app = self.make()
        app._task_services()
        app._task_open()
        self.assertEqual(self.opens(app), (None, []))
        self.write()
        app._task_doors()
        self.assertEqual(self.opens(app)[1], [self.page])           # the container at once
        app._task_services()
        self.assertEqual(self.opens(app)[0], self.page)             # the service at its next 30 second check

    def test_a_container_in_the_middle_of_a_restart_keeps_the_links(self):
        app = self.make()
        self.write(ago=30)
        app._task_doors()
        app._task_open()
        self.write(ports=[], state="exited")
        app._task_doors()
        app._task_services()
        self.assertEqual(self.opens(app), (self.page, [self.page]))

    def test_the_settings_win_and_are_never_checked(self):
        app = self.make(open="http://100.64.0.10:%d/" % self.api.port)
        self.write()
        app._task_doors()
        for _look in range(4):
            app._task_open()
        self.assertEqual(self.opens(app), ({"url": "http://100.64.0.10:%d/" % self.api.port, "from": "settings",
                                            "public": None}, [self.page]))

    def test_no_page_anywhere_gives_no_link(self):
        self.web.routes["/login?returnTo=%2F"] = (500, HTML, b"")
        app = self.make()
        self.write()
        app._task_doors()
        self.assertEqual(app._task_open(), links.SOON_S)            # just started: it looks again soon
        self.assertEqual(self.opens(app), (None, [None]))
        app.started_mono -= links.LOOK_S
        self.assertIsNone(app._task_open())

    def test_the_links_have_a_thread_of_their_own(self):
        app = self.make()
        app._task_services = app._task_doors = app._task_net = app._task_tailscale = app._task_jobs = lambda: None
        app._task_updates = app._task_outlook = app._task_folders = lambda: None
        looked, go = threading.Event(), threading.Event()
        names = []

        def hang():
            names.append((threading.current_thread().name, app.slow_ready.is_set()))
            looked.set()
            go.wait(10)

        app._task_open = hang
        self.addCleanup(go.set)
        self.addCleanup(app.shutdown)
        app.start()
        self.assertTrue(looked.wait(10))
        self.assertEqual(names, [("nadi-open", True)])


if __name__ == "__main__":
    unittest.main()
