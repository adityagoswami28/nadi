"""The HTTP side: the API, the event stream, the static frontend, and the actions.

Plain HTTP for use inside a private network (a Tailscale tailnet), with no login, so it
is strict about what it does: a Host allowlist (against DNS rebinding), safe static file
lookup, and security headers on every response. No request value ever reaches a shell,
a prompt, or a file path outside the web folder.

Reading is all it does unless the settings file switches actions on. Then, and only
then, it also answers a few more requests: `POST /api/act/agent`, which asks a coding agent
to look into one issue (actions.py), `POST /api/act/demo`, which stops or starts one demo
server, `POST /api/act/service`, which starts, stops or restarts one watched service (both
demos.py), `POST /api/act/watch`, which adds a service Nadi found to the settings file
(watching.py), and those of containers.py and machine.py. All go through the same checks (see `_act` below). Every other
method, and every POST on a Nadi without actions, gets 405.
"""

import gzip
import json
import os
import re
import socket
import socketserver
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import actions, brief, logs, rewind, who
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
ACT_PATH = "/api/act/agent"
DEMO_PATH = "/api/act/demo"
SERVICE_PATH = "/api/act/service"
LOGS_PATH = "/api/logs"
CONTAINER_PATH = "/api/act/container"
JOB_PATH = "/api/act/job"
MACHINE_PATH = "/api/act/machine"
WATCH_PATH = "/api/act/watch"
ACT_BODY_MAX = 1024        # the longest body an action may have; a longer one is never read
# The longest issue key: `container.` and a container's name (up to 128), or `unit.` and a
# failed unit's name (systemd allows 255 characters). Only ever compared with the issues showing.
ACT_ISSUE_MAX = 256
ACT_DEMO_MAX = 40          # the longest id of a demo
ACT_SERVICE_MAX = 64       # the longest key of a service
ACT_CONTAINER_MAX = 128    # the longest name of a container (Docker's rule)
ACT_JOB_MAX = 64           # the longest key of a job
BODY_TIMEOUT_S = 6.0       # the whole body must arrive within this, however slowly it drips
DRAIN_S = 1.0              # before a refusal, what the client already sent is read for this long at most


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


# A header's name as HTTP defines it, directly followed by the colon.
HEADER_NAME_RE = re.compile(rb"^([!#$%&'*+\-.^_`|~0-9A-Za-z]+):")
# Headers that say how long the request is, where it is for and where it is from. Each has one
# value. Sent twice, two programs may each believe a different one.
ONCE = frozenset((b"content-length", b"transfer-encoding", b"host", b"origin", b"content-type",
                  b"sec-fetch-site", b"x-nadi-action", b"x-forwarded-for"))


class HeaderLines:
    """Hands a request's header lines on as they are, and notes when one is not plain.

    Nadi and whatever stands in front of it (Tailscale Serve) must read a request the same
    way. Where they differ, bytes that one took for a body are read by the other as a new
    request, or a header one never saw (so never removed) is believed by the other: that is
    how a login header could be slipped past Serve. Python's header parser is forgiving in
    ways a proxy is not, so the lines are checked here, before it sees them:

    - a lone carriage return or a NUL inside a line (the parser takes the first for a line end);
    - a line that is not `name: value` (the parser stops reading headers there, so a
      Content-Length behind it is never seen), a name with a blank before its colon included;
    - a line that carries on the one before it (starting with a blank);
    - a second Content-Length, Transfer-Encoding, Host, Origin and the like.

    No real browser or proxy sends any of these, so a request that has one is refused whole.
    """

    def __init__(self, fp):
        self.fp = fp
        self.odd = False
        self.seen = set()

    def readline(self, limit=-1):
        line = self.fp.readline(limit)
        text = line[:-2] if line.endswith(b"\r\n") else line[:-1] if line.endswith(b"\n") else line
        if b"\r" in text or b"\x00" in text:
            self.odd = True
        if text:                                       # the empty line ends the headers
            m = HEADER_NAME_RE.match(text)
            if m is None:
                self.odd = True
            else:
                name = m.group(1).lower()
                if name in ONCE:
                    if name in self.seen:
                        self.odd = True
                    self.seen.add(name)
        return line


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = IDLE_TIMEOUT_S
    error_content_type = "text/plain; charset=utf-8"

    # ---- plumbing

    def parse_request(self):
        real = self.rfile
        lines = self.rfile = HeaderLines(real)
        try:
            ok = super().parse_request()
        finally:
            self.rfile = real
        if lines.odd:
            # Whatever the parser made of it: the rest of what was sent is not read as anything.
            self.close_connection = True
            if ok:
                self.send_error(400)
            return False
        return ok

    def version_string(self):
        return "Nadi"

    def log_message(self, format, *args):   # noqa: A002 - the base class's name
        pass                                 # no access log: nothing to fill the journal with

    def send_header(self, keyword, value):
        if keyword.lower() == "connection":
            self._said_connection = True
        super().send_header(keyword, value)

    def end_headers(self):
        # An answer after which Nadi hangs up always says so, whichever path wrote it.
        if self.close_connection and not getattr(self, "_said_connection", False):
            self.send_header("Connection", "close")
        self._said_connection = False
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

    def do_POST(self):
        # Three POSTs exist, and only on a Nadi whose settings file switches actions on.
        # Without that this is the same 405 every other method gets, exactly as in 1.0.
        if not actions.is_on(self._actions()):
            self._not_allowed()
            return
        self._act()

    def __getattr__(self, name):
        # Every other method (PUT, DELETE, PATCH, OPTIONS, ...) gets 405.
        if name.startswith("do_"):
            return self._not_allowed
        raise AttributeError(name)

    def _not_allowed(self):
        self.close_connection = True
        self._send(405, b"Method Not Allowed\n", headers=[("Allow", "GET, HEAD")])

    def _actions(self):
        """The checked `[actions]` settings; empty when there are none."""
        return (getattr(self.server.app, "watch", None) or {}).get("actions") or {}

    def _who(self):
        """Who is asking (who.py), from the connection itself and the request's headers."""
        try:
            conn = (self.client_address[1], self.connection.getsockname()[1])
        except (OSError, IndexError, TypeError):
            conn = None
        return who.identify(self.client_address[0], self.headers, self._actions(), conn)

    # ---- the actions

    def _act(self):
        """`POST /api/act/agent`, `/api/act/demo` and `/api/act/service` (API.md "Actions",
        "Demos" and "Service buttons").

        All pass the same checks, here, before any is looked at for what it
        asks. The checks run from the cheapest and widest to the narrowest, and the body is
        read last, only for a caller who may act:
          1. the Host allowlist, as for GET (a page on another site that points a name at Nadi);
          2. the path: one of the two;
          3. Content-Length: there, a plain number, and at most 1 KB;
          4. Content-Type: application/json, and 5. the header X-Nadi-Action: 1. A web page
             on another site cannot send either without asking first (a CORS preflight), and
             Nadi answers that question with 405;
          6. Origin: the page that sent this must be Nadi's own. Its host and port must equal
             the Host header. The scheme may differ: through Tailscale Serve the browser is
             on https while Nadi itself is reached over http;
          7. who is asking: a device of a person in `[actions] allow` (who.py);
          8. the body: a JSON object.
        What the body names is then handed on: an issue key to actions.Agent.ask, a demo's
        id and one of two words to demos.Demos.act, a service's key and one of three words to
        App.act_service. Each only compares the name with Nadi's
        own list. Nothing else from the request is used for anything.
        """
        self.close_connection = True                   # one action, one connection: nothing is left to misread
        if not self._host_ok():
            self._send(403, b"Forbidden\n")
            return
        if self.path not in (ACT_PATH, DEMO_PATH, SERVICE_PATH, CONTAINER_PATH, JOB_PATH, MACHINE_PATH, WATCH_PATH):
            self._not_allowed()
            return

        length = (self.headers.get("Content-Length") or "").strip()
        if (len(self.headers.get_all("Content-Length") or []) != 1 or not length.isascii()
                or not length.isdigit() or len(length) > 4 or int(length) > ACT_BODY_MAX
                or self.headers.get("Transfer-Encoding")):
            self._refuse(400, "bad-request", "Nadi could not read that request.")
            return
        length = int(length)
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            self._refuse(400, "bad-request", "Nadi could not read that request.", length)
            return
        if (self.headers.get("X-Nadi-Action") or "").strip() != "1":
            self._refuse(400, "bad-request", "Nadi could not read that request.", length)
            return
        if not self._own_origin():
            self._refuse(403, "not-allowed", "That did not come from Nadi's own page.", length)
            return
        asker = self._who()
        if asker.get("can_act") is not True:
            self._refuse(403, "not-allowed", {
                DEMO_PATH: "This device may not stop or start a demo.",
                SERVICE_PATH: "This device may not stop or start a service.",
                CONTAINER_PATH: "This device may not restart a container.",
                JOB_PATH: "This device may not start a job.",
                MACHINE_PATH: "This device may not install updates or restart the server.",
                WATCH_PATH: "This device may not change what Nadi watches.",
            }.get(self.path, "This device may not ask an agent."), length)
            return

        body = self._read_body(length)
        data = None
        if body is not None:
            try:
                data = json.loads(body.decode("utf-8"))
            except (ValueError, RecursionError):       # not UTF-8, not JSON, or nested without end
                data = None
        if not isinstance(data, dict):
            self._refuse(400, "bad-request", "Nadi could not read that request.")
            return
        if self.path == DEMO_PATH:
            self._act_demo(data, asker)
        elif self.path == SERVICE_PATH:
            self._act_service(data, asker)
        elif self.path == CONTAINER_PATH:
            self._act_container(data, asker)
        elif self.path in (JOB_PATH, MACHINE_PATH):
            self._act_machine(data, asker)
        elif self.path == WATCH_PATH:
            self._act_watch(data, asker)
        else:
            self._act_agent(data, asker)

    def _act_agent(self, data, asker):
        """The body of `POST /api/act/agent`: one short text, the key of an issue."""
        issue = data.get("issue")
        if not isinstance(issue, str) or not 0 < len(issue) <= ACT_ISSUE_MAX:
            self._refuse(400, "bad-request", "Nadi could not read that request.")
            return
        app = self.server.app
        try:
            status, answer = app.agent.ask(issue, app.snapshot(), asker)
        except Exception as exc:                       # noqa: BLE001 - a bug must not take the server down
            log_once("act:%s" % type(exc).__name__, "asking an agent failed (%s: %s)" % (type(exc).__name__, exc))
            status, answer = 502, {"ok": False, "error": "agent-failed",
                                   "say": "The agent could not be started. Nadi's log on the server says why."}
        self._json(app_dumps(answer), False, status)

    def _act_demo(self, data, asker):
        """The body of `POST /api/act/demo`: two short texts, a demo's id and "stop" or "start".
        The word is one of the two or the request is refused. The id is passed on as it is:
        demos.Demos.act compares it with the ids of its own list and does nothing else with it."""
        demo, do = data.get("demo"), data.get("do")
        if (not isinstance(demo, str) or not 0 < len(demo) <= ACT_DEMO_MAX
                or not isinstance(do, str) or do not in ("stop", "start")):
            self._refuse(400, "bad-request", "Nadi could not read that request.")
            return
        stopper = getattr(self.server.app, "demos", None)
        try:
            if stopper is None:
                status, answer = 503, {"ok": False, "error": "not-enabled",
                                       "say": "This Nadi lists no demos. They are switched on in the settings file."}
            else:
                status, answer = stopper.act(demo, "stop" if do == "stop" else "start", asker)
        except Exception as exc:                       # noqa: BLE001 - a bug must not take the server down
            log_once("demo:%s" % type(exc).__name__, "stopping or starting a demo failed (%s: %s)"
                     % (type(exc).__name__, exc))
            status, answer = 502, {"ok": False, "error": "failed",
                                   "say": "That did not work. Nadi's log on the server says why."}
        self._json(app_dumps(answer), False, status)

    def _act_service(self, data, asker):
        """The body of `POST /api/act/service`: two short texts, a service's key and one of three
        words. The key is only looked up among the keys of the settings file (demos.Demos.act_service)."""
        key, do = data.get("service"), data.get("do")
        if (not isinstance(key, str) or not 0 < len(key) <= ACT_SERVICE_MAX
                or not isinstance(do, str) or do not in ("start", "stop", "restart")):
            self._refuse(400, "bad-request", "Nadi could not read that request.")
            return
        try:
            status, answer = self.server.app.act_service(key, do, asker)
        except Exception as exc:                       # noqa: BLE001 - a bug must not take the server down
            log_once("service:%s" % type(exc).__name__, "a service button failed (%s: %s)"
                     % (type(exc).__name__, exc))
            status, answer = 502, {"ok": False, "error": "failed",
                                   "say": "That did not work. Nadi's log on the server says why."}
        self._json(app_dumps(answer), False, status)

    def _act_container(self, data, asker):
        """The body of `POST /api/act/container`: a container's name and the word "restart".
        The name is only looked up in Nadi's own list from the helper's file (containers.py)."""
        name, do = data.get("container"), data.get("do")
        if (not isinstance(name, str) or not 0 < len(name) <= ACT_CONTAINER_MAX
                or not isinstance(do, str) or do != "restart"):
            self._refuse(400, "bad-request", "Nadi could not read that request.")
            return
        try:
            status, answer = self.server.app.act_container(name, do, asker)
        except Exception as exc:                       # noqa: BLE001 - a bug must not take the server down
            log_once("container:%s" % type(exc).__name__, "a container's Restart failed (%s: %s)"
                     % (type(exc).__name__, exc))
            status, answer = 502, {"ok": False, "error": "failed",
                                   "say": "That did not work. Nadi's log on the server says why."}
        self._json(app_dumps(answer), False, status)

    def _act_machine(self, data, asker):
        """The body of `POST /api/act/job` (a job's key and the word "run") and of
        `POST /api/act/machine` (the word "upgrade" or "restart"), API.md "Run now" and "The server
        card". A job's key is only looked up among the keys of the settings file (machine.py)."""
        job, do = data.get("job"), data.get("do")
        if self.path == JOB_PATH:
            ok = isinstance(job, str) and 0 < len(job) <= ACT_JOB_MAX and do == "run"
        else:
            ok = isinstance(do, str) and do in ("upgrade", "restart")
        if not ok:
            self._refuse(400, "bad-request", "Nadi could not read that request.")
            return
        try:
            if self.path == JOB_PATH:
                status, answer = self.server.app.act_job(job, asker)
            else:
                status, answer = self.server.app.act_machine("upgrade" if do == "upgrade" else "restart", asker)
        except Exception as exc:                       # noqa: BLE001 - a bug must not take the server down
            log_once("machine:%s" % type(exc).__name__, "a job or server button failed (%s: %s)"
                     % (type(exc).__name__, exc))
            status, answer = 502, {"ok": False, "error": "failed",
                                   "say": "That did not work. Nadi's log on the server says why."}
        self._json(app_dumps(answer), False, status)

    def _act_watch(self, data, asker):
        """The body of `POST /api/act/watch`: a service's key and "add" or "remove" (API.md "Watch it").
        The key is only looked up in Nadi's own lists (App.act_watch). What goes into the settings file
        is built from what Nadi found: nothing else in the request is looked at."""
        key, do = data.get("service"), data.get("do")
        if (not isinstance(key, str) or not 0 < len(key) <= ACT_SERVICE_MAX
                or not isinstance(do, str) or do not in ("add", "remove")):
            self._refuse(400, "bad-request", "Nadi could not read that request.")
            return
        try:
            status, answer = self.server.app.act_watch(key, do, asker)
        except Exception as exc:                       # noqa: BLE001 - a bug must not take the server down
            log_once("watch:%s" % type(exc).__name__, "adding a service to the settings failed (%s: %s)"
                     % (type(exc).__name__, exc))
            status, answer = 502, {"ok": False, "error": "failed",
                                   "say": "That did not work. Nadi's log on the server says why."}
        self._json(app_dumps(answer), False, status)

    def _own_origin(self):
        """Did Nadi's own page send this? The browser writes Origin itself; a page cannot forge it.

        Host has already passed the allowlist, so an Origin with the same host and port is one
        of Nadi's own addresses. A browser also says, on https, what kind of request this is
        (Sec-Fetch-Site): when it says so, it must say "same-origin".
        """
        origin = (self.headers.get("Origin") or "").strip().lower()
        if len(self.headers.get_all("Origin") or []) != 1:
            return False
        m = re.match(r"^https?://([^/?#@\s]+)$", origin)
        if not m or m.group(1) != (self.headers.get("Host") or "").strip().lower():
            return False
        site = self.headers.get("Sec-Fetch-Site")
        return site is None or site.strip().lower() == "same-origin"

    def _read_body(self, length):
        """Exactly `length` bytes of body (at most 1 KB), or None when they do not come in time.
        One deadline for the whole body, so a client cannot hold the connection by sending a
        byte every few seconds."""
        deadline = time.monotonic() + BODY_TIMEOUT_S
        chunks, got = [], 0
        try:
            while got < length:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.connection.settimeout(left)
                chunk = self.rfile.read1(length - got)
                if not chunk:
                    return None                        # the client hung up
                chunks.append(chunk)
                got += len(chunk)
        except (OSError, ValueError):
            return None
        finally:
            try:
                self.connection.settimeout(self.timeout)
            except OSError:
                pass
        return b"".join(chunks)

    def _refuse(self, status, error, say, unread=0):
        """A refusal, as JSON. `unread` is the length of a body that was announced, is short
        enough, and has not been read: it is taken off the line first (and thrown away),
        because closing a connection with unread bytes on it can lose the answer on its way
        to the browser."""
        if unread:
            deadline = time.monotonic() + DRAIN_S
            try:
                while unread > 0 and deadline - time.monotonic() > 0:
                    self.connection.settimeout(deadline - time.monotonic())
                    chunk = self.rfile.read1(unread)
                    if not chunk:
                        break
                    unread -= len(chunk)
            except (OSError, ValueError):
                pass
            finally:
                try:
                    self.connection.settimeout(self.timeout)
                except OSError:
                    pass
        self._json(app_dumps({"ok": False, "error": error, "say": say}), False, status)

    def _handle(self, head):
        # A GET or HEAD has no use for a body. One that announces a body is answered and then
        # the connection is closed, so those bytes can never be read as a second request.
        # (Through Tailscale Serve such a hidden request would arrive from this machine itself,
        # carrying whatever login header its author liked.)
        lengths = self.headers.get_all("Content-Length") or []
        if (len(lengths) > 1 or (lengths and lengths[0].strip() != "0")
                or self.headers.get("Transfer-Encoding") is not None):
            self.close_connection = True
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
        elif path == "/api/me":
            # who is asking, and may they press a button or read the logs? (shown only when they may)
            self._json(app_dumps(logs.me(self._who(), self._actions())), head)
        elif path == LOGS_PATH:
            self._logs(query, head)
        elif path == "/api/brief":
            if parse_qs(query, keep_blank_values=True).get("format", ["text"])[-1] == "json":
                self._json(app_dumps(brief.as_json(app.snapshot())), head)
            else:
                self._send(200, (brief.text(app.snapshot()).strip() + "\n").encode("utf-8"),
                           headers=[("Cache-Control", "no-store")], head=head)
        elif path in ("/api/rewind", "/api/moment"):
            # Rewind (rewind.py): the strip and one moment, 404 without [rewind]
            status, body = rewind.answer(getattr(app, "rewind", None), path,
                                         parse_qs(query, keep_blank_values=True), app.snapshot,
                                         lambda snap: logs.mark(snap, getattr(app, "watch", None)))
            self._json(body, head, status)
        elif path == "/sw.js":
            self._worker(head)
        elif path == "/api" or path.startswith("/api/"):
            self._json(b'{"error":"not found"}', head, 404)
        else:
            self._static(path, head)

    # ---- the logs

    def _logs(self, query, head):
        """`GET /api/logs` (API.md "Logs"): the one read that needs an identity, because logs can
        hold secrets. The checks in API.md's order, so that someone who may not read learns
        nothing about the keys: the header X-Nadi-Action (400), `[actions.logs]` (503), who is
        asking, exactly as for a button (403), the query (400), the key (404), and how often (429).
        Everything else is logs.py's. Every answer has Cache-Control: no-store."""
        def answer(status, body, headers=()):
            data, headers = app_dumps(body), [("Cache-Control", "no-store")] + list(headers)
            if len(data) > 1024 and accepts_gzip(self.headers.get("Accept-Encoding")):
                data = gzip.compress(data, 5, mtime=0)
                headers += [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")]
            self._send(status, data, "application/json; charset=utf-8", headers, head)

        if (self.headers.get("X-Nadi-Action") or "").strip() != "1":
            answer(*logs.refusal(400, "bad-request"))
            return
        actions_on = self._actions()
        lines = logs.lines_wanted(actions_on)
        if lines is None:
            answer(*logs.refusal(503, "not-enabled"))
            return
        asker = self._who()
        if asker.get("can_act") is not True:
            answer(*logs.refusal(403, "not-allowed"))
            return
        ask = logs.parse_query(query)
        if ask is None:
            answer(*logs.refusal(400, "bad-request"))
            return
        app = self.server.app
        src = logs.source(ask, app.snapshot(), getattr(app, "watch", None))
        if src is None:
            answer(*logs.refusal(404, "no-such-log"))
            return
        try:
            # The limit of one a second is for each person: the login Tailscale vouched for, which a
            # second device or another display name does not change.
            person = getattr(asker, "login", None) or ("unverified", asker.get("name"), asker.get("device"))
            status, body = self.server.logs.read(person, src, ask, lines)
        except Exception as exc:                       # noqa: BLE001 - a bug must not take the server down
            log_once("logs:%s" % type(exc).__name__, "reading a log failed (%s)" % type(exc).__name__)
            status, body = logs.refusal(502, "failed")
        if status == 502:
            log_once("logs:failed", "journalctl could not be run, or refused, for the logs panel")
        answer(status, body, [("Retry-After", "1")] if status == 429 else ())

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

    # ---- the service worker

    def _worker(self, head):
        """`web/sw.js` with two lines put in front of it: a build mark and the list of the page's
        files. There is no build step, so this is where the mark comes from. It changes whenever
        any file of the page changes, which is what makes a browser fetch the new page after a
        deploy instead of showing its saved copy for ever."""
        build = self.server.shell.read()
        if build is None:
            self._send(404, b"Not Found\n", headers=[("Cache-Control", "no-store")], head=head)
            return
        self._send(200, build, "text/javascript; charset=utf-8",
                   [("Cache-Control", "no-cache"), ("Service-Worker-Allowed", "/")], head)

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


def app_dumps(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


SHELL_SKIP = ("sw.js",)                 # not part of the saved page: the worker itself
SHELL_EXT = (".html", ".css", ".js", ".woff2", ".svg", ".png", ".webmanifest", ".ico")
SHELL_CHECK_S = 30.0


class Shell:
    """The page's own files, as the service worker needs them: a list and a mark that changes
    when any of them changes. Looked at again at most every 30 seconds, and only when asked."""

    def __init__(self, web_root):
        self.web_root = web_root
        self.lock = threading.Lock()
        self.checked = 0.0
        self.body = None

    def files(self):
        """[(url path, size, mtime_ns)] of every file the page is made of, sorted."""
        out = []
        root = os.path.realpath(self.web_root)
        for folder, dirs, names in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(names):
                if name.startswith(".") or os.path.splitext(name)[1].lower() not in SHELL_EXT:
                    continue
                full = os.path.join(folder, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                if rel in SHELL_SKIP or os.path.islink(full):
                    continue        # a link is never served, and one file that fails would spoil the whole copy
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                out.append((rel, st.st_size, st.st_mtime_ns))
        return out

    def read(self):
        """The worker script with its two first lines, as bytes; None when there is no sw.js."""
        import hashlib
        import json
        with self.lock:
            now = time.monotonic()
            if self.body is not None and now - self.checked < SHELL_CHECK_S:
                return self.body
            self.checked = now
            try:
                with open(os.path.join(self.web_root, "sw.js"), "rb") as fh:
                    script = fh.read()
            except OSError:
                self.body = None
                return None
            files = self.files()
            mark = hashlib.sha256(script)
            for rel, size, mtime in files:
                mark.update(("%s:%d:%d\n" % (rel, size, mtime)).encode("utf-8"))
            paths = ["./"] + ["./" + rel for rel, _size, _mtime in files if rel != "index.html"]
            head = "const NADI_BUILD = %s;\nconst NADI_FILES = %s;\n" % (
                json.dumps(mark.hexdigest()[:16]), json.dumps(paths))
            self.body = head.encode("utf-8") + script
            return self.body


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
        self.shell = shared.shell
        self.logs = shared.logs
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
        self.shell = Shell(settings.web)
        self.logs = logs.Reader()          # one for every address: the limits are for all of them together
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
