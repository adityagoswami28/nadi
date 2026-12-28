"""Rewind: the server as it was at any minute of the last days (API.md "Rewind").

With `[rewind]`, once a minute, in the same write as the minute row of the history, Nadi keeps
one more row: the moment. It holds what the page needs to draw the server at that minute and
the minute row lacks. The minute row keeps the vitals as before; a moment never repeats them.

What a moment keeps (format 1), as compact JSON compressed with zlib:

    {"verdict":  {"level", "headline", "summary", "issues": [{"key", "level", "title"}]},
     "threads":  [[thread id, its load averaged over the minute], ...],
     "services": [{"key", "state", "ok", "mem", "found", "label" (found ones only)}],
     "doors":    [{"key", "ok"}],  "shares": [{"key", "ok"}],
     "jobs":     [{"key", "last_ts", "last_ok", "running"}],
     "containers": {"state", "items": [{"name", "state", "mem", "ok"}]},
     "procs":    {"by_cpu": [{"name", "service", "cpu_pct", "mem"}] (six), "by_mem": [...]}}

In the row, a list of objects is kept by column, `{"#": how many, field: [values], ...}`, so a
field's name is written once, and memory is kept to three figures (what the page shows). zlib
starts from a preset dictionary of the words every moment has (ZDICTS, one for each format:
changing it means a new format). That keeps a minute near 650 bytes, 800 on a bad one.

Each part is kept only when the snapshot has it at the time, so a part that comes later is
kept from then on, and an old row without it still answers. The snapshot taken is the one at
the worst verdict of the minute (the latest of equals), so a short alarm is never lost between
two minutes; the threads' loads are the minute's average. The level of that verdict also goes
in a column of its own, so the strip never opens a row. Logs, command lines, addresses and
everything else the table does not name are never kept.

Reading back: a moment comes out in the shape of `/api/now`. What a moment does not keep is
taken from the live snapshot (the settings' labels, the host's names) or set to null, as API.md
says field by field. A row that can't be read costs that moment: the minute answers with the
vitals only. A row of another format is read for the parts it has.
"""

import json
import math
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict

from .config import REWIND_DAYS_MAX
from .rules import LEVELS
from .store import SERIES
from .util import log_once, safe

FORMAT = 1
RANGES = {"1h": (60, 60), "24h": (300, 288), "7d": (1800, 336)}     # range -> (mark seconds, marks)
DEFAULT_RANGE = "24h"
NEAR_S = 120              # a moment answers for a time at most this far from its minute
GAP_S = 120               # the strip shows a stretch without moments from this long
STRIP_TTL_S = 60.0        # each range is built at most once a minute
AT_ONCE = 2               # moments and strips built at the same time, for everyone together
WAIT_S = 2.0              # how long a request waits for its turn before it is answered 503 busy
MOMENTS_KEPT = 64         # answers of /api/moment kept, by the minute they are for
MOMENT_TTL_S = 60.0       # how long a kept answer is given out (it borrows labels from the live page)
EVENTS = 40
BUSIEST = 6
MAX_ROW = 1 << 20         # a row opens to at most 1 MB; one that would be bigger counts as damaged
_NAMES = {n: name for name, n in LEVELS.items()}

# What a moment keeps of each list of the snapshot.
ROWS = {
    "services": ("key", "state", "ok", "mem", "found"),
    "doors": ("key", "ok"),
    "shares": ("key", "ok"),
    "jobs": ("key", "last_ts", "last_ok", "running"),
}
CONTAINER = ("name", "state", "mem", "ok")
PROC = ("name", "service", "cpu_pct", "mem")

OFF = {"on": False, "keep_days": None, "since": None}

# zlib's preset dictionary for each format. A row is read with its own format's, so this one must
# never change: a new dictionary is a new format.
ZDICTS = {1: (
    b'{"verdict":{"level":"ok","headline":"At peace","summary":"","issues":{"#":0,"key":["service.","door.",'
    b'"share.","job.","container.","temp.cpu","disk.main","mem.low"],"level":["watch","warn","crit"],'
    b'"title":[" is not running"," is closed","Needs a look","A little restless","In distress"]}},'
    b'"services":{"#":0,"key":[],"state":["active","inactive","failed","activating","healthy","down",'
    b'"missing"],"ok":[true,false,null],"mem":[],"found":[false,true],"label":[null]},'
    b'"doors":{"#":0,"key":[],"ok":[true]},"shares":{"#":0,"key":[],"ok":[true]},'
    b'"jobs":{"#":0,"key":[],"last_ts":[],"last_ok":[true],"running":[false]},'
    b'"containers":{"state":"ok","items":{"#":0,"name":[],"state":["running","exited","restarting"],'
    b'"mem":[],"ok":[true]}},"procs":{"by_cpu":{"#":6,"name":["python3","node","postgres","dockerd",'
    b'"systemd"],"service":[null],"cpu_pct":[],"mem":[000000]},"by_mem":{"#":6,"name":[],"service":[],'
    b'"cpu_pct":[],"mem":[]}},"threads":[[0,')}


def _pick(item, fields):
    return {f: item.get(f) for f in fields}


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _finite(obj):
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def _dicts(items):
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def capture(view, verdict):
    """What a moment keeps of one snapshot (without the threads' loads, which are averaged)."""
    verdict = verdict if isinstance(verdict, dict) else {}
    out = {"verdict": {
        "level": verdict.get("level"), "headline": verdict.get("headline"), "summary": verdict.get("summary"),
        "issues": [_pick(i, ("key", "level", "title")) for i in _dicts(verdict.get("issues"))]}}
    for name, fields in ROWS.items():
        if isinstance(view.get(name), list):
            rows = []
            for item in _dicts(view[name]):
                row = _pick(item, fields)
                if "mem" in row:
                    row["mem"] = _sig3(row["mem"])
                if item.get("found"):
                    row["label"] = item.get("label")         # a found service has no settings to name it
                rows.append(row)
            out[name] = rows
    containers = view.get("containers")
    if isinstance(containers, dict):
        out["containers"] = {"state": containers.get("state"),
                             "items": [dict(_pick(c, CONTAINER), mem=_sig3(c.get("mem")))
                                       for c in _dicts(containers.get("items"))]}
    procs = view.get("procs") if isinstance(view.get("procs"), dict) else {}
    out["procs"] = {k: [dict(_pick(p, PROC), mem=_sig3(p.get("mem"))) for p in _dicts(procs.get(k))[:BUSIEST]]
                    for k in ("by_cpu", "by_mem")}
    return out


def _sig3(value):
    """A byte count to three figures: 1508401152 -> 1510000000."""
    if not _num(value) or value <= 0:
        return value
    drop = int(math.floor(math.log10(value))) - 2
    return int(round(value, -drop)) if drop > 0 else value


def _columns(obj):
    """Every list of objects in `obj` turned into columns: {"#": n, field: [values]}."""
    if isinstance(obj, dict):
        return {k: _columns(v) for k, v in obj.items()}
    if isinstance(obj, list) and obj and all(isinstance(i, dict) for i in obj):
        fields = []
        for item in obj:
            fields += [f for f in item if f not in fields]
        cols = {"#": len(obj)}
        for f in fields:
            cols[f] = [_columns(item.get(f)) for item in obj]
        return cols
    return obj


def _rows(obj):
    """The reverse of _columns. Columns that are short or not lists give None."""
    if isinstance(obj, list):
        return [_rows(v) for v in obj]
    if not isinstance(obj, dict):
        return obj
    if "#" not in obj:
        return {k: _rows(v) for k, v in obj.items()}
    n = obj["#"] if isinstance(obj["#"], int) and not isinstance(obj["#"], bool) else 0
    cols = {k: v for k, v in obj.items() if k != "#" and isinstance(v, list)}
    return [{f: _rows(col[i]) if i < len(col) else None for f, col in cols.items()} for i in range(max(0, n))]


def encode(data):
    """A moment as the bytes kept in its row."""
    data = _columns(data)
    try:
        text = json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except ValueError:
        text = json.dumps(_finite(data), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    packer = zlib.compressobj(9, zdict=ZDICTS[FORMAT])
    return packer.compress(text.encode("utf-8")) + packer.flush()


def _open(blob, zdict):
    opener = zlib.decompressobj(zdict=zdict) if zdict is not None else zlib.decompressobj()
    raw = opener.decompress(bytes(blob), MAX_ROW)
    if opener.unconsumed_tail:
        raise ValueError("bigger than %d bytes" % MAX_ROW)
    return raw


def decode(blob, fmt=FORMAT):
    """The moment in a row, or None when the row can't be read. A row of a format this Nadi does
    not know is tried with every dictionary it knows, and with none."""
    tries = [ZDICTS[fmt]] if fmt in ZDICTS else list(ZDICTS.values()) + [None]
    for zdict in tries:
        try:
            data = json.loads(_open(blob, zdict).decode("utf-8"))
            return _rows(data) if isinstance(data, dict) else None
        except (zlib.error, ValueError, TypeError) as exc:
            why = exc
    log_once("moment-read", "a moment for Rewind can't be read (%s); showing that minute's vitals" % why)
    return None


class Busy(Exception):
    """Too many moments and strips are being built: the request waited its turn and did not get it."""


class Rewind:
    """Keeps the moments (fed by the sampler) and answers `/api/rewind` and `/api/moment`.

    Under load (a handle dragged on several pages at once): at most AT_ONCE moments or strips
    are built at the same time, and a request that waits longer than WAIT_S for its turn is
    answered `503 busy`. A strip is built by one request at a time for each range; the others
    wait for it and take its answer. The answers of the last MOMENTS_KEPT minutes asked for are
    kept for a minute, so the same minute asked again opens no row."""

    def __init__(self, store, settings, history=None):
        self.store = store
        self.on = bool(settings)
        self.keep_days = int(settings["keep_days"]) if self.on else None
        self.lock = threading.Lock()
        self._minute = None        # the minute being gathered
        self._worst = None         # (level, captured) at the worst verdict of that minute so far
        self._threads = {}         # thread id -> [sum of loads, samples]
        self._ready = None         # (minute, row) of the minute just over, until the history writes it
        self._since = None
        self._strips = {}          # range -> (good until, monotonic; answer)
        self._slots = threading.BoundedSemaphore(AT_ONCE)
        self._strip_locks = {name: threading.Lock() for name in RANGES}
        self._moments = OrderedDict()      # minute -> (good until, monotonic; status; answer bytes)
        self._moments_lock = threading.Lock()
        if self.on:
            if history is not None:
                history.extra = self.take
            self._since = safe("rewind", lambda: self.store.oldest_moment(self.keep_from(time.time())))

    # ---- what the snapshot says
    def keep_from(self, now):
        return now - self.keep_days * 86400

    def prune_before(self, now):
        """What the hourly clean-up drops. Without [rewind], what is left from when it was on
        goes after the longest time it could have been kept."""
        return self.keep_from(now) if self.on else now - REWIND_DAYS_MAX * 86400

    def state(self):
        if not self.on:
            return dict(OFF)
        return {"on": True, "keep_days": self.keep_days,
                "since": float(self._since) if self._since is not None else None}

    # ---- keeping (the sampler, every 2 s)
    def add(self, now, view, verdict):
        if not self.on:
            return
        minute = int(now // 60) * 60
        level = LEVELS.get((verdict or {}).get("level"), 0)
        turned = False
        with self.lock:
            if self._minute is not None and minute != self._minute:
                try:
                    row = self._finish()
                except Exception as exc:  # noqa: BLE001 - costs this moment, never the next ones
                    log_once("moment-build", "a moment for Rewind can't be made (%s: %s)" % (type(exc).__name__, exc))
                    row = None
                self._ready = (self._minute, row)
                turned = True
            if minute != self._minute:
                self._minute, self._worst, self._threads = minute, None, {}
            for thread in _dicts((view.get("cpu") or {}).get("per_thread")):
                if thread.get("id") is not None:
                    acc = self._threads.setdefault(thread["id"], [0.0, 0])
                    if _num(thread.get("pct")):
                        acc[0] += thread["pct"]
                        acc[1] += 1
            if self._worst is None or level >= self._worst[0]:
                self._worst = (level, capture(view, verdict))
        if turned:
            keep_from = self.keep_from(now)
            if self._since is None or self._since < keep_from:
                self._since = safe("rewind", lambda: self.store.oldest_moment(keep_from), self._since)

    def _finish(self):
        """The row of the minute gathered so far: (format, level, data). Call with the lock held."""
        if self._worst is None:
            return None
        level, data = self._worst
        data = dict(data)
        data["threads"] = [[tid, round(s / n, 1) if n else None]
                           for tid, (s, n) in self._threads.items()]          # in the snapshot's order
        return (FORMAT, level, encode(data))

    def take(self, ts):
        """The row for the minute `ts`, for the history to write with its minute row."""
        with self.lock:
            if self._ready is not None and self._ready[0] == ts:
                row, self._ready = self._ready[1], None
                return row
            if self._minute == ts:            # Nadi is stopping: the minute in progress
                return self._finish()
        return None

    # ---- the strip
    def strip(self, range_name, now):
        step, n = RANGES[range_name]
        start = int(now // step) * step - (n - 1) * step
        keep_from = self.keep_from(now)
        since = self.store.oldest_moment(keep_from)
        levels = self.store.moment_levels(start, step, n, max(start, keep_from))
        gaps = []
        kept_from = None if since is None else max(start, since)
        # Before the first kept moment: `unkept` only where the history has minute rows (Nadi was
        # there, Rewind kept nothing or no longer keeps it); elsewhere the server was off, or Nadi was.
        if kept_from is None:
            gaps += self._kinds(start, now)
        else:
            if kept_from - start >= GAP_S:
                gaps += self._kinds(start, kept_from)
            first, last, holes = self.store.moment_holes(kept_from, now + 1)
            if first is None:
                gaps += self._kinds(kept_from, now)
            else:
                if first - kept_from >= GAP_S:
                    gaps += self._kinds(kept_from, first)
                for prev, nxt in holes:
                    gaps += self._kinds(prev + 60, nxt)
                if now - (last + 60) >= GAP_S:
                    gaps += self._kinds(last + 60, now)
        return {"range": range_name, "step_s": step,
                "since": float(since) if since is not None else None, "keep_from": round(keep_from, 1),
                "t": [start + i * step for i in range(n)],
                "level": [_NAMES.get(levels.get(i)) for i in range(n)],
                "gaps": [{"start": round(float(a), 1), "end": round(float(b), 1), "kind": kind}
                         for a, b, kind in gaps if b - a >= GAP_S]}

    def _kinds(self, start, end):
        """One stretch without moments, split by what the uptime record knows of it: `off`, `blind`,
        and `unkept` where minute rows show Nadi was there but kept no moment (Rewind was off, or
        the moment is older than keep_days). Between the outages, only the minutes the history has
        are `unkept`; the rest is `blind`."""
        pieces, reached = [], start
        for a, b, kind in self.store.outages(start, end):
            a, b = max(a, reached), min(b, end)
            if b <= a:
                continue
            if a > reached:
                pieces.append([reached, a, None])
            pieces.append([a, b, kind if kind in ("off", "blind") else "blind"])
            reached = b
        if reached < end:
            pieces.append([reached, end, None])
        split = []
        for a, b, kind in pieces:
            if kind is not None:
                split.append([a, b, kind])
                continue
            at = a
            for first, last in self.store.minute_runs(a, b):
                lo, hi = max(first, a), min(last + 60, b)
                if hi <= lo:
                    continue
                if lo > at:
                    split.append([at, lo, "blind"])
                split.append([lo, hi, "unkept"])
                at = hi
            if at < b:
                split.append([at, b, "blind"])
        out = []
        for piece in split:                  # a sliver goes with its neighbour; neighbours of a kind join
            if out and (piece[2] == out[-1][2] or piece[1] - piece[0] < GAP_S):
                out[-1][1] = piece[1]
            elif out and out[-1][1] - out[-1][0] < GAP_S:
                out[-1][1:] = piece[1:]
            else:
                out.append(piece)
        return out

    def _turn(self):
        """Wait for one of the AT_ONCE turns, WAIT_S at most. Raises Busy. Release with _slots."""
        if not self._slots.acquire(timeout=WAIT_S):
            raise Busy()

    def _strip_kept(self, range_name):
        cached = self._strips.get(range_name)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        return None

    def strip_json(self, range_name, dumps):
        kept = self._strip_kept(range_name)
        if kept is not None:
            return kept
        # One build of a range at a time: who comes while it is built waits and takes its answer.
        lock = self._strip_locks[range_name]
        if not lock.acquire(timeout=WAIT_S):
            raise Busy()
        try:
            kept = self._strip_kept(range_name)
            if kept is not None:
                return kept
            self._turn()
            try:
                body = dumps(self.strip(range_name, time.time()))
            finally:
                self._slots.release()
            self._strips[range_name] = (time.monotonic() + STRIP_TTL_S, body)
            return body
        finally:
            lock.release()

    def forget_answers(self):
        """Drop the kept moment answers. The settings they were marked with change only with a
        restart of Nadi (a new Rewind), so only the tests need this."""
        with self._moments_lock:
            self._moments.clear()

    # ---- one moment
    def _resolve(self, ts, now):
        """The kept minute that answers for `ts`: (minute, is there a full row?), or (None, the
        body of the 404)."""
        ts = min(max(ts, 0.0), 1e11)          # far outside any record: nothing near, the nearest on a side
        keep_from = self.keep_from(now)
        minute = int(ts // 60) * 60
        best = None
        for at, full in self.store.kept_minutes(minute - 3 * 60, minute + 2 * 60, keep_from).items():
            off = max(0.0, at - ts, ts - (at + 60))
            if off <= NEAR_S:
                rank = (off, not at <= ts < at + 60, abs(at + 30 - ts), at)
                if best is None or rank < best[0]:
                    best = (rank, at, full)
        if best is None:
            before, after = self.store.kept_beside(minute, keep_from)
            return None, {"error": "no-moment", "before": None if before is None else float(before),
                          "after": None if after is None else float(after)}
        return best[1], best[2]

    def _build(self, at, full, live):
        data, fmt = None, FORMAT
        if full:
            row = self.store.moment(at)
            if row is not None:
                data = decode(row[2], row[0])
                fmt = row[0] if data is not None else FORMAT
        rows = self.store.minute_rows(at, at + 1)
        vitals = dict(zip(SERIES, rows[0][1])) if rows else {}
        events = self.store.events_until(at + 60, EVENTS)
        return build(live, at, data, fmt, vitals, events)

    def moment(self, ts, now, live):
        """(status, body) of `GET /api/moment?ts=`."""
        at, full = self._resolve(ts, now)
        if at is None:
            return 404, full
        return 200, self._build(at, full, live)

    def moment_json(self, ts, now, snapshot, dumps, mark=None):
        """(status, JSON bytes) of `GET /api/moment?ts=`: from the kept answers when the minute was
        asked for in the last minute, else built in one of the AT_ONCE turns (Busy when none came).
        `snapshot` gives the live snapshot; `mark` is applied to a built answer (logs.mark)."""
        at, full = self._resolve(ts, now)
        if at is None:
            return 404, dumps(full)
        mono = time.monotonic()
        with self._moments_lock:
            kept = self._moments.get(at)
            if kept is not None and kept[0] > mono:
                self._moments.move_to_end(at)
                return 200, kept[1]
        self._turn()
        try:
            live = snapshot()
            body = self._build(at, full, live)
            if mark is not None:
                body = _live_logs(mark(body), live)
            data = dumps(body)
        finally:
            self._slots.release()
        with self._moments_lock:
            self._moments.pop(at, None)
            self._moments[at] = (time.monotonic() + MOMENT_TTL_S, data)
            while len(self._moments) > MOMENTS_KEPT:
                self._moments.popitem(last=False)          # the one asked for longest ago
        return 200, data


def _live_logs(body, live):
    """`/api/logs` knows the services of the live list only: a service of the moment that is not
    in it any more (a found one that left) gets `logs: false`, so the page offers no logs."""
    keys = {s.get("key") for s in _dicts((live or {}).get("services"))}
    if isinstance(body.get("services"), list):
        body["services"] = [dict(s, logs=False) if isinstance(s, dict) and s.get("key") not in keys else s
                            for s in body["services"]]
    return body


def _round(value, digits):
    if not _num(value):
        return None
    return int(round(value)) if digits == 0 else round(value, digits)


def _by(items, field):
    return {i.get(field): i for i in _dicts(items)}


def _overlay(base, nulls):
    """`base` with the parts a moment does not keep set as in `nulls`, where `base` has them."""
    out = dict(base)
    for key, value in nulls.items():
        if key in out:
            out[key] = value
    return out


def _verdict(kept):
    kept = kept if isinstance(kept, dict) else {}
    level = kept.get("level") if kept.get("level") in LEVELS else None
    return {"level": level, "headline": kept.get("headline"), "summary": kept.get("summary"),
            "issues": [{"key": i.get("key"), "level": i.get("level"), "title": i.get("title"), "detail": None,
                        "since": None, "next": None, "self_heals": None} for i in _dicts(kept.get("issues"))]}


def _services(live, kept):
    """The kept services in the live shape. One gone from the settings since is left out; a found
    one is shown with the name it had."""
    known = _by(live, "key")
    shape = dict.fromkeys(next(iter(known.values()), None) or
                          ("key", "label", "what", "scope", "unit", "state", "ok", "since", "mem", "auto_restart",
                           "restarts", "stopped_by", "can", "found", "first_seen", "new", "open", "logs", "watch"))
    nulls = {"since": None, "auto_restart": None, "restarts": None, "stopped_by": None, "first_seen": None,
             "new": False, "can": [], "open": None, "watch": None}
    out = []
    for item in _dicts(kept):
        base = known.get(item.get("key"))
        if base is None:
            if not item.get("found"):
                continue
            base = dict(shape, key=item.get("key"), what="", scope="user", logs=False)
        entry = _overlay(base, nulls)
        entry.update(state=item.get("state"), ok=item.get("ok"), mem=item.get("mem"))
        if item.get("found"):
            entry.update(found=True, label=item.get("label") or entry.get("label") or item.get("key"))
        elif "found" in entry:
            entry["found"] = False
        out.append(entry)
    return out


def _from_settings(live, kept, field, fields, nulls):
    """Doors, shares and jobs: the kept fields over the live entry; one gone since is left out."""
    known = _by(live, field)
    out = []
    for item in _dicts(kept):
        base = known.get(item.get(field))
        if base is not None:
            entry = _overlay(base, nulls)
            entry.update({f: item.get(f) for f in fields})
            out.append(entry)
    return out


def _containers(live, kept):
    live = live if isinstance(live, dict) else {}
    if not isinstance(kept, dict):
        return dict(live, state="off", ts=None, more=0, items=[])
    known = _by(live.get("items"), "name")
    items = []
    for item in _dicts(kept.get("items")):
        base = known.get(item.get("name")) or {}
        entry = dict(base, image=None, health=None, since=None, restarts=None, policy=None, ports=[], open=None,
                     can=[])
        entry.update(name=item.get("name"), what=base.get("what"), state=item.get("state"), mem=item.get("mem"),
                     ok=item.get("ok"))
        items.append(entry)
    return dict(live, state=kept.get("state"), ts=None, more=0, items=items)


def _procs(kept):
    kept = kept if isinstance(kept, dict) else {}
    return {"count": None, **{k: [{"pid": None, "name": p.get("name"), "user": None, "service": p.get("service"),
                                   "cpu_pct": p.get("cpu_pct"), "mem": p.get("mem")}
                                  for p in _dicts(kept.get(k))[:BUSIEST]] for k in ("by_cpu", "by_mem")}}


def build(live, at, data, fmt, vitals, events):
    """A moment in the shape of `/api/now` (API.md "One moment"). `live` is the snapshot now,
    `data` the kept moment (None: the vitals only), `vitals` the minute row by series name."""
    full = isinstance(data, dict)
    data = data if full else {}
    v = vitals
    snap = dict(live)
    snap.update(ts=float(at), at=float(at), rewound=True, kept="full" if full else "vitals",
                format=fmt if full else FORMAT)

    def has(key):
        return key in snap

    if has("host"):
        snap["host"] = dict(live["host"] or {}, boot_ts=None, uptime_s=None)
    if has("verdict"):
        snap["verdict"] = _verdict(data.get("verdict")) if full else {
            "level": None, "headline": None, "summary": None, "issues": []}
    if has("cpu"):
        cpu = dict(live["cpu"] or {})
        kinds = {t.get("id"): t.get("kind") for t in _dicts(cpu.get("per_thread"))}
        threads = [t for t in data.get("threads") or [] if isinstance(t, list) and len(t) == 2]
        cpu.update(pct=_round(v.get("cpu_pct"), 1), load=[_round(v.get("load1"), 2), None, None],
                   mhz_avg=None, mhz_max=None,
                   per_thread=[{"id": tid, "kind": kinds.get(tid), "pct": _round(pct, 1), "mhz": None}
                               for tid, pct in threads])
        snap["cpu"] = cpu
    if has("mem"):
        mem = dict.fromkeys(live["mem"] or {})
        total, pct = (live["mem"] or {}).get("total"), _round(v.get("mem_pct"), 1)
        used = int(round(total * pct / 100)) if _num(total) and pct is not None else None
        mem.update(total=total, pct=pct, used=used, available=None if used is None else total - used,
                   swap_total=(live["mem"] or {}).get("swap_total"), swap_pct=_round(v.get("swap_pct"), 1))
        snap["mem"] = mem
    if has("disks"):
        main = next((d for d in _dicts(live["disks"]) if d.get("mount") == "/"), None)
        disks = []
        if main is not None:
            pct = _round(v.get("disk_pct"), 1)
            room = (main.get("used") or 0) + (main.get("free") or 0)
            used = int(round(room * pct / 100)) if pct is not None and room else None
            disks.append(dict(main, pct=pct, used=used, free=None if used is None else room - used))
        snap["disks"] = disks
    if has("disk_io"):
        snap["disk_io"] = {"read_bps": _round(v.get("read_bps"), 0), "write_bps": _round(v.get("write_bps"), 0)}
    if has("net_io"):
        snap["net_io"] = {"rx_bps": _round(v.get("rx_bps"), 0), "tx_bps": _round(v.get("tx_bps"), 0)}
    if has("temps"):
        temps = dict(live["temps"] or {})
        now_c = {"cpu": _round(v.get("temp_c"), 1), "ssd": _round(v.get("ssd_c"), 1)}
        fans = _dicts(temps.get("fans"))
        fan = _round(v.get("fan_rpm"), 0)
        temps.update(cpu_c=now_c["cpu"], cores=[],
                     sensors=[dict(s, c=now_c[s.get("key")]) for s in _dicts(temps.get("sensors"))
                              if s.get("key") in now_c],
                     fans=[{"label": fans[0].get("label") if fans else "Fan", "rpm": fan}] if fan is not None else [])
        snap["temps"] = temps
    if has("nvme") and isinstance(live["nvme"], dict):
        snap["nvme"] = dict(live["nvme"], temp_c=_round(v.get("ssd_c"), 1))
    if has("battery"):
        battery = dict.fromkeys(live["battery"] or {})
        battery.update(present=(live["battery"] or {}).get("present"), pct=_round(v.get("batt_pct"), 1),
                       charger={"online": None, "kind": None, "max_w": None})
        snap["battery"] = battery
    if has("net"):
        snap["net"] = {"iface": None, "ip": None, "rx_total": None, "tx_total": None, "wifi": None,
                       "ping": {"gateway_ms": None, "internet_ms": None, "internet_ok": None},
                       "tailscale": {"state": None, "ip": None, "name": None, "peers": []}}
    for key, value in (("folders", {"ts": None, "base": None, "items": []}), ("demos", {"ts": None, "items": []}),
                       ("updates", {"pending": None, "security": None, "reboot_required": None,
                                    "last_run_ts": None}),
                       ("forecast", None), ("uptime", None)):
        if has(key):
            snap[key] = value
    if has("services"):
        snap["services"] = _services(live["services"], data.get("services"))
    if has("doors"):
        snap["doors"] = _from_settings(live["doors"], data.get("doors"), "key", ("ok",),
                                       {"detail": None, "open": None})
    if has("shares"):
        snap["shares"] = _from_settings(live["shares"], data.get("shares"), "key", ("ok",),
                                        {"detail": None, "open": None})
    if has("jobs"):
        snap["jobs"] = _from_settings(live["jobs"], data.get("jobs"), "key", ("last_ts", "last_ok", "running"),
                                      {"next_ts": None, "running_since": None, "started_by": None,
                                       "can_run": False})
    if has("containers"):
        snap["containers"] = _containers(live["containers"], data.get("containers"))
    if has("procs"):
        snap["procs"] = _procs(data.get("procs"))
    if has("events"):
        snap["events"] = events
    if has("actions") and isinstance(live["actions"], dict):
        snap["actions"] = {k: (val if k == "logs" else False) for k, val in live["actions"].items()}
    if has("machine"):
        snap["machine"] = {"upgrade": {"offered": False, "why_not": "rewound", "say": None, "running": False,
                                       "since": None, "last": None},
                           "restart": {"offered": False, "why_not": "rewound", "say": None, "last_ts": None},
                           "restart_window": None}         # about the hours ahead: it says nothing of the past
    if has("discover") and isinstance(live["discover"], dict):
        snap["discover"] = dict(live["discover"], ts=None, more=0)
    return snap


def answer(rewind, path, params, snapshot, mark=None):
    """(status, JSON bytes) of `GET /api/rewind` and `GET /api/moment`. `params` is the parsed
    query; `snapshot` gives the live snapshot. `mark`, when given, sets `logs` on a moment's
    services and jobs as on `/api/now` (logs.mark), and the page asks for the logs up to that
    minute. A service that is not in the live list any more (a found one that left) gets
    `logs: false`: `/api/logs` only knows the live keys."""
    from .app import dumps          # app.py imports this module
    if rewind is None or not rewind.on:
        return 404, dumps({"error": "not-enabled"})
    try:
        if path == "/api/rewind":
            wanted = params.get("range", [DEFAULT_RANGE])[-1]
            if wanted not in RANGES:        # checked against the fixed list, never used otherwise
                return 400, dumps({"error": "range must be one of 1h, 24h, 7d"})
            return 200, rewind.strip_json(wanted, dumps)
        raw = params.get("ts", [""])[-1].strip()
        try:
            ts = float(raw)
        except ValueError:
            ts = None
        if ts is None or not math.isfinite(ts):
            return 400, dumps({"error": "ts must be a time in Unix seconds"})
        return rewind.moment_json(ts, time.time(), snapshot, dumps, mark)
    except Busy:
        return 503, dumps({"error": "busy"})
    except sqlite3.Error as exc:
        log_once("rewind-read", "Rewind can't read the history file (%s)" % exc)
        return 503, dumps({"error": "unavailable"})
