import os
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
            (door + 'check = "port"\n', "needs port"),
            (door + 'check = "port"\nport = "22"\n', "needs port"),
            (door + 'check = "port"\nport = true\n', "needs port"),
            (door + 'check = "ping"\n', "check must be"),
            (door + 'check = "lan"\nport = 22\n', "only for check"),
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
        self.assertEqual([j["label"] for j in watch["jobs"]], [
            "Nightly backup", "Off-site copy", "Backup check", "Security updates"])
        self.assertEqual([j["key"] for j in watch["jobs"] if j.get("max_age_h")], ["backup"])
        self.assertEqual(watch["folders"], config.DEFAULT_WATCH["folders"])
        self.assertEqual(watch["ping"], config.DEFAULT_WATCH["ping"])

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
