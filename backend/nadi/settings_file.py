"""Changing the settings file by hand's rules: one block in, everything else as it was.

Two things use this:

- the page's "Watch it" button (watching.py): it puts one `[[services]]` block into the file on
  the server, or takes that same block out again;
- deploy.sh: before it sends the settings file from the computer you deploy from, it brings home
  what only the server has (`merge`), and then puts the result in place (`put`).

Python can read TOML but not write it, and a file written anew from what was read would lose its
comments and its order. So the text itself is changed, a few lines at a time, and every change is
proved before it counts: the new text is read again, and what it says must be exactly what the
old one said plus (or minus) the one entry. A change that cannot be proved is not made.

How the file is replaced (`SettingsFile.change`): under a lock that Nadi and deploy.sh share, the
file is read, changed, checked with Nadi's own checks (config.py), written under another name
beside it with the same permissions, and renamed over it. The rename is one step for the kernel:
whoever reads the file gets the old one or the new one, never half of it. Just before that, the
file is read once more. When someone saved it in an editor meanwhile, nothing is replaced.
"""

import contextlib
import difflib
import errno
import fcntl
import hashlib
import os
import re
import sys
import tempfile
import time

from . import config
from .util import ConfigError

LOCK_WAIT_S = 5.0
MAX_BYTES = 1024 * 1024             # a settings file is a few KB; more than this is something else
BASE_SUFFIX = ".deployed"           # beside the file: what the last deploy put there (deploy.sh)
KEPT_SUFFIX = ".replaced"           # beside the file: the one before it, when a deploy changed it


class Busy(Exception):
    """Someone else held the lock the whole time."""


class Changed(Exception):
    """The file is not the one that was read, or the text to take out is not in it any more."""


class CannotPlace(Exception):
    """There is no place in this file where a block can be proved to be right."""


# ---------------------------------------------------------------- the text of a TOML file

def _string_end(text, i):
    """The place right after the string that starts at `i`. An unfinished one ends the text."""
    quote = text[i]
    if text.startswith(quote * 3, i):
        i += 3
        while i < len(text):
            if quote == '"' and text[i] == "\\":
                i += 2
            elif text.startswith(quote * 3, i):
                i += 3
                while i < len(text) and text[i] == quote:      # up to two more quotes belong to the string
                    i += 1
                return i
            else:
                i += 1
        return len(text)
    i += 1
    while i < len(text) and text[i] != "\n":
        if quote == '"' and text[i] == "\\":
            i += 2
        elif text[i] == quote:
            return i + 1
        else:
            i += 1
    return min(i, len(text))


def parts(text):
    """The file as a list of (kind, start, end): `blank`, `comment`, `header` or `value` (a key with
    its whole value, however many lines that takes). `end` is after the line's end."""
    out = []
    i = 0
    while i < len(text):
        start = i
        while i < len(text) and text[i] in " \t\r":
            i += 1
        first = text[i] if i < len(text) else "\n"
        kind = {"\n": "blank", "#": "comment", "[": "header"}.get(first, "value")
        depth = 0
        while i < len(text):
            ch = text[i]
            if ch in "\"'":
                i = _string_end(text, i)
                continue
            if ch == "#":
                while i < len(text) and text[i] != "\n":
                    i += 1
                continue
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == "\n" and depth <= 0:
                break
            i += 1
        i = min(i + 1, len(text))
        out.append((kind, start, i))
    return out


def _table_of(line):
    """The first name in a header line: `[[services]]` and `[services.expect]` -> "services"."""
    try:
        return next(iter(config.tomllib.loads(line)), None)
    except (config.tomllib.TOMLDecodeError, RecursionError):
        return None


def _block_end(items, header):
    """Where the block of the header `items[header]` ends in the text: after its last value. A comment
    that sits directly under that is still part of it; one that sits directly on the next table is
    that table's."""
    stop = header
    n = header + 1
    while n < len(items) and items[n][0] != "header":
        if items[n][0] == "value":
            stop = n
        n += 1
    tail = stop + 1
    while tail < len(items) and items[tail][0] == "comment":
        tail += 1
    if tail < len(items) and items[tail][0] == "header":
        tail = stop + 1
    return items[tail - 1][2]


def _place(text):
    """Where a new `[[services]]` block goes: right after the last one. With none yet: the end of the file."""
    items = parts(text)
    last = None
    for n, (kind, start, end) in enumerate(items):
        if kind == "header" and _table_of(text[start:end]) == "services":
            last = n
    return len(text) if last is None else _block_end(items, last)


def _blocks(text):
    """The text cut into its blocks: each header with its values, and with the blank lines and
    comments above it. Together they are the text."""
    items = parts(text)
    out, at = [], 0
    for n, (kind, _start, _end) in enumerate(items):
        if kind == "header":
            end = _block_end(items, n)
            out.append(text[at:end])
            at = end
    return out + ([text[at:]] if at < len(text) else [])


def _newline(text):
    first = text.find("\n")
    return "\r\n" if first > 0 and text[first - 1] == "\r" else "\n"


def toml_string(value):
    """A TOML basic string. The words may be someone else's (a unit's description), so quotes,
    backslashes and everything that is not plain printable text are escaped."""
    out = []
    for ch in str(value):
        code = ord(ch)
        if ch in '\\"':
            out.append("\\" + ch)
        elif 0xD800 <= code <= 0xDFFF:
            continue                    # half of a pair: no TOML string can hold it
        elif ch.isprintable():
            out.append(ch)
        else:
            out.append("\\u%04x" % code if code < 0x10000 else "\\U%08x" % code)
    return '"%s"' % "".join(out)


def service_block(entry, note=None):
    """The lines of one `[[services]]` entry, in the style of nadi.example.toml. `note` is a comment above it."""
    width = max(len(key) for key in entry)
    lines = ["# " + note] if note else []
    lines.append("[[services]]")
    for key, value in entry.items():
        if isinstance(value, (list, tuple)):
            shown = "[%s]" % ", ".join(toml_string(v) for v in value)
        else:
            shown = toml_string(value)
        lines.append("%s = %s" % (key.ljust(width), shown))
    return "\n".join(lines) + "\n"


def _said(text):
    return config.tomllib.loads(text)


def add_service(text, entry, note=None):
    """`text` with one more `[[services]]` block -> (new text, the piece that was put in).

    CannotPlace when the result does not say exactly what the file said before, plus the entry."""
    nl = _newline(text)
    at = _place(text)
    before, after = text[:at], text[at:]
    piece = nl + service_block(entry, note).replace("\n", nl)
    if before and not before.endswith("\n"):
        piece = nl + piece
    if not before:
        piece = piece[len(nl):]
    if after and not after.lstrip(" \t\r").startswith("\n"):
        piece += nl                     # the next table starts right here: keep a line between them
    new = before + piece + after
    old_said = _said(text)
    want = dict(old_said, services=list(old_said.get("services") or []) + [dict(entry)])
    try:
        if _said(new) != want:
            raise CannotPlace("the services are written in a form a block cannot be added to")
    except (config.tomllib.TOMLDecodeError, RecursionError):
        raise CannotPlace("the services are written in a form a block cannot be added to")
    return new, piece


def remove_service(text, piece, key):
    """`text` without the piece `add_service` put in. None when no entry has that key any more.
    Changed when the entry is there but the piece is not, as it was: someone edited it since."""
    old_said = _said(text)
    services = old_said.get("services")
    services = services if isinstance(services, list) else []
    left = [s for s in services if not (isinstance(s, dict) and s.get("key") == key)]
    if len(left) == len(services):
        return None
    for part in (piece, piece.strip("\r\n") + _newline(text)):
        if not part.strip() or text.count(part) != 1:
            continue
        new = text.replace(part, "", 1)
        want = dict(old_said, services=left)
        try:
            said = _said(new)
        except config.tomllib.TOMLDecodeError:
            continue
        if not left:
            said.setdefault("services", [])
        if said == want:
            return new
    raise Changed("the entry %s was edited since" % key)


# ---------------------------------------------------------------- the file

def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_bytes(path):
    """The file's bytes, or None when there is none. Never more than MAX_BYTES."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(data) > MAX_BYTES:
        raise ConfigError("the settings file %s is far too big" % path)
    return data


@contextlib.contextmanager
def locked(folder, wait=LOCK_WAIT_S):
    """One writer at a time: a lock on the folder the file is in, so no lock file is left lying about.
    The kernel lets go of it when its holder ends, however it ends."""
    fd = os.open(folder, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0))
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, errno.EINTR):
                    raise
                if time.monotonic() >= deadline:
                    raise Busy()
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def write_beside(path, data, mode, unless=None):
    """Put `data` at `path` in one step, with these permissions. `unless()` is asked right before the
    rename; when it says True, nothing is replaced and Changed is raised."""
    folder = os.path.dirname(path)
    fd, temp = tempfile.mkstemp(prefix=".%s." % os.path.basename(path), suffix=".new", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fchmod(fh.fileno(), mode)
            os.fsync(fh.fileno())
        if unless is not None and unless():
            raise Changed("the file was saved by someone else just now")
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
    with contextlib.suppress(OSError):          # so that the rename itself survives a power cut
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class SettingsFile:
    """One settings file on disk. `change` is the only way it is ever written."""

    def __init__(self, path, wait=LOCK_WAIT_S):
        self.path = path
        self.wait = wait

    def text(self):
        data = read_bytes(self.path)
        return None if data is None else data.decode("utf-8")

    def change(self, edit):
        """`edit(text)` returns (new text or None for "leave it", a result). Returns (what the
        file says now, as config.check_bytes gives it, and the result).

        Raises ConfigError (the file, as it is or as it would be, does not pass Nadi's checks), Busy,
        Changed, CannotPlace or OSError. After any of them the old file is still there, untouched."""
        real = os.path.realpath(self.path)      # a link stays a link; the file it leads to is replaced
        with locked(os.path.dirname(real), self.wait):
            old = read_bytes(real)
            if old is None:
                raise ConfigError("there is no settings file at %s" % self.path)
            before = config.check_bytes(old, self.path)
            new_text, result = edit(old.decode("utf-8"))
            if new_text is None:
                return before, result
            new = new_text.encode("utf-8")
            after = config.check_bytes(new, self.path)
            mode = os.stat(real).st_mode & 0o777
            write_beside(real, new, mode, unless=lambda: read_bytes(real) != old)
            return after, result


# ---------------------------------------------------------------- bringing the server's changes home

LISTS = ("services", "doors", "shares", "jobs")     # lists of entries, each with a key of its own
_ENTRY = {"services": "service", "doors": "door", "shares": "share", "jobs": "job"}
_NONE = object()


def facts(raw):
    """What a settings file says, one fact at a time: {(table, key, …): value}. Two people who change
    different facts do not get in each other's way, wherever the lines stand."""
    out = {}
    for name, value in raw.items():
        if name in LISTS and isinstance(value, list) and all(
                isinstance(item, dict) and isinstance(item.get("key"), str) for item in value):
            out[(name,)] = "a list"
            for item in value:
                out[(name, item["key"])] = "an entry"
                for key, inner in item.items():
                    out[(name, item["key"], key)] = inner
        else:
            _tables(out, (name,), value)
    return out


def _tables(out, path, value):
    if isinstance(value, dict):
        out[path] = "a table"
        for key, inner in value.items():
            _tables(out, path + (key,), inner)
    else:
        out[path] = value


def _merge_blocks(base, mine, theirs):
    """What both sides kept of the base, and in between what either side put in. A block that one side
    changed is one it took out and put in anew. Two sides that changed one block give it twice, and
    the proof in `merge` turns that down."""
    kept, put_in = [], []
    for side in (mine, theirs):
        keep, new = set(), {}
        at = at_side = 0
        for m in difflib.SequenceMatcher(None, base, side, autojunk=False).get_matching_blocks():
            new[at] = side[at_side:m.b]
            keep.update(range(m.a, m.a + m.size))
            at, at_side = m.a + m.size, m.b + m.size
        kept.append(keep)
        put_in.append(new)
    out = []
    for n in range(len(base) + 1):
        ours = put_in[0].get(n, [])
        out += ours + [block for block in put_in[1].get(n, []) if block not in ours]
        if n in kept[0] and n in kept[1]:
            out.append(base[n])
    return out


def _merge_lines(base, mine, theirs):
    """The lines both sides kept, with what each side changed between them. Where both changed the
    same lines in different ways: None. Two pieces put in at one place both stay, mine first."""
    ours = difflib.SequenceMatcher(None, base, mine, autojunk=False).get_matching_blocks()
    others = difflib.SequenceMatcher(None, base, theirs, autojunk=False).get_matching_blocks()
    sync = []                                   # (base from, base to, where that is in mine, in theirs)
    i = j = 0
    while i < len(ours) and j < len(others):
        a, b = ours[i], others[j]
        low, high = max(a.a, b.a), min(a.a + a.size, b.a + b.size)
        if low < high:
            sync.append((low, high, a.b + low - a.a, b.b + low - b.a))
        if a.a + a.size < b.a + b.size:
            i += 1
        else:
            j += 1
    sync.append((len(base), len(base), len(mine), len(theirs)))
    out = []
    at = at_mine = at_theirs = 0
    for low, high, in_mine, in_theirs in sync:
        was, left, right = base[at:low], mine[at_mine:in_mine], theirs[at_theirs:in_theirs]
        if left == right or right == was:
            out += left
        elif left == was:
            out += right
        elif not was:
            out += left + right
        else:
            return None
        out += base[low:high]
        at, at_mine, at_theirs = high, in_mine + high - low, in_theirs + high - low
    return out


def _ended(text):
    return text if not text or text.endswith("\n") else text + "\n"


def _twice(raw):
    """The user units that more than one `[[services]]` entry names."""
    seen, out = set(), set()
    for item in raw.get("services") or []:
        unit = (item.get("scope"), item.get("unit")) if isinstance(item, dict) else None
        if unit and unit[1]:
            if unit in seen:
                out.add(unit[1])
            seen.add(unit)
    return out


class Merged:
    """What `merge` found. `state`: "same" (the server has nothing of its own), "merged" (`text` is
    this computer's file with it), "outside" (the same, but something other than a service changed)
    or "conflict" (`why` says it)."""

    def __init__(self, state, text=None, changes=(), why=None):
        self.state = state
        self.text = text
        self.changes = list(changes)
        self.why = why


def _words(changed, theirs, mine):
    """The server's own changes, one short line each."""
    entries, lines = {}, []
    for path in changed:
        if path[0] in LISTS and len(path) > 1:
            entries.setdefault(path[:2], []).append(path)
        elif theirs.get(path) not in ("a table", "a list") and mine.get(path) not in ("a table", "a list"):
            name = ".".join(str(p) for p in path)
            lines.append(("%s was taken out" if path not in theirs else
                          "%s was added" if path not in mine else "%s was changed") % name)
    for (table, key), paths in entries.items():
        what = _ENTRY[table]
        there, here = theirs.get((table, key, "label")), mine.get((table, key, "label"))
        name = "%s %s (%s)" % (what, key, there or here) if there or here else "%s %s" % (what, key)
        if (table, key) not in theirs:
            lines.append(name + " was taken out")
        elif (table, key) not in mine:
            lines.append(name + " was added")
        else:
            lines.append("%s was changed: %s" % (name, ", ".join(sorted(str(p[-1]) for p in paths))))
    return lines


def merge(mine, theirs, base=None):
    """Bring what only the server's file (`theirs`) has into this computer's (`mine`) -> Merged.

    `base` is what the last deploy sent: with it, every difference has an owner. Something the server
    lacks was taken out there; something this computer lacks was taken out here. Without it (the first
    deploy that keeps it) nobody can tell, so nothing is taken out: what either file has stays.

    The text is merged, block by block and, where that fails, line by line, so comments and order stay.
    What the result has to say is worked out apart from that, from the facts alone, and the two must
    agree."""
    if theirs == mine or (base is not None and theirs == base):
        return Merged("same")
    try:
        said = _said(theirs)
    except (config.tomllib.TOMLDecodeError, RecursionError) as exc:
        return Merged("conflict", why="the settings file on the server is not valid TOML (%s)" % exc)
    here, there = facts(_said(mine)), facts(said)
    was = None
    if base is not None:
        try:
            was = facts(_said(base))
        except (config.tomllib.TOMLDecodeError, RecursionError):
            base = None
    if base is None:
        was = {path: value for path, value in here.items() if there.get(path, _NONE) == value}
    changed = [path for path in dict.fromkeys(list(there) + list(was))
               if there.get(path, _NONE) != was.get(path, _NONE)]
    ours = [path for path in changed if here.get(path, _NONE) != there.get(path, _NONE)]
    words = _words(ours, there, here)

    want = dict(here)
    for path in ours:
        if here.get(path, _NONE) != was.get(path, _NONE):
            return Merged("conflict", changes=words, why="%s is different in the two files" % ".".join(map(str, path)))
        if path in there:
            want[path] = there[path]
        else:
            want.pop(path, None)
    why = "both files changed the same lines"
    for cut, put_together in ((_blocks, _merge_blocks), (lambda text: text.splitlines(True), _merge_lines)):
        a, b = cut(_ended(mine)), cut(_ended(theirs))
        if base is None:
            same = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
            old = [piece for m in same for piece in a[m.a:m.a + m.size]]
        else:
            old = cut(_ended(base))
        merged = put_together(old, a, b)
        if merged is None:
            continue
        text = "".join(merged)
        try:
            said = _said(text)
            if facts(said) != want:
                continue
            config.check_bytes(text.encode("utf-8"), "the two files put together")
        except (config.tomllib.TOMLDecodeError, RecursionError):
            continue
        except ConfigError as exc:
            why = str(exc)
            continue
        break
    else:
        return Merged("conflict", changes=words, why=why)
    if text == _ended(mine):
        return Merged("same")
    double = _twice(said) - _twice(_said(mine)) - _twice(_said(theirs))
    if double:
        return Merged("conflict", changes=words, why="both files watch %s, under two names" % ", ".join(sorted(double)))
    outside = any(path[0] != "services" for path in ours)
    return Merged("outside" if outside else "merged", text, words or ["a comment was changed"])


def difference(mine, theirs):
    """The two files side by side, the way `diff -u` shows it."""
    return "\n".join(line.rstrip("\r\n") for line in difflib.unified_diff(
        mine.splitlines(True), theirs.splitlines(True), "on this computer", "on the server", n=2))


# ---------------------------------------------------------------- what deploy.sh runs

# The exit codes of `merge`, which deploy.sh reads.
SAME, FAILED, BROUGHT, OUTSIDE, CONFLICT = 0, 2, 10, 11, 12
SERVER_CHANGED = 3                  # of `put`: the file is not the one deploy.sh looked at


def _merge_command(args):
    """merge [--all] <this computer's file> <the server's> [<what the last deploy sent>]
    Writes the result into the first file. Without --all, only changes to services are taken."""
    take_all = "--all" in args
    names = [a for a in args if a != "--all"]
    texts = [(read_bytes(name) or b"").decode("utf-8") for name in names[1:3]]
    mine = SettingsFile(names[0])
    text = mine.text()
    done = merge(text, texts[0], texts[1] if len(texts) > 1 else None)
    if done.state == "same":
        return SAME
    for line in done.changes:
        print("  " + line)
    if done.state == "conflict" or (done.state == "outside" and not take_all):
        if done.why:
            print("  Why this stops: %s." % done.why.rstrip("."))
        print("\n" + difference(text, texts[0]))
        return CONFLICT if done.state == "conflict" else OUTSIDE

    def edit(now):
        if now != text:
            raise Changed("%s was saved by someone else just now" % names[0])
        return done.text, None
    mine.change(edit)
    return BROUGHT


def _gone_command(args):
    """gone <this computer's file> <the server's>
    Prints what sending the first takes off the server. It was taken out here, or this is an old copy
    of the settings: only a person can tell, so a deploy says it and never does it in silence."""
    here, there = [facts(_said((read_bytes(name) or b"").decode("utf-8"))) for name in args]
    out = [path for path in there if path[0] in LISTS and len(path) == 2 and path not in here]
    for path in out:
        label = there.get(path + ("label",))
        print("  %s %s%s" % (_ENTRY[path[0]], path[1], " (%s)" % label if label else ""))
    return 0


def _put_command(args):
    """put <expected sha256, or "none"> <path>   (the new file on standard input)
    The file it replaces stays beside it as <path>.replaced."""
    expected, path = args
    data = sys.stdin.buffer.read(MAX_BYTES + 1)
    config.check_bytes(data, "that was sent")
    real = os.path.realpath(path)
    with locked(os.path.dirname(real)):
        old = read_bytes(real)
        if (digest(old) if old is not None else "none") != expected:
            return SERVER_CHANGED
        if old is not None and old != data:
            write_beside(real + KEPT_SUFFIX, old, 0o600)
        write_beside(real, data, 0o600, unless=lambda: read_bytes(real) != old)
        write_beside(real + BASE_SUFFIX, data, 0o600)
    return 0


def main(argv):
    commands = {"merge": _merge_command, "gone": _gone_command, "put": _put_command}
    if not argv or argv[0] not in commands:
        sys.stderr.write("usage: python3 -m nadi.settings_file merge|gone|put …\n")
        return FAILED
    try:
        return commands[argv[0]](argv[1:])
    except Changed as exc:
        print("  %s" % exc)
        return SERVER_CHANGED
    except Busy:
        print("  another change to the settings file is still under way")
        return SERVER_CHANGED
    except (ConfigError, CannotPlace, OSError, UnicodeDecodeError) as exc:
        print("  %s" % exc)
        return FAILED


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
