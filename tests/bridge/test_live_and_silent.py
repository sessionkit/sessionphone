"""The probe names silent calls apart, by the chat's rule (bridge/livecall.py).

A call is open while it has a peer connection; it is live when it is open and
the caller was heard in the last LIVE_SILENT_S. A real socket; fake calls.
"""
import ast
import asyncio
import json
import pathlib
import struct
import types

import pytest

from sessionphone.bridge import calls, livecall, mouthleg

NOW = 10_000.0
CHAT = 12


@pytest.fixture(autouse=True)
def clock(tmp_path, monkeypatch):
    """One fixed clock for the probe and for live_for_chat; no real home."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    fixed = types.SimpleNamespace(time=lambda: NOW)
    monkeypatch.setattr(mouthleg, "time", fixed)
    monkeypatch.setattr(calls, "time", fixed)
    logs = []
    monkeypatch.setattr(calls, "_hooks", calls.Hooks(logs.append, None, None))
    return logs


class Line:
    was_cut = False

    def __init__(self, voice):
        self.voice = voice

    def say(self, pcm, on_queue=None):
        self.voice.q.append(pcm)
        return True

    def end(self, on_over=None):
        if on_over is not None:
            on_over()

    def cut(self):
        return 0.0


class Voice:
    def __init__(self):
        self.q = []

    def line(self, who="", floor=False):
        return Line(self)


class Session:
    """A fake call with no `connected` at all unless one is given."""

    def __init__(self, live=True, **kw):
        self.pc = object() if live else None
        self.voice, self.lines = Voice(), []
        self.echo = types.SimpleNamespace(spoken=lambda *a, **k: None, cut=lambda *a: None)
        self.__dict__.update(kw)


def heard(ago):
    """A connected call whose caller was last heard AGO seconds back."""
    return Session(connected=True, started=NOW - 3600, last_heard=NOW - ago)


class Manager:
    def __init__(self, sessions):
        self.sessions = sessions


def frame(kind, payload=b""):
    return kind + struct.pack(">I", len(payload)) + payload


def exchange(mgr, header, frames=()):
    async def go(path):
        server = await mouthleg.serve(mgr, path, lambda *_: None)
        r, w = await asyncio.open_unix_connection(str(path))
        w.write((json.dumps(header) + "\n").encode())
        first, last = json.loads(await r.readline()), None
        if frames and first.get("ok"):
            for f in frames:
                w.write(f)
            last = json.loads(await r.readline())
        w.close()
        server.close()
        return first, last

    # a relative name in the test's own folder (the clock fixture went there):
    # a unix socket's path is capped at 104 bytes on macOS, and tmp_path is long
    return asyncio.run(go(pathlib.Path("s.sock")))


def probe(mgr):
    return exchange(mgr, {"probe": True})[0]


def test_the_probe_names_a_silent_call_apart_and_a_frame_brings_it_back():
    mgr = Manager({1: heard(2), 2: heard(301), 3: Session(live=False)})
    got = probe(mgr)
    assert got["ok"] and got["sounds"] is True
    assert got["calls"] == [1] and got["silent"] == {"2": 301}
    mgr.sessions[2].last_heard = NOW      # a frame comes back
    got = probe(mgr)
    assert got["calls"] == [1, 2] and got["silent"] == {}


def test_the_probe_reads_both_lists_at_one_instant(monkeypatch):
    ticks = iter(range(int(NOW), int(NOW) + 1000, 2))
    monkeypatch.setattr(mouthleg, "time", types.SimpleNamespace(time=lambda: next(ticks)))
    # the header's stamp takes the first tick; the next is 299 s after the frame
    s = Session(connected=True, started=0.0, last_heard=NOW + 2 - 299)
    got = probe(Manager({1: s}))
    assert got["calls"] == [1] and got["silent"] == {}


def test_a_connecting_call_is_live_and_one_never_heard_goes_by_started():
    connecting = Session(connected=False, started=NOW - 3600, last_heard=None)
    fresh = Session(connected=True, started=NOW - 5, last_heard=None)
    old = Session(connected=True, started=NOW - 400, last_heard=None)
    mgr = Manager({1: connecting, 2: fresh, 3: old})
    assert mouthleg.live(mgr) == [1, 2]
    assert mouthleg.silent(mgr) == {"3": 400}


def test_a_call_with_no_connected_at_all_is_live_while_open():
    mgr = Manager({1: Session(started=NOW - 3600, last_heard=NOW - 3600), 2: Session(live=False)})
    assert mouthleg.live(mgr) == [1] and mouthleg.silent(mgr) == {}


def test_a_line_to_a_silent_call_by_its_number_is_taken_whole():
    s = heard(900)
    pcm = b"\x01\x00" * 4800
    first, last = exchange(Manager({1: s}), {"call": 1, "text": "Still there?"},
                           [frame(b"A", pcm), frame(b"D")])
    assert first == {"ok": True, "call": 1}
    assert last["ended"] == "done" and last["queued_s"] == 0.1
    assert sum(len(a) for a in s.voice.q) == 4800


def test_the_refusal_of_a_call_that_is_not_open_lists_the_silent_one_too():
    mgr = Manager({1: heard(2), 2: heard(900), 3: Session(live=False)})
    first, _ = exchange(mgr, {"call": 3, "text": "hi"})
    assert not first["ok"] and first["calls"] == [1, 2]


def test_the_probe_and_live_for_chat_agree(clock):
    m = calls.CallManager.__new__(calls.CallManager)
    m.sessions = {}
    for n, connected, ago in ((1, True, 2), (2, True, 900), (3, False, 900)):
        s = object.__new__(calls.CallSession)
        s.chat_id, s.msg_id, s.pc, s.manager = CHAT, n, object(), m
        s.connected, s.started, s.last_heard = connected, NOW - 3600, NOW - ago
        m.sessions[n] = s
    got = probe(m)
    assert [s.msg_id for s in m.live_for_chat(CHAT)] == got["calls"] == [1, 3]
    assert got["silent"] == {"2": 900}
    m.live_for_chat(CHAT)
    said = [ln for ln in clock if "not live (still open)" in ln]
    assert len(said) == 1 and "msg 2: no audio from the caller for 900 s (over 300 s)" in said[0]


@pytest.mark.parametrize("ago, is_live", [(299, True), (300, True), (301, False)])
def test_live_and_silent_split_the_open_calls(ago, is_live):
    mgr = Manager({1: heard(ago), 2: heard(2), 3: Session(live=False)})
    live, silent = mouthleg.live(mgr, NOW), {int(k) for k in mouthleg.silent(mgr, NOW)}
    assert not set(live) & silent
    assert sorted(set(live) | silent) == mouthleg.open_calls(mgr) == [1, 2]
    assert (1 in live) is is_live


def test_livecall_imports_nothing_of_sessionphone():
    tree = ast.parse(pathlib.Path(livecall.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] != "sessionphone", node.module
        elif isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] != "sessionphone" for a in node.names)
