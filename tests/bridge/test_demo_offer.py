"""What one caller's offer may ask of the demo (bridge/demooffer.py): so many
addresses, one voice, no video.

The offers are aiortc's own, with lines added, and what the demo makes of them
is read from a real RTCPeerConnection, a real aioice Connection and a real
DemoSession. Nothing here goes on the wire.
"""
import asyncio
import json
import time
import types

import aioice
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from sessionphone.bridge import calls, democall, demooffer
from tests.bridge.test_demo_profile import FakeAccount, event, manager, wait_for  # noqa: F401 - manager is a fixture

REAL = 27               # the most addresses in the 487 offers counted
CANDIDATE = "a=candidate:{0} 1 udp 2122260223 192.0.2.{1} {2} typ host"


def candidates(n, port=20000):
    return [CANDIDATE.format(i + 1, i % 250 + 1, port + i) for i in range(n)]


async def offer(*kinds):
    """An offer with a line of each of KINDS and the app's data channel, as an app writes it."""
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    for kind in kinds:
        pc.addTransceiver(kind)
    pc.createDataChannel("iceTrickling", negotiated=True, id=1)
    sdp = (await pc.createOffer()).sdp
    await pc.setLocalDescription(RTCSessionDescription(sdp=sdp, type="offer"))
    sdp = pc.localDescription.sdp
    await pc.close()
    return "\r\n".join(x for x in sdp.splitlines() if not x.startswith("a=candidate")) + "\r\n"


def directions(sdp):
    """[(kind, direction)] of each line, the last direction said."""
    out = []
    for line in sdp.splitlines():
        if line.startswith("m="):
            out.append([line[2:].split()[0], None])
        elif line in ("a=sendrecv", "a=sendonly", "a=recvonly", "a=inactive"):
            out[-1][1] = line[2:]
    return [tuple(x) for x in out]


# ---- what is not taken

def test_an_offer_within_the_limits_is_taken_and_one_past_any_of_them_is_not():
    app = asyncio.run(offer("audio", "video"))

    def having(n):
        return app + "".join(c + "\r\n" for c in candidates(n))
    assert demooffer.past(having(REAL)) is None
    assert demooffer.past(having(demooffer.ADDRESSES_MAX)) is None
    why = demooffer.past(having(demooffer.ADDRESSES_MAX + 1))
    assert "61 addresses" in why and "192.0.2" not in why       # it goes in the log: no address in it
    line = "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
    assert demooffer.past(line * demooffer.LINES_MAX) is None
    assert "7 lines" in demooffer.past(line * (demooffer.LINES_MAX + 1))
    assert demooffer.past("x" * demooffer.CHARS_MAX) is None
    assert "24001 characters" in demooffer.past("x" * (demooffer.CHARS_MAX + 1))


@pytest.mark.parametrize("cut", ["\n", "\r", "\x0b", "\x1c", "\u2028"])
def test_addresses_are_counted_at_every_line_end_the_parser_knows(cut):
    assert "61 addresses" in demooffer.past(cut.join(candidates(61)))


def test_a_ring_whose_offer_asks_too_much_is_told_and_is_no_call_of_the_chats(manager):  # noqa: F811
    a = FakeAccount()
    chat = a.chat(7, request=False)
    ev = event(50, 7)
    ev.place_call_info = "\r\n".join(candidates(100))
    manager.incoming(a, ev)
    assert 50 not in manager.sessions and a.msgs[50].ended == 1
    assert chat.sent == [democall.NO_LINE]
    assert any("not answered" in x and "addresses" in x for x in manager.logged)
    assert not any("192.0.2" in x for x in manager.logged)
    for msg in (51, 52):                                        # both of the chat's calls are left to it
        manager.incoming(a, event(msg, 7))
        assert wait_for(lambda msg=msg: msg in manager.ran)
        manager.sessions.pop(msg)


# ---- what is taken of one that is

def test_of_two_voices_and_two_pictures_the_first_voice_is_heard():
    async def go():
        sdp = demooffer.taken(await offer("video", "audio", "video", "audio"))
        pc, tracks = RTCPeerConnection(RTCConfiguration(iceServers=[])), []
        pc.on("track", lambda t: tracks.append(t.kind))
        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        answer = (await pc.createAnswer()).sdp
        await pc.close()
        return sdp, tracks, answer
    sdp, tracks, answer = asyncio.run(go())
    want = [("video", "inactive"), ("audio", "sendrecv"), ("video", "inactive"), ("audio", "inactive")]
    assert directions(sdp)[:4] == want
    assert tracks == ["audio"]
    assert [k for k, _ in directions(answer)] == ["video", "audio", "video", "audio", "application"]
    assert [d for _, d in directions(answer)][0::2][:2] == ["inactive", "inactive"]
    assert directions(answer)[3] == ("audio", "inactive")


def test_a_picture_named_last_is_shut_too_whatever_it_says_of_itself():
    said = "v=0\r\nm=audio 9 X 1\r\na=sendrecv\r\nm=video 9 X 2\r\na=sendrecv\r\na=sendonly\r\n"
    assert demooffer.taken(said) == said + "a=inactive\r\n"


def test_an_offer_of_one_voice_is_taken_as_it_came():
    app = asyncio.run(offer("audio"))
    assert demooffer.taken(app) == app


def test_a_call_makes_one_listener_of_an_offer_with_three_voices_and_a_picture(monkeypatch, tmp_path):
    """DemoSession.run() itself, up to the answer that leaves."""
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(
        log=lambda m: None, transcribe=lambda p: "", mail_in=lambda *a, **k: pytest.fail("mailed")))
    for name, value in democall.FORCED.items():
        monkeypatch.setattr(calls, name, value)
    monkeypatch.setattr(democall.DemoSession, "_ice_servers", lambda self: [])
    monkeypatch.setattr(democall.DemoSession, "_answer_out", lambda self, sdp: sdp)
    heard, drained, answers = [], [], []

    async def listen(self, track):
        heard.append(track.kind)

    async def drain(self, track):
        drained.append(track.kind)
    monkeypatch.setattr(democall.DemoSession, "_listen", listen)
    monkeypatch.setattr(democall.DemoSession, "_drain", drain)
    msg = types.SimpleNamespace(accept_incoming_call=answers.append)
    account = types.SimpleNamespace(get_message_by_id=lambda i: msg)

    async def go():
        m = democall.DemoManager()
        s = democall.DemoSession(m, account, 7, msg_id=50,
                                 offer_sdp=await offer("audio", "audio", "video", "audio"))
        await s.run()
        await asyncio.sleep(0)
        await s.close("the test is over")
    asyncio.run(go())
    assert heard == ["audio"] and drained == []
    assert [d for _, d in directions(answers[0])][1:4] == ["inactive"] * 3


# ---- addresses, however they come

@pytest.fixture
def limited(monkeypatch):
    c = aioice.ice.Connection
    add, check = demooffer.counted(c.add_remote_candidate, c.check_incoming)
    monkeypatch.setattr(c, "add_remote_candidate", add)
    monkeypatch.setattr(c, "check_incoming", check)


def told(connection, n, port=20000):
    async def go():
        for i in range(n):
            await connection.add_remote_candidate(aioice.Candidate(
                foundation="1", component=1, transport="udp", priority=1, host="192.0.2.1",
                port=port + i, type="host"))
    return go()


def test_a_call_takes_no_more_addresses_than_the_limit_and_one_twice_is_one(limited):
    async def go():
        c = aioice.Connection(ice_controlling=False)
        await told(c, REAL)
        await told(c, REAL)                                     # an app sends its own again
        assert len(c.remote_candidates) == REAL
        await told(c, 500)
        assert len(c.remote_candidates) == demooffer.ADDRESSES_MAX
        await c.add_remote_candidate(None)                      # the end of the list is still heard
        assert c._remote_candidates_end
    asyncio.run(go())


def test_one_that_gave_a_name_for_its_address_is_known_by_both():
    his = aioice.Candidate(foundation="1", component=1, transport="udp", priority=1, host="4f1c.local", port=9, type="host")
    his._network_host = "192.0.2.1"                             # as aioice keeps it once the name is found
    c = types.SimpleNamespace(_remote_candidates=[his])
    assert demooffer._has(c, "4f1c.local", 9) and demooffer._has(c, "192.0.2.1", 9)
    assert not demooffer._has(c, "192.0.2.1", 10)


def test_a_check_from_a_new_port_is_not_taken_past_the_limit_and_one_from_a_known_port_is(limited, monkeypatch):
    async def go():
        c = aioice.Connection(ice_controlling=False)
        await c.gather_candidates()
        proto = c._protocols[0]
        monkeypatch.setattr(c, "check_start", lambda pair: asyncio.sleep(0), raising=False)
        message = types.SimpleNamespace(attributes={"PRIORITY": 1})
        await told(c, demooffer.ADDRESSES_MAX - 1)
        c.check_incoming(message, ("192.0.2.9", 1), proto)      # one nobody named: there is room
        assert len(c.remote_candidates) == demooffer.ADDRESSES_MAX
        pairs = len(c._check_list)
        for port in range(2, 300):
            c.check_incoming(message, ("192.0.2.9", port), proto)
        assert len(c.remote_candidates) == demooffer.ADDRESSES_MAX and len(c._check_list) == pairs
        seen = []
        monkeypatch.setattr(aioice.ice.Connection, "_find_pair", lambda self, p, r: seen.append(r.port))
        monkeypatch.setattr(aioice.ice.Connection, "sort_check_list", lambda self: None)
        c.check_incoming(message, ("192.0.2.1", 20005), proto)  # his own, named before: heard as ever
        await c.close()
        assert seen == [20005]
    asyncio.run(go())


def test_arm_puts_the_limit_on_every_call_of_a_demo_once(monkeypatch, tmp_path):
    c = aioice.ice.Connection
    monkeypatch.setattr(c, "add_remote_candidate", lambda self, candidate: None)    # with no limit yet
    monkeypatch.setattr(c, "check_incoming", lambda self, *a: None)
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
    monkeypatch.setattr(calls, "_hooks", None)
    monkeypatch.setattr(calls, "_switch", None)
    for name in democall.FORCED:
        monkeypatch.setattr(calls, name, None)
    m = democall.arm(lambda line: None, lambda p: "")
    m.loop.call_soon_threadsafe(m.loop.stop)
    m.thread.join(5)
    once = c.add_remote_candidate
    assert once.counted
    demooffer.install()
    assert c.add_remote_candidate is once


def test_the_data_channel_is_read_so_often_and_no_more(monkeypatch, tmp_path):
    logged, added = [], []
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(log=logged.append))

    async def add(candidate):
        added.append(candidate.port)

    async def go():
        s = democall.DemoSession(democall.DemoManager(), None, 7, msg_id=50, offer_sdp="")
        s.pc = types.SimpleNamespace(addIceCandidate=add)
        for i in range(5000):
            await s._add_candidate(json.dumps(
                {"candidate": CANDIDATE.format(1, 1, 1000 + i)[2:], "sdpMid": "0", "sdpMLineIndex": 0}))
    asyncio.run(go())
    assert added == list(range(1000, 1000 + demooffer.TOLD_MAX))
    assert len(logged) == demooffer.TOLD_MAX + 1 and "no more are read" in logged[-1]


def test_the_most_a_caller_may_name_holds_the_loop_for_no_time_a_call_would_notice(limited):
    async def go():
        c = aioice.Connection(ice_controlling=False)
        await c.gather_candidates()
        began = time.perf_counter()
        await told(c, 5000)
        c.sort_check_list()
        took = time.perf_counter() - began
        await c.close()
        return took
    assert asyncio.run(go()) < 0.2
