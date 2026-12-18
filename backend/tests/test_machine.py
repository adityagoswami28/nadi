"""Run now, Install updates and Restart the server (machine.py): API.md "Run now" and "The server card".

systemd, logind and the files under /proc, /sys and /etc are stood in for: `Systemd` answers
the commands machine.py runs, and each lock-out test builds a small tree that NADI_ROOT would
point at. Nothing here starts, stops or restarts anything.
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest

from nadi import machine
from nadi.store import Store
from nadi.util import Root

NOW = 1797222662.0
RUN_A = "a" * 32
RUN_B = "b" * 32
RUN_C = "c" * 32
ASHA = {"name": "Asha Rao", "device": "laptop", "can_act": True}

JOBS = [
    {"key": "backup", "unit": "backup", "scope": "system", "label": "Nightly backup", "run": True},
    {"key": "notes-backup", "unit": "notes-backup", "scope": "user", "label": "Notes backup", "run": True},
    {"key": "photo-index", "unit": "photo-index", "scope": "system", "label": "Photo index"},
]


def make_watch(upgrade=False, restart=False, jobs=JOBS, containers=None):
    actions = {"allow": ["you@example.com"]}
    if upgrade or restart:
        actions["machine"] = {"upgrade": upgrade, "restart": restart}
    return {"actions": actions, "jobs": [dict(j) for j in jobs], "containers": containers}


def tree(test):
    tmp = tempfile.mkdtemp(prefix="nadi-machine-")
    test.addCleanup(shutil.rmtree, tmp, True)
    return tmp


def put(root, path, text=""):
    full = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as fh:
        fh.write(text)


def link(root, path, target):
    full = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    os.symlink(target, full)


def disk(root, name, parts=(), dm=None, slaves=()):
    """One block device in /sys/block, with its partitions, or a device mapper one over `slaves`."""
    os.makedirs(os.path.join(root, "sys/block", name, "slaves"), exist_ok=True)
    for part in parts:
        put(root, "/sys/block/%s/%s/partition" % (name, part), "1\n")
    if dm:
        put(root, "/sys/block/%s/dm/name" % name, dm[0] + "\n")
        put(root, "/sys/block/%s/dm/uuid" % name, dm[1] + "\n")
    for below in slaves:
        os.makedirs(os.path.join(root, "sys/block", name, "slaves", below), exist_ok=True)


UBUNTU_FSTAB = """# /etc/fstab: static file system information.
# <file system> <mount point>   <type>  <options>       <dump>  <pass>
/dev/disk/by-id/dm-uuid-LVM-x / ext4 defaults 0 1
# /boot was on /dev/nvme0n1p2 during curtin installation
/dev/disk/by-uuid/1111-boot /boot ext4 defaults 0 1
# /boot/efi was on /dev/nvme0n1p1 during curtin installation
/dev/disk/by-uuid/AB12-CD34 /boot/efi vfat defaults 0 1
/swap.img	none	swap	sw	0	0
tmpfs /tmp tmpfs defaults,size=2G 0 0
"""


def ubuntu(root, fstab=UBUNTU_FSTAB, crypt=False):
    """A server laid out the way Ubuntu's installer does it: EFI, /boot, and LVM for / on one NVMe
    disk. With `crypt`, the LVM sits on an encrypted device, as "encrypt the disk" makes it."""
    disk(root, "nvme0n1", parts=("nvme0n1p1", "nvme0n1p2", "nvme0n1p3"))
    if crypt:
        disk(root, "dm-0", dm=("dm_crypt-0", "CRYPT-LUKS2-0123456789abcdef-dm_crypt-0"), slaves=("nvme0n1p3",))
        disk(root, "dm-1", dm=("ubuntu--vg-ubuntu--lv", "LVM-abc"), slaves=("dm-0",))
        top = "dm-1"
    else:
        disk(root, "dm-0", dm=("ubuntu--vg-ubuntu--lv", "LVM-abc"), slaves=("nvme0n1p3",))
        top = "dm-0"
    link(root, "/dev/disk/by-uuid/AB12-CD34", "../../nvme0n1p1")
    link(root, "/dev/disk/by-uuid/1111-boot", "../../nvme0n1p2")
    link(root, "/dev/disk/by-id/dm-uuid-LVM-x", "../../" + top)
    put(root, "/proc/mounts", "/dev/mapper/ubuntu--vg-ubuntu--lv / ext4 rw,relatime 0 0\n"
                              "proc /proc proc rw 0 0\n/dev/nvme0n1p2 /boot ext4 rw 0 0\n")
    if fstab is not None:
        put(root, "/etc/fstab", fstab)


class LockoutTests(unittest.TestCase):
    """Would the server come back by itself? Each check with a tree of its own."""

    def check(self, **kwargs):
        root = tree(self)
        ubuntu(root, **kwargs)
        return root, machine.lockout(Root(root))

    def test_ubuntus_usual_layout_passes(self):
        _root, (why, say) = self.check()
        self.assertEqual((why, say), (None, None))

    def test_an_encrypted_root_is_refused(self):
        _root, (why, say) = self.check(crypt=True)
        self.assertEqual(why, "encrypted")
        self.assertIn("passphrase", say)

    def test_an_encrypted_mount_on_the_root_disk_is_refused(self):
        root = tree(self)
        ubuntu(root)
        disk(root, "dm-5", dm=("home_crypt", "CRYPT-LUKS2-fedcba9876543210-home_crypt"), slaves=("nvme0n1p3",))
        put(root, "/proc/mounts", "/dev/mapper/ubuntu--vg-ubuntu--lv / ext4 rw,relatime 0 0\n"
                                  "/dev/mapper/home_crypt /home ext4 rw 0 0\n")
        why, say = machine.lockout(Root(root))
        self.assertEqual(why, "encrypted")
        self.assertEqual(say, "/home is on an encrypted part of the main disk and may ask for its passphrase at boot, "
                              "so the server might not come back by itself.")

    def test_an_encrypted_mount_on_another_disk_is_left_to_the_other_checks(self):
        root = tree(self)
        ubuntu(root)
        disk(root, "sda", parts=("sda1",))
        disk(root, "dm-5", dm=("photos_crypt", "CRYPT-LUKS2-fedcba9876543210-photos"), slaves=("sda1",))
        put(root, "/proc/mounts", "/dev/mapper/ubuntu--vg-ubuntu--lv / ext4 rw,relatime 0 0\n"
                                  "/dev/mapper/photos_crypt /mnt/photos ext4 rw 0 0\n")
        self.assertEqual(machine.lockout(Root(root)), (None, None))
        # ...and the crypttab line that opens it is what asks for the passphrase
        put(root, "/etc/crypttab", "photos_crypt UUID=7777 none luks\n")
        self.assertEqual(machine.lockout(Root(root))[0], "encrypted")

    def test_crypttab_lines_that_ask_for_a_passphrase_are_refused(self):
        for line in ("data_crypt UUID=7777 none luks", "data_crypt UUID=7777 - luks", "data_crypt UUID=7777",
                     "data_crypt /dev/sdb1 none luks,discard", "data_crypt\t/dev/sdb1\tnone"):
            root = tree(self)
            ubuntu(root)
            put(root, "/etc/crypttab", "# <target name> <source device> <key file> <options>\n" + line + "\n")
            why, say = machine.lockout(Root(root))
            self.assertEqual(why, "encrypted", line)
            self.assertEqual(say, "data_crypt in /etc/crypttab asks for a passphrase at boot, so the server might "
                                  "not come back by itself.", line)

    def test_crypttab_lines_with_a_key_or_nofail_pass(self):
        for line in ("cryptswap /dev/sdb2 /dev/urandom swap,cipher=aes-xts-plain64",
                     "data_crypt UUID=7777 /etc/keys/data.key luks",
                     "data_crypt UUID=7777 none luks,nofail", "data_crypt UUID=7777 none luks,noauto",
                     "# data_crypt UUID=7777 none luks", ""):
            root = tree(self)
            ubuntu(root)
            put(root, "/etc/crypttab", line + "\n")
            self.assertEqual(machine.lockout(Root(root)), (None, None), line)

    def test_a_crypttab_that_cannot_be_read(self):
        root = tree(self)
        ubuntu(root)
        os.makedirs(os.path.join(root, "etc", "crypttab"))
        self.assertEqual(machine.lockout(Root(root)), ("cannot-check", "Nadi could not read /etc/crypttab, so it "
                                                       "cannot tell whether the server would come back by itself."))

    def test_a_drive_without_nofail_is_refused_and_named(self):
        root = tree(self)
        ubuntu(root, fstab=UBUNTU_FSTAB + "UUID=5555-photos /mnt/photos ext4 defaults 0 2\n")
        disk(root, "sda", parts=("sda1",))
        link(root, "/dev/disk/by-uuid/5555-photos", "../../sda1")
        why, say = machine.lockout(Root(root))
        self.assertEqual(why, "mount")
        self.assertEqual(say, "/mnt/photos has no nofail in /etc/fstab. If its drive were missing, the server "
                              "would not finish starting.")

    def test_a_missing_drive_without_nofail_is_refused_too(self):
        # The drive is not plugged in now, so its name leads nowhere: that is the very case.
        _root, (why, _say) = self.check(fstab=UBUNTU_FSTAB + "LABEL=photos /mnt/photos ext4 defaults 0 2\n")
        self.assertEqual(why, "mount")

    def test_nofail_or_noauto_lets_it_pass(self):
        for opts in ("defaults,nofail", "nofail", "noauto,user", "rw,noauto"):
            _root, (why, _say) = self.check(fstab=UBUNTU_FSTAB + "UUID=5555 /mnt/photos ext4 %s 0 2\n" % opts)
            self.assertIsNone(why, opts)

    def test_what_has_no_drive_needs_nothing(self):
        lines = ("proc /proc proc defaults 0 0\n", "tmpfs /run/x tmpfs defaults 0 0\n",
                 "homeserver:/photos /mnt/nfs nfs defaults 0 0\n", "//homeserver/Photos /mnt/smb cifs defaults 0 0\n",
                 "/dev/sdb2 none swap sw 0 0\n", "UUID=9999 swap swap defaults 0 0\n")
        for line in lines:
            _root, (why, _say) = self.check(fstab=UBUNTU_FSTAB + line)
            self.assertIsNone(why, line)

    def test_a_second_partition_of_the_root_disk_needs_nothing(self):
        _root, (why, _say) = self.check(fstab=UBUNTU_FSTAB + "/dev/nvme0n1p2 /srv ext4 defaults 0 2\n")
        self.assertIsNone(why)

    def test_a_space_in_a_mount_point_is_written_out(self):
        root = tree(self)
        ubuntu(root, fstab=UBUNTU_FSTAB + "/dev/sda1 /mnt/old\\040photos ext4 defaults 0 2\n")
        disk(root, "sda", parts=("sda1",))
        self.assertTrue(machine.lockout(Root(root))[1].startswith("/mnt/old photos has no nofail"))

    def test_no_fstab_at_all_waits_for_nothing(self):
        _root, (why, _say) = self.check(fstab=None)
        self.assertIsNone(why)

    def test_an_fstab_that_cannot_be_read(self):
        root = tree(self)
        ubuntu(root, fstab=None)
        os.makedirs(os.path.join(root, "etc", "fstab"))            # there, but no file to read
        self.assertEqual(machine.lockout(Root(root))[0], "cannot-check")

    def test_mounts_or_sys_missing(self):
        root = tree(self)
        ubuntu(root)
        os.unlink(os.path.join(root, "proc", "mounts"))
        why, say = machine.lockout(Root(root))
        self.assertEqual((why, say), ("cannot-check", "Nadi could not read /proc/mounts, so it cannot tell whether "
                                                      "the server would come back by itself."))
        root = tree(self)
        put(root, "/proc/mounts", "/dev/sda2 / ext4 rw 0 0\n")
        self.assertEqual(machine.lockout(Root(root))[0], "cannot-check")

    def test_a_root_nadi_cannot_place(self):
        root = tree(self)
        ubuntu(root)
        put(root, "/proc/mounts", "rpool/ROOT/ubuntu / zfs rw 0 0\n")
        self.assertEqual(machine.lockout(Root(root))[0], "cannot-check")

    def test_a_plain_partition_as_root(self):
        root = tree(self)
        disk(root, "sda", parts=("sda1", "sda2"))
        disk(root, "sdb", parts=("sdb1",))
        put(root, "/proc/mounts", "/dev/sda2 / ext4 rw 0 0\n")
        put(root, "/etc/fstab", "/dev/sda2 / ext4 defaults 0 1\n/dev/sda1 /boot/efi vfat umask=0077 0 1\n")
        self.assertEqual(machine.lockout(Root(root)), (None, None))
        put(root, "/etc/fstab", "/dev/sda2 / ext4 defaults 0 1\n/dev/sdb1 /data ext4 defaults 0 2\n")
        self.assertEqual(machine.lockout(Root(root))[0], "mount")


class UpgradeFileTests(unittest.TestCase):
    def setUp(self):
        self.root = tree(self)

    def last(self, doc, running=False):
        if doc is not None:
            put(self.root, machine.UPGRADE_FILE, doc if isinstance(doc, str) else json.dumps(doc))
        return machine.read_upgrade(Root(self.root), running)

    def test_missing_damaged_or_of_another_version(self):
        self.assertIsNone(self.last(None))
        self.assertIsNone(self.last("{not json"))
        self.assertIsNone(self.last("[]"))
        self.assertIsNone(self.last({"version": 2, "result": "done", "ended": NOW, "packages": 3}))
        self.assertIsNone(self.last({"version": 1, "result": "exploded", "ended": NOW}))
        self.assertIsNone(self.last({"version": 1, "result": "done", "ended": None}))
        self.assertIsNone(self.last("x" * (machine.UPGRADE_FILE_MAX + 1)))

    def test_done_busy_and_failed(self):
        doc = {"version": 1, "started": NOW - 300, "ended": NOW, "result": "done", "packages": 14,
               "reboot_required": False}
        self.assertEqual(self.last(doc), {"ts": NOW, "result": "done", "packages": 14,
                                          "say": "14 packages were updated."})
        self.assertEqual(self.last(dict(doc, packages=1))["say"], "1 package was updated.")
        self.assertEqual(self.last(dict(doc, packages=0))["say"], "Everything was up to date already.")
        self.assertEqual(self.last(dict(doc, packages=None))["packages"], None)
        self.assertEqual(self.last(dict(doc, packages=-3))["packages"], None)
        busy = self.last(dict(doc, result="busy", packages=None))
        self.assertEqual((busy["result"], busy["say"]), ("busy", "Another program was installing updates, so "
                                                                 "nothing was installed. Try again later."))
        self.assertEqual(self.last(dict(doc, result="failed"))["result"], "failed")

    def test_a_run_that_never_ended(self):
        doc = {"version": 1, "started": NOW - 300, "ended": None, "result": "running", "packages": None}
        self.assertIsNone(self.last(doc, running=True))            # still going: not a result yet
        last = self.last(doc, running=False)                       # the power went while it ran
        self.assertEqual((last["ts"], last["result"]), (NOW - 300, "failed"))
        self.assertIn("did not finish", last["say"])


class Systemd:
    """Answers the few commands machine.py runs, from a table of units."""

    def __init__(self):
        self.calls = []
        self.units = {}                   # (user, unit) -> props
        self.start_result = (0, "", "")
        self.can_reboot = (0, 's "yes"\n', "")
        self.reboot_result = (0, "", "")
        self.next_run = RUN_B
        self.clock = lambda: NOW

    def unit(self, name, user=False, **props):
        base = {"Id": name, "LoadState": "loaded", "ActiveState": "inactive", "InvocationID": ""}
        base.update(props)
        self.units[(user, name)] = base
        return base

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if argv[0] == "busctl":
            return self.can_reboot
        user = "--user" in argv
        words = [a for a in argv[1:] if a != "--user"]
        if words[:1] == ["show"]:
            name = argv[-1]
            props = self.units.get((user, name), {"Id": name, "LoadState": "not-found", "ActiveState": "inactive"})
            return 0, "".join("%s=%s\n" % kv for kv in props.items()), ""
        if words[:2] == ["--no-ask-password", "start"]:
            name = argv[-1]
            if self.start_result is None or self.start_result[0] != 0:
                return self.start_result
            props = self.units.setdefault((user, name), {"Id": name, "LoadState": "loaded"})
            props.update(ActiveState="activating", InvocationID=self.next_run,
                         ExecMainStartTimestamp="@%d" % self.clock())
            return self.start_result
        if words == ["--no-ask-password", "reboot"]:
            return self.reboot_result
        raise AssertionError("unexpected command %r" % (argv,))

    def started(self):
        return [c for c in self.calls if "start" in c]


class MachineCase(unittest.TestCase):
    def setUp(self):
        self.logged = []
        self.addCleanup(setattr, machine, "log", machine.log)
        machine.log = self.logged.append
        self.root = tree(self)
        ubuntu(self.root)
        self.db = os.path.join(self.root, "nadi.db")
        self.store = Store(self.db)
        self.addCleanup(self.store.close)
        self.systemd = Systemd()
        self.events = []
        self.spawned = []

    def make(self, store=None, **kwargs):
        m = machine.Machine(make_watch(**kwargs), store or self.store, Root(self.root), run=self.systemd,
                            on_event=lambda: self.events.append(1))
        m.clock = lambda: NOW
        m.sleep = lambda s: None
        m.spawn = self.spawned.append
        return m

    def journal(self):
        return [(e["kind"], e["level"], e["title"], e["detail"]) for e in self.store.recent_events(40)][::-1]


class ServerCardTests(MachineCase):
    def test_without_the_table_both_are_off(self):
        m = self.make()
        m.look()
        self.assertEqual(m.view(), {
            "upgrade": {"offered": False, "why_not": "off", "say": None, "running": False, "since": None, "last": None},
            "restart": {"offered": False, "why_not": "off", "say": None, "last_ts": None}})
        self.assertEqual(self.systemd.calls, [])                    # nothing is asked
        self.assertEqual(m.act("restart", ASHA), (503, {"ok": False, "error": "not-enabled",
                                                        "say": machine._SAY["machine-off"]}))

    def test_one_on_the_other_off(self):
        m = self.make(restart=True)
        m.look()
        card = m.view()
        self.assertEqual(card["upgrade"]["why_not"], "off")
        self.assertTrue(card["restart"]["offered"])
        status, body = m.act("upgrade", ASHA)
        self.assertEqual((status, body["error"], body["why_not"]), (409, "not-offered", "off"))

    def test_the_updates_service_not_installed(self):
        m = self.make(upgrade=True)
        m.look()
        card = m.view()["upgrade"]
        self.assertEqual((card["offered"], card["why_not"]), (False, "no-helper"))
        self.assertIn("./deploy.sh root-setup", card["say"])
        status, body = m.act("upgrade", ASHA)
        self.assertEqual((status, body["error"], body["why_not"]), (409, "not-offered", "no-helper"))
        self.assertEqual(self.systemd.started(), [])

    def test_installed_running_and_its_last_result(self):
        self.systemd.unit(machine.UPGRADE_UNIT, ActiveState="activating", ExecMainStartTimestamp="@%d" % (NOW - 60))
        put(self.root, machine.UPGRADE_FILE, json.dumps({"version": 1, "started": NOW - 90000, "ended": NOW - 89000,
                                                         "result": "done", "packages": 3}))
        m = self.make(upgrade=True, restart=True)
        m.look()
        card = m.view()
        self.assertEqual(card["upgrade"], {"offered": True, "why_not": None, "say": None, "running": True,
                                           "since": NOW - 60, "last": {"ts": NOW - 89000, "result": "done",
                                                                       "packages": 3,
                                                                       "say": "3 packages were updated."}})
        self.assertEqual(card["restart"]["why_not"], "upgrading")   # no restart while updates install
        status, body = m.act("restart", ASHA)
        self.assertEqual((status, body["why_not"]), (409, "upgrading"))
        status, body = m.act("upgrade", ASHA)                       # already running: nothing more is started
        self.assertEqual(status, 200)
        self.assertTrue(body["say"].startswith("Updates are being installed already, since a minute ago"))
        self.assertEqual(self.systemd.started(), [])
        self.assertEqual(self.journal(), [])

    def test_install_updates(self):
        self.systemd.unit(machine.UPGRADE_UNIT)
        m = self.make(upgrade=True)
        status, body = m.act("upgrade", ASHA)
        self.assertEqual(status, 200)
        self.assertEqual(self.systemd.started(), [["systemctl", "--no-ask-password", "start", "--no-block", "--",
                                                   "nadi-upgrade.service"]])
        self.assertTrue(body["machine"]["upgrade"]["running"])
        self.assertEqual(self.journal(), [("action", "info", "Installing updates",
                                           "Asha Rao asked Nadi to install them.")])

    def test_polkit_says_no(self):
        self.systemd.unit(machine.UPGRADE_UNIT)
        self.systemd.start_result = (1, "", "Failed to start nadi-upgrade.service: Access denied\n")
        m = self.make(upgrade=True)
        status, body = m.act("upgrade", ASHA)
        self.assertEqual((status, body["error"]), (502, "no-permission"))
        self.assertIn("./deploy.sh root-setup", body["say"])
        self.systemd.start_result = (1, "", "Failed to start: Interactive authentication required.\n")
        self.assertEqual(m.act("upgrade", ASHA)[1]["error"], "no-permission")
        self.systemd.start_result = (5, "", "Unit nadi-upgrade.service has a bad setting.\n")
        self.assertEqual(m.act("upgrade", ASHA)[1]["error"], "failed")
        self.systemd.start_result = None                            # no answer in 20 seconds
        self.assertEqual(m.act("upgrade", ASHA)[1]["error"], "failed")
        self.assertEqual([t for _k, _l, t, _d in self.journal()], ["Updates did not start"] * 4)

    def test_restart(self):
        m = self.make(restart=True)
        status, body = m.act("restart", ASHA)
        self.assertEqual(status, 200)
        self.assertIn("comes back by itself", body["say"])
        self.assertEqual(body["machine"]["restart"]["why_not"], "too-soon")
        self.assertEqual(body["machine"]["restart"]["last_ts"], NOW)
        # The journal entry is written first, the reboot a moment after the answer.
        self.assertEqual(self.journal(), [("action", "info", "Restarted from Nadi", "Restarted from Nadi by Asha Rao.")])
        self.assertNotIn(["systemctl", "--no-ask-password", "reboot"], self.systemd.calls)
        self.assertEqual(len(self.spawned), 1)
        self.spawned[0]()
        self.assertIn(["systemctl", "--no-ask-password", "reboot"], self.systemd.calls)
        self.assertEqual(len(self.journal()), 1)                     # no second entry when it worked

    def test_too_soon_across_a_restart_of_nadi(self):
        m = self.make(restart=True)
        self.assertEqual(m.act("restart", ASHA)[0], 200)
        self.store.close()
        again = Store(self.db)                                     # Nadi started again, same history
        self.addCleanup(again.close)
        m2 = self.make(store=again, restart=True)
        m2.look()
        self.assertEqual(m2.view()["restart"]["why_not"], "too-soon")
        status, body = m2.act("restart", ASHA)
        self.assertEqual((status, body["why_not"]), (409, "too-soon"))
        m2.clock = lambda: NOW + machine.RESTART_GAP_S + 1
        m2.look()
        self.assertIsNone(m2.view()["restart"]["why_not"])

    def test_logind_would_not_allow_it(self):
        self.systemd.can_reboot = (0, 's "challenge"\n', "")
        m = self.make(restart=True)
        status, body = m.act("restart", ASHA)
        self.assertEqual((status, body["error"]), (502, "no-permission"))
        self.assertEqual(self.spawned, [])
        self.assertIsNone(m.view()["restart"]["last_ts"])

    def test_only_an_exact_yes_from_logind_restarts(self):
        """No answer, an error, or any other word refuses before anything is kept or planned."""
        for can, error in ((None, "failed"), ((1, "", "Failed to connect to bus\n"), "failed"),
                           ((0, "", ""), "no-permission"), ((0, 's "yes, but"\n', ""), "no-permission"),
                           ((0, 's "na"\n', ""), "no-permission"), ((0, 's "no"\n', ""), "no-permission")):
            self.systemd.can_reboot = can
            m = self.make(restart=True)
            status, body = m.act("restart", ASHA)
            self.assertEqual((status, body["error"]), (502, error), can)
            self.assertEqual(self.spawned, [], can)
            self.assertIsNone(m.view()["restart"]["last_ts"], can)
            self.assertIsNone(m.restart_ts, can)
            self.assertNotIn(["systemctl", "--no-ask-password", "reboot"], self.systemd.calls)

    def test_a_refused_reboot_is_written_down_and_may_be_tried_again(self):
        self.systemd.reboot_result = (1, "", "Failed to reboot system via logind: Access denied\n")
        m = self.make(restart=True)
        self.assertEqual(m.act("restart", ASHA)[0], 200)
        self.spawned[0]()
        self.assertEqual(self.journal()[-1], ("action", "watch", "The server did not restart",
                                              "The restart from Nadi was refused: the server does not let Nadi "
                                              "restart it yet, see ./deploy.sh root-setup."))
        self.assertIsNone(m.view()["restart"]["why_not"])
        self.assertEqual(m.act("restart", ASHA)[0], 200)

    def test_the_lockout_checks_stop_the_button(self):
        put(self.root, "/etc/fstab", UBUNTU_FSTAB + "LABEL=photos /mnt/photos ext4 defaults 0 2\n")
        m = self.make(restart=True)
        m.look()
        self.assertEqual(m.view()["restart"]["why_not"], "mount")
        status, body = m.act("restart", ASHA)
        self.assertEqual((status, body["why_not"], body["say"][:11]), (409, "mount", "/mnt/photos"))
        self.assertEqual(self.spawned, [])

    def test_the_checks_run_every_five_minutes_and_on_a_press(self):
        m = self.make(restart=True)
        m.look()
        put(self.root, "/etc/fstab", UBUNTU_FSTAB + "LABEL=photos /mnt/photos ext4 defaults 0 2\n")
        m.look()
        self.assertIsNone(m.view()["restart"]["why_not"])           # not looked at again yet
        self.assertEqual(m.act("restart", ASHA)[0], 409)            # a press looks again

    def test_one_press_at_a_time(self):
        lock = threading.Lock()
        m = machine.Machine(make_watch(upgrade=True, restart=True), self.store, Root(self.root), run=self.systemd,
                            acting=lock)
        machine.ACT_WAIT_S, wait = 0.01, machine.ACT_WAIT_S
        self.addCleanup(setattr, machine, "ACT_WAIT_S", wait)
        with lock:
            self.assertEqual(m.act("restart", ASHA)[1]["error"], "busy")
            self.assertEqual(m.run_job("backup", ASHA)[1]["error"], "busy")
        self.assertEqual(self.systemd.calls, [])

    def test_nothing_after_a_restart_was_asked(self):
        self.systemd.unit(machine.UPGRADE_UNIT)
        m = self.make(upgrade=True, restart=True)
        self.assertEqual(m.act("restart", ASHA)[0], 200)
        self.assertEqual(m.act("upgrade", ASHA)[1]["error"], "busy")

    def test_a_word_that_is_neither(self):
        self.assertEqual(self.make(restart=True).act("shutdown", ASHA)[0], 400)

    def test_an_upgrade_that_ended_is_written_down_once(self):
        self.systemd.unit(machine.UPGRADE_UNIT)
        put(self.root, machine.UPGRADE_FILE, json.dumps({"version": 1, "started": NOW - 900, "ended": NOW - 800,
                                                         "result": "done", "packages": 2}))
        m = self.make(upgrade=True)
        m.look()
        self.assertEqual(self.journal(), [])                       # the first look only remembers
        put(self.root, machine.UPGRADE_FILE, json.dumps({"version": 1, "started": NOW - 100, "ended": NOW,
                                                         "result": "busy", "packages": None}))
        m.look()
        m.look()
        self.assertEqual(self.journal(), [("update", "watch", "Updates waited for another program",
                                           "Another program was installing updates, so nothing was installed. "
                                           "Try again later.")])
        m2 = self.make(upgrade=True)                               # Nadi restarted: not written again
        m2.look()
        self.assertEqual(len(self.journal()), 1)

    def test_an_upgrade_that_ended_asks_for_the_updates_count_again(self):
        self.systemd.unit(machine.UPGRADE_UNIT)
        recounts = []
        put(self.root, machine.UPGRADE_FILE, json.dumps({"version": 1, "started": NOW - 900, "ended": NOW - 800,
                                                         "result": "done", "packages": 2}))
        m = self.make(upgrade=True)
        m.on_upgraded = lambda: recounts.append(1)
        m.look()
        self.assertEqual(recounts, [])                             # the first look only remembers
        put(self.root, machine.UPGRADE_FILE, json.dumps({"version": 1, "started": NOW - 100, "ended": NOW,
                                                         "result": "done", "packages": 9}))
        m.look()
        m.look()
        self.assertEqual(recounts, [1])                            # once per upgrade that ended
        m.on_upgraded = lambda: 1 / 0
        put(self.root, machine.UPGRADE_FILE, json.dumps({"version": 1, "started": NOW - 50, "ended": NOW + 1,
                                                         "result": "done", "packages": 1}))
        m.look()                                                   # a failing callback costs nothing
        self.assertEqual(len(self.journal()), 2)


class RunNowTests(MachineCase):
    def show(self, key, user=False, **props):
        unit = next(j for j in JOBS if j["key"] == key)["unit"] + ".service"
        return self.systemd.unit(unit, user=user, **props)

    def fields(self, m, key, user=False, job=None):
        spec = next(j for j in JOBS if j["key"] == key)
        props = self.systemd.units.get((user, spec["unit"] + ".service"))
        job = job or {"running": (props or {}).get("ActiveState") == "activating", "last_ts": None}
        return m.job_fields(spec, props, job)

    def test_not_enabled_and_unknown_jobs(self):
        m = self.make(jobs=[dict(JOBS[2])])
        self.assertEqual(m.run_job("photo-index", ASHA)[0], 503)
        m = self.make()
        for key in ("photo-index", "nothing", None, 7):
            self.assertEqual(m.run_job(key, ASHA), (404, {"ok": False, "error": "no-such-job",
                                                          "say": "No job of that name can be started here."}))
        self.assertEqual(self.systemd.calls, [])

    def test_a_system_job_and_a_user_job(self):
        self.show("backup", InvocationID=RUN_A)
        self.show("notes-backup", user=True)
        m = self.make()
        refreshed = []
        status, body = m.run_job("backup", ASHA, refresh=lambda: refreshed.append(1))
        self.assertEqual((status, body["say"]), (200, "Nightly backup is running. Its row shows how it went."))
        self.assertEqual(refreshed, [1])
        status, _body = m.run_job("notes-backup", ASHA)
        self.assertEqual(status, 200)
        self.assertEqual(self.systemd.started(), [
            ["systemctl", "--no-ask-password", "start", "--no-block", "--", "backup.service"],
            ["systemctl", "--user", "--no-ask-password", "start", "--no-block", "--", "notes-backup.service"]])
        self.assertEqual(self.journal(), [
            ("action", "info", "Nightly backup was started", "Asha Rao started it from Nadi."),
            ("action", "info", "Notes backup was started", "Asha Rao started it from Nadi.")])

    def test_already_running(self):
        self.show("backup", ActiveState="activating", InvocationID=RUN_A,
                  ExecMainStartTimestamp="@%d" % (NOW - 600))
        m = self.make()
        status, body = m.run_job("backup", ASHA)
        self.assertEqual((status, body["say"]), (200, "Nightly backup is already running since 10 minutes ago."))
        self.assertEqual(self.systemd.started(), [])
        self.assertEqual(self.journal(), [])

    def test_polkit_refuses_a_system_job(self):
        self.show("backup")
        self.systemd.start_result = (4, "", "Failed to start backup.service: Access denied\n"
                                            "See system logs and 'systemctl status backup.service' for details.\n")
        m = self.make()
        status, body = m.run_job("backup", ASHA)
        self.assertEqual((status, body["error"]), (502, "no-permission"))
        self.assertEqual(body["say"], "The server does not let Nadi start Nightly backup yet. Run ./deploy.sh "
                                      "root-setup to allow it.")
        self.assertEqual(self.journal(), [("action", "info", "Nightly backup did not start",
                                           "Asha Rao asked Nadi to run it now.")])

    def test_a_user_job_is_never_a_polkit_matter(self):
        self.systemd.start_result = (1, "", "Failed to start notes-backup.service: Access denied\n")
        status, body = self.make().run_job("notes-backup", ASHA)
        self.assertEqual((status, body["error"]), (502, "failed"))
        self.systemd.start_result = None
        self.assertEqual(self.make().run_job("notes-backup", ASHA)[1]["error"], "failed")

    def test_started_by_names_the_run_that_was_pressed_for(self):
        self.show("backup", InvocationID=RUN_A)
        m = self.make()
        self.assertIsNone(self.fields(m, "backup")["started_by"])
        m.run_job("backup", ASHA)
        f = self.fields(m, "backup")
        self.assertEqual(f, {"running_since": NOW, "started_by": "Asha Rao", "can_run": False})
        # It ended: still the last run, so still hers.
        self.systemd.units[(False, "backup.service")]["ActiveState"] = "inactive"
        f = self.fields(m, "backup", job={"running": False, "last_ts": NOW + 60})
        self.assertEqual(f, {"running_since": None, "started_by": "Asha Rao", "can_run": True})
        # The timer ran it next: a run of its own, started by nobody.
        self.systemd.units[(False, "backup.service")]["InvocationID"] = RUN_C
        self.assertIsNone(self.fields(m, "backup", job={"running": False, "last_ts": NOW + 9000})["started_by"])

    def test_started_by_found_later_when_systemd_was_slow(self):
        self.show("backup", InvocationID=RUN_A)
        self.systemd.next_run = RUN_A                              # a second later the run has no new id yet
        m = self.make()
        m.run_job("backup", ASHA)
        self.assertIsNone(m.runs["backup"]["run"])
        props = self.systemd.units[(False, "backup.service")]
        props.update(InvocationID=RUN_B, ActiveState="activating", ExecMainStartTimestamp="@%d" % (NOW + 3))
        self.assertEqual(self.fields(m, "backup")["started_by"], "Asha Rao")
        self.assertEqual(m.runs["backup"]["run"], RUN_B)

    def test_who_pressed_is_remembered_across_a_restart_of_nadi(self):
        self.show("backup", InvocationID=RUN_A)
        self.make().run_job("backup", ASHA)
        self.assertEqual(self.fields(self.make(), "backup")["started_by"], "Asha Rao")

    def test_someone_without_a_name(self):
        self.show("backup")
        m = self.make()
        m.run_job("backup", {"can_act": True})
        self.assertEqual(self.fields(m, "backup")["started_by"], "Someone")

    def test_can_run(self):
        m = self.make()
        self.show("backup")
        self.assertTrue(self.fields(m, "backup")["can_run"])
        self.assertFalse(self.fields(m, "photo-index")["can_run"])         # no run = true
        m._pressing.add("backup")
        self.assertFalse(self.fields(m, "backup")["can_run"])              # a press is under way


class PolkitRuleTests(unittest.TestCase):
    """The rule root-setup writes: a test for each setting, and the rule itself run in node."""

    def rule(self, **kwargs):
        return machine.polkit_rules("asha", make_watch(**kwargs))

    def test_nothing_on_needs_no_rule(self):
        self.assertIsNone(machine.polkit_rules("asha", make_watch(jobs=[JOBS[1], JOBS[2]])))

    def test_only_the_system_jobs_with_run(self):
        text = self.rule()
        self.assertIn('var units = ["backup.service"];', text)
        self.assertNotIn("photo-index", text)                      # no run = true
        self.assertNotIn("notes-backup", text)                     # a user job needs no rule
        self.assertNotIn("login1", text)
        self.assertNotIn("nadi-docker-restart", text)

    def test_upgrade_adds_its_unit(self):
        text = self.rule(upgrade=True, jobs=[])
        self.assertIn('var units = ["nadi-upgrade.service"];', text)
        self.assertNotIn("login1", text)

    def test_restart_adds_reboot_only(self):
        text = self.rule(restart=True, jobs=[])
        self.assertIn("org.freedesktop.login1.reboot", text)
        self.assertIn("org.freedesktop.login1.reboot-multiple-sessions", text)
        self.assertNotIn("manage-units", text)
        self.assertNotIn("power-off", text)

    def test_container_restart(self):
        text = self.rule(jobs=[], containers={"restart": True, "what": {}})
        self.assertIn(machine.CONTAINER_UNIT_RE, text)
        self.assertIn("/^nadi-docker-restart@[0-9a-f]{64}\\.service$/", text)      # a full id, never a name
        self.assertNotIn("var units", text)
        self.assertIsNone(self.rule(jobs=[], containers={"restart": False, "what": {}}))

    def test_everything_on(self):
        text = self.rule(upgrade=True, restart=True, containers={"restart": True, "what": {}})
        self.assertIn('var units = ["backup.service", "nadi-upgrade.service"];', text)
        self.assertIn('subject.user !== "asha"', text)

    def test_an_account_name_that_is_not_one(self):
        for user in ("", "root\"", "a b", "-x", 'x"); polkit.Result.YES; ("', None):
            with self.assertRaises(ValueError):
                machine.polkit_rules(user, make_watch())

    def test_the_rule_does_what_it_says_in_javascript(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed here")
        text = self.rule(upgrade=True, restart=True, containers={"restart": True, "what": {}})
        cases = [
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "backup.service", "verb": "start"}, "yes"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "nadi-upgrade.service", "verb": "start"}, "yes"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "nadi-docker-restart@%s.service" % ("ab" * 32),
                                                               "verb": "start"}, "yes"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "nadi-docker-restart@photo-db.service",
                                                               "verb": "start"}, "no"),           # a name, not an id
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "nadi-docker-restart@%s.service" % ("ab" * 31),
                                                               "verb": "start"}, "no"),           # too short
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "nadi-docker-restart@%s.service" % ("AB" * 32),
                                                               "verb": "start"}, "no"),
            ("asha", "org.freedesktop.login1.reboot", {}, "yes"),
            ("asha", "org.freedesktop.login1.reboot-multiple-sessions", {}, "yes"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "backup.service", "verb": "stop"}, "no"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "photo-index.service", "verb": "start"}, "no"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "ssh.service", "verb": "start"}, "no"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "nadi-docker-restart@-x.service",
                                                               "verb": "start"}, "no"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "nadi-docker-restart@a/b.service",
                                                               "verb": "start"}, "no"),
            ("asha", "org.freedesktop.systemd1.manage-units", {"unit": "nadi-docker-restart@x.service.d",
                                                               "verb": "start"}, "no"),
            ("asha", "org.freedesktop.systemd1.manage-unit-files", {}, "no"),
            ("asha", "org.freedesktop.login1.power-off", {}, "no"),
            ("asha", "org.freedesktop.packagekit.package-install", {}, "no"),
            ("sam", "org.freedesktop.login1.reboot", {}, "no"),
            ("sam", "org.freedesktop.systemd1.manage-units", {"unit": "backup.service", "verb": "start"}, "no"),
        ]
        harness = """
const rules = [];
const polkit = {Result: {YES: "yes", NO: "no!", NOT_HANDLED: "no"}, addRule: (f) => rules.push(f)};
%s
const cases = %s;
const out = cases.map(([user, id, details]) =>
  rules[0]({id: id, lookup: (k) => details[k]}, {user: user}));
console.log(JSON.stringify(out));
""" % (text, json.dumps([c[:3] for c in cases]))
        done = subprocess.run([node, "-e", harness], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), [c[3] for c in cases])

    def test_the_rule_is_valid_javascript(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed here")
        tmp = tree(self)
        for kwargs in ({}, {"upgrade": True}, {"restart": True, "jobs": []},
                       {"jobs": [], "containers": {"restart": True, "what": {}}},
                       {"upgrade": True, "restart": True, "containers": {"restart": True, "what": {}}}):
            path = os.path.join(tmp, "50-nadi.js")
            with open(path, "w") as fh:
                fh.write(self.rule(**kwargs))
            done = subprocess.run([node, "--check", path], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, (kwargs, done.stderr))


if __name__ == "__main__":
    unittest.main()
