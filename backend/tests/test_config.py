import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from nadi import config

from helpers import EXAMPLE_TOML, HERE, WATCH, make_watch

FULL = """
[server]
name  = "Homelab"
bind  = ["127.0.0.1", "100.64.0.10"]
port  = 10801
hosts = ["homelab", "Homelab.Example.ts.net."]

[[services]]
key = "media-server"
label = "Media server"
what = "Films and shows"
scope = "user"
unit = "media-server.service"

[[services]]
key = "notes-sync"
label = "Notes sync"
scope = "probe"
url = "http://127.0.0.1:8384/health"
expect = { status = "ok" }

[[doors]]
key = "ssh"
label = "SSH"
check = "port"
port = 22

[[doors]]
key = "tailscale"
label = "Tailscale"
check = "tailscale"

[[jobs]]
key = "backup"
label = "Nightly backup"
unit = "backup"
scope = "system"
max_age_h = 36

[folders]
top = 5

[ping]
internet = "9.9.9.9"

[deploy]
ssh_host = "homelab"
check = "100.64.0.10"
closed = ["192.168.1.20"]
"""


class BindTests(unittest.TestCase):
    def test_default_and_list(self):
        self.assertEqual(config.parse_bind("127.0.0.1"), ["127.0.0.1"])
        self.assertEqual(config.parse_bind(" 127.0.0.1 , 100.64.0.10,127.0.0.1 "), ["127.0.0.1", "100.64.0.10"])
        self.assertEqual(config.parse_bind("[::1]"), ["::1"])
        self.assertEqual(config.parse_bind(["127.0.0.1", "100.64.0.10"]), ["127.0.0.1", "100.64.0.10"])

    def test_refuses_every_network(self):
        for bad in ("0.0.0.0", "127.0.0.1,0.0.0.0", "::", "[::]", "0", ["127.0.0.1", "0.0.0.0"]):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse_bind(bad)

    def test_refuses_names_and_nothing(self):
        for bad in ("localhost", "homelab", "", " , ", [], [127], ["127.0.0.1", 5]):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse_bind(bad)

    def test_the_message_says_why_and_where(self):
        with self.assertRaises(config.ConfigError) as caught:
            config.parse_bind("0.0.0.0")
        self.assertIn("every network", str(caught.exception))
        self.assertIn("no login", str(caught.exception))
        self.assertIn("NADI_BIND", str(caught.exception))
        with self.assertRaises(config.ConfigError) as caught:
            config.parse_bind(["0.0.0.0"], "[server] bind")
        self.assertIn("[server] bind", str(caught.exception))


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        s = config.Settings.from_env({})
        self.assertEqual(s.bind, ["127.0.0.1"])
        self.assertEqual(s.port, 10800)
        self.assertEqual(s.root, "/")
        self.assertIsNone(s.name)
        backend = os.path.dirname(os.path.dirname(os.path.abspath(config.__file__)))
        self.assertEqual(s.web, os.path.join(os.path.dirname(backend), "web"))     # ../web beside the backend
        self.assertEqual(s.data, os.path.abspath(os.path.expanduser("~/nadi/data")))
        self.assertEqual(s.hosts, {"127.0.0.1", "localhost"})      # no server's name is built in

    def test_from_env(self):
        s = config.Settings.from_env({
            "NADI_BIND": "127.0.0.1,100.64.0.10", "NADI_PORT": "10801", "NADI_WEB": "/tmp/w",
            "NADI_DATA": "/tmp/d", "NADI_ROOT": "/tmp/r", "NADI_HOSTS": "Nadi.Example, other.example."})
        self.assertEqual((s.bind, s.port, s.web, s.data, s.root),
                         (["127.0.0.1", "100.64.0.10"], 10801, "/tmp/w", "/tmp/d", "/tmp/r"))
        self.assertEqual(s.hosts, {"127.0.0.1", "localhost", "100.64.0.10", "nadi.example", "other.example"})

    def test_bad_port(self):
        for bad in ("abc", "0", "70000"):
            with self.assertRaises(config.ConfigError):
                config.Settings.from_env({"NADI_PORT": bad})

    def test_the_file_is_used_and_the_environment_wins(self):
        server = {"name": "Homelab", "bind": ["127.0.0.1", "100.64.0.10"], "port": 10801,
                  "hosts": ["homelab", "homelab.example.ts.net"]}
        s = config.Settings.from_env({}, server)
        self.assertEqual((s.bind, s.port, s.name), (["127.0.0.1", "100.64.0.10"], 10801, "Homelab"))
        self.assertEqual(s.hosts, {"127.0.0.1", "localhost", "100.64.0.10", "homelab", "homelab.example.ts.net"})
        s = config.Settings.from_env({"NADI_BIND": "127.0.0.1", "NADI_PORT": "10999", "NADI_HOSTS": "other"}, server)
        self.assertEqual((s.bind, s.port, s.name), (["127.0.0.1"], 10999, "Homelab"))
        self.assertEqual(s.hosts, {"127.0.0.1", "localhost", "other"})
        # An empty variable is the same as none.
        s = config.Settings.from_env({"NADI_BIND": " ", "NADI_PORT": "", "NADI_HOSTS": ""}, server)
        self.assertEqual((s.bind, s.port), (["127.0.0.1", "100.64.0.10"], 10801))
        self.assertIn("homelab", s.hosts)


class FileCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="nadi-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "nadi.toml")

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return self.path

    def load(self, text, **env):
        env["NADI_CONFIG"] = self.write(text)
        return config.load(env)

    def refused(self, text):
        """The message Nadi stops with for this settings file."""
        with self.assertRaises(config.ConfigError, msg=text) as caught:
            self.load(text)
        message = str(caught.exception)
        self.assertIn(self.path, message)                  # it names the file
        return message


class WatchTests(FileCase):
    def test_data_dir_is_private(self):
        path = os.path.join(self.tmp, "a", "data")
        config.ensure_data_dir(path)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700)
        config.ensure_data_dir(path)       # already there: fine

    def test_without_a_file_the_defaults_are_safe_and_generic(self):
        for env in ({}, {"NADI_CONFIG": ""}, {"NADI_CONFIG": os.path.join(self.tmp, "not-there.toml")}):
            settings, watch = config.load(env)
            self.assertEqual((settings.bind, settings.port, settings.name), (["127.0.0.1"], 10800, None))
            self.assertEqual(settings.hosts, {"127.0.0.1", "localhost"})
            self.assertEqual(watch["services"], [])
            self.assertEqual(watch["jobs"], [])
            self.assertEqual(watch["doors"], [
                {"key": "ssh", "label": "SSH", "what": "Terminal login", "check": "port", "port": 22}])
            self.assertEqual(watch["folders"],
                             {"base": "~", "top": 10, "every_s": 3600, "first_after_s": 60, "timeout_s": 180})
            self.assertEqual(watch["ping"], {"internet": "1.1.1.1"})
            self.assertIn("defaults", settings.source)
        self.assertIn("not-there.toml", settings.source)
        watch["doors"].clear()                              # a caller's changes never reach the defaults
        self.assertEqual(len(config.load({})[1]["doors"]), 1)

    def test_a_full_file(self):
        settings, watch = self.load(FULL)
        self.assertEqual((settings.name, settings.bind, settings.port), ("Homelab", ["127.0.0.1", "100.64.0.10"], 10801))
        self.assertEqual(settings.hosts, {"127.0.0.1", "localhost", "100.64.0.10", "homelab", "homelab.example.ts.net"})
        self.assertIn(self.path, settings.source)
        self.assertEqual(watch["services"], [
            {"key": "media-server", "label": "Media server", "what": "Films and shows", "scope": "user",
             "unit": "media-server.service"},
            {"key": "notes-sync", "label": "Notes sync", "scope": "probe", "url": "http://127.0.0.1:8384/health",
             "expect": {"status": "ok"}}])
        self.assertEqual([d["key"] for d in watch["doors"]], ["ssh", "tailscale"])
        self.assertEqual(watch["jobs"], [
            {"key": "backup", "label": "Nightly backup", "unit": "backup", "scope": "system", "max_age_h": 36}])
        self.assertEqual(watch["folders"],
                         {"base": "~", "top": 5, "every_s": 3600, "first_after_s": 60, "timeout_s": 180})
        self.assertEqual(watch["ping"], {"internet": "9.9.9.9"})
        self.assertNotIn("deploy", watch)                   # that table is for deploy.sh alone

    def test_shares_take_their_defaults(self):
        _settings, watch = self.load('[[shares]]\nkey = "x"\nlabel = "X"\nshare = "Photos"\nhost = "homeserver"\n')
        self.assertEqual(watch["shares"], [
            {"key": "x", "label": "X", "what": "", "share": "Photos", "host": "homeserver", "address": None,
             "user": None, "path": None, "port": 445}])
        for text in ("", "shares = []\n", FULL):
            self.assertEqual(self.load(text)[1]["shares"], [])
        self.assertEqual(config.load({})[1]["shares"], [])

    def test_the_links_of_a_share(self):
        def links(**more):
            share = dict({"key": "x", "label": "X", "share": "Photos", "host": "homeserver.example.ts.net"}, **more)
            return config.share_links(config.check_watch({"shares": [share]})["shares"][0])
        self.assertEqual(links(user="sam", address="100.101.102.103"), {
            "computer": "smb://sam@homeserver.example.ts.net/Photos", "phone": "smb://100.101.102.103"})
        self.assertEqual(links(), {"computer": "smb://homeserver.example.ts.net/Photos",
                                   "phone": "smb://homeserver.example.ts.net"})
        self.assertEqual(links(share="Family photos 2026", user="sam")["computer"],
                         "smb://sam@homeserver.example.ts.net/Family%20photos%202026")
        # A link without the port would open another server than the one that was checked.
        self.assertEqual(links(port=1445, address="100.101.102.103"), {
            "computer": "smb://homeserver.example.ts.net:1445/Photos", "phone": "smb://100.101.102.103:1445"})

    def test_a_share_lets_nothing_into_its_link(self):
        good = {"key": "x", "label": "X", "share": "Photos", "host": "homeserver", "user": "sam"}
        config.check_watch({"shares": [good]})
        signs = ["@", "/", ":", "?", "#", "%", "\\", "\n", "\r", "\t", "\0", "\u202e", "\u00e9", "<", '"', "'", "&", ";"]
        for key in ("share", "host", "user"):
            for sign in signs:
                for value in ("home" + sign + "secret", sign + "home", "home" + sign):
                    with self.assertRaises(config.ConfigError, msg=(key, value)) as caught:
                        config.check_watch({"shares": [dict(good, **{key: value})]})
                    # The value may hold a password someone put there: it never reaches the log.
                    self.assertNotIn("secret", str(caught.exception))
        refused = {
            "key": ["", "two words", "x\n", 5],
            "share": ["", " ", " Photos", "Photos ", "..", ".", "a" * 81, 5, None, ["Photos"]],
            "host": ["", " ", "two words", "a..b", ".a", "a.", "-a", "a-", "a_b", "a" * 64, "a." * 127 + "a", 5, None],
            "user": ["", " ", "sam smith", "-sam", "a" * 65, 5, None],
            "address": ["", "homeserver", "100.101.102", "100.101.102.103/24", "100.101.102.103\n", " 100.101.102.103",
                        "fe80::1%eth0", "::1", 1684366951, True, None],
            "path": ["", "mnt/photos", "~/photos", "/mnt/../etc", "/mnt/photos\n", "/mnt/\0", 5, None],
            "port": [0, 65536, -1, "445", True, 44.5, None],
        }
        for key, values in refused.items():
            for value in values:
                with self.assertRaises(config.ConfigError, msg=(key, value)):
                    config.check_watch({"shares": [dict(good, **{key: value})]})

    def test_the_folder_of_a_share_is_written_as_the_kernel_writes_it(self):
        for written, kept in (("/mnt/photos/", "/mnt/photos"), ("//mnt//./my photos", "/mnt/my photos"), ("/", "/")):
            share = {"key": "x", "label": "X", "share": "Photos", "host": "homeserver", "path": written}
            self.assertEqual(config.check_watch({"shares": [share]})["shares"][0]["path"], kept)

    def test_the_environment_wins_over_the_file(self):
        settings, _watch = self.load(FULL, NADI_BIND="127.0.0.1", NADI_PORT="10999")
        self.assertEqual((settings.bind, settings.port, settings.name), (["127.0.0.1"], 10999, "Homelab"))

    def test_what_the_file_leaves_out_takes_its_default(self):
        settings, watch = self.load("")                     # an empty file is a fine file
        self.assertEqual((settings.bind, settings.port), (["127.0.0.1"], 10800))
        self.assertEqual([d["key"] for d in watch["doors"]], ["ssh"])
        _settings, watch = self.load('[server]\nname = "Homelab"\n')
        self.assertEqual([d["key"] for d in watch["doors"]], ["ssh"])
        _settings, watch = self.load("doors = []\nservices = []\n")     # said out loud: watch no doors
        self.assertEqual((watch["doors"], watch["services"]), ([], []))

    def test_a_broken_file_stops_nadi_and_names_the_problem(self):
        self.assertIn("not valid TOML", self.refused("[server\nname = 1"))
        self.assertIn("line 1", self.refused('[server]]\n'))
        os.mkdir(os.path.join(self.tmp, "folder.toml"))
        with self.assertRaises(config.ConfigError) as caught:
            config.load({"NADI_CONFIG": os.path.join(self.tmp, "folder.toml")})
        self.assertIn("can't be read", str(caught.exception))

    def test_a_typo_never_turns_into_watching_nothing(self):
        service = '[[services]]\nkey = "x"\nlabel = "X"\n'
        door = '[[doors]]\nkey = "x"\nlabel = "X"\n'
        job = '[[jobs]]\nkey = "x"\nlabel = "X"\n'
        share = '[[shares]]\nkey = "x"\nlabel = "X"\n'
        cases = [
            ('[[service]]\nkey = "x"\n', "unknown table 'service'"),
            ('[sever]\nport = 1\n', "unknown table 'sever'"),
            ('[server]\nbnd = ["127.0.0.1"]\n', "unknown key 'bnd'"),
            ('[server]\nbind = "127.0.0.1"\n', "bind must be a list"),
            ('[server]\nbind = ["127.0.0.1", "0.0.0.0"]\n', "every network"),
            ('[server]\nbind = ["homelab"]\n', "not an IP address"),
            ('[server]\nbind = []\n', "empty"),
            ('[server]\nport = "10800"\n', "port must be a number"),
            ('[server]\nport = 70000\n', "port must be a number"),
            ('[server]\nhosts = "homelab"\n', "hosts must be a list"),
            ('[server]\nhosts = ["two words"]\n', "not a host name"),
            ('[server]\nname = 5\n', "name must be text"),
            ('services = "none"\n', "services must be a list"),
            ('[[services]]\nlabel = "X"\n', "needs key"),
            ('[[services]]\nkey = "x"\n', "needs label"),
            (service + 'scope = "sytem"\nunit = "x.service"\n', "scope must be"),
            (service + 'unit = "x.service"\n', "scope must be"),
            (service + 'scope = "user"\n', "needs unit"),
            (service + 'scope = "user"\nunit = "x.service; rm -rf /"\n', "needs unit"),
            (service + 'scope = "user"\nunit = "x.service"\nurl = "http://127.0.0.1/"\n', "only for scope"),
            (service + 'scope = "user"\nunit = "x.service"\nlable = "Y"\n', "unknown key 'lable'"),
            (service + 'scope = "probe"\n', "needs url"),
            (service + 'scope = "probe"\nurl = "file:///etc/passwd"\n', "needs url"),
            (service + 'scope = "probe"\nurl = "http://127.0.0.1/"\nexpect = "ok"\n', "expect must be a table"),
            (service + 'scope = "user"\nunit = "x.service"\n' + service + 'scope = "user"\nunit = "y.service"\n',
             "used twice"),
            (service + 'scope = "user"\nunit = "x.service"\nbuttons = "stop"\n', "buttons must be a list"),
            (service + 'scope = "user"\nunit = "x.service"\nbuttons = ["kill"]\n', "buttons must be a list"),
            (service + 'scope = "user"\nunit = "x.service"\nbuttons = ["start", "start"]\n', "buttons must be a list"),
            (service + 'scope = "user"\nunit = "x.service"\nbuttons = ["stop"]\n', 'need "start" too'),
            (service + 'scope = "user"\nunit = "x.timer"\nbuttons = ["start"]\n', "ends in .service"),
            (service + 'scope = "system"\nunit = "x.service"\nbuttons = ["start"]\n', 'only for scope = "user"'),
            (service + 'scope = "probe"\nurl = "http://127.0.0.1/"\nbuttons = ["start"]\n', 'only for scope = "user"'),
            (door + 'check = "port"\n', "needs port"),
            (door + 'check = "port"\nport = "22"\n', "needs port"),
            (door + 'check = "port"\nport = true\n', "needs port"),
            (door + 'check = "ping"\n', "check must be"),
            (door + 'check = "lan"\nport = 22\n', "only for check"),
            ('shares = "Photos"\n', "shares must be a list"),
            (share + 'host = "homeserver"\n', "needs share"),
            (share + 'share = "Photos"\n', "needs host"),
            (share + 'share = "Photos"\nhost = "homeserver"\npassword = "x"\n', "unknown key 'password'"),
            (share + 'share = "Photos"\nhost = "homeserver"\naddress = "homeserver"\n', "address must be"),
            (share + 'share = "Photos"\nhost = "homeserver"\nuser = "sam:x"\n', "never with a password"),
            (share + 'share = "Photos"\nhost = "homeserver"\n' + share + 'share = "Music"\nhost = "homeserver"\n',
             "used twice"),
            (job + 'unit = "x"\n', "scope must be"),
            (job + 'unit = "x"\nscope = "probe"\n', "scope must be"),
            (job + 'scope = "system"\n', "needs unit"),
            (job + 'scope = "system"\nunit = "x.timer"\n', "without .timer or .service"),
            (job + 'scope = "system"\nunit = "x"\nmax_age_h = "36"\n', "max_age_h"),
            (job + 'scope = "system"\nunit = "x"\nmax_age = 36\n', "unknown key 'max_age'"),
            ('[folders]\ntop = 0\n', "top must be"),
            ('[folders]\nevery = 60\n', "unknown key 'every'"),
            ('[folders]\ntimeout_s = "long"\n', "timeout_s must be"),
            ('[ping]\ninternet = "example.com"\n', "must be an IP address"),
            ('[ping]\ninternet = 1\n', "must be an IP address"),
            ('deploy = "homelab"\n', "[deploy] must be a table"),
        ]
        for text, expected in cases:
            self.assertIn(expected, self.refused(text), text)

    def test_the_actions_table(self):
        _settings, watch = self.load("")
        self.assertEqual(watch["actions"], {"allow": [], "serve": False, "agent": None, "demos": None, "logs": None, "machine": None, "watch": None})         # no table: nothing can be pressed
        self.assertEqual(config.load({})[1]["actions"], {"allow": [], "serve": False, "agent": None, "demos": None, "logs": None, "machine": None, "watch": None})
        _settings, watch = self.load("[actions]\n")
        self.assertEqual(watch["actions"], {"allow": [], "serve": False, "agent": None, "demos": None, "logs": None, "machine": None, "watch": None})
        _settings, watch = self.load('[actions]\nallow = ["You@Example.com", "asha@github", "you@example.com"]\n')
        self.assertEqual(watch["actions"], {"allow": ["you@example.com", "asha@github"], "serve": False, "agent": None, "demos": None, "logs": None, "machine": None, "watch": None})
        _settings, watch = self.load(
            '[actions]\nallow = ["you@example.com"]\n'
            '[actions.agent]\ncommand = "/home/you/.local/bin/t3"\nproject = "/home/you/projects/server-care"\n')
        self.assertEqual(watch["actions"], {"allow": ["you@example.com"], "serve": False, "agent": {
            "command": "/home/you/.local/bin/t3", "project": "/home/you/projects/server-care",
            "per_hour": 6, "launcher": "auto"}, "demos": None, "logs": None, "machine": None, "watch": None})
        for launcher in ("auto", "systemd-run", "direct"):
            _settings, watch = self.load(
                '[actions.agent]\ncommand = "/usr/bin/t3"\nproject = "/srv/care"\nper_hour = 60\n'
                'launcher = "%s"\n' % launcher)
            self.assertEqual(watch["actions"], {"allow": [], "serve": False, "agent": {
                "command": "/usr/bin/t3", "project": "/srv/care", "per_hour": 60, "launcher": launcher},
                "demos": None, "logs": None, "machine": None, "watch": None})
        # Tailscale Serve in front: said in so many words, or its login header is not believed.
        for text, expected in (("serve = true", True), ("serve = false", False)):
            _settings, watch = self.load('[actions]\nallow = ["you@example.com"]\n%s\n' % text)
            self.assertIs(watch["actions"]["serve"], expected)
        for text in ('serve = "yes"', "serve = 1", 'serve = ["https://homelab.example.ts.net"]'):
            self.assertIn("[actions] serve must be true or false", self.refused('[actions]\n%s\n' % text))

    def test_a_typo_in_the_actions_table_never_opens_or_shuts_it_quietly(self):
        agent = '[actions.agent]\ncommand = "/usr/bin/t3"\nproject = "/srv/care"\n'
        cases = [
            ('actions = "on"\n', "[actions] must be a table"),
            ('[actions]\nalow = ["you@example.com"]\n', "[actions] has an unknown key 'alow'"),
            ('[actions]\nallow = "you@example.com"\n', "allow must be a list"),
            ('[actions]\nallow = ["you@example.com", 7]\n', "not a Tailscale login"),
            ('[actions]\nallow = [""]\n', "not a Tailscale login"),
            ('[actions]\nallow = ["you @example.com"]\n', "not a Tailscale login"),
            ('[actions]\nallow = ["you@example.com\\nguest@example.com"]\n', "not a Tailscale login"),
            ('[actions]\nallow = ["you@example.com guest@example.com"]\n', "plain text without spaces"),
            ('[actions]\nallow = [["you@example.com"]]\n', "not a Tailscale login"),
            ('[actions]\nallow = ["%s"]\n' % ("x" * 300), "not a Tailscale login"),
            ('[actions]\nagent = "t3"\n', "[actions.agent] must be a table"),
            ('[actions]\nagent = true\n', "[actions.agent] must be a table"),
            ('[actions.agent]\nproject = "/srv/care"\n', "needs command"),
            ('[actions.agent]\ncommand = "/usr/bin/t3"\n', "needs project"),
            ('[actions.agent]\ncommand = "t3"\nproject = "/srv/care"\n', "needs command = the full path"),
            ('[actions.agent]\ncommand = "~/.local/bin/t3"\nproject = "/srv/care"\n', "needs command"),
            ('[actions.agent]\ncommand = "./t3"\nproject = "/srv/care"\n', "needs command"),
            ('[actions.agent]\ncommand = "-rf"\nproject = "/srv/care"\n', "needs command"),
            ('[actions.agent]\ncommand = ["/usr/bin/t3", "--yes"]\nproject = "/srv/care"\n', "needs command"),
            ('[actions.agent]\ncommand = "/usr/bin/t3\\n--yes"\nproject = "/srv/care"\n', "needs command"),
            ('[actions.agent]\ncommand = "/usr/bin/"\nproject = "/srv/care"\n', "needs command"),
            ('[actions.agent]\ncommand = "/usr/bin/t3"\nproject = "care"\n', "needs project = the full path"),
            ('[actions.agent]\ncommand = "/usr/bin/t3"\nproject = "/srv/$HOME/care"\n', "project must not hold a $ sign"),
            ('[actions.agent]\ncommand = "/home/$USER/t3"\nproject = "/srv/care"\n', "command must not hold a $ sign"),
            ('[actions.agent]\ncommand = "/usr/bin/t3"\nproject = "--help"\n', "needs project"),
            ('[actions.agent]\ncommand = "/usr/bin/t3"\nproject = 7\n', "needs project"),
            ('[actions.agent]\ncommand = "/usr/bin/t3"\nproject = "/srv/%s"\n' % ("x" * 1100), "needs project"),
            (agent + 'per_hour = 0\n', "per_hour must be a number between 1 and 60"),
            (agent + 'per_hour = 61\n', "per_hour must be a number between 1 and 60"),
            (agent + 'per_hour = "6"\n', "per_hour must be"),
            (agent + 'per_hour = 6.5\n', "per_hour must be"),
            (agent + 'per_hour = true\n', "per_hour must be"),
            (agent + 'launcher = "sudo"\n', 'launcher must be "auto", "systemd-run" or "direct"'),
            (agent + 'launcher = 1\n', "launcher must be"),
            (agent + 'shell = "/bin/sh"\n', "[actions.agent] has an unknown key 'shell'"),
            (agent + 'prompt = "do as you like"\n', "unknown key 'prompt'"),
            (agent + 'args = ["--yes"]\n', "unknown key 'args'"),
        ]
        for text, expected in cases:
            self.assertIn(expected, self.refused(text), text)

    def test_the_message_points_at_the_entry(self):
        message = self.refused(FULL.replace('scope = "user"', 'scope = "usr"'))
        self.assertIn('[[services]] entry 1 ("media-server")', message)
        self.assertIn("'usr'", message)

    def test_the_deploy_table_is_left_alone(self):
        found = config.read_file(self.write(FULL + 'anything = ["goes", 1]\n'))
        self.assertEqual(found["deploy"], {"ssh_host": "homelab", "check": "100.64.0.10", "closed": ["192.168.1.20"],
                                           "anything": ["goes", 1]})
        self.assertIsNone(config.read_file(os.path.join(self.tmp, "not-there.toml")))

    def test_the_lists_the_tests_use_pass_the_same_checks(self):
        watch = make_watch()
        self.assertEqual(watch["services"], WATCH["services"])
        self.assertEqual([j["key"] for j in watch["jobs"] if j.get("max_age_h")], ["backup"])
        self.assertEqual(watch["ping"], {"internet": "1.1.1.1"})


class FifteenTests(FileCase):
    """The tables and keys of 1.5: each feature is off without its table, and a wrong key stops Nadi."""

    SERVICE = '[[services]]\nkey = "x"\nlabel = "X"\nscope = "user"\nunit = "x.service"\n'
    DOOR = '[[doors]]\nkey = "x"\nlabel = "X"\ncheck = "port"\nport = 9090\n'
    JOB = '[[jobs]]\nkey = "x"\nlabel = "X"\nunit = "x"\nscope = "user"\n'

    def test_every_feature_is_off_without_its_table(self):
        for watch in (config.load({})[1], config.default_watch(), self.load("")[1], self.load(FULL)[1]):
            for name in ("discover", "open", "containers", "rewind"):
                self.assertIsNone(watch[name], name)
            self.assertIsNone(watch["actions"]["logs"])
            self.assertIsNone(watch["actions"]["machine"])
        _settings, watch = self.load(FULL)
        self.assertNotIn("open", watch["services"][0])           # keys that are not given stay out, as before
        self.assertNotIn("run", watch["jobs"][0])
        self.assertNotIn("open", watch["doors"][0])

    def test_open_on_a_service_and_a_door(self):
        _settings, watch = self.load(
            self.SERVICE + 'open = "https://homelab.example.ts.net:8443/"\n'
            + self.DOOR + 'open = "https://homelab.example.ts.net:9090"\n'
            '[[services]]\nkey = "y"\nlabel = "Y"\nscope = "probe"\nurl = "http://127.0.0.1:8123/health"\n'
            'open = "http://100.64.0.10:8123/lights?room=all#top"\n')
        self.assertEqual([s["open"] for s in watch["services"]],
                         ["https://homelab.example.ts.net:8443/", "http://100.64.0.10:8123/lights?room=all#top"])
        self.assertEqual(watch["doors"][0]["open"], "https://homelab.example.ts.net:9090")
        for good in ("http://homelab", "https://[fd7a:115c:a1e0::1]:8443/", "http://100.64.0.10:8420/",
                     "https://homelab.example.ts.net/photos/review?x=1&y=2"):
            self.assertEqual(self.load(self.SERVICE + 'open = "%s"\n' % good)[1]["services"][0]["open"], good)

    def test_a_wrong_open_stops_nadi_without_repeating_it(self):
        for bad in ('"homelab.example.ts.net"', '"ftp://homelab/"', '"javascript:alert(1)"', '"https://"',
                    '"https://asha:secret@homelab.example.ts.net/"', '"https://homelab/a b"',
                    '"https://homelab/\\"x"', '"https://homelab/<script>"', '"https://homelab:70000/"',
                    '"https://homelab:0/"', '"https://-homelab/"', "true", '["https://homelab/"]',
                    '"https://homelab/%s"' % ("x" * 600), '"https://homelab/\\nnext"'):
            for entry in (self.SERVICE, self.DOOR):
                message = self.refused(entry + "open = %s\n" % bad)
                self.assertIn("open must be the address of its page", message, bad)
                self.assertNotIn("secret", message)

    def test_a_settings_key_never_looks_like_a_found_one(self):
        for key in ("auto.photo-library", "Auto.x", "AUTO.x"):
            message = self.refused('[[services]]\nkey = "%s"\nlabel = "X"\nscope = "user"\nunit = "x.service"\n'
                                   % key)
            self.assertIn('a key may not start with "auto."', message)
        # other lists, and a key that only has the word in it, are fine
        _settings, watch = self.load('[[services]]\nkey = "autofs"\nlabel = "X"\nscope = "system"\n'
                                     'unit = "autofs.service"\n[[jobs]]\nkey = "auto.backup"\nlabel = "B"\n'
                                     'unit = "backup"\nscope = "user"\n')
        self.assertEqual(watch["services"][0]["key"], "autofs")
        self.assertEqual(config.FOUND_PREFIX, "auto.")

    def test_a_unit_may_have_systemds_escapes_but_never_be_an_option_or_a_pattern(self):
        # systemd writes "-" in a name as \x2d; in TOML that backslash is written twice
        for unit, written in (("my\\x2dapp.service", "my\\\\x2dapp.service"),
                              ("worker@blue.service", "worker@blue.service"),
                              ("dev-disk-by\\x2dlabel-data.mount", "dev-disk-by\\\\x2dlabel-data.mount")):
            _settings, watch = self.load('[[services]]\nkey = "x"\nlabel = "X"\nscope = "user"\nunit = "%s"\n'
                                         % written)
            self.assertEqual(watch["services"][0]["unit"], unit)
        # an option, a pattern, a line end or a null (TOML's own escapes), a path, a shell's signs
        for bad in ("-x.service", "--now", "-", "*.service", "x?.service", "x[ab].service", "a b.service",
                    "x.service\\nnext", "x\\u0000y", "x/y.service", "$(x).service", "x;y", ""):
            self.assertIn("needs unit = a systemd unit name",
                          self.refused('[[services]]\nkey = "x"\nlabel = "X"\nscope = "user"\nunit = "%s"\n' % bad),
                          bad)

    def test_run_on_a_job(self):
        _settings, watch = self.load(self.JOB + "run = true\n")
        self.assertIs(watch["jobs"][0]["run"], True)
        _settings, watch = self.load(self.JOB + "run = false\n")
        self.assertIs(watch["jobs"][0]["run"], False)
        for bad in ('"yes"', "1", "[true]"):
            self.assertIn("run must be true or false", self.refused(self.JOB + "run = %s\n" % bad))
        self.assertIn("unknown key 'run'", self.refused(self.SERVICE + "run = true\n"))     # only jobs run

    def test_discover(self):
        self.assertEqual(self.load("[discover]\n")[1]["discover"], {"never": []})
        _settings, watch = self.load('[discover]\nnever = ["xdg-user-dirs.service", "a@b.service", '
                                     '"xdg-user-dirs.service"]\n')
        self.assertEqual(watch["discover"], {"never": ["xdg-user-dirs.service", "a@b.service"]})
        cases = [
            ('discover = true\n', "[discover] must be a table"),
            ('[discover]\nnevr = []\n', "[discover] has an unknown key 'nevr'"),
            ('[discover]\nnever = "x.service"\n', "never must be a list of at most 64 unit names"),
            ('[discover]\nnever = [%s]\n' % ", ".join('"u%d.service"' % n for n in range(65)), "at most 64"),
            ('[discover]\nnever = ["x.service; reboot"]\n', "not a unit name Nadi can use"),
            ('[discover]\nnever = [7]\n', "not a unit name Nadi can use"),
        ]
        for text, expected in cases:
            self.assertIn(expected, self.refused(text), text)

    def test_the_open_table(self):
        self.assertEqual(self.load("[open]\n")[1]["open"], {"serve": True})       # the table on its own: on
        self.assertEqual(self.load("[open]\nserve = false\n")[1]["open"], {"serve": False})
        self.assertIn("[open] serve must be true or false", self.refused('[open]\nserve = "yes"\n'))
        self.assertIn("[open] has an unknown key 'funnel'", self.refused("[open]\nfunnel = true\n"))
        self.assertIn("[open] must be a table", self.refused('open = "serve"\n'))

    def test_containers(self):
        self.assertEqual(self.load("[containers]\n")[1]["containers"], {"restart": False, "what": {}})
        _settings, watch = self.load('[containers]\nrestart = true\n'
                                     'what = { photo-db = "The photo library\'s  database", "web_1.x" = "Web" }\n')
        self.assertEqual(watch["containers"], {"restart": True, "what": {"photo-db": "The photo library's database",
                                                                          "web_1.x": "Web"}})
        cases = [
            ('containers = []\n', "[containers] must be a table"),
            ('[containers]\nrestart = "yes"\n', "[containers] restart must be true or false"),
            ('[containers]\nrestrat = true\n', "[containers] has an unknown key 'restrat'"),
            ('[containers]\nfile = "/tmp/x.json"\n', "unknown key 'file'"),
            ('[containers]\nwhat = "x"\n', "what must be a table"),
            ('[containers]\nwhat = { "-db" = "x" }\n', "not a container's name"),
            ('[containers]\nwhat = { "a b" = "x" }\n', "not a container's name"),
            ('[containers]\nwhat = { db = 5 }\n', "the line for db must be text"),
            ('[containers]\nwhat = { db = "" }\n', "the line for db must be text"),
            ('[containers]\nwhat = { db = "%s" }\n' % ("x" * 201), "at most 200"),
        ]
        for text, expected in cases:
            self.assertIn(expected, self.refused(text), text)

    def test_rewind(self):
        self.assertEqual(self.load("[rewind]\n")[1]["rewind"], {"keep_days": 7})
        self.assertEqual(self.load("[rewind]\nkeep_days = 1\n")[1]["rewind"], {"keep_days": 1})
        self.assertEqual(self.load("[rewind]\nkeep_days = 30\n")[1]["rewind"], {"keep_days": 30})
        for bad in ("0", "31", "7.5", '"7"', "true"):
            self.assertIn("[rewind] keep_days must be a whole number of days between 1 and 30",
                          self.refused("[rewind]\nkeep_days = %s\n" % bad), bad)
        self.assertIn("[rewind] has an unknown key 'days'", self.refused("[rewind]\ndays = 7\n"))
        self.assertIn("[rewind] must be a table", self.refused("rewind = 7\n"))

    def test_restart_window(self):
        self.assertIsNone(self.load("")[1]["restart_window"])
        self.assertIsNone(config.default_watch()["restart_window"])
        self.assertEqual(self.load("[restart_window]\n")[1]["restart_window"], {
            "minutes": 30, "names": False, "hermes": "~/.hermes", "t3": "~/.t3/userdata", "ignore": []})
        self.assertEqual(self.load('[restart_window]\nminutes = 45\nnames = true\nhermes = "/srv/hermes"\n'
                                   't3 = "~/t3"\nignore = ["backup.timer", "4f1c9a", "backup.timer"]\n')[1]["restart_window"],
                         {"minutes": 45, "names": True, "hermes": "/srv/hermes", "t3": "~/t3",
                          "ignore": ["backup.timer", "4f1c9a"]})
        for bad in ("4", "721", "30.0", "true", '"30"'):
            self.assertIn("[restart_window] minutes must be a whole number between 5 and 720",
                          self.refused("[restart_window]\nminutes = %s\n" % bad), bad)
        self.assertIn("[restart_window] names must be true or false", self.refused("[restart_window]\nnames = 1\n"))
        for bad in ('""', '"hermes"', "5", '"~asha/x"', '"/srv/\\u0007"'):
            self.assertIn("[restart_window] hermes must be a full folder name",
                          self.refused("[restart_window]\nhermes = %s\n" % bad), bad)
        for bad in ('["--all"]', '["a b"]', "[5]", '["*.timer"]'):
            self.assertIn("is not a unit name or a job id", self.refused("[restart_window]\nignore = %s\n" % bad), bad)
        self.assertIn("at most 64", self.refused('[restart_window]\nignore = "backup"\n'))
        self.assertIn("[restart_window] has an unknown key 'hours'", self.refused("[restart_window]\nhours = 1\n"))
        self.assertIn("[restart_window] must be a table", self.refused("restart_window = true\n"))

    def test_logs_and_the_machine_buttons(self):
        _settings, watch = self.load('[actions]\nallow = ["asha@example.com"]\n[actions.logs]\n[actions.machine]\n')
        self.assertEqual(watch["actions"]["logs"], {"lines": 80})
        self.assertEqual(watch["actions"]["machine"], {"upgrade": False, "restart": False})
        _settings, watch = self.load('[actions.logs]\nlines = 200\n[actions.machine]\nupgrade = true\nrestart = true\n')
        self.assertEqual(watch["actions"]["logs"], {"lines": 200})
        self.assertEqual(watch["actions"]["machine"], {"upgrade": True, "restart": True})
        self.assertEqual(watch["actions"]["allow"], [])          # still nobody may press or read
        cases = [
            ('[actions]\nlogs = true\n', "[actions.logs] must be a table"),
            ('[actions.logs]\nlines = 9\n', "[actions.logs] lines must be a number between 10 and 200"),
            ('[actions.logs]\nlines = 201\n', "lines must be a number between 10 and 200"),
            ('[actions.logs]\nlines = "80"\n', "lines must be a number"),
            ('[actions.logs]\nlines = true\n', "lines must be a number"),
            ('[actions.logs]\nfollow = true\n', "[actions.logs] has an unknown key 'follow'"),
            ('[actions]\nmachine = "all"\n', "[actions.machine] must be a table"),
            ('[actions.machine]\nupgrade = "yes"\n', "[actions.machine] upgrade must be true or false"),
            ('[actions.machine]\nrestart = 1\n', "[actions.machine] restart must be true or false"),
            ('[actions.machine]\nreboot = true\n', "[actions.machine] has an unknown key 'reboot'"),
            ('[actions.machine]\ndist_upgrade = true\n', "unknown key 'dist_upgrade'"),
        ]
        for text, expected in cases:
            self.assertIn(expected, self.refused(text), text)

    def test_the_example_files_blocks_pass_once_uncommented(self):
        if not os.path.isfile(EXAMPLE_TOML):
            self.skipTest("nadi.example.toml is not beside the backend here")
        with open(EXAMPLE_TOML, encoding="utf-8") as fh:
            text = fh.read()
        block = text.split("# ---------------------------------------------------------------- new in 1.5")[1]
        block = block.split("\n# ---")[0]
        lines = [line[2:] for line in block.split("\n") if line.startswith("# ")]
        toml = "\n".join(line for line in lines if re.fullmatch(r"\[[a-z._]+\]|[a-z0-9_]+ += .*", line))
        watch = self.load(toml + "\n")[1]
        self.assertEqual(watch["discover"], {"never": ["xdg-user-dirs.service"]})
        self.assertEqual(watch["open"], {"serve": True})
        self.assertEqual(watch["containers"]["restart"], True)
        self.assertEqual(watch["rewind"], {"keep_days": 7})
        self.assertEqual((watch["restart_window"]["minutes"], watch["restart_window"]["names"]), (30, False))
        self.assertEqual(watch["actions"]["logs"], {"lines": 80})
        self.assertEqual(watch["actions"]["machine"], {"upgrade": True, "restart": True})


class ThresholdsTests(FileCase):
    """The `[thresholds]` table: the marks behind the verdict, checked by rules.check_thresholds."""

    DEFAULTS = {"cpu_temp": [80, 90, 97], "ssd_temp": [70, 78, 83], "mem_available": [15, 8, 4],
                "swap_used": [50, 80], "disk_used": [80, 90, 95], "battery_health": 70, "battery_low": 20,
                "disk_days": 14}

    def test_without_the_table_every_mark_is_the_default(self):
        self.assertEqual(config.load({})[1]["thresholds"], self.DEFAULTS)             # no file at all
        self.assertEqual(config.default_watch()["thresholds"], self.DEFAULTS)
        for text in ("", '[server]\nname = "Homelab"\n', FULL, "[thresholds]\n"):
            self.assertEqual(self.load(text)[1]["thresholds"], self.DEFAULTS, text)

    def test_only_the_keys_given_change(self):
        _settings, watch = self.load(
            "[thresholds]\ncpu_temp = [75, 85, 95]      # a small fanless box\ndisk_days = 30\n")
        self.assertEqual(watch["thresholds"], dict(self.DEFAULTS, cpu_temp=[75, 85, 95], disk_days=30))
        _settings, watch = self.load(FULL + "\n[thresholds]\nmem_available = [25.5, 12, 6]\nswap_used = [30, 60]\n"
                                            "battery_low = 35\ndisk_days = 0\n")
        self.assertEqual(watch["thresholds"], dict(self.DEFAULTS, mem_available=[25.5, 12, 6], swap_used=[30, 60],
                                                   battery_low=35, disk_days=0))
        self.assertEqual([d["key"] for d in watch["doors"]], ["ssh", "tailscale"])    # the rest of the file still counts

    def test_one_file_never_changes_the_next(self):
        self.load("[thresholds]\ndisk_used = [50, 60, 70]\n")
        self.assertEqual(self.load("")[1]["thresholds"], self.DEFAULTS)
        watch = config.default_watch()
        watch["thresholds"]["cpu_temp"].append(200)
        self.assertEqual(config.default_watch()["thresholds"], self.DEFAULTS)

    def test_a_wrong_mark_stops_nadi_and_names_the_key(self):
        cases = [
            ('thresholds = "strict"\n', "[thresholds] must be a table"),
            ("[[thresholds]]\ncpu_temp = [80, 90, 97]\n", "[thresholds] must be a table"),
            ("[thresholds]\ncpu_tmp = [80, 90, 97]\n", "[thresholds] has an unknown key 'cpu_tmp'"),
            ("[thresholds]\ncpu_temp = 90\n", "[thresholds] cpu_temp must be a list of three numbers"),
            ("[thresholds]\ncpu_temp = [80, 90]\n", "[thresholds] cpu_temp must be a list of three numbers"),
            ('[thresholds]\ncpu_temp = ["80", "90", "97"]\n', "[thresholds] cpu_temp must be a list of three numbers"),
            ("[thresholds]\ncpu_temp = [80, 90, nan]\n", "[thresholds] cpu_temp must be a list of three numbers"),
            ("[thresholds]\ncpu_temp = [97, 90, 80]\n", "[thresholds] cpu_temp must be rising"),
            ("[thresholds]\ncpu_temp = [80, 90, 200]\n", "[thresholds] cpu_temp has 200, which is outside 0 to 150"),
            ("[thresholds]\nssd_temp = [70, 70, 83]\n", "[thresholds] ssd_temp must be rising"),
            ("[thresholds]\nmem_available = [4, 8, 15]\n", "[thresholds] mem_available must be falling"),
            ("[thresholds]\nmem_available = [120, 8, 4]\n", "[thresholds] mem_available has 120, which is outside 0 to 100"),
            ("[thresholds]\nswap_used = [50, 80, 90]\n", "[thresholds] swap_used must be a list of two numbers"),
            ("[thresholds]\ndisk_used = [80, 90, 101]\n", "[thresholds] disk_used has 101, which is outside 0 to 100"),
            ("[thresholds]\nbattery_health = 0\n", "[thresholds] battery_health must be a number between 1 and 100"),
            ("[thresholds]\nbattery_low = 150\n", "[thresholds] battery_low must be a number between 1 and 100"),
            ("[thresholds]\nbattery_low = true\n", "[thresholds] battery_low must be a number between 1 and 100"),
            ("[thresholds]\ndisk_days = -1\n", "[thresholds] disk_days must be a number of days, 0 or more"),
            ("[thresholds]\ndisk_days = inf\n", "[thresholds] disk_days must be a number of days, 0 or more"),
            ('[thresholds]\ndisk_days = "14"\n', "[thresholds] disk_days must be a number of days, 0 or more"),
        ]
        for text, expected in cases:
            self.assertIn(expected, self.refused(text), text)      # refused() also checks the file is named

    def test_the_example_file_spells_out_the_defaults(self):
        if not os.path.isfile(EXAMPLE_TOML):
            self.skipTest("nadi.example.toml is not beside the backend here")
        self.assertEqual(config.load({"NADI_CONFIG": EXAMPLE_TOML})[1]["thresholds"], self.DEFAULTS)
        with open(EXAMPLE_TOML, encoding="utf-8") as fh:
            written = [line.split("=")[0].strip() for line in fh.read().split("[thresholds]")[1].split("\n# ---")[0]
                       .split("\n") if "=" in line]
        self.assertEqual(written, list(self.DEFAULTS))             # every key is shown, none is misspelt


class AlertsTests(FileCase):
    """The `[alerts]` table. It is checked by alerts.check_settings; these go through the file, as Nadi does."""

    TELEGRAM = '[[alerts.to]]\nkind = "telegram"\ntoken_file = "~/.config/nadi/telegram.token"\n'
    NTFY = '[[alerts.to]]\nkind = "ntfy"\n'

    def test_off_without_the_table_and_without_a_target(self):
        for text in ("", "[alerts]\n", '[alerts]\nmin_level = "crit"\n', "[alerts]\nto = []\n"):
            _settings, watch = self.load(text)
            self.assertEqual(watch["alerts"]["to"], [], text)
        self.assertEqual(self.load("")[1]["alerts"],
                         {"min_level": "warn", "recoveries": True, "restarts": True, "link": None, "to": []})
        self.assertEqual(config.load({})[1]["alerts"]["to"], [])            # no settings file at all
        watch = self.load("")[1]
        watch["alerts"]["to"].append("x")                                   # a caller's changes never reach the defaults
        self.assertEqual(self.load("")[1]["alerts"]["to"], [])

    def test_a_full_table(self):
        _settings, watch = self.load(
            '[alerts]\nmin_level = "watch"\nrecoveries = false\nrestarts = false\n'
            'link = " https://homelab.example.ts.net:10443 "\n'
            + self.TELEGRAM + 'chat_file = "~/.config/nadi/telegram.chat"\n'
            + self.TELEGRAM + 'chat = -100123456\n'
            + self.TELEGRAM + 'chat = "@mychannel"\n'
            + self.NTFY + 'url = "https://ntfy.sh/a-long-name-nobody-guesses"\n'
            + self.NTFY + 'url = "https://push.example:8443/ntfy/my_topic"\ntoken_file = "/etc/nadi/ntfy.token"\n')
        self.assertEqual(watch["alerts"], {
            "min_level": "watch", "recoveries": False, "restarts": False,
            "link": "https://homelab.example.ts.net:10443",
            "to": [
                {"kind": "telegram", "token_file": "~/.config/nadi/telegram.token", "chat": None,
                 "chat_file": "~/.config/nadi/telegram.chat"},
                {"kind": "telegram", "token_file": "~/.config/nadi/telegram.token", "chat": "-100123456",
                 "chat_file": None},
                {"kind": "telegram", "token_file": "~/.config/nadi/telegram.token", "chat": "@mychannel",
                 "chat_file": None},
                {"kind": "ntfy", "url": "https://ntfy.sh/a-long-name-nobody-guesses", "token_file": None},
                {"kind": "ntfy", "url": "https://push.example:8443/ntfy/my_topic", "token_file": "/etc/nadi/ntfy.token"},
            ]})
        # A plain http link is fine: that is how Nadi is reached without Tailscale Serve.
        self.assertEqual(self.load('[alerts]\nlink = "http://100.64.0.10:10800"\n')[1]["alerts"]["link"],
                         "http://100.64.0.10:10800")

    def test_the_secret_files_are_not_looked_for_when_the_file_is_checked(self):
        # The deploy checks the settings on another computer, and a chat file may be made later.
        _settings, watch = self.load(self.TELEGRAM.replace("~/.config/nadi", "/not/there") + 'chat_file = "/not/there"\n')
        self.assertEqual(watch["alerts"]["to"][0]["token_file"], "/not/there/telegram.token")

    def test_a_typo_never_turns_into_no_alerts(self):
        telegram, ntfy = self.TELEGRAM, self.NTFY
        cases = [
            ('alerts = "on"\n', "[alerts] must be a table"),
            ('[alerts]\nminimum = "warn"\n', "[alerts] has an unknown key 'minimum'"),
            ('[alerts]\nmin_level = "warning"\n', 'min_level must be "watch", "warn" or "crit", not \'warning\''),
            ('[alerts]\nmin_level = "ok"\n', "min_level must be"),
            ('[alerts]\nmin_level = 2\n', "min_level must be"),
            ('[alerts]\nmin_level = ["warn"]\n', "min_level must be"),
            ('[alerts]\nrecoveries = "yes"\n', "recoveries must be true or false"),
            ('[alerts]\nrestarts = 1\n', "restarts must be true or false"),
            ('[alerts]\nlink = "homelab.example.ts.net"\n', "link must be an http or https address"),
            ('[alerts]\nlink = "ftp://homelab.example"\n', "link must be an http or https address"),
            ('[alerts]\nlink = "https://"\n', "link must be an http or https address"),
            ('[alerts]\nlink = "https://homelab.example:port"\n', "link must be an http or https address"),
            ('[alerts]\nlink = "https://homelab.example/a b"\n', "link must be an http or https address"),
            ('[alerts]\nlink = 10443\n', "link must be an http or https address"),
            ('[alerts]\nlink = "https://you:pw@homelab.example"\n', "must not hold a name or a password"),
            ('[alerts]\nto = "telegram"\n', "to must be a list of [[alerts.to]] entries"),
            ('[alerts]\nto = ["telegram"]\n', "[[alerts.to]] entry 1 must be a table"),
            ('[[alerts.to]]\ntoken_file = "x"\n', 'kind must be "telegram" or "ntfy", not None'),
            ('[[alerts.to]]\nkind = "email"\n', 'kind must be "telegram" or "ntfy", not \'email\''),
            ('[[alerts.to]]\nkind = ["ntfy"]\n', "kind must be"),
            ('[[alerts.to]]\nkind = "telegram"\nchat = 1\n', "needs token_file"),
            (telegram, "needs chat = a chat id, or chat_file"),
            (telegram + 'chat = 1\nchat_file = "x"\n', "give chat or chat_file, not both"),
            (telegram + 'chat = "my chat"\n', "chat must be a chat id"),
            (telegram + 'chat = true\n', "chat must be a chat id"),
            (telegram + 'chat = 1.5\n', "chat must be a chat id"),
            (telegram + 'chat_file = ""\n', "chat_file must be the path of a file"),
            (telegram + 'chat_file = 5\n', "chat_file must be the path of a file"),
            (telegram.replace('"~/.config/nadi/telegram.token"', "7") + "chat = 1\n", "token_file must be the path"),
            (telegram + 'chat = 1\nurl = "https://ntfy.sh/x"\n', 'url is only for kind = "ntfy"'),
            (telegram + 'chat = 1\nchatt = 2\n', "unknown key 'chatt'"),
            (telegram + 'chat = 1\ntoken = "abc"\n', "a secret never goes in the settings file"),
            (telegram.replace("~/.config/nadi/telegram.token", "123456:made-up-token-for-the-tests-0000") + "chat = 1\n",
             "The token itself never goes in the settings file"),
            (ntfy, "needs url = the topic address"),
            (ntfy + 'url = "http://ntfy.sh/my-topic"\n', "needs url = the topic address"),
            (ntfy + 'url = "ntfy.sh/my-topic"\n', "needs url = the topic address"),
            (ntfy + 'url = 5\n', "needs url = the topic address"),
            (ntfy + 'url = "https://ntfy.sh/"\n', "url must end in the topic name"),
            (ntfy + 'url = "https://ntfy.sh"\n', "url must end in the topic name"),
            (ntfy + 'url = "https://ntfy.sh/my.topic"\n', "url must end in the topic name"),
            (ntfy + 'url = "https://ntfy.sh/my-topic?auth=abc"\n', "url must end in the topic name"),
            (ntfy + 'url = "https://ntfy.sh/%s"\n' % ("x" * 65), "url must end in the topic name"),
            (ntfy + 'url = "https://you:pw@ntfy.sh/my-topic"\n', "must not hold a name or a password"),
            (ntfy + 'url = "https://ntfy.sh/my-topic"\nchat = 1\n', 'chat is only for kind = "telegram"'),
            (ntfy + 'url = "https://ntfy.sh/my-topic"\nchat_file = "x"\n', 'chat_file is only for kind = "telegram"'),
            (ntfy + 'url = "https://ntfy.sh/my-topic"\ntoken_file = ""\n', "token_file must be the path"),
            (ntfy + 'url = "https://ntfy.sh/my-topic"\ntoken_file = "tk_abcdefghijklmnopqrstuvwxyz012"\n',
             "The token itself never goes in the settings file"),
            (ntfy + 'url = "https://ntfy.sh/my-topic"\npassword = "abc"\n', "a secret never goes in the settings file"),
        ]
        for text, expected in cases:
            message = self.refused(text)
            self.assertIn(expected, message, text)
            self.assertNotIn("\u2014", message)

    def test_the_message_points_at_the_entry(self):
        message = self.refused(self.TELEGRAM + "chat = 1\n" + self.NTFY + 'url = "https://ntfy.sh/"\n')
        self.assertIn('[[alerts.to]] entry 2 ("ntfy")', message)

    def test_the_example_files_alerts_block_passes_once_uncommented(self):
        if not os.path.isfile(EXAMPLE_TOML):
            self.skipTest("nadi.example.toml is not beside the backend here")
        with open(EXAMPLE_TOML, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
        start = lines.index("# [alerts]")
        block = []
        for line in lines[start:]:                          # up to the blank line that ends the commented block
            if not line.startswith("#"):
                break
            block.append(line[2:])
        alerts = self.load("\n".join(block) + "\n")[1]["alerts"]
        self.assertEqual([t["kind"] for t in alerts["to"]], ["telegram", "ntfy"])
        self.assertEqual(alerts["link"], "https://homelab.example.ts.net:10443")


class ExampleFileTests(unittest.TestCase):
    """nadi.example.toml is what a new user copies: it must load, and must name no real server."""

    def setUp(self):
        if not os.path.isfile(EXAMPLE_TOML):
            self.skipTest("nadi.example.toml is not beside the backend here")

    def test_it_loads_as_it_is(self):
        settings, watch = config.load({"NADI_CONFIG": EXAMPLE_TOML})
        self.assertEqual(settings.bind, ["127.0.0.1", "100.64.0.10"])
        self.assertEqual(settings.port, 10800)
        self.assertEqual(settings.name, "Homelab")
        self.assertEqual(settings.hosts, {"127.0.0.1", "localhost", "100.64.0.10", "homelab", "homelab.example.ts.net"})
        self.assertEqual([s["label"] for s in watch["services"]], [
            "Media server", "Photo library", "Notes sync", "Home automation", "Docker", "Tailscale", "Firewall",
            "Auto updates"])
        self.assertEqual(sorted(set(s["scope"] for s in watch["services"])), ["probe", "system", "user"])
        self.assertEqual([d["check"] for d in watch["doors"]], ["port", "port", "tailscale", "lan"])
        self.assertEqual(watch["shares"], [])               # its example is a comment: off until you want it
        self.assertEqual([j["label"] for j in watch["jobs"]], [
            "Nightly backup", "Off-site copy", "Backup check", "Security updates"])
        self.assertEqual([j["key"] for j in watch["jobs"] if j.get("max_age_h")], ["backup"])
        self.assertEqual(watch["folders"], config.DEFAULT_WATCH["folders"])
        self.assertEqual(watch["ping"], config.DEFAULT_WATCH["ping"])

    def test_its_share_example_loads_once_the_marks_are_taken_off(self):
        with open(EXAMPLE_TOML, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
        start = lines.index("# [[shares]]")
        block = [line[2:] for line in lines[start:lines.index("", start)]]
        shares = config.check_watch(config.tomllib.loads("\n".join(block)))["shares"]
        self.assertEqual([config.share_links(s) for s in shares], [
            {"computer": "smb://sam@homeserver.example.ts.net/Photos", "phone": "smb://100.101.102.103"}])

    def test_its_deploy_table(self):
        deploy = config.read_file(EXAMPLE_TOML)["deploy"]
        self.assertEqual(deploy, {"ssh_host": "homelab", "check": "100.64.0.10", "name": "homelab.example.ts.net",
                                  "closed": ["192.168.1.20"]})


class StartTests(FileCase):
    """`python3 -m nadi` itself: a wrong settings file must stop it before it listens anywhere."""

    def start(self, text):
        env = {"PATH": os.environ.get("PATH", ""), "NADI_CONFIG": self.write(text),
               "NADI_DATA": os.path.join(self.tmp, "data"), "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([sys.executable, "-m", "nadi"], cwd=os.path.dirname(HERE), env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)

    def test_a_wrong_file_stops_the_start(self):
        done = self.start('[server]\nbind = ["0.0.0.0"]\n')
        self.assertEqual(done.returncode, 2)
        err = done.stderr.decode()
        self.assertIn("can't start", err)
        self.assertIn(self.path, err)
        self.assertIn("every network", err)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("listening", err)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "data")))     # stopped before it wrote anything


if __name__ == "__main__":
    unittest.main()
