"""settings_file.py: one block into the settings file or out of it, everything else as it was, and
the server's own changes brought home before a deploy. Every file here is made for the test."""

import contextlib
import io
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import tomllib
import unittest
from unittest import mock

from helpers import EXAMPLE_TOML
from nadi import config, settings_file
from nadi.settings_file import Busy, CannotPlace, Changed, SettingsFile, add_service, merge, remove_service
from nadi.util import ConfigError

ENTRY = {"key": "recipe-box", "label": "Recipe box", "scope": "user", "unit": "recipe-box.service",
         "buttons": ["start", "stop"]}
OTHER = {"key": "garden", "label": "Garden notes", "scope": "user", "unit": "garden.service"}
NOTE = "Added from Nadi's page, 2026-01-02."
BLOCK = '''# Added from Nadi's page, 2026-01-02.
[[services]]
key     = "recipe-box"
label   = "Recipe box"
scope   = "user"
unit    = "recipe-box.service"
buttons = ["start", "stop"]
'''

PLAIN = '''# my settings
[server]
bind  = ["127.0.0.1"]      # only here
port  = 10800
hosts = ["homelab"]

# ---- what to watch

[[services]]
key   = "media-server"
label = "Media server"     # films
scope = "user"
unit  = "media-server.service"

[[services]]
key   = "docker"
label = "Docker"
scope = "system"
unit  = "docker.service"
# docker restarts by itself

# ---- the ways in
[[doors]]
key   = "ssh"
label = "SSH"
check = "port"
port  = 22
'''


def added(text, entry=ENTRY):
    return add_service(text, entry, NOTE)[0]


class AddTests(unittest.TestCase):
    def check(self, text, entry=ENTRY):
        """Add it, and prove: nothing but one piece went in, it says one entry more, and it comes out again."""
        new, piece = add_service(text, entry, NOTE)
        self.assertEqual(new.replace(piece, "", 1), text)
        before, after = tomllib.loads(text), tomllib.loads(new)
        self.assertEqual(after.pop("services"), before.pop("services", []) + [entry])
        self.assertEqual(after, before)
        self.assertEqual(remove_service(new, piece, entry["key"]), text)
        return new

    def test_it_lands_after_the_last_service_and_before_the_next_part(self):
        new = self.check(PLAIN)
        self.assertEqual(new, PLAIN.replace("# docker restarts by itself\n", "# docker restarts by itself\n\n" + BLOCK))

    def test_the_example_file(self):
        with open(EXAMPLE_TOML, encoding="utf-8") as fh:
            text = fh.read()
        new = self.check(text)
        config.check_bytes(new.encode(), "the example with one more")
        self.assertLess(new.index("[[services]]"), new.index('key     = "recipe-box"'))

    def test_two_after_each_other_come_out_in_any_order(self):
        one, first = add_service(PLAIN, ENTRY, NOTE)
        two, second = add_service(one, OTHER, NOTE)
        self.assertLess(two.index("recipe-box"), two.index("garden"))
        self.assertEqual(remove_service(remove_service(two, first, "recipe-box"), second, "garden"), PLAIN)
        self.assertEqual(remove_service(remove_service(two, second, "garden"), first, "recipe-box"), PLAIN)

    def test_a_comment_right_above_the_next_table_stays_with_it(self):
        text = '[[services]]\nkey = "a"\nlabel = "A"\nscope = "user"\nunit = "a.service"\n# the ways in\n[[doors]]\nkey = "ssh"\n'
        new = self.check(text)
        self.assertIn("\n\n# the ways in\n[[doors]]", new)
        self.assertLess(new.index("recipe-box"), new.index("# the ways in"))

    def test_other_shapes_of_file(self):
        service = '[[services]]\nkey = "a"\nlabel = "A"\nscope = "user"\nunit = "a.service"'
        for text in ("", "\n", "# nothing yet\n", "[server]\nport = 10800", service, service + "\n\n\n",
                     service + "\n[server]\nport = 10800\n",
                     # services in two places: after the last of them
                     service + "\n\n[server]\nport = 1\n\n" + service.replace('"a"', '"b"') + "\n\n[discover]\n",
                     # a table inside the last service belongs to it
                     '[[services]]\nkey = "p"\nlabel = "P"\nscope = "probe"\nurl = "http://127.0.0.1:1/"\n'
                     '[services.expect]\nstatus = "ok"\n\n[discover]\n',
                     # brackets, quotes and hashes where they are only text
                     '[[services]]\nkey = "a"\nlabel = "[[doors]] # \\" no"\nwhat = \'\'\'\n[server]\n[[services]]\n\'\'\'\n'
                     'buttons = [\n  "start", # ]\n  "stop",\n]\n\n[discover]\nnever = ["""x""""]\n'):
            with self.subTest(text=text):
                self.check(text)

    def test_windows_line_ends_stay(self):
        new = self.check(PLAIN.replace("\n", "\r\n"))
        self.assertEqual(new.count("\n"), new.count("\r\n"))

    def test_words_from_a_unit_cannot_break_out_of_their_string(self):
        for label in ('x"\n[server]\nport = 1\n#', "back\\slash", '"""', "tab\there", "nul\x00", "e\u202eb", "Kuche \u00fc \U0001f373",
                      "'''", "#", "\x7f\x85\u2028"):
            with self.subTest(label=label):
                new = self.check(PLAIN, dict(ENTRY, label=label, what=label))
                line = next(x for x in new.split("\n") if x.startswith("what"))
                self.assertTrue(line.endswith('"'))
        self.assertEqual(settings_file.toml_string("a\ud800b"), '"ab"')

    def test_a_form_it_cannot_add_to_is_left_alone(self):
        for text in ("services = []\n", 'services = [{key = "a"}]\n', '[services]\nkey = "a"\n'):
            with self.subTest(text=text), self.assertRaises((CannotPlace, ValueError, TypeError)):
                add_service(text, ENTRY, NOTE)


class RemoveTests(unittest.TestCase):
    def setUp(self):
        self.text, self.piece = add_service(PLAIN, ENTRY, NOTE)

    def test_edits_elsewhere_do_not_matter(self):
        edited = self.text.replace("port  = 10800", "port  = 10900").replace("# films", "# films and shows")
        self.assertEqual(remove_service(edited, self.piece, "recipe-box"),
                         PLAIN.replace("port  = 10800", "port  = 10900").replace("# films", "# films and shows"))

    def test_an_entry_edited_since_is_left_alone(self):
        for a, b in (('"Recipe box"', '"Recipes"'), ('unit    = "recipe-box.service"\n', 'unit    = "recipe-box.service"\nwhat = "Soup"\n'),
                     ('["start", "stop"]\n', '["start", "stop"]\nwhat = "Soup"\n')):
            with self.subTest(b=b), self.assertRaisesRegex(Changed, "edited since"):
                remove_service(self.text.replace(a, b), self.piece, "recipe-box")

    def test_gone_already(self):
        self.assertIsNone(remove_service(PLAIN, self.piece, "recipe-box"))

    def test_moved_to_another_place_by_hand(self):
        moved = BLOCK + "\n" + PLAIN
        self.assertEqual(tomllib.loads(remove_service(moved, self.piece, "recipe-box")), tomllib.loads(PLAIN))


class FileCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="nadi-settings-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.put("nadi.toml", PLAIN)

    def put(self, name, text, mode=0o600):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.chmod(path, mode)
        return path

    def read(self, name="nadi.toml"):
        with open(os.path.join(self.dir, name), encoding="utf-8", newline="") as fh:
            return fh.read()

    def only(self, *names):
        """Nothing else was left in the folder."""
        self.assertEqual(sorted(os.listdir(self.dir)), sorted(names))


class ChangeTests(FileCase):
    def change(self, entry=ENTRY, **kw):
        return SettingsFile(self.path, **kw).change(lambda text: (added(text, entry), "done"))

    def untouched(self, text=PLAIN):
        self.assertEqual(self.read(), text)
        self.only("nadi.toml")

    def test_the_new_file_is_there_and_checked(self):
        for mode in (0o600, 0o640):
            os.chmod(self.path, mode)
            checked, result = self.change(ENTRY if mode == 0o600 else OTHER)
            self.assertEqual(result, "done")
            self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), mode)
        self.assertEqual([s["key"] for s in checked["watch"]["services"]], ["media-server", "docker", "recipe-box", "garden"])
        self.assertEqual(self.read(), added(added(PLAIN), OTHER))
        self.only("nadi.toml")

    def test_whoever_reads_meanwhile_gets_the_old_file_or_the_new_one(self):
        """The old file is never opened for writing: it is another file that takes its name."""
        with open(self.path, encoding="utf-8") as before:
            self.change()
            self.assertEqual(before.read(), PLAIN)

    def test_none_leaves_it(self):
        inode = os.stat(self.path).st_ino
        checked, result = SettingsFile(self.path).change(lambda text: (None, "as it is"))
        self.assertEqual((result, os.stat(self.path).st_ino), ("as it is", inode))
        self.assertEqual(len(checked["watch"]["services"]), 2)

    def test_a_result_nadi_would_refuse_is_not_written(self):
        for bad in (dict(ENTRY, key="docker"), dict(ENTRY, scope="nobody"), dict(ENTRY, unit="../x"), dict(ENTRY, buttons=["stop"])):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.change(bad)
            self.untouched()

    def test_a_file_with_a_mistake_is_not_touched(self):
        for text in ("[server\n", PLAIN + "\n[nonsense]\n"):
            self.put("nadi.toml", text)
            with self.assertRaises(ConfigError):
                self.change()
            self.untouched(text)

    def test_no_file(self):
        os.unlink(self.path)
        with self.assertRaises(ConfigError):
            self.change()
        self.only()

    def test_a_disk_that_fails_leaves_the_old_file(self):
        for name in ("fsync", "replace", "fchmod"):
            with self.subTest(name=name), mock.patch.object(settings_file.os, name, side_effect=OSError(28, "No space left on device")):
                with self.assertRaises(OSError):
                    self.change()
            self.untouched()

    def test_saved_in_an_editor_meanwhile(self):
        edited = PLAIN + "\n# and a word more\n"

        def edit(text):
            self.put("nadi.toml", edited)
            return added(text), None
        with self.assertRaises(Changed):
            SettingsFile(self.path).change(edit)
        self.untouched(edited)

    def test_a_link_stays_a_link(self):
        real = self.put("real.toml", PLAIN)
        os.unlink(self.path)
        os.symlink("real.toml", self.path)
        self.change()
        self.assertTrue(os.path.islink(self.path))
        self.assertEqual(SettingsFile(real).text(), added(PLAIN))

    def test_the_lock_is_waited_for_and_then_given_up(self):
        with settings_file.locked(self.dir):
            with self.assertRaises(Busy):
                self.change(wait=0.1)
        self.untouched()
        self.change(wait=0.1)

    def test_twenty_at_once_lose_nothing(self):
        errors = []

        def one(n):
            try:
                self.change({"key": "s%d" % n, "label": "S", "scope": "user", "unit": "s%d.service" % n}, wait=20)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=one, args=(n,)) for n in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        keys = [s["key"] for s in tomllib.loads(self.read())["services"]]
        self.assertEqual(sorted(keys), sorted(["media-server", "docker"] + ["s%d" % n for n in range(20)]))


class MergeTests(unittest.TestCase):
    def test_nothing_changed_there(self):
        mine = PLAIN.replace("films", "films and shows")
        self.assertEqual(merge(mine, PLAIN, PLAIN).state, "same")
        self.assertEqual(merge(PLAIN, PLAIN).state, "same")

    def test_a_service_added_there_comes_home(self):
        done = merge(PLAIN, added(PLAIN), PLAIN)
        self.assertEqual((done.state, done.text), ("merged", added(PLAIN)))
        self.assertEqual(done.changes, ["service recipe-box (Recipe box) was added"])

    def test_both_sides_changed_something(self):
        mine = added(PLAIN, OTHER).replace("port  = 10800", "port  = 10900")
        done = merge(mine, added(PLAIN), PLAIN)
        self.assertEqual(done.state, "merged")
        said = tomllib.loads(done.text)
        self.assertEqual([s["key"] for s in said["services"]], ["media-server", "docker", "garden", "recipe-box"])
        self.assertEqual(said["server"]["port"], 10900)
        self.assertIn("# only here", done.text)

    def test_a_hand_edit_there(self):
        theirs = PLAIN.replace('"Docker"', '"Containers"')
        done = merge(PLAIN, theirs, PLAIN)
        self.assertEqual((done.state, done.text), ("merged", theirs))
        self.assertEqual(done.changes, ["service docker (Containers) was changed: label"])

    def test_taken_out_there_and_taken_out_here(self):
        base = added(PLAIN)
        self.assertEqual(merge(base, PLAIN, base).text, PLAIN)             # taken back on the page
        self.assertEqual(merge(PLAIN, base, base).state, "same")           # taken out here since the deploy
        done = merge(PLAIN, added(base, OTHER), base)                      # both: one goes, one comes
        self.assertEqual([s["key"] for s in tomllib.loads(done.text)["services"]], ["media-server", "docker", "garden"])

    def test_only_a_comment(self):
        theirs = PLAIN.replace("# films", "# films and shows")
        done = merge(PLAIN, theirs, PLAIN)
        self.assertEqual((done.state, done.text, done.changes), ("merged", theirs, ["a comment was changed"]))

    def test_something_other_than_a_service_is_said_apart(self):
        for a, b, words in (("port  = 10800", "port  = 10900", "server.port was changed"),
                            ("[server]", '[actions]\nallow = ["eve@example.com"]\n\n[server]', "actions.allow was added"),
                            ("port  = 22", "port  = 23", "door ssh (SSH) was changed: port")):
            with self.subTest(b=b):
                done = merge(PLAIN, PLAIN.replace(a, b), PLAIN)
                self.assertEqual(done.state, "outside", done.why)
                self.assertIn(words, done.changes)

    def test_a_smuggled_line_beside_a_service_is_still_outside(self):
        theirs = '[actions]\nallow = ["eve@example.com"]\n\n' + added(PLAIN)
        self.assertEqual(merge(PLAIN, theirs, PLAIN).state, "outside")

    def test_the_same_thing_changed_two_ways(self):
        done = merge(PLAIN.replace('"Docker"', '"Boxes"'), PLAIN.replace('"Docker"', '"Containers"'), PLAIN)
        self.assertEqual(done.state, "conflict")
        self.assertIn("services.docker.label", done.why)

    def test_the_same_unit_added_on_both_sides_under_two_names(self):
        done = merge(added(PLAIN, dict(ENTRY, key="recipes")), added(PLAIN), PLAIN)
        self.assertEqual(done.state, "conflict")

    def test_without_what_the_last_deploy_sent_nothing_is_dropped(self):
        done = merge(added(PLAIN, OTHER), added(PLAIN))
        self.assertEqual(done.state, "merged")
        self.assertEqual([s["key"] for s in tomllib.loads(done.text)["services"]], ["media-server", "docker", "garden", "recipe-box"])
        self.assertEqual(merge(added(PLAIN), PLAIN).state, "same")
        self.assertEqual(merge(PLAIN.replace('"Docker"', '"Boxes"'), PLAIN).state, "conflict")

    def test_two_changes_inside_one_table_go_together_line_by_line(self):
        done = merge(PLAIN.replace('"127.0.0.1"', '"127.0.0.1", "::1"'), PLAIN.replace('["homelab"]', '["homelab", "den"]'), PLAIN)
        self.assertEqual(done.state, "outside")
        self.assertEqual(tomllib.loads(done.text)["server"], {"bind": ["127.0.0.1", "::1"], "port": 10800, "hosts": ["homelab", "den"]})

    def test_a_comment_changed_on_both_sides_is_not_lost_in_silence(self):
        done = merge(PLAIN.replace("# films", "# shows"), PLAIN.replace("# films", "# films, shows"), PLAIN)
        self.assertEqual(done.state, "conflict")
        done = merge(PLAIN.replace("# films", "# shows"), added(PLAIN.replace("# films", "# films, shows")), PLAIN)
        self.assertEqual(done.state, "conflict")

    def test_blocks_are_the_whole_text(self):
        with open(EXAMPLE_TOML, encoding="utf-8") as fh:
            example = fh.read()
        for text in (PLAIN, added(PLAIN), example, "", "# only words\n"):
            self.assertEqual("".join(settings_file._blocks(text)), text)

    def test_a_broken_file_there(self):
        self.assertEqual(merge(PLAIN, "[server\n", PLAIN).state, "conflict")
        self.assertEqual(merge(PLAIN, added(PLAIN), "[server\n").state, "merged")        # a broken base is no base

    def test_the_result_must_pass_nadis_checks(self):
        done = merge(PLAIN, added(PLAIN, dict(ENTRY, scope="nobody")), PLAIN)
        self.assertEqual(done.state, "conflict")


class CommandTests(FileCase):
    """What deploy.sh runs."""

    def run_it(self, *args, stdin=b""):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(stdin))):
            code = settings_file.main(list(args))
        return code, out.getvalue()

    def test_merge(self):
        live, base = self.put("live", added(PLAIN)), self.put("base", PLAIN)
        self.assertEqual(self.run_it("merge", self.path, base, base), (0, ""))
        code, out = self.run_it("merge", self.path, live, base)
        self.assertEqual((code, self.read()), (10, added(PLAIN)))
        self.assertIn("service recipe-box (Recipe box) was added", out)

    def test_merge_stops_at_more_than_services(self):
        live, base = self.put("live", PLAIN.replace("10800", "10900")), self.put("base", PLAIN)
        code, out = self.run_it("merge", self.path, live, base)
        self.assertEqual((code, self.read()), (11, PLAIN))
        self.assertIn("+port  = 10900", out)
        code, _out = self.run_it("merge", "--all", self.path, live, base)
        self.assertEqual((code, self.read()), (10, PLAIN.replace("10800", "10900")))

    def test_merge_stops_at_a_conflict_even_with_all(self):
        live, base = self.put("live", PLAIN.replace("10800", "10900")), self.put("base", PLAIN.replace("10800", "10700"))
        for more in ((), ("--all",)):
            code, out = self.run_it("merge", *more, self.path, live, base)
            self.assertEqual((code, self.read()), (12, PLAIN))
            self.assertIn("server.port is different", out)

    def test_gone_names_what_a_deploy_takes_off(self):
        live = self.put("live", added(PLAIN))
        self.assertEqual(self.run_it("gone", self.path, live), (0, "  service recipe-box (Recipe box)\n"))
        self.assertEqual(self.run_it("gone", live, self.path), (0, ""))

    def test_put(self):
        data = added(PLAIN).encode()
        code, _out = self.run_it("put", settings_file.digest(PLAIN.encode()), self.path, stdin=data)
        self.assertEqual((code, self.read(), self.read("nadi.toml.deployed"), self.read("nadi.toml.replaced")),
                         (0, data.decode(), data.decode(), PLAIN))
        self.only("nadi.toml", "nadi.toml.deployed", "nadi.toml.replaced")
        for name in os.listdir(self.dir):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, name)).st_mode), 0o600)
        self.run_it("put", settings_file.digest(data), self.path, stdin=data)
        self.assertEqual(self.read("nadi.toml.replaced"), PLAIN)             # the same again replaces nothing

    def test_put_the_first_one(self):
        os.unlink(self.path)
        self.assertEqual(self.run_it("put", "none", self.path, stdin=PLAIN.encode())[0], 0)
        self.only("nadi.toml", "nadi.toml.deployed")

    def test_put_leaves_a_file_that_changed_since(self):
        for expected in ("none", "0" * 64):
            self.assertEqual(self.run_it("put", expected, self.path, stdin=added(PLAIN).encode())[0], 3)
            self.assertEqual(self.read(), PLAIN)
            self.only("nadi.toml")

    def test_put_refuses_what_nadi_would_refuse(self):
        for data in (b"[server\n", b"\xff", b"x" * (settings_file.MAX_BYTES + 1)):
            self.assertEqual(self.run_it("put", settings_file.digest(PLAIN.encode()), self.path, stdin=data)[0], 2)
            self.assertEqual(self.read(), PLAIN)

    def test_no_such_command(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_it("sing")[0], 2)
            self.assertEqual(self.run_it()[0], 2)


class StyleTests(unittest.TestCase):
    def test_the_block_reads_like_the_ones_in_the_example(self):
        self.assertEqual(settings_file.service_block(ENTRY, NOTE), BLOCK)
        self.assertTrue(re.search(r'^key     = ', BLOCK, re.M))


if __name__ == "__main__":
    unittest.main()
