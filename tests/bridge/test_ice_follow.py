"""A caller who changes networks in a call is followed, and a call that is well
stays where it is (bridge/ice_follow.py).

Real aioice Connections over 127.0.0.1. The phone's second path is a bare socket
with a relay's priority. In half the cases it was in his offer, and was silent
until the call was up; in the others nobody has named it.
"""
import asyncio

import aioice
import aioice.ice
import pytest
from aioice import stun

# calls installs them
from sessionphone.bridge import calls, ice_checks, ice_follow, ice_retry

RELAYS = 16777215       # a relay's priority: under any home address's
BETTER = 2 ** 31 - 1    # and one above them all
STILL = 0.2             # for ice_follow's, so a test takes no second
SOUND = b"\x80sound"    # no STUN: its first two bits


@pytest.fixture(autouse=True)
def _one_loopback_address(monkeypatch):
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda use_ipv4, use_ipv6: ["127.0.0.1"])
    monkeypatch.setattr(ice_follow, "STILL", STILL)


class Path(asyncio.DatagramProtocol):
    """The phone's second path. Deaf until `there`; then it answers checks, and keeps the sound."""

    def __init__(self, key):
        self.key, self.sound, self.there = key, [], False

    def connection_made(self, transport):
        self.transport, self.addr = transport, transport.get_extra_info("sockname")

    def datagram_received(self, data, addr):
        if not self.there:
            return
        try:
            asked = stun.parse_message(data)
        except ValueError:
            self.sound.append(data)
            return
        if asked.message_class == stun.Class.REQUEST:
            answer = stun.Message(message_method=stun.Method.BINDING, message_class=stun.Class.RESPONSE,
                                  transaction_id=asked.transaction_id)
            answer.attributes["XOR-MAPPED-ADDRESS"] = addr
            answer.add_message_integrity(self.key)
            self.transport.sendto(bytes(answer), addr)


class Call:
    """A call that is up at home, with a second path of his beside it."""

    def __init__(self, bot_calls, in_his_offer, priority=RELAYS):
        self.bot_calls, self.in_his_offer, self.priority = bot_calls, in_his_offer, priority

    async def __aenter__(self):
        self.bot = bot = aioice.Connection(ice_controlling=self.bot_calls, use_ipv6=False)
        self.him = him = aioice.Connection(ice_controlling=not self.bot_calls, use_ipv6=False)
        await asyncio.gather(bot.gather_candidates(), him.gather_candidates())
        _, self.second = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: Path(him.local_password.encode()), local_addr=("127.0.0.1", 0))
        for x, y in ((bot, him), (him, bot)):
            x.remote_username, x.remote_password = y.local_username, y.local_password
            for c in y.local_candidates:
                await x.add_remote_candidate(c)
        if self.in_his_offer:
            host, port = self.second.addr
            await bot.add_remote_candidate(aioice.Candidate(
                foundation="9", component=1, transport="udp", priority=self.priority, host=host, port=port, type="relay"))
        (home,), (self.first,) = bot._protocols, him._protocols
        hears, self.first.datagram_received = self.first.datagram_received, lambda *a: None
        up = asyncio.create_task(bot.connect())
        await asyncio.sleep(0.1)                    # the bot asks on each path before one has answered
        self.first.datagram_received = hears
        await asyncio.gather(up, him.connect())
        await asyncio.sleep(0)
        self.second.there = True
        self.to = home.local_candidate.host, home.local_candidate.port
        cut_off = [p.state.name for p in bot._check_list if p.remote_addr == self.second.addr]
        assert cut_off == (["IN_PROGRESS"] if self.in_his_offer else [])
        return self

    async def __aexit__(self, *exc):
        self.second.transport.close()
        await self.bot.close()
        await self.him.close()

    async def check(self, path, named=False):
        """His check on a path; when he is the one who called, it may name it."""
        m = stun.Message(message_method=stun.Method.BINDING, message_class=stun.Class.REQUEST)
        m.attributes["USERNAME"] = f"{self.bot.local_username}:{self.him.local_username}"
        m.attributes["PRIORITY"] = self.priority
        m.attributes["ICE-CONTROLLED" if self.bot_calls else "ICE-CONTROLLING"] = 1
        if named:
            m.attributes["USE-CANDIDATE"] = None
        m.add_message_integrity(self.bot.local_password.encode())
        path.transport.sendto(bytes(m), self.to)
        await asyncio.sleep(0.1)

    async def goes_to(self, path):
        """He sends on this path from now on, as his phone would."""
        await self.check(path, named=not self.bot_calls)
        for _ in range(15):
            path.transport.sendto(SOUND, self.to)
            await asyncio.sleep(STILL / 10)

    async def hears_us_on(self):
        """-> the paths a packet of ours came to him by."""
        self.second.sound.clear()
        await self.bot.send(SOUND)
        await asyncio.sleep(0.05)
        out = ["second"] * len(self.second.sound)
        while not self.him._queue.empty():
            await self.him.recv()
            out.append("first")
        return out


both = pytest.mark.parametrize("bot_calls", [False, True], ids=["he calls", "the bot calls"])
offered = pytest.mark.parametrize("in_his_offer", [True, False], ids=["in his offer", "named by nobody"])


@both
@offered
def test_a_caller_who_changes_networks_is_followed_there_and_back(bot_calls, in_his_offer):
    async def go():
        async with Call(bot_calls, in_his_offer) as call:
            assert await call.hears_us_on() == ["first"]
            await call.goes_to(call.second)
            assert await call.hears_us_on() == ["second"]
            await call.goes_to(call.first)
            assert await call.hears_us_on() == ["first"]
    asyncio.run(go())


@both
@offered
def test_a_call_that_is_well_stays_when_he_checks_his_spare_path(bot_calls, in_his_offer):
    async def go():
        async with Call(bot_calls, in_his_offer) as call:
            for _ in range(3):
                await call.check(call.second)
                assert await call.hears_us_on() == ["first"]        # before his next sound, too
                await call.him.send(SOUND)
                await asyncio.sleep(0.02)
                assert await call.hears_us_on() == ["first"]
    asyncio.run(go())


@offered
def test_two_that_follow_each_other_settle_on_the_better_path(in_his_offer):
    """The bot called and the call is up, and a better path of his opens late. aioice takes it,
    and his phone sends where it last heard us: his next packet is still on the old one."""
    async def go():
        async with Call(True, in_his_offer, BETTER) as call:
            await call.check(call.second)
            on, went = call.first, []
            for _ in range(12):
                on.transport.sendto(SOUND, call.to)
                await asyncio.sleep(0.01)
                went += await call.hears_us_on()
                on = getattr(call, went[-1])
            assert went == ["second"] * 12
    asyncio.run(go())


def test_his_sound_elsewhere_moves_nothing_while_our_path_still_brings_some():
    async def go():
        async with Call(True, True) as call:
            await call.check(call.second)
            for _ in range(15):
                call.second.transport.sendto(SOUND, call.to)
                await asyncio.sleep(STILL / 10)
                call.first.transport.sendto(SOUND, call.to)
                await asyncio.sleep(STILL / 10)
                assert await call.hears_us_on() == ["first"]
    asyncio.run(go())


@both
def test_his_sound_is_heard_on_the_new_path(bot_calls):
    async def go():
        async with Call(bot_calls, True) as call:
            await call.goes_to(call.second)
            return await asyncio.wait_for(call.bot.recv(), 1)
    assert asyncio.run(go()) == SOUND


def test_he_called_and_sound_from_his_old_path_does_not_bring_us_back():
    """Not one late packet, and not a second of them: he named the new one."""
    async def go():
        async with Call(False, True) as call:
            await call.goes_to(call.second)
            for _ in range(15):
                call.first.transport.sendto(SOUND, call.to)
                await asyncio.sleep(STILL / 10)
            assert await call.hears_us_on() == ["second"]
    asyncio.run(go())


def test_sound_from_a_path_without_a_good_check_moves_nothing():
    """In his offer, but no check of it was ever answered: anybody can send from there."""
    async def go():
        async with Call(True, True) as call:
            for _ in range(15):
                call.second.transport.sendto(SOUND, call.to)
                await asyncio.sleep(STILL / 10)
            assert await call.hears_us_on() == ["first"]
    asyncio.run(go())


def test_the_lines_of_a_calls_paths_are_written_once_and_do_not_count_it(monkeypatch):
    out = []
    (watch,) = [f for f in calls.aioice.ice.logger.filters if isinstance(f, ice_checks.ChecksWatch)]
    monkeypatch.setattr(watch, "sink", out.append)

    async def go():
        async with Call(False, True) as call:
            up = list(out)
            await call.goes_to(call.second)
            assert await call.hears_us_on() == ["second"]
            return up
    up = asyncio.run(go())
    assert out == up
    (relays,) = [line for line in up if line.startswith("ice checks host/relay:")]
    assert "succeeded=0 failed=0 open=1" in relays, relays


def test_both_halves_of_check_incoming_are_in():
    assert aioice.ice.Connection.check_incoming is ice_follow.check_incoming
    assert ice_follow._check_incoming is ice_retry.check_incoming
