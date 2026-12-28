"""The "Watch it" button (API.md "Watch it", settings `[actions.watch]`): one press on a service Nadi
found by itself puts it in the settings file, and Nadi watches it from then on.

Off unless the settings have `[actions.watch]`, and there is a settings file to put it in. A press goes
through the same checks as every other (server.py `_act`). What it may do is narrow:

- **Add.** The request names a found service by its key and nothing more. The key is only looked up in
  Nadi's own list. The entry is built here, from the unit Nadi found and its description, with the
  buttons `[actions.watch] buttons` names. No text of the request reaches the file.
- **Take back.** Only an entry this button added, and only while it is still in the file exactly as it
  was written. Nadi keeps the lines it wrote for that. Once a person has edited them they are that
  person's, and Nadi leaves them alone.

settings_file.py does the writing: under a lock, checked, in one step. When anything is wrong the old
file stays, and so does everything Nadi watches. Nadi starts nothing anew: the App takes the entry in
as it runs (`App.watch_services`). Anything else that was changed in the file meanwhile still waits
for the next start, as it always did.
"""

import os
import threading
import time

from . import demos, discover, settings_file
from .util import ConfigError, log, log_once

STATE_KEY = "watching"          # the store's state table: {"v": 1, "added": {key: {"unit", "piece", "ts"}}}
ADDED_MAX = 64                  # entries it remembers having added
WAIT_S = 10.0                   # a second press waits this long for the first
KEY_MAX = 64

_SAY = {
    "bad-request": "Nadi could not read that request.",
    "not-enabled": "This Nadi can't add services from the page. It is switched on in the settings file.",
    "no-such-service": "Nadi does not list that service any more.",
    "not-added": "That service was not added from the page, so it can only be taken out in the settings file.",
    "edited": "Its lines in the settings file were changed since, so Nadi left them alone. Take them out by hand.",
    "changed": "The settings file was saved by someone else just now. Nothing was changed. Try again.",
    "busy": "Another change to the settings is still under way. Try again in a moment.",
    "bad-settings": "The settings file has a mistake in it, so Nadi did not touch it. Nadi's log on the server says what.",
    "no-place": "Nadi found no safe place for it in the settings file. Add the lines by hand.",
    "failed": "The settings file could not be written. Nothing was changed. Nadi's log on the server says why.",
}
_STATUS = {"bad-request": 400, "not-enabled": 503, "no-such-service": 404, "not-added": 404, "edited": 409,
           "changed": 409, "bad-settings": 409, "no-place": 409, "busy": 429, "failed": 502}


def refusal(error):
    return _STATUS[error], {"ok": False, "error": error, "say": _SAY[error]}


def shown_path(path):
    """The settings file's place, as the page may say it: under the home folder with `~`, so that the
    account's name is not on a page that everyone in the tailnet can read."""
    if not path:
        return None
    home = os.path.expanduser("~").rstrip("/")
    return "~" + path[len(home):] if home and path.startswith(home + "/") else path


def key_in_settings(unit, taken):
    """A key for a unit's entry: the found one without its `auto.`, unique among `taken`."""
    key = discover.key_for(unit)[len(discover.PREFIX):]
    if key.lower().startswith(discover.PREFIX) or not key:
        key = "found-" + key            # a key in the settings may never start with "auto."
    key = key[:KEY_MAX]
    out, n = key, 1
    while out in taken:
        n += 1
        out = "%s-%d" % (key[:KEY_MAX - 1 - len(str(n))], n)
    return out


def entry_for(item, buttons, taken):
    """The `[[services]]` entry of a found service (an item of Discover.items)."""
    entry = {"key": key_in_settings(item["unit"], taken), "label": item["label"]}
    if item.get("what"):
        entry["what"] = item["what"]
    entry.update(scope="user", unit=item["unit"])
    # a button needs a name systemctl gets as it is (config.py says the same of a hand-written entry)
    if buttons and demos.unit_ok(item["unit"]):
        entry["buttons"] = list(buttons)
    return entry


class Watching:
    """What the page's press may do to the settings file. One per App."""

    def __init__(self, table, path, store, services, on_event=None, wait=settings_file.LOCK_WAIT_S):
        """`table` is the checked `[actions.watch]` (None: off), `path` the settings file (None: there
        is none), `services` the watched ones as Nadi starts."""
        self.on = table is not None and bool(path)
        self.buttons = list((table or {}).get("buttons") or [])
        self.path = path
        self.file = settings_file.SettingsFile(path, wait) if path else None
        self.store = store
        self.on_event = on_event
        self.clock = time.time
        self.acting = threading.Lock()
        self.added = {}
        if self.on:
            self._load(services)

    # ---- what is remembered

    def _load(self, services):
        """What the button added before a restart, as far as it is still in the file and watched."""
        try:
            saved = self.store.get(STATE_KEY)
            text = self.file.text() or ""
        except Exception as exc:  # noqa: BLE001 - without it there is no way back from the page, no more
            log_once("watching-load", "what was added from the page could not be read (%s)" % type(exc).__name__)
            return
        added = saved.get("added") if isinstance(saved, dict) else None
        units = {s["key"]: s.get("unit") for s in services if s.get("scope") == "user"}
        for key, was in (added.items() if isinstance(added, dict) else ()):
            if (isinstance(was, dict) and isinstance(was.get("unit"), str) and units.get(key) == was["unit"]
                    and isinstance(was.get("piece"), str) and was["piece"].strip() and was["piece"].strip() in text):
                self.added[key] = {"unit": was["unit"], "piece": was["piece"], "ts": was.get("ts")}

    def _save(self):
        try:
            self.store.set(STATE_KEY, {"v": 1, "added": self.added})
        except Exception as exc:  # noqa: BLE001 - the file is what counts, and it is written
            log("what was added from the page could not be saved (%s: %s)" % (type(exc).__name__, exc))

    # ---- what the page gets

    def view(self):
        """The part of `discover` in the snapshot that is about adding one."""
        return {"file": shown_path(self.path), "buttons": self.buttons if self.on else []}

    def offers(self, entry):
        """`services[].watch`: "add" for a found service, "remove" for one this button added, else None."""
        if not self.on:
            return None
        if entry.get("found"):
            return "add"
        return "remove" if entry.get("key") in self.added else None

    # ---- the presses. Each returns (None, what it did) or (a refusal, None).

    def add(self, item, who, running=()):
        """Write a found service into the file -> {"spec", "existing"}: its entry as the settings now
        have it, and whether it was there already (another device pressed first, or a hand edit).
        `running` holds the keys Nadi watches now: the file may have been edited since it started."""
        done = {}

        def edit(text):
            services = config_services(text)
            there = next((s for s in services if s.get("scope") == "user" and s.get("unit") == item["unit"]), None)
            if there is not None:
                done.update(key=there["key"], piece=None)
                return None, None
            entry = entry_for(item, self.buttons, {s["key"] for s in services} | set(running))
            note = "Added from Nadi's page, %s." % time.strftime("%Y-%m-%d", time.localtime(self.clock()))
            new, piece = settings_file.add_service(text, entry, note)
            done.update(key=entry["key"], piece=piece)
            return new, None

        refused, checked = self._change(edit)
        if refused:
            return refused, None
        spec = next(s for s in checked["watch"]["services"] if s["key"] == done["key"])
        if done["piece"] is None:
            return None, {"spec": spec, "existing": True}
        self.added.pop(spec["key"], None)
        self.added[spec["key"]] = {"unit": spec["unit"], "piece": done["piece"], "ts": round(self.clock(), 1)}
        while len(self.added) > ADDED_MAX:
            self.added.pop(next(iter(self.added)))
        self._save()
        log("settings: %s was added to %s from the page" % (spec["unit"], self.path))
        self._journal("%s is watched now" % spec["label"], "%s asked Nadi to watch it. It is in the settings file." % name_of(who))
        return None, {"spec": spec, "existing": False}

    def remove(self, key, label, who):
        """Take the entry this button added out of the file again. Already gone from it is fine too."""
        was = self.added.get(key)
        if was is None:
            return refusal("not-added"), None

        def edit(text):
            return settings_file.remove_service(text, was["piece"], key), None

        refused, _checked = self._change(edit, taking_out=True)
        if refused:
            return refused, None
        del self.added[key]
        self._save()
        log("settings: %s was taken out of %s from the page" % (was["unit"], self.path))
        self._journal("%s is not watched any more" % label, "%s took it back out of the settings file." % name_of(who))
        return None, {"unit": was["unit"]}

    def _change(self, edit, taking_out=False):
        try:
            checked, _result = self.file.change(edit)
            return None, checked
        except settings_file.Busy:
            return refusal("busy"), None
        except settings_file.CannotPlace as exc:
            log("settings: nothing was added to %s: %s" % (self.path, exc))
            return refusal("no-place"), None
        except settings_file.Changed as exc:
            log("settings: %s was left as it is: %s" % (self.path, exc))
            return refusal("edited" if taking_out and "edited" in str(exc) else "changed"), None
        except (ConfigError, UnicodeDecodeError) as exc:
            log("settings: nothing was changed: %s" % exc)
            return refusal("bad-settings"), None
        except OSError as exc:
            log("settings: %s could not be written (%s)" % (self.path, exc.strerror or exc))
            return refusal("failed"), None

    def _journal(self, title, detail):
        try:
            self.store.add_event(self.clock(), "info", "action", title, detail)
        except Exception as exc:  # noqa: BLE001 - it happened either way
            log("the journal entry for a watched service could not be written (%s: %s)" % (type(exc).__name__, exc))
        if self.on_event:
            self.on_event()


def config_services(text):
    """The `[[services]]` entries of a file that has already passed the checks."""
    return settings_file.config.tomllib.loads(text).get("services") or []


def name_of(who):
    return demos.clean((who if isinstance(who, dict) else {}).get("name"), 40) or "Someone"
