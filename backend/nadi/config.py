"""Settings: what this server is, and what Nadi watches on it.

Everything that differs from one server to the next lives in ONE settings file
(TOML, see `nadi.example.toml`): the addresses Nadi listens on, the names a
browser may use for it, and the lists of services, doors, shares and jobs to watch.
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
import urllib.parse

from . import actions, alerts, demos, rules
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
    # Network folders (Samba shares) the page can open. None unless the file names some.
    "shares": [],
    # Timers. "unit" is the name shared by X.timer and X.service.
    # max_age_h: complain when the last run is older than this.
    "jobs": [],
    # Biggest folders under "base" ("~" is the home of the user Nadi runs as).
    "folders": {"base": "~", "top": 10, "every_s": 3600, "first_after_s": 60, "timeout_s": 180},
    # Where to ping to see if the internet answers. The gateway is found by itself.
    "ping": {"internet": "1.1.1.1"},
    # thresholds, alerts and actions are checked by the module that uses them (each one's
    # check_settings); discover, open, containers, rewind and restart_window here. All are filled in by
    # default_watch and check_watch, so every watch dict has them: None means off.
}

_TABLES = ("server", "services", "doors", "shares", "jobs", "folders", "ping", "thresholds", "alerts",
           "actions", "discover", "open", "containers", "rewind", "restart_window", "deploy")
_SERVER_KEYS = ("name", "bind", "port", "hosts")
_SERVICE_KEYS = ("key", "label", "what", "scope", "unit", "url", "expect", "buttons", "open")
_DOOR_KEYS = ("key", "label", "what", "check", "port", "open")
_SHARE_KEYS = ("key", "label", "what", "share", "host", "address", "user", "path", "port")
_JOB_KEYS = ("key", "label", "what", "unit", "scope", "max_age_h", "run")
_FOLDER_KEYS = ("base", "top", "every_s", "first_after_s", "timeout_s")
_PING_KEYS = ("internet",)
_DISCOVER_KEYS = ("never",)
_OPEN_KEYS = ("serve",)
_CONTAINER_KEYS = ("restart", "what")
_REWIND_KEYS = ("keep_days",)
_WINDOW_KEYS = ("minutes", "names", "hermes", "t3", "ignore")

# A service Nadi found by itself (`[discover]`) gets the key "auto." + its unit's name, tidied.
# A key in the settings file may never start that way, so the two can never be the same.
FOUND_PREFIX = "auto."
DISCOVER_NEVER_MAX = 64
REWIND_DAYS = 7                 # [rewind] keep_days when the table does not say
REWIND_DAYS_MAX = 30
WINDOW_MINUTES = 30             # [restart_window] minutes when the table does not say
WINDOW_MINUTES_RANGE = (5, 720)
WINDOW_FOLDERS = {"hermes": "~/.hermes", "t3": "~/.t3/userdata"}
WINDOW_IGNORE_MAX = 64
# Docker's own rule for a container's name. A name is all a restart request carries.
CONTAINER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}")
CONTAINER_WHAT_MAX = 200
# An `open` address: the page puts it in a link. http or https, a host, and only characters an
# address is made of: no login, no spaces, no quotes, nothing that could be script or markup.
OPEN_MAX = 512
_OPEN_RE = re.compile(r"https?://(?:[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:.]{2,45}\])"
                      r"(?::[0-9]{1,5})?(?:[/?#][A-Za-z0-9._~%:@/+?=&#!$,;*\-]*)?")

_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}\Z")        # \Z: a plain $ would let a line end through
# A unit's name as systemd writes it, escapes (`\x2d`) included. Never one that could be read as an
# option (a leading -) or as a pattern (* ? [ ]), and no line end (\Z, not $).
_UNIT_RE = re.compile(r"^(?!-)[A-Za-z0-9@_.:\\\-]{1,128}\Z")
_HOST_RE = re.compile(r"^[a-z0-9_.:\-]{1,253}$")

# A share's name, host and user end up in a link that a device opens, so only characters that
# mean nothing special in an address are let in: no @ / : ? # % and no line ends. A name may
# hold spaces (share_links writes them as %20).
_SHARE_RE = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_. \-]{0,78}[A-Za-z0-9_.\-])?")
_SHARE_USER_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}")
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?"
_SHARE_HOST_RE = re.compile(r"%s(?:\.%s)*" % (_LABEL, _LABEL))
SMB_PORT = 445


class Settings:
    def __init__(self, bind, port, web, data, root, hosts, name=None, source=None, file=None):
        self.bind = bind          # list of IP address strings
        self.port = port
        self.web = web            # folder with the frontend
        self.data = data          # folder Nadi may write to (with [actions.watch], also the settings file)
        self.root = root          # prefix for /proc and /sys reads
        self.hosts = hosts        # set of allowed Host names (lower case)
        self.name = name          # display name for the server; None = the machine's hostname
        self.source = source      # one line for the log: where the settings came from
        self.file = file          # the settings file's full path; None = there is none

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
        settings.file = path
    return settings, watch


def default_watch():
    watch = copy.deepcopy(DEFAULT_WATCH)
    watch["thresholds"] = rules.check_thresholds(None)
    watch["alerts"] = alerts.check_settings(None)
    watch["actions"] = actions.check_settings(None)
    for name in ("discover", "open", "containers", "rewind", "restart_window"):
        watch[name] = None              # off without its table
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
            data = fh.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError("the settings file %s can't be read (%s)" % (path, exc.strerror or exc))
    return check_bytes(data, path)


def check_bytes(data, path):
    """The same checks for a file that is not in its place yet (settings_file.py): `data` is its
    whole content, `path` only the name the messages use."""
    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, RecursionError) as exc:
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
        if name == "services" and key.lower().startswith(FOUND_PREFIX):
            raise ConfigError('%s: a key may not start with "%s". Nadi gives that to the services it finds by '
                              "itself ([discover]), so the two can never be mixed up" % (where, FOUND_PREFIX))
        _text(item, "label", where, required=True)
        _text(item, "what", where)
        yield where, dict(item)


def _unit(item, where, hint=""):
    unit = item.get("unit")
    if not isinstance(unit, str) or not _UNIT_RE.match(unit):
        raise ConfigError("%s needs unit = a systemd unit name%s" % (where, hint))
    return unit


def _check_buttons(item, where):
    """`buttons` of one `[[services]]` entry: what a person may do to it from the page."""
    buttons = actions.check_buttons(item["buttons"], where + ":")
    if not buttons:
        return
    if item.get("scope") != "user":
        # A system unit needs root, which Nadi does not have. A probe is an address, not a unit.
        raise ConfigError('%s: buttons are only for scope = "user"' % where)
    if not demos.unit_ok(item["unit"]):
        raise ConfigError("%s: buttons need a unit name that ends in .service, with plain letters, digits "
                          "and : _ . @ -" % where)


def _check_share(item, where):
    """One `[[shares]]` entry, checked -> a dict with every key it may have (None when not given).

    The messages never repeat a refused value: someone may have tried "name:password" in it,
    and this text ends up in the log.
    """
    if not isinstance(item.get("share"), str) or not _SHARE_RE.fullmatch(item["share"]):
        raise ConfigError("%s needs share = the Samba share's name (letters, digits, spaces and . _ -)" % where)
    if (not isinstance(item.get("host"), str) or len(item["host"]) > 253
            or not _SHARE_HOST_RE.fullmatch(item["host"])):
        raise ConfigError('%s needs host = the server\'s name on its own, like "homeserver.example.ts.net"' % where)
    if "address" in item:
        try:
            if not isinstance(item["address"], str):
                raise ValueError("not text")
            ipaddress.IPv4Address(item["address"])
        except ValueError:
            raise ConfigError('%s: address must be an IPv4 address in quotes, like "100.101.102.103"' % where)
    if "user" in item and not (isinstance(item["user"], str) and _SHARE_USER_RE.fullmatch(item["user"])):
        raise ConfigError("%s: user must be a login name on its own (letters, digits and . _ -), "
                          "never with a password" % where)
    path = item.get("path")
    if "path" in item:
        if not isinstance(path, str) or not path.startswith("/") or not path.isprintable() \
                or ".." in path.split("/"):
            raise ConfigError('%s: path must be a full folder name on the server, like "/mnt/photos"' % where)
        path = "/" + "/".join(part for part in path.split("/") if part not in ("", "."))     # as the kernel writes it
    port = item.get("port", SMB_PORT)
    if not _is_int(port) or not 1 <= port <= 65535:
        raise ConfigError("%s: port must be a number between 1 and 65535" % where)
    return {"key": item["key"], "label": item["label"], "what": item.get("what", ""), "share": item["share"],
            "host": item["host"], "address": item.get("address"), "user": item.get("user"), "path": path,
            "port": port}


def share_links(spec):
    """The two addresses that open a checked share: {"computer", "phone"}. Never a password.

    A computer goes straight to the share. A phone gets the bare server address, the form
    Apple documents for the Files app, which lists the shares once you are signed in.
    """
    port = "" if spec["port"] == SMB_PORT else ":%d" % spec["port"]
    user = spec["user"] + "@" if spec["user"] else ""
    return {"computer": "smb://%s%s%s/%s" % (user, spec["host"], port, urllib.parse.quote(spec["share"], safe="")),
            "phone": "smb://%s%s" % (spec["address"] or spec["host"], port)}


def check_open(value, where):
    """`open` of a `[[services]]` or `[[doors]]` entry: the address of its page, as the page will link it.

    The message never repeats a refused value: someone may have tried a login in it.
    """
    ok = isinstance(value, str) and len(value) <= OPEN_MAX and _OPEN_RE.fullmatch(value) is not None
    if ok:
        try:
            port = urllib.parse.urlsplit(value).port        # ValueError past 65535
            ok = port is None or port >= 1
        except ValueError:
            ok = False
    if not ok:
        raise ConfigError('%s: open must be the address of its page, http:// or https://, without a login or '
                          'spaces, like "https://homelab.example.ts.net:8443/"' % where)
    return value


def _bool(table, key, where, default=False):
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError("%s %s must be true or false, not %r" % (where, key, value))
    return value


def _table(raw, name):
    table = raw[name]
    if not isinstance(table, dict):
        raise ConfigError("[%s] must be a table" % name)
    return table


def check_discover(raw):
    """`[discover]` -> None (off) or {"never": [unit names]}."""
    if "discover" not in raw:
        return None
    table = _table(raw, "discover")
    _known_keys(table, _DISCOVER_KEYS, "[discover]")
    never = table.get("never", [])
    if not isinstance(never, list) or len(never) > DISCOVER_NEVER_MAX:
        raise ConfigError('[discover] never must be a list of at most %d unit names, like ["xdg-user-dirs.service"]'
                          % DISCOVER_NEVER_MAX)
    out = []
    for name in never:
        if not demos.unit_ok(name):
            raise ConfigError("[discover] never has %r, which is not a unit name Nadi can use. Write the whole name "
                              'with plain letters, digits and : _ . @ - , like "xdg-user-dirs.service"' % (name,))
        if name not in out:
            out.append(name)
    return {"never": out}


def check_open_table(raw):
    """`[open]` -> None (off) or {"serve": bool}. The table on its own means serve = true."""
    if "open" not in raw:
        return None
    table = _table(raw, "open")
    _known_keys(table, _OPEN_KEYS, "[open]")
    return {"serve": _bool(table, "serve", "[open]", default=True)}


def check_containers(raw):
    """`[containers]` -> None (off) or {"restart": bool, "what": {container name: one line}}."""
    if "containers" not in raw:
        return None
    table = _table(raw, "containers")
    _known_keys(table, _CONTAINER_KEYS, "[containers]")
    what = table.get("what", {})
    if not isinstance(what, dict):
        raise ConfigError('[containers] what must be a table of container names and lines, '
                          'like { photo-db = "The photo library\'s database" }')
    lines = {}
    for name, line in what.items():
        if not CONTAINER_NAME_RE.fullmatch(name):
            raise ConfigError("[containers] what has %r, which is not a container's name (letters, digits and "
                              "_ . -, starting with a letter or digit)" % (name,))
        if not isinstance(line, str) or not line.strip() or len(line) > CONTAINER_WHAT_MAX:
            raise ConfigError("[containers] what: the line for %s must be text in quotes, at most %d characters"
                              % (name, CONTAINER_WHAT_MAX))
        lines[name] = " ".join(line.split())
    return {"restart": _bool(table, "restart", "[containers]"), "what": lines}


def check_rewind(raw):
    """`[rewind]` -> None (off) or {"keep_days": 1 to 30}."""
    if "rewind" not in raw:
        return None
    table = _table(raw, "rewind")
    _known_keys(table, _REWIND_KEYS, "[rewind]")
    days = table.get("keep_days", REWIND_DAYS)
    if not _is_int(days) or not 1 <= days <= REWIND_DAYS_MAX:
        raise ConfigError("[rewind] keep_days must be a whole number of days between 1 and %d, not %r"
                          % (REWIND_DAYS_MAX, days))
    return {"keep_days": days}


def check_restart_window(raw):
    """`[restart_window]` -> None (off) or {"minutes", "names", "hermes", "t3", "ignore"}, all filled in."""
    if "restart_window" not in raw:
        return None
    table = _table(raw, "restart_window")
    _known_keys(table, _WINDOW_KEYS, "[restart_window]")
    minutes = table.get("minutes", WINDOW_MINUTES)
    low, high = WINDOW_MINUTES_RANGE
    if not _is_int(minutes) or not low <= minutes <= high:
        raise ConfigError("[restart_window] minutes must be a whole number between %d and %d, not %r"
                          % (low, high, minutes))
    out = {"minutes": minutes, "names": _bool(table, "names", "[restart_window]")}
    for key, default in WINDOW_FOLDERS.items():
        path = table.get(key, default)
        if not isinstance(path, str) or not path.startswith(("/", "~/")) or not path.isprintable():
            raise ConfigError('[restart_window] %s must be a full folder name on the server, like "%s"'
                              % (key, default))
        out[key] = path
    ignore = table.get("ignore", [])
    if not isinstance(ignore, list) or len(ignore) > WINDOW_IGNORE_MAX:
        raise ConfigError('[restart_window] ignore must be a list of at most %d unit names or job ids, '
                          'like ["backup.timer"]' % WINDOW_IGNORE_MAX)
    for name in ignore:
        if not isinstance(name, str) or not _UNIT_RE.match(name):
            raise ConfigError("[restart_window] ignore has %r, which is not a unit name or a job id" % (name,))
    out["ignore"] = list(dict.fromkeys(ignore))
    return out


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
            if "buttons" in item:
                _check_buttons(item, where)
            if "open" in item:
                check_open(item["open"], where)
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
            if "open" in item:
                check_open(item["open"], where)
            watch["doors"].append(item)

    if "shares" in raw:
        watch["shares"] = [_check_share(item, where) for where, item in _entries(raw, "shares", _SHARE_KEYS)]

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
            if "run" in item and not isinstance(item["run"], bool):
                raise ConfigError("%s: run must be true or false, not %r" % (where, item["run"]))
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
    # The tables of 1.5. Each one is off (None) without its table.
    watch["discover"] = check_discover(raw)
    watch["open"] = check_open_table(raw)
    watch["containers"] = check_containers(raw)
    watch["rewind"] = check_rewind(raw)
    watch["restart_window"] = check_restart_window(raw)
    return watch
