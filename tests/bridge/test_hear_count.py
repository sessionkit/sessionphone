"""The count of what was missing of the caller's sound (bridge/hear_count.py).

Real RtpPackets into the pinned aiortc 1.18.0's buffer, as its receiver makes it
for sound: 16 packets, 4 of them held back. No fake of aiortc: the first test
gives the same packets to the original and wants the same sound out of both.
"""
import asyncio
import random
import types

import pytest
from aiortc import RTCPeerConnection
from aiortc.jitterbuffer import JitterBuffer
from aiortc.rtp import RtpPacket

from sessionphone.bridge import calls, hear_count
from sessionphone.bridge.hear_count import CountedBuffer


def feed(buffer, numbers, again=False):
    """AGAIN: say of each seventh number that it was sent again."""
    out = []
    for n in numbers:
        n %= 65536
        p = RtpPacket(payload_type=111, sequence_number=n, timestamp=n * 960 % 2**32)
        p._data = b"%d" % n
        out.append([(f.data, f.timestamp) for f in buffer.add(p, again and n % 7 == 0)[1]])
    return out


def counted(numbers):
    b = CountedBuffer(16, 4)
    out = feed(b, numbers)
    # nothing is in two counts, and nothing in none
    assert b.got == b.late + b.thrown + sum(map(len, out)) + b._held()
    return b


@pytest.mark.parametrize("seed", range(40))
def test_the_same_sound_comes_out_as_of_aiortcs_own(seed):
    r = random.Random(seed)
    numbers = [65400 + i for i in range(600) if r.random() > 0.05]
    for _ in range(40):                                   # some come late, some twice
        i = r.randrange(len(numbers) - 30)
        numbers.insert(i + r.randrange(25), numbers[i] if r.random() < 0.3 else numbers.pop(i))
    if seed % 4 == 0:                                     # and a new count in the middle
        numbers[300:] = [n - 5000 for n in numbers[300:]]
    b = CountedBuffer(16, 4)
    assert feed(b, numbers, again=True) == feed(JitterBuffer(16, 4), numbers, again=True)


def test_a_whole_call_has_nothing_missing():
    b = counted(range(65500, 65700))
    assert (b.got, b.lost, b.late, b.thrown) == (200, 0, 0, 0)
    assert b.line() == ("his sound: 200 packets, 0 lost, 0 good ones thrown away; "
                        "0.08 s behind at first, 0.08 s at the end")


def test_one_lost_packet_costs_one_good_one_and_the_delay_goes():
    b = counted(n for n in range(200) if n != 50)
    assert (b.got, b.lost, b.late, b.thrown) == (199, 1, 0, 1)
    assert b.first_behind == b.behind == 4


def test_one_that_came_too_late_is_lost_and_said():
    numbers = [n for n in range(200) if n != 50]
    numbers.insert(120, 50)
    b = counted(numbers)
    assert (b.lost, b.late) == (1, 1)
    assert "1 lost (1 of them came too late)" in b.line()


def test_a_little_late_is_not_lost():
    numbers = [n for n in range(200) if n != 50]
    numbers.insert(55, 50)
    b = counted(numbers)
    assert (b.lost, b.late, b.thrown) == (0, 0, 0)


def test_a_long_hole_is_counted_whole():
    b = counted([*range(100), *range(400, 500)])
    assert b.lost == 300


@pytest.mark.parametrize("again", [10, 20000, 60000])
def test_a_caller_who_begins_his_count_again_loses_nothing_by_it(again):
    b = counted([*range(40000, 40100), *range(again, again + 100)])
    assert b.lost == 0
    assert b.behind == 4


def test_twice_the_same_is_not_thrown_away():
    b = counted([*range(100), 99, *range(100, 200)])
    assert (b.got, b.lost, b.late) == (200, 0, 0)


def test_an_old_one_that_comes_twice_is_not_called_lost():
    b = CountedBuffer(16, 4)
    feed(b, [*range(100), 50, *range(100, 200)])
    assert "0 lost, 0 good ones" in b.line()


def test_a_real_connection_counts_its_sound_and_not_its_video():
    async def go():
        pc = RTCPeerConnection()
        pc.addTransceiver("video")
        pc.addTransceiver("audio")
        video, sound = (r._RTCRtpReceiver__jitter_buffer for r in pc.getReceivers())
        assert not isinstance(video, CountedBuffer) and video.capacity == 512
        assert isinstance(sound, CountedBuffer) and sound.capacity == 16
        assert hear_count.said(pc) is None                # no sound came: no line
        feed(sound, range(50))
        assert hear_count.said(pc).startswith("his sound: 50 packets, 0 lost")
        await pc.close()

    asyncio.run(go())                                     # calls.py has put it in place


def test_the_line_never_breaks_a_close():
    class Broken:
        def getReceivers(self):
            raise RuntimeError("192.0.2.1")

    assert hear_count.said(Broken()) == "his sound: not counted (RuntimeError)"


@pytest.mark.parametrize("connected", [True, False])
def test_a_call_that_ran_says_it_at_its_close(connected, monkeypatch, tmp_path):
    out = []
    monkeypatch.setattr(calls, "log", out.append)
    monkeypatch.setattr(calls, "EARS", False)
    monkeypatch.setattr(calls.earleg, "end", lambda s, why: None)

    async def go():
        s = object.__new__(calls.CallSession)
        s.pc, s.msg_id, s.chat_id, s.dir = RTCPeerConnection(), 7, 12, tmp_path / "call"
        s.manager = types.SimpleNamespace(forget=lambda _s: None)
        s.tasks, s.turn_pending, s.turn_parts, s.connected = [], [], [], connected
        for name in ("_roots_end", "_live_clear", "_turn_cancel", "_noreply_cancel", "_rec_end",
                     "_drop_line_post", "transcript_out"):
            setattr(s, name, lambda *a: None)
        s._unanswered = lambda *a: None
        s.pc.addTransceiver("audio")
        feed(s.pc.getReceivers()[0]._RTCRtpReceiver__jitter_buffer, (n for n in range(200) if n != 50))
        await s.close("connection closed")

    asyncio.run(go())
    said = [x for x in out if x.startswith("his sound")]
    assert len(said) == connected
    if connected:
        assert said[0].startswith("his sound: 199 packets, 1 lost, 1 good ones thrown away; 0.08 s behind")
        assert out.index(said[0]) == 1 + next(i for i, x in enumerate(out) if x.startswith("closing msg 7"))
