"""A path is tried every second while a call connects, and at once when the
caller's own check comes in on it (bridge/ice_retry.py).

Real aioice Connections over 127.0.0.1, two addresses each, so four paths. The
way is shut by hand at each side's send_stun: the bot's home address never gets
a word out (a firewall), and what its other address sends is lost until the
caller is there (a relay). Seconds are real: the caller comes LATE seconds after
the bot has begun, by when aioice's own tries at 0 and 2 s are lost.
"""
import asyncio
import contextlib
import itertools

import aioice
import aioice.ice
import pytest
from aioice import stun
from aiortc import RTCPeerConnection

from sessionphone.bridge import calls, ice_retry     # calls installs it

LATE = 2.5
REQUEST = stun.Class.REQUEST


@pytest.fixture(autouse=True)
def _two_loopback_addresses(monkeypatch):
    monkeypatch.setattr(aioice.ice, "get_host_addresses", lambda use_ipv4, use_ipv6: ["127.0.0.1"] * 2)
    monkeypatch.setattr(stun, "RETRY_RTO", 2.0)      # the bot's DC_STUN_RTO default


def shut(protocol, lost):
    """Drop what PROTOCOL sends when lost(message). -> the seconds of its requests."""
    send, loop, asked = protocol.send_stun, asyncio.get_running_loop(), []

    def send_stun(message, addr):
        if message.message_class == REQUEST:
            asked.append((loop.time(), addr))
        if not lost(message):
            send(message, addr)
    protocol.send_stun = send_stun
    return asked


async def pair(bot_calls):
    bot = aioice.Connection(ice_controlling=bot_calls, use_ipv6=False)
    him = aioice.Connection(ice_controlling=not bot_calls, use_ipv6=False)
    await asyncio.gather(bot.gather_candidates(), him.gather_candidates())
    for x, y in ((bot, him), (him, bot)):
        x.remote_username, x.remote_password = y.local_username, y.local_password
        for c in y.local_candidates:
            await x.add_remote_candidate(c)
        await x.add_remote_candidate(None)
    return bot, him


async def late_call(bot_calls=False, his_checks_come=True):
    """-> seconds from his being there to the bot's connected, and the bot's
    requests through the relay."""
    bot, him = await pair(bot_calls)
    loop, there = asyncio.get_running_loop(), []
    home, relay = bot._protocols
    shut(home, lambda m: True)
    asked = shut(relay, lambda m: not there)
    for p in him._protocols:
        shut(p, lambda m: m.message_class == REQUEST and not his_checks_come)
    his = None
    connect = asyncio.create_task(bot.connect())
    try:
        await asyncio.sleep(LATE)
        there.append(loop.time())
        his = asyncio.create_task(him.connect())
        await asyncio.wait_for(asyncio.shield(connect), 20)
        return loop.time() - there[0], [t - there[0] for t, _addr in asked]
    finally:
        for t in (connect, his):
            if t is not None:
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, ConnectionError):
                    await t
        await bot.close()
        await him.close()


def test_a_late_caller_is_connected_within_a_second_and_a_half():
    took, _asked = asyncio.run(late_call())
    assert took < 1.5               # aioice alone: its try at 6 s, 3.5 s after him


def test_his_check_on_a_path_sends_ours_at_once(monkeypatch):
    monkeypatch.setattr(ice_retry, "EVERY_S", 60.0)     # only his check can bring another try
    took, _asked = asyncio.run(late_call())
    assert took < 0.5


def test_a_path_he_is_not_heard_on_is_tried_every_second():
    """The bot calls: it needs no check of his to be connected."""
    took, asked = asyncio.run(late_call(bot_calls=True, his_checks_come=False))
    assert took < 1.1
    before = sorted(t + LATE for t in asked if t < 0)       # two paths, 20 ms apart
    assert [round(t) for t in before] == [0, 0, 1, 1, 2, 2]


class Wire:
    """A protocol with nobody at the other end."""

    def __init__(self):
        self.sent, self.transactions = [], {}

    def send_stun(self, message, addr):
        self.sent.append(asyncio.get_running_loop().time())


KEY = b"the call's password"


def message(kind=REQUEST, signed=None):
    m = stun.Message(message_method=stun.Method.BINDING, message_class=kind)
    if signed:
        m.add_message_integrity(signed)
    return m


def check_on(wire, addr=None):
    return ice_retry.Check(message(), addr or ADDR, wire, KEY)


ADDR = ("192.0.2.1", 9)


def test_a_path_is_given_up_when_aioice_gives_it_up(monkeypatch):
    monkeypatch.setattr(stun, "RETRY_RTO", 0.004)

    async def lasts(make):
        wire, t0 = Wire(), asyncio.get_running_loop().time()
        with pytest.raises(stun.TransactionTimeout):
            await asyncio.wait_for(make(message(), ADDR, wire).run(), 5)
        return asyncio.get_running_loop().time() - t0, len(wire.sent)
    ours, tries = asyncio.run(lasts(lambda *a: ice_retry.Check(*a, KEY)))
    aioices, its_tries = asyncio.run(lasts(stun.Transaction))
    assert abs(ours - aioices) < 0.1 and 0.5 <= ours < 0.7      # 127 RTOs: 0.508 s
    assert its_tries == 7 and tries > 50                        # a shorter DC_STUN_RTO is kept to


def test_his_many_checks_bring_five_tries_a_second_at_most():
    async def go():
        wire = Wire()
        check = check_on(wire)
        run = asyncio.create_task(check.run())
        for _ in range(100):
            await asyncio.sleep(0.01)
            check.again()
        check.response_received(message(stun.Class.RESPONSE, KEY), ADDR)
        assert (await run)[1] == ADDR
        n = len(wire.sent)
        await asyncio.sleep(1.2)
        assert len(wire.sent) == n                              # answered: no try after it
        return wire.sent
    sent = asyncio.run(go())
    assert 4 <= len(sent) <= 7
    assert min(b - a for a, b in itertools.pairwise(sent)) > 0.19


def test_his_check_sends_ours_again_on_that_path_alone(monkeypatch):
    other, tried = ("192.0.2.2", 9), []
    monkeypatch.setattr(ice_retry, "_check_incoming", lambda *a: None)
    monkeypatch.setattr(ice_retry.Check, "again", lambda self: tried.append(self.addr))

    async def go():
        wire = Wire()
        wire.transactions = {1: check_on(wire, other), 2: check_on(wire),
                             3: stun.Transaction(message(), ADDR, wire)}      # the consent check of a running call
        ice_retry.check_incoming(None, message(), ADDR, wire)
    asyncio.run(go())
    assert tried == [ADDR]


def test_an_error_for_an_answer_is_aioices_own():
    async def go():
        check = check_on(Wire())
        run = asyncio.create_task(check.run())
        await asyncio.sleep(0)
        check.response_received(message(stun.Class.ERROR, KEY), ADDR)
        check.response_received(message(stun.Class.RESPONSE, KEY), ADDR)    # a second one changes nothing
        await run
    with pytest.raises(stun.TransactionFailed):
        asyncio.run(go())


@pytest.mark.parametrize("kind", [stun.Class.RESPONSE, stun.Class.ERROR])
@pytest.mark.parametrize("signed", [None, b"another"])
def test_an_answer_without_the_calls_password_is_none(kind, signed):
    """aioice's transaction looks at the signature itself; ours stands in its place."""
    async def go():
        check = check_on(Wire())
        run = asyncio.create_task(check.run())
        await asyncio.sleep(0)
        check.response_received(message(kind, signed), ADDR)
        assert not check.answer.done()
        check.response_received(message(stun.Class.RESPONSE, KEY), ADDR)
        await run
    asyncio.run(go())


@pytest.mark.parametrize("case,ours", [("a check", True), ("consent", False), ("a STUN server", False),
                                       ("after the call connected", False)])
def test_all_but_a_connecting_calls_checks_stay_aioices(case, ours):
    async def go():
        conn = aioice.Connection(ice_controlling=False, use_ipv6=False)
        await conn.gather_candidates()
        p = conn._protocols[0]
        p.send_stun = lambda m, addr: None
        conn._check_list_done = case == "after the call connected"
        how = {"consent": {"integrity_key": b"k", "retransmissions": 0}, "a STUN server": {}}
        t = asyncio.create_task(p.request(message(), ADDR, **how.get(case, {"integrity_key": b"k"})))
        await asyncio.sleep(0)
        (tx,) = p.transactions.values()
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t
        assert p.transactions == {}
        await conn.close()
        return type(tx)
    assert asyncio.run(go()) is (ice_retry.Check if ours else stun.Transaction)


def test_the_consent_window_is_still_the_two_seconds():
    assert calls.dc_env.STUN_RTO == 2.0 and calls.aioice.stun.RETRY_RTO == 2.0
    assert aioice.__version__ == "0.15.1"       # a pin bump reads ice.py again: ice_retry stands on it


@pytest.mark.parametrize("said", [True, False])
def test_a_call_no_path_answers_is_called_failed(monkeypatch, said):
    """An app's offer never says that its addresses end (`a=end-of-candidates`).
    aioice then waits for more of them for ever: the bot must say it."""
    monkeypatch.setattr(stun, "RETRY_RTO", 0.004)               # a path is given up after 0.5 s
    if not said:
        monkeypatch.setattr(calls.CallSession, "_no_more_paths", lambda self, pc: asyncio.sleep(0))

    async def go():
        him, s = RTCPeerConnection(), object.__new__(calls.CallSession)
        s.pc, s.connected, s.tasks = RTCPeerConnection(), False, []
        him.createDataChannel("iceTrickling", negotiated=True, id=1)
        try:
            await him.setLocalDescription(await him.createOffer())
            offer = "".join(line + "\r\n" for line in him.localDescription.sdp.splitlines()
                            if line != "a=end-of-candidates")
            await him.close()                                   # nobody is there any more
            await s._their_side(s.pc, "offer", offer)
            await s.pc.setLocalDescription(await s.pc.createAnswer())
            for _ in range(20):
                await asyncio.sleep(0.1)
                if s.pc.iceConnectionState != "checking":
                    break
            return s.pc.iceConnectionState
        finally:
            for t in s.tasks:
                t.cancel()
            await s.pc.close()
    assert asyncio.run(go()) == ("failed" if said else "checking")
