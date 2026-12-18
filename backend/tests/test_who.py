import email
import json
import os
import tempfile
import unittest

from nadi import actions, slow, who

ON = actions.check_settings({"allow": ["You@Example.com", "asha@example.com"], "serve": True})
NO_SERVE = actions.check_settings({"allow": ["You@Example.com", "asha@example.com"]})
OFF = actions.check_settings(None)
PHONE = "100.64.0.21"
SERVER = "100.64.0.10"          # this machine's own tailnet address
CONN = (50123, 10800)           # the port a connection came from, and Nadi's


def whois(login="you@example.com", display="Asha Rao", computed="phone", name="phone.example.ts.net.", tags=None):
    """What `tailscale whois --json` prints, cut down to the parts Nadi reads."""
    node = {"ID": 1, "Name": name, "ComputedName": computed, "Addresses": ["100.64.0.21/32"]}
    if tags is not None:
        node["Tags"] = tags
    return json.dumps({"Node": node, "UserProfile": {"ID": 2, "LoginName": login, "DisplayName": display},
                       "CapMap": {}})


def headers(*pairs):
    """Request headers the way the HTTP server hands them over."""
    return email.message_from_string("".join("%s: %s\r\n" % pair for pair in pairs) + "\r\n")


class WhoCase(unittest.TestCase):
    def setUp(self):
        who.forget()
        self.addCleanup(who.forget)
        self.addCleanup(setattr, slow, "run", slow.run)
        self.calls = []
        self.answer = (0, whois(), "")
        slow.run = self.fake_run
        # The two questions to the kernel, with fixed answers: the connection belongs to root
        # (as Tailscale's does), and this machine has two addresses.
        self.owner = 0
        self.owner_asked = []
        for name, stand_in in (("socket_owner", self.fake_owner),
                               ("is_local", lambda address: str(address) in ("127.0.0.1", SERVER))):
            self.addCleanup(setattr, who, name, getattr(who, name))
            setattr(who, name, stand_in)

    def fake_owner(self, peer_ip, peer_port, local_port):
        self.owner_asked.append((peer_ip, peer_port, local_port))
        return self.owner

    def fake_run(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        return self.answer(argv) if callable(self.answer) else self.answer

    def ask(self, peer, hdrs=None, settings=ON, conn=CONN):
        got = who.identify(peer, hdrs if hdrs is not None else headers(), settings, conn)
        self.assertEqual(set(got), {"can_act", "name", "device", "why"})
        self.assertIs(got["can_act"], got["why"] is None)        # a "no" always says why, a "yes" never does
        return got


class OffTests(WhoCase):
    def test_without_actions_nobody_is_looked_up(self):
        for settings in (OFF, {}, None, actions.check_settings({}), actions.check_settings({"allow": []})):
            for peer in ("127.0.0.1", PHONE, "::1", "192.168.1.20"):
                got = self.ask(peer, headers(("Tailscale-User-Login", "you@example.com")), settings)
                self.assertEqual(got, {"can_act": False, "name": None, "device": None, "why": "not-enabled"})
        self.assertEqual(self.calls, [])                          # no program was run


def headers_from_serve(*pairs):
    """Headers as Serve passes them on: it always says which tailnet device sent the request."""
    return headers(*(pairs + (("X-Forwarded-For", PHONE),)))


class ServeTests(WhoCase):
    """Through Tailscale Serve the peer is this machine itself, and Serve says who is asking."""

    def ask(self, peer, hdrs=None, settings=ON, conn=CONN):
        if hdrs is None:
            hdrs = headers_from_serve()
        elif isinstance(hdrs, dict):
            hdrs = dict(hdrs, **{"X-Forwarded-For": PHONE})
        elif hdrs.get("X-Forwarded-For") is None:
            hdrs["X-Forwarded-For"] = PHONE
        return super().ask(peer, hdrs, settings, conn)

    def test_the_login_header_is_believed_from_this_machine(self):
        for peer in ("127.0.0.1", "127.0.0.53", "::ffff:127.0.0.1"):
            got = self.ask(peer, headers(("Tailscale-User-Login", "you@example.com"),
                                         ("Tailscale-User-Name", "Asha Rao")))
            self.assertEqual(got, {"can_act": True, "name": "Asha", "device": None, "why": None}, peer)
            self.assertEqual(got.login, "you@example.com", peer)
        self.assertEqual(self.calls, [])                          # Serve already said who: nothing to run
        self.assertEqual(self.owner_asked[0], ("127.0.0.1", 50123, 10800))
        self.assertEqual(self.owner_asked[2][0], "127.0.0.1")     # the mapped form is the same address

    def test_only_when_the_settings_say_serve_is_in_front(self):
        login = headers_from_serve(("Tailscale-User-Login", "you@example.com"))
        got = self.ask("127.0.0.1", login, NO_SERVE)
        self.assertEqual(got, {"can_act": False, "name": None, "device": None, "why": "unknown-device"})
        self.assertEqual(self.owner_asked, [])                    # not even looked at

    def test_only_when_the_connection_belongs_to_root(self):
        # Any program on the server can connect to Nadi and type a login. Tailscale runs as root;
        # a web app, a container or another account's program does not.
        login = (("Tailscale-User-Login", "you@example.com"),)
        for owner in (1000, 33, 65534, None, True, "0"):
            self.owner = owner
            got = self.ask("127.0.0.1", headers_from_serve(*login))
            self.assertEqual((got["can_act"], got["why"]), (False, "unknown-device"), owner)
        self.owner = 0
        self.assertTrue(self.ask("127.0.0.1", headers_from_serve(*login))["can_act"])
        # Without the connection's ports nothing can be traced, so nothing is believed.
        self.assertEqual(self.ask("127.0.0.1", headers_from_serve(*login), conn=None)["why"], "unknown-device")
        # The table Nadi reads is the IPv4 one: Serve is pointed at 127.0.0.1.
        self.assertEqual(self.ask("::1", headers_from_serve(*login))["why"], "unknown-device")

    def test_only_when_serve_names_another_tailnet_device_as_the_sender(self):
        # A program on the server that opens the https address is vouched for by Serve as the
        # server's owner. Serve then names the server's own address as the sender.
        def ask(*forwarded):
            hdrs = headers(("Tailscale-User-Login", "you@example.com"), *(("X-Forwarded-For", f) for f in forwarded))
            return WhoCase.ask(self, "127.0.0.1", hdrs)

        self.assertTrue(ask(PHONE)["can_act"])
        self.assertTrue(ask("fd7a:115c:a1e0::21")["can_act"])
        self.assertTrue(ask("203.0.113.9, " + PHONE)["can_act"])            # the last one is the proxy's own word
        for forwarded in ((), (SERVER,), ("127.0.0.1",), ("::1",), ("192.168.1.20",), ("203.0.113.9",),
                          (PHONE + ", " + SERVER,), (PHONE + ", 127.0.0.1",), ("not an address",), ("",),
                          (PHONE, PHONE), ("::ffff:" + SERVER,), (PHONE + ":4711",)):
            got = ask(*forwarded)
            self.assertEqual((got["can_act"], got["why"]), (False, "unknown-device"), forwarded)
        self.assertEqual(self.calls, [])

    def test_logins_compare_without_regard_to_case(self):
        for login in ("YOU@EXAMPLE.COM", "You@Example.Com", "  you@example.com  "):
            self.assertTrue(self.ask("127.0.0.1", headers(("tailscale-user-login", login)))["can_act"], login)

    def test_a_person_who_is_not_on_the_list(self):
        got = self.ask("127.0.0.1", headers(("Tailscale-User-Login", "guest@example.com"),
                                            ("Tailscale-User-Name", "Guest Person")))
        self.assertEqual(got, {"can_act": False, "name": "Guest", "device": None, "why": "not-allowed"})
        for login in ("you@example.com.evil.example", "xyou@example.com", "you@example.co", "*", "you",
                      "you@example.com, guest@example.com", "tagged-devices"):
            self.assertEqual(self.ask("127.0.0.1", headers(("Tailscale-User-Login", login)))["why"],
                             "not-allowed", login)

    def test_an_empty_list_means_nobody(self):
        settings = actions.check_settings({"allow": [], "serve": True,
                                           "agent": {"command": "/usr/bin/t3", "project": "/srv/care"}})
        got = self.ask("127.0.0.1", headers(("Tailscale-User-Login", "you@example.com")), settings)
        self.assertEqual((got["can_act"], got["why"]), (False, "not-allowed"))

    def test_a_tagged_device_is_never_allowed_even_when_the_list_names_it(self):
        settings = actions.check_settings({"allow": ["tagged-devices", "you@example.com"], "serve": True})
        got = self.ask("127.0.0.1", headers(("Tailscale-User-Login", "tagged-devices")), settings)
        self.assertEqual((got["can_act"], got["why"]), (False, "not-allowed"))

    def test_this_machine_without_serve_is_an_unknown_device(self):
        for hdrs in (headers(), headers(("Tailscale-User-Name", "Asha Rao")),
                     headers(("Tailscale-User-Login", "")), headers(("Tailscale-User-Login", "   ")),
                     headers(("X-Forwarded-For", PHONE)), headers(("Tailscale-User-Login", "x" * 600))):
            got = self.ask("127.0.0.1", hdrs)
            self.assertEqual(got, {"can_act": False, "name": None, "device": None, "why": "unknown-device"})
        self.assertEqual(self.calls, [])

    def test_a_login_sent_twice_is_not_believed(self):
        got = self.ask("127.0.0.1", headers(("Tailscale-User-Login", "guest@example.com"),
                                            ("Tailscale-User-Login", "you@example.com")))
        self.assertEqual((got["can_act"], got["why"]), (False, "unknown-device"))

    def test_the_name_for_the_greeting(self):
        cases = [("Asha Rao", "Asha"), ("  asha  ", "asha"), ("=?utf-8?q?Asha_R=C3=A5o?=", "Asha"),
                 ("=?utf-8?q?=C3=85sa_Berg?=", "Åsa"), ("A\tsha", "A"), ("x" * 200, "x" * 40)]
        for sent, expected in cases:
            got = self.ask("127.0.0.1", headers(("Tailscale-User-Login", "you@example.com"),
                                                ("Tailscale-User-Name", sent)))
            self.assertEqual(got["name"], expected, sent)
        got = self.ask("127.0.0.1", headers(("Tailscale-User-Login", "you@example.com")))
        self.assertEqual(got["name"], "you")                      # no name given: the login before the @

    def test_plain_dicts_of_headers_work_too(self):
        got = self.ask("127.0.0.1", {"TAILSCALE-USER-LOGIN": "you@example.com", "Tailscale-User-Name": "Asha Rao"})
        self.assertEqual((got["can_act"], got["name"]), (True, "Asha"))


class TailnetTests(WhoCase):
    """Straight over the tailnet, Tailscale is asked who the peer address belongs to."""

    def test_this_machines_own_tailnet_address_is_never_asked_about(self):
        # A program on the server that connects to Nadi's tailnet address arrives from that
        # same address, and Tailscale would say it belongs to the server's owner.
        for hdrs in (headers(), headers(("Tailscale-User-Login", "you@example.com"), ("X-Forwarded-For", PHONE))):
            got = self.ask(SERVER, hdrs)
            self.assertEqual(got, {"can_act": False, "name": None, "device": None, "why": "unknown-device"})
        self.assertEqual(self.calls, [])                          # Tailscale was not asked
        self.assertEqual(self.owner_asked, [])

    def test_tailscale_is_asked_about_the_peer_address(self):
        got = self.ask(PHONE)
        self.assertEqual(got, {"can_act": True, "name": "Asha", "device": "phone", "why": None})
        self.assertEqual(self.calls, [(["tailscale", "whois", "--json", PHONE], 5)])
        self.assertEqual(got.login, "you@example.com")              # beside the body, never in it

    def test_a_forged_login_header_from_another_machine_is_ignored(self):
        self.answer = (0, whois(login="guest@example.com", display="Guest Person", computed="tablet"), "")
        got = self.ask(PHONE, headers(("Tailscale-User-Login", "you@example.com"),
                                      ("Tailscale-User-Name", "Asha Rao")))
        self.assertEqual(got, {"can_act": False, "name": "Guest", "device": "tablet", "why": "not-allowed"})
        who.forget()
        self.answer = (1, "", "peer not found")
        got = self.ask(PHONE, headers(("Tailscale-User-Login", "you@example.com")))
        self.assertEqual(got, {"can_act": False, "name": None, "device": None, "why": "unknown-device"})
        # and a forged header does not get past the 5 minutes either: one question per address
        self.answer = (0, whois(), "")
        for n in range(20):
            self.ask("100.64.0.99", headers(("Tailscale-User-Login", "forged-%d@example.com" % n)))
        self.assertEqual([c[0][-1] for c in self.calls], [PHONE, PHONE, "100.64.0.99"])

    def test_a_tagged_device_is_never_allowed_whatever_the_list_says(self):
        settings = actions.check_settings({"allow": ["tagged-devices", "you@example.com"]})
        tagged = [whois(login="tagged-devices", display="Tagged Devices", computed="backup-box", tags=["tag:server"]),
                  whois(login="you@example.com", computed="backup-box", tags=["tag:server"]),   # a tag and an owner
                  whois(login="tagged-devices", computed="backup-box"),
                  whois(login="Tagged-Devices", computed="backup-box")]
        for text in tagged:
            who.forget()
            self.answer = (0, text, "")
            got = self.ask(PHONE, settings=settings)
            self.assertEqual(got, {"can_act": False, "name": None, "device": "backup-box", "why": "not-allowed"})

    def test_a_person_who_is_not_on_the_list(self):
        self.answer = (0, whois(login="guest@example.com", display="", computed="", name="tablet.example.ts.net."), "")
        got = self.ask(PHONE)
        self.assertEqual(got, {"can_act": False, "name": "guest", "device": "tablet", "why": "not-allowed"})

    def test_tailscale_not_answering_or_not_installed(self):
        odd = [None, (1, "", "failed to connect to local tailscaled"), (0, "", ""), (0, "not json", ""),
               (0, "[]", ""), (0, '"text"', ""), (0, "{}", ""), (0, '{"Node": 5, "UserProfile": "x"}', ""),
               (0, '{"Node": {}, "UserProfile": {"LoginName": 7}}', ""),
               (0, '{"Node": {}, "UserProfile": {"LoginName": ""}}', ""), (0, "[" * 5000, "")]
        for answer in odd:
            who.forget()
            self.answer = answer
            got = self.ask(PHONE)
            self.assertEqual(got, {"can_act": False, "name": None, "device": None, "why": "unknown-device"}, answer)

    def test_an_address_that_is_not_a_tailnet_address_is_never_looked_up(self):
        for peer in ("192.168.1.20", "10.20.30.5", "8.8.8.8", "100.128.0.1", "fe80::1%eth0", "2001:db8::1",
                     "::ffff:192.168.1.20", "", None, "phone", "100.64.0.21; reboot", "100.64.0.21 --help",
                     "--help", 7, b"100.64.0.21"):
            got = self.ask(peer, headers(("Tailscale-User-Login", "you@example.com")))
            self.assertEqual(got, {"can_act": False, "name": None, "device": None, "why": "unknown-device"}, peer)
        self.assertEqual(self.calls, [])

    def test_both_kinds_of_tailnet_address_are_looked_up(self):
        for peer, sent in (("100.64.0.21", "100.64.0.21"), ("100.127.255.254", "100.127.255.254"),
                           ("fd7a:115c:a1e0::21", "fd7a:115c:a1e0::21"), ("::ffff:100.64.0.21", "100.64.0.21"),
                           ("FD7A:115C:A1E0:0:0:0:0:21", "fd7a:115c:a1e0::21")):
            who.forget()
            self.calls.clear()
            self.assertTrue(self.ask(peer)["can_act"], peer)
            self.assertEqual(self.calls, [(["tailscale", "whois", "--json", sent], 5)])


class CacheTests(WhoCase):
    def setUp(self):
        super().setUp()
        self.clock = [1000.0]
        self.addCleanup(setattr, who.time, "monotonic", who.time.monotonic)
        who.time.monotonic = lambda: self.clock[0]

    def test_the_answer_is_kept_for_five_minutes(self):
        for _ in range(5):
            self.assertTrue(self.ask(PHONE)["can_act"])
            self.clock[0] += 70
        self.assertEqual(len(self.calls), 1)
        self.clock[0] = 1000.0 + 301
        self.answer = (0, whois(login="guest@example.com"), "")      # the device changed hands meanwhile
        self.assertEqual(self.ask(PHONE)["why"], "not-allowed")
        self.assertEqual(len(self.calls), 2)

    def test_the_list_is_read_every_time_not_kept_with_the_answer(self):
        self.assertTrue(self.ask(PHONE)["can_act"])
        other = actions.check_settings({"allow": ["asha@example.com"]})
        self.assertEqual(self.ask(PHONE, settings=other)["why"], "not-allowed")
        self.assertEqual(len(self.calls), 1)

    def test_no_answer_is_asked_again_sooner(self):
        self.answer = None                                           # Tailscale was restarting
        self.assertEqual(self.ask(PHONE)["why"], "unknown-device")
        self.assertEqual(self.ask(PHONE)["why"], "unknown-device")
        self.assertEqual(len(self.calls), 1)                         # not on every request, though
        self.clock[0] += 31
        self.answer = (0, whois(), "")
        self.assertTrue(self.ask(PHONE)["can_act"])
        self.assertEqual(len(self.calls), 2)

    def test_a_burst_from_one_device_asks_tailscale_once(self):
        import threading
        import time as real_time
        gate = threading.Event()

        def slow_answer(argv):
            gate.wait(5)
            return 0, whois(), ""

        self.answer = slow_answer
        got = []
        hands = [threading.Thread(target=lambda: got.append(self.ask(PHONE))) for _ in range(8)]
        for hand in hands:
            hand.start()
        real_time.sleep(0.1)
        gate.set()
        for hand in hands:
            hand.join(5)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([g["can_act"] for g in got], [True] * 8)

    def test_it_holds_at_most_64_devices(self):
        for n in range(100):
            self.ask("100.64.1.%d" % n)
        self.assertEqual(len(who._cache), 64)
        self.assertEqual(len(self.calls), 100)
        self.ask("100.64.1.99")                                      # a recent one is still known
        self.assertEqual(len(self.calls), 100)
        self.ask("100.64.1.0")                                       # the oldest made room
        self.assertEqual(len(self.calls), 101)


class NeverRaisesTests(WhoCase):
    def test_whatever_it_is_handed(self):
        def boom(argv, timeout):
            raise RuntimeError("no such thing")

        class Odd:
            def get_all(self, name):
                raise RuntimeError("not a real mapping")

        slow.run = boom
        for peer in ("127.0.0.1", PHONE, None, object()):
            for hdrs in (None, 5, Odd(), {"Tailscale-User-Login": 7}, {7: "x"}):
                for settings in (ON, {"allow": "you@example.com"}, {"allow": 5}, {"agent": {}}):
                    got = who.identify(peer, hdrs, settings)
                    self.assertIs(got["can_act"], False)
                    self.assertIn(got["why"], ("unknown-device", "not-allowed", "not-enabled"))


if __name__ == "__main__":
    unittest.main()


class KernelTests(unittest.TestCase):
    """The two questions to the kernel themselves, without stand-ins."""

    HEAD = ("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n")
    ROW = "   %d: %s %s 01 00000000:00000000 02:00000A5C 00000000  %s        0 11905 2 0000000000000000 20 4 30 10 -1\n"

    def table(self, *rows):
        handle, path = tempfile.mkstemp(prefix="nadi-tcp-")
        self.addCleanup(os.unlink, path)
        with os.fdopen(handle, "w") as fh:
            fh.write(self.HEAD + "".join(self.ROW % ((n,) + row) for n, row in enumerate(rows)))
        return path

    def test_the_owner_of_the_other_end_of_a_connection(self):
        path = self.table(
            ("0100007F:2A30", "00000000:0000", "0"),              # Nadi itself, listening
            ("0100007F:C3CB", "0100007F:2A30", "0"),              # Serve's connection to Nadi: root
            ("0100007F:2A30", "0100007F:C3CB", "1000"),           # Nadi's own end of it
            ("0100007F:C3CC", "0100007F:2A30", "1000"),           # another program's connection to Nadi
            ("0100007F:C3CB", "0100007F:1F90", "33"),             # the same port number, to another service
            ("0A004064:C3CD", "0A004064:2A30", "1000"))           # over the tailnet address
        self.assertEqual(who.socket_owner("127.0.0.1", 50123, 10800, path), 0)
        self.assertEqual(who.socket_owner("127.0.0.1", 50124, 10800, path), 1000)
        self.assertIsNone(who.socket_owner("127.0.0.1", 50199, 10800, path))        # no such connection
        self.assertIsNone(who.socket_owner("127.0.0.1", 50123, 10801, path))        # not to Nadi's port
        self.assertIsNone(who.socket_owner("127.0.0.2", 50123, 10800, path))        # another address
        self.assertEqual(who.socket_owner("100.64.0.10", 50125, 10800, path), 1000)

    def test_a_table_that_cannot_be_read_gives_no_owner(self):
        self.assertIsNone(who.socket_owner("127.0.0.1", 50123, 10800, "/nonexistent/tcp"))
        self.assertIsNone(who.socket_owner("::1", 50123, 10800, self.table()))
        self.assertIsNone(who.socket_owner("not an address", 50123, 10800, self.table()))
        self.assertIsNone(who.socket_owner("127.0.0.1", "x", 10800, self.table()))
        self.assertIsNone(who.socket_owner("127.0.0.1", 50123, 10800, self.table()))
        path = self.table(("0100007F:C3CB", "0100007F:2A30", "root"))               # not a number
        self.assertIsNone(who.socket_owner("127.0.0.1", 50123, 10800, path))
        twice = self.table(("0100007F:C3CB", "0100007F:2A30", "0"), ("0100007F:C3CB", "0100007F:2A30", "1000"))
        self.assertIsNone(who.socket_owner("127.0.0.1", 50123, 10800, twice))       # two lines fit: no guessing

    def test_which_addresses_are_this_machines_own(self):
        who.forget()
        self.addCleanup(who.forget)
        self.assertTrue(who.is_local("127.0.0.1"))
        self.assertFalse(who.is_local("192.0.2.77"))              # an address set aside for examples: nobody has it
        self.assertTrue(who.is_local("not an address"))           # cannot be told: never believed
        self.assertFalse(who.is_local("192.0.2.77"))              # the second time from memory

    def test_only_no_such_address_means_another_machine(self):
        """A bind that fails for any other reason cannot tell: "this machine", never believed,
        and not kept. "Another machine" is kept for a minute only."""
        import errno
        who.forget()
        self.addCleanup(who.forget)
        failures = []
        clock = [1000.0]

        class Probe:
            def __init__(self, *_args):
                pass

            def bind(self, _address):
                err = failures.pop(0)
                if err is not None:
                    raise OSError(err, os.strerror(err))

            def close(self):
                pass

        for name, value in (("_socket", Probe), ("_mono", lambda: clock[0])):
            self.addCleanup(setattr, who, name, getattr(who, name))
            setattr(who, name, value)
        for err in (errno.EACCES, errno.EPERM, errno.EADDRINUSE, errno.ENOBUFS, errno.EINVAL):
            failures.append(err)
            self.assertTrue(who.is_local("100.64.0.20"), err)       # cannot tell: treated as this machine
        failures.append(errno.EADDRNOTAVAIL)
        self.assertFalse(who.is_local("100.64.0.20"))                # asked again: nothing was kept
        self.assertFalse(who.is_local("100.64.0.20"))                # kept now: no bind
        self.assertEqual(failures, [])
        clock[0] += who.LOCAL_NO_S + 1
        failures.append(None)                                        # the server has taken the address since
        self.assertTrue(who.is_local("100.64.0.20"))
        self.assertTrue(who.is_local("100.64.0.20"))                 # "this machine" stays kept
        self.assertEqual(failures, [])
