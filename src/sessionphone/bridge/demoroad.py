"""The demo's side of its gate: nothing it sends goes another way.

bridge/demogate.py is the one road out of the demo's fence. This module puts
the demo on it, and refuses to go online anywhere else:

  the gate     DC_GATE names it, on this machine. It is asked three things it
               must refuse before core is told of it (not_ours): any other
               SOCKS server on that port would be a door to everywhere.
  core         IMAP, SMTP and HTTPS go by core's own SOCKS5 setting (through).
  the TURN     core gives a call's servers only once it has looked their name
  login        up, and the demo's fence has no resolver: that socket is all of
               Bonjour, a router's port mapping too. So the login is read here,
               by IMAP through the gate, where core reads it (Turn). An entry
               that names another host or port than the relay's own is no login.
  the answer   leaves with the relay's address alone (relayed_only). aiortc
               lists every address of this machine, a tailnet's too, and any
               stranger who rings gets the answer.

It imports the standard library only, so `setup` can ask it on the light core.
"""
from __future__ import annotations

import imaplib
import ipaddress
import os
import re
import socket
import ssl
import struct
import threading
import time
from collections.abc import Callable, Mapping

GATE = re.compile(r"127\.0\.0\.1:([1-9]\d{0,4})")
WAIT_S = 15.0                   # one answer of the gate's, or of the relay's through it
IMAP_PORT = 993
ENTRY = "/shared/vendor/deltachat/turn"     # the relay's own: host:port:expiry:password
ENTRY_IS = re.compile(rb"([a-z0-9.-]+):(\d{1,5}):(\d{1,12}):([A-Za-z0-9+/=]+)")
TURN_PORT = 3478
DAY_S = 86400.0                 # a login with less than this left is read again
LEAST_S = 900.0                 # and one with less than this is not used: a call is three minutes

NOT_ALLOWED = 2                 # RFC 1928: what our gate says to a name, a port or an address not its own
NOWHERE = "gate-check.invalid"  # RFC 2606: a name nobody has
TAILNET = "100.64.0.1"

Gate = tuple[str, int]


class NoRoad(Exception):
    """The demo has no road out that is known to be its gate: it does not go
    online, or does not take the call. Says why, and quotes nobody."""


def gate_of(environ: Mapping[str, str] | None = None) -> Gate:
    """DC_GATE as (host, port). Raises NoRoad when it is unset or not a port
    on this machine."""
    found = GATE.fullmatch((os.environ if environ is None else environ).get("DC_GATE", ""))
    if not found or int(found[1]) > 65535:
        raise NoRoad("the demo profile needs DC_GATE=127.0.0.1:PORT, the port of its gate "
                     "(python -m sessionphone.bridge.demogate RELAY)")
    return "127.0.0.1", int(found[1])


def exactly(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        more = sock.recv(n - len(data))
        if not more:
            raise OSError("it closed the connection")
        data += more
    return data


def ask(gate: Gate, host: str, port: int) -> tuple[int, socket.socket]:
    """Ask GATE for HOST and PORT. -> its SOCKS code, 0 for opened, and the
    socket, which the caller closes. An IPv4 address is asked for as one."""
    sock = socket.create_connection(gate, WAIT_S)
    try:
        sock.sendall(b"\5\1\0")
        if exactly(sock, 2) != b"\5\0":
            raise OSError("it does not speak SOCKS5 without a login")
        try:
            where = b"\1" + ipaddress.IPv4Address(host).packed
        except ValueError:
            where = b"\3" + bytes((len(host),)) + host.encode("ascii")
        sock.sendall(b"\5\1\0" + where + struct.pack("!H", port))
        code = exactly(sock, 10)[1]
    except BaseException:
        sock.close()
        raise
    return code, sock


def not_ours(gate: Gate, relay: str | None = None) -> str | None:
    """Is what listens at GATE our gate? It is asked for a name nobody has, a
    tailnet's address and, when RELAY is known, a port of the relay's that a
    demo never needs. Ours refuses each by rule, with nothing looked up. ->
    None, or why it is not taken for ours."""
    asks = [(NOWHERE, IMAP_PORT), (TAILNET, 443)] + ([(relay, 22)] if relay else [])
    for host, port in asks:
        try:
            code, sock = ask(gate, host, port)
        except OSError as e:
            return f"no gate answers at {gate[0]}:{gate[1]} ({type(e).__name__})"
        sock.close()
        if code != NOT_ALLOWED:
            return (f"what answers at {gate[0]}:{gate[1]} is not the demo's gate: asked for "
                    f"{host} port {port}, it said {code}, not {NOT_ALLOWED}")
    return None


def refuses(gate: Gate, relay: str) -> bool:
    """Our gate, for another relay than RELAY: it says 2 to the port the demo
    lives by. Nothing would leak, but the demo would never come online and say
    no more than that. A relay that is down, or slow, is no refusal: core waits
    for it."""
    try:
        code, sock = ask(gate, relay, IMAP_PORT)
    except OSError:
        return False
    sock.close()
    return code == NOT_ALLOWED


def through(account, gate: Gate) -> None:
    """Core's every connection by GATE, set before it goes online. Raises
    NoRoad when core did not keep it."""
    want = {"proxy_url": f"socks5://{gate[0]}:{gate[1]}", "proxy_enabled": "1"}
    for key, value in want.items():
        try:
            account.set_config(key, value)
            kept = str(account.get_config(key) or "").strip()
        except Exception as e:  # noqa: BLE001 - any failure refuses the start
            raise NoRoad(f"core did not take {key} ({type(e).__name__})") from None
        if kept != value:
            raise NoRoad(f"core did not keep {key}")


def login_of(account) -> tuple[str, str]:
    """The account's address and password, from core. Raises NoRoad."""
    try:
        first = account.list_transports()[0]
        address, password = str(first["addr"]), str(first["password"])
    except Exception as e:  # noqa: BLE001 - said by its kind: the row holds a password
        raise NoRoad(f"core gave no login ({type(e).__name__})") from None
    if "@" not in address or not password:
        raise NoRoad("core gave no login")
    return address, password


def relay_of(account) -> str:
    """The name of the relay the account is on."""
    return login_of(account)[0].rpartition("@")[2].lower()


def first(account) -> None:
    """Before the demo's account goes online, for `setup`, `link` and the
    bot's start: the gate is ours, and core is on it. Raises NoRoad."""
    gate = gate_of()
    relay = relay_of(account) if account.is_configured() else None
    why = not_ours(gate, relay)
    if why:
        raise NoRoad(why)
    if relay and refuses(gate, relay):
        raise NoRoad(f"the gate at {gate[0]}:{gate[1]} refuses {relay} port {IMAP_PORT}: this account "
                     "is on that relay, and the gate was started for another")
    through(account, gate)


class Imap(imaplib.IMAP4_SSL):
    """An IMAP connection to the relay through the gate."""

    def __init__(self, gate: Gate, relay: str) -> None:
        self.gate = gate
        super().__init__(relay, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=WAIT_S)

    def _create_socket(self, timeout):
        code, sock = ask(self.gate, self.host, self.port)
        if code:
            sock.close()
            raise OSError(f"the gate said {code}")
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def read_entry(gate: Gate, relay: str, address: str, password: str) -> bytes:
    """What RELAY's IMAP server says of its TURN server, as it says it."""
    with Imap(gate, relay) as imap:             # its end is a LOGOUT
        imap.login(address, password)
        imap.xatom("GETMETADATA", '""', f"({ENTRY})")
        said = imap.response("METADATA")[1] or []
    return b" ".join(part for item in said if item
                     for part in (item if isinstance(item, tuple) else (item,)))


def login_in(said: bytes, relay: str) -> tuple[str, str]:
    """The TURN login in SAID: (the user, which is when it ends, and the
    password). Raises NoRoad for none, or for a server the gate does not
    reach: another host's, or another port."""
    found = ENTRY_IS.search(said)
    if not found:
        raise NoRoad("the relay names no TURN server")
    if found[1].decode() != relay or int(found[2]) != TURN_PORT:
        raise NoRoad(f"the relay's TURN server is not itself on port {TURN_PORT}")
    return found[3].decode(), found[4].decode()


class Turn:
    """The relay's TURN login, read when a call needs it and kept. servers()
    may take WAIT_S and more: never on the loop that carries the calls."""

    def __init__(self, account, gate: Gate, log: Callable[[str], None],
                 read=read_entry, clock: Callable[[], float] = time.time) -> None:
        self.account, self.gate, self.log, self.read, self.clock = account, gate, log, read, clock
        self.kept: tuple[str, str] | None = None
        self.lock = threading.Lock()        # two rings at once read it once

    def left(self) -> float:
        """How many seconds the kept login is good for."""
        return float(self.kept[0]) - self.clock() if self.kept else 0.0

    def servers(self) -> list[dict[str, str]]:
        """A call's servers, as core would give them: the gate, with the
        relay's login. Raises NoRoad when there is no login to use."""
        with self.lock:
            if self.left() < DAY_S:
                self._renew()
            user, password = self.kept
        return [{"urls": f"turn:{self.gate[0]}:{self.gate[1]}?transport=udp",
                 "username": user, "credential": password}]

    def _renew(self) -> None:
        try:
            address, password = login_of(self.account)
            relay = address.rpartition("@")[2].lower()
            self.kept = login_in(self.read(self.gate, relay, address, password), relay)
        except (NoRoad, OSError, imaplib.IMAP4.error) as e:
            why = str(e) if isinstance(e, NoRoad) else type(e).__name__     # an IMAP error quotes the server
            if self.left() < LEAST_S:
                raise NoRoad(f"no TURN login: {why}") from None
            self.log(f"DEMO: the TURN login was not renewed ({why}); the one kept is good for {self.left():.0f} s")
            return
        if self.left() < LEAST_S:
            raise NoRoad("the relay's TURN login has ended")
        self.log(f"DEMO: the relay's TURN login is read, good for {self.left() / 3600:.0f} h")


ADDRESS = re.compile(r"\d+(?:\.\d+){3}|[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,}")     # IPv4's and IPv6's, and more
NOT_ADDRESSES = re.compile(r"(?m)^a=(?:fingerprint|ice-ufrag|ice-pwd|extmap|ssrc|msid):.*$")  # these have colons of their own


def relayed_only(sdp: str) -> str:
    """SDP with the relayed candidates alone, each with no word of the port
    behind it, and that address in place of this machine's own. Raises NoRoad
    when a part of the call has none, or when an address is left that is
    neither a relayed one nor 0.0.0.0."""
    parts = re.split(r"(?m)^(?=m=)", sdp)
    out, known = [parts[0]], {"0.0.0.0"}
    for part in parts[1:]:
        lines, relayed = [], None
        for line in part.splitlines():
            if line.startswith("a=candidate:"):
                words = line.split()
                if "typ" not in words or words[words.index("typ") + 1] != "relay":
                    continue
                relayed = relayed or (words[4], words[5])
                known.add(words[4])
                line = " ".join(words[:8]) + " raddr 0.0.0.0 rport 0"
            lines.append(line)
        if relayed is None:
            raise NoRoad("the relay gave this call no address")
        host, port = relayed
        lines[0] = re.sub(r"^(m=\S+ )\d+", rf"\g<1>{port}", lines[0])
        lines = [f"c=IN IP4 {host}" if line.startswith("c=")
                 else "a=rtcp:9 IN IP4 0.0.0.0" if line.startswith("a=rtcp:") else line for line in lines]
        out.append("\r\n".join(lines) + "\r\n")
    whole = "".join(out)
    if len(parts) < 2 or set(ADDRESS.findall(NOT_ADDRESSES.sub("", whole))) - known:
        raise NoRoad("the answer names an address that is not the relay's")
    return whole
