"""The uptime record: when the server was off, and when Nadi was not watching.

Built from what Nadi already keeps: its minute rows and what it notes at each start.
Worked out once an hour by the heavy worker, and once at startup. No new sampling.

Two kinds of gap, kept apart because they mean different things:
- "off":   the server itself was off or restarting (the boot id changed across the gap);
- "blind": the server was up but Nadi was not running (a deploy, a crash of Nadi).

Nadi can only write a gap down once it is over, when it starts again (`note_start`). So
the table of outages never holds one that is still going on: while Nadi can work the
record out, it is running. History from before this table existed is searched once for
holes between its minute rows (`_backfill`).
"""

import bisect
import datetime
import time

from .store import KEEP_MINUTES_S
from .util import log_once

EMPTY = {"since_ts": None, "pct_30d": None, "days": [], "outages": []}

MIN_GAP_S = 180              # a shorter gap is a restart, not an outage
DAYS = 30                    # the days the record shows
LIST_MAX = 20                # the outages it lists
BACKFILL_KEY = "uptime_backfill"
# A boot is written to the journal when Nadi is back, dated at the boot or, when the boot
# time was unknown, a moment after the gap. This is how long after still counts.
BOOT_AFTER_S = 120


def empty():
    return {"since_ts": None, "pct_30d": None, "days": [], "outages": []}


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def _pieces(start, end, off, boot_ts):
    """One gap in the watching, as the outages to write down: (start, end, kind).

    Same boot: Nadi alone was away, the whole gap is "blind". A new boot: the server was
    off until it booted, and from then until Nadi came back it was up and unwatched. Each
    part is kept when it is an outage by itself (3 minutes or more). When neither is, or
    the boot time is unknown or outside the gap, the whole gap counts as "off".
    """
    if not off:
        return [(start, end, "blind")]
    if not _num(boot_ts) or not start < boot_ts < end:
        return [(start, end, "off")]
    parts = [p for p in ((start, boot_ts, "off"), (boot_ts, end, "blind")) if p[1] - p[0] >= MIN_GAP_S]
    return parts or [(start, end, "off")]


def note_start(store, now, boot_id, last_seen, last_boot_id, boot_ts=None):
    """Called once when Nadi starts, before the first sample. `last_seen` is when Nadi last
    wrote a reading before this start and `last_boot_id` the boot it ran in (both None on
    the very first start); `boot_ts` is when this boot began, when that is known.
    Records the gap in between as an outage, "off" or "blind". Never raises."""
    try:
        _backfill(store, now)
    except Exception as exc:  # noqa: BLE001 - tried again at the next start; today's gap is still noted
        log_once("uptime-backfill", "the old history can't be searched for outages (%s: %s)"
                 % (type(exc).__name__, exc))
    try:
        if not _num(last_seen) or not _num(now) or last_seen <= 0:
            return                           # the first start ever: nothing came before
        if now - last_seen < MIN_GAP_S:
            return                           # an ordinary restart, or the clock was set back
        if boot_id and last_boot_id:
            off = boot_id != last_boot_id
        else:                                # no boot id to compare: go by when this boot began
            off = _num(boot_ts) and last_seen < boot_ts <= now
        store.add_outages(_pieces(float(last_seen), float(now), off, boot_ts))
    except Exception as exc:  # noqa: BLE001
        log_once("uptime-note", "the gap since the last run can't be saved (%s: %s)" % (type(exc).__name__, exc))


def _backfill(store, now):
    """Once: turn the holes in the minute rows written before this table existed into outages.

    Only rows up to the first start of this version are searched (`until`, remembered with
    the mark), because every later gap is written down by `note_start` as it happens. A
    hole is "off" when the journal has a boot inside it or right after it, else "blind".
    """
    mark = store.get(BACKFILL_KEY)
    mark = mark if isinstance(mark, dict) else {}
    if mark.get("done"):
        return
    until = mark.get("until")
    if not _num(until):
        until = now
        store.set(BACKFILL_KEY, {"until": until, "done": False})
    # A row stands for its whole minute, so rows at 12:00 and 12:04 leave three minutes empty.
    gaps = store.minute_gaps(MIN_GAP_S + 60, until)
    boots = store.event_times("boot") if gaps else []
    rows = []
    for prev, ts in gaps:
        # The newest boot the gap could hold: the server may have started more than once.
        i = bisect.bisect_right(boots, ts + BOOT_AFTER_S) - 1
        boot = boots[i] if i >= 0 and boots[i] >= prev else None
        rows += _pieces(float(prev + 60), float(ts), boot is not None, boot)
    store.add_outages(rows, state=(BACKFILL_KEY, {"until": until, "done": True}))


def _midnights(now, days):
    """The midnights of the server's own clock around the last `days` days, oldest first:
    one more than `days`, ending with the midnight that closes today. Asked of the clock
    day by day, so a day that lost or gained an hour is 23 or 25 hours long."""
    today = datetime.date.fromtimestamp(now)
    return [time.mktime((today - datetime.timedelta(days=back)).timetuple()) for back in range(days - 1, -2, -1)]


def compute(store, now):
    """The `uptime` part of the snapshot. Never raises."""
    try:
        return _compute(store, now)
    except Exception as exc:  # noqa: BLE001
        log_once("uptime", "the uptime record can't be worked out (%s: %s); leaving it empty"
                 % (type(exc).__name__, exc))
        return empty()


def _compute(store, now):
    first = store.first_minute()
    if first is None:
        return empty()                       # a brand-new history: nothing recorded yet
    since = float(first)
    edges = _midnights(now, DAYS)
    begin = max(edges[0], since)             # where the counted time starts

    # Outages are counted inside the recorded time only, and never twice: after the clock
    # was set back, two of them can cover the same stretch.
    spans, reached = [], begin
    for start, end, kind in store.outages(begin, now):
        start, end = max(start, reached), min(end, now)
        if end > start:
            spans.append((start, end, kind))
            reached = end

    days, recorded, down = [], 0.0, 0.0
    for day, nxt in zip(edges, edges[1:]):
        lo, hi = max(day, since), min(nxt, now)
        if hi <= lo:
            continue                         # a day before the record began
        off_s = blind_s = 0.0
        for start, end, kind in spans:       # an outage across midnight gives each day its share
            share = min(end, hi) - max(start, lo)
            if share > 0:
                if kind == "off":
                    off_s += share
                else:
                    blind_s += share
        days.append({"day": int(day), "down_s": int(round(off_s)), "blind_s": int(round(blind_s))})
        recorded += hi - lo
        down += off_s

    pct = None
    if recorded > 0:
        pct = round(min(100.0, max(0.0, 100.0 * (1.0 - down / recorded))), 2)
    listed = [{"start": round(start, 1), "end": round(min(end, now), 1), "kind": kind}
              for start, end, kind in store.outages(now - KEEP_MINUTES_S, now, newest=LIST_MAX)]
    return {"since_ts": since, "pct_30d": pct, "days": days, "outages": listed}
