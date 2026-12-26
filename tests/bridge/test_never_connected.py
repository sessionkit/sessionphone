"""An answered call that never connected says so: a log line and one mail.

Fakes only: no account, no call, no network.
"""
import asyncio
import re
import threading
import time
import types

import pytest

from sessionphone.bridge import calls


class FakePC:
    localDescription = types.SimpleNamespace(sdp="v=0\na=candidate:1 1 udp 1 10.0.0.1 9 typ host\n")
    set_local_delay = 0.0

    async def setRemoteDescription(self, _):
        pass

    async def createAnswer(self):
        return object()

    async def setLocalDescription(self, _):
        await asyncio.sleep(self.set_local_delay)

    async def close(self):
        pass


class Rig:
    def __init__(self, monkeypatch, tmp_path, accept=None, mail_fails=False):
        self.logged, self.mailed = [], []
        monkeypatch.setattr(calls, "log", self.logged.append)
        monkeypatch.setattr(calls, "RING", False)
        monkeypatch.setattr(calls.earleg, "end", lambda *a: None)

        def mail_in(*a, **k):
            if mail_fails:
                raise OSError("mail is down")
            self.mailed.append((a, k))
        monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(mail_in=mail_in))
        msg = types.SimpleNamespace(accept_incoming_call=accept or (lambda sdp: None),
                                    end_call=lambda: None)
        s = calls.CallSession.__new__(calls.CallSession)
        s.account = types.SimpleNamespace(get_message_by_id=lambda _id: msg)
        s.manager = types.SimpleNamespace(forget=lambda x: None)
        s.chat_id, s.msg_id, s.offer_sdp = 12, 7, "v=0\n"
        s.chat_name, s.caller, s.has_video = "Alice Chat", "Alice", False
        s.root_id, s.dir, s.pc = "call-12-1@test", tmp_path / "call", None
        s.connected, s.started, s.last_heard = False, None, None
        s.wait_task, s.tasks = None, []
        s.turn_pending, s.turn_parts = set(), []
        s.heard = types.SimpleNamespace(event=lambda *a, **k: None)
        s.transcripts = []
        s.transcript_out = lambda: None
        for name in ("_roots_end", "_live_clear", "_turn_cancel", "_noreply_cancel", "_rec_end"):
            setattr(s, name, lambda *a: None)
        s._unanswered = lambda why: None
        s._dead_end_call = lambda why: None

        async def names():
            pass

        async def build_pc():
            s.pc = FakePC()
            return s.pc
        s._names, s._build_pc = names, build_pc
        self.s = s

    def lines(self):
        return [x for x in self.logged if x.startswith("NEVER CONNECTED msg")]

    def subjects(self):
        return [k.get("subject", "") for _a, k in self.mailed if k.get("subject", "").startswith("NEVER CONNECTED")]

    async def mail_arrived(self, n=1):
        for _ in range(300):
            if len(self.mailed) >= n or any(x.startswith("never-connected mail failed") for x in self.logged):
                return
            await asyncio.sleep(0.01)

    async def settle(self, expect=True):
        """Wait for the mail to arrive, then give a stray second one a moment."""
        if expect:
            await self.mail_arrived()
        await asyncio.sleep(0.05)


@pytest.fixture
def rig(monkeypatch, tmp_path):
    return Rig(monkeypatch, tmp_path)


def closed_after(rig, ago=38.0, **kw):
    """A session accepted `ago` s ago, closed by the real close()."""
    s = rig.s
    s.pc = FakePC()
    s.accept_took = 0.4
    s.accepted_at = time.time() - ago
    s.connected = kw.get("connected", False)
    expect = not s.connected

    async def go():
        for _ in range(kw.get("replies", 0)):
            s.replied("mouth")
        await s.close("CallEnded event")
        await rig.settle(expect)
        if kw.get("again"):
            s.pc = FakePC()     # a second close that gets past the pc test
            await s.close("CallEnded event")
            await rig.settle(expect)
    asyncio.run(go())


def test_the_accept_is_stamped_as_asked_before_core_is_called(monkeypatch, tmp_path):
    """Core queues the accept's mail inside the call, so its MsgDelivered may come
    before the call returns: accept_asked is set first, and accept_took runs from it."""
    seen = []
    r = Rig(monkeypatch, tmp_path, accept=lambda sdp: (seen.append(r.s.accept_asked), time.sleep(0.2)))
    before = time.time()
    asyncio.run(r.s.run())
    (asked,) = seen
    assert asked is not None and before <= asked <= time.time()
    assert r.s.accept_asked == asked
    assert 0.2 <= r.s.accept_took < 2.0
    assert r.s.accept_left is None and r.s.accept_failed is False


def test_the_accepted_line_says_how_long_the_accept_took(monkeypatch, tmp_path):
    FakePC.set_local_delay = 0.5
    try:
        r = Rig(monkeypatch, tmp_path, accept=lambda sdp: time.sleep(0.2))
        asyncio.run(r.s.run())
    finally:
        FakePC.set_local_delay = 0.0
    (line,) = [x for x in r.logged if x.startswith("ACCEPTED")]
    assert re.match(r"^ACCEPTED msg 7 in \d+\.\ds$", line), line
    assert 0.2 <= r.s.accept_took < 0.6
    assert r.s.accepted_at is not None
    assert not r.lines()


def test_an_accepted_call_that_closes_unconnected_says_so_once(rig):
    closed_after(rig, 38, again=True)
    (line,) = rig.lines()
    m = re.search(r"ended (\d+) s after the accept", line)
    assert m and 37 <= int(m.group(1)) <= 39, line
    (args, kw), = [x for x in rig.mailed if x[1]["subject"].startswith("NEVER CONNECTED")]
    assert kw["in_reply_to"] == rig.s.root_id
    assert args[:3] == ("Alice Chat", 12, "call")
    assert "Alice" in args[3]
    assert len(rig.mailed) == 1


def test_a_connected_call_says_nothing_of_it(rig):
    closed_after(rig, 38, connected=True)
    assert not rig.lines() and not rig.mailed


def test_a_call_never_accepted_says_nothing_of_it(rig):
    s = rig.s
    s.pc = FakePC()
    s.accepted_at = None

    async def go():
        await s.close("CallEnded event")
        await rig.settle(False)
    asyncio.run(go())
    assert not rig.lines() and not rig.mailed


def test_reply_lines_into_an_unconnected_call_are_counted(monkeypatch, tmp_path):
    r = Rig(monkeypatch, tmp_path)
    s = r.s
    s.awaiting = ()
    s.replied("mouth")
    s.replied("mouth")
    s.connected = True
    s.replied("mouth")
    assert s.unheard == 2
    for n, phrase in ((2, "2 reply lines you sent into it were not heard"),
                      (1, "1 reply line you sent into it was not heard")):
        r = Rig(monkeypatch, tmp_path)
        r.s.awaiting = ()
        closed_after(r, replies=n)
        assert r.lines()[0].endswith(f"unheard reply lines: {n}; accept mail: no word from core that it left")
        assert phrase in r.mailed[0][0][3]
    r = Rig(monkeypatch, tmp_path)
    r.s.awaiting = ()
    closed_after(r)
    assert r.lines()[0].endswith("unheard reply lines: 0; accept mail: no word from core that it left")
    body = r.mailed[0][0][3]
    assert "reply line you sent" not in body and "reply lines you sent" not in body


def test_a_call_closed_during_the_accept_says_so_after_it(monkeypatch, tmp_path):
    gate, inside = threading.Event(), threading.Event()

    def accept(sdp):
        inside.set()
        gate.wait(5)
    r = Rig(monkeypatch, tmp_path, accept=accept)

    async def go():
        t = asyncio.ensure_future(r.s.run())
        for _ in range(500):
            if inside.is_set():
                break
            await asyncio.sleep(0.01)
        await r.s.close("CallEnded event")
        assert not r.lines()
        gate.set()
        await asyncio.wait_for(t, 5)
        await r.settle()
    try:
        asyncio.run(go())
    finally:
        gate.set()
    (line,) = r.lines()
    assert "ended during the accept" in line
    assert len(r.mailed) == 1
    assert any(x.startswith("ACCEPTED msg 7 in") for x in r.logged)


def test_a_mail_that_fails_is_logged_and_close_still_ends(monkeypatch, tmp_path):
    r = Rig(monkeypatch, tmp_path, mail_fails=True)
    closed_after(r)
    assert r.s.pc is None and r.s.closed
    assert any(x.startswith("never-connected mail failed") for x in r.logged)


def test_a_slow_mail_never_holds_the_close(monkeypatch, tmp_path):
    """The mail goes off the loop: a mail_in that blocks does not hold close()."""
    r = Rig(monkeypatch, tmp_path)
    gate, inside = threading.Event(), threading.Event()

    def slow(*a, **k):
        inside.set()
        gate.wait(5)
        r.mailed.append((a, k))
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(mail_in=slow))
    s = r.s
    s.pc, s.accept_took, s.accepted_at = FakePC(), 0.4, time.time() - 38

    async def go():
        await asyncio.wait_for(s.close("CallEnded event"), 2)
        back_first = not r.mailed       # close() is back and the mail is still being sent
        for _ in range(300):
            if inside.is_set():
                break
            await asyncio.sleep(0.01)
        gate.set()
        await r.mail_arrived()
        return back_first
    try:
        back_first = asyncio.run(go())
    finally:
        gate.set()
    assert back_first and inside.is_set() and len(r.mailed) == 1


def test_the_line_and_the_mail_are_as_written():
    assert calls.never_connected_line(7, "38 s after the accept", 0.44, 2) == \
        "NEVER CONNECTED msg 7: ended 38 s after the accept; accept took 0.4s; unheard reply lines: 2"
    body = ("The call from Alice (call msg 7) was answered and never connected: it ended "
            "during the accept. Core took 10.0 s to accept it. The caller heard nothing, "
            "and nothing was heard from them.")
    assert calls.never_connected_mail("Alice", 7, "during the accept", 10.0, 0) == (
        "NEVER CONNECTED Alice: ended during the accept", body)


# --- connected inside the accept; the bot's own close; the accept's own time; the mail's start


def _held_accept(monkeypatch, tmp_path, close_inside):
    """run() with core's accept held; the call connects while it is held, and with
    CLOSE_INSIDE ends before the accept returns. -> the rig, after run() is back."""
    gate, inside = threading.Event(), threading.Event()

    def accept(sdp):
        inside.set()
        gate.wait(5)
    r = Rig(monkeypatch, tmp_path, accept=accept)

    async def go():
        t = asyncio.ensure_future(r.s.run())
        for _ in range(500):
            if inside.is_set():
                break
            await asyncio.sleep(0.01)
        r.s.connected = True        # the phone had the answer before core's accept returned
        if close_inside:
            await r.s.close("CallEnded event")
        gate.set()
        await asyncio.wait_for(t, 5)
        if not close_inside:
            assert r.s.accepted_at is not None
            await r.s.close("CallEnded event")
        await r.settle(False)
    try:
        asyncio.run(go())
    finally:
        gate.set()
    return r


@pytest.mark.parametrize("close_inside", [True, False])
def test_a_call_that_connected_inside_the_accept_is_never_said_to_be_one(monkeypatch, tmp_path, close_inside):
    r = _held_accept(monkeypatch, tmp_path, close_inside)
    assert any(x.startswith("ACCEPTED msg 7 in") for x in r.logged)
    assert not r.lines() and not r.subjects()
    assert (r.s.accepted_at is None) == close_inside


@pytest.mark.parametrize("how", ["by_bot", "bot_ends"])
def test_the_bots_own_close_of_an_unconnected_call_says_it_too(monkeypatch, tmp_path, how):
    r = Rig(monkeypatch, tmp_path)
    s = r.s
    s.awaiting = ()
    s.pc, s.accept_took, s.accepted_at = FakePC(), 0.4, time.time() - 12
    if how == "bot_ends":
        s.bot_ends = True

    async def go():
        s.replied("mouth")
        await s.close("dc-hangup", by_bot=(how == "by_bot"))
        await r.settle()
    asyncio.run(go())
    (line,) = r.lines()
    m = re.search(r"ended (\d+) s after the accept", line)
    assert m and 11 <= int(m.group(1)) <= 13 and line.endswith("unheard reply lines: 1; accept mail: no word from core that it left"), line
    (subject,) = r.subjects()
    assert subject.startswith("NEVER CONNECTED Alice: ended ")
    assert "1 reply line you sent into it was not heard" in r.mailed[0][0][3]


def test_the_line_and_the_mail_carry_the_sessions_own_accept_time(monkeypatch, tmp_path):
    r = Rig(monkeypatch, tmp_path, accept=lambda sdp: time.sleep(0.3))

    async def go():
        await r.s.run()
        await r.s.close("CallEnded event")
        await r.settle()
    asyncio.run(go())
    took = r.s.accept_took
    assert 0.3 <= took < 1.0
    (line,) = r.lines()
    assert f"accept took {took:.1f}s" in line
    assert f"Core took {took:.1f} s to accept it" in r.mailed[0][0][3]


def test_a_mail_that_cannot_start_is_logged_and_close_still_ends(monkeypatch, tmp_path):
    r = Rig(monkeypatch, tmp_path)

    def boom(task):
        raise RuntimeError("no executor")
    monkeypatch.setattr(calls, "_keep", boom)
    closed_after(r)
    assert r.s.pc is None and r.s.closed
    assert any(x.startswith("never-connected mail failed") for x in r.logged)
    assert len(r.lines()) == 1
