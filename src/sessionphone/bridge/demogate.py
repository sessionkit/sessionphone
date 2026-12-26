"""The demo's one road out: a gate on localhost that knows one relay.

The demo profile lets any stranger chat and ring (bridge/demo.py), so its
process is the one a stranger's mail or audio is aimed at. Its fence
(sandbox-exec) can name a port on this machine and never a remote host: with
the relay's ports open in it, every host on the same network that listens on
one of them is open too. So the fence opens this gate and no remote port, and
the gate, in a fence of its own, carries two things to RELAY, the one name it
is started with:

  TCP   SOCKS5 with no login, CONNECT alone. The name asked for is RELAY,
        letter for letter, and the port one of TCP_PORTS: IMAP, SMTP, HTTPS.
        An address in place of a name is refused, the relay's own too.
  UDP   a datagram from a local port goes to RELAY's TURN_PORT, and only what
        comes back from there is handed back. A call's media goes this way,
        by the relay's TURN server.

Every other request ends with one SOCKS code and nothing sent on.

  public       the gate looks RELAY up itself, at each open, and takes an IPv4
               address of the public internet only: a resolver that answers
               with this machine, its network or its tailnet is refused.
  bounded      CONNS_MAX connections and FLOWS_MAX flows at once. A greeting
               that is not whole in GREETING_S, and a relay that does not take
               the connection in CONNECT_S, end it. A flow the demo has sent
               nothing on for IDLE_S is closed; a datagram over DATAGRAM_MAX
               is dropped.
  silent       the log has ports, sizes and times: never a name the demo asked
               for or a byte it sent. It is demoproxy's Log, so many lines a
               minute.

It imports the standard library and that Log only, so it runs in its fence
with no media pack:

    python -m sessionphone.bridge.demogate RELAY
"""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
import struct
import sys
import time

from sessionphone.bridge.demoproxy import Log

HOST, PORT = "127.0.0.1", 8896          # this gate: TCP and UDP, what the demo's fence opens
TCP_PORTS = frozenset((443, 465, 587, 993))
TURN_PORT = 3478

CONNS_MAX = 16          # core holds three to its relay, and a few more while it sends
FLOWS_MAX = 90          # one call is one flow, kept IDLE_S after its end: over democall.CALLS_MAX
GREETING_S = 10.0
CONNECT_S = 15.0
CLOSE_S = 5.0           # for what is written to go, once one end has closed
IDLE_S = 120.0          # a call sends many datagrams a second: this one is over
SWEEP_S = 15.0
DATAGRAM_MAX = 2048     # a call's own are under 1500
EARLY_MAX = 4           # datagrams kept while a flow's address is looked up
CHUNK = 65536

NAME = re.compile(r"(?=.{4,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")

VERSION, NO_LOGIN, NO_METHOD, CONNECT, BY_NAME = 5, 0, 0xFF, 1, 3
OPENED, NOT_ALLOWED, UNREACHABLE, NOT_A_COMMAND = 0, 2, 4, 7     # RFC 1928's reply codes


class Refused(Exception):
    """A request that goes nowhere: its reply CODE (None: it has had its
    answer), and WHY for the log."""

    def __init__(self, code: int | None, why: str) -> None:
        super().__init__(why)
        self.code, self.why = code, why


def public(address: str) -> bool:
    """Is ADDRESS an IPv4 address of the public internet? is_global is False
    for this machine, a private network and a tailnet's 100.64.0.0/10, and
    True for multicast."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


async def lookup(relay: str, port: int, kind: int) -> tuple[str, int]:
    """RELAY's address and PORT now: the first public one, or OSError."""
    found = await asyncio.get_running_loop().getaddrinfo(relay, port, family=socket.AF_INET, type=kind)
    for *_, where in found:
        if public(where[0]):
            return where[0], port
    raise OSError("the relay's name has no public address")


async def asked(reader, writer, relay: str) -> int:
    """Read a SOCKS5 greeting and request. -> the port to open on RELAY, or
    Refused. The login step is answered here, since a client waits for it."""
    version, count = await reader.readexactly(2)
    if version != VERSION:
        raise Refused(None, "not SOCKS5")
    if NO_LOGIN not in await reader.readexactly(count):
        writer.write(bytes((VERSION, NO_METHOD)))
        raise Refused(None, "it wants a login")
    writer.write(bytes((VERSION, NO_LOGIN)))
    version, command, _, kind = await reader.readexactly(4)
    if version != VERSION:
        raise Refused(NOT_ALLOWED, "not SOCKS5")
    if command != CONNECT:
        raise Refused(NOT_A_COMMAND, "not a CONNECT")
    if kind != BY_NAME:
        raise Refused(NOT_ALLOWED, "an address, not a name")
    name = await reader.readexactly((await reader.readexactly(1))[0])
    port, = struct.unpack("!H", await reader.readexactly(2))
    if name != relay.encode("ascii"):
        raise Refused(NOT_ALLOWED, "not the relay's name")
    if port not in TCP_PORTS:
        raise Refused(NOT_ALLOWED, f"port {port}")
    return port


async def pour(reader, writer) -> int:
    """READER into WRITER until it ends. -> how many bytes."""
    n = 0
    with contextlib.suppress(OSError):
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
            n += len(data)
    return n


class Flow(asyncio.DatagramProtocol):
    """One local port's datagrams to the relay's TURN server, and back."""

    def __init__(self, back, who, now: float) -> None:
        self.back, self.who, self.last = back, who, now
        self.early: list[bytes] = []        # sent before the way was open
        self.up = None
        self.out = self.home = 0

    def connection_made(self, transport) -> None:
        self.up = transport
        for data in self.early:
            transport.sendto(data)
        self.early.clear()

    def send(self, data: bytes, now: float) -> None:
        self.last = now
        if self.up is not None:
            self.up.sendto(data)
        elif len(self.early) < EARLY_MAX:
            self.early.append(data)
        else:
            return
        self.out += 1

    def datagram_received(self, data: bytes, addr) -> None:
        self.home += 1
        self.back.sendto(data, self.who)    # the socket is connected: from the TURN server alone

    def error_received(self, exc) -> None:
        pass                                # an ICMP answer: the call's own timers end it


class Gate(asyncio.DatagramProtocol):
    """The gate to RELAY. LOOKUP is lookup(), or a test's."""

    def __init__(self, relay: str, log=None, lookup=lookup, clock=time.monotonic) -> None:
        if not NAME.fullmatch(relay):
            raise ValueError("RELAY is a host's name in small letters, never an address")
        self.relay, self.lookup, self.clock = relay, lookup, clock
        self.log = log or Log()
        self.conns = 0
        self.flows: dict[tuple, Flow] = {}
        self.tasks: set[asyncio.Task] = set()
        self.down = None

    # ---- TCP

    async def connection(self, reader, writer) -> None:
        """One connection from the demo, from its greeting to its end."""
        if self.conns >= CONNS_MAX:
            self.log.line(f"tcp: refused, {self.conns} are open")
            writer.transport.abort()
            return
        self.conns += 1
        try:
            await self.carry(reader, writer)
        except Refused as e:
            self.log.line(f"tcp: refused, {e.why}")
            with contextlib.suppress(OSError):
                if e.code is not None:
                    self.reply(writer, e.code)
                await asyncio.wait_for(writer.drain(), GREETING_S)
        except (OSError, EOFError, TimeoutError) as e:
            self.log.line(f"tcp: ended before it was open ({type(e).__name__})")
        finally:
            self.conns -= 1
            writer.close()

    @staticmethod
    def reply(writer, code: int) -> None:
        writer.write(bytes((VERSION, code, 0, 1)) + bytes(6))

    async def carry(self, reader, writer) -> None:
        async with asyncio.timeout(GREETING_S):
            port = await asked(reader, writer, self.relay)
        try:
            async with asyncio.timeout(CONNECT_S):
                where = await self.lookup(self.relay, port, socket.SOCK_STREAM)
                up_reader, up_writer = await asyncio.open_connection(*where)
        except (OSError, TimeoutError) as e:
            raise Refused(UNREACHABLE, f"port {port} did not open ({type(e).__name__})") from None
        began = self.clock()
        self.log.line(f"tcp: open to port {port}, {self.conns} open")
        ways = [asyncio.ensure_future(pour(reader, up_writer)), asyncio.ensure_future(pour(up_reader, writer))]
        try:
            self.reply(writer, OPENED)
            await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
        finally:
            up_writer.close()               # either end closing ends both, once what is written has gone
            writer.close()
            if (await asyncio.wait(ways, timeout=CLOSE_S))[1]:
                up_writer.transport.abort()
                writer.transport.abort()
            out, home = await asyncio.gather(*ways, return_exceptions=True)
            self.log.line(f"tcp: port {port} closed after {self.clock() - began:.0f} s, {out} out, {home} home")

    # ---- UDP

    def connection_made(self, transport) -> None:
        self.down = transport

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) > DATAGRAM_MAX:
            self.log.line(f"udp: dropped a datagram of {len(data)}")
            return
        flow = self.flows.get(addr)
        if flow is None:
            self.sweep()
            if len(self.flows) >= FLOWS_MAX:
                self.log.line(f"udp: refused, {len(self.flows)} flows are open")
                return
            flow = self.flows[addr] = Flow(self.down, addr, self.clock())
            task = asyncio.ensure_future(self.open(flow))
            self.tasks.add(task)            # the loop keeps no strong reference to it
            task.add_done_callback(self.tasks.discard)
        flow.send(data, self.clock())

    def error_received(self, exc) -> None:
        pass

    async def open(self, flow: Flow) -> None:
        try:
            async with asyncio.timeout(CONNECT_S):
                where = await self.lookup(self.relay, TURN_PORT, socket.SOCK_DGRAM)
                await asyncio.get_running_loop().create_datagram_endpoint(lambda: flow, remote_addr=where)
            self.log.line(f"udp: a flow is open, {len(self.flows)} open")
        except (OSError, TimeoutError) as e:
            self.flows.pop(flow.who, None)
            self.log.line(f"udp: a flow did not open ({type(e).__name__})")

    def sweep(self) -> None:
        """Close each flow the demo has sent nothing on for IDLE_S."""
        now = self.clock()
        for who, flow in list(self.flows.items()):
            if flow.up is not None and now - flow.last >= IDLE_S:
                del self.flows[who]
                flow.up.close()
                self.log.line(f"udp: a flow closed, {flow.out} out, {flow.home} home")

    # ---- both

    async def listen(self, host: str = HOST, port: int = PORT):
        """Take HOST:PORT by TCP and UDP. -> the TCP server."""
        server = await asyncio.start_server(self.connection, host, port, family=socket.AF_INET)
        await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: self, local_addr=server.sockets[0].getsockname()[:2])
        return server

    async def run(self) -> None:
        async with await self.listen():
            self.log.line(f"demogate: listening on {HOST}:{PORT} for {self.relay}")
            while True:
                await asyncio.sleep(SWEEP_S)
                self.sweep()


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: python -m sessionphone.bridge.demogate RELAY")
    try:
        gate = Gate(sys.argv[1])
    except ValueError as e:
        sys.exit(f"demogate: {e}")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(gate.run())


if __name__ == "__main__":
    main()
