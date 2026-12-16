"""Alerts: one short message to a phone when the verdict gets worse or recovers.

Off unless the settings file has an `[alerts]` table with at least one `[[alerts.to]]`.
Costs nothing while the server is well: there is no timer here. The sampler hands over
the journal's new events (see events.py, which already damps flapping), and a small
worker thread sends them. Sending never blocks the sampler and never raises into it.

How a change travels:

    sampler: notify(events, verdict)   picks what is worth a message, puts it on a queue
    worker:  sleeps on the queue       no timeout: with nothing to send it never wakes
             gathers for 20 seconds    so a burst of changes is one message, not five
             sends to every target     Telegram and ntfy, three tries each, then a log line

Secrets (a bot token, an access token) are never in the settings file. The file names
the files that hold them, and they are read when a message is about to leave. Nothing
written to the log ever holds a token, or an address with a token in it.

Two commands help with the setup: `python3 -m nadi.alerts test` and `... chat`
(see `main` at the end). Importing this module does nothing by itself.
"""

import copy
import json
import os
import queue
import re
import sys
import threading
import time
from urllib.parse import urlsplit

from . import VERSION, util
from .util import ConfigError

DEFAULTS = {
    "min_level": "warn",     # the lowest level worth a message: watch, warn or crit
    "recoveries": True,      # also say when something is fine again
    "restarts": True,        # also say when the server woke up after a restart
    "link": None,            # the address a message opens (Nadi's own page)
    "to": [],                # where to send: a list of {"kind": "telegram" | "ntfy", ...}
}

GATHER_S = 20.0              # changes that come within this long of the first go out as one message
RETRY_PAUSES = (10.0, 60.0)  # the waits after a first and a second failed try; a third failure drops the message
TIMEOUT_S = 10.0             # for one request to Telegram or ntfy
QUEUE_MAX = 32               # hand-overs waiting for the worker; more than that are left to the journal
TOLD_MAX = 64                # issues remembered as "the phone knows about this one"
TOLD_KEY = "alerts_told"     # where that list is kept in the history file, so a restart of Nadi keeps it
MAX_LINES = 12               # changes named in one message; the rest are counted
TELEGRAM_MAX = 4096          # Telegram's limit for a text, which it counts in UTF-16 units
NTFY_MAX = 4096              # ntfy's limit in bytes; a longer message would arrive as a file to download
ANSWER_MAX = 256 * 1024      # how much of an answer is read

# The one boot entry worth a message (events.boot_events writes it). The very first
# "Woke up" of a new Nadi is not: nobody needs to be told that they just installed it.
RESTART_TITLE = "Woke up after a restart"

_WORSE = {"watch": 1, "warn": 2, "crit": 3}                              # the levels of a problem
_ORDER = {"crit": 4, "warn": 3, "watch": 2, "good": 1}                    # worst first in a message
# One coloured circle per level. A message is not the page: a phone shows it small, among
# other apps' messages, and the colour is what says "look now" or "all fine" at a glance.
_MARK = {"crit": "\U0001F534", "warn": "\U0001F7E0", "watch": "\U0001F7E1", "good": "\U0001F7E2"}
_NTFY_TAG = {"crit": "red_circle", "warn": "orange_circle", "watch": "yellow_circle", "good": "green_circle"}
_NTFY_PRIORITY = {"crit": 5, "warn": 4}                                    # everything else is 3, the default

_KEYS = ("min_level", "recoveries", "restarts", "link", "to")
_TARGET_KEYS = {
    "telegram": ("kind", "token_file", "chat", "chat_file"),
    "ntfy": ("kind", "url", "token_file"),
}
_TOPIC_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")                           # what ntfy allows in a topic
_CHAT_RE = re.compile(r"^(-?[0-9]{1,20}|@[A-Za-z0-9_]{3,64})$")             # a chat id, or a public channel's name
_BOT_TOKEN_RE = re.compile(r"^[0-9]{3,20}:[A-Za-z0-9_\-]{20,120}$")
_ACCESS_TOKEN_RE = re.compile(r"^[\x21-\x7e]{1,256}$")                      # one word of plain characters
_NTFY_TOKEN_RE = re.compile(r"^tk_[A-Za-z0-9]{20,}$")                       # what an ntfy access token looks like


# ---------------------------------------------------------------- the settings


def check_settings(table):
    """The `[alerts]` table of the settings file, checked -> a dict shaped like DEFAULTS.

    None (no table) gives the defaults: no targets, so alerts are off.
    Anything wrong raises util.ConfigError with a sentence that names the key.
    """
    out = copy.deepcopy(DEFAULTS)
    if table is None:
        return out
    if not isinstance(table, dict):
        raise ConfigError("[alerts] must be a table")
    for key in table:
        if key not in _KEYS:
            raise ConfigError("[alerts] has an unknown key %r (known: %s)" % (key, ", ".join(_KEYS)))
    if "min_level" in table:
        level = table["min_level"]
        if not isinstance(level, str) or level not in _WORSE:
            raise ConfigError('[alerts] min_level must be "watch", "warn" or "crit", not %r' % (level,))
        out["min_level"] = level
    for key in ("recoveries", "restarts"):
        if key in table:
            if not isinstance(table[key], bool):
                raise ConfigError("[alerts] %s must be true or false" % key)
            out[key] = table[key]
    if "link" in table:
        out["link"] = _address(table["link"], "[alerts] link", ("http", "https"),
                               'must be an http or https address, like "https://homelab.example.ts.net:10443"')
    targets = table.get("to", [])
    if not isinstance(targets, list):
        raise ConfigError("[alerts] to must be a list of [[alerts.to]] entries")
    for n, item in enumerate(targets, 1):
        out["to"].append(_check_target(item, "[[alerts.to]] entry %d" % n))
    return out


def _address(value, where, schemes, rule):
    """A web address from the settings file, checked. `rule` finishes the sentence when it is wrong."""
    text = value.strip() if isinstance(value, str) else ""
    try:
        parts = urlsplit(text)
        parts.port                                          # reading it is what checks it
        host = parts.hostname
    except ValueError:
        parts = host = None
    if (parts is None or not host or parts.scheme not in schemes or len(text) > 500
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text)):
        raise ConfigError("%s %s" % (where, rule))
    if "@" in parts.netloc:
        # "https://name:password@host" would put a secret in the settings file after all.
        raise ConfigError("%s must not hold a name or a password (the part before @)" % where)
    return text


def _path(item, key, where):
    value = item.get(key)
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ConfigError("%s: %s must be the path of a file, in quotes" % (where, key))
    if key == "token_file" and (_BOT_TOKEN_RE.match(value.strip()) or _NTFY_TOKEN_RE.match(value.strip())):
        # The mistake to catch: the token itself pasted where the path belongs. The settings
        # file is copied about by the deploy, so a secret in it would travel with it.
        raise ConfigError("%s: token_file must be the path of a file that holds the token. "
                          "The token itself never goes in the settings file" % where)
    return value.strip()


def _check_target(item, where):
    """One `[[alerts.to]]` entry, checked -> a dict with every key its kind has (None when not given)."""
    if not isinstance(item, dict):
        raise ConfigError("%s must be a table" % where)
    kind = item.get("kind")
    if not isinstance(kind, str) or kind not in _TARGET_KEYS:
        raise ConfigError('%s: kind must be "telegram" or "ntfy", not %r' % (where, kind))
    where = '%s ("%s")' % (where, kind)
    for key in item:
        if key in _TARGET_KEYS[kind]:
            continue
        if key in ("token", "bot_token", "password"):
            raise ConfigError("%s: a secret never goes in the settings file. "
                              "Put it in a file and give token_file = its path" % where)
        for other, keys in _TARGET_KEYS.items():
            if key in keys:
                raise ConfigError('%s: %s is only for kind = "%s"' % (where, key, other))
        raise ConfigError("%s has an unknown key %r (known: %s)" % (where, key, ", ".join(_TARGET_KEYS[kind])))

    if kind == "telegram":
        out = {"kind": kind, "token_file": None, "chat": None, "chat_file": None}
        if "token_file" not in item:
            raise ConfigError("%s needs token_file = the path of a file that holds the bot token" % where)
        out["token_file"] = _path(item, "token_file", where)
        if "chat" in item and "chat_file" in item:
            raise ConfigError("%s: give chat or chat_file, not both" % where)
        if "chat" in item:
            chat = item["chat"]
            if isinstance(chat, int) and not isinstance(chat, bool):     # in Python, True is also an int
                chat = str(chat)
            if not isinstance(chat, str) or not _CHAT_RE.match(chat.strip()):
                raise ConfigError('%s: chat must be a chat id (a number) or a channel name like "@mychannel"' % where)
            out["chat"] = chat.strip()
        elif "chat_file" in item:
            out["chat_file"] = _path(item, "chat_file", where)
        else:
            raise ConfigError("%s needs chat = a chat id, or chat_file = the path of a file that holds it" % where)
        return out

    out = {"kind": kind, "url": None, "token_file": None}
    rule = 'needs url = the topic address, like "https://ntfy.sh/a-long-name-nobody-guesses"'
    if "url" not in item:
        raise ConfigError("%s %s" % (where, rule))
    # https only: the topic name is all that keeps strangers out, and plain http would show it to the network.
    out["url"] = _address(item["url"], where, ("https",), rule)
    parts = urlsplit(out["url"])
    if parts.query or parts.fragment or not _TOPIC_RE.match(parts.path.rsplit("/", 1)[-1]):
        raise ConfigError("%s: url must end in the topic name (letters, digits, _ and -), "
                          'like "https://ntfy.sh/a-long-name-nobody-guesses"' % where)
    if "token_file" in item:
        out["token_file"] = _path(item, "token_file", where)
    return out


# ---------------------------------------------------------------- the message


def _plain(text, most=200):
    """One line of text for a message: no line breaks, no stray spaces, never endless."""
    text = " ".join(str(text or "").split())
    text = text.encode("utf-8", "replace").decode("utf-8")      # half a character (a lone surrogate) becomes "?"
    return text if len(text) <= most else text[:most - 3].rstrip() + "..."


def compose(events, server_name=None):
    """The journal's new entries as one note -> {"name", "level", "mark", "head", "lines"}.

    One entry: its title is the head and its detail the line under it. Several: the head
    says how many, and each gets one line, worst first. `level` is the worst among them.
    The carriers below turn a note into their own shape.
    """
    name = _plain(server_name, 64) or "The server"
    # A stable sort: within one level, the order they happened in.
    items = sorted(events, key=lambda ev: -_ORDER.get(ev.get("level"), 0))
    worst = items[0].get("level")
    if len(items) == 1:
        detail = _plain(items[0].get("detail"), 600)
        return {"name": name, "level": worst, "mark": _MARK.get(worst, ""),
                "head": _plain(items[0].get("title")) or "Something changed", "lines": [detail] if detail else []}
    lines = [("%s %s" % (_MARK.get(ev.get("level"), ""), _plain(ev.get("title")))).strip() for ev in items]
    return {"name": name, "level": worst, "mark": "", "head": "%d things changed" % len(items), "lines": lines}


def _utf16(text):
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _utf8(text):
    return len(text.encode("utf-8", "surrogatepass"))


def _clip(text, limit, size):
    """`text`, cut to `limit` (as `size` counts) with three dots where it was cut."""
    if size(text) <= limit:
        return text
    low, high = 0, min(len(text), limit)
    while low < high:                                   # the longest beginning that still fits
        mid = (low + high + 1) // 2
        if size(text[:mid]) + 3 <= limit:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + "..."


def _fit(first, lines, limit, size):
    """`first` and as many of `lines` as fit; the ones left out are counted in a last line."""
    keep = min(len(lines), MAX_LINES)
    while True:
        parts = [first] + lines[:keep]
        if keep < len(lines):
            parts.append("and %d more on the page" % (len(lines) - keep))
        text = "\n".join(parts)
        if keep == 0 or size(text) <= limit:
            return _clip(text, limit, size)
        keep -= 1


def telegram_text(note, link=None):
    """A note as Telegram shows it: plain text, the server's name first.

    `link` adds the page's address as a last line (only used when the button was refused).
    """
    first = "%s: %s" % (note["name"], note["head"])
    if note["mark"]:
        first = "%s %s" % (note["mark"], first)
    if not link:
        return _fit(first, note["lines"], TELEGRAM_MAX, _utf16)
    return _fit(first, note["lines"], TELEGRAM_MAX - _utf16(link) - 1, _utf16) + "\n" + link


def ntfy_body(note, topic, link=None):
    """A note as the JSON ntfy takes: the server's name is the title, the circle is a tag."""
    level = note["level"]
    body = {"topic": topic, "title": note["name"], "message": _fit(note["head"], note["lines"], NTFY_MAX, _utf8),
            "priority": _NTFY_PRIORITY.get(level, 3), "tags": [_NTFY_TAG[level]] if level in _NTFY_TAG else []}
    if link:
        body["click"] = link
    return body


# ---------------------------------------------------------------- the two carriers


class Unready(Exception):
    """A target that cannot be written to right now: its token or chat cannot be read.
    Trying again in a few seconds would not help. The text is fit for the log."""


class Failed(Exception):
    """A send that did not work. The text is fit for the log: it never holds a secret."""

    def __init__(self, reason, code=None):
        Exception.__init__(self, reason)
        self.code = code            # the HTTP status, when there was an answer


_opener = None


def _open(request, timeout):
    """Send one request with urllib. The tests replace this function, so they need no network.

    The certificate of the other side is checked (urllib does that unless told otherwise,
    and nothing here tells it otherwise). A redirect is not followed: urllib would carry
    the Authorization header along to wherever it points.
    """
    global _opener
    import urllib.request            # here and not at the top: a Nadi without alerts never loads it
    if _opener is None:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        _opener = urllib.request.build_opener(NoRedirect)
    return _opener.open(request, timeout=timeout)


def _scrub(text, secrets):
    for secret in secrets:
        if secret:
            text = text.replace(str(secret), "[secret]")
    return _plain(text, 300)


def _said(raw):
    """What the service itself said went wrong, when its answer says so in JSON."""
    try:
        answer = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return ""
    if not isinstance(answer, dict):
        return ""
    said = answer.get("description") or answer.get("error")          # Telegram's word, then ntfy's
    return said if isinstance(said, str) else ""


def _call(url, payload=None, headers=None, secrets=()):
    """One https request (a POST when there is a payload) -> the answer as JSON, or None.

    Raises Failed with a reason made only of the status and of what the service said,
    with every secret taken out. Never the address: Telegram's holds the bot token.
    """
    import http.client
    import urllib.error
    import urllib.request
    if not url.startswith("https://"):
        raise Failed("the address is not https")
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="GET" if data is None else "POST")
    request.add_header("User-Agent", "nadi/%s" % VERSION)        # some servers turn away Python's own name
    if data is not None:
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with _open(request, TIMEOUT_S) as answer:
            raw = answer.read(ANSWER_MAX)
    except urllib.error.HTTPError as exc:
        try:
            said = _said(exc.read(4096))
        except Exception:  # noqa: BLE001 - the status alone is reason enough
            said = ""
        finally:
            exc.close()
        reason = "it answered %d" % exc.code + (": %s" % said if said else "")
        raise Failed(_scrub(reason, secrets), exc.code) from None
    except urllib.error.URLError as exc:
        raise Failed(_scrub("it could not be reached (%s)" % (exc.reason,), secrets)) from None
    except TimeoutError:
        raise Failed("it did not answer within %d seconds" % TIMEOUT_S) from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # Only the kind of error: the text of some of these quotes the address.
        raise Failed("the request failed (%s)" % type(exc).__name__) from None
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def _secret_from(path, what, pattern, wanted):
    """The one line a secret file holds. Raises Unready when it is not there or not what it should be."""
    data = util.read_small(os.path.expanduser(path))
    try:
        text = data.decode("utf-8").strip() if data is not None else ""
    except UnicodeDecodeError:
        text = ""
    if not text:
        raise Unready("%s %s can't be read or is empty" % (what, path))
    if not pattern.match(text):
        raise Unready("%s %s does not hold %s" % (what, path, wanted))
    return text


def _telegram_token(target):
    return _secret_from(target["token_file"], "its token file", _BOT_TOKEN_RE, "a bot token")


def _send_telegram(target, note, link):
    token = _telegram_token(target)
    chat = target.get("chat")
    if chat is None:
        chat = _secret_from(target["chat_file"], "its chat file", _CHAT_RE, "a chat id")
    address = "https://api.telegram.org/bot%s/sendMessage" % token
    # Plain text, no parse_mode: a title with a star or an underscore in it needs no escaping.
    body = {"chat_id": int(chat) if chat.lstrip("-").isdigit() else chat, "text": telegram_text(note),
            "disable_web_page_preview": True}
    if link:
        body["reply_markup"] = {"inline_keyboard": [[{"text": "Open Nadi", "url": link}]]}
    try:
        answer = _call(address, body, secrets=(token,))
    except Failed as exc:
        if not (link and exc.code == 400 and "button" in str(exc).lower()):
            raise
        # Telegram refuses a button whose address it does not take for a web address (a bare
        # host name, for one), and the whole message with it. The message matters more than
        # the button: once more without it, the address as a last line.
        del body["reply_markup"]
        body["text"] = telegram_text(note, link)
        answer = _call(address, body, secrets=(token,))
    if not (isinstance(answer, dict) and answer.get("ok") is True):
        raise Failed("its answer did not say the message was taken")


def _send_ntfy(target, note, link):
    headers = {}
    secrets = ()
    if target.get("token_file"):
        token = _secret_from(target["token_file"], "its token file", _ACCESS_TOKEN_RE, "an access token")
        headers["Authorization"] = "Bearer %s" % token
        secrets = (token,)
    # As JSON, to the address the topic hangs under: a header could not carry every
    # character of a title (a name in another script, the circle), JSON carries them all.
    parts = urlsplit(target["url"])
    folder, topic = parts.path.rsplit("/", 1)
    _call("https://%s%s/" % (parts.netloc, folder), ntfy_body(note, topic, link), headers, secrets)


def deliver(target, note, link=None):
    """Send one note to one target, once. Raises Unready or Failed; neither text holds a secret."""
    if target["kind"] == "telegram":
        _send_telegram(target, note, link)
    else:
        _send_ntfy(target, note, link)


# ---------------------------------------------------------------- the alerter


_STOP = object()         # put on the queue to wake the worker when Nadi stops


class Alerter:
    """Sends the messages. One per App.

    With no target there is nothing here but this object: no queue, no thread. With
    targets there is one thread, asleep on the queue until the journal gains an entry.

    `memory` is where the list of what the phone was told is kept across a restart of Nadi:
    anything with `get(key)` and `set(key, value)`, which the history file has. Without it
    the list lives in memory only.

    `send`, `clock`, `gather_s` and `pauses` are there for the tests.
    """

    def __init__(self, settings, server_name=None, send=None, clock=time.monotonic,
                 gather_s=GATHER_S, pauses=RETRY_PAUSES, memory=None):
        self.settings = settings
        self.server_name = server_name
        self.targets = list(settings.get("to") or [])
        self.enabled = bool(self.targets)
        self._min = _WORSE.get(settings.get("min_level"), _WORSE["warn"])
        self._send = send or deliver
        self._clock = clock
        self._gather_s = gather_s
        self._pauses = tuple(pauses)
        self._queue = queue.Queue(QUEUE_MAX) if self.enabled else None
        self._stopping = threading.Event()
        self._thread = None
        self._told = {}          # issue key -> {"level", "kinds"}: what the phone was told about
        self._unnamed = 0
        self._logged = set()     # problems already in the log, so each is said once
        self._memory = memory if self.enabled else None
        self._kept = []          # the list as it was last written down
        self._recall()

    # ------------------------------------------------------------ called by the sampler

    def start(self):
        """Start the sender thread. Does nothing when there is no target."""
        if not self.enabled or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="nadi-alerts", daemon=True)
        self._thread.start()

    def notify(self, events, verdict):
        """Called by the sampler with the journal's new events (dicts with ts, level, kind,
        title, detail) and the current verdict. Must return at once and never raise."""
        if not self.enabled:
            return
        try:
            wanted = self._choose(events, verdict)
            self._keep()
            if wanted:
                self._queue.put_nowait(wanted)
        except queue.Full:
            self._once("full", "alerts: more changes are waiting to be sent than Nadi holds on to; "
                               "the newest get no message. The journal on the page has them all.")
        except Exception as exc:  # noqa: BLE001 - a bug in here must never reach the sampler
            self._once("notify", "alerts: the new journal entries could not be looked at (%s); "
                                 "no message for them" % type(exc).__name__)

    def forget(self, keys):
        """Called by the sampler with the keys of issues that ended without a word (a service
        someone stopped on purpose). No recovery will come for them."""
        gone = [key for key in keys if key in self._told]
        for key in gone:
            del self._told[key]
        if gone:
            self._keep()

    def stop(self):
        """Stop the sender thread (Nadi is shutting down). Must not wait more than a second."""
        thread = self._thread
        if thread is None:
            return
        self._stopping.set()                 # ends a pause between two tries
        try:
            self._queue.put_nowait(_STOP)    # ends the sleep on the queue
        except queue.Full:
            pass                             # then the worker is busy, and sees `_stopping` when it is done
        # A send in flight may take longer than that. The thread is a daemon: it is left behind.
        thread.join(0.9)

    # ------------------------------------------------------------ what is worth a message

    def _choose(self, events, verdict):
        """The events worth a message, in the order they came.

        A problem: when its level is `min_level` or above.
        A restart: only "Woke up after a restart", and only when `restarts` is on.
        A recovery ("good"): only when the phone was told about the problem it ends.

        That last rule is the careful one. A "fine again" about something the phone never
        heard of is noise, and worse, it makes the owner wonder what they missed. The
        simple rule, "send every recovery while the page is at min_level or above", gets
        that wrong whenever a small problem ends while a big one is still showing. So the
        alerter keeps a short list of the issues it has reported (`_told`), and a recovery
        goes out only when it can be matched to one of them. The journal's entries do not
        name their issue, but the verdict handed over with them does:

        - A problem's entry belongs to an issue that shows at that same level in the
          verdict of the same reading. Those issues are noted, with the entry's kind.
          Usually that is exactly one issue. When it is several (two issues reached that
          level in the same reading), each is noted with every kind it may have.
        - A recovery's entry belongs to an issue that is gone from the verdict. It is sent
          when a noted issue of its kind is gone, and that issue is then forgotten.

        What is left to chance: two issues of one kind, one reported and one not, that end
        within the same minute can be taken for each other. Ruling that out would need
        the journal's entries to name their issue.

        "Told" means handed to the sender. A message that could not leave after three
        tries still counts, and that is wanted: when the internet goes away its own alert
        cannot get out, and "Internet is back" is then the one sign of the outage.

        The list is written to the history file whenever it changes (`_keep`), so the end of
        a problem reported before a restart of Nadi still gets its message.
        """
        showing = {}
        for issue in (verdict or {}).get("issues") or []:
            showing[issue.get("key")] = issue.get("level")
        recoveries = bool(self.settings.get("recoveries", True))
        wanted = []
        for event in events or []:
            level, kind = event.get("level"), event.get("kind")
            if level in _WORSE:
                if _WORSE[level] < self._min:
                    continue
                wanted.append(event)
                if recoveries:
                    self._note_told(level, kind, showing)
            elif level == "good":
                if recoveries and self._was_told(kind, showing):
                    wanted.append(event)
            elif kind == "boot" and event.get("title") == RESTART_TITLE:
                if self.settings.get("restarts", True):
                    wanted.append(event)
        return wanted

    def _note_told(self, level, kind, showing):
        at_level = [key for key, shown in showing.items() if shown == level]
        # An issue already noted at this level had its own entry earlier, so this one is not its.
        # (An issue noted at a lower level is: it just got worse.)
        new = [key for key in at_level if self._told.get(key, {}).get("level") != level]
        keys = new or at_level
        if not keys:
            # The verdict names no issue for this entry. Remember the kind alone, under a
            # name no issue has, so its recovery still gets through.
            self._unnamed += 1
            keys = [("unnamed", self._unnamed)]
        for key in keys:
            entry = self._told.setdefault(key, {"level": level, "kinds": set()})
            entry["level"] = level
            entry["kinds"].add(kind)
        while len(self._told) > TOLD_MAX:
            del self._told[next(iter(self._told))]          # the oldest; a dict keeps the order things were put in

    def _was_told(self, kind, showing):
        found = None
        for key, entry in self._told.items():
            if key in showing or kind not in entry["kinds"]:
                continue
            if found is None or len(entry["kinds"]) < len(self._told[found]["kinds"]):
                found = key                                  # the one noted most exactly
        if found is None:
            return False
        del self._told[found]
        return True

    # ------------------------------------------------------------ the list, across a restart

    def _listed(self):
        """The list in a shape that can be written down: [[key, level, [kinds]], ...] in order."""
        return [[list(key) if isinstance(key, tuple) else key, entry["level"], sorted(entry["kinds"])]
                for key, entry in self._told.items()]

    def _keep(self):
        """Write the list down when it changed. It changes only when a message is chosen, so on
        a quiet day this never writes."""
        if self._memory is None:
            return
        listed = self._listed()
        if listed == self._kept:
            return
        self._kept = listed
        try:
            self._memory.set(TOLD_KEY, listed)
        except Exception as exc:  # noqa: BLE001 - the list then lives in memory only, as before
            self._once("keep", "alerts: the list of what was reported could not be saved (%s); after a "
                               "restart, the end of a problem reported before it gets no message"
                       % type(exc).__name__)

    def _recall(self):
        """Read the list written down by the Nadi that ran before this one. Anything that is not
        the shape `_listed` writes is left out."""
        if self._memory is None:
            return
        try:
            listed = self._memory.get(TOLD_KEY)
        except Exception:  # noqa: BLE001 - start with an empty list
            return
        if not isinstance(listed, list):
            return
        for item in listed[-TOLD_MAX:]:
            if not (isinstance(item, list) and len(item) == 3):
                continue
            key, level, kinds = item
            if isinstance(key, list) and len(key) == 2 and key[0] == "unnamed" and isinstance(key[1], int):
                key = ("unnamed", key[1])
                self._unnamed = max(self._unnamed, key[1])
            elif not isinstance(key, str):
                continue
            if level not in _WORSE or not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds):
                continue
            self._told[key] = {"level": level, "kinds": set(kinds)}
        self._kept = self._listed()

    # ------------------------------------------------------------ the worker thread

    def _run(self):
        try:
            held = []
            while not self._stopping.is_set():
                held = self._gather()
                if not self._stopping.is_set():
                    self._deliver(held)
                    held = []
            # Nadi is stopping. What is still waiting gets one try and no pauses: after a restart
            # the journal does not repeat an entry, so this is its only chance of a message.
            held.extend(self._drain())
            self._deliver(held, pauses=())
        except Exception as exc:  # noqa: BLE001 - better a thread that ends than one that spins
            util.log("alerts: the sender stopped on a bug (%s); no more messages until Nadi is restarted"
                     % type(exc).__name__)

    def _take(self, timeout):
        """The next hand-over. With no timeout this sleeps until there is one, for days if
        need be: a blocking wait on a lock, with nothing to wake it but `notify` or `stop`."""
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def _gather(self):
        """Wait for a change, then keep collecting for `gather_s`, so a burst is one message."""
        events = []
        first = self._take(None)
        if first is not _STOP:
            events.extend(first)
        until = self._clock() + self._gather_s
        while not self._stopping.is_set():
            left = until - self._clock()
            if left <= 0:
                break
            more = self._take(left)
            if more is None:
                break
            if more is not _STOP:
                events.extend(more)
        return events

    def _drain(self):
        events = []
        while True:
            try:
                more = self._queue.get_nowait()
            except queue.Empty:
                return events
            if more is not _STOP:
                events.extend(more)

    def _pause(self, seconds):
        """Wait between two tries. True when Nadi began to stop meanwhile."""
        return self._stopping.wait(seconds)

    def _deliver(self, events, pauses=None):
        """One message for all of `events`, to every target. Never raises."""
        if not events:
            return
        try:
            self._send_all(compose(events, self.server_name), self._pauses if pauses is None else pauses)
        except Exception as exc:  # noqa: BLE001 - a bug costs one message, not the thread
            self._once("deliver", "alerts: a message could not be put together (%s) and is dropped"
                       % type(exc).__name__)

    def _send_all(self, note, pauses):
        link = self.settings.get("link")
        waiting = [(n, target, None) for n, target in enumerate(self.targets, 1)]
        tries = 0
        while waiting:
            tries += 1
            failed = []
            # Every target gets its try before anyone waits: one service being down must
            # not hold up the message to the other.
            for n, target, _why in waiting:
                try:
                    self._send(target, note, link)
                except Unready as exc:
                    self._once((n, "unready", str(exc)),
                               "alerts: target %d (%s) is skipped: %s" % (n, target["kind"], exc))
                except Failed as exc:
                    failed.append((n, target, str(exc)))
                except Exception as exc:  # noqa: BLE001 - only its kind: its text is not known to be free of secrets
                    failed.append((n, target, type(exc).__name__))
                else:
                    # It works (again): the next problem with this target is worth a line again.
                    self._logged = {key for key in self._logged if not (isinstance(key, tuple) and key[0] == n)}
            waiting = failed
            if not waiting or tries > len(pauses) or self._pause(pauses[tries - 1]):
                break
        for n, target, why in waiting:
            self._once((n, "failed"), "alerts: a message to target %d (%s) could not be sent, tried %s (%s). "
                                      "It is dropped; the journal on the page still has it."
                       % (n, target["kind"], "once" if tries == 1 else "%d times" % tries, why))

    def _once(self, key, message):
        """One line in the log for a problem, then quiet about it until it has gone away."""
        if key in self._logged:
            return
        self._logged.add(key)
        util.log(message)


# ---------------------------------------------------------------- the two setup commands


USAGE = """\
Usage, in the backend folder, with NADI_CONFIG set to the settings file:

  python3 -m nadi.alerts test      send one test message to every target
  python3 -m nadi.alerts chat      show the chats that have written to your Telegram bot,
                                   and save the chat to chat_file when there is exactly one
  python3 -m nadi.alerts chat 2    save the second chat of that list
"""


def _load(env, say):
    """The checked `[alerts]` table and the server's name, or None after saying why not."""
    from . import config             # here and not at the top: config itself imports this module
    try:
        settings, watch = config.load(env)
    except ConfigError as exc:
        say("The settings can't be used: %s" % exc)
        return None
    table = watch["alerts"]
    if not table["to"]:
        say("Alerts are off: there is no [[alerts.to]] entry. Nadi is using %s." % settings.source)
        return None
    name = settings.name
    if not name:
        import socket
        name = socket.gethostname()
    return table, name


def _test(table, name, say):
    note = {"name": _plain(name, 64) or "The server", "level": "info", "mark": "", "head": "A test from Nadi",
            "lines": ["Alerts are set up. A message like this one comes when something needs a look."]}
    worked = True
    for n, target in enumerate(table["to"], 1):
        try:
            deliver(target, note, table.get("link"))
            say("%d. %s: sent" % (n, target["kind"]))
        except (Unready, Failed) as exc:
            worked = False
            say("%d. %s: not sent, %s" % (n, target["kind"], exc))
    return 0 if worked else 1


def chats_from(answer):
    """The chats in Telegram's answer to getUpdates -> [{"id", "type", "name"}], in the order they wrote."""
    found = {}
    updates = answer.get("result") if isinstance(answer, dict) else None
    for update in updates if isinstance(updates, list) else []:
        for part in update.values() if isinstance(update, dict) else []:
            chat = part.get("chat") if isinstance(part, dict) else None
            if not isinstance(chat, dict) or not isinstance(chat.get("id"), int) or isinstance(chat.get("id"), bool):
                continue
            name = chat.get("first_name") or chat.get("title") or ""         # a group has a title and no first name
            found.setdefault(chat["id"], {"id": chat["id"], "type": _plain(chat.get("type"), 20) or "chat",
                                          "name": _plain(name, 80)})
    return list(found.values())


def _save_chat(path, chat_id):
    """Write the chat id where the settings say, readable by this user only."""
    full = os.path.expanduser(path)
    folder = os.path.dirname(full)
    if folder:
        os.makedirs(folder, mode=0o700, exist_ok=True)
    fd = os.open(full, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)             # a file that was already there keeps its old mode otherwise
        os.write(fd, ("%d\n" % chat_id).encode("ascii"))
    finally:
        os.close(fd)


def _chat(table, pick, say):
    targets = [(n, t) for n, t in enumerate(table["to"], 1) if t["kind"] == "telegram"]
    if not targets:
        say("There is no Telegram target in the settings file.")
        return 1
    result = 0
    for n, target in targets:
        say("Target %d (telegram):" % n)
        try:
            token = _telegram_token(target)
            chats = chats_from(_call("https://api.telegram.org/bot%s/getUpdates" % token, secrets=(token,)))
        except (Unready, Failed) as exc:
            say("  Telegram could not be asked: %s" % exc)
            result = 1
            continue
        if not chats:
            say("  Nobody has written to the bot yet. Send it any message from your phone, then run this again.")
            result = 1
            continue
        # Only the kind of chat and a first name. The id is what the bot writes to, and
        # this output may end up pasted somewhere: it goes to the file, not to the screen.
        for i, chat in enumerate(chats, 1):
            say("  %d. %s chat%s" % (i, chat["type"], ", %s" % chat["name"] if chat["name"] else ""))
        if pick is not None and not 1 <= pick <= len(chats):
            say("  There is no chat %d in this list." % pick)
            result = 1
            continue
        if not target.get("chat_file"):
            say("  Nothing was saved: this target has its chat in the settings file, not in a chat_file.")
            continue
        if pick is None and len(chats) > 1:
            say("  Nothing was saved: more than one chat has written to the bot. "
                "Save one with its number, like: python3 -m nadi.alerts chat 1")
            result = 1
            continue
        chosen = chats[(pick or 1) - 1]
        try:
            _save_chat(target["chat_file"], chosen["id"])
        except OSError as exc:
            say("  The chat could not be saved in %s (%s)." % (target["chat_file"], exc.strerror or type(exc).__name__))
            result = 1
            continue
        say("  Saved that chat in %s. Now try: python3 -m nadi.alerts test" % target["chat_file"])
    return result


def main(argv=None, env=None, out=None):
    """`python3 -m nadi.alerts test` and `... chat`. Returns the exit code."""
    argv = sys.argv[1:] if argv is None else list(argv)
    out = sys.stdout if out is None else out

    def say(line):
        out.write(line + "\n")

    pick = None
    if argv[:1] == ["chat"] and len(argv) == 2 and argv[1].isdigit():
        pick = int(argv.pop())
    if argv not in (["test"], ["chat"]):
        say(USAGE.rstrip())
        return 2
    loaded = _load(env, say)
    if loaded is None:
        return 2
    table, name = loaded
    if argv == ["test"]:
        return _test(table, name, say)
    return _chat(table, pick, say)


if __name__ == "__main__":
    sys.exit(main())
