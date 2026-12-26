"""Our own voice coming back on the ears path (DC_EARS=1), where a call's words
come as phrases with their own times.

A van's USB audio removed no echo, so the agent's line came back and was mailed
to it as the caller's turn. Most phones do remove it, and then a phrase that
matches the line playing is the caller, reading it back: it must stay.
"""
import asyncio
import types

import pytest

from sessionphone.bridge import calls
from sessionphone.bridge.echo import LEAK_FOR

T0 = 1_000_000.0
LINE = ("No, it didn't stop me. And your line came back with my own words in it, so the "
        "van's speakers are leaking into your mic. I'm looking at why it didn't cut.")
BACK = ("And your threat came back with my own words, and so the one speakers are "
        "leaking into your mic, I'm looking at why I didn't collect.")
SAYS = "Store apps must be sandboxed. So the iPhone app in the App Store, the Mac app as a download."
READS = "You said iPhone app in the App Store, Mac app as a download."


class Call:
    """A session on a fake clock: a line plays from T0, phrases are said over it."""

    def __init__(self, monkeypatch):
        self.now, self.logs, self.mailed, self.previews = T0, [], [], []
        monkeypatch.setattr(calls, "log", self.logs.append)
        monkeypatch.setattr(calls, "PREVIEWS", True)
        monkeypatch.setattr(calls.time, "time", lambda: self.now)
        s = self.s = object.__new__(calls.CallSession)
        s.echo = calls.EchoGuard(spool=None, voicemode=None, clock=lambda: self.now)
        s.phrases, s.ears_futs, s.turn_start, s.turn_end = [], [], None, None
        self.partials = []
        s.heard = types.SimpleNamespace(partial=lambda text, **k: self.partials.append(text))
        s._rec_check = lambda: None

        async def mail(text, detector=None):
            self.mailed.append(text)

        async def preview(p):
            self.previews.append(p.text)
        s._mail_turn, s._preview_out = mail, preview

    def play(self, text, secs, at=0.0):
        self.s.echo.spoken(text, secs, at=T0 + at, source="mouth")

    def event(self, type, text, **extra):
        e = types.SimpleNamespace(type=type, text=text, extra=extra, get=extra.get, start=0.0, end=0.0, t=0.0, seg=1)
        e.__dict__.update({k: v for k, v in extra.items() if k in ("start", "end", "t")})
        self.s._ears_dispatch(e)

    def phrase(self, text, start, end, lag=1.7):
        """Said from START to END (seconds after T0), and known LAG later."""
        self.now = T0 + end + lag
        self.event("final", text, start=start, end=end, t=end + lag)

    def turn(self, text, **extra):
        async def go():
            self.event("turn", text, reason="silence", by="stt", **extra)
            await asyncio.gather(*self.s.ears_futs)
        asyncio.run(go())
        self.s.ears_futs = []


@pytest.fixture
def call(monkeypatch):
    return Call(monkeypatch)


def test_a_turn_that_is_only_our_line_is_not_mailed(call):
    call.play(LINE, 8.9)
    call.phrase(BACK, 5.0, 12.3)              # it ends 3.4 s after the line does
    call.turn(BACK)
    assert call.mailed == [] and call.partials == []
    assert any(m.startswith("ECHO seg 1: echo of mouth") for m in call.logs), call.logs
    assert "ECHO turn: 1 of 1 phrases were our own voice; not mailed" in call.logs
    call.phrase("Can you call me back then?", 30.0, 32.0)
    call.turn("Can you call me back then?")
    assert call.mailed == ["Can you call me back then?"]        # nothing left over from the last turn


def test_his_words_stay_when_our_line_is_in_the_same_turn(call):
    call.play(LINE, 8.9)
    call.phrase(BACK, 1.0, 8.0)
    call.phrase("Is that the van or the phone?", 9.0, 11.0)
    call.turn(f"{BACK} Is that the van or the phone? and", partial_tail=True)
    assert call.mailed == ["Is that the van or the phone? and"]


def test_a_phrase_heard_before_the_proof_goes_too(call):
    """Two phrases prove it together: the first was already logged as his."""
    call.play("I hear you clearly too. But the echo is the same: my own greeting came back in your mic.", 8.0)
    call.phrase("I hear you clearly too, but the echo is the same.", 0.5, 3.5)
    assert not any("ECHO" in m for m in call.logs)
    call.phrase("My own greeting came back in your mic.", 3.7, 6.0)
    call.turn("I hear you clearly too, but the echo is the same. My own greeting came back in your mic.")
    assert call.mailed == []


def test_a_line_he_reads_back_is_his(call):
    """0.91 like us, said while it played, from a phone that leaks nothing."""
    call.play(SAYS, 7.0)
    call.phrase(READS, 3.0, 6.5)
    call.turn(READS)
    assert call.mailed == [READS]
    assert call.s.phrases == [] and call.partials == [READS]
    assert not any("ECHO" in m for m in call.logs)


def test_on_a_leaking_call_what_he_says_after_the_line_is_his(call):
    call.play(LINE, 8.9)
    call.phrase(BACK, 1.0, 8.0)
    call.turn(BACK)
    call.phrase(READS, 13.0, 16.0)            # no line of ours near it
    call.turn(READS)
    assert call.mailed == [READS]


def test_the_proof_goes_stale(call):
    call.play(LINE, 8.9)
    call.phrase(BACK, 1.0, 8.0)
    call.turn(BACK)
    later = 9.0 + LEAK_FOR
    call.play(SAYS, 7.0, at=later)
    call.phrase(READS, later + 1, later + 5)
    call.turn(READS)
    assert call.mailed == [READS]


def test_a_turn_decoded_again_is_kept_whole(call):
    """Its text is not its phrases joined, so none can be cut out of it."""
    call.play(LINE, 8.9)
    call.phrase(BACK, 1.0, 8.0)
    call.turn("Your line came back. Is that the van?")
    assert call.mailed == ["Your line came back. Is that the van?"]


def test_a_preview_leaves_our_voice_out(call):
    call.play(LINE, 8.9)
    call.phrase(BACK, 1.0, 8.0)

    async def go(text):
        call.event("preview", text, turn=1, seq=1)
        await asyncio.gather(*call.s.ears_futs)
        call.s.ears_futs = []
    asyncio.run(go(BACK))
    assert call.previews == []
    call.phrase("Is that the van?", 9.0, 11.0)
    asyncio.run(go(f"{BACK} Is that the van?"))
    assert call.previews == ["Is that the van?"]
    call.turn(f"{BACK} Is that the van?")
    assert call.mailed == ["Is that the van?"]
