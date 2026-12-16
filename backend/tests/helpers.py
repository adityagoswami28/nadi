"""Shared bits for the tests: where the fixture tree is, and a writable copy of it."""

import copy
import os
import shutil
import tempfile

from nadi import config

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE_ROOT = os.path.join(HERE, "fixtures", "root")
REPO = os.path.dirname(os.path.dirname(HERE))
EXAMPLE_TOML = os.path.join(REPO, "nadi.example.toml")

# What the test server watches: the same shape a settings file gives (see nadi.example.toml).
WATCH = {
    "services": [
        {"key": "media-server", "unit": "media-server.service", "scope": "user",
         "label": "Media server", "what": "Films and shows for the living room"},
        {"key": "photo-library", "unit": "photo-library.service", "scope": "user",
         "label": "Photo library", "what": "The family photos"},
        {"key": "notes-sync", "scope": "probe", "url": "http://127.0.0.1:8384/health",
         "expect": {"status": "ok"},
         "label": "Notes sync", "what": "Keeps notes in step between devices"},
        {"key": "docker", "unit": "docker.service", "scope": "system",
         "label": "Docker", "what": "Runs the containers"},
        {"key": "tailscaled", "unit": "tailscaled.service", "scope": "system",
         "label": "Tailscale", "what": "The private network between your devices"},
    ],
    "doors": [
        {"key": "ssh", "label": "SSH", "what": "Terminal login", "check": "port", "port": 22},
        {"key": "cockpit", "label": "Cockpit", "what": "Web console with a terminal", "check": "port", "port": 9090},
        {"key": "tailscale", "label": "Tailscale", "what": "Reach the server from anywhere", "check": "tailscale"},
        {"key": "lan", "label": "Home network", "what": "Reach it at home", "check": "lan"},
    ],
    "jobs": [
        {"key": "backup", "unit": "backup", "scope": "system",
         "label": "Nightly backup", "what": "Copies the important folders to the backup disk", "max_age_h": 36},
        {"key": "offsite-copy", "unit": "offsite-copy", "scope": "system",
         "label": "Off-site copy", "what": "Sends an encrypted backup to the cloud"},
        {"key": "apt-daily-upgrade", "unit": "apt-daily-upgrade", "scope": "system",
         "label": "Security updates", "what": "Installs security fixes"},
    ],
}


def make_watch():
    """The test server's watch lists, checked the way a settings file is. A fresh copy each time."""
    return config.check_watch(copy.deepcopy(WATCH))


def copy_root(test):
    """A throwaway copy of the fixture tree that a test may change. Removed after the test."""
    tmp = tempfile.mkdtemp(prefix="nadi-test-")
    test.addCleanup(shutil.rmtree, tmp, True)
    dest = os.path.join(tmp, "root")
    shutil.copytree(FIXTURE_ROOT, dest)
    return dest


def write(root, path, text):
    full = os.path.join(root, path.lstrip("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as fh:
        fh.write(text)


def trust_serve(test, owner=0, sender="100.64.0.21"):
    """Make a request from this machine look like one Tailscale Serve passed on: the connection
    belongs to root, and Serve named a tailnet phone as the sender. The real checks read
    /proc/net/tcp and X-Forwarded-For; test_who.py tests those themselves."""
    import ipaddress
    from nadi import who
    for name, stand_in in (("socket_owner", lambda *args, **kwargs: owner),
                           ("_sent_from", lambda headers: ipaddress.ip_address(sender) if sender else None),
                           ("is_local", lambda address: str(address) in ("127.0.0.1", "100.64.0.10"))):
        test.addCleanup(setattr, who, name, getattr(who, name))
        setattr(who, name, stand_in)
