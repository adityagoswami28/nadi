"""What Nadi remembers: history and events.

In memory: a ring of the 2-second samples of the last hour (serves `live` and `1h`).
On disk (SQLite, WAL, in the data folder): one row per minute kept 90 days,
the newest 2000 events, and a small key/value table for Nadi's own state.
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
            self.db.execute("CREATE INDEX IF NOT EXISTS events_ts ON events (ts)")
            self.db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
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
    def add_event(self, ts, level, kind, title, detail):
        with self.lock:
            self.db.execute("INSERT INTO events (ts, level, kind, title, detail) VALUES (?, ?, ?, ?, ?)",
                            (float(ts), level, kind, title, detail))
            self.db.execute(
                "DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY ts DESC, id DESC LIMIT ?)",
                (KEEP_EVENTS,))
            self.db.commit()

    def recent_events(self, limit=40):
        with self.lock:
            rows = self.db.execute(
                "SELECT ts, level, kind, title, detail FROM events ORDER BY ts DESC, id DESC LIMIT ?",
                (limit,)).fetchall()
        return [{"ts": r[0], "level": r[1], "kind": r[2], "title": r[3], "detail": r[4]} for r in rows]

    def event_count(self):
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    # ---- minute rows
    def write_minute(self, ts, n, values, maxes):
        """Save one minute's row. A minute that already has one (Nadi was restarted inside it,
        or the clock was set back) is merged with it, each side weighted by its samples."""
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
            self.db.commit()

    def prune(self, now):
        with self.lock:
            self.db.execute("DELETE FROM minute WHERE ts < ?", (int(now - KEEP_MINUTES_S),))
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
            self.store.write_minute(*flush)
        return flush is not None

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
            self.store.write_minute(*row)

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
