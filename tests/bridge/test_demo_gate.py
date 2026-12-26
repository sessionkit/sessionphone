"""The demo's gate: one relay, four TCP ports, one UDP port, nothing else.

bridge/demogate.py is the one road out of the demo's fence. What is pinned:

  one name     SOCKS5 CONNECT to the relay's name on TCP_PORTS is carried;
               another name, an address, another port, another command, a
               login, another protocol each end with nothing looked up.
  public       a relay's name that answers with this machine, a private
               network, a tailnet or multicast is not opened.
  one door     a datagram goes to the relay's TURN port, and comes back to the
               local port that sent it, and to no other.
  bounded      a slow greeting, too many connections, too many flows, a long
               datagram, a quiet flow.
  the log      never a name that was asked for.

The gate runs for real on a port of this machine's choosing. The relay is a
stand-in on localhost, handed in by the lookup.
"""
import asyncio
import contextlib
import socket
import struct
import subprocess
import sys

import anyport
import pytest

from sessionphone.bridge import democall, demogate

G = demogate
RELAY = "relay.example"
HELLO = b"\5\1\0"


class Lines:
    def __init__(self):
        self.lines = []

    def line(self, text):
        self.lines.append(text)

    @property
    def text(self):
        return "\n".join(self.lines)


class Echo(asyncio.DatagramProtocol):
    """A TURN server's stand-in: says back what it hears, and who asked."""

    def __init__(self):
        self.heard = []

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.heard.append((addr, data))
        self.transport.sendto(b"back:" + data, addr)


class Local(asyncio.DatagramProtocol):
    """One of the demo's own ports."""

    def __init__(self):
        self.got = asyncio.Queue()

    def datagram_received(self, data, addr):
        self.got.put_nowait(data)


class Rig:
    """A gate on a port of its own, and the relay behind it."""

    async def __aenter__(self):
        self.asked, self.log, self.now = [], Lines(), 100.0
        self.relay = await asyncio.start_server(self.answer, "127.0.0.1", 0)
        loop = asyncio.get_running_loop()
        self.udp, self.echo = await loop.create_datagram_endpoint(Echo, local_addr=("127.0.0.1", 0))
        self.gate = G.Gate(RELAY, self.log, self.lookup, lambda: self.now)
        self.server = await anyport.listen(self.gate)
        self.at = self.server.sockets[0].getsockname()
        self.locals = []
        return self

    async def __aexit__(self, *exc):
        for t in [*self.locals, self.udp, self.gate.down, *(f.up for f in self.gate.flows.values() if f.up)]:
            t.close()
        self.server.close()
        self.relay.close()

    async def lookup(self, relay, port, kind):
        self.asked.append((relay, port, kind))
        return (self.udp.get_extra_info("sockname") if kind == socket.SOCK_DGRAM
                else self.relay.sockets[0].getsockname())

    async def answer(self, reader, writer):
        with contextlib.suppress(OSError):
            while data := await reader.read(100):
                writer.write(b"relay:" + data)
                if data == b"bye":
                    break
        writer.close()

    async def open(self):
        return await asyncio.open_connection(*self.at)

    async def request(self, data, hello=HELLO):
        """-> what the gate says to HELLO and DATA, whole, and the streams."""
        reader, writer = await self.open()
        writer.write(hello)
        first = await reader.read(2)
        if not data:
            return first, reader, writer
        writer.write(data)
        return first + await reader.read(10), reader, writer

    async def local(self):
        t, p = await asyncio.get_running_loop().create_datagram_endpoint(Local, remote_addr=self.at)
        self.locals.append(t)
        return t, p


def connect(name=RELAY, port=993, command=1, version=5):
    return bytes((version, command, 0, 3, len(name))) + name.encode() + struct.pack("!H", port)


def run(go):
    """GO(rig) on a loop of its own, inside ten seconds."""
    async def main():
        async with asyncio.timeout(10), Rig() as rig:
            return await go(rig)
    return asyncio.run(main())


# ---- TCP

@pytest.mark.parametrize("port", [443, 465, 587, 993])
def test_the_relays_four_ports_are_carried(port):
    async def go(rig):
        said, reader, writer = await rig.request(connect(port=port))
        assert said == b"\5\0" + b"\5\0\0\1" + bytes(6)
        writer.write(b"hello")
        assert await reader.read(100) == b"relay:hello"
        writer.write(b"bye")
        assert await reader.read(-1) == b"relay:bye"        # and the relay's end closes the demo's
        assert rig.asked == [(RELAY, port, socket.SOCK_STREAM)]
    run(go)


ADDRESS = b"\5\1\0\1" + socket.inet_aton("100.64.0.9") + struct.pack("!H", 993)
SIX = b"\5\1\0\4" + bytes(15) + b"\1" + struct.pack("!H", 993)


@pytest.mark.parametrize("data, code", [
    (connect("mail.example"), 2), (connect("a" + RELAY), 2), (connect(RELAY + "."), 2),
    (connect(RELAY.upper()), 2), (connect(RELAY + "\0"), 2), (connect(""), 2), (connect("100.64.0.9"), 2),
    (connect(port=22), 2), (connect(port=25), 2), (connect(port=0), 2), (connect(port=8890), 2), (connect(port=3478), 2),
    (ADDRESS, 2), (SIX, 2),
    (connect(command=2), 7), (connect(command=3), 7), (connect(version=4), 2),
])
def test_anything_else_is_refused_and_nothing_is_looked_up(data, code):
    async def go(rig):
        said, reader, _ = await rig.request(data)
        assert said == b"\5\0" + bytes((5, code, 0, 1)) + bytes(6)
        assert await reader.read(-1) == b""
        assert rig.asked == []
    run(go)


@pytest.mark.parametrize("hello, said", [
    (b"\5\1\2", b"\5\xff"),             # it wants a login
    (b"\5\0", b"\5\xff"),
    (b"\4\1\0", b""), (b"GET / HTTP/1.1\r\n\r\n", b""), (b"\0\0\0", b""),
])
def test_another_protocol_or_a_login_ends_at_the_greeting(hello, said):
    async def go(rig):
        first, reader, _ = await rig.request(b"", hello)
        with contextlib.suppress(ConnectionResetError):     # bytes the gate never read reset it
            first += await reader.read(-1)
        assert first == said
        assert rig.asked == []
    run(go)


def test_a_relay_that_does_not_answer_is_said_and_ends():
    async def go(rig):
        async def none(*_):
            raise OSError("no")
        rig.gate.lookup = none
        said, reader, _ = await rig.request(connect())
        assert said[2:4] == b"\5\4" and await reader.read(-1) == b""
        assert rig.gate.conns == 0
    run(go)


def test_a_lookup_that_hangs_is_given_up(monkeypatch):
    monkeypatch.setattr(G, "CONNECT_S", 0.1)

    async def go(rig):
        async def hangs(*_):
            await asyncio.sleep(60)
        rig.gate.lookup = hangs
        said, reader, _ = await rig.request(connect())
        assert said[2:4] == b"\5\4" and await reader.read(-1) == b""
        a, _ = await rig.local()
        a.sendto(b"one")
        while "udp: a flow did not open" not in rig.log.text:
            await asyncio.sleep(0.01)
        assert not rig.gate.flows and rig.gate.conns == 0
    run(go)


def test_a_demo_that_takes_nothing_does_not_hold_its_place(monkeypatch):
    monkeypatch.setattr(G, "CLOSE_S", 0.1)

    async def go(rig):
        async def floods(reader, writer):
            writer.write(bytes(1 << 24))
            writer.close()
        flood = await asyncio.start_server(floods, "127.0.0.1", 0)

        async def there(*_):
            return flood.sockets[0].getsockname()
        rig.gate.lookup = there
        with socket.create_connection(rig.at) as s:     # it asks, and never reads
            s.sendall(HELLO + connect())
            while "open to port" not in rig.log.text:
                await asyncio.sleep(0.01)
            s.shutdown(socket.SHUT_WR)
            while rig.gate.conns:
                await asyncio.sleep(0.01)
        flood.close()
    run(go)


@pytest.mark.parametrize("sent", [b"", b"\5", HELLO, HELLO + connect()[:7]])
def test_a_slow_greeting_is_ended(sent, monkeypatch):
    monkeypatch.setattr(G, "GREETING_S", 0.1)

    async def go(rig):
        reader, writer = await rig.open()
        writer.write(sent)
        await reader.read(-1)               # it ends, or run()'s ten seconds do
        assert rig.asked == [] and rig.gate.conns == 0
    run(go)


def test_so_many_connections_at_once_and_a_closed_one_gives_its_place(monkeypatch):
    monkeypatch.setattr(G, "CONNS_MAX", 2)

    async def go(rig):
        held = [await rig.request(connect()) for _ in range(2)]
        with contextlib.suppress(ConnectionResetError):
            reader, _ = await rig.open()
            assert await reader.read(-1) == b""
        held[0][2].close()
        while rig.gate.conns == 2:
            await asyncio.sleep(0.01)
        said, _, _ = await rig.request(connect())
        assert said[2:4] == b"\5\0"
    run(go)


# ---- the name and its address

@pytest.mark.parametrize("address, yes", [
    ("77.42.49.41", True), ("1.1.1.1", True),
    ("127.0.0.1", False), ("10.1.2.3", False), ("172.16.0.1", False), ("192.168.1.1", False),
    ("169.254.1.1", False), ("100.64.0.1", False), ("100.101.2.3", False), ("100.127.255.254", False),
    ("224.0.0.1", False), ("239.1.1.1", False), ("255.255.255.255", False), ("0.0.0.0", False),
    ("::1", False), ("::ffff:1.1.1.1", False), ("2606:4700::1111", False), ("64:ff9b::6440:1", False), ("", False),
])
def test_public_is_the_internets_ipv4_alone(address, yes):
    assert G.public(address) is yes


@pytest.mark.parametrize("found, where", [
    (["100.64.0.9"], None), (["127.0.0.1", "192.168.1.1"], None), ([], None),
    (["100.64.0.9", "77.42.49.41"], "77.42.49.41"),
])
def test_a_name_is_opened_at_a_public_address_or_not_at_all(found, where, monkeypatch):
    async def go():
        async def answers(name, port, *, family, type):
            assert (name, port, family) == (RELAY, 993, socket.AF_INET)
            return [(family, type, 6, "", (a, port)) for a in found]
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", answers)
        return await G.lookup(RELAY, 993, socket.SOCK_STREAM)
    if where:
        assert asyncio.run(go()) == (where, 993)
    else:
        with pytest.raises(OSError, match="no public address"):
            asyncio.run(go())


@pytest.mark.parametrize("relay", ["", "localhost", "relay", "1.1.1.1", "::1", "Relay.example", "a b.example",
                                   "relay.example\n", "-a.example", "relay.example:993", "x" * 64 + ".example"])
def test_the_relay_is_a_name(relay):
    with pytest.raises(ValueError):
        G.Gate(relay)


def test_it_starts_with_a_relay_or_says_how():
    def start(*args):
        return subprocess.run([sys.executable, "-I", "-m", "sessionphone.bridge.demogate", *args],
                              check=False, capture_output=True, text=True, timeout=30)
    assert "usage" in start().stderr and start("127.0.0.1").returncode == 1


# ---- UDP

def test_a_datagram_goes_to_the_relay_and_its_answer_to_the_port_that_sent_it():
    async def go(rig):
        (a, at_a), (b, at_b) = await rig.local(), await rig.local()
        a.sendto(b"one")
        a.sendto(b"two")                    # before the way is open: kept, in order
        assert [await at_a.got.get(), await at_a.got.get()] == [b"back:one", b"back:two"]
        b.sendto(b"three")
        assert await at_b.got.get() == b"back:three"
        assert at_a.got.empty() and at_b.got.empty()
        assert rig.asked == [(RELAY, 3478, socket.SOCK_DGRAM)] * 2
        assert len({addr for addr, _ in rig.echo.heard}) == 2
    run(go)


def test_only_the_relay_is_handed_back():
    async def go(rig):
        a, at_a = await rig.local()
        a.sendto(b"one")
        await at_a.got.get()
        flow = next(iter(rig.gate.flows.values()))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
            other.sendto(b"forged", flow.up.get_extra_info("sockname"))
        a.sendto(b"two")
        assert await at_a.got.get() == b"back:two"
    run(go)


def test_a_long_datagram_is_dropped():
    async def go(rig):
        a, at_a = await rig.local()
        a.sendto(bytes(G.DATAGRAM_MAX + 1))
        a.sendto(bytes(G.DATAGRAM_MAX))
        assert len(await at_a.got.get()) == G.DATAGRAM_MAX + len(b"back:")
        assert len(rig.echo.heard) == 1
    run(go)


def test_so_many_flows_at_once_and_a_quiet_one_gives_its_place(monkeypatch):
    monkeypatch.setattr(G, "FLOWS_MAX", 2)

    async def go(rig):
        held = [await rig.local() for _ in range(3)]
        for t, p in held[:2]:
            t.sendto(b"x")
            await p.got.get()
        held[2][0].sendto(b"over")
        await asyncio.sleep(0.05)
        assert len(rig.gate.flows) == 2 and held[2][1].got.empty()
        rig.now += G.IDLE_S - 1
        held[1][0].sendto(b"still here")
        await held[1][1].got.get()
        held[2][0].sendto(b"a second early")
        await asyncio.sleep(0.05)
        assert held[2][1].got.empty()
        rig.now += 1                        # the first has been quiet for IDLE_S, the second has not
        held[2][0].sendto(b"now")
        assert await held[2][1].got.get() == b"back:now"
        assert len(rig.gate.flows) == 2 and len(rig.asked) == 3
    run(go)


def test_a_flow_that_does_not_open_is_forgotten():
    async def go(rig):
        good = rig.gate.lookup

        async def none(*_):
            raise OSError("no")
        rig.gate.lookup = none
        a, at_a = await rig.local()
        a.sendto(b"one")
        while "udp: a flow did not open" not in rig.log.text:
            await asyncio.sleep(0.01)
        assert not rig.gate.flows
        rig.gate.lookup = good
        a.sendto(b"two")
        assert await at_a.got.get() == b"back:two"
    run(go)


# ---- its log, its numbers

def test_the_log_never_has_a_name_that_was_asked_for():
    async def go(rig):
        await rig.request(connect("secret.example"))
        await rig.request(connect("secret.example", port=22))
        _, _, writer = await rig.request(connect())
        writer.write(b"secret")
        writer.close()
        while "closed" not in rig.log.text:
            await asyncio.sleep(0.01)
        assert "secret" not in rig.log.text
        assert "tcp: port 993 closed after 0 s, 6 out" in rig.log.text
    run(go)


def test_the_numbers_hold_a_demos_calls():
    assert (G.HOST, G.PORT) == ("127.0.0.1", 8896)
    assert frozenset((443, 465, 587, 993)) == G.TCP_PORTS
    ended = democall.CALLS_MAX * G.IDLE_S / democall.CALL_MAX_S     # calls that are over, and their flows not yet
    assert G.FLOWS_MAX > democall.CALLS_MAX + ended
