"""Review of the demos (1.1): each test here proves one finding of the review, and passes now that it is mended.

The first three classes were written by the reviewer, not the author. The last two came with
the fixes. The made-up machine and the stand-in for systemctl are the ones of test_demos.py.
Nothing here sends a signal to a real process.
"""

import threading

import test_demos as fixtures
from nadi import demos

HOME = fixtures.HOME
PROJECTS = fixtures.PROJECTS
WHO = fixtures.WHO
service = fixtures.service
uid_of = fixtures.uid_of


class NeverTests(fixtures.Case):
    """docs/settings.md, `never`: "Nothing that runs inside such a unit is listed in any other
    form either." A unit that hands out groups of its own (Delegate=yes: a rootless Docker or
    Podman service, anything that sorts its children into groups) keeps its processes one
    level down, where `unit_of` gives None and the check against `never` is skipped."""

    def test_a_group_below_a_unit_named_in_never_is_not_offered(self):
        self.m.nadi()
        self.m.proc(300, PROJECTS + "/wiki", [8300], group=service("wiki.service") + "/workers")
        self.assertEqual(self.items(never=["wiki.service"]), [])

    def test_a_group_below_nadis_own_unit_is_not_offered(self):
        self.m.nadi()
        self.m.proc(310, PROJECTS + "/helper", [8310], group=service("nadi.service") + "/helper")
        self.assertEqual(self.items(), [])


class WhoseUnitTests(fixtures.ListCase):
    """A unit's name is read from the end of the control group path, and the path only has to
    hold `user@<uid>.service` somewhere. `systemctl --user` then stops the unit of that name
    in Nadi's own service manager, which may be another unit altogether."""

    def test_a_unit_of_another_service_manager_is_never_handed_to_systemctl(self):
        m = self.m
        m.nadi()
        # A machine inside the machine (systemd-nspawn, LXC) that shares the network and the
        # account, with a service manager of its own for the same user id.
        inner = "/machine.slice/machine-dev.scope" + fixtures.USER + "/app.slice/wiki.service"
        m.proc(300, PROJECTS + "/wiki", [8300], group=inner)
        made = self.make()
        made.refresh()
        self.assertEqual([i["kind"] for i in made.view()["items"]], ["process"])
        made.act(uid_of("wiki.service"), "stop", WHO)
        self.assertEqual(self.systemd.ran("stop"), [])


class RememberedUnitTests(fixtures.ListCase):
    """What Nadi remembers as stopped is a name. Three ways the name and the server part ways."""

    def wiki(self):
        self.m.nadi()
        self.m.proc(300, PROJECTS + "/wiki", [8300], group=service("wiki.service"))
        made = self.make()
        made.refresh()
        return made

    def test_a_unit_that_now_runs_outside_the_roots_is_not_stopped_through_its_old_row(self):
        made = self.wiki()
        self.assertEqual(made.act(uid_of("wiki.service"), "stop", WHO)[0], 200)
        # The owner takes it out of the roots, so that Nadi cannot stop it, and starts it by hand.
        self.m.proc(301, HOME + "/wiki", [8300], group=service("wiki.service"))
        self.systemd.active["wiki.service"] = "active"
        self.clock[0] += 3600
        made.refresh()
        # Nadi never sees it run (it is no demo any more), so the old row still says "stopped".
        # Start does nothing to a unit that runs, and for a minute the row then offers Stop.
        made.act(uid_of("wiki.service"), "start", WHO)
        made.act(uid_of("wiki.service"), "stop", WHO)
        self.assertTrue(self.m.running(301), "a unit outside the roots was stopped")
        self.assertEqual(len(self.systemd.ran("stop")), 1)

    def test_a_look_that_began_before_the_stop_does_not_forget_the_stopped_unit(self):
        made = self.wiki()
        looked, saved = threading.Event(), threading.Event()
        real_look, real_set, real_run = made.finder.look, self.store.set, self.systemd

        def look(sockets=None):
            found = real_look(sockets)
            if threading.current_thread().name == "doors":      # the 30 second check: it saw the unit
                looked.set()                                    # running, and publishes that after
                saved.wait(2)                                   # the stop was written down
            return found

        def save(key, value):
            real_set(key, value)
            if key == demos.STATE_KEY and value["stopped"]:
                saved.set()

        doors = threading.Thread(target=made.refresh, name="doors")

        def run(argv, timeout):
            if argv[2] == "stop":
                doors.start()
                looked.wait(2)
            return real_run(argv, timeout)

        made.finder.look, self.store.set, made.run = look, save, run
        status, body = made.act(uid_of("wiki.service"), "stop", WHO)
        doors.join()
        self.assertEqual(status, 200)
        self.assertEqual(self.names(made), [("wiki", "stopped")])
        self.assertEqual(list(self.store.get(demos.STATE_KEY)["stopped"]), ["wiki.service"])

    def test_a_stop_that_systemd_finishes_late_can_still_be_started_again(self):
        made = self.wiki()
        real_run = self.systemd

        def run(argv, timeout):
            if argv[2] == "stop":                               # systemctl is given up on after 20 s;
                self.systemd.calls.append((list(argv), timeout))    # systemd goes on stopping the unit
                self.systemd.active["wiki.service"] = "deactivating"
                return None
            return real_run(argv, timeout)

        made.run = run
        self.assertEqual(made.act(uid_of("wiki.service"), "stop", WHO)[0], 502)
        self.m.end(300)
        self.systemd.active["wiki.service"] = "inactive"
        self.clock[0] += 30
        made.refresh()
        # It was stopped through Nadi, by Nadi's own stop. It should be a row with Start.
        self.assertEqual(self.names(made), [("wiki", "stopped")])


class OneOffUnitTests(fixtures.ListCase):
    """A unit made for one run (systemd-run, an agent's own run) may be the agent itself with
    its server beside it. It is never stopped as a unit: only what listens gets a signal."""

    def test_a_unit_made_for_one_run_is_a_loose_process(self):
        m = self.m
        m.nadi()
        m.proc(300, PROJECTS + "/game", [], group=service("run-u412.service"))          # the agent: listens on nothing
        m.proc(301, PROJECTS + "/game", [5173], group=service("run-u412.service"))      # the server it started
        m.write("/run/user/%d/systemd/transient/run-u412.service" % fixtures.UID, "[Service]\n")
        made = self.make()
        made.refresh()
        self.assertEqual([(i["kind"], i["name"]) for i in made.view()["items"]], [("process", "game")])
        self.assertEqual(made.act(fixtures.pid_of(PROJECTS + "/game"), "stop", WHO)[0], 200)
        self.assertEqual([pid for pid, _sig in self.signals], [301])
        self.assertTrue(m.running(300), "the agent was stopped with its server")
        self.assertEqual(self.systemd.verbs(), [])

    def test_the_same_unit_with_a_file_of_its_own_is_a_unit(self):
        m = self.m
        m.nadi()
        m.proc(301, PROJECTS + "/game", [5173], group=service("game.service"))
        m.write("/run/user/%d/systemd/transient/other.service" % fixtures.UID, "[Service]\n")
        made = self.make()
        made.refresh()
        self.assertEqual([i["kind"] for i in made.view()["items"]], ["unit"])


class WhatIsOnTheRowTests(fixtures.Case):
    """A row says which programs listen, so an agent among them can be seen before a press."""

    def test_the_programs_that_listen_are_named(self):
        m = self.m
        m.proc(300, PROJECTS + "/game", [5173])
        m.proc(301, PROJECTS + "/game", [9229])
        m.stat(301, name="claude")
        m.proc(302, PROJECTS + "/game", [9230])
        m.stat(302, name="evil\n\x1b[31m" + "x" * 60)
        programs = self.items()[0]["programs"]
        self.assertEqual(programs[0], "claude")
        self.assertIn("node", programs)
        for name in programs:
            self.assertTrue(name.isprintable() and len(name) <= demos.PROGRAM_MAX, name)

    def test_a_server_started_in_the_root_itself_is_no_demo(self):
        self.m.proc(300, PROJECTS, [8300])                      # an editor's server, an agent's own port
        self.assertEqual(self.items(), [])

    def test_nadi_running_as_root_lists_nothing(self):
        self.m.proc(300, PROJECTS + "/game", [5173], uid=0)
        made = demos.Finder({"roots": [PROJECTS], "never": []}, self.m.root, uid=0, pid=fixtures.NADI, parent=1,
                            resolve=lambda path: path)
        self.assertEqual(made.look(), [])
        self.assertTrue(any("root" in line for line in self.logged))


if __name__ == "__main__":
    import unittest
    unittest.main()
