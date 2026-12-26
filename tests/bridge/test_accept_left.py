"""Whether a call's accept mail left, and when: core's send events, said in bot.log.

Fakes only: no account, no call, no network.
"""
import asyncio
import contextvars
import re
import threading
import time
import types

import pytest

from sessionphone.bridge import bot, calls

REAL_LOG = calls.log        # the rigs below patch calls.log; the stamp rows put this back


class FakePC:
    async def close(self):
        pass


def make_session(monkeypatch, tmp_path, chat_id=12, msg_id=7, asked=None):
    logged, mailed = [], []
    monkeypatch.setattr(calls, "log", logged.append)
    monkeypatch.setattr(calls, "RING", False)
    monkeypatch.setattr(calls.earleg, "end", lambda *a: None)
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(
        mail_in=lambda *a, **k: mailed.append((a, k))))
    s = calls.CallSession.__new__(calls.CallSession)
    s.account = types.SimpleNamespace()
    s.manager = types.SimpleNamespace(forget=lambda x: None)
    s.chat_id, s.msg_id, s.offer_sdp = chat_id, msg_id, "v=0\n"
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
    s.accept_asked = asked
    return s, logged, mailed


class Acct:
    def __init__(self, system="CallAccepted", quote_id=7, kind="WithMessage", raises=False):
        self.reads = 0
        quote = None if quote_id is None else types.SimpleNamespace(kind=kind, message_id=quote_id)
        snap = types.SimpleNamespace(system_message_type=system, quote=quote)

        def get_snapshot():
            if raises:
                raise OSError("rpc down")
            return snap
        self.msg = types.SimpleNamespace(get_snapshot=get_snapshot)

    def get_message_by_id(self, _id):
        self.reads += 1
        return self.msg


def manager(*sessions):
    m = calls.CallManager.__new__(calls.CallManager)
    m.sessions = {s.msg_id: s for s in sessions}
    return m


def ours(logged):
    return [x for x in logged if x.startswith("ACCEPT ")]


def test_the_accept_mail_left_is_logged_once(monkeypatch, tmp_path):
    now = time.time()
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=now - 1.0)
    m, acct = manager(s), Acct()
    m.sent(acct, True, 12, 99)
    (line,) = ours(logged)
    assert re.match(r"^ACCEPT LEFT msg 7: core says the accept's mail left 1\.[0-2]s after it was asked$", line), line
    assert s.accept_left == pytest.approx(1.0, abs=0.5)
    m.sent(acct, True, 12, 99)
    assert len(ours(logged)) == 1
    assert acct.reads == 1            # its accept has left: a later send in the chat reads nothing
    s.accept_sent(True, now + 5)      # the guard itself, whatever the manager filters
    assert len(ours(logged)) == 1


def test_a_failed_accept_mail_is_logged(monkeypatch, tmp_path):
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 1.0)
    manager(s).sent(Acct(), False, 12, 99)
    (line,) = ours(logged)
    assert line.startswith("ACCEPT FAILED msg 7")
    assert s.accept_failed is True and s.accept_left is None
    later = Acct()
    manager(s).sent(later, True, 12, 100)     # core's word is in: a later send in the chat reads nothing
    assert later.reads == 0 and len(ours(logged)) == 1


def test_the_failed_line_is_as_written(monkeypatch, tmp_path):
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=100.0)
    s.accept_sent(False, 100.5)
    assert logged == ["ACCEPT FAILED msg 7: core could not send the accept's mail (0.5s after it was asked)"]
    s.accept_sent(True, 101.0)          # once: a later word changes nothing
    assert len(logged) == 1 and s.accept_left is None


def test_a_connected_call_has_its_line_too(monkeypatch, tmp_path):
    """Every answered call, connected or not: the completed ones are the baseline."""
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 0.5)
    s.connected = True
    manager(s).sent(Acct(), True, 12, 99)
    (line,) = ours(logged)
    assert line.startswith("ACCEPT LEFT msg 7: ")


def test_two_answered_calls_in_a_chat_each_get_their_own(monkeypatch, tmp_path):
    a, _first, _ = make_session(monkeypatch, tmp_path, msg_id=7, asked=time.time() - 1.0)
    b, logged, _ = make_session(monkeypatch, tmp_path, msg_id=8, asked=time.time() - 1.0)
    m = manager(a, b)
    m.sent(Acct(quote_id=8), False, 12, 99)
    assert b.accept_failed is True and a.accept_failed is False and a.accept_left is None
    m.sent(Acct(quote_id=7), True, 12, 100)
    assert a.accept_left is not None and b.accept_left is None
    first, second = ours(logged)
    assert first.startswith("ACCEPT FAILED msg 8") and second.startswith("ACCEPT LEFT msg 7")


def test_a_chat_id_that_comes_as_text_is_the_same_chat(monkeypatch, tmp_path):
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 1.0)
    manager(s).sent(Acct(), True, "12", "99")
    assert len(ours(logged)) == 1


def test_another_message_in_the_chat_is_not_the_accept(monkeypatch, tmp_path):
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 1.0)
    manager(s).sent(Acct(system="Unknown"), True, 12, 99)
    assert not ours(logged) and not logged
    assert s.accept_left is None and s.accept_failed is False


def test_the_accept_of_another_call_is_not_this_ones(monkeypatch, tmp_path):
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 1.0)
    manager(s).sent(Acct(quote_id=8), True, 12, 99)
    assert not logged
    assert s.accept_left is None and s.accept_failed is False


def test_an_accept_with_no_quote_to_tell_by_is_the_one_answered_calls(monkeypatch, tmp_path):
    for acct in (Acct(kind="JustText", quote_id=7), Acct(quote_id=None)):
        s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 1.0)
        manager(s).sent(acct, True, 12, 99)
        assert len(ours(logged)) == 1 and s.accept_left is not None


def test_an_accept_with_no_quote_is_nobodys_when_two_calls_are_answered(monkeypatch, tmp_path):
    a, _first, _ = make_session(monkeypatch, tmp_path, msg_id=7, asked=time.time() - 1.0)
    b, logged, _ = make_session(monkeypatch, tmp_path, msg_id=8, asked=time.time() - 1.0)
    manager(a, b).sent(Acct(quote_id=None), True, 12, 99)
    manager(a, b).sent(Acct(kind="JustText", quote_id=7), True, 12, 99)
    assert not logged and a.accept_left is None and b.accept_left is None


@pytest.mark.parametrize("case", ["no session", "other chat", "never asked"])
def test_no_answered_call_in_the_chat_reads_nothing(monkeypatch, tmp_path, case):
    if case == "no session":
        s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time())
        m = manager()
    elif case == "other chat":
        s, logged, _ = make_session(monkeypatch, tmp_path, chat_id=13, asked=time.time())
        m = manager(s)
    else:
        s, logged, _ = make_session(monkeypatch, tmp_path, asked=None)
        m = manager(s)
    acct = Acct()
    m.sent(acct, True, 12, 99)
    assert acct.reads == 0
    assert not logged


def test_a_read_that_raises_is_logged_never_raised(monkeypatch, tmp_path):
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 1.0)
    manager(s).sent(Acct(raises=True), True, 12, 99)
    (line,) = logged
    assert line.startswith("accept mail check failed for msg 99")
    assert s.accept_left is None


def never_connected(monkeypatch, tmp_path, left=None, failed=False):
    s, logged, mailed = make_session(monkeypatch, tmp_path)
    s.pc = FakePC()
    s.accept_took = 0.4
    s.accepted_at = time.time() - 38
    s.accept_asked = s.accepted_at - 0.4
    s.accept_left, s.accept_failed = left, failed

    async def go():
        await s.close("CallEnded event")
        for _ in range(300):
            if mailed:
                break
            await asyncio.sleep(0.01)
    asyncio.run(go())
    (line,) = [x for x in logged if x.startswith("NEVER CONNECTED msg")]
    (args, kw), = mailed
    return line, kw["subject"], args[3]


def test_never_connected_says_whether_the_accept_mail_left(monkeypatch, tmp_path):
    line, subject, body = never_connected(monkeypatch, tmp_path, left=0.8)
    assert line.endswith("; accept mail: left 0.8 s after it was asked")
    assert "heard from them. The accept's mail to the phone: left 0.8 s after it was asked." in body
    assert re.match(r"^NEVER CONNECTED Alice: ended 3\d s after the accept$", subject)
    line, subject2, body = never_connected(monkeypatch, tmp_path)
    assert line.endswith("; accept mail: no word from core that it left")
    assert "The accept's mail to the phone: no word from core that it left." in body
    line, subject3, body = never_connected(monkeypatch, tmp_path, failed=True)
    assert line.endswith("; accept mail: failed to send")
    assert "The accept's mail to the phone: failed to send." in body
    assert subject2 == subject3 == subject


def test_the_old_line_and_mail_are_unchanged_without_it():
    assert calls.never_connected_line(7, "38 s after the accept", 0.44, 2) == (
        "NEVER CONNECTED msg 7: ended 38 s after the accept; accept took 0.4s; "
        "unheard reply lines: 2")
    assert calls.never_connected_mail("Alice", 7, "during the accept", 10.0, 0) == (
        "NEVER CONNECTED Alice: ended during the accept",
        ("The call from Alice (call msg 7) was answered and never connected: "
         "it ended during the accept. Core took 10.0 s to accept it. "
         "The caller heard nothing, and nothing was heard from them."))


def test_the_line_and_the_mail_with_it_are_as_written():
    assert calls.never_connected_line(7, "during the accept", 10.0, 0, accept_mail="no word from core that it left") == (
        "NEVER CONNECTED msg 7: ended during the accept; accept took 10.0s; "
        "unheard reply lines: 0; accept mail: no word from core that it left")
    assert calls.never_connected_mail("Alice", 7, "38 s after the accept", 0.44, 2,
                                      accept_mail="left 0.8 s after it was asked") == (
        "NEVER CONNECTED Alice: ended 38 s after the accept",
        ("The call from Alice (call msg 7) was answered and never connected: "
         "it ended 38 s after the accept. Core took 0.4 s to accept it. "
         "The caller heard nothing, and nothing was heard from them. "
         "The accept's mail to the phone: left 0.8 s after it was asked. "
         "2 reply lines you sent into it were not heard."))
    assert calls.accept_mail_said(None, False) == "no word from core that it left"
    assert calls.accept_mail_said(0.84, False) == "left 0.8 s after it was asked"
    assert calls.accept_mail_said(0.84, True) == "failed to send"


def test_a_callers_name_cannot_move_the_mails_sentence():
    """The caller's name is theirs to choose, and it is in the body: the sentence is said once, at its place."""
    _subject, body = calls.never_connected_mail("heard from them.", 7, "during the accept", 1.0, 1,
                                                accept_mail="no word from core that it left")
    assert body.count("The accept's mail to the phone: no word from core that it left.") == 1
    assert body.endswith("heard from them. The accept's mail to the phone: no word from core that it left. "
                         "1 reply line you sent into it was not heard.")


def test_the_module_hands_send_events_to_its_manager():
    """bot.py calls calls.sent: it is the manager's own, as incoming and ended are."""
    assert calls.sent == calls._manager.sent


class Events:
    def __init__(self, *events):
        self.events, self.done = list(events), threading.Event()

    def wait_for_event(self):
        if self.events:
            return self.events.pop(0)
        self.done.set()
        threading.Event().wait()


def test_the_event_loop_hands_delivered_and_failed_to_calls(monkeypatch):
    got, logged = [], []
    monkeypatch.setattr(bot, "log", logged.append)

    def sent(account, delivered, chat_id, msg_id):
        got.append((delivered, chat_id, msg_id))
        if len(got) == 1:
            raise RuntimeError("boom")
    monkeypatch.setattr(bot, "calls", types.SimpleNamespace(sent=sent))
    acct = Events(types.SimpleNamespace(kind=bot.EventType.MSG_DELIVERED, chat_id=12, msg_id=99),
                  types.SimpleNamespace(kind=bot.EventType.MSG_FAILED, chat_id=12, msg_id=99))
    threading.Thread(target=bot.handle_events, args=(acct,), daemon=True).start()
    assert acct.done.wait(5)
    assert got == [(True, 12, 99), (False, 12, 99)]
    assert any(x.startswith("send event handler failed") for x in logged)


def test_a_bot_with_no_calls_ignores_the_send_events(monkeypatch):
    """No media pack: bot.calls is None, and a send event is nothing, never a traceback."""
    logged = []
    monkeypatch.setattr(bot, "log", logged.append)
    monkeypatch.setattr(bot, "calls", None)
    acct = Events(types.SimpleNamespace(kind=bot.EventType.MSG_DELIVERED, chat_id=12, msg_id=99),
                  types.SimpleNamespace(kind=bot.EventType.MSG_FAILED, chat_id=12, msg_id=99))
    threading.Thread(target=bot.handle_events, args=(acct,), daemon=True).start()
    assert acct.done.wait(5)
    assert logged == []


# --- the refine: a word after the close, the line's own stamp, the two clocks -------

def closed_unconnected(monkeypatch, tmp_path, m, ago=38.0):
    """A session of manager M, answered `ago` s ago, closed unconnected by the real close()."""
    s, logged, mailed = make_session(monkeypatch, tmp_path)
    s.manager = m
    m.sessions[s.msg_id] = s
    s.pc = FakePC()
    s.accept_took = 0.4
    s.accepted_at = time.time() - ago
    s.accept_asked = s.accepted_at - 0.4

    async def go():
        await s.close("CallEnded event")
        for _ in range(300):
            if mailed:
                break
            await asyncio.sleep(0.01)
    asyncio.run(go())
    return s, logged, mailed


def test_a_word_after_the_close_is_logged_and_says_so(monkeypatch, tmp_path):
    m = manager()
    s, logged, _ = closed_unconnected(monkeypatch, tmp_path, m)
    assert s.msg_id not in m.sessions
    (nc,) = [x for x in logged if x.startswith("NEVER CONNECTED msg")]
    assert nc.endswith("; accept mail: no word from core that it left")
    acct = Acct()
    m.sent(acct, True, 12, 99)
    (line,) = ours(logged)
    assert re.match(r"^ACCEPT LEFT msg 7: core says the accept's mail left 38\.\ds after it was asked, "
                    r"\d\.\ds after the call closed$", line), line
    assert acct.reads == 1 and s.accept_left is not None
    m.sent(acct, False, 12, 99)             # once: the closed call went with its word
    assert acct.reads == 1 and len(ours(logged)) == 1 and not m.late


def test_a_failed_word_after_the_close_says_so_too(monkeypatch, tmp_path):
    m = manager()
    s, logged, _ = closed_unconnected(monkeypatch, tmp_path, m)
    m.sent(Acct(), False, 12, 99)
    (line,) = ours(logged)
    assert re.match(r"^ACCEPT FAILED msg 7: core could not send the accept's mail "
                    r"\(38\.\ds after it was asked, \d\.\ds after the call closed\)$", line), line
    assert s.accept_failed is True and not m.late


def test_a_closed_call_is_kept_for_its_word_five_minutes_and_no_longer(monkeypatch, tmp_path):
    m = manager()
    s, logged, _ = closed_unconnected(monkeypatch, tmp_path, m)
    ((kept, closed_at),) = m.late.values()
    assert kept is s and calls.CallManager.LATE_WORD_S == 300.0
    m.forget(s)                             # a second close does not move its time
    assert m.late[s.msg_id] == (s, closed_at)
    m.late[s.msg_id] = (s, time.time() - 299.0)
    other = Acct(system="Unknown")
    m.sent(other, True, 12, 98)             # another message of the chat: read, and the call is still kept
    assert other.reads == 1 and s.msg_id in m.late
    wrong_chat = Acct()
    m.sent(wrong_chat, True, 13, 99)        # another chat's send: not read for this call
    assert wrong_chat.reads == 0
    m.late[s.msg_id] = (s, time.time() - 301.0)
    acct = Acct()
    m.sent(acct, True, 12, 99)
    assert acct.reads == 0 and not m.late and not ours(logged) and s.accept_left is None


def test_a_call_with_its_word_or_never_answered_is_not_kept(monkeypatch, tmp_path):
    for asked, left, failed in ((time.time() - 1.0, 0.8, False), (time.time() - 1.0, None, True), (None, None, False)):
        m = manager()
        s, _logged, _ = make_session(monkeypatch, tmp_path, asked=asked)
        s.accept_left, s.accept_failed = left, failed
        m.forget(s)
        assert not m.late


def test_a_word_after_the_close_and_before_the_accept_returns_is_in_the_mail(monkeypatch, tmp_path):
    """A call that ended during a slow accept: close() has run, core's word comes, then the accept returns."""
    m = manager()
    s, logged, mailed = make_session(monkeypatch, tmp_path, asked=time.time() - 2.0)
    s.manager, s.accept_took = m, 2.5
    m.forget(s)
    m.sent(Acct(), True, 12, 99)
    (line,) = ours(logged)
    assert line.startswith("ACCEPT LEFT msg 7: ") and "after the call closed" in line

    async def go():
        s._never_connected("during the accept")
        for _ in range(300):
            if mailed:
                break
            await asyncio.sleep(0.01)
    asyncio.run(go())
    (nc,) = [x for x in logged if x.startswith("NEVER CONNECTED msg")]
    assert re.search(r"; accept mail: left 2\.\d s after it was asked$", nc), nc
    assert "The accept's mail to the phone: left 2." in mailed[0][0][3]


def test_a_late_word_with_no_quote_is_the_one_calls_and_nobodys_among_two(monkeypatch, tmp_path):
    m = manager()
    _s, logged, _ = closed_unconnected(monkeypatch, tmp_path, m)
    m.sent(Acct(quote_id=None), True, 12, 99)
    (line,) = ours(logged)
    assert line.endswith("after the call closed")
    m = manager()
    closed, _first, _ = closed_unconnected(monkeypatch, tmp_path, m)
    live, logged, _ = make_session(monkeypatch, tmp_path, msg_id=8, asked=time.time() - 1.0)
    m.sessions[8] = live
    m.sent(Acct(quote_id=None), True, 12, 99)
    assert not ours(logged) and closed.accept_left is None and live.accept_left is None
    m.sent(Acct(quote_id=7), True, 12, 99)  # the quote tells: the closed call's, not the live one's
    (line,) = ours(logged)
    assert line.startswith("ACCEPT LEFT msg 7: ") and line.endswith("after the call closed")
    assert live.accept_left is None and 8 in m.sessions and not m.late


def real_log(monkeypatch):
    """calls.log itself, its lines caught at the hook: the call's stamp is in them."""
    out = []
    monkeypatch.setattr(calls, "log", REAL_LOG)
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(log=out.append, mail_in=lambda *a, **k: None))
    return out


@pytest.mark.parametrize("live_call", [None, 8])
def test_the_line_is_stamped_as_its_own_call(monkeypatch, tmp_path, live_call):
    """From the event thread, outside any call's task: with no live call the line had no stamp,
    and with another call live it had that call's."""
    s, _logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 1.0)
    out = real_log(monkeypatch)
    monkeypatch.setattr(calls, "_call_id", live_call)
    # a variable of this row's own: what an earlier row left in this thread's context is not read as "before"
    monkeypatch.setattr(calls, "_call_ctx", contextvars.ContextVar("row", default=calls._NO_CALL))
    before = calls._call_ctx.get()
    assert before is calls._NO_CALL
    manager(s).sent(Acct(), live_call is None, 12, 99)
    (line,) = out
    word = "LEFT" if live_call is None else "FAILED"
    assert line.startswith(f"CALL ACCEPT {word} msg 7: ") and line.endswith(" [call 7]"), line
    assert calls._call_ctx.get() is before  # the hearing thread's own context is as it was
    calls.log("after")
    assert out[-1] == ("CALL after [call 8]" if live_call else "CALL after")


def test_the_seconds_run_from_the_ask_not_from_the_accepts_return(monkeypatch, tmp_path):
    now = time.time()
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=now - 5.0)
    s.accepted_at, s.accept_took = now - 1.0, 4.0
    manager(s).sent(Acct(), True, 12, 99)
    (line,) = ours(logged)
    assert re.search(r" left 5\.[0-2]s after it was asked$", line), line
    assert 5.0 <= s.accept_left < 5.3


def test_the_word_is_stamped_when_it_is_heard_not_after_the_read(monkeypatch, tmp_path):
    s, _logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 1.0)
    acct = Acct()
    fast = acct.msg.get_snapshot
    acct.msg.get_snapshot = lambda: (time.sleep(0.5), fast())[1]
    manager(s).sent(acct, True, 12, 99)
    assert 1.0 <= s.accept_left < 1.4, s.accept_left


# --- what the pass of e915d6d left: the close's own time, a word inside the close, his H26 and H14 -------

def live_with_pc(monkeypatch, tmp_path, m, pc, ago=20.0):
    """A session of manager M, in its sessions, answered `ago` s ago, with PC for the real close() to close."""
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - ago)
    s.manager, s.pc = m, pc
    m.sessions[s.msg_id] = s
    return s, logged


def test_the_seconds_after_the_close_are_counted(monkeypatch, tmp_path):
    """His H26: in every other row the word comes straight after the close, so 0.0 passed for any number."""
    m = manager()
    s, logged, _ = closed_unconnected(monkeypatch, tmp_path, m)
    m.late[s.msg_id] = (s, time.time() - 10.0)
    m.sent(Acct(), True, 12, 99)
    (line,) = ours(logged)
    assert re.search(r" left 38\.\ds after it was asked, 10\.[0-2]s after the call closed$", line), line


def test_the_close_is_timed_where_it_began_once(monkeypatch, tmp_path):
    """close() stamps the time where it sets `closed`; forget() runs after the pc has closed and keeps that
    time, not its own; a second close() does not move it."""
    m = manager()

    class SlowPC(FakePC):
        async def close(self):
            s.closed_at -= 5.0              # as if the pc took 5 s to close

    s, logged = live_with_pc(monkeypatch, tmp_path, m, SlowPC())
    assert s.closed_at is None
    began = time.time()
    asyncio.run(s.close("CallEnded event"))
    first = s.closed_at
    assert began - 5.0 <= first <= time.time() - 5.0
    assert m.late[s.msg_id] == (s, first)
    asyncio.run(s.close("again"))
    assert s.closed_at == first and s.closed == "CallEnded event"
    m.sent(Acct(), True, 12, 99)
    (line,) = ours(logged)
    assert re.search(r", 5\.[0-2]s after the call closed$", line), line


def test_a_word_inside_the_close_says_the_call_had_closed(monkeypatch, tmp_path):
    """His A3: core's word comes while close() awaits the pc: after `closing msg 7` is logged, before forget()."""
    m = manager()
    seen = []

    class WordPC(FakePC):
        async def close(self):
            seen.append((s.msg_id in m.sessions, bool(m.late)))
            m.sent(Acct(), True, 12, 99)

    s, logged = live_with_pc(monkeypatch, tmp_path, m, WordPC())
    asyncio.run(s.close("CallEnded event"))
    assert seen == [(True, False)]          # still in sessions, not yet kept: forget() had not run
    (line,) = ours(logged)
    assert re.search(r" left 20\.\ds after it was asked, 0\.\ds after the call closed$", line), line
    (closing,) = [i for i, x in enumerate(logged) if x.startswith("closing msg 7")]
    assert logged.index(line) > closing
    assert not m.late and s.msg_id not in m.sessions    # it had its word before forget(): not kept


def test_a_word_heard_before_the_close_began_has_no_clause(monkeypatch, tmp_path):
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=100.0)
    s.accept_sent(True, 100.5, closed_at=100.7)
    assert logged == ["ACCEPT LEFT msg 7: core says the accept's mail left 0.5s after it was asked"]


def test_a_close_inside_the_read_keeps_nothing_after_the_word(monkeypatch, tmp_path):
    """His B3: the word was heard, and the whole close ran inside sent()'s read. The call was live when the
    word was heard, so no clause; and it has its word, so it is not kept five minutes with it."""
    m = manager()
    s, logged = live_with_pc(monkeypatch, tmp_path, m, FakePC(), ago=2.0)
    acct = Acct()
    read = acct.msg.get_snapshot
    kept = []

    def closing_read():
        asyncio.run(s.close("CallEnded event"))
        kept.append(s.msg_id in m.late and s.msg_id not in m.sessions)
        return read()
    acct.msg.get_snapshot = closing_read
    m.sent(acct, True, 12, 99)
    assert kept == [True]                   # closed with no word yet: kept, as any such call
    (line,) = ours(logged)
    assert re.search(r" left 2\.\ds after it was asked$", line), line
    assert not m.late


def test_a_call_in_both_lists_is_one_candidate(monkeypatch, tmp_path):
    """forget() can run between sent()'s two reads: the call is then seen live and kept. A word with no
    quote is still its own: one call, not two."""
    m = manager()
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 3.0)
    s.closed_at = time.time() - 1.0
    m.sessions[s.msg_id] = s
    m.late = {s.msg_id: (s, s.closed_at)}
    m.sent(Acct(quote_id=None), True, 12, 99)
    (line,) = ours(logged)
    assert re.search(r" left 3\.\ds after it was asked, 1\.\ds after the call closed$", line), line
    assert not m.late


def test_one_look_lets_every_stale_call_go(monkeypatch, tmp_path):
    """His H14: no row kept two."""
    m = manager()
    assert m.late is None
    assert m._late(0.0) == {} and m._late(0.0) is m.late    # made at first use, and the one dict after
    now = time.time()
    a, _logged, _ = make_session(monkeypatch, tmp_path, msg_id=7, asked=now - 400.0)
    b, _logged, _ = make_session(monkeypatch, tmp_path, msg_id=8, asked=now - 400.0)
    c, _logged, _ = make_session(monkeypatch, tmp_path, msg_id=9, asked=now - 300.0)
    m.late.update({7: (a, now - 301.0), 8: (b, now - 301.0), 9: (c, now - 299.0)})
    assert list(m._late(now)) == [9]


# --- what the pass of f795f75 left: forget() keeps a call before it leaves the sessions -------

class WordAtThePop(dict):
    """A manager's sessions, with core's word heard at the moment a call has left them."""

    def __init__(self, m, acct, *a):
        super().__init__(*a)
        self.m, self.acct, self.heard = m, acct, 0

    def pop(self, key, *default):
        out = super().pop(key, *default)
        self.heard += 1
        self.m.sent(self.acct, True, 12, 99)
        return out


def waiting_closed(monkeypatch, tmp_path, m):
    """A call of manager M, asked to accept 3 s ago, its close begun 1 s ago, no word yet, forget() to come."""
    s, logged, _ = make_session(monkeypatch, tmp_path, asked=time.time() - 3.0)
    s.closed_at = time.time() - 1.0
    m.sessions[s.msg_id] = s
    return s, logged


def test_a_word_heard_as_the_call_leaves_the_sessions_finds_it(monkeypatch, tmp_path):
    """His D6: forget() took the call out of the sessions and kept it after, and a word heard between the
    two found it in neither: no line, and the call kept for a word that had come and gone."""
    m = manager()
    acct = Acct()
    m.sessions = WordAtThePop(m, acct)
    s, logged = waiting_closed(monkeypatch, tmp_path, m)
    m.forget(s)
    assert m.sessions.heard == 1 and acct.reads == 1
    (line,) = ours(logged)
    assert re.search(r" left 3\.\ds after it was asked, 1\.\ds after the call closed$", line), line
    assert s.msg_id not in m.sessions and not m.late


def test_a_word_between_forgets_look_and_its_keep_leaves_nothing_kept(monkeypatch, tmp_path):
    """forget() has seen that the call waits for its word; the word comes, whole, before forget() keeps
    the call. It has its word: it is not kept five minutes with it."""
    m = manager()
    s, logged = waiting_closed(monkeypatch, tmp_path, m)
    acct = Acct()
    real, looks = m._late, []

    def late_with_a_word(now):
        looks.append(now)
        if len(looks) == 1:                 # forget()'s own look: the word lands here, before the keep
            m._late = real
            m.sent(acct, True, 12, 99)
        return real(now)
    m._late = late_with_a_word
    m.forget(s)
    assert len(looks) == 1 and acct.reads == 1
    (line,) = ours(logged)
    assert re.search(r" left 3\.\ds after it was asked, 1\.\ds after the call closed$", line), line
    assert s.msg_id not in m.sessions and not m.late


def test_a_failed_word_between_the_look_and_the_keep_leaves_nothing_kept_too(monkeypatch, tmp_path):
    m = manager()
    s, logged = waiting_closed(monkeypatch, tmp_path, m)
    real = m._late

    def late_with_a_word(now):
        m._late = real
        m.sent(Acct(), False, 12, 99)
        return real(now)
    m._late = late_with_a_word
    m.forget(s)
    (line,) = ours(logged)
    assert line.startswith("ACCEPT FAILED msg 7: ") and s.accept_failed and not m.late


def test_forget_still_keeps_a_call_with_no_word_and_takes_it_out(monkeypatch, tmp_path):
    """The order changed, nothing else: no word, so it is kept, at its close's own time, and out of the sessions."""
    m = manager()
    s, logged = waiting_closed(monkeypatch, tmp_path, m)
    m.forget(s)
    assert s.msg_id not in m.sessions and m.late == {s.msg_id: (s, s.closed_at)} and ours(logged) == []
    m.forget(s)                             # a second forget moves nothing
    assert m.late == {s.msg_id: (s, s.closed_at)}


def test_the_let_go_takes_its_own_call_and_leaves_another_kept(monkeypatch, tmp_path):
    """His G11: another closed call, of another chat, waits for its own word. This call's word comes between
    forget()'s look and its keep, and the let-go takes this call only: the other is still kept."""
    m = manager()
    other, _logged, _ = make_session(monkeypatch, tmp_path, chat_id=13, msg_id=8, asked=time.time() - 9.0)
    kept_at = time.time() - 5.0
    m.late = {8: (other, kept_at)}
    s, logged = waiting_closed(monkeypatch, tmp_path, m)
    real = m._late

    def late_with_a_word(now):
        m._late = real
        m.sent(Acct(), True, 12, 99)
        return real(now)
    m._late = late_with_a_word
    m.forget(s)
    (line,) = ours(logged)
    assert line.startswith("ACCEPT LEFT msg 7: ") and s.msg_id not in m.sessions
    assert m.late == {8: (other, kept_at)} and other.accept_left is None
