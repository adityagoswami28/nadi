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
   The port is then matched to what listens there:
   - a process of Nadi's own account that runs in a watched or found service (the socket table
     and `/proc/<pid>/cgroup`, collect.port_services), for that service;
   - a probe whose `url` uses that port, for that probe;
   - a container that publishes it: the containers' code asks `link_for_port` (below).
3. Nothing found: None. Nadi never guesses. A door gets a link only from the settings.

Serve's answer is read defensively. `tailscale` missing, logged out or refusing, or JSON in a shape
Nadi does not understand: no links from Serve, one line in Nadi's log, never a crash. Unknown keys
are ignored. Handlers that serve files or text, or pass to another machine, are left out quietly.

For the containers (F4):

    links.link_for_port(links_state, port) -> {"url", "from", "public"} | None

`links_state` is `Links.state` (an App keeps it as `app.links.state`); `port` is a TCP port the
container publishes on the server. The answer is the link Serve gives for `127.0.0.1:<port>`, a
new dict each time, or None. It never raises.
"""

import json
import re
from urllib.parse import urlsplit

from . import config, slow
from .util import ConfigError, log_once

LOOK_S = 300
ASK_S = 8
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
    """One Serve config (`TCP`, `Web`, `AllowFunnel`) -> [(rank, local port, link)]."""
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
            target = local_port(handler.get("Proxy"))
            if target is None or not _PATH_RE.fullmatch(path):
                continue                        # files, text, another machine, an odd path
            url = base + path
            try:
                config.check_open(url, "serve")
            except ConfigError:
                continue
            rank = (scheme != "https", path != "/", len(path), port, url)
            out.append((rank, target, {"url": url, "from": "serve", "public": public}))
    return out


def parse_serve(data, own_port=None):
    """`tailscale serve status --json` (decoded) -> {local port: link}. Raises Unexpected."""
    if data is None:
        return {}
    data = _table(data)
    configs = [data]
    for name in ("Foreground", "Services"):     # a foreground `tailscale serve`, Serve's named services
        configs += list(_table(data.get(name)).values())
    found = []
    for cfg in configs:
        found += _handlers(cfg)
    best = {}
    for _rank, target, link in sorted(found, key=lambda one: one[0]):
        if target != own_port:
            best.setdefault(target, link)
    return best


def read_serve(own_port=None):
    """Ask Tailscale once. {local port: link}, or None when there are no links from Serve."""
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
        return {}                               # nothing is served
    try:
        return parse_serve(json.loads(text), own_port)
    except (ValueError, RecursionError):        # Unexpected is a ValueError, and so is bad JSON
        log_once("open-serve-shape", "open: tailscale serve status answered in a shape Nadi does not know; "
                                     "no links from Serve")
        return None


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

    def __init__(self, watch, own_port=None):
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

    def refresh(self, ports, owners):
        """Keep one look's result: `ports` from read_serve (None: no links from Serve), `owners`
        {local port: service key} from collect.port_services."""
        if ports is None:
            self.state = dict(EMPTY)
        else:
            self.state = {"ok": True, "ports": ports, "owners": dict(owners or {})}

    def for_service(self, entry):
        """`open` for one entry of `services` (watched, probe or found)."""
        key = entry.get("key")
        if not entry.get("found") and key in self.service_open:
            return {"url": self.service_open[key], "from": "settings", "public": None}
        if not self.serve_on:
            return None
        state = self.state
        if entry.get("scope") == "probe":
            return link_for_port(state, self.probe_port.get(key))
        ports = sorted(p for p, owner in state["owners"].items() if owner == key and p in state["ports"])
        links = [link_for_port(state, p) for p in ports]
        links.sort(key=lambda link: not link["url"].startswith("https:"))
        return links[0] if links else None

    def for_door(self, spec):
        """`open` for one door: only from the settings."""
        url = self.door_open.get(spec.get("key"))
        return {"url": url, "from": "settings", "public": None} if url else None
