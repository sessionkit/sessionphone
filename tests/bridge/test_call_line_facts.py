"""A call turn's line carries its times and sessionvoice's facts (stubbed)."""
import asyncio
import datetime

import pytest

from sessionphone.bridge import calls


class _NoSink:
    def turn(self, *a, **k):
        pass

    def partial(self, *a, **k):
        pass


def _session():
    s = object.__new__(calls.CallSession)
    s.chat_id, s.chat_name, s.caller = 12, "Bob", "Bob"
    s.lines, s.preview_id = [], None
    s.root_id = "call-test@example.org"
    s.guest_list = lambda: ["eve@example.org"]
    s.heard = _NoSink()
    s.turn_start = s.turn_end = None
    s.turn_parts, s.turn_pending = [], set()
    s.speaking, s.turn_timer = False, None
    return s


@pytest.fixture
def mailed(monkeypatch):
    out = []
    monkeypatch.setattr(calls, "_hooks", calls.Hooks(
        lambda m: None, lambda p: "", lambda *a, **k: out.append((a, k))))
    return out


def _stub(monkeypatch, ret=None, boom=False):
    seen = []

    def f(text, start):
        seen.append((text, start))
        if boom:
            raise RuntimeError("x")
        return ret
    monkeypatch.setattr(calls, "call_facts", f)
    return seen


def _mail(s, text="can you check the build"):
    asyncio.run(s._mail_turn(text))


def test_headers_with_facts(mailed, monkeypatch):
    seen = _stub(monkeypatch, {"Ears-Rule": "eve@hq=call", "Ears-Said": ""})
    s = _session()
    s.turn_start, s.turn_end = 100.0, 103.5
    _mail(s)
    (_, kw), = mailed
    h = kw["headers"]
    assert set(h) == {"Medium", "Ears-Kind", "Ears-Source", "Ears-Start", "Ears-End", "Ears-Rule"}
    assert h["Medium"] == "voice" and h["Ears-Kind"] == "spoken" and h["Ears-Source"] == "call"
    assert h["Ears-Rule"] == "eve@hq=call"
    assert seen == [("can you check the build", 100.0)]
    a, b = (datetime.datetime.fromisoformat(h[k]) for k in ("Ears-Start", "Ears-End"))
    assert a.utcoffset() is not None
    assert a.timestamp() == 100.0 and b.timestamp() == 103.5
    assert len(h["Ears-Start"].split(".")[1].split("+")[0].split("-")[0]) == 3


def test_no_guest_no_times(mailed, monkeypatch):
    """Alone on the call, every turn is for the seat that holds it: with times
    its pager would let a turn with no name in it go by."""
    seen = _stub(monkeypatch, {"Ears-Rule": "eve@hq=call"})
    s = _session()
    s.guest_list = list
    s.turn_start, s.turn_end = 100.0, 103.5
    _mail(s)
    h = mailed[0][1]["headers"]
    assert h == {"Medium": "voice", "Ears-Kind": "spoken", "Ears-Source": "call",
                 "Ears-Rule": "eve@hq=call"}
    assert seen == [("can you check the build", 100.0)]


def test_a_guest_who_joins_brings_the_times(mailed, monkeypatch):
    _stub(monkeypatch, {})
    s = _session()
    here = []
    s.guest_list = lambda: list(here)
    _mail(s)
    here.append("eve@example.org")
    _mail(s)
    alone, room = (kw["headers"] for _, kw in mailed)
    assert not {"Ears-Start", "Ears-End"} & set(alone)
    assert {"Ears-Start", "Ears-End"} <= set(room)


def test_no_guest_raising_stub(mailed, monkeypatch):
    _stub(monkeypatch, boom=True)
    s = _session()
    s.guest_list = list
    _mail(s)
    assert mailed[0][1]["headers"] == {"Medium": "voice", "Ears-Kind": "spoken",
                                       "Ears-Source": "call"}


def test_times_default_and_ordered(mailed, monkeypatch):
    _stub(monkeypatch, {})
    _mail(_session())
    h = mailed[0][1]["headers"]
    a, b = (datetime.datetime.fromisoformat(h[k]) for k in ("Ears-Start", "Ears-End"))
    assert a <= b


def test_cleared_after_mail_and_noise(mailed, monkeypatch):
    _stub(monkeypatch, {})
    s = _session()
    s.turn_start, s.turn_end = 1.0, 2.0
    _mail(s)
    assert s.turn_start is None and s.turn_end is None
    mailed.clear()
    s.turn_start, s.turn_end = 1.0, 2.0
    _mail(s, "Um")
    assert mailed == [] and s.turn_start is None and s.turn_end is None


def test_no_facts_module(mailed, monkeypatch):
    monkeypatch.setattr(calls, "call_facts", None)
    s = _session()
    s.turn_start, s.turn_end = 1.0, 2.0
    _mail(s)
    assert mailed[0][1]["headers"] == {"Medium": "voice"}


def test_raising_stub_keeps_ours(mailed, monkeypatch):
    _stub(monkeypatch, boom=True)
    _mail(_session())
    h = mailed[0][1]["headers"]
    assert set(h) == {"Medium", "Ears-Kind", "Ears-Source", "Ears-Start", "Ears-End"}


def test_foreign_header_dropped(mailed, monkeypatch):
    _stub(monkeypatch, {"X-Evil": "1", "Ears-Said": "yes"})
    _mail(_session())
    h = mailed[0][1]["headers"]
    assert "X-Evil" not in h and h["Ears-Said"] == "yes"


def test_turn_began(monkeypatch):
    s = _session()
    clock = iter([5.0, 6.0, 7.0, 8.0])
    monkeypatch.setattr(calls.time, "time", lambda: next(clock))
    s._turn_began()
    assert s.turn_start == 5.0
    s._turn_began()
    assert s.turn_start == 5.0
    for attr, val in (("turn_parts", [(1, "a")]), ("turn_pending", {1})):
        t = _session()
        setattr(t, attr, val)
        t._turn_began()
        assert t.turn_start is None


class _Vad:
    def __init__(self, ins, paths):
        self.ins, self.paths = list(ins), list(paths)
        self.in_speech = False

    def feed(self, pcm):
        self.in_speech = self.ins.pop(0)
        return self.paths.pop(0)


def test_feed_rising_edge_and_chunk(monkeypatch):
    s = _session()
    got = []
    s._chunk = got.append
    monkeypatch.setattr(calls.time, "time", lambda: 42.0)
    vad = _Vad([False, True, True], [None, None, "p.wav"])
    s._feed(vad, b"")
    assert s.turn_start is None
    s._feed(vad, b"")
    assert s.turn_start == 42.0 and got == []
    s._feed(vad, b"")
    assert got == ["p.wav"]


def test_ears_dispatch_vad(monkeypatch):
    s = _session()
    monkeypatch.setattr(calls, "log", lambda *a, **k: None)
    monkeypatch.setattr(calls.time, "time", lambda: 9.0)
    ev = type("E", (), {"type": "vad", "get": lambda self, k, d=None: self.speech})()
    ev.speech = False
    s._ears_dispatch(ev)
    assert s.turn_start is None
    ev.speech = True
    s._ears_dispatch(ev)
    assert s.turn_start == 9.0


def test_chunk_sets_end_as_logged(monkeypatch, tmp_path):
    s = _session()
    s.chunk_n = 0
    s.tasks = []
    s.turn_timer = None
    s._rec_check = lambda: type("R", (), {"on": True})()
    s._rec_keep = lambda names: None

    async def heard(*a, **k):
        pass
    s._heard = heard
    lines = []
    monkeypatch.setattr(calls, "log", lines.append)
    monkeypatch.setattr(calls.time, "time", lambda: 1234.5678)

    async def go():
        s._chunk(tmp_path / "c.wav")
        await asyncio.gather(*s.tasks)
    asyncio.run(go())
    assert s.turn_end == 1234.5678
    assert "t=1234.568" in lines[0]


def test_turn_times(monkeypatch):
    monkeypatch.setattr(calls.time, "time", lambda: 50.0)
    s = _session()
    s.turn_end = 20.0
    assert s._turn_times() == (20.0, 20.0)
    assert s.turn_start is None and s.turn_end is None
    s.turn_start = 10.0
    assert s._turn_times() == (10.0, 50.0)
    s.turn_start, s.turn_end = 30.0, 20.0
    assert s._turn_times() == (20.0, 20.0)


def test_the_owners_turns_say_so(mailed, monkeypatch):
    _stub(monkeypatch, {"Ears-Caller": "owner"})        # nobody but the bridge may say it
    s = _session()
    _mail(s)
    s.owner_call = True
    _mail(s)
    s.guest_list = list
    _mail(s)
    assert [kw["headers"].get("Ears-Caller") for _, kw in mailed] == [None, "owner", "owner"]


def test_the_owners_turn_with_no_ears_is_plain_mail_as_before(mailed, monkeypatch):
    monkeypatch.setattr(calls, "call_facts", None)
    s = _session()
    s.owner_call = True
    _mail(s)
    assert mailed[0][1]["headers"] == {"Medium": "voice"}
