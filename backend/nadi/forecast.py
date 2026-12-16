"""The outlook: where the main disk and the battery are heading, from Nadi's own history.

Worked out once an hour by the heavy worker, from rows already in the history file.
No new sampling. Until there is enough history the answer says "learning", it never guesses.

The disk: a straight line through the daily averages of the last 30 days, carried forward
from today's reading until it meets 100 %.
The battery: its health is not in the minute rows, so each run notes today's reading in a
table of one row a day, and the line goes through the last 180 of those.
"""

from .util import log_once

EMPTY = {
    "ts": None,
    "disk": {"state": "learning", "days_to_full": None, "full_ts": None, "per_day": None,
             "pct_per_day": None, "basis_days": 0.0},
    "battery": {"state": "learning", "per_year_pct": None, "months_to_limit": None, "basis_days": 0.0},
}

DAY_S = 86400
DISK_DAYS = 30               # how far back the disk's line looks
DISK_MIN_DAYS = 3            # less history than this is "learning"
BATTERY_DAYS = 180
BATTERY_MIN_DAYS = 14
FAR_DAYS = 3650              # ten years: further away than this is not a date worth giving
# A battery reports its health in coarse steps. A line that moved less than this over the
# whole history is the reading wobbling, not the battery wearing.
BATTERY_NOISE_PCT = 0.5
MONTH_DAYS = 30.44


def empty():
    return {"ts": None, "disk": dict(EMPTY["disk"]), "battery": dict(EMPTY["battery"])}


def compute(store, now, snapshot, thresholds):
    """The `forecast` part of the snapshot. `snapshot` is the latest one (for the disk's
    size and the battery's health today), `thresholds` the checked `[thresholds]`.
    Never raises; with too little history every number is None and state is "learning"."""
    out = empty()
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    worked = False
    # Each half is guarded by itself: a history file that can't be read costs that half of
    # the outlook, never the other half and never the live readings.
    for part, work in (("disk", lambda: _disk(store, now, snapshot)),
                       ("battery", lambda: _battery(store, now, snapshot, thresholds))):
        try:
            out[part] = work()
            worked = True
        except Exception as exc:  # noqa: BLE001
            log_once("forecast-" + part, "the %s outlook can't be worked out (%s: %s); leaving it empty"
                     % (part, type(exc).__name__, exc))
    if worked:
        out["ts"] = round(now, 1)
    return out


def _num(value):
    """`value` as a float when it is a real number, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return float(value)


def _slope(points):
    """The slope of the least-squares line through (x, y, weight) points, in y per x.
    None when the points give no line (fewer than two different x)."""
    total = sum(w for _x, _y, w in points)
    if total <= 0:
        return None
    mx = sum(x * w for x, _y, w in points) / total
    my = sum(y * w for _x, y, w in points) / total
    spread = sum(w * (x - mx) ** 2 for x, _y, w in points)
    if spread <= 0:
        return None
    return sum(w * (x - mx) * (y - my) for x, y, w in points) / spread


def _main_disk(snapshot):
    """Today's fill (percent) and countable size (bytes) of the main disk, each None when unknown."""
    for disk in snapshot.get("disks") or ():
        if isinstance(disk, dict) and disk.get("mount") == "/":
            used, free = _num(disk.get("used")), _num(disk.get("free"))
            size = used + free if used is not None and free is not None and used + free > 0 else None
            return _num(disk.get("pct")), size
    return None, None


def _disk(store, now, snapshot):
    out = dict(EMPTY["disk"])
    # One row per 24 hours counted back from now: (readings, first ts, last ts, mean ts, mean pct).
    rows = store.disk_days(now, DISK_DAYS)
    if not rows:
        return out
    # The answer rests on no more days than the history spans, and on no more days than
    # have readings: a server that was off for a week has not been watched for that week.
    span = (rows[-1][2] - rows[0][1]) / float(DAY_S)
    out["basis_days"] = round(min(span, len(rows)), 1)
    if out["basis_days"] < DISK_MIN_DAYS:
        return out
    # A day with more readings pulls harder: an hour of readings is not worth a full day.
    slope = _slope([((mean_ts - now) / DAY_S, pct, n) for n, _first, _last, mean_ts, pct in rows])
    if slope is None:
        return out
    pct, size = _main_disk(snapshot)
    if pct is None:
        pct = rows[-1][4]                    # no reading now: the newest day stands in
    out["pct_per_day"] = round(slope, 2)
    out["per_day"] = int(round(slope / 100.0 * size)) if size else None
    room = min(100.0, max(0.0, 100.0 - pct))
    if slope > 0 and room / slope <= FAR_DAYS:
        days = room / slope
        out.update(state="ok", days_to_full=round(days, 1), full_ts=round(now + days * DAY_S, 1))
    elif slope < -100.0 / FAR_DAYS:          # falling fast enough to empty a full disk within ten years
        out["state"] = "shrinking"
    else:
        out["state"] = "steady"
    return out


def _battery(store, now, snapshot, thresholds):
    out = dict(EMPTY["battery"])
    battery = snapshot.get("battery")
    battery = battery if isinstance(battery, dict) else {}
    if not battery.get("present"):
        out["state"] = "none"
        return out
    health = _num(battery.get("health_pct"))
    today = int(now // DAY_S) * DAY_S
    if health is not None:
        try:
            cycles = _num(battery.get("cycles"))
            store.note_battery(today, health, None if cycles is None else int(cycles))
        except Exception as exc:  # noqa: BLE001 - a full disk: the days already saved still tell the trend
            log_once("forecast-battery-save", "today's battery health can't be saved (%s: %s)"
                     % (type(exc).__name__, exc))
    rows = store.battery_days(today - BATTERY_DAYS * DAY_S, today)      # (day, health, cycles, readings)
    if not rows:
        if health is None:
            out["state"] = "none"            # a battery that never tells its health: nothing to foresee
        return out
    span = (rows[-1][0] - rows[0][0]) / float(DAY_S)
    out["basis_days"] = round(min(span, len(rows)), 1)
    if out["basis_days"] < BATTERY_MIN_DAYS:
        return out
    slope = _slope([((day - today) / float(DAY_S), pct, n) for day, pct, _cycles, n in rows])
    if slope is None:
        return out
    out["per_year_pct"] = round(slope * 365.25, 1)
    if slope * span > -BATTERY_NOISE_PCT:    # rising, flat, or less of a fall than the reading's own wobble
        out["state"] = "steady"
        return out
    out["state"] = "ok"
    limit = _num(thresholds.get("battery_health")) if isinstance(thresholds, dict) else None
    if limit is not None:
        if health is None:
            health = rows[-1][1]
        days = max(0.0, health - limit) / -slope
        if days <= FAR_DAYS:
            out["months_to_limit"] = int(round(days / MONTH_DAYS))
    return out
