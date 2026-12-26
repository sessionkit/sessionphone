"""A caller whose sound stops while the call is up is told of, once a gap.

Call 466862: both AirPods came out, the caller's app opened no other
microphone, and for seven minutes no packet of his sound came while the
connection stood. Neither the log nor the agent was told. Now NO_SOUND_S with
no frame on a connected call is one line to the seat, and SOUND_BACK_S of
frames after it one more. Both listen loops are driven here, on a fake clock:
a recv() whose next frame is more than 0.7 s away moves the clock 0.7 s and
raises TimeoutError, as wait_for would.
"""
import asyncio
import fractions
import sys
import time
import types

import numpy as np
import pytest
from av import AudioFrame

from sessionphone.bridge import calls

WAIT = 0.7
T0 = 1_000_000.0


class Clock:
    t = T0


class Call:
    """What the caller's app sends: talk(s) is a frame each 20 ms, gone(s) none."""

    def __init__(self):
        self.at, self.frames = 0.0, []

    def talk(self, s):
        for _ in range(round(s * 50)):
            self.frames.append(self.at)
            self.at += 0.02
        return self

    def gone(self, s):
        self.at += s
        return self


class Track:
    def __init__(self, clock, call):
        self.clock, self.end, self.frames = clock, T0 + call.at, list(call.frames)

    async def recv(self):
        due = T0 + self.frames[0] if self.frames else self.end
        if due > self.clock.t + WAIT:
            self.clock.t += WAIT
            raise TimeoutError
        self.clock.t = max(self.clock.t, due)
        if not self.frames:
            raise ConnectionError("call ended")
        at = self.frames.pop(0)
        f = AudioFrame.from_ndarray(np.full((1, 960), 1000, dtype=np.int16), format="s16", layout="mono")
        f.sample_rate, f.pts, f.time_base = 48000, round(at * 48000), fractions.Fraction(1, 48000)
        return f


class Pipeline:
    def __init__(self, *a, **k):
        self.b, self.edges = types.SimpleNamespace(name="fake"), None

    def feed(self, pcm):
        pass

    def close(self):
        pass


@pytest.fixture(params=["ears", "default"])
def rig(request, tmp_path, monkeypatch):
    """One connected CallSession with either listen loop, its mails and its log."""
    r = types.SimpleNamespace(mailed=[], logged=[], clock=Clock())
    monkeypatch.setattr(calls, "EARS", request.param == "ears")
    monkeypatch.setattr(calls, "log", r.logged.append)
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(
        mail_in=lambda *a, **k: r.mailed.append((a, k)), log=r.logged.append))
    monkeypatch.setattr(calls, "time", types.SimpleNamespace(
        time=lambda: r.clock.t, strftime=time.strftime, localtime=time.localtime))
    monkeypatch.setattr(calls, "Utterances", lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "ears", types.ModuleType("ears"))
    monkeypatch.setitem(sys.modules, "ears.cli", types.SimpleNamespace(Pipeline=Pipeline))
    r.s = s = calls.CallSession.__new__(calls.CallSession)
    s.dir, s.chat_id, s.msg_id = tmp_path / "call", 12, 7
    s.chat_name, s.caller, s.root_id = "Bob Team", "Bob", "call-12-1@test"
    s.connected, s.started = True, T0
    s._rec_start = lambda: types.SimpleNamespace(keep=False)
    s._feed = lambda vad, pcm: None
    r.run = lambda call: asyncio.run(s._listen(Track(r.clock, call)))
    r.subjects = lambda: [k["subject"] for _a, k in r.mailed]
    return r


def hms(at):
    return time.strftime("%H:%M:%S", time.localtime(T0 + at))


def test_the_loops_under_test_ran_to_the_end(rig):
    """The rig's own check: a loop that died early would pass every "no mail"."""
    rig.run(Call().talk(1).gone(30).talk(1))
    assert rig.clock.t == pytest.approx(T0 + 32)
    assert any("listen ended: ConnectionError" in m for m in rig.logged), rig.logged


def test_ten_seconds_with_no_sound_is_one_line_threaded_on_the_call(rig):
    rig.run(Call().talk(2).gone(12))
    (args, kw), = rig.mailed
    assert kw["subject"] == f"NO SOUND from Bob since {hms(1.98)}"
    assert args[:3] == ("Bob Team", 12, "call")
    assert kw["in_reply_to"] == "call-12-1@test" and kw["call"] == 7
    assert "still connected" in args[3]
    assert any(m.startswith("NO SOUND") for m in rig.logged), rig.logged


def test_nine_seconds_is_not_news(rig):
    rig.run(Call().talk(2).gone(9).talk(3))
    assert rig.mailed == []


def test_a_long_gap_is_told_once(rig):
    rig.run(Call().talk(2).gone(420))
    assert len(rig.mailed) == 1


def test_the_sound_that_comes_back_is_one_line_more(rig):
    rig.run(Call().talk(2).gone(421).talk(5))
    assert len(rig.mailed) == 2
    args, kw = rig.mailed[1]
    assert kw["subject"] == "SOUND BACK from Bob, gone 421 s"
    assert hms(423) in args[3] and kw["in_reply_to"] == "call-12-1@test"


def test_a_stray_packet_in_the_gap_is_not_back(rig):
    """A dying line lets one through: that would be four mails for one gap."""
    rig.run(Call().talk(2).gone(15).talk(0.02).gone(5).talk(1).gone(15))
    assert len(rig.mailed) == 1, rig.subjects()


def test_after_a_stray_packet_the_gap_still_counts_from_its_start(rig):
    rig.run(Call().talk(2).gone(15).talk(0.02).gone(5).talk(3))
    assert rig.subjects() == [f"NO SOUND from Bob since {hms(1.98)}", "SOUND BACK from Bob, gone 20 s"]


def test_a_second_gap_is_told_again(rig):
    rig.run(Call().talk(2).gone(12).talk(5).gone(12).talk(5))
    assert [x.split(" from")[0] for x in rig.subjects()] == ["NO SOUND", "SOUND BACK"] * 2


def test_a_quiet_caller_still_sends_packets_and_is_not_told_of(rig):
    call = Call()
    for _ in range(150):            # a minute of DTX: one packet each 400 ms
        call.talk(0.02).gone(0.38)
    rig.run(call)
    assert rig.mailed == []


def test_a_caller_who_was_never_heard_counts_from_the_connection(rig):
    rig.run(Call().gone(12))
    assert rig.subjects() == [f"NO SOUND from Bob since {hms(0)}"]


def test_a_call_that_still_rings_is_not_told_of(rig):
    rig.s.connected = False
    rig.run(Call().gone(40))
    assert rig.mailed == []


def test_a_call_that_is_over_is_not_told_of(rig):
    rig.s.closed = "hang-up"
    rig.run(Call().talk(1).gone(40))
    assert rig.mailed == []


def test_a_muted_caller_has_said_so_and_an_unmute_starts_the_count_anew(rig):
    s, t = rig.s, rig.clock

    async def go():
        s.last_heard = T0
        s._on_muted('{"audioEnabled": false}')
        t.t = T0 + 300
        s._no_sound(t.t)
        s._on_muted('{"audioEnabled": true}')
        t.t = T0 + 309
        s._no_sound(t.t)
        assert s.no_sound_since is None, "nine seconds after the unmute is not news"
        t.t = T0 + 311
        s._no_sound(t.t)
    asyncio.run(go())               # its end waits for the mails, which go off the loop
    assert sorted(rig.subjects()) == ["MUTED Bob", f"NO SOUND from Bob since {hms(300)}", "UNMUTED Bob"]


def test_a_mail_that_fails_is_logged_and_the_call_goes_on(rig, monkeypatch):
    def boom(*a, **k):
        raise OSError("mta down")
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(mail_in=boom, log=rig.logged.append))
    rig.run(Call().talk(1).gone(12).talk(5))
    assert rig.clock.t == pytest.approx(T0 + 18)
    assert sum("caller sound mail failed" in m for m in rig.logged) == 2
