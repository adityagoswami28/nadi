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
ssh() { cat > /dev/null; }
rsync() { :; }
on_server() {
  local script="$1"; shift
  case "$script" in
    "$SERVE_SH"|"$ALERT_FILES_SH")
      printf '%s\n' "$script" | PATH="$FAKE/bin" HOME="$FAKE/home" "$BASH" -s -- "$@" ;;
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
        super().setUp()
        here = os.path.join(self.fake, "here")
        os.makedirs(os.path.join(here, "backend", "nadi"))
        for name in ("web/index.html", "backend/nadi/__main__.py", "nadi.service"):
            with open(os.path.join(here, name), "w") as fh:
                fh.write("\n")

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
        for line in script_text().splitlines():
            code = line.split("#", 1)[0] if line.lstrip().startswith("#") else line
            words = code.strip()
            if not words or words.startswith(("say ", "hint ", "note ", "bad", "ok ", "printf ", "more ")):
                continue                                    # printed for the person, not run
            self.assertNotRegex(words, r"(^|[;&|(]\s*)sudo\b", line)
            self.assertNotRegex(words, r"tailscale (serve|funnel) (?!status)", line)


if __name__ == "__main__":
    unittest.main()
