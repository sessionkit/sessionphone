"""A caller's packets that reach our relay from an address he did not name are
read: from another port by aioice, from the relay's own address by ours
(bridge/relay_unnamed.py).

Real aioice Connections, and a small TURN server over 127.0.0.1 that does as the
real one does: channel data from an address with a channel, a Data indication
from one that is only let in, nothing from the rest.
"""
import asyncio
import contextlib
import struct
import types

import aioice
import aioice.ice
import pytest
from aioice import stun, turn

from sessionphone.bridge import calls, relay_unnamed  # calls installs it

M, K = stun.Method, stun.Class
HOME = "127.0.0.1"


@pytest.fixture(autouse=True)
def _as_the_bot(monkeypatch):
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda use_ipv4, use_ipv6: [HOME])
    monkeypatch.setattr(stun, "RETRY_RTO", 0.5)


class Lent(asyncio.DatagramProtocol):
    """The port lent to our side."""

    def __init__(self, server):
        self.server = server

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        s = self.server
        if addr in s.channels.values():
            n, = (k for k, v in s.channels.items() if v == addr)
            s.kinds.append("channel")
            s.transport.sendto(struct.pack("!HH", n, len(data)) + data, s.client)
        elif addr[0] in s.let_in:
            s.kinds.append("indication")
            s.transport.sendto(indication(data, addr), s.client)


def indication(data, addr):
    m = stun.Message(message_method=M.DATA, message_class=K.INDICATION)
    m.attributes["XOR-PEER-ADDRESS"], m.attributes["DATA"] = addr, data
    return bytes(m)


class Server(asyncio.DatagramProtocol):
    """A TURN server for one client, no password asked."""

    def __init__(self, silent=()):
        self.channels, self.let_in, self.silent = {}, set(), silent
        self.kinds, self.asked, self.peers = [], [], []

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.client = addr
        if turn.is_channel_data(data):
            n, size = struct.unpack("!HH", data[:4])
            self.lent.sendto(data[4:4 + size], self.channels[n])
            return
        ask = stun.parse_message(data)
        self.asked.append(ask.message_method)
        if ask.message_method in self.silent:
            return
        asyncio.ensure_future(self.answer(ask, addr))

    async def answer(self, ask, addr):
        yes = stun.Message(message_method=ask.message_method, message_class=K.RESPONSE,
                           transaction_id=ask.transaction_id)
        if ask.message_method == M.ALLOCATE:
            self.lent, _p = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: Lent(self), local_addr=(HOME, 0))
            yes.attributes["XOR-RELAYED-ADDRESS"] = self.lent.get_extra_info("sockname")
            yes.attributes["LIFETIME"] = 600
            yes.attributes["XOR-MAPPED-ADDRESS"] = addr
        elif ask.message_method == M.REFRESH:
            yes.attributes["LIFETIME"] = ask.attributes["LIFETIME"]
        else:
            peer = ask.attributes["XOR-PEER-ADDRESS"]
            self.let_in.add(peer[0])
            self.peers.append(peer)
            if ask.message_method == M.CHANNEL_BIND:
                self.channels[ask.attributes["CHANNEL-NUMBER"]] = peer
        self.transport.sendto(bytes(yes), addr)


@contextlib.asynccontextmanager
async def server(**kw):
    transport, s = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: Server(**kw), local_addr=(HOME, 0))
    try:
        yield s, transport.get_extra_info("sockname")
    finally:
        transport.close()
        if hasattr(s, "lent"):
            s.lent.close()


async def call(named=(HOME, 9)):
    """A call to a bot that has its relay alone, whose caller names NAMED and sends
    from HOME, which is the relay's address too. -> how it ended, the server."""
    async with server() as (s, where):
        bot = aioice.Connection(ice_controlling=False, use_ipv6=False, turn_server=where,
                                transport_policy=aioice.TransportPolicy.RELAY)
        him = aioice.Connection(ice_controlling=True, use_ipv6=False)
        await asyncio.gather(bot.gather_candidates(), him.gather_candidates())
        for x, y in ((bot, him), (him, bot)):
            x.remote_username, x.remote_password = y.local_username, y.local_password
        his, = him.local_candidates
        if named:                                       # nobody is there
            his = aioice.Candidate.from_sdp(his.to_sdp().replace(f"{HOME} {his.port}", f"{named[0]} {named[1]}"))
        await bot.add_remote_candidate(his)
        for c in bot.local_candidates:
            assert c.type == "relay"
            await him.add_remote_candidate(c)
        await bot.add_remote_candidate(None)
        await him.add_remote_candidate(None)
        ways = [asyncio.create_task(x.connect()) for x in (bot, him)]
        try:
            _done, waits = await asyncio.wait(ways, timeout=3)
            if waits:
                return "checking", s
            await him.send(b"hello")
            await bot.send(await bot.recv() + b" back")
            return (await him.recv()).decode(), s
        finally:
            for t in ways:
                t.cancel()
            await bot.close()
            await him.close()


OTHER = ("192.0.2.7", 9)


@pytest.mark.parametrize("named", [(HOME, 9), OTHER], ids=["another port", "another address"])
def test_a_caller_from_where_he_did_not_name_is_heard(named):
    how, s = asyncio.run(call(named))
    assert how == "hello back"
    assert "indication" in s.kinds                      # it did come that way
    assert s.kinds[-1] == "channel"                     # and our answer bound a channel to it


def test_without_it_the_relays_own_address_stays_at_checking(monkeypatch):
    """aioice alone. When this fails, aioice lets the relay in itself: take ours away."""
    monkeypatch.setattr(turn.TurnClientMixin, "refresh", relay_unnamed._refresh)
    how, s = asyncio.run(call(OTHER))
    assert how == "checking" and s.kinds == []


def test_an_address_nobody_let_in_is_not_read():
    p = turn.TurnClientUdpProtocol(PEER, None, None, 600, 500)
    p.receiver, got = types.SimpleNamespace(datagram_received=lambda *a: got.append(a)), []
    p.datagram_received(indication(b"hello", PEER), PEER)
    assert got == []


def test_a_caller_from_the_port_he_named_is_heard_as_before():
    how, s = asyncio.run(call(named=None))
    assert how == "hello back" and s.kinds[-1] == "channel"


def test_the_servers_own_address_is_let_in():
    """His app got its relay path after its offer had gone: same server, a port of its own."""
    async def go():
        async with server() as (s, where):
            t, _p = await turn.create_turn_endpoint(asyncio.DatagramProtocol, where, None, None)
            await asyncio.sleep(0.05)
            try:
                return list(s.asked), s.peers, t.get_extra_info("sockname")
            finally:
                t.close()
                await asyncio.sleep(0.05)
    asked, peers, lent = asyncio.run(go())
    assert asked == [M.ALLOCATE, M.CREATE_PERMISSION] and peers == [lent]


@pytest.mark.parametrize("silent", [(), (M.CREATE_PERMISSION,)])
def test_the_lent_port_is_refreshed_whatever_the_server_says(monkeypatch, silent):
    monkeypatch.setattr(relay_unnamed, "ALLOW_S", 0.1)

    async def go():
        async with server(silent=silent) as (s, where):
            monkeypatch.setattr(turn.TurnClientMixin, "refresh", lambda self, _t: relay_unnamed.refresh(self, 0.1))
            t, _p = await turn.create_turn_endpoint(asyncio.DatagramProtocol, where, None, None)
            await asyncio.sleep(0.4)
            asked = list(s.asked)                       # before the hang-up, which asks for a refresh too
            t.close()
            await asyncio.sleep(0.05)
            return asked
    assert M.REFRESH in asyncio.run(go())


@pytest.mark.parametrize("silent, wait", [((), "AGAIN_S"), ((M.CREATE_PERMISSION,), "ALLOW_S")],
                         ids=["let in", "no answer"])
def test_it_asks_again_all_through_the_call_and_not_after(monkeypatch, silent, wait):
    """A permission lasts five minutes, a call longer."""
    assert relay_unnamed.AGAIN_S + 2 * relay_unnamed.ALLOW_S < 300
    monkeypatch.setattr(relay_unnamed, "ALLOW_S", 0.1 if wait == "ALLOW_S" else 5)
    monkeypatch.setattr(relay_unnamed, "AGAIN_S", 0.1 if wait == "AGAIN_S" else 5)

    async def go():
        async with server(silent=silent) as (s, where):
            t, _p = await turn.create_turn_endpoint(asyncio.DatagramProtocol, where, None, None)
            await asyncio.sleep(0.75)
            during = s.asked.count(M.CREATE_PERMISSION)
            t.close()
            await asyncio.sleep(0.4)
            return during, s.asked.count(M.CREATE_PERMISSION)
    during, all_told = asyncio.run(go())
    assert during >= 3 and all_told == during


def test_a_hang_up_while_it_asks_leaves_nothing_behind():
    async def go():
        async with server(silent=(M.CREATE_PERMISSION,)) as (s, where):
            t, _p = await turn.create_turn_endpoint(asyncio.DatagramProtocol, where, None, None)
            await asyncio.sleep(0.05)
            t.close()
            await asyncio.sleep(0.05)
            return s.asked, [x for x in asyncio.all_tasks() if x is not asyncio.current_task()]
    asked, left = asyncio.run(go())
    assert asked == [M.ALLOCATE, M.CREATE_PERMISSION, M.REFRESH] and left == []


PEER = ("192.0.2.7", 2544)


def test_a_packet_before_the_port_is_ours_is_dropped_quietly():
    p = turn.TurnClientUdpProtocol(PEER, None, None, 600, 500)
    assert p.receiver is None
    p.datagram_received(indication(b"hello", PEER), PEER)


def test_calls_installs_it_and_the_pin_holds():
    assert calls.relay_unnamed is relay_unnamed
    assert turn.TurnClientMixin.refresh is relay_unnamed.refresh
    assert aioice.__version__ == "0.15.1"       # a pin bump reads turn.py again: relay_unnamed stands on it
