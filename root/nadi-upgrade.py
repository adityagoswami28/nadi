#!/usr/bin/python3 -I
"""Nadi's "Install updates", run as root by nadi-upgrade.service (API.md "The server card").

`apt-get update`, then `apt-get upgrade`, and nothing more:
- never `dist-upgrade`, never a new package, never removes one (apt stops instead);
- keeps every config file someone changed (dpkg's --force-confdef --force-confold);
- asks nothing (DEBIAN_FRONTEND=noninteractive);
- waits up to 5 minutes, all together, for apt's lock when another program holds it
  (unattended-upgrades, say). After that nothing is installed and the result is "busy".

It writes /var/lib/nadi/upgrade.json (0644, written to a new file and renamed over the old
one) twice: "running" when it begins, and the result when it ends. What apt printed goes to
the unit's journal, which Nadi's "See the logs" shows. Standard library only.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time

STATE_DIR = "/var/lib/nadi"
STATE_FILE = os.path.join(STATE_DIR, "upgrade.json")
LOCK_WAIT_S = 300
RETRY_S = 10
ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "DEBIAN_FRONTEND": "noninteractive",
    "APT_LISTCHANGES_FRONTEND": "none",
}
# What apt says when another program holds its lock.
BUSY_RE = re.compile(r"Could not get lock|Unable to acquire the dpkg frontend lock|"
                     r"Unable to lock (the )?(administration |download )?directory", re.I)
COUNT_RE = re.compile(r"^(\d+) upgraded, \d+ newly installed, \d+ to remove", re.M)


def update_argv(wait_s):
    return ["apt-get", "-q", "-o", "DPkg::Lock::Timeout=%d" % max(0, int(wait_s)), "update"]


def upgrade_argv(wait_s):
    return ["apt-get", "-q", "-y",
            "-o", "DPkg::Lock::Timeout=%d" % max(0, int(wait_s)),
            "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold",
            "-o", "APT::Get::Upgrade-Allow-New=false",
            "--no-remove",
            "upgrade"]


def run(argv):
    """(exit code, what it printed). Everything it printed also goes to the journal."""
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              env=ENV, close_fds=True)
    except OSError as exc:
        print("could not run %s: %s" % (argv[0], exc), flush=True)
        return 127, ""
    text = done.stdout.decode("utf-8", "replace")
    sys.stdout.write(text)
    sys.stdout.flush()
    return done.returncode, text


def busy(code, text):
    return code != 0 and BUSY_RE.search(text or "") is not None


def packages(text):
    """How many packages `apt-get upgrade` upgraded, from its summary line, or None."""
    found = COUNT_RE.search(text or "")
    return int(found.group(1)) if found else None


def write_state(doc, path=STATE_FILE):
    """Write the file whole and rename it into place, so a reader never sees half of it."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".upgrade-", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def upgrade(runner=run, clock=time.time, sleep=time.sleep, reboot_file="/run/reboot-required"):
    """Do it. Yields the document twice: "running" at the start, then the result. The caller writes each."""
    started = clock()
    deadline = started + LOCK_WAIT_S
    doc = {"version": 1, "started": round(started, 1), "ended": None, "result": "running", "packages": None,
           "reboot_required": os.path.exists(reboot_file)}
    yield dict(doc)

    result, count = "failed", None
    while True:
        code, text = runner(update_argv(deadline - clock()))
        if not busy(code, text) or clock() >= deadline:
            break
        sleep(RETRY_S)                      # an older apt does not wait for the lists' lock by itself
    if busy(code, text):
        result = "busy"
    elif code == 0:
        code, text = runner(upgrade_argv(deadline - clock()))
        if busy(code, text):
            result = "busy"
        elif code == 0:
            result, count = "done", packages(text)
    doc.update(ended=round(clock(), 1), result=result, packages=count,
               reboot_required=os.path.exists(reboot_file))
    yield doc


def main():
    if os.geteuid() != 0:
        sys.exit("nadi-upgrade must run as root (it is started by nadi-upgrade.service)")
    os.umask(0o022)
    for doc in upgrade():
        write_state(doc)
        print("nadi-upgrade: %s" % doc["result"], flush=True)
    # The result is in the file. The unit itself ends well either way: a unit left "failed"
    # would show on Nadi's page as a broken unit until someone reset it by hand.
    return 0


if __name__ == "__main__":
    sys.exit(main())
