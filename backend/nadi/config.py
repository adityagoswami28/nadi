"""Settings: what this server is, and what Nadi watches on it.

Everything that differs from one server to the next lives in ONE settings file
(TOML, see `nadi.example.toml`): the addresses Nadi listens on, the names a
browser may use for it, and the lists of services, doors and jobs to watch.
The environment variable NADI_CONFIG says where that file is.

- No NADI_CONFIG, or no file there: Nadi starts with the safe defaults below
  (this machine only, watching SSH).
- A file that is there but wrong (a typo, an unknown key, a bad address) stops
  Nadi with a message that names the file and the problem. A typo must never
  quietly turn into "watch nothing" or "listen somewhere else".

A few environment variables override single values; see `Settings.from_env`.
Nothing here ever comes from an HTTP request.
"""

import copy
import ipaddress
import os
import re

from . import actions, alerts, rules
from .util import ConfigError

try:
    import tomllib
except ImportError:             # Python older than 3.11. __main__ says so and stops.
    tomllib = None

DEFAULT_PORT = 10800
DEFAULT_BIND = ("127.0.0.1",)

# Host names a browser may always use to reach Nadi. The settings file adds this
# server's own names. Anything else is refused (403), which stops a hostile web
# page from reaching Nadi through DNS rebinding.
LOCAL_HOSTS = ("127.0.0.1", "localhost")

# What Nadi watches when the settings file does not say (or there is no file).
DEFAULT_WATCH = {
    # scope: "user" (systemd user unit), "system", or "probe" (an HTTP health check)
    "services": [],
    # The ways into the server. check: "port" (something listens on that TCP
    # port), "tailscale" (the tailnet is up), "lan" (the home network answers).
    "doors": [
        {"key": "ssh", "label": "SSH", "what": "Terminal login", "check": "port", "port": 22},
    ],
    # Timers. "unit" is the name shared by X.timer and X.service.
    # max_age_h: complain when the last run is older than this.
    "jobs": [],
    # Biggest folders under "base" ("~" is the home of the user Nadi runs as).
    "folders": {"base": "~", "top": 10, "every_s": 3600, "first_after_s": 60, "timeout_s": 180},
    # Where to ping to see if the internet answers. The gateway is found by itself.
    "ping": {"internet": "1.1.1.1"},
    # The three tables below are checked by the module that uses them; see each one's check_settings.
    # They are filled in by check_watch, so every watch dict has them.
}

_TABLES = ("server", "services", "doors", "jobs", "folders", "ping", "thresholds", "alerts", "actions", "deploy")
_SERVER_KEYS = ("name", "bind", "port", "hosts")
_SERVICE_KEYS = ("key", "label", "what", "scope", "unit", "url", "expect")
_DOOR_KEYS = ("key", "label", "what", "check", "port")
_JOB_KEYS = ("key", "label", "what", "unit", "scope", "max_age_h")
_FOLDER_KEYS = ("base", "top", "every_s", "first_after_s", "timeout_s")
_PING_KEYS = ("internet",)

_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_UNIT_RE = re.compile(r"^[A-Za-z0-9@_.:\-]{1,128}$")
_HOST_RE = re.compile(r"^[a-z0-9_.:\-]{1,253}$")


class Settings:
    def __init__(self, bind, port, web, data, root, hosts, name=None, source=None):
        self.bind = bind          # list of IP address strings
        self.port = port
        self.web = web            # folder with the frontend
        self.data = data          # folder Nadi may write to (the only one)
        self.root = root          # prefix for /proc and /sys reads
        self.hosts = hosts        # set of allowed Host names (lower case)
        self.name = name          # display name for the server; None = the machine's hostname
        self.source = source      # one line for the log: where the settings came from

    @classmethod
    def from_env(cls, env=None, server=None):
        """The settings from the `[server]` table of the file, with the environment on top.

        NADI_BIND, NADI_PORT and NADI_HOSTS replace the file's bind, port and hosts.
        NADI_WEB, NADI_DATA and NADI_ROOT (folders) only exist as environment variables.
        """
        env = os.environ if env is None else env
        server = server or {}

        if (env.get("NADI_BIND") or "").strip():
            bind = parse_bind(env["NADI_BIND"])
        else:
            bind = list(server.get("bind") or DEFAULT_BIND)

        port_text = (env.get("NADI_PORT") or "").strip()
        if port_text:
            try:
                port = int(port_text)
            except ValueError:
                raise ConfigError("NADI_PORT must be a number, not %r" % port_text)
            if not 1 <= port <= 65535:
                raise ConfigError("NADI_PORT must be between 1 and 65535, not %d" % port)
        else:
            port = server.get("port") or DEFAULT_PORT

        backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        web = env.get("NADI_WEB") or os.path.join(backend_dir, "..", "web")
        web = os.path.abspath(os.path.expanduser(web))
        data = env.get("NADI_DATA") or os.path.join("~", "nadi", "data")
        data = os.path.abspath(os.path.expanduser(data))
        root = env.get("NADI_ROOT") or "/"

        hosts = set(LOCAL_HOSTS)
        if (env.get("NADI_HOSTS") or "").strip():
            names = env["NADI_HOSTS"].split(",")
        else:
            names = server.get("hosts") or []
        for name in names:
            name = name.strip().lower().rstrip(".")
            if name:
                hosts.add(name)
        # The addresses Nadi listens on are always fine as a Host (an IP
        # address can't be rebound the way a DNS name can).
        for addr in bind:
            hosts.add(addr.lower())
        return cls(bind, port, web, data, root, hosts, name=server.get("name"))


def parse_bind(value, source="NADI_BIND"):
    """IP addresses, as a list or as comma-separated text. Refuses 0.0.0.0, :: and anything not an IP.

    Why so strict: a program can be reached on the addresses it binds, and on no others.
    Nadi has no login, so the bind list is its front door. "Every address" would open it
    on every network the machine is on, the home Wi-Fi and its guests included.
    """
    parts = value if isinstance(value, (list, tuple)) else (value or "").split(",")
    out = []
    for part in parts:
        if not isinstance(part, str):
            raise ConfigError("%s has %r, which is not an IP address in quotes" % (source, part))
        part = part.strip()
        if not part:
            continue
        try:
            ip = ipaddress.ip_address(part.strip("[]"))
        except ValueError:
            raise ConfigError(
                "%s has %r, which is not an IP address. "
                "Use addresses like 127.0.0.1 and 100.64.0.10" % (source, part))
        if ip.is_unspecified:
            raise ConfigError(
                "%s has %s, which means every network this machine is on. "
                "Nadi refuses that: it has no login. "
                "List exact addresses instead, like 127.0.0.1 and 100.64.0.10" % (source, part))
        text_ip = str(ip)
        if text_ip not in out:
            out.append(text_ip)
    if not out:
        raise ConfigError("%s is empty. Use for example 127.0.0.1" % source)
    return out


def ensure_data_dir(path):
    """Create the data folder (mode 700) if it is missing."""
    if not os.path.isdir(path):
        os.makedirs(path, mode=0o700, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


# ---------------------------------------------------------------- the settings file


def load(env=None):
    """Everything Nadi needs to start: (settings, watch)."""
    env = os.environ if env is None else env
    path = (env.get("NADI_CONFIG") or "").strip()
    found = None
    if path:
        path = os.path.abspath(os.path.expanduser(path))
        found = read_file(path)
    if found is None:
        settings = Settings.from_env(env)
        watch = default_watch()
        if path:
            settings.source = "the built-in defaults (there is no settings file at %s)" % path
        else:
            settings.source = "the built-in defaults (NADI_CONFIG is not set)"
    else:
        settings = Settings.from_env(env, found["server"])
        watch = found["watch"]
        settings.source = "the settings file %s" % path
    return settings, watch


def default_watch():
    watch = copy.deepcopy(DEFAULT_WATCH)
    watch["thresholds"] = rules.check_thresholds(None)
    watch["alerts"] = alerts.check_settings(None)
    watch["actions"] = actions.check_settings(None)
    return watch


def read_file(path):
    """Read and check a settings file.

    Returns {"server": {...}, "watch": {...}, "deploy": {...}}, or None when there
    is no file at `path`. Anything wrong with a file that is there raises ConfigError.
    `deploy` is handed back as written: only deploy.sh reads it.
    """
    if tomllib is None:
        raise ConfigError("reading %s needs Python 3.11 or newer" % path)
    try:
        with open(path, "rb") as fh:
            raw = tomllib.load(fh)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError("the settings file %s can't be read (%s)" % (path, exc.strerror or exc))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError("the settings file %s is not valid TOML: %s" % (path, exc))
    try:
        _known_keys(raw, _TABLES, "the file", "table")
        deploy = raw.get("deploy", {})
        if not isinstance(deploy, dict):
            raise ConfigError("[deploy] must be a table")
        return {"server": check_server(raw.get("server", {})), "watch": check_watch(raw), "deploy": deploy}
    except ConfigError as exc:
        raise ConfigError("the settings file %s has a problem: %s" % (path, exc))


def _known_keys(table, allowed, where, word="key"):
    for key in table:
        if key not in allowed:
            raise ConfigError("%s has an unknown %s %r (known: %s)" % (where, word, key, ", ".join(allowed)))


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)       # in Python, True is also an int


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _text(table, key, where, required=False):
    value = table.get(key)
    if value is None:
        if required:
            raise ConfigError("%s needs %s" % (where, key))
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("%s: %s must be text in quotes" % (where, key))
    return value


def check_server(table):
    """The `[server]` table -> {"name", "bind", "port", "hosts"}; None for what is not set."""
    if not isinstance(table, dict):
        raise ConfigError("[server] must be a table")
    _known_keys(table, _SERVER_KEYS, "[server]")
    out = {"name": _text(table, "name", "[server]"), "bind": None, "port": None, "hosts": None}
    if out["name"] is not None:
        out["name"] = out["name"].strip()[:64]
    if "bind" in table:
        if not isinstance(table["bind"], list):
            raise ConfigError('[server] bind must be a list, like ["127.0.0.1", "100.64.0.10"]')
        out["bind"] = parse_bind(table["bind"], "[server] bind")
    if "port" in table:
        port = table["port"]
        if not _is_int(port) or not 1 <= port <= 65535:
            raise ConfigError("[server] port must be a number between 1 and 65535, not %r" % (port,))
        out["port"] = port
    if "hosts" in table:
        if not isinstance(table["hosts"], list):
            raise ConfigError('[server] hosts must be a list, like ["homelab", "homelab.example.ts.net"]')
        hosts = []
        for name in table["hosts"]:
            clean = name.strip().lower().rstrip(".") if isinstance(name, str) else ""
            if not _HOST_RE.match(clean):
                raise ConfigError("[server] hosts has %r, which is not a host name" % (name,))
            hosts.append(clean)
        out["hosts"] = hosts
    return out


def _entries(raw, name, allowed):
    """The entries of one `[[list]]`, each checked for the basics every entry needs."""
    items = raw.get(name)
    if not isinstance(items, list):
        raise ConfigError("%s must be a list of [[%s]] entries (or %s = [] for none)" % (name, name, name))
    seen = set()
    for n, item in enumerate(items, 1):
        where = "[[%s]] entry %d" % (name, n)
        if not isinstance(item, dict):
            raise ConfigError("%s must be a table" % where)
        key = item.get("key")
        if not isinstance(key, str) or not _KEY_RE.match(key):
            raise ConfigError('%s needs key = "a-short-name" (letters, digits, . _ -)' % where)
        where = '%s ("%s")' % (where, key)
        if key in seen:
            raise ConfigError("%s: this key is used twice" % where)
        seen.add(key)
        _known_keys(item, allowed, where)
        _text(item, "label", where, required=True)
        _text(item, "what", where)
        yield where, dict(item)


def _unit(item, where, hint=""):
    unit = item.get("unit")
    if not isinstance(unit, str) or not _UNIT_RE.match(unit):
        raise ConfigError("%s needs unit = a systemd unit name%s" % (where, hint))
    return unit


def check_watch(raw):
    """The watch lists of a settings file (already parsed), checked. What the file leaves out
    takes its default. Raises ConfigError on the first thing that is wrong."""
    watch = default_watch()

    if "services" in raw:
        watch["services"] = []
        for where, item in _entries(raw, "services", _SERVICE_KEYS):
            scope = item.get("scope")
            if scope in ("user", "system"):
                _unit(item, where, ', like "docker.service"')
                if "url" in item or "expect" in item:
                    raise ConfigError('%s: url and expect are only for scope = "probe"' % where)
            elif scope == "probe":
                # Plain http only: a probe is for a health page on this machine or this network.
                url = item.get("url")
                if not isinstance(url, str) or not url.startswith("http://"):
                    raise ConfigError('%s needs url = "http://..." (the health address to ask)' % where)
                if "unit" in item:
                    raise ConfigError('%s: unit is not for scope = "probe"' % where)
                expect = item.get("expect", {})
                if not isinstance(expect, dict) or not all(
                        isinstance(v, (str, int, float, bool)) for v in expect.values()):
                    raise ConfigError('%s: expect must be a table of plain values, like { status = "ok" }' % where)
            else:
                raise ConfigError('%s: scope must be "user", "system" or "probe", not %r' % (where, scope))
            watch["services"].append(item)

    if "doors" in raw:
        watch["doors"] = []
        for where, item in _entries(raw, "doors", _DOOR_KEYS):
            check = item.get("check")
            if check == "port":
                port = item.get("port")
                if not _is_int(port) or not 1 <= port <= 65535:
                    raise ConfigError("%s needs port = a number between 1 and 65535" % where)
            elif check in ("tailscale", "lan"):
                if "port" in item:
                    raise ConfigError('%s: port is only for check = "port"' % where)
            else:
                raise ConfigError('%s: check must be "port", "tailscale" or "lan", not %r' % (where, check))
            watch["doors"].append(item)

    if "jobs" in raw:
        watch["jobs"] = []
        for where, item in _entries(raw, "jobs", _JOB_KEYS):
            unit = _unit(item, where, ' (the name its .timer and .service share, like "backup")')
            if unit.endswith((".timer", ".service")):
                raise ConfigError("%s: give unit without .timer or .service (Nadi looks at both)" % where)
            if item.get("scope") not in ("user", "system"):
                raise ConfigError('%s: scope must be "user" or "system", not %r' % (where, item.get("scope")))
            if "max_age_h" in item and not (_is_number(item["max_age_h"]) and item["max_age_h"] > 0):
                raise ConfigError("%s: max_age_h must be a number of hours above 0" % where)
            watch["jobs"].append(item)

    if "folders" in raw:
        table = raw["folders"]
        if not isinstance(table, dict):
            raise ConfigError("[folders] must be a table")
        _known_keys(table, _FOLDER_KEYS, "[folders]")
        _text(table, "base", "[folders]")
        if "top" in table and not (_is_int(table["top"]) and 1 <= table["top"] <= 100):
            raise ConfigError("[folders] top must be a number between 1 and 100")
        for key in ("every_s", "first_after_s", "timeout_s"):
            if key in table and not (_is_number(table[key]) and table[key] >= (0 if key == "first_after_s" else 1)):
                raise ConfigError("[folders] %s must be a number of seconds" % key)
        watch["folders"].update(table)

    if "ping" in raw:
        table = raw["ping"]
        if not isinstance(table, dict):
            raise ConfigError("[ping] must be a table")
        _known_keys(table, _PING_KEYS, "[ping]")
        if "internet" in table:
            # An address, not a name: with the internet down a name could not be looked up at all.
            try:
                if not isinstance(table["internet"], str):
                    raise ValueError("not text")
                ipaddress.ip_address(table["internet"])
            except ValueError:
                raise ConfigError('[ping] internet must be an IP address in quotes, like "1.1.1.1"')
        watch["ping"].update(table)

    # Each of these is checked by the module that uses it. With no table: the defaults (all off).
    watch["thresholds"] = rules.check_thresholds(raw.get("thresholds"))
    watch["alerts"] = alerts.check_settings(raw.get("alerts"))
    watch["actions"] = actions.check_settings(raw.get("actions"))
    return watch
