"""deploy.sh: how it reads the settings file, and what it says about the https address and
the alert files.

Nothing here reaches a server. The small Python program inside deploy.sh is run on files
made for the test. The shell functions are run with `curl` and the ssh step replaced:
"the server" is a folder made for the test, and `tailscale` is a stand-in that prints a
fixture.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from helpers import EXAMPLE_TOML, REPO

DEPLOY_SH = os.path.join(REPO, "deploy.sh")
BACKEND = os.path.join(REPO, "backend")

BASE = """
[server]
bind  = ["127.0.0.1", "100.64.0.10"]
port  = 10800
hosts = ["homelab", "homelab.example.ts.net"]

[deploy]
ssh_host = "homelab"
"""

ALERTS = """
[alerts]
min_level = "warn"

[[alerts.to]]
kind = "telegram"
token_file = "~/.config/nadi/telegram.token"
chat_file = "~/.config/nadi/telegram.chat"

[[alerts.to]]
kind = "ntfy"
url = "https://ntfy.sh/a-long-name-nobody-guesses"
"""

SERVE_COMMAND = "sudo tailscale serve --bg --https=10443 http://127.0.0.1:10800"


def script_text():
    with open(DEPLOY_SH, encoding="utf-8") as fh:
        return fh.read()


class DeployCase(unittest.TestCase):
    def setUp(self):
        if not os.path.isfile(DEPLOY_SH):
            self.skipTest("deploy.sh is not beside the backend here")
        self.tmp = tempfile.mkdtemp(prefix="nadi-deploy-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write(self, text, name="nadi.toml"):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path


class SettingsTests(DeployCase):
    """The Python program inside deploy.sh that turns the settings file into NAME=value lines."""

    def setUp(self):
        super().setUp()
        found = re.search(r"SETTINGS_PY <<'PY' \|\| true\n(.*?)\nPY\n", script_text(), re.S)
        self.assertIsNotNone(found, "the settings program was not found in deploy.sh")
        self.program = found.group(1)

    def read(self, path):
        done = subprocess.run([sys.executable, "-c", self.program, path, BACKEND],
                              capture_output=True, text=True, timeout=30)
        values = {}
        for line in done.stdout.splitlines():
            key, _, value = line.partition("=")
            values.setdefault(key, []).append(value)
        return done.returncode, values, done.stderr

    def accepted(self, text):
        code, values, err = self.read(self.write(text))
        self.assertEqual(code, 0, err)
        return values

    def refused(self, text):
        code, values, err = self.read(self.write(text))
        self.assertNotEqual(code, 0, "this file should have been refused:\n" + text)
        self.assertEqual(values, {}, "a refused file must print no values")
        return err

    def test_the_example_file_has_no_https_address(self):
        if not os.path.isfile(EXAMPLE_TOML):
            self.skipTest("nadi.example.toml is not beside the backend here")
        code, values, err = self.read(EXAMPLE_TOML)
        self.assertEqual(code, 0, err)
        self.assertEqual(values["SSH_HOST"], ["homelab"])
        self.assertEqual(values["PORT"], ["10800"])
        self.assertEqual(values["CHECK"], ["100.64.0.10"])
        self.assertEqual(values["HTTPS"], [""])
        self.assertEqual(values["HTTPS_HOST"], [""])
        self.assertNotIn("ALERT_FILE", values)

    def test_an_https_address_is_read_and_tidied(self):
        values = self.accepted(BASE + 'https = "https://homelab.example.ts.net:10443"\n')
        self.assertEqual(values["HTTPS"], ["https://homelab.example.ts.net:10443"])
        self.assertEqual(values["HTTPS_HOST"], ["homelab.example.ts.net"])
        self.assertEqual(values["HTTPS_PORT"], ["10443"])
        values = self.accepted(BASE + 'https = " https://Homelab.Example.ts.net.:10443/ "\n')
        self.assertEqual(values["HTTPS"], ["https://homelab.example.ts.net:10443"])

    def test_without_a_port_it_is_443(self):
        values = self.accepted(BASE + 'https = "https://homelab.example.ts.net"\n')
        self.assertEqual(values["HTTPS"], ["https://homelab.example.ts.net"])
        self.assertEqual(values["HTTPS_PORT"], ["443"])

    def test_only_https_a_name_and_a_port_get_through(self):
        for value in ('"http://homelab.example.ts.net:10443"',           # not https
                      '"homelab.example.ts.net:10443"',                  # no scheme
                      '"https://homelab.example.ts.net:10443/page"',     # a path
                      '"https://homelab.example.ts.net:10443/?a=b"',     # a query
                      '"https://you@homelab.example.ts.net"',            # a login
                      '"https://homelab.example.ts.net:10443;reboot"',   # a second command
                      '"https://homelab.example.ts.net$(reboot)"',
                      '"https://homelab.example.ts.net`reboot`"',
                      '"https://homelab.example.ts.net:10443 -o /tmp/x"',
                      '"https://homelab.example.ts.net:10443\\nHTTPS=x"',  # a second line
                      '"https://-homelab.example.ts.net"',               # would read as an option
                      '"https://homelab..example.ts.net"',
                      '"https://homelab.example.ts.net:0"',
                      '"https://homelab.example.ts.net:70000"',
                      '"https://[fd7a::10]:10443"',
                      "10443", '["https://homelab.example.ts.net"]'):
            message = self.refused(BASE + "https = %s\n" % value)
            self.assertIn("[deploy] https", message, value)

    def test_an_address_in_place_of_the_name_is_refused_with_the_reason(self):
        message = self.refused(BASE + 'https = "https://100.64.0.10:10443"\n')
        self.assertIn("not its address", message)
        self.assertIn("certificate", message)

    def test_the_name_must_be_one_nadi_answers_to(self):
        message = self.refused(BASE + 'https = "https://other.example.ts.net:10443"\n')
        self.assertIn("other.example.ts.net", message)
        self.assertIn("[server] hosts does not list it", message)

    def test_serve_needs_a_port_of_its_own(self):
        message = self.refused(BASE + 'https = "https://homelab.example.ts.net:10800"\n')
        self.assertIn("port of its own", message)

    def test_an_unknown_deploy_key_is_still_refused(self):
        self.assertIn("unknown key 'htps'", self.refused(BASE + 'htps = "https://homelab.example.ts.net"\n'))

    def test_the_alert_files_are_named_once_each(self):
        twice = ALERTS + '\n[[alerts.to]]\nkind = "telegram"\ntoken_file = "~/.config/nadi/telegram.token"\n' \
                         'chat = "123456789"\n'
        values = self.accepted(BASE + twice)
        self.assertEqual(values["ALERT_FILE"], ["token:~/.config/nadi/telegram.token",
                                                "chat:~/.config/nadi/telegram.chat"])

    def test_no_alerts_no_alert_files(self):
        self.assertNotIn("ALERT_FILE", self.accepted(BASE))
        only_ntfy = '\n[[alerts.to]]\nkind = "ntfy"\nurl = "https://ntfy.sh/a-long-name-nobody-guesses"\n'
        self.assertNotIn("ALERT_FILE", self.accepted(BASE + only_ntfy))


@unittest.skipUnless(shutil.which("bash"), "these tests run deploy.sh's shell functions and need bash")
class ShellCase(DeployCase):
    """Runs functions of deploy.sh with the outside world replaced.

    `curl` answers what the test tells it to. `on_server` runs its script here, with a
    made-up home folder and a PATH that holds only stand-ins, so no real ssh, tailscale or
    server is ever touched.
    """

    STUBS = r"""
sleep() { :; }
curl() {
  local url="" n=0
  for url in "$@"; do :; done                         # the address is the last argument
  n="$(cat "$FAKE/calls")"; n=$((n+1)); echo "$n" > "$FAKE/calls"
  case "$url" in
    */sw.js) cat "$FAKE/sw" 2>/dev/null || return 22 ;;
    */api/me) cat "$FAKE/me" 2>/dev/null || return 22 ;;
    http://192.168.*) printf '000'; return 7 ;;       # a [deploy] closed address: refused
    http://*) printf '{"ok": true, "ts": 1.0}\n' ;;
    *)
      if [ "$n" -ge "${GOOD_FROM:-1}" ]; then printf '{"ok": true, "ts": 1.0}\n200'; return 0; fi
      printf '%s\n%s' "${BAD_BODY:-}" "${BAD_CODE:-000}"; return "${BAD_RC:-7}" ;;
  esac
}
on_server() {
  local script="$1"; shift
  printf '%s\n' "$script" | PATH="$FAKE/bin" HOME="$FAKE/home" "$BASH" -s -- "$@"
}
"""

    def setUp(self):
        super().setUp()
        self.fake = os.path.join(self.tmp, "fake")
        self.bin = os.path.join(self.fake, "bin")
        self.home = os.path.join(self.fake, "home")
        for folder in (self.bin, self.home, os.path.join(self.fake, "here", "web")):
            os.makedirs(folder)
        with open(os.path.join(self.fake, "calls"), "w") as fh:
            fh.write("0\n")
        # What "the server" has on its PATH: python3, cat, and a stat that knows `-c %a`
        # (the macOS one does not, and the server is always Linux).
        self.program("python3", '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
        os.symlink(shutil.which("cat"), os.path.join(self.bin, "cat"))
        self.program("stat", "#!/bin/sh\nfor last in \"$@\"; do :; done\n"
                             "exec \"%s\" -c 'import os, sys; print(\"%%o\" %% (os.stat(sys.argv[1]).st_mode & 0o7777))' "
                             "\"$last\"\n" % sys.executable)

    def program(self, name, text):
        path = os.path.join(self.bin, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o755)

    def serve(self, conf):
        """Put a stand-in `tailscale` on the server that answers `serve status --json` with `conf`
        (text is printed as it is; None makes the program fail, as a stopped Tailscale does)."""
        if conf is None:
            self.program("tailscale", "#!/bin/sh\necho 'tailscale is stopped' >&2\nexit 1\n")
            return
        text = conf if isinstance(conf, str) else json.dumps(conf)
        with open(os.path.join(self.fake, "serve.json"), "w", encoding="utf-8") as fh:
            fh.write(text)
        self.program("tailscale", '#!/bin/sh\n[ "$1 $2 $3" = "serve status --json" ] || exit 2\n'
                                  'exec cat "%s"\n' % os.path.join(self.fake, "serve.json"))

    def run_shell(self, body, settings=BASE, expect=0, **env):
        config = self.write(settings)
        # HERE moves to a made-up folder once the settings are read (reading them needs the real backend).
        script = ('source "%s"\n%s\nCONFIG="%s"\nload_settings\nHERE="$FAKE/here"\n%s\n'
                  'echo "FAILED=$FAILED HTTPS_FAILED=$HTTPS_FAILED EXPOSED=$EXPOSED"\n'
                  % (DEPLOY_SH, self.STUBS, config, body))
        full_env = dict(os.environ, FAKE=self.fake, **{k: str(v) for k, v in env.items()})
        full_env.pop("NADI_SSH_HOST", None)
        full_env.pop("NADI_CONFIG_FILE", None)
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, env=full_env)
        self.assertEqual(done.returncode, expect, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def calls(self):
        with open(os.path.join(self.fake, "calls")) as fh:
            return int(fh.read())


WITH_HTTPS = BASE + 'https = "https://homelab.example.ts.net:10443"\n'
NADI_SERVED = {
    "TCP": {"10443": {"HTTPS": True}},
    "Web": {"homelab.example.ts.net:10443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:10800"}}}},
}


class HttpsCheckTests(ShellCase):
    def test_without_the_key_it_says_what_it_skipped(self):
        out = self.run_shell("check_https 5")
        self.assertIn("no [deploy] https address", out)
        self.assertIn("FAILED=0 HTTPS_FAILED=0", out)
        self.assertEqual(self.calls(), 0)

    def test_a_healthy_answer(self):
        self.serve(NADI_SERVED)
        out = self.run_shell("check_https 5", WITH_HTTPS)
        self.assertIn("answers over https from this computer (https://homelab.example.ts.net:10443)", out)
        self.assertIn("FAILED=0 HTTPS_FAILED=0", out)
        self.assertNotIn("sudo", out)

    def test_the_service_worker_is_looked_for_when_the_page_has_one(self):
        self.serve(NADI_SERVED)
        with open(os.path.join(self.fake, "here", "web", "sw.js"), "w") as fh:
            fh.write("// the worker\n")
        out = self.run_shell("check_https 5", WITH_HTTPS)
        self.assertIn("service worker did not come", out)
        self.assertIn("FAILED=1 HTTPS_FAILED=1", out)
        with open(os.path.join(self.fake, "sw"), "w") as fh:
            fh.write('const NADI_BUILD = "3fa1c09d2be47a10";\n')
        out = self.run_shell("check_https 5", WITH_HTTPS)
        self.assertIn("service worker is served there", out)
        self.assertIn("FAILED=0 HTTPS_FAILED=0", out)

    def test_serve_not_set_up_prints_the_one_command_and_does_not_wait(self):
        self.serve({})
        out = self.run_shell("check_https 5", WITH_HTTPS, GOOD_FROM=99)
        self.assertIn("no healthy answer over https", out)
        self.assertIn("Tailscale Serve is not set up for port 10443", out)
        self.assertIn("  " + SERVE_COMMAND + "\n", out)
        self.assertIn("needs sudo that one time", out)
        self.assertIn("survives restarts", out)
        self.assertIn("never runs", out)
        self.assertIn("FAILED=1 HTTPS_FAILED=1", out)
        self.assertEqual(self.calls(), 1)                   # nothing to wait for: it was asked once

    def test_no_serve_config_at_all_reads_as_not_set_up(self):
        self.serve("null\n")
        self.assertIn("is not set up for port 10443", self.run_shell("check_https 2", WITH_HTTPS, GOOD_FROM=99))

    def test_set_up_but_silent_is_tried_again_and_explained(self):
        self.serve(NADI_SERVED)
        out = self.run_shell("check_https 5", WITH_HTTPS, GOOD_FROM=99, BAD_RC=28)
        self.assertIn("Tailscale Serve is set up for it on the server, but it does not answer here.", out)
        self.assertIn("same tailnet", out)
        self.assertNotIn(SERVE_COMMAND, out)
        self.assertIn("FAILED=1 HTTPS_FAILED=1", out)
        self.assertEqual(self.calls(), 5)

    def test_set_up_and_answering_on_a_later_try(self):
        self.serve(NADI_SERVED)
        out = self.run_shell("check_https 5", WITH_HTTPS, GOOD_FROM=3, BAD_RC=60)
        self.assertIn("answers over https", out)
        self.assertIn("FAILED=0 HTTPS_FAILED=0", out)
        self.assertEqual(self.calls(), 3)

    def test_each_way_of_not_answering_gets_its_own_sentence(self):
        self.serve(NADI_SERVED)
        for env, expected in (({"BAD_RC": 6}, "could not look up the name homelab.example.ts.net"),
                              ({"BAD_RC": 60}, "certificate was not accepted"),
                              ({"BAD_RC": 0, "BAD_CODE": 403}, "Nadi refused the name"),
                              ({"BAD_RC": 0, "BAD_CODE": 502}, "Nadi did not answer Serve at 127.0.0.1:10800"),
                              ({"BAD_RC": 0, "BAD_CODE": 200, "BAD_BODY": '{"ok": false}'}, "not a healthy one"),
                              ({"BAD_RC": 56}, "exit code 56")):
            out = self.run_shell("check_https 1", WITH_HTTPS, GOOD_FROM=99, **env)
            self.assertIn(expected, out, env)

    def test_a_port_that_serves_something_else(self):
        self.serve({"TCP": {"10443": {"HTTPS": True}},
                    "Web": {"homelab.example.ts.net:10443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}})
        out = self.run_shell("check_https 5", WITH_HTTPS, GOOD_FROM=99)
        self.assertIn("already uses port 10443", out)
        self.assertIn("homelab.example.ts.net:10443 goes to http://127.0.0.1:3000", out)
        self.assertIn("choose another port", out)
        self.assertEqual(self.calls(), 1)
        self.serve({"TCP": {"10443": {"TCPForward": "127.0.0.1:5432"}}})
        self.assertIn("for something else", self.run_shell("check_https 5", WITH_HTTPS, GOOD_FROM=99))

    def test_serve_under_another_name_is_not_ours(self):
        self.serve({"Web": {"other.example.ts.net:10443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:10800"}}}}})
        out = self.run_shell("check_https 5", WITH_HTTPS, GOOD_FROM=99)
        self.assertIn("other.example.ts.net:10443 goes to http://127.0.0.1:10800", out)

    def test_a_serve_running_in_a_terminal_counts(self):
        self.serve({"Foreground": {"abc": NADI_SERVED}})
        out = self.run_shell("check_https 2", WITH_HTTPS, GOOD_FROM=99)
        self.assertIn("is set up for it", out)

    def test_no_tailscale_on_the_server(self):
        out = self.run_shell("check_https 5", WITH_HTTPS, GOOD_FROM=99)     # no stand-in was put there
        self.assertIn("There is no tailscale program on the server", out)
        self.assertEqual(self.calls(), 1)

    def test_tailscale_that_gives_no_answer(self):
        for conf in (None, "this is not JSON", "[1, 2]"):
            self.serve(conf)
            out = self.run_shell("check_https 5", WITH_HTTPS, GOOD_FROM=99)
            self.assertIn("gave nothing readable", out, conf)
            self.assertIn(SERVE_COMMAND, out, conf)
            self.assertIn("never runs sudo", out, conf)

    def test_funnel_to_nadi_is_a_failure_even_when_it_answers(self):
        self.serve({"TCP": {"443": {"HTTPS": True}},
                    "Web": {"homelab.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:10800"}}}},
                    "AllowFunnel": {"homelab.example.ts.net:443": True}})
        out = self.run_shell("check_https 5", BASE + 'https = "https://homelab.example.ts.net"\n')
        self.assertIn("answers over https", out)
        self.assertIn("Tailscale Funnel is on for homelab.example.ts.net:443", out)
        self.assertIn("sudo tailscale funnel --https=443 off", out)
        self.assertIn("FAILED=1 HTTPS_FAILED=1", out)

    def test_funnel_to_something_else_is_none_of_our_business(self):
        conf = dict(NADI_SERVED)
        conf["Web"] = dict(conf["Web"])
        conf["Web"]["homelab.example.ts.net:443"] = {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}
        conf["AllowFunnel"] = {"homelab.example.ts.net:443": True, "homelab.example.ts.net:10443": False}
        self.serve(conf)
        out = self.run_shell("check_https 5", WITH_HTTPS)
        self.assertNotIn("Funnel", out)
        self.assertIn("FAILED=0 HTTPS_FAILED=0", out)

    def test_the_setup_command_uses_the_settings_ports(self):
        self.serve({})
        settings = BASE.replace("port  = 10800", "port  = 10801") + 'https = "https://homelab.example.ts.net:8443"\n'
        out = self.run_shell("check_https 1", settings, GOOD_FROM=99)
        self.assertIn("sudo tailscale serve --bg --https=8443 http://127.0.0.1:10801", out)


class ButtonCheckTests(ShellCase):
    """The agent button and the https address: remarks that never fail a deploy."""

    BUTTON = ('[actions]\nallow = ["you@example.com"]\n%s'
              '[actions.agent]\ncommand = "/home/you/.local/bin/t3"\nproject = "/home/you/projects/server-care"\n')

    def me(self, text):
        with open(os.path.join(self.fake, "me"), "w") as fh:
            fh.write(text)

    def test_without_a_button_nothing_is_said_or_asked(self):
        for settings in (WITH_HTTPS, WITH_HTTPS + '[actions]\nallow = ["you@example.com"]\nserve = true\n'):
            out = self.run_shell("check_button", settings)
            self.assertEqual(out.strip(), "FAILED=0 HTTPS_FAILED=0 EXPOSED=0")
        self.assertEqual(self.calls(), 0)

    def test_a_button_at_an_https_address_needs_serve_said_in_the_settings(self):
        out = self.run_shell("check_button", WITH_HTTPS + self.BUTTON % "")
        self.assertIn("the agent button will not show at the https address", out)
        self.assertIn("serve = true", out)
        self.assertIn("FAILED=0 HTTPS_FAILED=0", out)
        self.assertEqual(self.calls(), 0)
        out = self.run_shell("check_button", BASE + self.BUTTON % "serve = true\n")
        self.assertIn("there is no [deploy] https address to test it at", out)
        out = self.run_shell("check_button", BASE + self.BUTTON % "")          # the plain address only: fine
        self.assertEqual(out.strip(), "FAILED=0 HTTPS_FAILED=0 EXPOSED=0")

    def test_it_says_whether_the_button_knows_this_computer(self):
        settings = WITH_HTTPS + self.BUTTON % "serve = true\n"
        answers = (('{"can_act":true,"name":"Asha","device":null,"why":null}', "it may ask an agent"),
                   ('{"can_act":false,"name":"Guest","device":null,"why":"not-allowed"}', "is not in [actions] allow"),
                   ('{"can_act":false,"name":null,"device":null,"why":"unknown-device"}', "could not tell who"),
                   ("<html>something else</html>", "gave no answer about who is asking"))
        for body, expected in answers:
            self.me(body)
            out = self.run_shell("check_button", settings)
            self.assertIn(expected, out, body)
            self.assertIn("FAILED=0 HTTPS_FAILED=0", out)
        os.unlink(os.path.join(self.fake, "me"))
        self.assertIn("gave no answer about who is asking", self.run_shell("check_button", settings))


class AlertFileTests(ShellCase):
    SECRET = "123456:not-a-real-token"

    def put(self, name, mode, text=None):
        folder = os.path.join(self.home, ".config", "nadi")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        with open(path, "w") as fh:
            fh.write(self.SECRET if text is None else text)
        os.chmod(path, mode)
        return path

    def check(self, settings=BASE + ALERTS):
        out = self.run_shell("check_alert_files", settings)
        self.assertIn("FAILED=0 HTTPS_FAILED=0", out)       # a remark, never a failure
        self.assertNotIn(self.SECRET, out)                  # and never what is in a file
        return out

    def test_no_alerts_nothing_is_said(self):
        self.assertEqual(self.check(BASE).strip(), "FAILED=0 HTTPS_FAILED=0 EXPOSED=0")

    def test_files_closed_to_others_are_fine(self):
        self.put("telegram.token", 0o600)
        self.put("telegram.chat", 0o400)
        out = self.check()
        self.assertIn("the alert token file ~/.config/nadi/telegram.token is on the server, readable by your user only",
                      out)
        self.assertIn("the alert chat file ~/.config/nadi/telegram.chat is on the server, readable by your user only",
                      out)

    def test_a_file_others_can_read_gets_the_fix(self):
        self.put("telegram.token", 0o644)
        self.put("telegram.chat", 0o640)
        out = self.check()
        self.assertIn("telegram.token can be read by other accounts on the server (mode 644)", out)
        self.assertIn("chmod 600 ~/.config/nadi/telegram.token", out)
        self.assertIn("telegram.chat can be read by other accounts on the server (mode 640)", out)

    def test_missing_files_are_remarks_and_the_chat_file_may_come_later(self):
        out = self.check()
        self.assertIn("the alert token file ~/.config/nadi/telegram.token is not on the server yet", out)
        self.assertIn("the alert chat file ~/.config/nadi/telegram.chat is not on the server yet. That is fine", out)
        self.assertIn("python3 -m nadi.alerts chat", out)

    def test_an_empty_file(self):
        self.put("telegram.token", 0o600, "")
        self.assertIn("telegram.token is empty", self.check())

    def test_a_full_path_and_a_path_with_a_space(self):
        folder = os.path.join(self.home, "my secrets")
        os.makedirs(folder)
        path = os.path.join(folder, "ntfy token")
        with open(path, "w") as fh:
            fh.write(self.SECRET)
        os.chmod(path, 0o600)
        settings = BASE + ('\n[[alerts.to]]\nkind = "ntfy"\nurl = "https://ntfy.sh/a-long-name-nobody-guesses"\n'
                           'token_file = "%s"\n' % path)
        self.assertIn("ntfy token is on the server, readable by your user only", self.check(settings))

    def test_a_path_that_is_not_full(self):
        settings = BASE + ALERTS.replace("~/.config/nadi/telegram.token", "telegram.token")
        self.assertIn("the alert token file telegram.token is not a full path", self.check(settings))

    def test_a_secret_inside_the_folders_a_deploy_replaces(self):
        settings = BASE + ALERTS.replace("~/.config/nadi/telegram.token", "~/nadi/web/telegram.token")
        out = self.check(settings)
        self.assertIn("~/nadi/web/telegram.token sits in a folder that every deploy replaces", out)
        self.assertIn("served to browsers", out)


class WholeRunTests(ShellCase):
    """A whole `deploy`, `status` and `undo`, with a made-up server that answers the way a
    healthy one does. What is under test is how the run ends, with and without the https address."""

    SERVER = r"""
ssh() {                               # the settings file is put in place for real, in the made-up home folder
  local command=""
  for command in "$@"; do :; done     # the command is the last argument
  case "$command" in
    *"settings_file put"*)
      if [ -n "${PRESSED:-}" ]; then cat "$PRESSED" > "$FAKE/home/nadi/nadi.toml"; fi      # a press at that very moment
      ( cd "$FAKE/home" && PATH="$FAKE/bin" HOME="$FAKE/home" "$BASH" -c "$command" ) ;;
    *) cat > /dev/null ;;
  esac
}
rsync() { :; }
on_server() {
  local script="$1"; shift
  case "$script" in
    "$FETCH_SH") if [ -n "${NO_SSH:-}" ]; then return 255; fi ;;
  esac
  case "$script" in
    "$SERVE_SH"|"$ALERT_FILES_SH"|"$FETCH_SH"|"$UNDO_SETTINGS_SH")
      printf '%s\n' "$script" | PATH="$FAKE/bin" HOME="$FAKE/home" "$BASH" -s -- "$@" ;;
    *"--user restart"*) echo restarted >> "$FAKE/restarts" ;;
    *is-active*)  echo "${NADI_STATE:-active}" ;;
    *MainPID*)    echo 4242 ;;
    *api/health*) if [ "${NADI_STATE:-active}" = "active" ]; then echo '{"ok": true}'; else return 1; fi ;;
    *"ss -ltnH"*) if [ "${LISTENING:-1}" = "1" ]; then printf '127.0.0.1:10800\n100.64.0.10:10800\n'; fi ;;
    *loginctl*)   echo yes ;;
    *journalctl*) echo "a line from the log" ;;
    *)            : ;;
  esac
}
SKIP_TESTS=1
"""
    FULL = BASE + 'check = "100.64.0.10"\nclosed = ["192.168.1.20"]\n'

    def setUp(self):
        ShellCase.setUp(self)
        here = os.path.join(self.fake, "here")
        os.makedirs(os.path.join(here, "backend", "nadi"))
        for name in ("web/index.html", "backend/nadi/__main__.py", "nadi.service"):
            with open(os.path.join(here, name), "w") as fh:
                fh.write("\n")
        for name in ("rm", "cmp"):
            os.symlink(shutil.which(name), os.path.join(self.bin, name))
        os.makedirs(os.path.join(self.home, "nadi"))
        os.symlink(BACKEND, os.path.join(self.home, "nadi", "backend"))      # rsync is a stand-in: it is there already

    def test_a_deploy_without_the_https_key_ends_as_before(self):
        out = self.run_shell(self.SERVER + "cmd_deploy", self.FULL)
        self.assertIn("answers from this computer (http://100.64.0.10:10800)", out)
        self.assertIn("closed at 192.168.1.20", out)
        self.assertIn("no [deploy] https address", out)
        self.assertIn("== Nadi is up. Open it", out)
        self.assertNotIn("https://", out)
        self.assertIn("FAILED=0 HTTPS_FAILED=0 EXPOSED=0", out)

    def test_a_deploy_with_https_answering_names_it_first(self):
        self.serve(NADI_SERVED)
        out = self.run_shell(self.SERVER + "cmd_deploy", self.FULL + 'https = "https://homelab.example.ts.net:10443"\n')
        opened = out[out.index("== Nadi is up. Open it"):]
        self.assertIn("  https://homelab.example.ts.net:10443 ", opened.splitlines()[1])
        self.assertIn("http://100.64.0.10:10800", opened)
        self.assertIn("FAILED=0 HTTPS_FAILED=0 EXPOSED=0", out)

    def test_serve_missing_nadi_is_up_but_the_run_does_not_pass(self):
        self.serve({})
        out = self.run_shell(self.SERVER + "cmd_deploy", self.FULL + 'https = "https://homelab.example.ts.net:10443"\n',
                             expect=1, GOOD_FROM=99)
        self.assertIn(SERVE_COMMAND, out)
        self.assertIn("== Nadi is up. Open it", out)                 # the plain http address still works
        self.assertIn("http://100.64.0.10:10800", out)
        self.assertNotIn("  https://homelab.example.ts.net:10443 ", out)
        self.assertNotIn("Last 15 log lines", out)                   # Nadi's log has nothing to say about Serve
        self.assertIn("Nadi is up over plain http, but its https address is not right yet", out)

    def test_nadi_itself_down_shows_the_log(self):
        self.serve(NADI_SERVED)
        out = self.run_shell(self.SERVER + "cmd_deploy", self.FULL + 'https = "https://homelab.example.ts.net:10443"\n',
                             expect=1, NADI_STATE="failed")
        self.assertIn("service is not active", out)
        self.assertIn("Last 15 log lines", out)
        self.assertIn("Deploy finished with problems", out)
        self.assertNotIn("Nadi is up", out)

    def test_alert_files_are_looked_at_during_a_deploy(self):
        out = self.run_shell(self.SERVER + "cmd_deploy", self.FULL + ALERTS)
        self.assertIn("the alert token file ~/.config/nadi/telegram.token is not on the server yet", out)
        self.assertIn("== Nadi is up. Open it", out)                 # a remark does not fail the deploy

    def test_status_shows_the_https_address_and_whether_it_answers(self):
        self.serve(NADI_SERVED)
        settings = self.FULL + 'https = "https://homelab.example.ts.net:10443"\n'
        out = self.run_shell(self.SERVER + "cmd_status", settings)
        self.assertIn("answers over https from this computer (https://homelab.example.ts.net:10443)", out)
        self.serve({})
        out = self.run_shell(self.SERVER + "cmd_status", settings, expect=1, GOOD_FROM=99)
        self.assertIn("no healthy answer over https", out)
        self.assertIn(SERVE_COMMAND, out)

    def test_undo_says_what_it_left_alone(self):
        settings = self.FULL + 'https = "https://homelab.example.ts.net:10443"\n' + ALERTS
        out = self.run_shell(self.SERVER + "cmd_undo", settings, LISTENING=0)
        self.assertIn("Not touched: Tailscale Serve", out)
        self.assertIn("sudo tailscale serve --https=10443 off", out)
        self.assertIn("Not touched: the alert files", out)
        out = self.run_shell(self.SERVER + "cmd_undo", self.FULL, LISTENING=0)
        self.assertNotIn("Not touched", out)


SERVICES = """
[[services]]
key   = "media-server"
label = "Media server"      # films
scope = "user"
unit  = "media-server.service"
"""
PRESSED = """
# Added from Nadi's page, 2026-01-02.
[[services]]
key     = "recipe-box"
label   = "Recipe box"
scope   = "user"
unit    = "recipe-box.service"
"""


class SettingsOnTheServerTests(ShellCase):
    """What a deploy does with settings that were changed on the server since the last one."""

    SERVER = WholeRunTests.SERVER
    MINE = WholeRunTests.FULL + SERVICES
    setUp = WholeRunTests.setUp

    def there(self, live=None, base=None):
        for name, text in (("nadi.toml", live), ("nadi.toml.deployed", base)):
            if text is not None:
                with open(os.path.join(self.home, "nadi", name), "w", encoding="utf-8") as fh:
                    fh.write(text)

    def on_server(self, name="nadi.toml"):
        try:
            with open(os.path.join(self.home, "nadi", name), encoding="utf-8") as fh:
                return fh.read()
        except FileNotFoundError:
            return None

    def here(self):
        with open(os.path.join(self.tmp, "nadi.toml"), encoding="utf-8") as fh:
            return fh.read()

    def restarts(self):
        return os.path.exists(os.path.join(self.fake, "restarts"))

    def deploy(self, mine=None, command="cmd_deploy", **kw):
        return self.run_shell(self.SERVER + command, self.MINE if mine is None else mine, **kw)

    def stopped(self, mine, live):
        """Nothing was sent, nothing was restarted, and neither file changed."""
        self.assertEqual((self.here(), self.on_server(), self.restarts()), (mine, live, False))

    def test_the_first_deploy_ever(self):
        out = self.deploy()
        self.assertIn("there are none yet", out)
        self.assertEqual((self.on_server(), self.on_server("nadi.toml.deployed")), (self.MINE, self.MINE))
        self.assertEqual(os.stat(os.path.join(self.home, "nadi", "nadi.toml")).st_mode & 0o777, 0o600)
        self.assertTrue(self.restarts())

    def test_nothing_changed_there(self):
        self.there(self.MINE, self.MINE)
        mine = self.MINE.replace("# films", "# films and shows")
        out = self.deploy(mine)
        self.assertIn("nothing in them that", out)
        self.assertEqual((self.on_server(), self.here()), (mine, mine))

    def test_a_service_added_from_the_page_survives_and_comes_home(self):
        self.there(self.MINE + PRESSED, self.MINE)
        mine = self.MINE.replace("# films", "# films and shows")
        out = self.deploy(mine)
        self.assertIn("service recipe-box (Recipe box) was added", out)
        self.assertIn("commit it", out)
        self.assertEqual((self.on_server(), self.here()), (mine + PRESSED, mine + PRESSED))
        self.assertIn("nothing in them that", self.deploy(mine + PRESSED))            # and the next one is quiet

    def test_the_first_deploy_with_this_script_keeps_it_too(self):
        self.there(self.MINE + PRESSED)                     # no copy of what the last deploy sent
        self.deploy()
        self.assertEqual((self.on_server(), self.here()), (self.MINE + PRESSED, self.MINE + PRESSED))

    def test_more_than_services_changed_there_stops_it(self):
        live = self.MINE.replace('"homelab.example.ts.net"', '"homelab.example.ts.net", "den"')
        self.there(live, self.MINE)
        out = self.deploy(expect=1)
        self.assertIn("server.hosts was changed", out)
        self.assertIn('+hosts = ["homelab", "homelab.example.ts.net", "den"]', out)
        self.assertIn("./deploy.sh pull", out)
        self.stopped(self.MINE, live)
        out = self.deploy(command="cmd_pull")
        self.assertIn("Nothing was sent", out)
        self.stopped(live, live)                            # pull: it is here now, and nothing went there
        self.deploy(live)
        self.assertEqual(self.on_server(), live)

    def test_changed_on_both_sides_stops_it(self):
        live, mine = self.MINE.replace("Media server", "Films"), self.MINE.replace("Media server", "Movies")
        self.there(live, self.MINE)
        out = self.deploy(mine, expect=1)
        self.assertIn("services.media-server.label is different", out)
        self.stopped(mine, live)
        out = self.deploy(mine, "REPLACE=1\ncmd_deploy")
        self.assertIn("nadi.toml.replaced", out)
        self.assertEqual((self.on_server(), self.on_server("nadi.toml.replaced")), (mine, live))

    def test_what_a_deploy_takes_off_is_said_and_kept(self):
        """Taken out here on purpose, or an old checkout of the settings: nobody can tell from here."""
        self.there(self.MINE + PRESSED, self.MINE + PRESSED)
        out = self.deploy()
        self.assertIn("this deploy takes it off", out)
        self.assertIn("service recipe-box (Recipe box)", out)
        self.assertEqual((self.on_server(), self.on_server("nadi.toml.replaced")), (self.MINE, self.MINE + PRESSED))

    def test_a_press_while_it_runs_is_not_lost(self):
        self.there(self.MINE, self.MINE)
        pressed = self.write(self.MINE + PRESSED, "pressed.toml")
        out = self.deploy(expect=1, PRESSED=pressed)
        self.assertIn("Run the same command again", out)
        self.stopped(self.MINE, self.MINE + PRESSED)
        self.deploy()
        self.assertEqual(self.on_server(), self.MINE + PRESSED)

    def test_a_server_that_cannot_be_reached_is_not_one_without_settings(self):
        self.there(self.MINE + PRESSED, self.MINE)
        out = self.deploy(expect=1, NO_SSH=1)
        self.assertIn("Could not read the settings file", out)
        self.stopped(self.MINE, self.MINE + PRESSED)

    def test_a_file_there_that_cannot_be_read(self):
        os.makedirs(os.path.join(self.home, "nadi", "nadi.toml"))
        self.assertIn("Could not read the settings file", self.deploy(expect=1))
        self.assertFalse(self.restarts())

    def test_no_copy_of_the_servers_file_is_left_on_this_computer(self):
        self.there(self.MINE, self.MINE)
        temp = os.path.join(self.tmp, "temp")
        os.mkdir(temp)
        self.deploy(TMPDIR=temp)
        self.assertEqual(os.listdir(temp), [])

    def test_undo(self):
        self.there(self.MINE, self.MINE)
        self.assertNotIn("stays", self.deploy(command="cmd_undo", LISTENING=0))
        self.assertIsNone(self.on_server())
        for base in (self.MINE, None):
            shutil.rmtree(os.path.join(self.home, "nadi"))
            os.makedirs(os.path.join(self.home, "nadi"))
            self.there(self.MINE + PRESSED, base)
            self.assertIn("nadi.toml stays", self.deploy(command="cmd_undo", LISTENING=0))
            self.assertEqual(self.on_server(), self.MINE + PRESSED)


class WhatTravelsTests(DeployCase):
    def test_only_the_backend_the_page_and_the_unit_are_copied(self):
        sent = re.findall(r'"\$HERE/([A-Za-z0-9_.\-]+)/?" "\$SSH_HOST:', script_text())
        self.assertEqual(sorted(sent), ["backend", "nadi.service", "web"])      # dev/ and docs/ stay here

    def test_the_whole_page_folder_goes_with_nothing_new_left_out(self):
        # New kinds of file (the service worker, more style sheets) need no new line here:
        # the page folder travels whole, minus only what these patterns name.
        text = script_text()
        block = text[text.index('rsync -a --delete -e "$rsh"'):text.index('ok "web/"')]
        self.assertEqual(sorted(set(re.findall(r"--exclude '([^']+)'", block))),
                         ["*.pyc", ".DS_Store", "__pycache__", "tests/"])

    def test_the_script_never_runs_sudo_or_changes_serve(self):
        # root-setup is the one command that runs sudo, after it showed the command; RootSetupTests has it.
        text = script_text()
        start, end = text.index("# ---------------------------------------------------------------- root-setup"), \
            text.index("usage() {")
        self.assertIn('ROOT_LAUNCH="/usr/bin/sudo -- /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin', text[start:end])
        for line in (text[:start] + text[end:]).splitlines():
            code = line.split("#", 1)[0] if line.lstrip().startswith("#") else line
            words = code.strip()
            if not words or words.startswith(("say ", "hint ", "note ", "bad", "ok ", "printf ", "more ")):
                continue                                    # printed for the person, not run
            self.assertNotRegex(words, r"(^|[;&|(]\s*)sudo\b", line)
            self.assertNotRegex(words, r"tailscale (serve|funnel) (?!status)", line)


ROOT_SETTINGS = BASE + """
[[jobs]]
key = "backup"
label = "Nightly backup"
unit = "backup"
scope = "system"
run = true

[[jobs]]
key = "notes"
label = "Notes backup"
unit = "notes-backup"
scope = "user"
run = true

[actions]
allow = ["you@example.com"]

[actions.machine]
upgrade = true
restart = true

[containers]
restart = true
"""


def section(name, end="SH"):
    """One of the programs deploy.sh keeps in a heredoc, by its variable's name."""
    found = re.search(r"%s <<'%s' \|\| true\n(.*?)\n%s\n" % (name, end, end), script_text(), re.S)
    assert found, name
    return found.group(1) + "\n"


class RootSetupTests(ShellCase):
    """`./deploy.sh root-setup` and `root-setup undo`, with ssh and sudo stood in: the package is
    made, shown and sent, and the one sudo command is the one the person sees."""

    SERVER = r"""
ssh() {
  local a t=0 last=""
  for a in "$@"; do if [ "$a" = "-t" ]; then t=1; fi; last="$a"; done
  if [ "$t" = 1 ]; then printf '%s' "$last" > "$FAKE/sudo-command"; return "${SUDO_RC:-0}"; fi
  cat > "$FAKE/uploaded.tar"; printf '%s' "$last" > "$FAKE/upload-command"
}
on_server() {
  case "$1" in
    *"id -un"*) printf 'asha\n/home/asha\n' ;;
    *nadi-root-setup.tar*) printf '%s\n' "$*" >> "$FAKE/cleanup" ;;
    *) echo "unexpected on_server: $1" >&2; return 1 ;;
  esac
}
HERE="@REPO@"
"""

    def setup_run(self, mode="install", settings=ROOT_SETTINGS, expect=0, **env):
        return self.run_shell(self.SERVER.replace("@REPO@", REPO) + "cmd_root_setup " + mode, settings, expect=expect, **env)

    def got(self, name):
        with open(os.path.join(self.fake, name), "rb") as fh:
            return fh.read()

    def members(self):
        import tarfile, io
        with tarfile.open(fileobj=io.BytesIO(self.got("uploaded.tar"))) as tar:
            return {m.name: tar.extractfile(m).read().decode() for m in tar.getmembers()}

    def test_everything_is_shown_then_sent_then_run_with_one_sudo(self):
        import base64, hashlib
        out = self.setup_run()
        self.assertIn("system units it may start:  backup.service nadi-upgrade.service", out)
        files = self.members()
        for name in ("settings", "50-nadi.rules", "install.sh", "files/nadi-upgrade.py", "files/nadi-upgrade.service"):
            self.assertIn(name, files)
            self.assertIn("----- " + name, out)                       # shown before it is sent
            self.assertIn(files[name].strip().splitlines()[-1], out)
        self.assertIn('subject.user !== "asha"', files["50-nadi.rules"])
        self.assertIn("USER=asha\nMODE=install\n", files["settings"])
        self.assertEqual(files["install.sh"], section("ROOT_INSTALL_SH"))
        command = self.got("sudo-command").decode()
        sha = hashlib.sha256(self.got("uploaded.tar")).hexdigest()
        # sudo by its full path; the root part with a clean environment, a fixed PATH and bash by its full path
        self.assertTrue(command.startswith('/usr/bin/sudo -- /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin '
                                           'LC_ALL=C.UTF-8 /bin/bash -c "$(printf \'%s\' '), command)
        self.assertTrue(command.endswith(" | /usr/bin/base64 -d)\" nadi-root-setup /home/asha/nadi/nadi-root-setup.tar "
                                         + sha))
        script = base64.b64decode(command.split("printf '%s' ", 1)[1].split(" ", 1)[0]).decode()
        self.assertEqual(script, section("ROOT_SUDO_SH"))
        self.assertIn("nadi-root-setup /home/asha/nadi/nadi-root-setup.tar " + sha, out)  # the person sees it
        self.assertIn(script.splitlines()[-1], out)
        self.assertIn("mv -f nadi/nadi-root-setup.tar.new nadi/nadi-root-setup.tar", self.got("upload-command").decode())
        self.assertIn("nadi-root-setup.tar", self.got("cleanup").decode())  # removed again afterwards
        self.assertIn("== The root helper is installed", out)

    def test_the_rule_sent_is_the_rule_a_deploy_compares_with(self):
        """install.sh writes the SHA-256 of the rule it installs; a deploy works out the SHA-256 of
        the rule its settings ask for. For the same settings they are the same."""
        import hashlib
        self.setup_run()
        sent = hashlib.sha256(self.members()["50-nadi.rules"].encode()).hexdigest()
        done = subprocess.run([sys.executable, "-c", section("GRANTED_PY", "PY"), self.write(ROOT_SETTINGS),
                               BACKEND, "asha"], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stdout.strip(), sent, done.stderr)
        done = subprocess.run([sys.executable, "-c", section("GRANTED_PY", "PY"), self.write(BASE), BACKEND, "asha"],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stdout.strip(), "none", done.stderr)

    def test_the_package_is_the_same_each_time(self):
        self.setup_run()
        first = self.got("uploaded.tar")
        self.setup_run()
        self.assertEqual(self.got("uploaded.tar"), first)

    def test_undo_sends_no_program_but_the_remover(self):
        out = self.setup_run("undo")
        self.assertEqual(sorted(self.members()), ["install.sh", "settings"])
        self.assertIn("MODE=undo", self.members()["settings"])
        self.assertIn("== The root helper is removed", out)

    def test_nothing_on_needs_no_rule(self):
        self.setup_run(settings=BASE)
        self.assertNotIn("50-nadi.rules", self.members())

    def test_a_refused_password_stops_it(self):
        out = self.setup_run(expect=1, SUDO_RC=1)
        self.assertIn("The root setup did not finish", out)
        self.assertIn("nadi-root-setup.tar", self.got("cleanup").decode())

    def test_a_missing_helper_file_is_said(self):
        out = self.setup_run()
        for name in ("nadi-containers.py", "nadi-containers.service", "nadi-docker-restart@.service"):
            if not os.path.isfile(os.path.join(REPO, "root", name)):
                self.assertIn("root/%s is not beside this script" % name, out)


class GrantedCheckTests(ShellCase):
    """A normal deploy compares the rule its settings ask for with the SHA-256 root-setup left on
    the server (/usr/local/lib/nadi/granted.sha256), without sudo, and says when they differ."""

    def granted(self, answer, settings=ROOT_SETTINGS):
        stub = ("on_server() {\n  case \"$1\" in *\"id -un\"*) printf '%s' \"$GRANTED_ANSWER\" ;; "
                "*) echo \"unexpected on_server: $1\" >&2; return 1 ;; esac\n}\n")
        return self.run_shell(stub + "check_granted", settings, GRANTED_ANSWER=answer)

    def want(self, settings=ROOT_SETTINGS):
        import hashlib
        from nadi import config, machine
        rule = machine.polkit_rules("asha", config.read_file(self.write(settings, "want.toml"))["watch"])
        return hashlib.sha256(rule.encode()).hexdigest() if rule else "none"

    def test_the_same_rule_is_said_once(self):
        out = self.granted("asha\n%s\n" % self.want())
        self.assertIn("the server allows exactly what the settings ask for", out)
        self.assertNotIn("!", out.replace("FAILED", ""))

    def test_another_rule_is_a_clear_warning(self):
        out = self.granted("asha\n%s\n" % ("0" * 64))
        self.assertIn("the server still allows what root-setup installed before, not what these settings ask for;", out)
        self.assertIn("run ./deploy.sh root-setup", out)
        self.assertIn("FAILED=0", out)                          # a remark, never a failure

    def test_switched_off_since_is_a_warning_too(self):
        out = self.granted("asha\n%s\n" % self.want(), settings=BASE)
        self.assertIn("the server still allows what an older settings file asked for", out)
        out = self.granted("asha\nnone\n", settings=BASE)
        self.assertNotIn("still allows", out)
        self.assertNotIn("root-setup", out)

    def test_missing_with_a_root_setting_on_gives_the_hint(self):
        out = self.granted("asha\nmissing\n")
        self.assertIn("need the root helper, and it is not installed", out)
        self.assertIn("./deploy.sh root-setup", out)
        out = self.granted("asha\nmissing\n", settings=BASE)       # nothing that needs it
        self.assertNotIn("root-setup", out)
        containers_only = BASE + "\n[containers]\n"
        out = self.granted("asha\nmissing\n", settings=containers_only)
        self.assertIn("need the root helper, and it is not installed", out)

    def test_a_server_that_does_not_answer_says_nothing_here(self):
        out = self.granted("")
        self.assertNotIn("root-setup", out)

    def test_the_server_is_only_read(self):
        text = section("GRANTED_PY", "PY")
        self.assertNotIn("sudo", text)
        body = script_text()[script_text().index("check_granted() {"):script_text().index("usage() {")]
        self.assertNotRegex(body, r"(^|[;&|(]\s*)sudo\b")
        self.assertIn("check_granted", script_text()[script_text().index("step_verify() {"):
                                                     script_text().index("cmd_deploy() {")])


class RootCommandTests(DeployCase):
    """The sudo command's own script: it runs the package only when it is what was shown."""

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for name in ("mktemp", "cp", "mkdir", "tar", "rm", "bash", "cat", "printf"):
            found = shutil.which(name)
            if found:
                os.symlink(found, os.path.join(self.bin, name))
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        with open(os.path.join(self.bin, "sha256sum"), "w") as fh:      # GNU's `sha256sum -c --quiet -`
            fh.write("#!%s\nimport hashlib, sys\nsha, path = sys.stdin.read().split()\n"
                     "sys.exit(0 if hashlib.sha256(open(path, 'rb').read()).hexdigest() == sha else 1)\n"
                     % sys.executable)
        os.chmod(os.path.join(self.bin, "sha256sum"), 0o755)
        import tarfile
        pack = os.path.join(self.tmp, "package")
        os.makedirs(pack)
        with open(os.path.join(pack, "install.sh"), "w") as fh:
            fh.write('echo "installed from $1"\n')
        self.tar = os.path.join(self.tmp, "p.tar")
        with tarfile.open(self.tar, "w") as tar:
            tar.add(os.path.join(pack, "install.sh"), "install.sh")

    def run_it(self, sha):
        return subprocess.run([shutil.which("bash"), "-c", section("ROOT_SUDO_SH"), "nadi-root-setup", self.tar, sha],
                              capture_output=True, text=True, timeout=30, env={"PATH": self.bin})

    def test_the_package_shown_is_the_package_run(self):
        import hashlib
        with open(self.tar, "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
        done = self.run_it(sha)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("installed from", done.stdout)

    def test_a_package_changed_after_it_was_shown_is_not_run(self):
        done = self.run_it("0" * 64)
        self.assertEqual(done.returncode, 1)
        self.assertIn("The package changed on the server after it was sent. Nothing was installed.", done.stderr)
        self.assertNotIn("installed from", done.stdout)

    def sha(self):
        import hashlib
        with open(self.tar, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()

    def test_a_link_is_not_followed_even_to_the_package_shown(self):
        """Root opens the package without following a link: a link is refused before its SHA-256
        is looked at, even when it points at the very package that was shown."""
        sha = self.sha()
        real = self.tar + ".real"
        os.rename(self.tar, real)
        os.symlink(real, self.tar)
        done = self.run_it(sha)
        self.assertEqual(done.returncode, 1)
        self.assertIn("could not be opened", done.stderr)
        self.assertNotIn("installed from", done.stdout)

    def test_only_a_plain_file_is_read(self):
        sha = self.sha()
        os.remove(self.tar)
        os.mkfifo(self.tar)                         # a pipe nobody writes to: reading it would wait for ever
        done = self.run_it(sha)
        self.assertEqual(done.returncode, 1)
        self.assertIn("is not a plain file", done.stderr)
        os.remove(self.tar)
        os.mkdir(self.tar)
        done = self.run_it(sha)
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("installed from", done.stdout)

    def test_a_second_name_for_the_file_is_refused(self):
        sha = self.sha()
        os.link(self.tar, self.tar + ".other")
        done = self.run_it(sha)
        self.assertEqual(done.returncode, 1)
        self.assertIn("is not a plain file", done.stderr)

    def test_a_package_too_big_is_not_read(self):
        with open(self.tar, "ab") as fh:
            fh.truncate(8 * 1024 * 1024 + 1)
        done = self.run_it(self.sha())
        self.assertEqual(done.returncode, 1)
        self.assertIn("too big", done.stderr)
        self.assertNotIn("installed from", done.stdout)


START = "org.freedesktop.systemd1.manage-units"


class RootInstallTests(DeployCase):
    """install.sh, the part that runs as root, with every command it runs stood in by one that
    writes down how it was called. The polkit check answers from ALLOWED."""

    LOGGER = '#!/bin/sh\necho "%s $*" >> "$LOG"\n'

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.log = os.path.join(self.tmp, "log")
        open(self.log, "w").close()
        for name in ("install", "rm", "mv", "systemctl", "groupadd", "usermod", "gpasswd", "groupdel", "touch",
                     "sleep", "kill", "setpriv"):
            self.program(name, self.LOGGER % name)
        for name in ("tr", "grep", "cat", "sed"):
            os.symlink(shutil.which(name), os.path.join(self.bin, name))
        self.program("id", '#!/bin/sh\ncase "$1" in -nG) echo "asha adm";; -gn) echo "${PRIMARY-asha}";; '
                           '-g|-u) echo 1000;; esac\n')
        self.program("getent", '#!/bin/sh\nexit 0\n')
        self.program("sha256sum", "#!%s\nimport hashlib, sys\n"
                                  "print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest() + '  -')\n" % sys.executable)
        self.program("pkcheck", '#!/bin/sh\necho "pkcheck $*" >> "$LOG"\n'
                                'want="$2"; unit=""; verb=""\n'
                                'while [ "$#" -gt 0 ]; do\n'
                                '  [ "$1" = "--detail" ] && { [ "$2" = unit ] && unit="$3"; [ "$2" = verb ] && verb="$3"; }\n'
                                '  shift\ndone\n'
                                'for a in $ALLOWED; do [ "$a" = "$want:$unit:$verb" ] && exit 0; done\nexit 1\n')
        self.pack = os.path.join(self.tmp, "pack")
        os.makedirs(os.path.join(self.pack, "files"))
        with open(os.path.join(self.pack, "install.sh"), "w") as fh:
            fh.write(section("ROOT_INSTALL_SH"))

    def program(self, name, text):
        path = os.path.join(self.bin, name)
        if os.path.lexists(path):
            os.remove(path)                 # a link to the real program: never write through it
        with open(path, "w") as fh:
            fh.write(text)
        os.chmod(path, 0o755)

    def run_it(self, settings, files=(), rule=True, expect=0, **env):
        with open(os.path.join(self.pack, "settings"), "w") as fh:
            fh.write(settings)
        for name in files:
            source = os.path.join(REPO, "root", name)
            with open(os.path.join(self.pack, "files", name), "w") as fh:
                if os.path.isfile(source):
                    with open(source) as real:
                        fh.write(real.read())          # the real files: the group goes into the real unit
        if rule:
            with open(os.path.join(self.pack, "50-nadi.rules"), "w") as fh:
                fh.write(rule if isinstance(rule, str) else "// the rule\n")
        full = {"PATH": self.bin, "LOG": self.log}
        full.update(env)
        done = subprocess.run([shutil.which("bash"), os.path.join(self.pack, "install.sh"), self.pack], capture_output=True,
                              text=True, timeout=30, env=full)
        self.assertEqual(done.returncode, expect, done.stdout + done.stderr)
        with open(self.log) as fh:
            return done.stdout + done.stderr, fh.read()

    EVERYTHING = ("USER=asha\nMODE=install\nUNITS=backup.service nadi-upgrade.service\nCONTAINERS=on\n"
                  "CONTAINER_RESTART=on\nUPGRADE=on\nREBOOT=on\n")
    FILES = ("nadi-upgrade.py", "nadi-upgrade.service", "nadi-containers.py", "nadi-containers.service",
             "nadi-docker-restart@.service")
    START = START
    ALLOWED = " ".join(["%s:backup.service:start" % START, "%s:nadi-upgrade.service:start" % START,
                        "%s:nadi-docker-restart@%s.service:start" % (START, "0123456789abcdef" * 4),
                        "org.freedesktop.login1.reboot::"])

    def test_everything_on(self):
        out, log = self.run_it(self.EVERYTHING, self.FILES, ALLOWED=self.ALLOWED)
        p = self.pack
        for line in ("install -o root -g root -m 0755 %s/files/nadi-upgrade.py /usr/local/lib/nadi/nadi-upgrade.py" % p,
                     "install -o root -g root -m 0755 %s/files/nadi-containers.py /usr/local/lib/nadi/nadi-containers.py" % p,
                     "install -o root -g root -m 0644 %s/files/nadi-upgrade.service /etc/systemd/system/nadi-upgrade.service" % p,
                     "install -o root -g root -m 0644 %s/files/nadi-docker-restart@.service "
                     "/etc/systemd/system/nadi-docker-restart@.service" % p,
                     "install -o root -g root -m 0644 %s/nadi-containers.service "
                     "/etc/systemd/system/nadi-containers.service" % p,                 # the one with the group in it
                     "install -o root -g root -m 0644 %s/50-nadi.rules /etc/polkit-1/rules.d/50-nadi.rules.new" % p,
                     "mv -f -- /etc/polkit-1/rules.d/50-nadi.rules.new /etc/polkit-1/rules.d/50-nadi.rules",
                     "install -o root -g root -m 0644 %s/granted.sha256 /usr/local/lib/nadi/granted.sha256.new" % p,
                     "mv -f -- /usr/local/lib/nadi/granted.sha256.new /usr/local/lib/nadi/granted.sha256",
                     "systemctl daemon-reload", "systemctl enable --quiet nadi-containers.service",
                     "systemctl restart nadi-containers.service",
                     "pkcheck --action-id %s --process" % START):
            self.assertIn(line, log)
        self.assertIn("may not start another unit (tried ssh.service)", out)
        self.assertIn("asha may start backup.service", out)
        self.assertIn("asha may restart the server", out)
        self.assertIn("asha may restart a container", out)
        self.assertIn("/run/nadi is read through the group asha, the primary group of asha", out)
        self.assertNotIn("\u2717", out)
        for word in ("groupadd", "usermod", "gpasswd", "made-group", " nadi asha"):     # no group of its own
            self.assertNotIn(word, log)
        self.assertNotIn("user@", out)                          # and no restart of anyone's services

    def test_the_installed_unit_has_the_primary_group_and_no_placeholder(self):
        self.run_it(self.EVERYTHING, self.FILES, ALLOWED=self.ALLOWED, PRIMARY="staff-7")
        with open(os.path.join(self.pack, "nadi-containers.service")) as fh:
            unit = fh.read()
        self.assertNotIn("@NADI_GROUP@", unit)
        self.assertIn("\nGroup=staff-7\n", unit)
        self.assertIn("/run/nadi is root:staff-7 0750", unit)
        with open(os.path.join(REPO, "root", "nadi-containers.service")) as fh:
            self.assertEqual(unit, fh.read().replace("@NADI_GROUP@", "staff-7"))   # nothing else changed

    def test_no_install_while_the_placeholder_would_survive(self):
        for primary in ("", "-x", "a b", "a/b"):                   # a group it cannot write into the unit
            out, log = self.run_it(self.EVERYTHING, self.FILES, expect=1, ALLOWED=self.ALLOWED, PRIMARY=primary)
            self.assertIn("is not a name it can use", out)
            self.assertNotIn("install ", log)
        self.program("sed", '#!/bin/sh\nshift\nexec cat "$@"\n')       # a sed that changes nothing
        out, log = self.run_it(self.EVERYTHING, self.FILES, expect=1, ALLOWED=self.ALLOWED)
        self.assertIn("still has @NADI_GROUP@ in it. Nothing was installed.", out)
        self.assertNotIn("install ", log)

    def test_the_granted_file_holds_the_rules_sha256(self):
        import hashlib
        self.run_it(self.EVERYTHING, self.FILES, rule="polkit.addRule(function () {});\n", ALLOWED=self.ALLOWED)
        with open(os.path.join(self.pack, "granted.sha256")) as fh:
            self.assertEqual(fh.read(), hashlib.sha256(b"polkit.addRule(function () {});\n").hexdigest() + "\n")
        settings = "USER=asha\nMODE=install\nUNITS=\nCONTAINERS=off\nCONTAINER_RESTART=off\nUPGRADE=off\nREBOOT=off\n"
        os.remove(os.path.join(self.pack, "50-nadi.rules"))
        _out, log = self.run_it(settings, rule=False)
        with open(os.path.join(self.pack, "granted.sha256")) as fh:
            self.assertEqual(fh.read(), "none\n")
        self.assertIn("mv -f -- /usr/local/lib/nadi/granted.sha256.new /usr/local/lib/nadi/granted.sha256", log)

    def test_running_it_again_changes_nothing_more(self):
        _out, log = self.run_it(self.EVERYTHING, self.FILES, ALLOWED=self.ALLOWED)
        _out, again = self.run_it(self.EVERYTHING, self.FILES, ALLOWED=self.ALLOWED)
        def steps(text):                # setpriv runs in the background, so its line may come anywhere
            return sorted(re.sub(r"--process \d+", "--process N", text).splitlines())
        self.assertEqual(steps(again), steps(log + log))        # the same steps, the same files

    def test_a_rule_that_does_not_work_fails_the_run(self):
        out, _log = self.run_it(self.EVERYTHING, self.FILES, expect=1, ALLOWED="")
        self.assertIn("asha may not start backup.service", out)
        out, _log = self.run_it(self.EVERYTHING, self.FILES, expect=1,
                                ALLOWED=self.ALLOWED + " %s:ssh.service:start" % START)
        self.assertIn("asha may start ssh.service, which the rule must not allow", out)
        out, _log = self.run_it(self.EVERYTHING, self.FILES, expect=1,
                                ALLOWED=self.ALLOWED + " %s:backup.service:stop" % START)
        self.assertIn("may stop backup.service", out)

    def test_containers_off_and_no_rule(self):
        settings = "USER=asha\nMODE=install\nUNITS=\nCONTAINERS=off\nCONTAINER_RESTART=off\nUPGRADE=off\nREBOOT=off\n"
        out, log = self.run_it(settings, ("nadi-upgrade.py", "nadi-upgrade.service"), rule=False)
        self.assertIn("systemctl disable --now nadi-containers.service", log)
        self.assertIn("rm -f -- /etc/polkit-1/rules.d/50-nadi.rules", log)
        self.assertIn("rm -f -- /usr/local/lib/nadi/nadi-containers.py", log)    # gone from root/: gone here
        self.assertIn("no polkit rule is needed", out)

    def test_undo_removes_all_of_it(self):
        settings = "USER=asha\nMODE=undo\nUNITS=\nCONTAINERS=off\nCONTAINER_RESTART=off\nUPGRADE=off\nREBOOT=off\n"
        _out, log = self.run_it(settings, rule=False)
        for line in ("systemctl disable --now nadi-containers.service",
                     "rm -f -- /etc/systemd/system/nadi-upgrade.service",
                     "rm -f -- /etc/systemd/system/nadi-containers.service",
                     "rm -f -- /etc/systemd/system/nadi-docker-restart@.service",
                     "rm -f -- /etc/polkit-1/rules.d/50-nadi.rules",
                     "rm -rf -- /usr/local/lib/nadi /var/lib/nadi /run/nadi", "systemctl daemon-reload"):
            self.assertIn(line, log)
        self.assertNotIn("install ", log)
        self.assertNotIn("pkcheck", log)

    def test_names_it_will_not_use(self):
        for settings in ("USER=root;reboot\nMODE=install\n", "USER=\nMODE=install\n",
                         "USER=asha\nMODE=install\nUNITS=a.service $(reboot)\n"):
            _out, log = self.run_it(settings, expect=1)
            self.assertEqual(log, "")


class RootArgumentTests(DeployCase):
    def test_root_setup_undo_is_not_the_other_undo(self):
        text = script_text()
        self.assertIn('if [ "$cmd" = "root-setup" ]; then cmd="root-undo"; else cmd="undo"; fi', text)
        self.assertIn("root-undo)  cmd_root_setup undo ;;", text)

    def test_a_deploy_never_reaches_root_setup(self):
        text = script_text()
        body = text[text.index("cmd_deploy() {"):text.index("# ---------------------------------------------------------------- status")]
        self.assertNotIn("root", body.replace("root/", ""))


if __name__ == "__main__":
    unittest.main()
