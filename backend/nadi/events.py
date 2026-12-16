"""The event log: notices when something changes and writes one line about it.

An issue from the rules becomes one event when it appears and one when it
clears, not one per sample. Flapping is damped: an issue must show for
`_appear_s` before it is logged, and be gone for `_clear_s` before it is
logged as over. The tracker's state is saved, so restarting Nadi neither
repeats old events nor counts as an event itself.

An issue the rules could not judge this time (`blind`: no reading yet, the
minutes after a boot, a timer still running) is left as it was: missing for
that reason is not "solved". An issue that ended because someone stopped the thing
on purpose (`quiet`) is dropped without a line: it is neither trouble nor "back".
"""

from .rules import LEVELS, is_blind
from .util import human_dur


class Tracker:
    def __init__(self, state=None):
        state = state if isinstance(state, dict) else {}
        self.active = dict(state.get("active") or {})     # key -> what was logged
        self.pending = dict(state.get("pending") or {})   # key -> first seen
        self.gone = dict(state.get("gone") or {})         # key -> first missed
        self.dirty = False

    def state(self):
        return {"active": self.active, "pending": self.pending, "gone": self.gone}

    def update(self, issues, now, blind=(), quiet=()):
        """Compare the current issues with what was logged. Returns new events (dicts).

        `blind` is what the rules could not judge this time (see rules.is_blind), `quiet`
        the keys of what is down on purpose."""
        events = []
        current = {}
        for issue in issues:
            current[issue["key"]] = issue

        for key, issue in current.items():
            if key in self.gone:
                del self.gone[key]
                self.dirty = True
            known = self.active.get(key)
            if known is not None:
                clear = issue.get("_clear")
                if LEVELS[issue["level"]] > LEVELS.get(known.get("level"), 0):
                    known["level"] = issue["level"]
                    events.append(_event(now, issue["level"], issue["_kind"], issue["_event"]))
                    self.dirty = True
                if known.get("clear") != (list(clear) if clear else None):
                    known["clear"] = list(clear) if clear else None
                    self.dirty = True
                continue
            first = self.pending.get(key)
            if first is None:
                first = self.pending[key] = now
                self.dirty = True
            if now - first >= issue.get("_appear_s", 0):
                del self.pending[key]
                clear = issue.get("_clear")
                self.active[key] = {
                    "level": issue["level"], "kind": issue["_kind"],
                    "clear": list(clear) if clear else None,
                    "clear_s": issue.get("_clear_s", 0),
                }
                events.append(_event(now, issue["level"], issue["_kind"], issue["_event"]))
                self.dirty = True

        for key in list(self.pending):
            if key not in current:
                del self.pending[key]
                self.dirty = True

        for key in quiet or ():
            if key not in current and self.active.pop(key, None) is not None:
                self.gone.pop(key, None)
                self.dirty = True

        for key in list(self.active):
            if key in current or is_blind(key, blind):
                continue
            known = self.active[key]
            first = self.gone.get(key)
            if first is None:
                first = self.gone[key] = now
                self.dirty = True
            if now - first >= known.get("clear_s", 0):
                del self.active[key]
                del self.gone[key]
                self.dirty = True
                if known.get("clear"):
                    events.append(_event(now, "good", known.get("kind", "nadi"), known["clear"]))
        return events


def _event(ts, level, kind, text):
    return {"ts": round(ts, 1), "level": level, "kind": kind, "title": text[0], "detail": text[1]}


def boot_events(store, boot_id, boot_ts, now):
    """Events for a new boot. Looks at the boot id saved last time; saves the new one.

    First run ever: one "Woke up" event dated at the boot, and one line saying
    Nadi started watching. Same boot as last time (Nadi itself restarted): nothing.
    """
    events = []
    if not boot_id:
        return events
    last = store.get("boot_id")
    if last == boot_id:
        return events
    when = boot_ts if boot_ts else now
    if last is None:
        events.append(_event(when, "info", "boot", ("Woke up", "The server started.")))
        events.append(_event(now, "info", "nadi", ("Nadi is watching", "Nadi started keeping an eye on the server.")))
    else:
        detail = "The server started again."
        seen = store.get("last_seen")
        if isinstance(seen, (int, float)) and 0 < when - seen < 30 * 86400:
            detail = "The server started again. It was off for %s." % human_dur(when - seen)
        events.append(_event(when, "info", "boot", ("Woke up after a restart", detail)))
    store.set("boot_id", boot_id)
    return events
