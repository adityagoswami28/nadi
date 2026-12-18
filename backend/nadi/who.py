"""Who is asking: tells one device on the tailnet from another, for actions only.

Reading the page needs no identity (where Nadi listens is what protects it). Pressing
a button does: the caller must be a device that belongs to a person named in
`[actions] allow`. Two ways a request can arrive:

- straight over the tailnet: the peer address is asked about with `tailscale whois`;
- through Tailscale Serve (the https address): the peer is this machine itself, and
  Serve adds the `Tailscale-User-Login` header after removing any the client sent.

What is trusted, and why:

- The peer address comes from the kernel (the TCP connection), never from a header.
- The login header is believed only when all of this holds:
    1. the settings say Serve is in use (`[actions] serve = true`);
    2. the peer is this machine itself;
    3. the program at the other end of the connection runs as root, which Tailscale does and
       an ordinary program does not. The kernel says who owns a connection (`/proc/net/tcp`);
    4. Serve says the request came from a tailnet device that is not this machine
       (`X-Forwarded-For`, which Serve writes itself, replacing any the client sent).
  From any other peer the header is ignored: anyone can type a header.
- Rules 3 and 4 are about other programs on the server. Without rule 3, any of them could
  connect to Nadi and type a login. Without rule 4, any of them could open the https address:
  Serve would then vouch for the server's own owner. The same goes for a program that
  connects to Nadi's tailnet address from the server itself: Tailscale answers "the owner"
  for the server's own address, so a peer address that is this machine's own is never asked about.
- What is left: a program that runs as root, and anything that runs as the owner's own user
  (it could start the agent without Nadi). Nadi must also not sit behind another proxy on
  this machine that runs as root and passes headers along.
- A device with a tag has no person behind it, so it is never allowed.

The answer for one tailnet address is kept for 5 minutes, so Tailscale is not asked on
every request. A request through Serve needs no program at all, so nothing is kept for it.
`/api/me` is asked once when the page opens and an action once per press, so none of this
runs on a timer.
"""

import errno
import ipaddress
import json
import socket
import threading
import time
from email.header import decode_header, make_header

from . import slow
from .actions import is_on

CACHE_S = 300.0         # how long Tailscale's answer about a device is believed
RETRY_S = 30.0          # when Tailscale could not say who it is, ask again this soon
CACHE_MAX = 64
WHOIS_TIMEOUT_S = 5

# The addresses Tailscale gives its devices. Any other peer (the home network, say) cannot
# be a tailnet device, so no program is run for it.
TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))

TCP_TABLE = "/proc/net/tcp"     # the kernel's list of TCP connections, with the user each belongs to
TCP_TABLE_MAX = 4 * 1024 * 1024
LOCAL_MAX = 64
LOCAL_NO_S = 60.0       # "not this machine's" is believed this long: an address can be added later

_local = {}             # address -> (is it one of this machine's own, good until on the monotonic clock or None)
_socket = socket.socket         # stood in for by the tests
_mono = time.monotonic
_lock = threading.Lock()
_asking = threading.Lock()      # one question to Tailscale at a time, however many requests wait
_cache = {}             # peer address -> (good until, on the monotonic clock; who it is, or None)


def forget():
    """Empty the caches (for the tests)."""
    with _lock:
        _cache.clear()
        _local.clear()


def socket_owner(peer_ip, peer_port, local_port, table=TCP_TABLE):
    """The user id that owns the other end of a connection from this machine to Nadi, or None
    when it cannot be told. Only IPv4 loopback: that is where Serve connects from.

    The kernel lists every TCP connection with the user it belongs to. The other end of ours
    is the line whose own address is the peer's and whose far address is Nadi's port.
    """
    try:
        packed = socket.inet_aton(str(peer_ip))
        mine = "%s:%04X" % (packed[::-1].hex().upper(), int(peer_port))      # the table writes addresses backwards
        far = ":%04X" % int(local_port)
        with open(table, encoding="ascii", errors="replace") as fh:
            text = fh.read(TCP_TABLE_MAX)
    except (OSError, ValueError, TypeError):
        return None
    found = None
    for line in text.split("\n")[1:]:
        fields = line.split()
        if len(fields) < 8 or fields[1].upper() != mine or not fields[2].upper().endswith(far):
            continue
        if not fields[7].isdigit() or found is not None:
            return None                                # not a number, or two lines that fit: do not guess
        found = int(fields[7])
    return found


def is_local(address):
    """Is this address one of this machine's own? A socket can be bound only to an address the
    machine has, so trying that is the question. No program is run and nothing is sent.

    Only the kernel's "no such address here" (EADDRNOTAVAIL) means another machine. Any other
    failure (out of sockets, refused by a sandbox) cannot tell, so the answer is "this machine",
    which is never believed, and it is not kept. "Another machine" is kept for a minute only,
    since the server may take that address later; "this machine" is kept."""
    address = str(address)
    now = _mono()
    with _lock:
        hit = _local.get(address)
        if hit is not None and (hit[1] is None or hit[1] > now):
            return hit[0]
    try:
        parsed = ipaddress.ip_address(address)
        probe = _socket(socket.AF_INET6 if parsed.version == 6 else socket.AF_INET, socket.SOCK_DGRAM)
    except (OSError, ValueError):
        return True                                    # cannot be told: treated as this machine, so not believed
    try:
        probe.bind((address, 0))
        found = True
    except OSError as exc:
        if exc.errno != errno.EADDRNOTAVAIL:
            return True                                # cannot be told: not believed, and not kept
        found = False
    finally:
        probe.close()
    with _lock:
        _local.pop(address, None)
        while len(_local) >= LOCAL_MAX:
            _local.pop(next(iter(_local)))
        _local[address] = (found, None if found else now + LOCAL_NO_S)
    return found


def _tailnet(address):
    return any(address in net for net in TAILNET if net.version == address.version)


def _sent_from(headers):
    """The tailnet device Serve says a request came from (`X-Forwarded-For`), or None when it
    names none, names something that is no tailnet address, or names this machine itself."""
    value = _header(headers, "X-Forwarded-For")
    if value is None:
        return None
    try:
        sender = ipaddress.ip_address(value.split(",")[-1].strip())     # the last one is the proxy's own word
    except ValueError:
        return None
    if sender.version == 6 and sender.ipv4_mapped is not None:
        sender = sender.ipv4_mapped
    if not _tailnet(sender) or is_local(sender):
        return None
    return sender


def _clean(text, limit=40):
    """A name for showing: one line, nothing unseen, not too long. None when nothing is left."""
    if not isinstance(text, str):
        return None
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())[:limit].strip()
    return text or None


def _first_name(display, login):
    """What to greet someone by: the first word of their name, else the part of the login before @."""
    name = _clean(display, 80)
    if name:
        return _clean(name.split(" ")[0])
    return _clean((login or "").split("@")[0])


def _header(headers, name):
    """One header's value. None when it is missing, empty, or sent more than once."""
    try:
        if hasattr(headers, "get_all"):
            values = headers.get_all(name) or []
        else:
            values = [v for k, v in dict(headers).items() if isinstance(k, str) and k.lower() == name.lower()]
    except Exception:  # noqa: BLE001
        return None
    if len(values) != 1 or not isinstance(values[0], str):
        return None
    value = values[0].strip()
    if not value or len(value) > 512:
        return None
    if value.startswith("=?"):
        # Serve writes a name with letters outside ASCII the way mail headers do (RFC 2047).
        try:
            value = str(make_header(decode_header(value))).strip()
        except Exception:  # noqa: BLE001
            return None
    return value or None


def parse_whois(text):
    """`tailscale whois --json` -> {"login", "name", "device", "tagged"}, or None when it says
    nothing usable."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    node = data.get("Node") if isinstance(data.get("Node"), dict) else {}
    user = data.get("UserProfile") if isinstance(data.get("UserProfile"), dict) else {}
    login = user.get("LoginName")
    login = login.strip().lower() if isinstance(login, str) else ""
    # Tailscale files every tagged device under one made-up user, "tagged-devices".
    tagged = bool(node.get("Tags")) or login == "tagged-devices"
    device = node.get("ComputedName")
    if not isinstance(device, str) or not device.strip():
        device = node.get("Name") if isinstance(node.get("Name"), str) else ""
        device = device.split(".")[0]                  # "phone.example.ts.net." -> "phone"
    if not login and not tagged:
        return None
    return {"login": login, "name": None if tagged else _first_name(user.get("DisplayName"), login),
            "device": _clean(device), "tagged": tagged}


def _whois(address):
    """Ask Tailscale about one tailnet address. None when it is not installed, too slow, does
    not know the address, or printed something that is not an answer."""
    res = slow.run(["tailscale", "whois", "--json", address], WHOIS_TIMEOUT_S)
    if res is None or res[0] != 0:
        return None
    return parse_whois(res[1])


def _lookup(address):
    """Who is behind a tailnet address, from the cache or from Tailscale."""
    def kept():
        with _lock:
            hit = _cache.get(address)
            return hit if hit and hit[0] > time.monotonic() else None

    hit = kept()
    if hit:
        return hit[1]
    # A burst of requests from one device (a page opening) asks Tailscale once: the rest wait
    # here and then find the answer kept.
    with _asking:
        hit = kept()
        if hit:
            return hit[1]
        found = _whois(address)
        with _lock:
            _cache.pop(address, None)
            while len(_cache) >= CACHE_MAX:
                _cache.pop(next(iter(_cache)))         # the oldest entry makes room
            # "Nobody" is believed for a shorter time: Tailscale may only have been restarting.
            _cache[address] = (time.monotonic() + (CACHE_S if found else RETRY_S), found)
    return found


class Answer(dict):
    """The body of `GET /api/me`, which also carries, outside the body, the login Tailscale
    vouched for (`login`): the one name of a person that no device or display name can borrow.
    It is never sent to the page."""
    login = None


def _answer(can_act, why, name=None, device=None, login=None):
    out = Answer(can_act=can_act, name=name, device=device, why=why)
    out.login = login
    return out


def _identify(peer_ip, headers, actions, conn):
    if not is_on(actions):
        return _answer(False, "not-enabled")           # nothing to press, so nobody is looked up
    allow = actions.get("allow") or []
    try:
        peer = ipaddress.ip_address(str(peer_ip).split("%")[0])     # "fe80::1%eth0": the part after % names a link
    except ValueError:
        return _answer(False, "unknown-device")
    if peer.version == 6 and peer.ipv4_mapped is not None:
        peer = peer.ipv4_mapped

    if peer.is_loopback:
        # Tailscale Serve, running on this machine, passes the request on and says who sent it.
        # It is believed only when the settings say Serve is in use, the connection belongs to
        # root (Tailscale, not some other program here), and Serve names a tailnet device
        # other than this machine as the sender. The reasons are at the top of this file.
        if actions.get("serve") is not True or conn is None or peer.version != 4:
            return _answer(False, "unknown-device")
        peer_port, local_port = conn
        if socket_owner(str(peer), peer_port, local_port) != 0:
            return _answer(False, "unknown-device")
        login = _header(headers, "Tailscale-User-Login")
        if login is None or _sent_from(headers) is None:
            return _answer(False, "unknown-device")
        login = login.lower()
        name = _first_name(_header(headers, "Tailscale-User-Name"), login)
        if login == "tagged-devices" or login not in allow:
            return _answer(False, "not-allowed", name)
        return _answer(True, None, name, login=login)

    if not _tailnet(peer):
        return _answer(False, "unknown-device")
    if is_local(peer):
        # A program on this machine that connected to Nadi's own tailnet address. Tailscale
        # would answer "the owner" for the server's own address, whoever the program belongs to.
        return _answer(False, "unknown-device")
    found = _lookup(str(peer))
    if found is None:
        return _answer(False, "unknown-device")
    if found["tagged"] or found["login"] not in allow:
        return _answer(False, "not-allowed", found["name"], found["device"])
    return _answer(True, None, found["name"], found["device"], login=found["login"])


def identify(peer_ip, headers, actions, conn=None):
    """Who a request comes from and whether it may act.

    `peer_ip` is the address the connection came from, `headers` the request's headers
    (a mapping; names are case-insensitive), `actions` the checked `[actions]` settings.
    `conn` is (the port the connection came from, the port it arrived on): with it, a
    connection from this machine can be traced to the program behind it. Without it, a
    request from this machine is never believed.
    Returns the body of `GET /api/me`:
        {"can_act": bool, "name": str | None, "device": str | None, "why": str | None}
    as an `Answer`, whose `login` is the login Tailscale vouched for when `can_act` is true.
    `why` says why not: "not-enabled", "unknown-device", "not-allowed"; None when allowed.
    Never raises.
    """
    try:
        return _identify(peer_ip, headers, actions, conn)
    except Exception:  # noqa: BLE001 - whatever went wrong, the answer is "no"
        return _answer(False, "unknown-device")
