import gzip
import http.client
import json
import os
import shutil
import socket
import tempfile
import time
import unittest

from nadi import server
from nadi.app import Hub
from nadi.config import Settings

SNAPSHOT = {"ts": 1797222662.1, "version": "test", "verdict": {"level": "ok"}, "padding": "x" * 2000}
SECRET = "TOP-SECRET-DO-NOT-SERVE"


class FakeApp:
    """Stands in for the real App: fixed answers, a real Hub."""

    def __init__(self, limit=12):
        self.hub = Hub(limit)
        self.asked = []

    def snapshot_json(self):
        return json.dumps(SNAPSHOT).encode()

    def health_json(self):
        return b'{"ok":true,"ts":1.0,"version":"test"}'

    def history_json(self, name):
        self.asked.append(name)
        return json.dumps({"range": name, "step_s": 1, "t": [], "series": {}}).encode()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_web(tmp):
    web = os.path.join(tmp, "web")
    os.makedirs(os.path.join(web, "sub"))
    os.makedirs(os.path.join(web, ".hidden"))
    files = {
        "index.html": "<!doctype html><title>Nadi</title>" + "<p>pulse</p>" * 100,
        "app.js": "console.log('nadi');" * 50,
        "style.css": "body{margin:0}",
        "small.txt": "hi",
        "site.webmanifest": "{}",
        "icon.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
        "data.bin": "raw",
        "sub/index.html": "<p>sub</p>",
        ".env": SECRET,
        ".hidden/file.txt": SECRET,
    }
    for name, text in files.items():
        with open(os.path.join(web, name), "w") as fh:
            fh.write(text)
    with open(os.path.join(web, "pixel.png"), "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n")
    with open(os.path.join(web, "font.woff2"), "wb") as fh:
        fh.write(b"wOF2")
    with open(os.path.join(tmp, "secret.txt"), "w") as fh:      # beside the web folder, not in it
        fh.write(SECRET)
    os.symlink(os.path.join(tmp, "secret.txt"), os.path.join(web, "leak.txt"))
    os.symlink(os.path.join(web, ".env"), os.path.join(web, "env.txt"))
    return web


class ServerCase(unittest.TestCase):
    limit = 12

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.web = make_web(self.tmp)
        self.port = free_port()
        self.app = FakeApp(self.limit)
        settings = Settings(["127.0.0.1"], self.port, self.web, self.tmp, "/", {"127.0.0.1", "localhost",
                            "100.64.0.10", "homelab", "homelab.example.ts.net"})
        self.listener = server.Listener(self.app, settings)
        self.listener.start()
        self.addCleanup(self.listener.stop)
        self.addCleanup(self.app.hub.close)
        self.assertTrue(server.wait_for_port("127.0.0.1", self.port))

    def get(self, path, method="GET", headers=None, host="127.0.0.1"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        hdrs = {"Host": host} if host is not None else {}
        hdrs.update(headers or {})
        conn.request(method, path, headers=hdrs)
        resp = conn.getresponse()
        body = resp.read()
        return resp, body

    def assert_security_headers(self, resp):
        self.assertEqual(
            resp.getheader("Content-Security-Policy"),
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(resp.getheader("Referrer-Policy"), "no-referrer")


class StaticTests(ServerCase):
    def test_index(self):
        resp, body = self.get("/")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(resp.getheader("Cache-Control"), "no-cache")
        self.assertTrue(resp.getheader("ETag").startswith('"'))
        self.assertIn(b"<title>Nadi</title>", body)
        self.assert_security_headers(resp)
        self.assertEqual(resp.getheader("Server"), "Nadi")
        same, body2 = self.get("/index.html")
        self.assertEqual(body2, body)
        sub, body3 = self.get("/sub/")
        self.assertEqual(body3, b"<p>sub</p>")

    def test_mime_types(self):
        expect = {
            "/app.js": "text/javascript; charset=utf-8",
            "/style.css": "text/css; charset=utf-8",
            "/small.txt": "text/plain; charset=utf-8",
            "/site.webmanifest": "application/manifest+json; charset=utf-8",
            "/icon.svg": "image/svg+xml",
            "/pixel.png": "image/png",
            "/font.woff2": "font/woff2",
            "/data.bin": "application/octet-stream",
        }
        for path, ctype in expect.items():
            resp, _body = self.get(path)
            self.assertEqual((resp.status, resp.getheader("Content-Type")), (200, ctype), path)

    def test_304_when_unchanged(self):
        resp, _ = self.get("/app.js")
        etag = resp.getheader("ETag")
        again, body = self.get("/app.js", headers={"If-None-Match": etag})
        self.assertEqual(again.status, 304)
        self.assertEqual(body, b"")
        self.assertEqual(again.getheader("ETag"), etag)
        self.assert_security_headers(again)
        weak, _ = self.get("/app.js", headers={"If-None-Match": 'W/"nope", W/' + etag})
        self.assertEqual(weak.status, 304)
        other, _ = self.get("/app.js", headers={"If-None-Match": '"something-else"'})
        self.assertEqual(other.status, 200)
        # The file changes: the old tag no longer matches.
        with open(os.path.join(self.web, "app.js"), "w") as fh:
            fh.write("changed();" * 80)
        os.utime(os.path.join(self.web, "app.js"), (time.time() + 5, time.time() + 5))
        changed, body = self.get("/app.js", headers={"If-None-Match": etag})
        self.assertEqual(changed.status, 200)
        self.assertTrue(body.startswith(b"changed();"))

    def test_gzip_for_text_when_accepted(self):
        plain, raw = self.get("/index.html")
        self.assertIsNone(plain.getheader("Content-Encoding"))
        self.assertEqual(plain.getheader("Vary"), "Accept-Encoding")
        packed, body = self.get("/index.html", headers={"Accept-Encoding": "br, gzip"})
        self.assertEqual(packed.getheader("Content-Encoding"), "gzip")
        self.assertEqual(gzip.decompress(body), raw)
        self.assertLess(len(body), len(raw))
        self.assertNotEqual(packed.getheader("ETag"), plain.getheader("ETag"))
        cached, body2 = self.get("/index.html", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(body2, body)
        not_modified, _ = self.get("/index.html", headers={"Accept-Encoding": "gzip",
                                                           "If-None-Match": packed.getheader("ETag")})
        self.assertEqual(not_modified.status, 304)
        # Not for tiny files, images, or a client that says no.
        for path, headers in (("/small.txt", {"Accept-Encoding": "gzip"}),
                              ("/pixel.png", {"Accept-Encoding": "gzip"}),
                              ("/index.html", {"Accept-Encoding": "gzip;q=0"})):
            resp, _ = self.get(path, headers=headers)
            self.assertIsNone(resp.getheader("Content-Encoding"), path)

    def test_gzip_cache_follows_the_file(self):
        _, first = self.get("/app.js", headers={"Accept-Encoding": "gzip"})
        with open(os.path.join(self.web, "app.js"), "w") as fh:
            fh.write("fresh();" * 100)
        os.utime(os.path.join(self.web, "app.js"), (time.time() + 5, time.time() + 5))
        _, second = self.get("/app.js", headers={"Accept-Encoding": "gzip"})
        self.assertTrue(gzip.decompress(second).startswith(b"fresh();"))
        self.assertNotEqual(first, second)

    def test_head(self):
        resp, body = self.get("/index.html", method="HEAD")
        self.assertEqual(resp.status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(int(resp.getheader("Content-Length")), os.path.getsize(os.path.join(self.web, "index.html")))
        self.assert_security_headers(resp)

    def test_nothing_outside_the_web_folder(self):
        attempts = [
            "/../secret.txt", "/sub/../../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt",
            "/%2e%2e%2fsecret.txt", "/sub/%2e%2e/%2e%2e/secret.txt", "/....//secret.txt",
            "/..\\secret.txt", "/sub\\..\\..\\secret.txt", "/%5c..%5csecret.txt",
            "/leak.txt",                     # a symlink that points outside
            "/env.txt",                      # a symlink to a dotfile inside
            "/.env", "/.hidden/file.txt", "/.hidden/", "/sub/.", "/%2eenv",
            "/secret.txt%00.html", "/%00", "//etc/passwd", "/etc/passwd", "/%252e%252e/secret.txt",
            "/nope.html", "/sub/nope", "/index.html/extra",
        ]
        for path in attempts:
            resp, body = self.get(path)
            self.assertEqual(resp.status, 404, path)
            self.assertNotIn(SECRET.encode(), body, path)
            self.assert_security_headers(resp)

    def test_resolve_static_directly(self):
        self.assertEqual(server.resolve_static(self.web, "/"), os.path.realpath(os.path.join(self.web, "index.html")))
        self.assertEqual(server.resolve_static(self.web, "/app.js"), os.path.realpath(os.path.join(self.web, "app.js")))
        self.assertIsNone(server.resolve_static(self.web, "/../secret.txt"))
        self.assertIsNone(server.resolve_static(self.web, "/leak.txt"))
        self.assertIsNone(server.resolve_static(self.web, "/.env"))
        self.assertIsNone(server.resolve_static(self.web, "/%ff"))
        self.assertIsNone(server.resolve_static(os.path.join(self.tmp, "missing"), "/"))


class GuardTests(ServerCase):
    def test_host_allowlist(self):
        good = ["127.0.0.1", "127.0.0.1:%d" % self.port, "localhost", "localhost:10800", "100.64.0.10:10800",
                "homelab", "HOMELAB:10800", "homelab.example.ts.net", "homelab.example.ts.net.:10800"]
        for host in good:
            for path in ("/", "/api/health"):
                resp, _ = self.get(path, host=host)
                self.assertEqual(resp.status, 200, host)
        bad = ["evil.example", "evil.example:10800", "127.0.0.1.evil.example", "homelab.evil.example",
               "192.168.1.20", "192.168.1.20:10800", "localhost:abc", "localhost:1:2", "[::1]:10800", ""]
        for host in bad:
            for path in ("/", "/api/now", "/api/stream", "/api/history?range=1h"):
                resp, body = self.get(path, host=host)
                self.assertEqual(resp.status, 403, (host, path))
                self.assertEqual(body, b"Forbidden\n")
                self.assert_security_headers(resp)

    def test_no_host_header_is_refused(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(b"GET /api/now HTTP/1.0\r\n\r\n")
            data = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                data += chunk
        self.assertTrue(data.startswith(b"HTTP/1.1 403"), data[:40])

    def test_only_get_and_head(self):
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "PROPFIND"):
            for path in ("/", "/api/now", "/api/stream", "/index.html"):
                resp, body = self.get(path, method=method)
                self.assertEqual(resp.status, 405, (method, path))
                self.assertEqual(resp.getheader("Allow"), "GET, HEAD")
                self.assert_security_headers(resp)

    def test_a_post_body_is_never_read_as_a_request(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/now", body=b"GET /.env HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                     headers={"Host": "127.0.0.1"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 405)
        self.assertEqual(resp.getheader("Connection"), "close")

    def raw(self, request):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(request)
            data = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    return data
                data += chunk

    def test_garbage_request_line(self):
        # Not even HTTP/1: the answer is the old headerless kind, a bare "Bad Request".
        self.assertEqual(self.raw(b"NONSENSE\r\n\r\n"), b"Bad Request\n")
        self.assertEqual(self.raw(b"GET /.env NOTHTTP/1.1\r\n\r\n"), b"Bad Request\n")

    def test_a_target_that_is_not_an_address_gets_a_400_not_silence(self):
        data = self.raw(b"GET http://[::1/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")    # used to get no answer at all
        self.assertTrue(data.startswith(b"HTTP/1.1 400"), data[:60])
        self.assertTrue(data.endswith(b"Bad Request\n"))
        data = self.raw(b"HEAD http://[::1/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertTrue(data.startswith(b"HTTP/1.1 400"), data[:60])
        self.assertTrue(data.endswith(b"\r\n\r\n"))                    # HEAD: no body
        self.assertEqual(self.get("/api/health")[0].status, 200)        # and the server lives on

    def test_overlong_request_line(self):
        data = self.raw(b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.assertTrue(data.startswith(b"HTTP/1.1 414"), data[:40])
        self.assertIn(b"X-Content-Type-Options: nosniff", data)
        self.assertIn(b"Content-Security-Policy: default-src 'self'", data)


class ApiTests(ServerCase):
    def test_now(self):
        resp, body = self.get("/api/now")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertEqual(json.loads(body), SNAPSHOT)
        self.assert_security_headers(resp)
        packed, body = self.get("/api/now", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(packed.getheader("Content-Encoding"), "gzip")
        self.assertEqual(json.loads(gzip.decompress(body)), SNAPSHOT)
        head, body = self.get("/api/now", method="HEAD")
        self.assertEqual((head.status, body), (200, b""))

    def test_health(self):
        resp, body = self.get("/api/health")
        self.assertEqual(json.loads(body), {"ok": True, "ts": 1.0, "version": "test"})

    def test_history_range_is_checked_against_the_list(self):
        for name in ("live", "1h", "24h", "7d", "30d"):
            resp, body = self.get("/api/history?range=" + name)
            self.assertEqual(resp.status, 200)
            self.assertEqual(json.loads(body)["range"], name)
        resp, body = self.get("/api/history")
        self.assertEqual(json.loads(body)["range"], "1h")
        for bad in ("2h", "", "LIVE", "24h;ls", "../../etc/passwd", "1h%00", "$(reboot)"):
            resp, body = self.get("/api/history?range=" + bad)
            self.assertEqual(resp.status, 400, bad)
            self.assertIn("range must be one of", json.loads(body)["error"])
        self.assertEqual(set(self.app.asked), {"live", "1h", "24h", "7d", "30d"})

    def test_a_bug_gives_a_plain_500_and_the_server_lives_on(self):
        def boom():
            raise RuntimeError("secret detail that must not be shown")
        self.app.snapshot_json = boom
        resp, body = self.get("/api/now")
        self.assertEqual((resp.status, body), (500, b"Internal Server Error\n"))
        self.assert_security_headers(resp)
        resp, _ = self.get("/api/health")
        self.assertEqual(resp.status, 200)

    def test_unknown_api_path(self):
        for path in ("/api", "/api/", "/api/nope", "/api/now/extra"):
            resp, body = self.get(path)
            self.assertEqual(resp.status, 404, path)
            self.assertEqual(json.loads(body), {"error": "not found"})

    def test_keep_alive_serves_several_requests(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        for path in ("/api/health", "/", "/api/now", "/nope"):
            conn.request("GET", path, headers={"Host": "localhost"})
            resp = conn.getresponse()
            resp.read()
        self.assertEqual(resp.status, 404)


def read_event(resp):
    """Read one server-sent event (or comment) from an open response."""
    lines = []
    while True:
        line = resp.fp.readline()
        if not line:
            return None
        line = line.decode("utf-8").rstrip("\n")
        if line == "":
            if lines:
                return lines
            continue
        lines.append(line)


class StreamTests(ServerCase):
    limit = 2

    def open_stream(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/api/stream", headers={"Host": "127.0.0.1", "Accept": "text/event-stream"})
        return conn, conn.getresponse()

    def wait_clients(self, n):
        end = time.time() + 5
        while time.time() < end and self.app.hub.clients != n:
            time.sleep(0.02)
        self.assertEqual(self.app.hub.clients, n)

    def test_first_event_is_a_snapshot_then_ticks(self):
        conn, resp = self.open_stream()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "text/event-stream; charset=utf-8")
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")
        self.assertEqual(resp.getheader("X-Accel-Buffering"), "no")
        self.assert_security_headers(resp)
        self.assertEqual(read_event(resp), ["retry: 3000"])
        first = read_event(resp)
        self.assertEqual(first[0], "event: snapshot")
        self.assertTrue(first[1].startswith("data: "))
        self.assertEqual(json.loads(first[1][6:]), SNAPSHOT)

        self.wait_clients(1)
        self.app.hub.publish("tick", b'{"ts":2}')
        self.assertEqual(read_event(resp), ["event: tick", 'data: {"ts":2}'])
        self.app.hub.publish("tick", b'{"ts":3}')
        self.app.hub.publish("snapshot", b'{"ts":3,"full":true}')
        self.assertEqual(read_event(resp), ["event: tick", 'data: {"ts":3}'])
        self.assertEqual(read_event(resp), ["event: snapshot", 'data: {"ts":3,"full":true}'])

    def test_ping_comment_when_quiet(self):
        old = server.PING_EVERY_S
        server.PING_EVERY_S = 0.2
        self.addCleanup(setattr, server, "PING_EVERY_S", old)
        conn, resp = self.open_stream()
        read_event(resp)
        read_event(resp)
        self.assertEqual(read_event(resp), [": ping"])

    def test_cap_on_open_streams_and_cleanup(self):
        a_conn, a = self.open_stream()
        b_conn, b = self.open_stream()
        self.wait_clients(2)
        conn, third = self.open_stream()
        self.assertEqual(third.status, 503)
        self.assertEqual(third.getheader("Retry-After"), "5")
        third.read()
        # One client leaves: its slot comes back once the server notices the broken pipe.
        a.close()
        a_conn.close()
        end = time.time() + 5
        while time.time() < end and self.app.hub.clients != 1:
            self.app.hub.publish("tick", b'{"ts":9}')
            time.sleep(0.05)
        self.assertEqual(self.app.hub.clients, 1)
        conn, fourth = self.open_stream()
        self.assertEqual(fourth.status, 200)

    def test_a_client_that_stops_reading_frees_its_stream(self):
        # A phone that froze the page, a laptop that went to sleep: the connection is still
        # there but nobody reads. Once the buffers are full the write times out and the place is freed.
        self.addCleanup(setattr, server, "STREAM_TIMEOUT_S", server.STREAM_TIMEOUT_S)
        server.STREAM_TIMEOUT_S = 1
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"GET /api/stream HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.wait_clients(1)
        filler = b"x" * 200000
        end = time.time() + 20
        while time.time() < end and self.app.hub.clients:
            self.app.hub.publish("tick", filler)
            time.sleep(0.05)
        self.assertEqual(self.app.hub.clients, 0)
        conn, resp = self.open_stream()                       # and the place can be taken again
        self.assertEqual(resp.status, 200)

    def test_head_does_not_hold_a_stream(self):
        resp, body = self.get("/api/stream", method="HEAD")
        self.assertEqual((resp.status, body), (200, b""))
        self.assertEqual(resp.getheader("Content-Type"), "text/event-stream; charset=utf-8")
        self.assertEqual(self.app.hub.clients, 0)

    def test_streams_end_when_nadi_stops(self):
        conn, resp = self.open_stream()
        read_event(resp)
        read_event(resp)
        self.wait_clients(1)
        self.app.hub.close()
        self.assertIsNone(read_event(resp))
        self.wait_clients(0)


class ListenerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.web = make_web(self.tmp)
        self.app = FakeApp()

    def start(self, bind, port):
        settings = Settings(bind, port, self.web, self.tmp, "/", {"127.0.0.1"})
        listener = server.Listener(self.app, settings)
        listener.RETRY_S = 0.2
        listener.start()
        self.addCleanup(listener.stop)
        return listener

    def fetch(self, port):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/api/health", headers={"Host": "127.0.0.1"})
        return conn.getresponse().status

    def test_an_address_that_is_not_there_does_not_stop_the_others(self):
        port = free_port()
        listener = self.start(["127.0.0.1", "192.0.2.77"], port)      # the second is not on this machine
        self.assertTrue(server.wait_for_port("127.0.0.1", port))
        self.assertEqual(self.fetch(port), 200)
        time.sleep(0.7)                                               # a few retries later: still fine
        self.assertEqual(listener.bound(), ["127.0.0.1"])
        self.assertEqual(listener.waiting, ["192.0.2.77"])
        self.assertEqual(self.fetch(port), 200)

    def test_it_binds_as_soon_as_the_address_can_be_had(self):
        port = free_port()
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", port))
        blocker.listen(1)
        listener = self.start(["127.0.0.1"], port)
        time.sleep(0.5)
        self.assertEqual(listener.bound(), [])                        # still taken: keeps trying
        blocker.close()
        end = time.time() + 5
        while time.time() < end and not listener.bound():
            time.sleep(0.05)
        self.assertEqual(listener.bound(), ["127.0.0.1"])
        self.assertEqual(self.fetch(port), 200)

    def test_stop_is_quick(self):
        port = free_port()
        listener = self.start(["127.0.0.1"], port)
        self.assertTrue(server.wait_for_port("127.0.0.1", port))
        started = time.time()
        listener.stop()
        self.assertLess(time.time() - started, 2.0)


class SlotTests(unittest.TestCase):
    """The cap on connections served at once: the ones over it wait, they are not hung up on."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.web = make_web(self.tmp)
        for name in ("MAX_HANDLERS", "SLOT_WAIT_S"):
            self.addCleanup(setattr, server, name, getattr(server, name))
        self.addCleanup(setattr, server.Handler, "timeout", server.Handler.timeout)

    def start(self, handlers, idle_s, wait_s):
        server.MAX_HANDLERS, server.SLOT_WAIT_S, server.Handler.timeout = handlers, wait_s, idle_s
        port = free_port()
        listener = server.Listener(FakeApp(), Settings(["127.0.0.1"], port, self.web, self.tmp, "/", {"127.0.0.1"}))
        listener.start()
        self.addCleanup(listener.stop)
        self.assertTrue(server.wait_for_port("127.0.0.1", port))
        time.sleep(0.2)
        return listener, port

    def hold(self, port, n):
        """n connections that say nothing: each takes a slot until the idle timeout."""
        socks = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(n)]
        for sock in socks:
            self.addCleanup(sock.close)
        time.sleep(0.3)
        return socks

    def health(self, port, timeout=10):
        started = time.time()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        self.addCleanup(conn.close)
        conn.request("GET", "/api/health", headers={"Host": "127.0.0.1", "Connection": "close"})
        return conn.getresponse().status, time.time() - started

    def test_a_connection_over_the_cap_waits_for_a_slot_and_is_served(self):
        _listener, port = self.start(handlers=2, idle_s=1, wait_s=8)
        self.hold(port, 2)                                    # both slots taken by silent connections
        status, took = self.health(port)
        self.assertEqual(status, 200)
        self.assertGreater(took, 0.3)                         # it had to wait for one to be freed...
        self.assertLess(took, 4.0)                            # ...which the idle timeout did, well inside the wait
        self.assertEqual(self.health(port)[0], 200)

    def test_when_no_slot_comes_free_the_connection_is_closed_after_the_wait(self):
        _listener, port = self.start(handlers=1, idle_s=30, wait_s=1)
        self.hold(port, 1)
        started = time.time()
        with self.assertRaises((ConnectionError, http.client.HTTPException)):
            self.health(port)
        self.assertLess(time.time() - started, 4.0)

    def test_a_slow_download_is_not_cut_off_by_the_idle_timeout(self):
        size = 4 * 1024 * 1024
        with open(os.path.join(self.web, "big.bin"), "wb") as fh:
            fh.write(b"\x5a" * size)
        _listener, port = self.start(handlers=4, idle_s=1, wait_s=8)        # idle timeout 1 s for a quick test
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.addCleanup(sock.close)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        sock.sendall(b"GET /big.bin HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        got, started = 0, time.time()
        while True:
            chunk = sock.recv(32768)
            if not chunk:
                break
            got += len(chunk)
            if time.time() - started < 2.5:
                time.sleep(0.04)                              # a slow link for longer than the idle timeout
        self.assertGreater(time.time() - started, 2.0)
        self.assertGreater(got, size)                         # all of it (plus headers); used to stop part way

    def test_stopping_does_not_sit_out_the_wait_for_a_slot(self):
        listener, port = self.start(handlers=1, idle_s=30, wait_s=8)
        self.hold(port, 2)                                    # one has the slot, one is waiting for it
        started = time.time()
        listener.stop()
        self.assertLess(time.time() - started, 2.0)           # used to take the full 8 s (per address)


if __name__ == "__main__":
    unittest.main()
