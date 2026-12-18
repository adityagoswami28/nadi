"""Open links (links.py, API.md "Open") and tracing a port to its service (collect.port_services)."""

import json
import os
import shutil
import tempfile
import unittest

from nadi import app as app_module
from nadi import collect, config, links, slow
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


class ParseTests(unittest.TestCase):
    def test_todays_format(self):
        ports = links.parse_serve(SERVE, own_port=10800)
        self.assertEqual(ports, {
            3000: link("https://homelab.example.ts.net/"),
            8443: link("https://homelab.example.ts.net:8443/"),
            8420: link("http://homelab.example.ts.net:8420/"),
            7000: link("https://homelab.example.ts.net:9001/"),         # https before http for one port
            7100: link("https://homelab.example.ts.net:9003/notes"),    # the handler's own path
        })

    def test_nadis_own_entry_is_never_offered(self):
        self.assertNotIn(10800, links.parse_serve(SERVE, own_port=10800))
        self.assertIn(10800, links.parse_serve(SERVE, own_port=None))

    def test_https_is_preferred_whatever_the_order(self):
        data = {"TCP": {"80": {"HTTP": True}, "8443": {"HTTPS": True}},
                "Web": {HOST + ":80": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8420"}}},
                        HOST + ":8443": {"Handlers": {"/app": {"Proxy": "http://127.0.0.1:8420"}}}}}
        self.assertEqual(links.parse_serve(data), {8420: link("https://homelab.example.ts.net:8443/app")})
        data["TCP"]["8443"] = {"HTTP": True}
        self.assertEqual(links.parse_serve(data), {8420: link("http://homelab.example.ts.net/")})   # "/" first

    def test_funnel_is_public(self):
        data = {"TCP": {"443": {"HTTPS": True}},
                "Web": {HOST + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8420"}}}},
                "AllowFunnel": {HOST + ":443": True}}
        self.assertEqual(links.parse_serve(data), {8420: link("https://homelab.example.ts.net/", public=True)})

    def test_a_foreground_serve_counts_too(self):
        data = {"Foreground": {"session-1": {
            "TCP": {"8443": {"HTTPS": True}},
            "Web": {HOST + ":8443": {"Handlers": {"/": {"Proxy": "http://localhost:8420"}}}}}}}
        self.assertEqual(links.parse_serve(data), {8420: link("https://homelab.example.ts.net:8443/")})

    def test_what_is_not_a_local_web_page_is_left_out(self):
        for proxy in ("http://100.64.0.10:8420", "http://192.168.1.20:8420", "https://100.64.0.10:8420",
                      "https+insecure://192.168.1.20:8420", "tcp://127.0.0.1:8420", "localhost:8420", "8420",
                      "http://user:pw@127.0.0.1:8420", "https://user:pw@127.0.0.1:8420", "http://127.0.0.1:99999",
                      "https+insecure://127.0.0.1:0", "ftp://127.0.0.1:8420", "https+other://127.0.0.1:8420",
                      8420, None):
            data = {"TCP": {"443": {"HTTPS": True}},
                    "Web": {HOST + ":443": {"Handlers": {"/": {"Proxy": proxy}}}}}
            self.assertEqual(links.parse_serve(data), {}, proxy)

    def test_an_app_that_serves_https_itself_counts_too(self):
        for proxy, port in (("https://127.0.0.1:8420", 8420), ("https://localhost:8420/", 8420),
                            ("https+insecure://127.0.0.1:8420", 8420), ("https+insecure://localhost:9443/x", 9443),
                            ("https://127.0.0.1", 443), ("https+insecure://localhost", 443),
                            ("http://127.0.0.1", 80)):
            data = {"TCP": {"8443": {"HTTPS": True}},
                    "Web": {HOST + ":8443": {"Handlers": {"/": {"Proxy": proxy}}}}}
            self.assertEqual(links.parse_serve(data), {port: link("https://homelab.example.ts.net:8443/")}, proxy)
            self.assertEqual(links.local_port(proxy), port, proxy)

    def test_odd_names_ports_and_paths_are_left_out(self):
        for hostport, path in (("svc:recipes:443", "/"), (HOST + ":0", "/"), (HOST + ":x", "/"),
                               ("bad host:443", "/"), (HOST + ":443", "/a b"), (HOST + ":443", "/<script>"),
                               (HOST + ":443", "no-slash"), (HOST, "/")):
            data = {"TCP": {"443": {"HTTPS": True}, "0": {"HTTPS": True}, "x": {"HTTPS": True}},
                    "Web": {hostport: {"Handlers": {path: {"Proxy": "http://127.0.0.1:8420"}}}}}
            self.assertEqual(links.parse_serve(data), {}, (hostport, path))

    def test_a_port_serve_does_not_say_how_to_reach_is_left_out(self):
        data = {"TCP": {"443": {"TCPForward": "127.0.0.1:22"}},
                "Web": {HOST + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8420"}}}}}
        self.assertEqual(links.parse_serve(data), {})

    def test_empty_and_unknown_keys(self):
        self.assertEqual(links.parse_serve({}), {})
        self.assertEqual(links.parse_serve(None), {})
        data = json.loads(json.dumps(SERVE))
        data["SomethingNew"] = {"x": [1, 2]}
        data["Web"][HOST + ":443"]["Extra"] = "fine"
        self.assertEqual(len(links.parse_serve(data)), 6)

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
        self.assertEqual(len(links.read_serve(10800)), 5)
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
            self.assertEqual(links.read_serve(10800), {})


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
        made.refresh(links.parse_serve(SERVE, 10800), {3000: "recipes", 8420: "auto.garden", 9999: "recipes"})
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


if __name__ == "__main__":
    unittest.main()
