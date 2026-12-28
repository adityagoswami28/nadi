"""Open: the address of an app's own page (API.md "Open", settings `[open]` and `open = …`).

An `open` is `{"url": …, "from": "settings" | "serve", "public": True | False | None}` or None.
Where it comes from, in this order:

1. `open = "…"` on the `[[services]]` or `[[doors]]` entry, taken as config.py checked it.
   It works without `[open]`. `public` is None: Nadi cannot tell who can reach it.
2. With `[open] serve = true`: every 5 minutes Nadi reads `tailscale serve status --json` once
   (`Links.refresh`). Each web handler that passes requests to `http://127.0.0.1:<port>` or
   `http://localhost:<port>` (or `https://`, `https+insecure://` of those) gives a link for that
   local port: `https://<name>:<port><path>`, or
   `http://…` when Serve serves plain http there. One local port with several handlers: https
   first, then the handler at `/`, then the lowest Serve port. A Funnel handler is `public`.
   Nadi's own port is never linked (that entry is this page).
   A link is given only when a page answers behind it (`page_at`, "The check" below).
   The port is then matched to what listens there:
   - a process of Nadi's own account that runs in a watched or found service (the socket table
     and `/proc/<pid>/cgroup`, collect.port_services), for that service;
   - a probe whose `url` uses that port, for that probe;
   - a container that publishes it: the containers' code asks `link_for_port` (below), and takes
     the first of its ports that has a link.
   A service or a probe whose own port has no page may take the link of a sibling port: another
   port published by the same container as its own (Containers.siblings). Two siblings with a page:
   no link, because nothing says which one is meant.
3. Nothing found: None. Nadi never guesses. A door gets a link only from the settings.

The check. An app may publish a port that is no page (a JSON API, say), and a link to it shows
a person nothing. So at every look Nadi sends one GET to the local address behind each link, with the path and
the host name a browser's request would have after Serve passed it on. A page is:
- a 2xx answer with an HTML content type (a login page is one);
- a 401 or 403 the browser can get past: it asks for a name and a password (`WWW-Authenticate`
  Basic or Digest), or its HTML has a password field, or its HTML sends the browser on to a page.
JSON, any other 401 or 403, 404, 5xx or no answer is no page. A redirect is followed, 5 times at
most, while the browser would stay at the link's own address and under the handler's path. Its path
is read the way a browser reads it (`..` and `%2e%2e` go up one folder). It is
never an address to connect to: every request goes to the same 127.0.0.1 or localhost port that
Serve names. A redirect to any other address is no page, and one to 127.0.0.1 written out in full
is one of those: on the visitor's device it leads nowhere.
Each check has 5 seconds in all and reads at most 16 KB of an answer. There are no cookies and no login headers,
and nothing of an answer is kept, logged or shown. The checks run 4 at a time in threads of their
own, and App gives the whole look its own thread, so a port that hangs holds up nothing else.
A link that was good stays for two looks that find no page and goes at the third, so that an app
that restarts does not lose it.

Serve's answer is read defensively. `tailscale` missing, logged out or refusing, or JSON in a shape
Nadi does not understand: no links from Serve, one line in Nadi's log, never a crash. Unknown keys
are ignored. Handlers that serve files or text, or pass to another machine, are left out quietly.

For the containers (F4):

    links.link_for_port(links_state, port) -> {"url", "from", "public"} | None

`links_state` is `Links.state` (an App keeps it as `app.links.state`); `port` is a TCP port the
container publishes on the server. The answer is the link Serve gives for `127.0.0.1:<port>`, a
new dict each time, or None. It never raises.
"""

import collections
import html
import json
import re
import socket
import threading
import time
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit, urlunsplit

from . import config, slow
from .util import ConfigError, log_once

LOOK_S = 300
SOON_S = 60                   # just after a start, when an app does not answer yet: look again this soon
ASK_S = 8
CHECK_S = 5.0                 # one link's check, with every redirect in it
READ_MAX = 16 * 1024          # the most Nadi reads of one answer, its headers included
HOPS_MAX = 5                  # redirects followed
CHECKERS = 4                  # checks at a time
TARGETS_MAX = 64              # links checked in one look; any more give no link
MISSES_MAX = 3                # a good link goes at the third look in a row that finds no page
EMPTY = {"ok": False, "ports": {}, "owners": {}}
_LOCAL = ("127.0.0.1", "localhost")
_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}"
                      r"[A-Za-z0-9])?)*")
_PATH_RE = re.compile(r"/[A-Za-z0-9._~%:@/+=&!$,;*\-]{0,200}")


class Unexpected(ValueError):
    """Serve's answer is not in a shape Nadi understands."""


def _table(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Unexpected("a table that is not a table")
    return value


def _port(text):
    if not isinstance(text, str) or not (text.isascii() and text.isdigit()) or len(text) > 5:
        return None
    port = int(text)
    return port if 1 <= port <= 65535 else None


class Target(NamedTuple):
    """One handler of Serve: the link it gives, and the local address behind it."""
    port: int
    url: str              # the link
    public: bool
    scheme: str           # of the local address: http, https or https+insecure
    host: str             # 127.0.0.1 or localhost
    path: str             # the local address's own path, "" without one

    @property
    def link(self):
        return {"url": self.url, "from": "serve", "public": self.public}


_PROXY_SCHEMES = {"http": 80, "https": 443, "https+insecure": 443}


def local_port(proxy):
    """`http://127.0.0.1:3000` or `http://localhost:3000/x` -> 3000, and the same with `https://`
    or `https+insecure://` (an app that serves https itself, its certificate checked or not).
    Without a port, the scheme's own (80, 443). Anything else -> None."""
    if not isinstance(proxy, str) or len(proxy) > 300:
        return None
    try:
        parts = urlsplit(proxy)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in _PROXY_SCHEMES or parts.hostname not in _LOCAL or parts.username or parts.password:
        return None
    port = _PROXY_SCHEMES[parts.scheme] if port is None else port
    return port if 1 <= port <= 65535 else None


def _handlers(cfg):
    """One Serve config (`TCP`, `Web`, `AllowFunnel`) -> [(rank, Target)]."""
    cfg = _table(cfg)
    tcp, web, funnel = _table(cfg.get("TCP")), _table(cfg.get("Web")), _table(cfg.get("AllowFunnel"))
    out = []
    for hostport, site in web.items():
        site = _table(site)
        handlers = _table(site.get("Handlers"))
        if not isinstance(hostport, str):
            raise Unexpected("a web address that is not text")
        handlers = [(path, _table(handler)) for path, handler in handlers.items()]     # the shape first
        host, _sep, port_text = hostport.rpartition(":")
        port = _port(port_text)
        if port is None or not _HOST_RE.fullmatch(host) or len(host) > 253:
            continue                            # a name Nadi cannot link (a Serve "service", an odd address)
        how = _table(tcp.get(port_text))
        if how.get("HTTPS") is True:
            scheme = "https"
        elif how.get("HTTP") is True:
            scheme = "http"
        else:
            continue
        public = funnel.get(hostport) is True
        default = 443 if scheme == "https" else 80
        base = "%s://%s%s" % (scheme, host, "" if port == default else ":%d" % port)
        for path, handler in handlers:
            if not isinstance(path, str):
                raise Unexpected("a path that is not text")
            local_at = local_port(handler.get("Proxy"))
            if local_at is None or not _PATH_RE.fullmatch(path):
                continue                        # files, text, another machine, an odd path
            local = urlsplit(handler["Proxy"])
            if local.path and not _PATH_RE.fullmatch(local.path):
                continue
            url = base + path
            try:
                config.check_open(url, "serve")
            except ConfigError:
                continue
            rank = (scheme != "https", path != "/", len(path), port, url)
            out.append((rank, Target(local_at, url, public, local.scheme, local.hostname, local.path)))
    return out


def parse_serve(data, own_port=None):
    """`tailscale serve status --json` (decoded) -> [Target], the best link of each port first.
    Raises Unexpected."""
    if data is None:
        return []
    data = _table(data)
    configs = [data]
    for name in ("Foreground", "Services"):     # a foreground `tailscale serve`, Serve's named services
        configs += list(_table(data.get(name)).values())
    found = []
    for cfg in configs:
        found += _handlers(cfg)
    found.sort(key=lambda one: one[0])
    return list(dict.fromkeys(target for _rank, target in found if target.port != own_port))


def read_serve(own_port=None):
    """Ask Tailscale once. [Target], or None when there are no links from Serve."""
    res = slow.run(["tailscale", "serve", "status", "--json"], ASK_S)
    if res is None:
        log_once("open-serve-missing", "open: tailscale serve status did not answer (not installed, or too "
                                       "slow); no links from Serve")
        return None
    code, out, _err = res
    if code != 0:
        log_once("open-serve-refused", "open: tailscale serve status refused (logged out, or not allowed); "
                                       "no links from Serve")
        return None
    text = (out or "").strip()
    if not text:
        return []                               # nothing is served
    try:
        return parse_serve(json.loads(text), own_port)
    except (ValueError, RecursionError):        # Unexpected is a ValueError, and so is bad JSON
        log_once("open-serve-shape", "open: tailscale serve status answered in a shape Nadi does not know; "
                                     "no links from Serve")
        return None


# ---------------------------------------------------------------- the check: does a page answer there

_HEAD_END = re.compile(rb"\r?\n\r?\n")
_STATUS_RE = re.compile(r"HTTP/1\.[01] ([1-5][0-9][0-9])(?: .*)?")
_AROUND = "".join(map(chr, range(33)))      # what a browser takes away around an address
_DOTS_RE = re.compile(r"(?:(?<=/)|^)(?:\.|%2e){1,2}(?=/|$)", re.I)
_LOCAL_PATH_RE = re.compile(r"/[!-~]{0,2000}")
_LOGIN_RE = re.compile(r"(?:^|,)\s{0,9}(?:basic|digest)\b", re.I)
_PASSWORD_RE = re.compile(rb"<input\b[^>]*\btype\s{0,9}=\s{0,9}[\"']?password\b", re.I)
_META_RE = re.compile(rb"<meta\b[^>]*>", re.I)
_REFRESH_RE = re.compile(rb"http-equiv\s{0,9}=\s{0,9}[\"']?refresh\b", re.I)
_REFRESH_TO_RE = re.compile(rb"content\s{0,9}=\s{0,9}[\"']?\s{0,9}[0-9.]{1,9}\s{0,9}[;,]\s{0,9}url\s{0,9}=\s{0,9}"
                            rb"[\"']?([^\"'>\s]+)", re.I)


def _left(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("the check took too long")
    return left


def _connect(target, deadline):
    """A connection to the local port, by a loopback number and never by a looked up name."""
    failed = None
    for address in ("127.0.0.1",) if target.host == "127.0.0.1" else ("127.0.0.1", "::1"):
        try:
            sock = socket.create_connection((address, target.port), timeout=_left(deadline))
            break
        except OSError as exc:
            failed = exc
    else:
        raise failed
    if target.scheme == "http":
        return sock
    try:
        import ssl                          # here and not at the top: most apps speak plain http
        context = ssl.create_default_context() if target.scheme == "https" else ssl.SSLContext(
            ssl.PROTOCOL_TLS_CLIENT)
        if target.scheme == "https":        # Serve checks this certificate, so a bad one is a dead link
            context.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)      # no stricter than Serve
        else:                               # https+insecure: Serve takes any certificate
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        sock.settimeout(_left(deadline))
        return context.wrap_socket(sock, server_hostname=target.host)
    except BaseException:
        sock.close()
        raise


def _head(raw):
    """The status line and headers -> (status, {lower case name: [values]}). ValueError when it is not HTTP."""
    lines = raw.decode("latin-1").splitlines()
    first = _STATUS_RE.fullmatch(lines[0]) if lines else None
    if first is None:
        raise ValueError("not HTTP")
    headers = {}
    for line in lines[1:]:
        name, _sep, value = line.partition(":")
        headers.setdefault(name.strip().lower(), []).append(value.strip())
    return int(first.group(1)), headers


def _is_html(headers):
    kind = (headers.get("content-type") or [""])[0].partition(";")[0].strip().lower()
    return kind in ("text/html", "application/xhtml+xml")


def _whole(headers, body):
    """Is all of the body here? Only by its Content-Length: an app may leave the connection open after it."""
    length = (headers.get("content-length") or [""])[0]
    return length.isascii() and length.isdigit() and len(length) < 10 and len(body) >= int(length)


def _ask(target, path, deadline):
    """One GET -> (status, headers, body). The body is read only where it decides something, the
    HTML of a 401 or 403, and then only its start. OSError or ValueError without a whole answer."""
    link = urlsplit(target.url)
    # The host name and the two X-Forwarded lines are what Serve sends too: an app may build its
    # redirect from them, or refuse a name it does not know. Who is asking is never made up.
    request = ("GET %s HTTP/1.1\r\nHost: %s\r\nX-Forwarded-Host: %s\r\nX-Forwarded-Proto: %s\r\n"
               "Accept: text/html,application/xhtml+xml;q=0.9,*/*;q=0.1\r\nAccept-Encoding: identity\r\n"
               "User-Agent: Nadi\r\nConnection: close\r\n\r\n" % (path, link.netloc, link.netloc, link.scheme))
    with _connect(target, deadline) as sock:
        sock.settimeout(_left(deadline))
        sock.sendall(request.encode("ascii"))
        data, room, head = b"", READ_MAX, None
        while True:
            end = _HEAD_END.search(data) if head is None else None
            if end:
                status, headers = _head(data[:end.start()])
                data = data[end.end():]
                if 100 <= status < 200:
                    continue                    # "100 Continue" and the like: the answer comes after it
                head = status, headers
                if status not in (401, 403) or not _is_html(headers):
                    return status, headers, b""
            chunk = b""
            try:
                if room > 0 and not (head and _whole(head[1], data)):
                    sock.settimeout(_left(deadline))
                    chunk = sock.recv(min(4096, room))
            except OSError:
                if head is None:
                    raise
            if not chunk:
                if head is None:
                    raise ValueError("no whole answer")
                return head[0], head[1], data
            room -= len(chunk)
            data += chunk


def _plain(address):
    """An address as a browser reads it before it resolves it: no line breaks or tabs, "\\" is "/",
    and `%2e` in a dot segment is a dot."""
    address = re.sub(r"[\t\r\n]", "", address.strip(_AROUND))
    end = re.search(r"[?#]|$", address).start()
    path = re.sub(r"^//+", "//", address[:end].replace("\\", "/"))
    path = _DOTS_RE.sub(lambda m: re.sub("%2e", ".", m.group(0), flags=re.I), path)
    return path + address[end:]


def _follow(where, onward):
    """Where a browser at the address `where` goes when it is sent to `onward`. `.` and `..` are gone
    from the answer's path, also from that of a whole address, which urljoin leaves as it is."""
    parts = urlsplit(urljoin(where, _plain(onward)))
    out = []
    steps = parts.path.split("/")[1:]
    for i, step in enumerate(steps):
        if step not in (".", ".."):
            out.append(step)
            continue
        if step == ".." and out:
            out.pop()
        if i == len(steps) - 1:
            out.append("")                      # "/a/.." is the folder "/"
    return urlunsplit(parts._replace(path="/" + "/".join(out)))


def _behind(target, where):
    """The local path Serve asks for when a browser asks for the address `where`, or None when
    `where` is not this link's own address and handler."""
    where = _follow(where, where)
    link, at = urlsplit(target.url), urlsplit(where)
    default = {"http": 80, "https": 443}
    if at.scheme != link.scheme or at.hostname != link.hostname or at.username is not None:
        return None
    if (default[at.scheme] if at.port is None else at.port) != (link.port or default[link.scheme]):
        return None
    base, path = link.path.rstrip("/"), at.path or "/"
    if path != base and not path.startswith(base + "/"):
        return None                             # another handler's, or nobody's
    rest = path[len(base):]                     # Serve takes the handler's path away and puts its target's there
    local = target.path.rstrip("/") + rest if rest else target.path or "/"
    if at.query:
        local += "?" + at.query
    return local if _LOCAL_PATH_RE.fullmatch(local) else None


def _asks_for_login(headers):
    """Does the browser itself ask for a name and a password on this answer?"""
    return any(_LOGIN_RE.search(value) for value in headers.get("www-authenticate", ()))


def _sends_on(body):
    """Where `<meta http-equiv="refresh">` sends the browser, or None."""
    for tag in _META_RE.findall(body):
        to = _REFRESH_TO_RE.search(tag) if _REFRESH_RE.search(tag) else None
        if to:
            return html.unescape(to.group(1).decode("latin-1"))
    return None


def page_at(target, timeout=CHECK_S):
    """Does this link open a page? True, False (something else answers), or None (no answer, or a
    5xx: the app may only be starting). See "The check" at the top. Never raises."""
    deadline = time.monotonic() + timeout
    where = target.url
    try:
        for _hop in range(HOPS_MAX + 1):
            path = _behind(target, where)
            if path is None:
                return False
            status, headers, body = _ask(target, path, deadline)
            if 200 <= status < 300:
                return _is_html(headers)
            if status >= 500:
                return None
            if status in (301, 302, 303, 307, 308):
                onward = (headers.get("location") or [None])[0]
            elif status in (401, 403):
                if _asks_for_login(headers) or _PASSWORD_RE.search(body):
                    return True
                onward = _sends_on(body)
            else:
                return False
            if not onward:
                return False
            where = _follow(where, onward)
        return False
    except (OSError, ValueError):
        return None
    except Exception as exc:  # noqa: BLE001 - only the kind of error: its text could quote the answer
        log_once("open-check", "open: a link could not be checked (%s)" % type(exc).__name__)
        return None


def look_at_all(targets):
    """{Target: page_at's answer}, a few at a time. Daemon threads: a hanging port never holds up a stop."""
    todo, found = collections.deque(targets), {}

    def work():
        while True:
            try:
                target = todo.popleft()
            except IndexError:
                return
            found[target] = page_at(target)

    threads = [threading.Thread(target=work, name="nadi-open-check", daemon=True)
               for _ in range(min(CHECKERS, len(targets)))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return found


def link_for_port(links_state, port):
    """The link Serve gives for a page served from 127.0.0.1:<port>, or None. For the containers:
    `port` is a port a container publishes. A new dict each time; never raises."""
    try:
        link = links_state["ports"].get(port)
    except (TypeError, KeyError, AttributeError):
        return None
    return dict(link) if isinstance(link, dict) else None


def _probe_port(url):
    try:
        parts = urlsplit(url)
        port = parts.port
    except (ValueError, TypeError):
        return None
    if parts.scheme != "http":
        return None
    return 80 if port is None else port


class Links:
    """The links of one Nadi: the settings' own, and what Serve says (`state`, every 5 minutes)."""

    def __init__(self, watch, own_port=None, siblings=None):
        """`siblings(port)` gives the other ports of the one container that publishes `port`
        (Containers.siblings); without it, nothing takes a sibling's link."""
        self.siblings = siblings or (lambda port: ())
        self.waiting = False            # at the last look, a port without a link did not answer
        self._good = {}                 # Target -> how many looks in a row found no page since the last good one
        table = watch.get("open")
        self.serve_on = bool(table and table.get("serve"))
        self.own_port = own_port
        self.state = dict(EMPTY)
        self.service_open = {s["key"]: s["open"] for s in watch.get("services") or () if s.get("open")}
        self.door_open = {d["key"]: d["open"] for d in watch.get("doors") or () if d.get("open")}
        self.probe_port = {}
        for spec in watch.get("services") or ():
            if spec.get("scope") == "probe":
                port = _probe_port(spec.get("url"))
                if port:
                    self.probe_port[spec["key"]] = port

    def check(self, targets):
        """Look behind every link of read_serve's list -> {local port: link}, only where a page
        answers or answered at one of the last looks. Uses the network (this machine only) and
        takes a while: never call it with a lock held."""
        if len(targets) > TARGETS_MAX:
            log_once("open-many", "open: Serve has more than %d links; the rest are left out" % TARGETS_MAX)
            targets = targets[:TARGETS_MAX]
        found = look_at_all(targets)
        good, ports = {}, {}
        for target in targets:
            misses = 0 if found.get(target) else self._good.get(target, MISSES_MAX) + 1
            if misses < MISSES_MAX:
                good[target] = misses
                ports.setdefault(target.port, target.link)
        self._good = good
        self.waiting = any(found.get(t) is None and t.port not in ports for t in targets)
        return ports

    def refresh(self, ports, owners):
        """Keep one look's result: `ports` from check (None: no links from Serve), `owners`
        {local port: service key} from collect.port_services."""
        if ports is None:
            self.state = dict(EMPTY)
        else:
            self.state = {"ok": True, "ports": ports, "owners": dict(owners or {})}

    def rename(self, old, new):
        """A service goes by another key from now on: its link goes with it, without waiting for a look."""
        state = self.state
        self.state = dict(state, owners={port: new if key == old else key for port, key in state["owners"].items()})

    def for_service(self, entry):
        """`open` for one entry of `services` (watched, probe or found)."""
        key = entry.get("key")
        if not entry.get("found") and key in self.service_open:
            return {"url": self.service_open[key], "from": "settings", "public": None}
        if not self.serve_on:
            return None
        state = self.state
        if entry.get("scope") == "probe":
            own = [self.probe_port[key]] if key in self.probe_port else []
        else:
            own = sorted(p for p, owner in state["owners"].items() if owner == key)
        links = [link_for_port(state, p) for p in own if p in state["ports"]]
        if links:
            links.sort(key=lambda link: not link["url"].startswith("https:"))
            return links[0]
        near = {p for port in own for p in self.siblings(port) if p in state["ports"]}
        return link_for_port(state, near.pop()) if len(near) == 1 else None     # two pages: nothing decides

    def for_door(self, spec):
        """`open` for one door: only from the settings."""
        url = self.door_open.get(spec.get("key"))
        return {"url": url, "from": "settings", "public": None} if url else None
