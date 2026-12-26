"""A stranger rings the demo over the real wire: greeted, then echoed.

A fake phone (an aiortc peer, as tests/bridge/loopback.py: the webapp's two
negotiated data channels, a microphone track) rings democall.DemoManager
through a fake account whose chat is a stranger's request, with no callers
file anywhere. Everything between the two is real: the SDP answer, ICE on
this machine's own addresses, Opus both ways, the bridge's resampler, its
energy VAD and chunking, the turn join, the voice track. The voice is a
stub: TTS says each line as a tone and keeps its text, STT answers every
chunk with one sentence. Nothing reaches a speech server, a relay or a
mailbox.

What it proves that the rigged tests in test_demo_profile.py cannot: the
call's own path, from the ring to DemoSession._mail_turn, ends in speech
into the same call, with the base class's whole machinery running under it
and the mail hook never reached.
"""
import asyncio
import fractions
import time

import numpy as np
import pytest
from aiortc import MediaStreamTrack, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame

from sessionphone.bridge import calls, democall

RATE, FRAME = 48000, 960                # the phone's microphone: 20 ms frames
SAID = "can you hear me from the review desk"
CHAT, MSG = 7, 4242


class Snap(dict):
    __getattr__ = dict.get


class Mic(MediaStreamTrack):
    """Silence, and a loud tone for SPEAK_S once cue() is called."""
    kind = "audio"
    SPEAK_S = 1.0

    def __init__(self):
        super().__init__()
        self.t0, self.n, self.until = None, 0, 0.0

    def cue(self):
        self.until = time.time() + self.SPEAK_S

    async def recv(self):
        if self.t0 is None:
            self.t0 = time.time()
        else:
            self.n += FRAME
            wait = self.t0 + self.n / RATE - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
        if time.time() < self.until:
            t = (self.n + np.arange(FRAME)) / RATE
            pcm = (9000 * np.sin(2 * np.pi * 300 * t)).astype(np.int16)
        else:
            pcm = np.zeros(FRAME, dtype=np.int16)
        f = AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16", layout="mono")
        f.pts, f.sample_rate, f.time_base = self.n, RATE, fractions.Fraction(1, RATE)
        return f


def test_a_strangers_call_is_greeted_and_echoed_over_the_wire(monkeypatch, tmp_path):
    logged, spoken, mailed, heard = [], [], [], {"loud": 0, "at_echo": None}

    def tts(text, voice=None):
        spoken.append(text)
        t = np.arange(int(48000 * 0.4)) / 48000
        return (8000 * np.sin(2 * np.pi * 440 * t)).astype(np.int16)

    def mail(*a, **k):
        mailed.append((a, k))

    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
    monkeypatch.setattr(calls, "tts_pcm48", tts)
    # no relay here: ICE on this machine's own addresses (the gate's side is test_demo_road.py's)
    monkeypatch.setattr(democall.DemoSession, "_ice_servers", lambda self: [])
    monkeypatch.setattr(democall.DemoSession, "_answer_out", lambda self, sdp: sdp)
    monkeypatch.setattr(calls, "_hooks", calls.Hooks(democall.quiet(logged.append), lambda path: SAID, mail))
    monkeypatch.setattr(calls, "_switch", democall.recording.Fixed(False, notice=False, spoken=False))
    for name, value in democall.FORCED.items():
        monkeypatch.setattr(calls, name, value)
    assert not calls.CALLERS_FILE.exists()          # nobody is an approved caller: the demo asks no list

    manager = democall.DemoManager()
    manager.start()
    loop = manager.loop
    chat_state = {"request": True, "accepted": 0, "ended": 0, "answered": 0}

    class Chat:
        def get_basic_snapshot(self):
            return Snap(chat_type="Single", is_contact_request=chat_state["request"], name="A Stranger")

        def accept(self):
            chat_state["accepted"] += 1
            chat_state["request"] = False

        def send_text(self, text):
            pytest.fail(f"a call posted into the chat: {text!r}")

    class Msg:
        def __init__(self, phone):
            self.phone = phone

        def get_snapshot(self):
            class Ring:
                """The ring's snapshot: its padlock may be read, and nothing else."""
                show_padlock = True

                def __getattr__(self, name):
                    pytest.fail(f"the demo read the ring's {name}: who is calling is never read")
            return Ring()

        def accept_incoming_call(self, sdp):
            chat_state["answered"] += 1
            asyncio.run_coroutine_threadsafe(
                self.phone.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="answer")), loop).result(20)

        def end_call(self):
            chat_state["ended"] += 1

    class Account:
        def __init__(self, phone):
            self.phone = phone

        def get_chat_by_id(self, i):
            return Chat()

        def get_message_by_id(self, i):
            return Msg(self.phone)

    async def wait_for(cond, limit, step=0.05):
        t = time.time()
        while not cond():
            if time.time() - t > limit:
                return False
            await asyncio.sleep(step)
        return True

    async def call():
        phone = RTCPeerConnection(RTCConfiguration(iceServers=[]))     # host candidates only
        phone.createDataChannel("iceTrickling", negotiated=True, id=1)
        phone.createDataChannel("mutedState", negotiated=True, id=3)
        mic = Mic()
        phone.addTrack(mic)

        @phone.on("track")
        def on_track(track):
            async def sink():
                try:
                    while True:
                        f = await track.recv()
                        if np.abs(f.to_ndarray()).max() > 500:
                            heard["loud"] += 1
                except Exception:  # noqa: BLE001 - the track ends with the call
                    pass
            asyncio.ensure_future(sink())

        await phone.setLocalDescription(await phone.createOffer())
        ev = Snap(msg_id=MSG, chat_id=CHAT, place_call_info=phone.localDescription.sdp, has_video=False)
        manager.incoming(Account(phone), ev)
        out = {"session": manager.sessions.get(MSG)}
        s = out["session"]
        out["connected"] = s is not None and await wait_for(lambda: s.connected, 60)
        out["greeted"] = out["connected"] and await wait_for(
            lambda: spoken[:1] and not s.voice.opening and not s.voice.speaking(), 30)
        await asyncio.sleep(0.3)
        out["loud_at_greeting"] = heard["loud"]
        out["dir_live"] = s is not None and s.dir.exists()
        mic.cue()                                           # the stranger speaks
        out["echoed"] = out["greeted"] and await wait_for(
            lambda: any(t.startswith("I heard:") for t in spoken) and not s.voice.speaking(), 30)
        await asyncio.sleep(0.5)
        out["loud_at_echo"] = heard["loud"]
        manager.ended(MSG)                                  # the stranger hangs up
        out["forgotten"] = await wait_for(lambda: MSG not in manager.sessions, 20)
        await phone.close()
        return out

    try:
        out = asyncio.run_coroutine_threadsafe(call(), loop).result(180)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        manager.thread.join(10)

    s = out["session"]
    assert isinstance(s, democall.DemoSession), logged
    assert chat_state["accepted"] == 1 and chat_state["answered"] == 1      # a request, let in and picked up
    assert out["connected"] and out["greeted"], logged
    assert spoken[:len(calls.sentences(democall.GREETING))] == calls.sentences(democall.GREETING)
    assert out["loud_at_greeting"] > 20, "the greeting's audio did not reach the phone"
    assert out["echoed"], logged
    assert f"I heard: {SAID}" in " ".join(spoken)
    assert out["loud_at_echo"] > out["loud_at_greeting"] + 10, "the echo's audio did not reach the phone"
    assert mailed == []                                     # the base class ran, and mailed nothing
    assert not any(SAID in line or "review desk" in line for line in logged)   # nor logged the words
    assert out["dir_live"] and out["forgotten"] and not s.dir.exists()      # its SDP and chunks are gone
    assert chat_state["ended"] == 0                         # the caller ended it: the demo sent no end_call
    assert not list((tmp_path / "calls").rglob("*")) or not any(
        p.is_file() for p in (tmp_path / "calls").rglob("*"))
    assert not calls.LIVE_FILE.exists()
