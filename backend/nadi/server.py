"""The HTTP side: the API, the event stream and the static frontend. Read-only.

Plain HTTP for use inside a private network (a Tailscale tailnet), with no login, so it
is strict about what it does: GET and HEAD only, a Host allowlist (against DNS
rebinding), safe static file lookup, and security headers on every response.
No request value ever reaches a shell or a file path outside the web folder.
"""

import gzip
import os
import re
import socket
import socketserver
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from .store import RANGES
from .util import log, log_once

SECURITY_HEADERS = (
    ("Content-Security-Policy",
     "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
     "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
)

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
}
COMPRESSIBLE = {".html", ".css", ".js", ".mjs", ".json", ".map", ".svg", ".webmanifest", ".txt", ".xml"}
GZIP_MIN = 512
GZIP_MAX = 8 * 1024 * 1024
MAX_HANDLERS = 64          # connections served at once, all addresses together
SLOT_WAIT_S = 8.0          # when all are busy, a new connection waits this long for a free one
IDLE_TIMEOUT_S = 6         # an idle keep-alive connection is closed after this (frees its slot)
SEND_TIMEOUT_S = 20        # handing one answer to a slow link (a phone on a weak signal) may take this long
STREAM_TIMEOUT_S = 20      # an event-stream client that stopped reading
PING_EVERY_S = 15.0


def resolve_static(web_root, url_path):
    """The file a URL path stands for, or None. Never leaves the web folder.

    Refused: `..`, dotfiles, NUL and backslashes, and anything (a symlink too)
    whose real location is outside the web folder. A folder means its index.html.
    """
    try:
        path = unquote(url_path, errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None
    if "\x00" in path or "\\" in path:
        return None
    segments = [s for s in path.split("/") if s]
    if any(s.startswith(".") for s in segments):
        return None
    root = os.path.realpath(web_root)
    target = os.path.join(root, *segments) if segments else root
    for _ in range(2):
        real = os.path.realpath(target)
        if real != root and not real.startswith(root + os.sep):
            return None
        rel = os.path.relpath(real, root)
        if rel != "." and any(part.startswith(".") for part in rel.split(os.sep)):
            return None
        if os.path.isdir(real):
            target = os.path.join(real, "index.html")
            continue
        return real if os.path.isfile(real) else None
    return None


def accepts_gzip(header):
    for part in (header or "").split(","):
        token, _sep, params = part.strip().partition(";")
        if token.strip().lower() in ("gzip", "*"):
            m = re.search(r"q\s*=\s*([\d.]+)", params)
            try:
                return float(m.group(1)) > 0 if m else True
            except ValueError:
                return False
    return False


def etag_matches(header, etag):
    if not header:
        return False
    for part in header.split(","):
        tag = part.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:]
        if tag == etag:
            return True
    return False


class GzipCache:
    """Compressed copies of text files, kept in memory and redone when a file changes."""

    def __init__(self, limit=64):
        self.lock = threading.Lock()
        self.limit = limit
        self.items = {}     # path -> (mtime_ns, size, bytes)

    def get(self, path, mtime_ns, size):
        with self.lock:
            hit = self.items.get(path)
            if hit and hit[0] == mtime_ns and hit[1] == size:
                return hit[2]
        with open(path, "rb") as fh:
            raw = fh.read(GZIP_MAX + 1)
        packed = gzip.compress(raw, 6, mtime=0)
        with self.lock:
            if len(self.items) >= self.limit and path not in self.items:
                self.items.pop(next(iter(self.items)))
            self.items[path] = (mtime_ns, size, packed)
        return packed


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = IDLE_TIMEOUT_S
    error_content_type = "text/plain; charset=utf-8"

    # ---- plumbing

    def version_string(self):
        return "Nadi"

    def log_message(self, format, *args):   # noqa: A002 - the base class's name
        pass                                 # no access log: nothing to fill the journal with

    def end_headers(self):
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        """Short plain-text errors (also used by the base class for malformed requests)."""
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "Error"
        self.close_connection = True
        self._send(code, (phrase + "\n").encode("ascii"), head=(self.command == "HEAD"))

    def _send(self, status, body=b"", ctype="text/plain; charset=utf-8", headers=(), head=False):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if body and not head:
            # The idle timeout is for a client that says nothing. Sending is another matter: on a
            # slow link a font or an icon can take longer than that, and must not be cut off half way.
            self.connection.settimeout(SEND_TIMEOUT_S)
            try:
                self.wfile.write(body)
            finally:
                self.connection.settimeout(self.timeout)

    def _json(self, data, head, status=200):
        headers = [("Cache-Control", "no-store")]
        if len(data) > 1024 and accepts_gzip(self.headers.get("Accept-Encoding")):
            data = gzip.compress(data, 5, mtime=0)
            headers += [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")]
        self._send(status, data, "application/json; charset=utf-8", headers, head)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return False
        if host.startswith("["):                       # [IPv6]:port
            end = host.find("]")
            if end < 0:
                return False
            name, rest = host[1:end], host[end + 1:]
            if rest and not re.match(r"^:\d{1,5}$", rest):
                return False
        elif host.count(":") == 1:
            name, port = host.split(":")
            if not port.isdigit():
                return False
        else:
            name = host
        return name.rstrip(".") in self.server.hosts

    # ---- methods

    def do_GET(self):
        self._handle(False)

    def do_HEAD(self):
        self._handle(True)

    def __getattr__(self, name):
        # Every other method (POST, PUT, DELETE, ...) gets 405: Nadi changes nothing.
        if name.startswith("do_"):
            return self._not_allowed
        raise AttributeError(name)

    def _not_allowed(self):
        self.close_connection = True
        self._send(405, b"Method Not Allowed\n", headers=[("Allow", "GET, HEAD")])

    def _handle(self, head):
        if not self._host_ok():
            self.close_connection = True
            self._send(403, b"Forbidden\n", head=head)
            return
        try:
            parts = urlsplit(self.path)
        except ValueError:                             # e.g. "http://[::1/": not an address at all
            self.close_connection = True
            self._send(400, b"Bad Request\n", head=head)
            return
        path = parts.path
        if not path.startswith("/"):
            self._send(400, b"Bad Request\n", head=head)
            return
        try:
            self._route(path, parts.query, head)
        except (OSError, ValueError):
            raise                                      # the client went away
        except Exception as exc:                       # noqa: BLE001 - a bug must not take the server down
            log_once("route:%s" % type(exc).__name__, "request for %s failed (%s: %s)"
                     % (path[:80], type(exc).__name__, exc))
            self.close_connection = True
            self._send(500, b"Internal Server Error\n", head=head)

    def _route(self, path, query, head):
        app = self.server.app
        if path == "/api/now":
            self._json(app.snapshot_json(), head)
        elif path == "/api/health":
            self._json(app.health_json(), head)
        elif path == "/api/history":
            wanted = parse_qs(query, keep_blank_values=True).get("range", ["1h"])[-1]
            if wanted not in RANGES:        # checked against the fixed list, never used otherwise
                self._json(b'{"error":"range must be one of live, 1h, 24h, 7d, 30d"}', head, 400)
            else:
                self._json(app.history_json(wanted), head)
        elif path == "/api/stream":
            self._stream(head)
        elif path == "/api" or path.startswith("/api/"):
            self._json(b'{"error":"not found"}', head, 404)
        else:
            self._static(path, head)

    # ---- the event stream

    def _stream(self, head):
        stream_headers = (("Content-Type", "text/event-stream; charset=utf-8"),
                          ("Cache-Control", "no-store"), ("X-Accel-Buffering", "no"),
                          ("Connection", "close"))
        if head:
            self.send_response(200)
            for name, value in stream_headers:
                self.send_header(name, value)
            self.end_headers()
            return
        self.connection.settimeout(STREAM_TIMEOUT_S)
        # A phone that walks out of Wi-Fi range never says goodbye. Ask the kernel (Linux) to
        # give up on a stream whose data has gone unanswered for 20 s, so its place frees up.
        if hasattr(socket, "TCP_USER_TIMEOUT"):
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT,
                                           int(STREAM_TIMEOUT_S * 1000))
            except OSError:
                pass
        hub = self.server.app.hub
        if not hub.join():
            self.close_connection = True
            self._send(503, b'{"error":"too many open streams"}', "application/json; charset=utf-8",
                       [("Retry-After", "5"), ("Cache-Control", "no-store")])
            return
        try:
            self.send_response(200)
            for name, value in stream_headers:
                self.send_header(name, value)
            self.end_headers()
            seq = hub.seq
            self.wfile.write(b"retry: 3000\n\nevent: snapshot\ndata: " +
                             self.server.app.snapshot_json() + b"\n\n")
            while True:
                got = hub.wait(seq, PING_EVERY_S)
                if got is None:
                    break                              # Nadi is stopping
                seq, payloads = got
                self.wfile.write(b"".join(payloads) if payloads else b": ping\n\n")
        except (OSError, ValueError):
            pass                                       # the client went away
        finally:
            hub.leave()
            self.close_connection = True

    # ---- static files

    def _static(self, path, head):
        target = resolve_static(self.server.web_root, path)
        if target is None:
            self._send(404, b"Not Found\n", headers=[("Cache-Control", "no-store")], head=head)
            return
        try:
            st = os.stat(target)
            ext = os.path.splitext(target)[1].lower()
            ctype = MIME.get(ext, "application/octet-stream")
            packed = (ext in COMPRESSIBLE and GZIP_MIN <= st.st_size <= GZIP_MAX
                      and accepts_gzip(self.headers.get("Accept-Encoding")))
            etag = '"%x-%x%s"' % (st.st_mtime_ns, st.st_size, "-gz" if packed else "")
            headers = [("ETag", etag), ("Cache-Control", "no-cache")]
            if ext in COMPRESSIBLE:
                headers.append(("Vary", "Accept-Encoding"))
            if etag_matches(self.headers.get("If-None-Match"), etag):
                self.send_response(304)
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                return
            if packed:
                body = self.server.gzip_cache.get(target, st.st_mtime_ns, st.st_size)
                headers.append(("Content-Encoding", "gzip"))
            elif head:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(st.st_size))
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                return
            else:
                with open(target, "rb") as fh:
                    body = fh.read()
        except OSError:
            self._send(404, b"Not Found\n", headers=[("Cache-Control", "no-store")], head=head)
            return
        self._send(200, body, ctype, headers, head)


class NadiServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, address, shared):
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.app = shared.app
        self.hosts = shared.hosts
        self.web_root = shared.web_root
        self.gzip_cache = shared.gzip_cache
        self.slots = shared.slots
        self.stopping = shared.stopping
        super().__init__(address, Handler)

    def server_bind(self):
        # Not HTTPServer.server_bind: that looks the address up in DNS, which can hang.
        socketserver.TCPServer.server_bind(self)
        self.server_name = self.server_address[0]
        self.server_port = self.server_address[1]

    def process_request(self, request, client_address):
        # All slots busy: wait for one instead of hanging up. Meanwhile new connections queue
        # in the kernel (request_queue_size), so a burst of browser tabs is slowed, not broken.
        # The wait is in short steps so that stopping Nadi never has to sit it out.
        deadline = time.monotonic() + SLOT_WAIT_S
        while not self.slots.acquire(timeout=0.25):
            if self.stopping.is_set() or time.monotonic() >= deadline:
                self.shutdown_request(request)         # still too many connections, or Nadi is stopping
                return
        try:
            super().process_request(request, client_address)
        except Exception:                              # noqa: BLE001 - could not start a thread
            self.slots.release()
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (OSError, ValueError)):
            return                                     # a client hung up mid-request: normal
        log_once("http:%s" % type(exc).__name__, "request failed (%s: %s)" % (type(exc).__name__, exc))


class Listener:
    """Listens on every address in the bind list. One that can't be bound yet is retried every 5 s."""

    RETRY_S = 5.0

    def __init__(self, app, settings):
        self.app = app
        self.port = settings.port
        self.hosts = frozenset(settings.hosts)
        self.web_root = settings.web
        self.gzip_cache = GzipCache()
        self.slots = threading.BoundedSemaphore(MAX_HANDLERS)
        self.servers = {}
        self.waiting = list(settings.bind)
        self.lock = threading.Lock()
        self.stopping = threading.Event()

    def start(self):
        self._try_all()
        if self.waiting:
            threading.Thread(target=self._retry_loop, name="nadi-bind", daemon=True).start()

    def _try_all(self):
        for address in list(self.waiting):
            if self.stopping.is_set():
                return
            try:
                server = NadiServer((address, self.port), self)
            except OSError as exc:
                log_once("bind:%s:%s" % (address, exc.errno),
                         "can't listen on %s port %d yet (%s); trying again every %g s"
                         % (address, self.port, exc.strerror or exc, self.RETRY_S))
                continue
            with self.lock:
                self.servers[address] = server
                self.waiting.remove(address)
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5},
                             name="nadi-http-%s" % address, daemon=True).start()
            log("listening on http://%s:%d" % (("[%s]" % address) if ":" in address else address, self.port))

    def _retry_loop(self):
        while self.waiting and not self.stopping.wait(self.RETRY_S):
            self._try_all()

    def bound(self):
        with self.lock:
            return sorted(self.servers)

    def stop(self):
        self.stopping.set()
        with self.lock:
            servers = list(self.servers.values())
        for server in servers:
            try:
                server.shutdown()
                server.server_close()
            except Exception:  # noqa: BLE001
                pass


def wait_for_port(address, port, timeout=5.0):
    """Test helper: wait until something accepts connections there."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            with socket.create_connection((address, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.05)
    return False
