"""What Nadi remembers: history and events.

In memory: a ring of the 2-second samples of the last hour (serves `live` and `1h`).
On disk (SQLite, WAL, in the data folder): one row per minute kept 90 days,
the newest 2000 events, and a small key/value table for Nadi's own state.
Two small tables for the outlook and the record: the gaps in the watching
(`outages`) and the battery's health once a day (`battery_day`).
With `[rewind]`, one more row a minute (`moment`, added in 1.5): what the page needs to
draw the server at that minute, compressed, written with the minute row (rewind.py).
"""

import collections
import json
import os
import sqlite3
import threading

from .util import log_once

# The plain series, in the order they sit in a sample tuple and a minute row.
SERIES = ("cpu_pct", "mem_pct", "swap_pct", "temp_c", "load1", "rx_bps", "tx_bps",
          "read_bps", "write_bps", "disk_pct", "batt_pct", "fan_rpm", "ssd_c")
# Maxima kept beside the averages: name -> index of the series it is the maximum of.
MAXES = (("cpu_pct_max", 0), ("temp_c_max", 3))
# The order of the series in the API's answer.
OUTPUT = ("cpu_pct", "cpu_pct_max", "mem_pct", "swap_pct", "temp_c", "temp_c_max", "load1",
          "rx_bps", "tx_bps", "read_bps", "write_bps", "disk_pct", "batt_pct", "fan_rpm", "ssd_c")
_DIGITS = {"load1": 2, "rx_bps": 0, "tx_bps": 0, "read_bps": 0, "write_bps": 0, "fan_rpm": 0}

# range -> (bucket seconds, number of buckets)
RANGES = {
    "live": (2, 150),
    "1h": (10, 360),
    "24h": (300, 288),
    "7d": (1800, 336),
    "30d": (7200, 360),
}

KEEP_MINUTES_S = 90 * 86400
KEEP_EVENTS = 2000
RING_SAMPLES = 1800          # one hour of 2-second samples

_N = len(SERIES)


class Buckets:
    """Sums, counts and maxima per time bucket; turns into the API's history answer."""

    def __init__(self, range_name, now):
        self.range = range_name
        self.step, self.n = RANGES[range_name]
        last = int(now // self.step) * self.step
        self.start = last - (self.n - 1) * self.step
        self.sums = [[0.0] * _N for _ in range(self.n)]
        self.counts = [[0] * _N for _ in range(self.n)]
        self.maxes = [[None] * len(MAXES) for _ in range(self.n)]

    def index(self, ts):
        i = int((ts - self.start) // self.step)
        return i if 0 <= i < self.n else None

    def empty(self, i):
        return not any(self.counts[i])

    def add(self, i, values, maxes=None, weight=1):
        """Add one sample (or one already-averaged row counted `weight` times) to bucket i."""
        sums, counts, mx = self.sums[i], self.counts[i], self.maxes[i]
        for j in range(_N):
            v = values[j]
            if v is not None:
                sums[j] += v * weight
                counts[j] += weight
        for k, (_name, src) in enumerate(MAXES):
            v = maxes[k] if maxes is not None else values[src]
            if v is not None and (mx[k] is None or v > mx[k]):
                mx[k] = v

    def result(self):
        series = {}
        for j, name in enumerate(SERIES):
            digits = _DIGITS.get(name, 1)
            col = []
            for i in range(self.n):
                c = self.counts[i][j]
                if not c:
                    col.append(None)
                elif digits == 0:
                    col.append(int(round(self.sums[i][j] / c)))
                else:
                    col.append(round(self.sums[i][j] / c, digits))
            series[name] = col
        for k, (name, _src) in enumerate(MAXES):
            series[name] = [None if self.maxes[i][k] is None else round(self.maxes[i][k], 1)
                            for i in range(self.n)]
        return {
            "range": self.range,
            "step_s": self.step,
            "t": [self.start + i * self.step for i in range(self.n)],
            "series": {name: series[name] for name in OUTPUT},
        }


class Store:
    """The SQLite file. One connection, shared behind a lock (the work is tiny)."""

    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=5.0)
        cols = ", ".join("%s REAL" % name for name in SERIES)
        maxcols = ", ".join("%s REAL" % name for name, _src in MAXES)
        with self.lock:
            if path != ":memory:":
                self.db.execute("PRAGMA journal_mode=WAL")
                self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS minute (ts INTEGER PRIMARY KEY, n INTEGER NOT NULL, %s, %s)"
                % (cols, maxcols))
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "ts REAL NOT NULL, level TEXT NOT NULL, kind TEXT NOT NULL, "
                "title TEXT NOT NULL, detail TEXT NOT NULL)")
            have = [row[1] for row in self.db.execute("PRAGMA table_info(events)")]
            if "link" not in have:                       # added in 1.1: older history files gain it here
                self.db.execute("ALTER TABLE events ADD COLUMN link TEXT")
            self.db.execute("CREATE INDEX IF NOT EXISTS events_ts ON events (ts)")
            self.db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            # Added in 1.1. An outage is known by its start, so noting the same one twice keeps one row.
            self.db.execute("CREATE TABLE IF NOT EXISTS outages (start_ts REAL PRIMARY KEY, "
                            "end_ts REAL NOT NULL, kind TEXT NOT NULL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS outages_end ON outages (end_ts)")
            self.db.execute("CREATE TABLE IF NOT EXISTS battery_day (day INTEGER PRIMARY KEY, "
                            "health_pct REAL NOT NULL, cycles INTEGER, n INTEGER NOT NULL)")
            # Added in 1.5 (Rewind): one row a minute, beside the minute row. `level` is the verdict's
            # level as a number (rules.LEVELS), so the strip never has to open `data`; `data` is the
            # moment as compact JSON compressed with zlib, in the layout named by `format`.
            self.db.execute("CREATE TABLE IF NOT EXISTS moment (ts INTEGER PRIMARY KEY, "
                            "format INTEGER NOT NULL, level INTEGER, data BLOB NOT NULL)")
            self.db.commit()

    def close(self):
        with self.lock:
            try:
                self.db.commit()
                self.db.close()
            except sqlite3.Error:
                pass

    # ---- key/value state
    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row[0])
        except ValueError:
            return default

    def set(self, key, value):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
                            (key, json.dumps(value)))
            self.db.commit()

    # ---- events
    def add_event(self, ts, level, kind, title, detail, link=None):
        with self.lock:
            self.db.execute("INSERT INTO events (ts, level, kind, title, detail, link) VALUES (?, ?, ?, ?, ?, ?)",
                            (float(ts), level, kind, title, detail, link))
            self.db.execute(
                "DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY ts DESC, id DESC LIMIT ?)",
                (KEEP_EVENTS,))
            self.db.commit()

    def recent_events(self, limit=40):
        with self.lock:
            rows = self.db.execute(
                "SELECT ts, level, kind, title, detail, link FROM events ORDER BY ts DESC, id DESC LIMIT ?",
                (limit,)).fetchall()
        return [{"ts": r[0], "level": r[1], "kind": r[2], "title": r[3], "detail": r[4], "link": r[5]}
                for r in rows]

    def event_count(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    # ---- minute rows
    def write_minute(self, ts, n, values, maxes, moment=None):
        """Save one minute's row. A minute that already has one (Nadi was restarted inside it,
        or the clock was set back) is merged with it, each side weighted by its samples.

        `moment` is (format, level, data) for Rewind, written in the same transaction. A minute
        that already has one gets the newer one: a moment can't be averaged. When the moment
        alone can't be written, the minute row still is."""
        marks = ", ".join("?" * (2 + _N + len(MAXES)))
        values, maxes, n = list(values), list(maxes), int(n)
        with self.lock:
            old = self.db.execute("SELECT * FROM minute WHERE ts = ?", (int(ts),)).fetchone()
            if old is not None and old[1] > 0 and n > 0:
                was_n, was, was_max = old[1], old[2:2 + _N], old[2 + _N:]
                values = [b if a is None else a if b is None else (a * was_n + b * n) / (was_n + n)
                          for a, b in zip(was, values)]
                maxes = [b if a is None else a if b is None else max(a, b) for a, b in zip(was_max, maxes)]
                n += was_n
            self.db.execute("INSERT OR REPLACE INTO minute VALUES (%s)" % marks, [int(ts), n] + values + maxes)
            if moment is not None:
                try:
                    self.db.execute("INSERT OR REPLACE INTO moment (ts, format, level, data) VALUES (?, ?, ?, ?)",
                                    (int(ts), int(moment[0]), moment[1], sqlite3.Binary(moment[2])))
                except sqlite3.Error as exc:
                    log_once("moment-write", "a moment for Rewind can't be saved (%s); the vitals still are" % exc)
            self.db.commit()

    def prune(self, now, moments_before=None):
        """Drop what is older than the history is kept: minute rows, and the outages with them.
        With `moments_before`, also Rewind's moments older than that."""
        with self.lock:
            self.db.execute("DELETE FROM minute WHERE ts < ?", (int(now - KEEP_MINUTES_S),))
            self.db.execute("DELETE FROM outages WHERE end_ts < ?", (now - KEEP_MINUTES_S,))
            if moments_before is not None:
                self.db.execute("DELETE FROM moment WHERE ts < ?", (int(moments_before),))
            self.db.commit()

    def minute_rows(self, start, end):
        """Raw minute rows with start <= ts < end, as (ts, values, maxes)."""
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM minute WHERE ts >= ? AND ts < ? ORDER BY ts", (int(start), int(end))).fetchall()
        return [(r[0], r[2:2 + _N], r[2 + _N:]) for r in rows]

    def fill(self, buckets):
        """Add the minute rows to `buckets`, grouped in SQL so a month is still quick."""
        step = buckets.step
        start = buckets.start
        end = start + buckets.n * step
        parts = ["(ts - %d) / %d AS b" % (start, step)]
        parts += ["SUM(%s), COUNT(%s)" % (name, name) for name in SERIES]
        parts += ["MAX(%s)" % name for name, _src in MAXES]
        sql = "SELECT %s FROM minute WHERE ts >= ? AND ts < ? GROUP BY b" % ", ".join(parts)
        with self.lock:
            rows = self.db.execute(sql, (start, end)).fetchall()
        for row in rows:
            i = row[0]
            if not 0 <= i < buckets.n:
                continue
            sums, counts = buckets.sums[i], buckets.counts[i]
            for j in range(_N):
                c = row[2 + 2 * j]
                if c:
                    sums[j] += row[1 + 2 * j]
                    counts[j] += c
            base = 1 + 2 * _N
            for k in range(len(MAXES)):
                v = row[base + k]
                if v is not None and (buckets.maxes[i][k] is None or v > buckets.maxes[i][k]):
                    buckets.maxes[i][k] = v

    # ---- what the outlook and the record read (forecast.py, uptime.py)
    def first_minute(self):
        """The time of the oldest minute row, or None when there is none."""
        with self.lock:
            return self.db.execute("SELECT MIN(ts) FROM minute").fetchone()[0]

    def disk_days(self, now, days):
        """The main disk's fill, one row for each 24 hours counted back from `now`, oldest first:
        (readings, first ts, last ts, mean ts, mean disk_pct). Grouped in SQL: a month of
        minute rows never comes into Python."""
        now = int(now)
        with self.lock:
            return self.db.execute(
                "SELECT COUNT(*), MIN(ts), MAX(ts), AVG(ts), AVG(disk_pct) FROM minute "
                "WHERE ts > ? AND ts <= ? AND disk_pct IS NOT NULL GROUP BY (? - ts) / 86400 ORDER BY 2",
                (now - int(days) * 86400, now, now)).fetchall()

    def note_battery(self, day, health_pct, cycles):
        """One reading of the battery's health for `day`. The day keeps one row: the mean of
        its readings (one reading alone can wobble) and the newest cycle count."""
        with self.lock:
            self.db.execute(
                "INSERT INTO battery_day (day, health_pct, cycles, n) VALUES (?, ?, ?, 1) "
                "ON CONFLICT(day) DO UPDATE SET "
                "health_pct = (health_pct * n + excluded.health_pct) / (n + 1), "
                "cycles = COALESCE(excluded.cycles, cycles), n = n + 1",
                (int(day), float(health_pct), cycles))
            self.db.commit()

    def battery_days(self, start, end):
        """The battery's days with start <= day <= end, oldest first: (day, health_pct, cycles, readings)."""
        with self.lock:
            return self.db.execute(
                "SELECT day, health_pct, cycles, n FROM battery_day WHERE day >= ? AND day <= ? ORDER BY day",
                (int(start), int(end))).fetchall()

    def minute_gaps(self, min_s, until):
        """Where the minute rows up to `until` have a hole: (the row before, the row after) for
        every two neighbours at least `min_s` apart. Found in SQL, so only the holes come back."""
        with self.lock:
            return self.db.execute(
                "SELECT prev, ts FROM (SELECT ts, LAG(ts) OVER (ORDER BY ts) AS prev FROM minute WHERE ts <= ?) "
                "WHERE ts - prev >= ?", (int(until), int(min_s))).fetchall()

    def event_times(self, kind):
        """When the journal's entries of one kind happened, oldest first."""
        with self.lock:
            return [r[0] for r in self.db.execute("SELECT ts FROM events WHERE kind = ? ORDER BY ts", (kind,))]

    def add_outages(self, rows, state=None):
        """Save outages, each (start, end, kind). `state` is a (key, value) for the state table,
        saved in the same step, so "these were found" and "the search is done" go together."""
        with self.lock:
            try:
                self.db.executemany("INSERT OR REPLACE INTO outages (start_ts, end_ts, kind) VALUES (?, ?, ?)",
                                    [(float(a), float(b), kind) for a, b, kind in rows])
                if state is not None:
                    self.db.execute("INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
                                    (state[0], json.dumps(state[1])))
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def outages(self, start, end, newest=None):
        """Outages that touch the time from `start` to `end`, as (start, end, kind), oldest first.
        With `newest`, only that many, the newest first."""
        sql = "SELECT start_ts, end_ts, kind FROM outages WHERE end_ts > ? AND start_ts < ? ORDER BY start_ts"
        args = [start, end]
        if newest is not None:
            sql += " DESC LIMIT ?"
            args.append(int(newest))
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # ---- Rewind's moments (rewind.py). The minute rows answer too, for the vitals.
    def moment(self, ts):
        """The moment row of one minute: (format, level, data), or None."""
        with self.lock:
            return self.db.execute("SELECT format, level, data FROM moment WHERE ts = ?", (int(ts),)).fetchone()

    def oldest_moment(self, start):
        """The time of the oldest moment at or after `start`, or None."""
        with self.lock:
            return self.db.execute("SELECT MIN(ts) FROM moment WHERE ts >= ?", (int(start),)).fetchone()[0]

    def kept_minutes(self, start, end, moments_from):
        """The minutes with start <= ts <= end that have a row: {ts: True when it has a moment
        at or after `moments_from`, False when only the vitals}."""
        with self.lock:
            out = {r[0]: False for r in self.db.execute(
                "SELECT ts FROM minute WHERE ts >= ? AND ts <= ?", (int(start), int(end)))}
            for (ts,) in self.db.execute("SELECT ts FROM moment WHERE ts >= ? AND ts <= ? AND ts >= ?",
                                         (int(start), int(end), int(moments_from))):
                out[ts] = True
        return out

    def kept_beside(self, ts, moments_from):
        """The nearest minutes before and after `ts` (not `ts` itself) that have a minute row or a
        moment at or after `moments_from`: (before, after), each None when there is none."""
        ts = int(ts)
        with self.lock:
            before = [self.db.execute("SELECT MAX(ts) FROM minute WHERE ts < ?", (ts,)).fetchone()[0],
                      self.db.execute("SELECT MAX(ts) FROM moment WHERE ts < ? AND ts >= ?",
                                      (ts, int(moments_from))).fetchone()[0]]
            after = [self.db.execute("SELECT MIN(ts) FROM minute WHERE ts > ?", (ts,)).fetchone()[0],
                     self.db.execute("SELECT MIN(ts) FROM moment WHERE ts > ? AND ts >= ?",
                                     (ts, int(moments_from))).fetchone()[0]]
        before = [b for b in before if b is not None]
        after = [a for a in after if a is not None]
        return (max(before) if before else None), (min(after) if after else None)

    def moment_levels(self, start, step, n, moments_from):
        """The worst level of the moments at or after `moments_from` in each of `n` marks of `step`
        seconds from `start`: {mark index: level number}. Grouped in SQL from the small `level`
        column, so no row is opened."""
        with self.lock:
            rows = self.db.execute(
                "SELECT (ts - ?) / ? AS b, MAX(level) FROM moment WHERE ts >= ? AND ts < ? GROUP BY b",
                (int(start), int(step), int(max(start, moments_from)), int(start + step * n))).fetchall()
        return {b: level for b, level in rows if 0 <= b < n}

    def moment_holes(self, start, end):
        """The first and last moment with start <= ts < end, and every two neighbours among them
        that leave 2 minutes or more empty (a row stands for its whole minute):
        (first, last, [(prev, next)]). Found in SQL, so only the holes come back."""
        with self.lock:
            first, last = self.db.execute("SELECT MIN(ts), MAX(ts) FROM moment WHERE ts >= ? AND ts < ?",
                                          (int(start), int(end))).fetchone()
            holes = self.db.execute(
                "SELECT prev, ts FROM (SELECT ts, LAG(ts) OVER (ORDER BY ts) AS prev FROM moment "
                "WHERE ts >= ? AND ts < ?) WHERE ts - prev >= 180", (int(start), int(end))).fetchall()
        return first, last, holes

    def minute_runs(self, start, end):
        """The stretches the minute rows with start <= ts < end cover, as [(first, last)]: rows that
        leave less than 2 minutes empty between them are one stretch (a row stands for its whole
        minute). Found in SQL, so only the holes come back."""
        with self.lock:
            first, last = self.db.execute("SELECT MIN(ts), MAX(ts) FROM minute WHERE ts >= ? AND ts < ?",
                                          (int(start), int(end))).fetchone()
            if first is None:
                return []
            holes = self.db.execute(
                "SELECT prev, ts FROM (SELECT ts, LAG(ts) OVER (ORDER BY ts) AS prev FROM minute "
                "WHERE ts >= ? AND ts < ?) WHERE ts - prev >= 180 ORDER BY ts", (int(start), int(end))).fetchall()
        runs, at = [], first
        for prev, nxt in holes:
            runs.append((at, prev))
            at = nxt
        runs.append((at, last))
        return runs

    def events_until(self, until, limit=40):
        """The journal's newest entries before `until`, newest first, shaped as recent_events."""
        with self.lock:
            rows = self.db.execute(
                "SELECT ts, level, kind, title, detail, link FROM events WHERE ts < ? "
                "ORDER BY ts DESC, id DESC LIMIT ?", (float(until), int(limit))).fetchall()
        return [{"ts": r[0], "level": r[1], "kind": r[2], "title": r[3], "detail": r[4], "link": r[5]}
                for r in rows]


def open_store(path):
    """The store at `path`, or one in memory when that can't be had. Returns (store, problem).

    Nadi's first job is the live readings, so a data folder that is missing, read-only or
    full, or a history file that is damaged, must not stop it from starting. `problem` is
    None when all is well, else (title, detail) for the log and the event list:
    - a file that is no longer a database is set aside as `nadi.db.broken` (one copy; an
      older one is replaced) and a new one is started;
    - anything else: history is kept in memory only, until the next restart.
    """
    try:
        return Store(path), None
    except sqlite3.DatabaseError as exc:
        why = str(exc)
        damaged = not isinstance(exc, sqlite3.OperationalError)   # "file is not a database", "malformed"
    except Exception as exc:  # noqa: BLE001
        why, damaged = str(exc), False
    if damaged:
        try:
            for suffix in ("", "-wal", "-shm"):        # the three belong together
                if os.path.exists(path + suffix):
                    os.replace(path + suffix, path + ".broken" + suffix)
            return Store(path), ("History started again",
                                 "The history file was damaged (%s). It was set aside as %s and a new one "
                                 "was started, so the charts begin again from now."
                                 % (why, os.path.basename(path) + ".broken"))
        except Exception as exc:  # noqa: BLE001
            why = "%s; and it could not be replaced: %s" % (why, exc)
    return Store(":memory:"), ("History is not being saved",
                               "The data folder can't be used (%s). The live readings work, but the charts "
                               "and this list start again whenever Nadi restarts." % why)


class History:
    """The hour of 2-second samples in memory, the minute roll-up, and the range queries."""

    def __init__(self, store):
        self.store = store
        self.extra = None        # Rewind's hook: ts -> (format, level, data) written with that minute's row
        self.lock = threading.Lock()
        self.ring = collections.deque(maxlen=RING_SAMPLES)   # (ts, values)
        self._minute = None      # start of the minute being gathered
        self._acc = None

    def add(self, ts, values):
        """One 2-second sample: `values` is a tuple in SERIES order (None for a missing reading)."""
        values = tuple(values)
        minute = int(ts // 60) * 60
        flush = None
        with self.lock:
            self.ring.append((ts, values))
            if self._minute is not None and minute != self._minute:
                flush = self._take()
            if self._acc is None:
                self._minute = minute
                self._acc = ([0.0] * _N, [0] * _N, [None] * len(MAXES), [0])
            sums, counts, maxes, total = self._acc
            total[0] += 1
            for j in range(_N):
                v = values[j]
                if v is not None:
                    sums[j] += v
                    counts[j] += 1
            for k, (_name, src) in enumerate(MAXES):
                v = values[src]
                if v is not None and (maxes[k] is None or v > maxes[k]):
                    maxes[k] = v
        if flush:
            self.store.write_minute(*flush, moment=self._extra(flush[0]))
        return flush is not None

    def _extra(self, ts):
        """Rewind's moment for the minute `ts`. A failure costs the moment, never the minute row."""
        if self.extra is None:
            return None
        try:
            return self.extra(ts)
        except Exception as exc:  # noqa: BLE001
            log_once("moment-build", "a moment for Rewind can't be made (%s: %s)" % (type(exc).__name__, exc))
            return None

    def _take(self):
        """The gathered minute as a row (ts, n, averages, maxima); clears the gatherer."""
        if self._acc is None:
            return None
        sums, counts, maxes, total = self._acc
        row = (self._minute, total[0],
               [sums[j] / counts[j] if counts[j] else None for j in range(_N)], list(maxes))
        self._acc = None
        self._minute = None
        return row

    def _pending(self):
        if self._acc is None:
            return None
        sums, counts, maxes, _total = self._acc
        return (self._minute, [sums[j] / counts[j] if counts[j] else None for j in range(_N)], list(maxes))

    def flush(self):
        """Write the minute in progress (at shutdown), so a restart loses nothing."""
        with self.lock:
            row = self._take()
        if row:
            self.store.write_minute(*row, moment=self._extra(row[0]))

    @staticmethod
    def _saved(read):
        """A read of the saved history. If the file can't be read, the chart shows what memory has."""
        try:
            return read() or ()
        except sqlite3.Error as exc:
            log_once("history-read", "the saved history can't be read (%s); showing what is in memory" % exc)
            return ()

    def query(self, range_name, now):
        if range_name in ("live", "1h"):
            with self.lock:
                samples = list(self.ring)
            # End on the newest sample when it is fresh, so the last bucket is not an
            # empty one that just has not had its sample yet.
            step = RANGES[range_name][0]
            if samples and 0 <= now - samples[-1][0] < step + 4:
                now = samples[-1][0]
            buckets = Buckets(range_name, now)
            for ts, values in samples:
                i = buckets.index(ts)
                if i is not None:
                    buckets.add(i, values)
            if range_name == "1h":
                # After a restart the ring is short: fill the buckets from before it
                # with the minute rows. (Never the time the ring covers: a hole there is real.)
                oldest = samples[0][0] if samples else float("inf")
                end = min(buckets.start + buckets.n * buckets.step, oldest)
                for ts, values, maxes in self._saved(lambda: self.store.minute_rows(buckets.start - 60, end)):
                    for offset in range(0, 60, buckets.step):
                        at = ts + offset
                        i = buckets.index(at)
                        if i is not None and at + buckets.step <= oldest and buckets.empty(i):
                            buckets.add(i, values, maxes)
        else:
            buckets = Buckets(range_name, now)
            self._saved(lambda: self.store.fill(buckets))
            with self.lock:
                pending = self._pending()
            if pending:
                i = buckets.index(pending[0])
                if i is not None:
                    buckets.add(i, pending[1], pending[2])
        return buckets.result()
