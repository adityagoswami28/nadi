"""Services Nadi finds by itself (API.md "Services Nadi found by itself", settings `[discover]`).

Off unless the settings have `[discover]`. Then, every 5 minutes, one call asks the user's own
service manager for every service it has loaded, with where its unit file lives and how it is
set up:

    systemctl --user show --no-pager -p Id,LoadState,...,WorkingDirectory -- '*.service'

A unit that is enabled or running is loaded, so that one call sees every unit that can qualify.
A unit is listed when all of these hold:

- its unit file lies right inside `~/.config/systemd/user` or `~/.local/share/systemd/user`
  (so not generated, not transient from `systemd-run`, not from a package);
- it is enabled, or it is running now, or it was listed at the last look and has failed since
  (a unit started by hand that crashed stays, so it never turns into an alarm: see below);
- it is not `Type=oneshot` and no timer starts it (that is a job);
- it is not Nadi's own unit, not a user-scope `[[services]]` entry, not in `[discover] never`,
  and its `WorkingDirectory` is not inside `[actions.demos] roots` (it is a demo then).

The list is cut at 24 (sorted by label), the rest is counted in `more`. Its state, memory and
restarts come from the 30 second `systemctl --user show` of the services check (app.py), where
the listed units ride along with the watched ones. A found service is never judged: the app
keeps it away from the rules, so it raises no issue, writes no journal entry and sends no alert.

First seen. The store's state table keeps when each unit was first seen (`STATE_KEY`). When there
is no record (the first look ever, or the history file was lost), everything that look finds is
marked as seen and old: nothing is "new" on the first look. After that a unit Nadi had not seen
before is new for 7 days.

A unit's name on the page (`words`). Its description, when that is short enough for a lamp. A longer one
is often "Name: what it does", so it is cut there, and the second half becomes `what`. Only one with no
such place is cut between two words, with "…", and `what` has it whole.

A failing or hanging systemctl keeps the last list for 3 looks, then the list is empty.

Failed units of the user's own. A unit Nadi found and that failed before Nadi ever listed it (it
crashed before the first look, or while Nadi was restarting) is not in the list either. So the
app also drops from its failed units every failed user unit whose unit file lies in those two
folders (`own_file`), unless the settings name it: such a unit is one of the user's own
experiments, and a crash of it raises nothing (app.py `_judged`).

Text from a unit (its name, its description) is someone else's. The description is tidied (one
line, nothing unseen) and only shown, or written into the settings file as a quoted string when
someone presses "Watch it" (watching.py). The unit's name is passed to systemctl as
one argument after `--`, never through a shell, and only if it looks like a unit name.
"""

import hashlib
import math
import os
import re
import time

from . import demos, slow
from .util import log_once, safe

LOOK_S = 300                    # how often the app's task looks
MAX_LISTED = 24
NEW_S = 7 * 86400               # a found service is "new" this long after Nadi first saw it
LABEL_MAX = 60                  # a description up to this long is the label as it is
WHAT_MAX = 160                  # the longest `what`
KEY_MAX = 64
KEEP_LOOKS = 3                  # failed looks in a row before the list is emptied
STATE_KEY = "discover"          # the store's state table: {"v": 1, "seen": {unit: {"first", "last", "old"}}}
SEEN_MAX = 256                  # units remembered
FORGET_S = 30 * 86400           # a unit not seen for this long is forgotten (it is new again after that)
ASK_S = 10
PREFIX = "auto."                # config.FOUND_PREFIX: a settings key may never start with it

LOOK_PROPS = ("Id,LoadState,ActiveState,UnitFileState,FragmentPath,Type,TriggeredBy,WorkingDirectory,"
              "Description,Transient")

# A unit name as systemd may give it: escapes (`\x2d`) and template instances (`name@x.service`)
# included. No spaces, no control characters, never starting with "-".
_UNIT_RE = re.compile(r"[A-Za-z0-9:_.@\\][A-Za-z0-9:_.@\\\-]{0,119}\.service")
# Where a long description falls into a name and what it does: "Name: …", "Name - …", "Name (…)" …
_NAME_ENDS = re.compile(r"(?::| -|;|\.)\s+|\s+(?=\()")
_KEY_BAD = re.compile(r"[^A-Za-z0-9_.\-]")
_ENABLED = ("enabled", "enabled-runtime")
_RUNNING = ("active", "reloading", "activating", "deactivating")
_NOT_A_FILE_OF_YOURS = ("generated", "transient", "masked", "masked-runtime", "bad", "alias")


def unit_ok(name):
    """Is this a found unit's name Nadi will show and pass on to systemctl?"""
    return isinstance(name, str) and _UNIT_RE.fullmatch(name) is not None and not name.endswith("@.service")


def key_for(unit):
    """`auto.` and the unit's name without `.service`, tidied to the key rules, at most 64 characters."""
    stem = unit[:-len(".service")] if unit.endswith(".service") else unit
    return (PREFIX + _KEY_BAD.sub("-", stem))[:KEY_MAX]


def _cut(text, limit):
    """`text`, or as many whole words of it as fit in `limit` characters with a "…" after them."""
    if len(text) <= limit:
        return text
    end = text[:limit].rfind(" ")       # one character more than fits: a word that ends right there is whole
    kept = text[:end if end >= limit // 3 else limit - 1]       # one endless word is cut where it must be
    return kept.rstrip(" ,;:.-(") + "\u2026"


def words(description, unit):
    """(label, what) of a found unit. `what` is "" when the label says all there is."""
    text = demos.clean(description, 1024)
    if len(text) <= LABEL_MAX:
        return text or unit, ""
    ends = _NAME_ENDS.search(text)
    if ends and 2 <= ends.start() <= LABEL_MAX:
        rest = text[ends.end():].strip()
        if rest.startswith("(") and rest.endswith(")") and rest.count("(") == 1:
            rest = rest[1:-1].strip()
        if rest:
            first = rest.split(" ", 1)[0]
            if first.islower() and first.isalpha():         # a sentence of its own now; "iOS" stays as it is
                rest = rest[0].upper() + rest[1:]
            return text[:ends.start()], _cut(rest, WHAT_MAX)
    return _cut(text, LABEL_MAX), _cut(text, WHAT_MAX)


def assign_keys(units):
    """{unit: key} for units sorted by name. A key that is taken already gets "-" and the first
    6 hex digits of the SHA-256 of the unit's name at the end, inside the 64."""
    out = {}
    used = set()
    for unit in sorted(units):
        key = key_for(unit)
        if key in used:
            key = key[:KEY_MAX - 7] + "-" + hashlib.sha256(unit.encode("utf-8", "replace")).hexdigest()[:6]
        if key in used:
            continue                    # cannot happen in practice; never two rows with one key
        used.add(key)
        out[unit] = key
    return out


def _parts(path):
    return [part for part in path.split("/") if part]


def _folder_path(value, home):
    """A `WorkingDirectory` as `systemctl show` prints it -> a full path, or None.
    systemd marks "may be missing" with a leading `-` or `!`, and `~` is the home folder."""
    value = (value or "").lstrip("-!")
    if value == "~" or value.startswith("~/"):
        value = home + value[1:]
    if not value.startswith("/") or "\x00" in value:
        return None
    return "/" + "/".join(_parts(value))


class Discover:
    """The list of found services. `look()` runs every 5 minutes; `items` is what it found."""

    def __init__(self, settings, watch, store, root=None, uid=None, home=None, own_units=None,
                 resolve=os.path.realpath):
        """`settings` is the checked `[discover]` table (None: off). `uid`, `home`, `own_units` and
        `resolve` are there for the tests; left out, they are Nadi's own account, its home folder,
        the units Nadi itself runs in, and the real path of a folder."""
        self.on = settings is not None
        self.never = frozenset((settings or {}).get("never") or ())
        self.named = frozenset()
        self.name(watch.get("services") or ())
        self.store = store
        self.uid = os.getuid() if uid is None else uid
        self.home = home if home is not None else os.path.expanduser("~")
        self.folders = []
        for path in (self.home + "/.config/systemd/user", self.home + "/.local/share/systemd/user"):
            path = "/" + "/".join(_parts(path))
            if path.startswith("/") and len(_parts(path)) > 3 and path not in self.folders:
                self.folders.append(path)
        roots = ((watch.get("actions") or {}).get("demos") or {}).get("roots") or ()
        self.roots = []
        for path in roots:
            for one in (path, safe("discover-root", lambda p=path: resolve(p))):
                if isinstance(one, str) and one.startswith("/") and _parts(one) and one not in self.roots:
                    self.roots.append("/" + "/".join(_parts(one)))
        if own_units is None:
            own_units = ()
            if root is not None:
                text = root.all_text("/proc/%d/cgroup" % os.getpid())
                own_units = demos.services_of(text, self.uid)
        self.own = frozenset(own_units)
        self.items = []                 # [{"unit", "key", "label", "what", "first_seen", "new"}], at most 24
        self.more = 0
        self.ts = None
        self.misses = 0
        self.seen = None                # loaded at the first look
        self.exists = os.path.lexists   # for the tests

    def name(self, services):
        """These are the `[[services]]` now ("Watch it" changed them): what they name is found no more."""
        self.named = frozenset(s["unit"] for s in services if s.get("scope") == "user")
        self.items = [item for item in getattr(self, "items", ()) if item["unit"] not in self.named]

    # ---- what the page and the services check get

    def view(self):
        return {"on": self.on, "ts": self.ts, "more": self.more if self.on else 0}

    def units(self):
        return [item["unit"] for item in self.items]

    def traced(self):
        """{("user", unit): key} of the listed units, for tracing a process to its service."""
        return {("user", item["unit"]): item["key"] for item in self.items}

    @staticmethod
    def entry(item, props, now=None):
        """One entry of the API's `services` list for a found unit, from the 30 second show."""
        spec = {"key": item["key"], "label": item["label"], "what": item.get("what", ""), "scope": "user", "unit": item["unit"]}
        out = slow.service_from_props(spec, props)
        now = time.time() if now is None else now
        out.update({"found": True, "first_seen": item["first_seen"],
                    "new": bool(item["new"]) and now - item["first_seen"] < NEW_S})
        return out

    # ---- the look

    def look(self, now=None, keep=()):
        """Ask systemd once and work out the list. False when systemctl did not answer. `keep`: units
        that count as listed before, so one of them that has failed is not lost (see `qualifies`)."""
        if not self.on:
            return False
        now = time.time() if now is None else now
        argv = ["systemctl", "--user", "show", "--no-pager", "-p", LOOK_PROPS, "--", "*.service"]
        res = slow.run(argv, ASK_S)
        if res is None or (res[0] != 0 and not res[1]):
            self.misses += 1
            log_once("discover-systemctl", "discover: systemctl --user did not answer; the found services stay "
                                           "as they were for %d looks" % KEEP_LOOKS)
            if self.misses >= KEEP_LOOKS:
                self.items, self.more = [], 0
            return False
        self.misses = 0
        self.apply(slow.parse_show(res[1]), now, keep)
        return True

    def own_file(self, unit):
        """Does this user unit's file lie right inside the user's own folders? A template's instance
        (`name@x.service`) has its file as `name@.service`. Only a name that looks like a unit's is
        looked for, and nothing but its existence is read."""
        if not self.on or not unit_ok(unit):
            return False
        names = [unit]
        at = unit.find("@")
        if at > 0:
            names.append(unit[:at + 1] + ".service")
        return any(safe("discover-file", lambda p=folder + "/" + name: self.exists(p), False)
                   for folder in self.folders for name in names)

    def qualifies(self, unit, props, kept=()):
        """Is this a service of the user's own that can be listed at all? The settings' choices
        (`[[services]]`, `never`, the demo roots) are applied after this, by `wanted`. `kept` are the
        units listed at the last look: one of them that has failed since stays listed, though it is
        neither enabled nor running any more."""
        if not unit_ok(unit) or props.get("Id") != unit or props.get("LoadState") != "loaded":
            return False
        path = props.get("FragmentPath") or ""
        if not path.startswith("/") or "\x00" in path:
            return False
        parts = _parts(path)
        if ".." in parts or "." in parts:
            return False
        folder = "/" + "/".join(parts[:-1])
        if folder not in self.folders:
            return False
        if props.get("Transient") == "yes" or props.get("UnitFileState") in _NOT_A_FILE_OF_YOURS:
            return False
        if (props.get("UnitFileState") not in _ENABLED and props.get("ActiveState") not in _RUNNING
                and not (props.get("ActiveState") == "failed" and unit in kept)):
            return False
        if props.get("Type") == "oneshot":
            return False
        if any(name.endswith(".timer") for name in (props.get("TriggeredBy") or "").split()):
            return False
        return unit not in self.own

    def wanted(self, unit, props):
        if unit in self.named or unit in self.never:
            return False
        folder = _folder_path(props.get("WorkingDirectory"), self.home)
        return not (folder and any(demos.inside(folder, root) for root in self.roots))

    def apply(self, units, now, keep=()):
        """Work out the list from one look's answer ({unit: properties})."""
        kept = frozenset(self.units()) | frozenset(keep)
        seen_units = sorted(u for u, p in units.items() if self.qualifies(u, p, kept))
        first_look = self._load()
        for unit in seen_units:
            mark = self.seen.get(unit)
            if mark is None:
                self.seen[unit] = {"first": round(now, 1), "last": round(now, 1), "old": first_look}
            else:
                mark["last"] = round(now, 1)
        self._prune(now)
        safe("discover-save", lambda: self.store.set(STATE_KEY, {"v": 1, "seen": self.seen}))

        listed = [u for u in seen_units if self.wanted(u, units[u])]
        keys = assign_keys(listed)
        items = []
        for unit in listed:
            if unit not in keys:
                continue
            mark = self.seen[unit]
            label, what = words(units[unit].get("Description"), unit)
            items.append({"unit": unit, "key": keys[unit], "label": label, "what": what, "first_seen": mark["first"],
                          "new": not mark["old"] and now - mark["first"] < NEW_S})
        items.sort(key=lambda item: (item["label"].casefold(), item["unit"]))
        self.items = items[:MAX_LISTED]
        self.more = len(items) - len(self.items)
        self.ts = round(now, 1)

    def _load(self):
        """Read what was seen before, once. True when there was no record: this is the first look."""
        if self.seen is not None:
            return False
        saved = safe("discover-load", lambda: self.store.get(STATE_KEY))
        seen = saved.get("seen") if isinstance(saved, dict) else None
        self.seen = {}
        if not isinstance(seen, dict):
            return True
        for unit, mark in seen.items():
            if (unit_ok(unit) and isinstance(mark, dict) and _number(mark.get("first"))
                    and _number(mark.get("last")) and isinstance(mark.get("old"), bool)):
                self.seen[unit] = {"first": mark["first"], "last": mark["last"], "old": mark["old"]}
        return False

    def _prune(self, now):
        for unit in [u for u, m in self.seen.items() if now - m["last"] > FORGET_S]:
            del self.seen[unit]
        if len(self.seen) > SEEN_MAX:
            keep = sorted(self.seen, key=lambda u: -self.seen[u]["last"])[:SEEN_MAX]
            self.seen = {u: self.seen[u] for u in keep}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0
