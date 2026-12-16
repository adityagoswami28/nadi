"""Alerts, with no network: the function that sends is injected, or `alerts._open` (the one
place a request leaves from) is replaced. The worker is driven by hand, with a made-up clock."""

import contextlib
import http.client
import http.server
import io
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from nadi import alerts, config, events, rules, util
from nadi import app as app_module
from nadi.store import Store
from nadi.util import Root

from helpers import HERE, copy_root, make_watch, write
from test_rules import NOW, healthy

TOKEN = "123:made-up-token-for-the-tests-0000"       # shaped like a bot token, and worth nothing
RED, ORANGE, YELLOW, GREEN = "\U0001F534", "\U0001F7E0", "\U0001F7E1", "\U0001F7E2"

NTFY = {"kind": "ntfy", "url": "https://ntfy.example/a-long-name-nobody-guesses"}


def ev(level, kind="service", title="Photo library stopped", detail="It crashed or could not start."):
    return {"ts": NOW, "level": level, "kind": kind, "title": title, "detail": detail}


def showing(*issues):
    """A verdict with these (key, level) issues."""
    return {"level": "warn", "issues": [{"key": key, "level": level, "title": key} for key, level in issues]}


def settings(*targets, **table):
    table["to"] = list(targets) or [dict(NTFY)]
    return alerts.check_settings(table)


class Sender:
    """Stands in for `alerts.deliver`: remembers what was sent, and fails when told to."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)       # one per call: None (it worked) or an exception
        self.sent = []                       # (kind of target, note)
        self.calls = 0

    def __call__(self, target, note, link=None):
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome is not None:
            raise outcome
        self.sent.append((target["kind"], note))


class Logged:
    """Collects what would go to the log."""

    def __init__(self, test):
        self.lines = []
        patch = mock.patch.object(util, "log", self.lines.append)
        patch.start()
        test.addCleanup(patch.stop)


def by_hand(alerter, takes, clock=None):
    """Drive the worker without a thread: `takes` is what the queue hands out, in order.
    A number means "nothing came, and this many seconds passed". Returns the timeouts asked for."""
    now = [0.0]
    asked = []
    takes = list(takes)

    def take(timeout):
        asked.append(timeout)
        item = takes.pop(0)
        if isinstance(item, (int, float)):
            now[0] += item
            return None
        if isinstance(item, tuple):          # (seconds that passed, what came)
            now[0] += item[0]
            return item[1]
        return item

    alerter._take = take
    alerter._clock = lambda: now[0]
    pauses = []
    alerter._pause = lambda seconds: pauses.append(seconds) or False
    return asked, pauses


class ChoosingTests(unittest.TestCase):
    """Which of the journal's entries are worth a message."""

    def chosen(self, alerter, entries, verdict=None):
        return [e["title"] for e in alerter._choose(entries, verdict)]

    def test_only_from_min_level_up(self):
        entries = [ev("watch", title="w"), ev("warn", title="a"), ev("crit", title="c"), ev("info", "agent", "i")]
        for level, expected in (("watch", ["w", "a", "c"]), ("warn", ["a", "c"]), ("crit", ["c"])):
            self.assertEqual(self.chosen(alerts.Alerter(settings(min_level=level)), entries), expected, level)
        self.assertEqual(self.chosen(alerts.Alerter(settings()), entries), ["a", "c"])       # warn when not said

    def test_a_restart_is_told_and_a_first_start_is_not(self):
        class Store(dict):
            set = dict.__setitem__

        first = events.boot_events(Store(), "boot-1", NOW - 60, NOW)
        again = events.boot_events(Store(boot_id="boot-1", last_seen=NOW - 400), "boot-2", NOW - 60, NOW)
        self.assertEqual([e["title"] for e in again], [alerts.RESTART_TITLE])    # the title the journal really writes
        on = alerts.Alerter(settings())
        self.assertEqual(self.chosen(on, first), [])
        self.assertEqual(self.chosen(on, again), ["Woke up after a restart"])
        self.assertEqual(self.chosen(alerts.Alerter(settings(restarts=False)), again), [])

    def test_a_recovery_only_for_what_the_phone_was_told(self):
        alerter = alerts.Alerter(settings())
        # A watch-level job fails: below min_level, so no message...
        self.assertEqual(self.chosen(alerter, [ev("watch", "job", "Backup failed")], showing(("job.backup", "watch"))), [])
        # ...and so none when it works again.
        self.assertEqual(self.chosen(alerter, [ev("good", "job", "Backup worked again")], showing()), [])
        # A service stops: told. Its recovery: told too, once.
        self.assertEqual(self.chosen(alerter, [ev("warn")], showing(("service.photos", "warn"))),
                         ["Photo library stopped"])
        back = ev("good", "service", "Photo library is back")
        self.assertEqual(self.chosen(alerter, [back], showing()), ["Photo library is back"])
        self.assertEqual(self.chosen(alerter, [back], showing()), [])

    def test_a_small_recovery_while_a_big_problem_shows_is_not_told(self):
        alerter = alerts.Alerter(settings())
        down = showing(("service.photos", "warn"), ("job.backup", "watch"))
        self.assertEqual(len(self.chosen(alerter, [ev("warn")], down)), 1)
        # The job mends while the service is still down. The phone never heard of the job.
        self.assertEqual(self.chosen(alerter, [ev("good", "job", "Backup worked again")],
                                     showing(("service.photos", "warn"))), [])
        # A recovery of the same kind as the open problem, which is still showing: not its own.
        self.assertEqual(self.chosen(alerter, [ev("good", "service", "Notes sync is back")],
                                     showing(("service.photos", "warn"))), [])

    def test_a_problem_that_got_worse_is_owed_one_recovery_not_two(self):
        alerter = alerts.Alerter(settings())
        self.assertEqual(len(self.chosen(alerter, [ev("warn", "disk", "Main disk is nearly full")],
                                         showing(("disk.main", "warn")))), 1)
        self.assertEqual(len(self.chosen(alerter, [ev("crit", "disk", "Main disk is almost full")],
                                         showing(("disk.main", "crit")))), 1)
        room = ev("good", "disk", "Main disk has room again")
        self.assertEqual(len(self.chosen(alerter, [room], showing())), 1)
        # Later a watch-level disk issue comes and goes. Nothing is left over to match it.
        self.assertEqual(self.chosen(alerter, [ev("watch", "disk", "w")], showing(("disk.forecast", "watch"))), [])
        self.assertEqual(self.chosen(alerter, [room], showing()), [])

    def test_two_problems_of_one_kind_each_get_their_recovery(self):
        alerter = alerts.Alerter(settings())
        self.chosen(alerter, [ev("warn", title="A stopped")], showing(("service.a", "warn")))
        self.chosen(alerter, [ev("warn", title="B stopped")], showing(("service.a", "warn"), ("service.b", "warn")))
        self.assertEqual(alerter._told["service.b"]["kinds"], {"service"})
        self.assertEqual(self.chosen(alerter, [ev("good", title="A is back")], showing(("service.b", "warn"))),
                         ["A is back"])
        self.assertEqual(self.chosen(alerter, [ev("good", title="B is back")], showing()), ["B is back"])
        self.assertEqual(alerter._told, {})

    def test_recoveries_can_be_switched_off(self):
        alerter = alerts.Alerter(settings(recoveries=False))
        self.assertEqual(len(self.chosen(alerter, [ev("warn")], showing(("service.photos", "warn")))), 1)
        self.assertEqual(self.chosen(alerter, [ev("good")], showing()), [])
        self.assertEqual(alerter._told, {})                 # and nothing is kept for them

    def test_without_a_verdict_the_kind_alone_is_remembered(self):
        alerter = alerts.Alerter(settings())
        self.assertEqual(len(self.chosen(alerter, [ev("warn", "net", "Internet is unreachable")], None)), 1)
        self.assertEqual(self.chosen(alerter, [ev("good", "service", "x")], None), [])
        self.assertEqual(self.chosen(alerter, [ev("good", "net", "Internet is back")], None), ["Internet is back"])

    def test_a_problem_that_ended_without_a_word_is_owed_no_recovery(self):
        alerter = alerts.Alerter(settings(), "homelab", send=self.fail)
        self.chosen(alerter, [ev("warn")], showing(("service.a", "warn")))
        self.chosen(alerter, [ev("warn")], showing(("service.a", "warn"), ("service.b", "warn")))
        self.chosen(alerter, [ev("warn")], showing(("service.a", "warn"), ("service.b", "warn"), ("service.c", "warn")))
        alerter.forget({"service.a", "service.c", "service.never-told"})
        self.assertEqual(list(alerter._told), ["service.b"])
        self.assertEqual(len(self.chosen(alerter, [ev("good")], showing())), 1)
        self.assertEqual(self.chosen(alerter, [ev("good")], showing()), [])
        alerts.Alerter(alerts.check_settings(None)).forget({"service.a"})        # with no target: nothing to do

    def test_the_memory_of_what_was_told_stays_small(self):
        alerter = alerts.Alerter(settings())
        for n in range(alerts.TOLD_MAX + 30):
            self.chosen(alerter, [ev("warn")], showing(("service.s%d" % n, "warn")))
        self.assertEqual(len(alerter._told), alerts.TOLD_MAX)

    def test_with_the_real_rules_and_the_real_journal(self):
        """The whole chain: readings -> rules -> journal -> what the phone gets."""
        alerter = alerts.Alerter(settings())
        tracker, state, snap = events.Tracker(), {}, healthy()
        got = []

        def read(now):
            verdict, issues = rules.evaluate(snap, state, now, {"backup": 36})
            fresh = tracker.update(issues, now, state.get("blind"))
            got.extend(e["title"] for e in alerter._choose(fresh, verdict))

        read(NOW)
        snap["jobs"][0]["last_ok"] = False                           # a watch: no message
        read(NOW + 2)
        snap["services"][0].update(state="failed", ok=False)         # a warn: a message
        read(NOW + 4)
        snap["jobs"][0]["last_ok"] = True                            # the watch mends: no message
        read(NOW + 6)
        snap["doors"][0]["ok"] = False                               # a crit: a message
        read(NOW + 8)
        snap["services"][0].update(state="active", ok=True)
        read(NOW + 10)
        snap["doors"][0]["ok"] = True
        read(NOW + 12)
        self.assertEqual(got, ["Media server stopped", "SSH is closed", "Media server is back", "SSH is open again"])
        self.assertEqual(alerter._told, {})


class Memory(dict):
    """Stands in for the history file's `get` and `set`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.writes = 0

    def set(self, key, value):
        self.writes += 1
        self[key] = json.loads(json.dumps(value))           # as the file keeps it: through JSON


class AcrossARestartTests(unittest.TestCase):
    """What the phone was told is written to the history file, so the Nadi that starts next knows it."""

    def chosen(self, alerter, entries, verdict=None):
        alerter.notify(entries, verdict)
        out = []
        while not alerter._queue.empty():
            out.extend(e["title"] for e in alerter._queue.get_nowait())
        return out

    def test_the_end_of_a_problem_reported_before_a_restart_still_gets_its_message(self):
        memory = Memory()
        before = alerts.Alerter(settings(), memory=memory)
        self.assertEqual(self.chosen(before, [ev("warn")], showing(("service.photos", "warn"))), ["Photo library stopped"])
        self.assertEqual(self.chosen(before, [ev("warn", "net", "Internet is unreachable")], None),
                         ["Internet is unreachable"])           # one the verdict did not name
        after = alerts.Alerter(settings(), memory=memory)       # Nadi starts again
        self.assertEqual(after._told, before._told)
        back = ev("good", "service", "Photo library is back")
        self.assertEqual(self.chosen(after, [back], showing()), ["Photo library is back"])
        self.assertEqual(self.chosen(after, [back], showing()), [])                 # once
        self.assertEqual(self.chosen(after, [ev("good", "net", "Internet is back")], None), ["Internet is back"])
        again = alerts.Alerter(settings(), memory=memory)       # and what was settled stays settled
        self.assertEqual(again._told, {})
        self.assertEqual(self.chosen(again, [ev("warn", "net", "n")], None), ["n"])
        self.assertEqual(list(again._told), [("unnamed", 1)])

    def test_a_quiet_reading_writes_nothing(self):
        memory = Memory()
        alerter = alerts.Alerter(settings(), memory=memory)
        for _ in range(5):
            self.chosen(alerter, [], showing())
            self.chosen(alerter, [ev("watch", "job", "below the level")], showing(("job.backup", "watch")))
        self.assertEqual(memory.writes, 0)
        self.chosen(alerter, [ev("warn")], showing(("service.photos", "warn")))
        self.chosen(alerter, [], showing(("service.photos", "warn")))
        self.assertEqual(memory.writes, 1)

    def test_with_no_target_the_file_is_never_touched(self):
        class Never:
            def get(self, key):
                raise AssertionError("read")

            def set(self, key, value):
                raise AssertionError("written")

        alerter = alerts.Alerter(alerts.check_settings(None), memory=Never())
        alerter.notify([ev("warn")], showing(("service.photos", "warn")))

    def test_a_list_that_is_not_a_list_is_left_out(self):
        junk = [None, "text", {"a": 1}, [["service.a", "warn"]], [[5, "warn", ["service"]]],
                [["service.a", "loud", ["service"]]], [["service.a", "warn", "service"]],
                [["service.a", "warn", [1]]], [[["unnamed", "x"], "warn", ["net"]]]]
        for value in junk:
            alerter = alerts.Alerter(settings(), memory=Memory({alerts.TOLD_KEY: value}))
            self.assertEqual(alerter._told, {}, value)
        kept = [["service.a", "warn", ["service"]], "junk", [["unnamed", 7], "crit", ["net"]]]
        alerter = alerts.Alerter(settings(), memory=Memory({alerts.TOLD_KEY: kept}))
        self.assertEqual(alerter._told, {"service.a": {"level": "warn", "kinds": {"service"}},
                                         ("unnamed", 7): {"level": "crit", "kinds": {"net"}}})
        self.assertEqual(alerter._unnamed, 7)                   # the next unnamed one gets a number of its own

    def test_a_file_that_cannot_be_written_is_said_once_and_changes_nothing_else(self):
        class Broken(Memory):
            def set(self, key, value):
                raise OSError("disk full")

        logged = Logged(self)
        alerter = alerts.Alerter(settings(), memory=Broken())
        self.assertEqual(self.chosen(alerter, [ev("warn")], showing(("service.photos", "warn"))), ["Photo library stopped"])
        self.assertEqual(self.chosen(alerter, [ev("warn", title="B stopped")],
                                     showing(("service.photos", "warn"), ("service.b", "warn"))), ["B stopped"])
        self.assertEqual(len(logged.lines), 1)
        self.assertIn("could not be saved", logged.lines[0])

    def test_through_the_real_history_file(self):
        from nadi.store import Store
        store = Store(":memory:")
        self.addCleanup(store.close)
        before = alerts.Alerter(settings(), memory=store)
        self.chosen(before, [ev("warn")], showing(("service.photos", "warn")))
        after = alerts.Alerter(settings(), memory=store)
        self.assertEqual(self.chosen(after, [ev("good", "service", "Photo library is back")], showing()),
                         ["Photo library is back"])


class NotifyTests(unittest.TestCase):
    def test_with_no_target_there_is_nothing_at_all(self):
        before = threading.active_count()
        alerter = alerts.Alerter(alerts.check_settings(None), "homelab", send=self.fail)
        self.assertFalse(alerter.enabled)
        self.assertIsNone(alerter._queue)
        alerter.start()
        alerter.notify([ev("crit")], showing(("door.ssh", "crit")))
        self.assertIsNone(alerter._thread)
        self.assertEqual(threading.active_count(), before)
        alerter.stop()

    def test_it_only_queues_and_never_sends_itself(self):
        alerter = alerts.Alerter(settings(), "homelab", send=self.fail)       # not started: nobody takes from the queue
        alerter.notify([ev("warn"), ev("watch")], showing(("service.photos", "warn")))
        alerter.notify([ev("watch")], showing())                              # nothing worth a message: nothing queued
        self.assertEqual(alerter._queue.qsize(), 1)
        self.assertEqual([e["level"] for e in alerter._queue.get_nowait()], ["warn"])

    def test_it_never_raises(self):
        logged = Logged(self)
        alerter = alerts.Alerter(settings(), "homelab", send=self.fail)
        for bad in (None, [None], ["text"], [{}], [{"level": []}], 5):
            alerter.notify(bad, {"issues": "nonsense"})
            alerter.notify(bad, None)
        self.assertEqual(len(logged.lines), 1)                                # said once, not once per reading
        self.assertIn("could not be looked at", logged.lines[0])

    def test_a_full_queue_drops_the_newest_and_says_so_once(self):
        logged = Logged(self)
        alerter = alerts.Alerter(settings(), "homelab", send=self.fail)
        for _ in range(alerts.QUEUE_MAX + 5):
            alerter.notify([ev("warn")], None)
        self.assertEqual(alerter._queue.qsize(), alerts.QUEUE_MAX)
        self.assertEqual(len(logged.lines), 1)
        self.assertIn("journal", logged.lines[0])


class WorkerTests(unittest.TestCase):
    """The sender, driven by hand."""

    def test_it_sleeps_without_a_timeout_and_gathers_for_20_seconds(self):
        send = Sender()
        alerter = alerts.Alerter(settings(), "homelab", send=send)
        first, second, third = [ev("warn", title="A stopped")], [ev("crit", "door", "SSH is closed")], [ev("warn")]
        asked, _ = by_hand(alerter, [first, (5.0, second), (12.5, third), 2.5])
        alerter._deliver(alerter._gather())
        # The wait for the first change has no timeout: with nothing to send, nothing wakes the thread.
        # After it, each wait is for what is left of the 20 seconds.
        self.assertEqual(asked, [None, 20.0, 15.0, 2.5])
        self.assertEqual(send.calls, 1)                                       # three changes, one message
        note = send.sent[0][1]
        self.assertEqual(note["head"], "3 things changed")
        self.assertEqual(note["lines"][0], RED + " SSH is closed")

    def test_the_window_closes_even_when_changes_keep_coming(self):
        alerter = alerts.Alerter(settings(), "homelab", send=Sender())
        asked, _ = by_hand(alerter, [[ev("warn")], (15.0, [ev("warn")]), (5.0, [ev("warn")]), [ev("crit")]])
        self.assertEqual(len(alerter._gather()), 3)                           # the fourth waits for the next message
        self.assertEqual(asked, [None, 20.0, 5.0])

    def test_a_failed_send_is_tried_three_times_with_growing_pauses(self):
        logged = Logged(self)
        send = Sender(alerts.Failed("it could not be reached (timed out)"), alerts.Failed("it answered 502"), None)
        alerter = alerts.Alerter(settings(), "homelab", send=send)
        _, pauses = by_hand(alerter, [])
        alerter._deliver([ev("warn")])
        self.assertEqual((send.calls, len(send.sent)), (3, 1))
        self.assertEqual(pauses, [10.0, 60.0])
        self.assertEqual(logged.lines, [])

    def test_after_three_failures_it_is_dropped_with_one_line(self):
        logged = Logged(self)
        send = Sender(*[alerts.Failed("it answered 502")] * 7)
        alerter = alerts.Alerter(settings(), "homelab", send=send)
        _, pauses = by_hand(alerter, [])
        alerter._deliver([ev("warn")])
        self.assertEqual((send.calls, pauses), (3, [10.0, 60.0]))
        self.assertEqual(len(logged.lines), 1)
        self.assertIn("target 1 (ntfy)", logged.lines[0])
        self.assertIn("tried 3 times (it answered 502)", logged.lines[0])
        self.assertIn("dropped", logged.lines[0])
        alerter._deliver([ev("warn")])                                        # still down: tried, but not said again
        self.assertEqual((send.calls, len(logged.lines)), (6, 1))
        alerter._deliver([ev("warn")])                                        # one failure, then it works...
        alerter._deliver([ev("warn")])
        self.assertEqual(len(send.sent), 2)
        send.outcomes = [alerts.Failed("it answered 500")] * 3                # ...so the next outage is news again
        alerter._deliver([ev("warn")])
        self.assertEqual(len(logged.lines), 2)

    def test_one_target_failing_does_not_hold_up_the_other(self):
        Logged(self)
        order = []

        def send(target, note, link=None):
            order.append(target["kind"])
            if target["kind"] == "telegram":
                raise alerts.Failed("it could not be reached")

        telegram = {"kind": "telegram", "token_file": "/nowhere/token", "chat": "42"}
        alerter = alerts.Alerter(settings(telegram, NTFY), "homelab", send=send)
        _, pauses = by_hand(alerter, [])
        alerter._deliver([ev("warn")])
        # ntfy got it in the first round, before any pause, and exactly once.
        self.assertEqual(order, ["telegram", "ntfy", "telegram", "telegram"])
        self.assertEqual(pauses, [10.0, 60.0])

    def test_an_error_nobody_planned_for_never_reaches_the_log_as_text(self):
        logged = Logged(self)
        send = Sender(*[RuntimeError("something with %s in it" % TOKEN)] * 3)
        alerter = alerts.Alerter(settings(), "homelab", send=send)
        by_hand(alerter, [])
        alerter._deliver([ev("warn")])
        self.assertEqual(len(logged.lines), 1)
        self.assertIn("RuntimeError", logged.lines[0])
        self.assertNotIn(TOKEN, logged.lines[0])

    def test_a_target_that_is_not_ready_is_skipped_once_and_the_others_get_it(self):
        logged = Logged(self)
        sent = []

        def send(target, note, link=None):
            if target["kind"] == "telegram":
                raise alerts.Unready("its chat file ~/telegram.chat can't be read or is empty")
            sent.append(note)

        telegram = {"kind": "telegram", "token_file": "/nowhere/token", "chat_file": "~/telegram.chat"}
        alerter = alerts.Alerter(settings(telegram, NTFY), "homelab", send=send)
        _, pauses = by_hand(alerter, [])
        alerter._deliver([ev("warn")])
        alerter._deliver([ev("crit")])
        self.assertEqual(len(sent), 2)
        self.assertEqual(pauses, [])                                          # waiting would not make the file appear
        self.assertEqual(logged.lines, ["alerts: target 1 (telegram) is skipped: its chat file ~/telegram.chat "
                                        "can't be read or is empty"])

    def test_a_message_that_cannot_be_put_together_costs_only_itself(self):
        logged = Logged(self)
        send = Sender()
        alerter = alerts.Alerter(settings(), "homelab", send=send)
        by_hand(alerter, [])
        alerter._deliver(["not an event"])
        alerter._deliver([ev("warn")])
        self.assertEqual((len(send.sent), len(logged.lines)), (1, 1))


class ThreadTests(unittest.TestCase):
    """The real thread, with a short gathering time. These prove the plumbing; the timing is tested by hand above."""

    def started(self, send, **more):
        alerter = alerts.Alerter(settings(), "homelab", send=send, **more)
        alerter.start()
        self.addCleanup(alerter.stop)
        return alerter

    def test_a_burst_is_one_message_and_then_it_sleeps_again(self):
        done = threading.Event()
        notes = []

        def send(target, note, link=None):
            notes.append(note)
            done.set()

        alerter = self.started(send, gather_s=0.2)
        self.assertEqual(alerter._thread.name, "nadi-alerts")
        self.assertTrue(alerter._thread.daemon)
        alerter.start()                                                       # a second start changes nothing
        alerter.notify([ev("warn", title="A stopped")], None)
        alerter.notify([ev("warn", title="B stopped")], None)
        self.assertTrue(done.wait(5))
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["lines"], [ORANGE + " A stopped", ORANGE + " B stopped"])

    def test_with_nothing_to_send_it_waits_once_and_never_wakes(self):
        alerter = alerts.Alerter(settings(), "homelab", send=self.fail)
        waits = []
        real = alerter._queue.get

        def get(block=True, timeout=None):
            waits.append(timeout)
            return real(block, timeout)

        alerter._queue.get = get
        alerter.start()
        self.addCleanup(alerter.stop)
        deadline = time.monotonic() + 5
        while not waits and time.monotonic() < deadline:                      # until the thread has gone to sleep
            time.sleep(0.01)
        time.sleep(0.3)
        self.assertEqual(waits, [None])                                       # one wait, with no end: no polling

    def test_stop_is_quick_even_when_a_send_hangs(self):
        hanging, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def send(target, note, link=None):
            hanging.set()
            release.wait(30)

        alerter = self.started(send, gather_s=0.01)
        alerter.notify([ev("warn")], None)
        self.assertTrue(hanging.wait(5))
        began = time.monotonic()
        alerter.stop()
        self.assertLess(time.monotonic() - began, 1.0)                        # "within a second", send or no send

    def test_stop_ends_the_sleep_and_the_thread(self):
        alerter = self.started(self.fail)
        began = time.monotonic()
        alerter.stop()
        self.assertLess(time.monotonic() - began, 1.0)
        self.assertFalse(alerter._thread.is_alive())

    def test_what_is_waiting_when_nadi_stops_gets_one_try(self):
        Logged(self)
        send = Sender(alerts.Failed("it could not be reached"))
        alerter = self.started(send, gather_s=60)
        alerter.notify([ev("warn")], None)
        time.sleep(0.05)                                                      # the worker is gathering now
        alerter.notify([ev("crit", "door", "SSH is closed")], None)
        began = time.monotonic()
        alerter.stop()
        self.assertLess(time.monotonic() - began, 1.0)
        self.assertFalse(alerter._thread.is_alive())
        self.assertEqual(send.calls, 1)                                       # no second try, no pause

    def test_stop_ends_a_pause_between_two_tries(self):
        Logged(self)
        tried = threading.Event()

        def send(target, note, link=None):
            tried.set()
            raise alerts.Failed("it could not be reached")

        alerter = self.started(send, gather_s=0.01, pauses=(60.0, 60.0))
        alerter.notify([ev("warn")], None)
        self.assertTrue(tried.wait(5))
        began = time.monotonic()
        alerter.stop()
        self.assertLess(time.monotonic() - began, 1.0)
        self.assertFalse(alerter._thread.is_alive())


class MessageTests(unittest.TestCase):
    def test_one_change(self):
        note = alerts.compose([ev("warn")], "homelab")
        self.assertEqual(alerts.telegram_text(note),
                         ORANGE + " homelab: Photo library stopped\nIt crashed or could not start.")
        self.assertEqual(alerts.ntfy_body(note, "topic"), {
            "topic": "topic", "title": "homelab", "message": "Photo library stopped\nIt crashed or could not start.",
            "priority": 4, "tags": ["orange_circle"]})

    def test_several_changes_worst_first_with_a_count(self):
        note = alerts.compose([
            ev("good", "net", "Internet is back"), ev("warn", title="Photo library stopped"),
            ev("info", "boot", "Woke up after a restart"), ev("crit", "door", "SSH is closed"),
            ev("watch", "job", "Backup failed"), ev("warn", title="Notes sync stopped")], "Homelab")
        self.assertEqual(alerts.telegram_text(note).split("\n"), [
            "Homelab: 6 things changed",
            RED + " SSH is closed",
            ORANGE + " Photo library stopped",
            ORANGE + " Notes sync stopped",
            YELLOW + " Backup failed",
            GREEN + " Internet is back",
            "Woke up after a restart"])
        body = alerts.ntfy_body(note, "topic", "https://homelab.example.ts.net:10443")
        self.assertEqual((body["title"], body["priority"], body["tags"]), ("Homelab", 5, ["red_circle"]))
        self.assertEqual(body["message"].split("\n")[:2], ["6 things changed", RED + " SSH is closed"])
        self.assertEqual(body["click"], "https://homelab.example.ts.net:10443")

    def test_ntfy_priority_and_tag_follow_the_level(self):
        for level, priority, tags in (("crit", 5, ["red_circle"]), ("warn", 4, ["orange_circle"]),
                                      ("watch", 3, ["yellow_circle"]), ("good", 3, ["green_circle"]), ("info", 3, [])):
            body = alerts.ntfy_body(alerts.compose([ev(level)], "homelab"), "topic")
            self.assertEqual((body["priority"], body["tags"]), (priority, tags), level)
            self.assertNotIn("click", body)

    def test_plain_words_one_circle_and_no_other_sign(self):
        entries = [ev(level) for level in ("crit", "warn", "watch", "good", "info")]
        texts = [alerts.telegram_text(alerts.compose([e], None)) for e in entries]
        texts.append(alerts.telegram_text(alerts.compose(entries, None)))
        for text in texts:
            self.assertNotIn("\u2014", text)
            for char in text:                       # nothing outside plain text but the four circles
                self.assertTrue(ord(char) < 0x2000 or char in (RED, ORANGE, YELLOW, GREEN), repr(char))
        self.assertTrue(texts[0].startswith(RED + " The server: "))            # a server with no name still reads well
        self.assertTrue(texts[4].startswith("The server: "))                   # a restart carries no circle

    def test_text_from_outside_is_made_one_plain_line(self):
        note = alerts.compose([ev("warn", title="  Photo\nlibrary \t stopped ", detail="x" * 5000)], " home\nlab ")
        self.assertEqual((note["name"], note["head"]), ("home lab", "Photo library stopped"))
        self.assertEqual(len(note["lines"][0]), 600)
        self.assertTrue(note["lines"][0].endswith("..."))
        empty = alerts.compose([{"level": "warn"}], None)
        self.assertEqual((empty["head"], empty["lines"]), ("Something changed", []))

    def test_a_message_over_telegrams_limit_names_what_fits_and_counts_the_rest(self):
        many = [ev("warn", title="Service number %d %s" % (n, "x" * 150)) for n in range(40)]
        text = alerts.telegram_text(alerts.compose(many, "homelab"))
        lines = text.split("\n")
        self.assertLessEqual(len(text.encode("utf-16-le")) // 2, 4096)
        self.assertEqual(lines[0], "homelab: 40 things changed")
        self.assertEqual(len(lines), 2 + alerts.MAX_LINES)
        self.assertEqual(lines[-1], "and 28 more on the page")
        # Telegram counts a circle as two, so 12 lines of 190 circles do not fit: fewer are named.
        wide = alerts.telegram_text(alerts.compose([ev("warn", title=RED * 190) for _ in range(30)], "homelab"))
        self.assertLessEqual(len(wide.encode("utf-16-le")) // 2, 4096)
        self.assertGreater(len(wide), 4096 // 2 - 400)                        # and the room there is gets used
        self.assertRegex(wide.split("\n")[-1], r"^and 2\d more on the page$")

    def test_a_text_is_cut_by_the_carriers_own_count_and_never_through_a_character(self):
        cut = alerts._clip(RED * 5000, 4096, alerts._utf16)
        self.assertEqual(cut, RED * 2046 + "...")                             # 2 units a circle, 3 for the dots
        cut = alerts._clip("\u0938" * 5000, 4096, alerts._utf8)
        self.assertEqual(cut, "\u0938" * 1364 + "...")                        # 3 bytes a letter
        self.assertEqual(alerts._clip("short", 4096, alerts._utf8), "short")
        self.assertEqual(alerts._clip("word " * 3, 12, len), "word word...")

    def test_a_message_over_ntfys_limit_is_counted_in_bytes(self):
        many = [ev("warn", title="सेवा " * 40) for _ in range(12)]        # 3 bytes a letter
        body = alerts.ntfy_body(alerts.compose(many, "homelab"), "topic")
        self.assertLessEqual(len(body["message"].encode("utf-8")), 4096)
        self.assertRegex(body["message"].split("\n")[-1], r"^and \d+ more on the page$")
        self.assertGreater(len(body["message"].split("\n")), 3)

    def test_the_link_as_a_last_line_always_fits(self):
        many = [ev("warn", title="x" * 190) for _ in range(40)]
        link = "https://homelab.example.ts.net:10443"
        text = alerts.telegram_text(alerts.compose(many, "homelab"), link)
        self.assertLessEqual(len(text), 4096)
        self.assertEqual(text.split("\n")[-1], link)


class Answer(io.BytesIO):
    """What `alerts._open` gives back: something to read, usable in a `with`."""


class Wire:
    """Stands in for `alerts._open`: remembers every request, answers from a list."""

    def __init__(self, test, *answers):
        self.answers = list(answers)
        self.requests = []
        patch = mock.patch.object(alerts, "_open", self)
        patch.start()
        test.addCleanup(patch.stop)

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        answer = self.answers.pop(0) if self.answers else b'{"ok": true}'
        if isinstance(answer, Exception):
            raise answer
        return Answer(answer)

    def body(self, n=0):
        return json.loads(self.requests[n][0].data.decode("utf-8"))


def refused(code, text, url="https://api.telegram.org/bot%s/sendMessage" % TOKEN):
    return urllib.error.HTTPError(url, code, "Refused", {}, io.BytesIO(text))


class FilesCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def file(self, name, text=None):
        path = os.path.join(self.tmp, name)
        if text is not None:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        return path

    def telegram(self, chat="42", chat_file=None, token_file=None):
        """A Telegram target, checked the way the settings file is."""
        target = {"kind": "telegram", "token_file": token_file or self.file("telegram.token", TOKEN + "\n")}
        if chat_file:
            target["chat_file"] = chat_file
        else:
            target["chat"] = chat
        return alerts.check_settings({"to": [target]})["to"][0]


class TelegramTests(FilesCase):
    def test_the_request(self):
        wire = Wire(self)
        note = alerts.compose([ev("crit", "door", "SSH is closed", "Nothing is listening on port 22.")], "homelab")
        alerts.deliver(self.telegram(), note, "https://homelab.example.ts.net:10443")
        (request, timeout), = wire.requests
        self.assertEqual(request.full_url, "https://api.telegram.org/bot%s/sendMessage" % TOKEN)
        self.assertEqual((request.get_method(), timeout), ("POST", 10.0))
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertRegex(request.get_header("User-agent"), r"^nadi/\d")
        self.assertEqual(wire.body(), {
            "chat_id": 42, "text": RED + " homelab: SSH is closed\nNothing is listening on port 22.",
            "disable_web_page_preview": True,
            "reply_markup": {"inline_keyboard": [[{"text": "Open Nadi", "url": "https://homelab.example.ts.net:10443"}]]}})

    def test_without_a_link_there_is_no_button(self):
        wire = Wire(self)
        alerts.deliver(self.telegram(chat="@mychannel"), alerts.compose([ev("warn")], "homelab"))
        self.assertEqual(sorted(wire.body()), ["chat_id", "disable_web_page_preview", "text"])       # and no parse_mode
        self.assertEqual(wire.body()["chat_id"], "@mychannel")

    def test_the_token_and_the_chat_are_read_when_the_message_leaves(self):
        wire = Wire(self)
        target = self.telegram(chat_file=self.file("telegram.chat"))
        note = alerts.compose([ev("warn")], "homelab")
        with self.assertRaises(alerts.Unready) as caught:                     # no chat file yet
            alerts.deliver(target, note)
        self.assertIn("its chat file", str(caught.exception))
        self.assertIn("telegram.chat", str(caught.exception))
        self.assertEqual(wire.requests, [])                                   # and nothing left the server
        self.file("telegram.chat", " -100123456 \n")                          # made later, as the setup command does
        alerts.deliver(target, note)
        self.assertEqual(wire.body()["chat_id"], -100123456)

    def test_a_chat_file_that_appears_later_is_picked_up_by_the_alerter(self):
        logged = Logged(self)
        wire = Wire(self)
        target = {"kind": "telegram", "token_file": self.file("telegram.token", TOKEN),
                  "chat_file": self.file("telegram.chat")}
        alerter = alerts.Alerter(settings(target, NTFY), "homelab")           # the real `deliver`
        _, pauses = by_hand(alerter, [])
        alerter._deliver([ev("warn")])
        alerter._deliver([ev("warn")])
        self.assertEqual([r.full_url for r, _ in wire.requests], ["https://ntfy.example/"] * 2)
        self.assertEqual(len(logged.lines), 1)                                # skipped twice, said once
        self.assertIn("target 1 (telegram) is skipped: its chat file", logged.lines[0])
        self.file("telegram.chat", "42\n")
        alerter._deliver([ev("warn")])
        self.assertEqual(len(wire.requests), 4)
        self.assertIn("api.telegram.org", wire.requests[2][0].full_url)
        self.assertEqual(pauses, [])

    def test_a_file_that_does_not_hold_what_it_should(self):
        wire = Wire(self)
        note = alerts.compose([ev("warn")], "homelab")
        with open(self.file("binary"), "wb") as fh:
            fh.write(b"\xff\xfe\x00")
        cases = [
            (self.telegram(token_file=self.file("empty", " \n")), "can't be read or is empty"),
            (self.telegram(token_file=self.file("missing")), "can't be read or is empty"),
            (self.telegram(token_file=self.file("binary")), "can't be read or is empty"),
            (self.telegram(token_file=self.tmp), "can't be read or is empty"),                # a folder
            (self.telegram(token_file=self.file("words", "not a token\n")), "does not hold a bot token"),
            (self.telegram(chat_file=self.file("chat", "my chat")), "does not hold a chat id"),
        ]
        for target, expected in cases:
            with self.assertRaises(alerts.Unready) as caught:
                alerts.deliver(target, note)
            self.assertIn(expected, str(caught.exception))
            self.assertNotIn("not a token", str(caught.exception))            # what the file holds is never repeated
        self.assertEqual(wire.requests, [])

    def test_a_refusal_gives_a_reason_without_the_token(self):
        note = alerts.compose([ev("warn")], "homelab")
        Wire(self, refused(401, b'{"ok":false,"error_code":401,"description":"Unauthorized"}'))
        with self.assertRaises(alerts.Failed) as caught:
            alerts.deliver(self.telegram(), note)
        self.assertEqual(str(caught.exception), "it answered 401: Unauthorized")
        # Whatever the other side says, the token is taken out of it.
        Wire(self, refused(404, ('{"description":"no bot %s here"}' % TOKEN).encode()))
        with self.assertRaises(alerts.Failed) as caught:
            alerts.deliver(self.telegram(), note)
        self.assertEqual(str(caught.exception), "it answered 404: no bot [secret] here")
        Wire(self, refused(502, b"<html>bad gateway</html>"))
        with self.assertRaises(alerts.Failed) as caught:
            alerts.deliver(self.telegram(), note)
        self.assertEqual(str(caught.exception), "it answered 502")

    def test_no_kind_of_failure_puts_the_address_in_the_reason(self):
        note = alerts.compose([ev("warn")], "homelab")
        address = "/bot%s/sendMessage" % TOKEN
        failures = [
            (urllib.error.URLError(OSError("Name or service not known")), "it could not be reached (Name or service"),
            (urllib.error.URLError("unknown url type: %s" % address), "[secret]"),
            (TimeoutError("timed out"), "it did not answer within 10 seconds"),
            (http.client.InvalidURL("URL can't contain control characters. %r" % address), "(InvalidURL)"),
            (http.client.RemoteDisconnected("Remote end closed connection"), "(RemoteDisconnected)"),
            (ConnectionResetError(54, "Connection reset by peer"), "(ConnectionResetError)"),
            (ssl.SSLCertVerificationError(1, "certificate verify failed"), "(SSLCertVerificationError)"),
        ]
        for failure, expected in failures:
            Wire(self, failure)
            with self.assertRaises(alerts.Failed) as caught:
                alerts.deliver(self.telegram(), note)
            self.assertIn(expected, str(caught.exception))
            self.assertNotIn(TOKEN, str(caught.exception))

    def test_an_answer_that_is_not_a_yes_is_a_failure(self):
        note = alerts.compose([ev("warn")], "homelab")
        for answer in (b'{"ok": false}', b"not json", b"[]", b""):
            Wire(self, answer)
            with self.assertRaises(alerts.Failed):
                alerts.deliver(self.telegram(), note)

    def test_a_refused_button_does_not_cost_the_message(self):
        wire = Wire(self, refused(400, b'{"ok":false,"description":"Bad Request: inline keyboard button URL '
                                       b"'http://homelab:10800' is invalid: Wrong HTTP URL\"}"))
        alerts.deliver(self.telegram(), alerts.compose([ev("warn")], "homelab"), "http://homelab:10800")
        self.assertEqual(len(wire.requests), 2)
        self.assertIn("reply_markup", wire.body(0))
        self.assertNotIn("reply_markup", wire.body(1))
        self.assertEqual(wire.body(1)["text"].split("\n")[-1], "http://homelab:10800")
        # Any other refusal is not tried a second time here.
        wire = Wire(self, refused(400, b'{"ok":false,"description":"Bad Request: chat not found"}'))
        with self.assertRaises(alerts.Failed) as caught:
            alerts.deliver(self.telegram(), alerts.compose([ev("warn")], "homelab"), "http://homelab:10800")
        self.assertEqual(str(caught.exception), "it answered 400: Bad Request: chat not found")
        self.assertEqual(len(wire.requests), 1)


class NtfyTests(FilesCase):
    def test_the_request_goes_as_json_to_the_root(self):
        wire = Wire(self, b'{"id":"abc","event":"message"}')
        note = alerts.compose([ev("warn", title="सेवा stopped")], "Homelab")
        alerts.deliver(dict(NTFY, token_file=None), note, "https://homelab.example.ts.net:10443")
        (request, timeout), = wire.requests
        self.assertEqual((request.full_url, request.get_method(), timeout), ("https://ntfy.example/", "POST", 10.0))
        self.assertIsNone(request.get_header("Authorization"))
        self.assertEqual(wire.body(), {
            "topic": "a-long-name-nobody-guesses", "title": "Homelab",
            "message": "सेवा stopped\nIt crashed or could not start.",
            "priority": 4, "tags": ["orange_circle"], "click": "https://homelab.example.ts.net:10443"})

    def test_a_token_goes_in_the_header(self):
        wire = Wire(self)
        target = alerts.check_settings({"to": [dict(NTFY, token_file=self.file("ntfy.token", "tk_madeupfortests\n"))]})
        alerts.deliver(target["to"][0], alerts.compose([ev("warn")], "homelab"))
        self.assertEqual(wire.requests[0][0].get_header("Authorization"), "Bearer tk_madeupfortests")
        self.assertNotIn("tk_madeupfortests", wire.requests[0][0].data.decode())

    def test_a_token_file_that_cannot_be_used(self):
        wire = Wire(self)
        note = alerts.compose([ev("warn")], "homelab")
        for name, text in (("missing", None), ("two-lines", "tk_a\nInjected: header\n"), ("spaces", "tk a")):
            with self.assertRaises(alerts.Unready):
                alerts.deliver(dict(NTFY, token_file=self.file(name, text)), note)
        self.assertEqual(wire.requests, [])

    def test_a_server_of_ones_own_under_a_folder_and_a_port(self):
        wire = Wire(self)
        target = alerts.check_settings({"to": [{"kind": "ntfy", "url": "https://push.example:8443/ntfy/my_topic"}]})
        alerts.deliver(target["to"][0], alerts.compose([ev("warn")], "homelab"))
        self.assertEqual(wire.requests[0][0].full_url, "https://push.example:8443/ntfy/")
        self.assertEqual(wire.body()["topic"], "my_topic")

    def test_a_refusal_gives_ntfys_own_words_without_the_token(self):
        Wire(self, refused(403, b'{"code":40301,"http":403,"error":"forbidden"}', "https://ntfy.example/"))
        token_file = self.file("ntfy.token", "tk_madeupfortests")
        with self.assertRaises(alerts.Failed) as caught:
            alerts.deliver(dict(NTFY, token_file=token_file), alerts.compose([ev("warn")], "homelab"))
        self.assertEqual(str(caught.exception), "it answered 403: forbidden")


class OpenTests(unittest.TestCase):
    """The real `_open`, against a tiny server on this machine."""

    def test_nothing_is_loaded_or_built_before_a_message_leaves(self):
        code = ("import sys, threading\nimport nadi.alerts as a\n"
                "a.Alerter(a.check_settings(None), 'homelab').start()\n"
                "print('urllib.request' in sys.modules, a._opener, threading.active_count())\n")
        done = subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(HERE), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        self.assertEqual((done.stdout.decode().strip(), done.stderr.decode()), ("False None 1", ""))

    def test_a_redirect_is_not_followed(self):
        asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                asked.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        request = urllib.request.Request("http://127.0.0.1:%d/" % server.server_port, data=b"{}", method="POST",
                                         headers={"Authorization": "Bearer tk_madeupfortests"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            alerts._open(request, 5)
        caught.exception.close()
        self.assertEqual(caught.exception.code, 302)
        self.assertEqual(asked, ["/"])                                        # it never went to /elsewhere

    def test_certificates_are_checked(self):
        with contextlib.suppress(Exception):
            alerts._open(urllib.request.Request("http://127.0.0.1:9/"), 0.2)     # only to have the opener built
        handlers = [h for h in alerts._opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(handlers), 1)
        context = getattr(handlers[0], "_context", None)
        if context is not None:                                              # None: Python's own default, which checks
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)

    def test_only_https_ever_leaves(self):
        with self.assertRaises(alerts.Failed):
            alerts._call("http://ntfy.example/", {"topic": "x"})


UPDATES = {"ok": True, "result": [
    {"update_id": 1, "message": {"message_id": 5, "text": "hello there",
                                 "from": {"id": 4242, "first_name": "Asha", "last_name": "Rao", "username": "asha_r"},
                                 "chat": {"id": 4242, "type": "private", "first_name": "Asha", "last_name": "Rao",
                                          "username": "asha_r"}}},
    {"update_id": 2, "message": {"message_id": 6, "text": "again", "chat": {"id": 4242, "type": "private",
                                                                            "first_name": "Asha"}}},
]}
FAMILY = {"update_id": 3, "my_chat_member": {"chat": {"id": -100777, "type": "group", "title": "Family"}}}


class CommandTests(FilesCase):
    def run_it(self, argv, toml):
        out = io.StringIO()
        code = alerts.main(argv, {"NADI_CONFIG": self.file("nadi.toml", toml)}, out)
        return code, out.getvalue()

    def toml(self, chat='chat_file = "%s"'):
        self.file("telegram.token", TOKEN + "\n")
        chat = chat % self.file("sub/telegram.chat") if "%s" in chat else chat
        return ('[server]\nname = "Homelab"\n[alerts]\nlink = "https://homelab.example.ts.net:10443"\n'
                '[[alerts.to]]\nkind = "telegram"\ntoken_file = "%s"\n%s\n'
                '[[alerts.to]]\nkind = "ntfy"\nurl = "https://ntfy.example/my-topic"\n'
                % (self.file("telegram.token"), chat))

    def test_test_sends_one_message_to_every_target_and_says_how_it_went(self):
        wire = Wire(self, b'{"ok": true}', refused(403, b'{"error":"forbidden"}', "https://ntfy.example/"))
        code, out = self.run_it(["test"], self.toml('chat = 42'))
        self.assertEqual(out, "1. telegram: sent\n2. ntfy: not sent, it answered 403: forbidden\n")
        self.assertEqual(code, 1)
        self.assertEqual(wire.body(0)["text"], "Homelab: A test from Nadi\nAlerts are set up. "
                                               "A message like this one comes when something needs a look.")
        self.assertEqual(wire.body(0)["reply_markup"]["inline_keyboard"][0][0]["url"],
                         "https://homelab.example.ts.net:10443")
        self.assertEqual((wire.body(1)["title"], wire.body(1)["priority"], wire.body(1)["tags"]), ("Homelab", 3, []))
        wire.answers = []
        self.assertEqual(self.run_it(["test"], self.toml('chat = 42')), (0, "1. telegram: sent\n2. ntfy: sent\n"))

    def test_test_names_a_target_that_is_not_ready_without_its_secret(self):
        Wire(self)
        os.makedirs(os.path.join(self.tmp, "sub"))
        code, out = self.run_it(["test"], self.toml())
        self.assertEqual(code, 1)
        self.assertIn("1. telegram: not sent, its chat file", out)
        self.assertIn("2. ntfy: sent", out)
        self.assertNotIn(TOKEN, out)

    def test_chat_shows_who_wrote_and_saves_the_only_chat(self):
        wire = Wire(self, json.dumps(UPDATES).encode())
        code, out = self.run_it(["chat"], self.toml())
        self.assertEqual(code, 0)
        (request, timeout), = wire.requests
        self.assertEqual((request.full_url, request.get_method(), timeout),
                         ("https://api.telegram.org/bot%s/getUpdates" % TOKEN, "GET", 10.0))
        self.assertIn("  1. private chat, Asha\n", out)
        for private in ("4242", "Rao", "asha_r", "hello", TOKEN):             # the kind and the first name, no more
            self.assertNotIn(private, out)
        saved = os.path.join(self.tmp, "sub", "telegram.chat")
        self.assertIn("Saved that chat in %s" % saved, out)
        with open(saved) as fh:
            self.assertEqual(fh.read(), "4242\n")
        self.assertEqual(stat.S_IMODE(os.stat(saved).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(saved)).st_mode), 0o700)

    def test_chat_narrows_a_file_that_was_readable_by_others(self):
        Wire(self, json.dumps(UPDATES).encode())
        toml = self.toml()
        os.makedirs(os.path.join(self.tmp, "sub"))
        saved = self.file("sub/telegram.chat", "old\n")
        os.chmod(saved, 0o644)
        self.assertEqual(self.run_it(["chat"], toml)[0], 0)
        self.assertEqual(stat.S_IMODE(os.stat(saved).st_mode), 0o600)
        with open(saved) as fh:
            self.assertEqual(fh.read(), "4242\n")

    def test_chat_with_several_chats_saves_only_the_one_asked_for(self):
        answer = json.dumps({"ok": True, "result": UPDATES["result"] + [FAMILY]}).encode()
        saved = os.path.join(self.tmp, "sub", "telegram.chat")
        Wire(self, answer)
        code, out = self.run_it(["chat"], self.toml())
        self.assertEqual(code, 1)
        self.assertIn("  1. private chat, Asha\n  2. group chat, Family\n", out)
        self.assertIn("Nothing was saved: more than one chat", out)
        self.assertFalse(os.path.exists(saved))
        Wire(self, answer)
        self.assertEqual(self.run_it(["chat", "2"], self.toml())[0], 0)
        with open(saved) as fh:
            self.assertEqual(fh.read(), "-100777\n")
        Wire(self, answer)
        code, out = self.run_it(["chat", "3"], self.toml())
        self.assertEqual(code, 1)
        self.assertIn("There is no chat 3", out)

    def test_chat_when_there_is_nothing_to_save_or_nowhere_to_save_it(self):
        Wire(self, b'{"ok": true, "result": []}')
        code, out = self.run_it(["chat"], self.toml())
        self.assertEqual(code, 1)
        self.assertIn("Nobody has written to the bot yet", out)
        Wire(self, json.dumps(UPDATES).encode())
        code, out = self.run_it(["chat"], self.toml('chat = "42"'))
        self.assertEqual(code, 0)
        self.assertIn("Nothing was saved: this target has its chat in the settings file", out)
        Wire(self, refused(409, b'{"ok":false,"description":"Conflict: a webhook is active"}'))
        code, out = self.run_it(["chat"], self.toml())
        self.assertEqual(code, 1)
        self.assertIn("Telegram could not be asked: it answered 409: Conflict: a webhook is active", out)
        self.assertNotIn(TOKEN, out)

    def test_chats_from_an_answer_that_is_not_what_it_should_be(self):
        for answer in (None, [], {}, {"result": "x"}, {"result": [5, {"message": 5}, {"message": {"chat": "x"}},
                                                                     {"message": {"chat": {"id": "7"}}}]}):
            self.assertEqual(alerts.chats_from(answer), [])

    def test_without_targets_or_with_a_wrong_file_it_says_so(self):
        wire = Wire(self)
        code, out = self.run_it(["test"], '[server]\nname = "Homelab"\n')
        self.assertEqual(code, 2)
        self.assertIn("Alerts are off: there is no [[alerts.to]] entry", out)
        code, out = self.run_it(["chat"], '[alerts]\n[[alerts.to]]\nkind = "ntfy"\nurl = "https://ntfy.example/t"\n')
        self.assertEqual((code, out), (1, "There is no Telegram target in the settings file.\n"))
        code, out = self.run_it(["test"], '[alerts]\nmin_level = "loud"\n')
        self.assertEqual(code, 2)
        self.assertIn("min_level must be", out)
        out = io.StringIO()
        self.assertEqual(alerts.main(["test"], {}, out), 2)
        self.assertIn("NADI_CONFIG is not set", out.getvalue())
        self.assertEqual(wire.requests, [])

    def test_anything_else_prints_how_to_use_it(self):
        for argv in ([], ["send"], ["test", "now"], ["chat", "two"], ["chat", "1", "2"]):
            out = io.StringIO()
            self.assertEqual(alerts.main(argv, {}, out), 2, argv)
            self.assertIn("python3 -m nadi.alerts test", out.getvalue())

    def test_it_runs_as_a_module(self):
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([sys.executable, "-m", "nadi.alerts"], cwd=os.path.dirname(HERE), env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        self.assertEqual((done.returncode, done.stderr.decode()), (2, ""))
        self.assertIn("python3 -m nadi.alerts chat", done.stdout.decode())
        env["NADI_CONFIG"] = self.file("nadi.toml", '[server]\nname = "Homelab"\n')
        done = subprocess.run([sys.executable, "-m", "nadi.alerts", "test"], cwd=os.path.dirname(HERE), env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        self.assertEqual((done.returncode, done.stderr.decode()), (2, ""))
        self.assertIn("Alerts are off", done.stdout.decode())


class ThroughTheAppTests(unittest.TestCase):
    """The real App with an `[alerts]` table: a reading that turns bad reaches the sender, and one that mends too."""

    def test_pulling_the_plug_and_putting_it_back(self):
        root = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        watch = make_watch()
        watch["alerts"] = settings(link="https://homelab.example.ts.net:10443")
        app = app_module.App(config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root, set()),
                             watch, store, Root(root))
        app.net.ip_lookup = lambda name: "192.168.1.20"
        app.slow_ready.set()
        got, arrived = [], threading.Event()

        def send(target, note, link=None):
            got.append((target["kind"], alerts.telegram_text(note), link))
            arrived.set()

        self.assertTrue(app.alerter.enabled)
        self.assertEqual(app.alerter.server_name, "homelab")
        app.alerter._send = send
        app.alerter._gather_s = 0.05
        app.alerter.start()
        self.addCleanup(app.alerter.stop)

        app.tick(True)
        self.assertFalse(arrived.wait(0.3))                                   # all is well: nothing is sent
        write(root, "/sys/class/power_supply/ADP1/online", "0\n")
        write(root, "/sys/class/power_supply/ucsi-source-psy-USBC000:001/online", "0\n")
        write(root, "/sys/class/power_supply/BAT0/status", "Discharging\n")
        app.tick(True)
        self.assertTrue(arrived.wait(5))
        arrived.clear()
        write(root, "/sys/class/power_supply/ADP1/online", "1\n")
        write(root, "/sys/class/power_supply/BAT0/status", "Full\n")
        app.tick(True)
        self.assertTrue(arrived.wait(5))
        self.assertEqual(got, [
            ("ntfy", ORANGE + " homelab: Running on battery\nThe charger is unplugged or the power is out.",
             "https://homelab.example.ts.net:10443"),
            ("ntfy", GREEN + " homelab: Power is back\nThe server is plugged in again.",
             "https://homelab.example.ts.net:10443")])
        began = time.monotonic()
        app.shutdown()
        self.assertLess(time.monotonic() - began, 1.0)
        self.assertFalse(app.alerter._thread.is_alive())

    def test_an_app_without_the_table_has_no_alerter_thread(self):
        root = copy_root(self)
        store = Store(":memory:")
        self.addCleanup(store.close)
        app = app_module.App(config.Settings(["127.0.0.1"], 0, "/nonexistent", "/nonexistent", root, set()),
                             make_watch(), store, Root(root))
        app.alerter.start()
        self.assertFalse(app.alerter.enabled)
        self.assertNotIn("nadi-alerts", [t.name for t in threading.enumerate()])


if __name__ == "__main__":
    unittest.main()
