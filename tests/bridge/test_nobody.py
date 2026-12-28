"""A call or a message to an agent that isn't running is told so (bridge/nobody.py).

`message` and `session` are small scripts on a PATH of their own, giving the
answers the real ones gave on an empty Mac and on a busy one. The call is a
real CallSession with a real track; the network, the core and TTS are fakes.
"""
import asyncio
import contextvars
import json
import threading
import time
import types

import numpy as np
import pytest

from sessionphone import reach
from sessionphone.bridge import bot, calls, dc_env, democall, nobody, seatmail

REAL_UNOWNED = reach.unowned        # conftest's no_reach answers for it everywhere else

NOBODY = "claude   seat box\n-- 0 hear it; no live listener on it"
SOMEBODY = "claude   seat box\n└── 6005dd4c   session in this seat\n-- 1 hears it; no live listener on it"
LISTENER = "claude   seat box\n└── pid 7   LISTENER\n-- 0 hear it; 1 live listener on it"
NEVER_RAN = ("session list: no session is recorded as seat 'claude'", 1)


def past(*ages):
    """`session list --past`: a row a session, its last write AGE seconds ago (None: it never wrote)."""
    now = time.time()
    return json.dumps([{"id": f"{i}", "last_write": None if a is None else now - a} for i, a in enumerate(ages)]), 0


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """mac(message's answer, session's answer): the two tools; None leaves one out."""
    bindir = tmp_path / "bin"
    bindir.mkdir()

    def tool(name, body):
        (bindir / name).write_text("#!/bin/sh\n" + body)
        (bindir / name).chmod(0o755)

    def make(hears=NOBODY, sessions=NEVER_RAN, box=True, hears_rc=0, tagged=NOBODY):
        seatmail.forget_boxes()
        if hears is not None:
            (tmp_path / "hears").write_text(hears)
            (tmp_path / "tagged").write_text(tagged)
            tool("message", f'if [ "$1" = path ]; then {"echo /box" if box else "exit 2"}; exit 0; fi\n'
                            f'[ "$*" = "subscription list claude+phone" ] && exec /bin/cat {tmp_path}/tagged\n'
                            f'[ "$*" = "subscription list claude" ] || exit 9\n/bin/cat {tmp_path}/hears; exit {hears_rc}\n')
        if sessions is not None:
            out, rc = sessions
            (tmp_path / "past").write_text(out)
            tool("session", f'[ "$*" = "list --past claude --json" ] || exit 9\n'
                            f'/bin/cat {tmp_path}/past {">&2" if rc else ""}; exit {rc}\n')
        return {"PATH": str(bindir), "HOME": str(tmp_path)}
    monkeypatch.setattr(reach, "unowned", REAL_UNOWNED)
    monkeypatch.setattr(seatmail, "MESSAGE", None)
    monkeypatch.setattr(dc_env, "MAILTO", "claude", raising=False)
    yield make
    seatmail.forget_boxes()


# ---- the question

@pytest.mark.parametrize("answers", [
    {},                                             # the seat never ran on this Mac
    {"sessions": past(3600)},                       # it ran an hour ago
    {"sessions": past(3600, None)},                 # it was started, and waits at the sign-in: it wrote nothing
    {"sessions": past()},
])
def test_plainly_nobody(mac, answers):
    assert nobody.gone(lambda _m: None, mac(**answers)) is True


@pytest.mark.parametrize("answers", [
    {"hears": SOMEBODY},
    {"hears": LISTENER},
    {"hears": "a text of another day"},
    {"hears": NOBODY, "hears_rc": 1},
    {"box": False},                                 # never made, or on another host
    {"hears": None},                                # no `message`
    {"sessions": past(3600, 20)},                   # changing over: the last session wrote 20 s ago
    {"sessions": past(20, 3600)},                   # whatever the order of the rows
    {"sessions": None},                             # no `session`: it cannot be told
    {"sessions": ("Traceback", 1)},
    {"sessions": ("not json", 0)},
    {"sessions": ("[1]", 0)},
])
def test_in_doubt_the_call_goes_on(mac, answers):
    assert nobody.gone(lambda _m: None, mac(**answers)) is False


def test_the_bots_own_path_is_short(mac):
    """As `bot install` writes the plist: DC_MESSAGE is a whole path, and PATH has neither tool."""
    for sessions, want in ((NEVER_RAN, True), (past(20), False)):
        env = mac(sessions=sessions)
        short = {**env, "DC_MESSAGE": env["PATH"] + "/message", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
        assert nobody.gone(lambda _m: None, short) is want


@pytest.mark.parametrize("answers, want", [
    ({}, True),
    ({"hears": SOMEBODY}, False),               # the seat's session is counted under the bare name alone
    ({"tagged": SOMEBODY}, False),              # somebody took the tag for their own
    ({"sessions": past(20)}, False),            # and the seat's past is kept under the bare name
])
def test_a_box_with_a_tag_is_its_seats(mac, monkeypatch, answers, want):
    env = mac(**answers)
    monkeypatch.setattr(dc_env, "MAILTO", "claude+phone", raising=False)
    assert nobody.gone(lambda _m: None, env) is want


def test_a_box_on_another_host_is_not_judged(mac, monkeypatch):
    env = mac()
    monkeypatch.setattr(dc_env, "MAILTO", "claude@elsewhere.example", raising=False)
    assert nobody.gone(lambda _m: None, env) is False


def test_a_question_that_breaks_never_breaks_the_call(mac, monkeypatch):
    env, said = mac(), []
    monkeypatch.setattr(nobody.reach, "unowned", lambda *a, **k: 1 / 0)
    assert nobody.gone(said.append, env) is False
    assert "ZeroDivisionError" in said[0]


def test_two_minutes(mac):
    for ago, want in ((nobody.CHANGE_S - 10, False), (nobody.CHANGE_S + 1, True)):
        assert nobody.gone(lambda _m: None, mac(sessions=past(ago))) is want


def test_only_the_owner_hears_of_the_mac(monkeypatch):
    monkeypatch.setattr(nobody.account, "read_owner", lambda _p=None: "mary@relay.example")
    monkeypatch.setattr(dc_env, "GREETING_NAME", "Operator", raising=False)
    assert nobody.line("Mary@Relay.example") == nobody.OWNER_LINE
    for other in ("bob@relay.example", ""):
        assert nobody.line(other) == "Operator isn't here right now."
        assert nobody.line(other, written=True) == (
            "Operator isn't here right now. Please write again later.")
    assert nobody.line("mary@relay.example", written=True) == nobody.OWNER_TEXT != nobody.OWNER_LINE
    assert nobody.OWNER_TEXT.endswith(", then write again.")
    monkeypatch.setattr(nobody.account, "read_owner", lambda _p=None: None)
    assert nobody.line("") == "Operator isn't here right now."


# ---- the call

class Rig:
    """One incoming CallSession whose set-up, core and TTS are fakes; HAPPENED is the order of things."""

    def __init__(self, monkeypatch, gone, *, ring=False, tts=None):
        self.happened, self.mails, self.logs, self.listened = [], [], [], []
        did = self.happened.append
        monkeypatch.setattr(calls, "log", self.logs.append)
        monkeypatch.setattr(calls, "_line_log", self.logs.append)
        monkeypatch.setattr(calls, "RING", ring)
        monkeypatch.setattr(calls, "NOBODY_LINE", True)
        monkeypatch.setattr(calls, "FIRST_CALL_WAIT", False)
        monkeypatch.setattr(calls, "set_call_id", lambda _id: None)
        monkeypatch.setattr(calls, "tts_pcm48", tts or (lambda text, voice=None: np.full(480, 7, dtype=np.int16)))
        monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(
            mail_in=lambda *a, **k: self.mails.append((k.get("subject"), a[3]))))
        monkeypatch.setattr(calls.nobody, "gone", gone)
        monkeypatch.setattr(calls.nobody, "line", lambda caller: f"No agent, {caller}.")
        monkeypatch.setattr(calls, "RTCSessionDescription", lambda sdp, type: sdp)

        core = types.SimpleNamespace(accept_incoming_call=lambda sdp: did("accepted"), end_call=lambda: did("hung up"))
        self.s = s = calls.CallSession(types.SimpleNamespace(loop=None, sessions={}, forget=lambda s: did("forgotten")),
                                       types.SimpleNamespace(get_message_by_id=lambda i: core), 12, 7, "offer")
        s.greeting = s.greet_voice = None
        s.heard = types.SimpleNamespace(chat_name=None, event=lambda what, **k: did(what),
                                        saying=lambda *a, **k: None, said=lambda *a, **k: None)
        s._live_write = lambda: did("live file")
        s._rec_start = lambda: did("recorder") or types.SimpleNamespace(keep=False)
        s._rec_notice_post = lambda: None
        s.guest_list = list
        s.transcript_out = lambda: did("transcript")

        async def names():
            s.caller, s.caller_addr = "Mary", "mary@relay.example"

        async def rang(loop):
            did("rang")
            return True

        async def listen(track):
            self.listened.append(track)

        async def build():
            s.pc = self.pc = Pc(s, did)
            return s.pc
        s._names, s._ring, s._listen, s._build_pc = names, rang, listen, build

    def call(self):
        async def go():
            self.s.manager.loop = asyncio.get_running_loop()
            await self.s.run()
            if self.s.pc is not None:
                play = asyncio.ensure_future(self.play())
                await self.s._on_connected()
                play.cancel()
            await asyncio.sleep(0.05)
        asyncio.run(go())
        return self

    async def play(self):
        """The phone takes the track's frames, faster than time."""
        while True:
            if (self.s.voice._next_samples() == 7).any():
                self.happened.append("heard")
            await asyncio.sleep(0.001)


class Pc:
    iceConnectionState = connectionState = "connected"
    localDescription = types.SimpleNamespace(sdp="answer")

    def __init__(self, s, did):
        self.s, self.did = s, did

    async def setRemoteDescription(self, _sdp):
        self.did(f"track, nobody={self.s.nobody}")

    async def createAnswer(self):
        return "answer"

    async def setLocalDescription(self, _sdp):
        pass

    async def close(self):
        self.did("closed")


def test_nobody_there_one_sentence_and_the_bot_hangs_up(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path)
    r = Rig(monkeypatch, lambda log: True).call()
    assert [x for i, x in enumerate(r.happened) if x != "heard" or r.happened[i - 1] != "heard"] == [
        "track, nobody=True", "accepted", "heard", "hung up", "closed", "forgotten"]
    assert [text for _t, _who, text in r.s.lines] == ["No agent, mary@relay.example."]
    assert [subject for subject, _ in r.mails] == ["MISSED Mary: no agent running"]     # and no CALL CONNECTED
    assert 'They heard: "No agent, mary@relay.example."' in r.mails[0][1]
    assert r.s.bot_ends and r.s.closed == "no agent running"


def test_a_phone_does_not_ring_for_no_one(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path)
    assert "rang" not in Rig(monkeypatch, lambda log: True, ring=True).call().happened
    assert "rang" in Rig(monkeypatch, lambda log: False, ring=True).call().happened


def test_somebody_there_the_call_is_as_it_was(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path)
    r = Rig(monkeypatch, lambda log: False).call()
    assert r.happened[:4] == ["track, nobody=False", "accepted", "live file", "recorder"]
    assert "hung up" not in r.happened
    assert r.mails[0][0].startswith("CALL ") and r.mails[0][1].startswith("CALL CONNECTED with Mary")
    assert calls.GREETING.startswith(r.s.lines[0][2])


def test_an_answer_that_takes_too_long_is_none(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path)
    monkeypatch.setattr(calls, "NOBODY_ASK_S", 0.05)
    r = Rig(monkeypatch, lambda log: time.sleep(0.4) or True).call()
    assert "live file" in r.happened and "hung up" not in r.happened
    assert any("no answer in 0.05s" in line for line in r.logs)


def test_switched_off_nothing_is_asked(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path)
    asked = []
    r = Rig(monkeypatch, lambda log: asked.append(1) or True)
    monkeypatch.setattr(calls, "NOBODY_LINE", False)
    r.call()
    assert not asked and "live file" in r.happened


def test_a_sentence_that_cannot_be_said_goes_into_the_chat_and_the_call_ends(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path)
    monkeypatch.setattr(dc_env, "path", lambda name, *a: tmp_path / name)

    def dead(text, voice=None):
        raise RuntimeError("the speech server is down")
    r = Rig(monkeypatch, lambda log: True, tts=dead).call()
    jobs = [json.loads(p.read_text())["text"] for p in (tmp_path / "OUTBOX").glob("*.json")]
    assert jobs == ["(unspoken, TTS failed) No agent, mary@relay.example."]
    assert "hung up" in r.happened


def test_a_caller_who_hangs_up_first_is_not_hung_up_on(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path)
    r = Rig(monkeypatch, lambda log: True)
    r.s.speak = lambda *a, **k: r.s.close("CallEnded")
    r.call()
    assert "hung up" not in r.happened and r.s.closed == "CallEnded"


def test_his_words_to_no_one_are_not_listened_to(monkeypatch):
    """The real _build_pc: with nobody there the audio track is drained."""
    handlers = {}

    class RealPc:
        def on(self, what):
            return lambda f: handlers.setdefault(what, f)

        def createDataChannel(self, *a, **k):
            return RealPc()

        def addTrack(self, _t):
            pass
    for there in (False, True):
        handlers.clear()
        monkeypatch.setattr(calls, "RTCPeerConnection", lambda _c: RealPc())
        monkeypatch.setattr(calls, "watch_ice", lambda pc: None)
        monkeypatch.setattr(calls, "log", lambda _m: None)
        s = object.__new__(calls.CallSession)
        s.tasks, s.voice, s.nobody, took = [], None, not there, []
        s._ice_servers = list

        async def listen(track):
            took.append("listened")

        async def drain(track):
            took.append("drained")
        s._listen, s._drain = listen, drain

        async def go():
            await s._build_pc()
            handlers["track"](types.SimpleNamespace(kind="audio"))
            await asyncio.sleep(0)
        asyncio.run(go())
        assert took == ["listened" if there else "drained"]


# ---- the message

@pytest.fixture
def chat(mac, tmp_path, monkeypatch):
    """chat(**answers): a message comes in; -> what is in the chat so far."""
    monkeypatch.setattr(nobody.account, "read_owner", lambda _p=None: "mary@relay.example")
    chat.said, chat.ok, chat.logs = [], True, []

    def message(chat_id=12, **answers):
        nobody.answer(chat_id, "mary@relay.example", tmp_path, lambda t: chat.ok and (chat.said.append((chat_id, t)) or True),
                      chat.logs.append, mac(**answers))
        return [c for c, _t in chat.said]
    message.state = chat
    return message


def test_a_message_is_answered_once(chat):
    assert chat() == [12]
    assert chat.state.said == [(12, nobody.OWNER_TEXT)]
    assert chat() == chat(sessions=past(3600)) == [12]      # nobody was there since; and nothing of it is in memory
    assert chat(chat_id=13) == [12, 13]                     # another chat has its own


def test_it_is_said_again_after_a_session_wrote(chat, tmp_path):
    chat()
    chat(hears=SOMEBODY)
    told = json.loads((tmp_path / nobody.TOLD).read_text())["12"]
    (tmp_path / nobody.TOLD).write_text(json.dumps({"12": told - 9000}))     # told two and a half hours ago
    assert chat(sessions=past(10000)) == [12]               # the seat's last session was before that
    assert chat(sessions=past(3600)) == [12, 12]            # an agent was here an hour ago, and has gone again


@pytest.mark.parametrize("answers", [{"hears": SOMEBODY}, {"sessions": past(20)}, {"sessions": None}])
def test_with_somebody_there_or_in_doubt_nothing_is_said(chat, tmp_path, answers):
    assert chat(**answers) == [] and not (tmp_path / nobody.TOLD).exists()


def test_a_sentence_that_was_not_posted_is_tried_again(chat):
    chat.state.ok = False
    assert chat() == []
    chat.state.ok = True
    assert chat() == [12]


def test_a_broken_record_is_no_record(chat, tmp_path):
    for junk in ("not json", "[1]", '{"12": null}'):
        (tmp_path / nobody.TOLD).write_text(junk)
        assert len(chat()) == len(chat.state.said)
    assert len(chat.state.said) == 3


def test_two_messages_at_once_are_one_sentence(mac, tmp_path):
    env, said = mac(), []
    both = [threading.Thread(target=nobody.answer, args=(12, "", tmp_path, lambda t: time.sleep(0.1) or said.append(t) or True,
                                                         lambda _m: None, env)) for _ in range(2)]
    for t in both:
        t.start()
    for t in both:
        t.join()
    assert len(said) == 1


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """The bot's own ways in, with the core and the mail as fakes: desk.asked is who was told."""
    ns = types.SimpleNamespace(asked=[], order=[], sent=[])

    def answer(chat_id, who, outbox, post, log):
        ns.asked.append((chat_id, who, outbox))
        post("the sentence")
    monkeypatch.setattr(bot.nobody, "answer", answer)
    monkeypatch.setattr(bot.threading, "Thread", lambda target, args, daemon: types.SimpleNamespace(start=lambda: target(*args)))
    monkeypatch.setattr(bot, "OUTBOX", tmp_path)
    monkeypatch.setattr(bot, "mail_in", lambda *a, **k: ns.order.append("mailed"))
    monkeypatch.setattr(bot, "request_in", lambda *a, **k: ns.order.append("request"))
    monkeypatch.setattr(bot, "message_text", lambda *a, **k: "hello")
    monkeypatch.setattr(bot, "chat_channel", lambda *a: bot.Channel("owner"))
    monkeypatch.setattr(bot, "approval_in", lambda *a: None)
    monkeypatch.setattr(bot, "remember", lambda mid: None)
    monkeypatch.setattr(bot, "SEEN", tmp_path / "seen")
    monkeypatch.setattr(bot, "inbound_ok", lambda *a: True)
    monkeypatch.setattr(bot, "is_pending", lambda s: False)
    monkeypatch.setattr(bot.channels, "check", lambda *a, **k: types.SimpleNamespace(reason=""))

    def come(way="live", kind="Single", is_bot=False, request=False):
        who = types.SimpleNamespace(display_name="Mary", address="mary@relay.example")
        snap = types.SimpleNamespace(chat_id=12, text="hello", is_bot=is_bot, sender=types.SimpleNamespace(get_snapshot=lambda: who))
        info = types.SimpleNamespace(name="Mary", chat_type=kind, is_contact_request=request)
        there = types.SimpleNamespace(get_basic_snapshot=lambda: info, accept=lambda: None,
                                      send_text=lambda t: ns.order.append("said") or ns.sent.append(t))
        msg = types.SimpleNamespace(id=5, get_snapshot=lambda: snap)
        core = types.SimpleNamespace(get_chat_by_id=lambda i: there, get_message_by_id=lambda i: msg, mark_seen_messages=lambda m: None)
        monkeypatch.setattr(bot, "unseen_incoming", lambda a: [msg])
        if way == "live":
            bot.bridge_one(core, 5, 12, snap, "request" if request else "message", True)
        else:
            bot.sweep(core)
        return ns.asked
    ns.come = come
    return ns


@pytest.mark.parametrize("way", ["live", "sweep"])
def test_the_bot_asks_for_each_message_after_it_is_mailed(desk, tmp_path, way):
    assert desk.come(way) == [(12, "mary@relay.example", tmp_path)]
    assert desk.order == ["mailed", "said"] and desk.sent == ["the sentence"]


@pytest.mark.parametrize("way", ["live", "sweep"])
def test_never_in_a_group_nor_to_a_bot(desk, way):
    assert desk.come(way, kind="Group") == [] and desk.come(way, is_bot=True) == []
    assert desk.order == ["mailed", "mailed"]


def test_never_to_a_request_nor_past_the_channels_list(desk, monkeypatch):
    assert desk.come("live", request=True) == []
    monkeypatch.setattr(bot.channels, "check", lambda *a, **k: Refused())
    desk.come("live")
    assert desk.asked and desk.sent == []


class Refused:
    reason = "not listed"

    def __bool__(self):
        return False


def test_switched_off_no_message_is_asked_about(desk, monkeypatch):
    monkeypatch.setattr(dc_env, "NOBODY_LINE", False)
    assert desk.come("live") == []


def test_the_demo_never_asks():
    assert democall.FORCED["NOBODY_LINE"] is False


def test_the_setting():
    assert dc_env.NOBODY_LINE is True                   # conftest dropped every DC_*: the default


# ---- the agent is there, and waits at a question in its window

def rows(*pairs):
    """`session list --json`, as the real one says it at Claude's permission question."""
    return json.dumps([{"seat": seat, "status": status, "state": "idle"} for seat, status in pairs])


@pytest.fixture
def window(tmp_path, monkeypatch, mac):
    """window(what `session list` prints, its exit) -> an environment for waits()."""
    def make(out, rc=0):
        env = mac(hears=SOMEBODY, sessions=None)
        (tmp_path / "rows").write_text(out)
        tool = tmp_path / "bin" / "session"
        tool.write_text(f'#!/bin/sh\n[ "$*" = "list --json --no-context" ] && [ "$SESSION_LIST_FRESH" = 1 ] || exit 9\n'
                        f'/bin/cat {tmp_path}/rows; exit {rc}\n')
        tool.chmod(0o755)
        return env
    return make


@pytest.mark.parametrize("out, rc, want", [
    (rows(("claude", "waiting")), 0, True),
    (rows(("claude", "waiting"), ("ada", "busy")), 0, True),        # another seat's work is not his
    (rows(("claude", "waiting"), ("claude", "busy")), 0, False),    # one of its sessions can still answer
    (rows(("claude", "busy")), 0, False),
    (rows(("ada", "waiting")), 0, False),
    ("[]", 0, False),
    (rows(("claude", "waiting")), 1, False),
    ("not json", 0, False),
    ('[1]', 0, False),
])
def test_an_agent_at_a_question(window, out, rc, want):
    assert nobody.waits(lambda _m: None, window(out, rc)) is want


def test_its_box_may_have_a_tag_and_be_elsewhere(window, monkeypatch):
    env = window(rows(("claude", "waiting")))
    monkeypatch.setattr(dc_env, "MAILTO", "claude+phone", raising=False)
    assert nobody.waits(lambda _m: None, env) is True
    monkeypatch.setattr(dc_env, "MAILTO", "claude@elsewhere.example", raising=False)
    assert nobody.waits(lambda _m: None, env) is False


def test_no_session_tool_is_no_question(mac):
    assert nobody.waits(lambda _m: None, mac(sessions=None)) is False


def test_only_the_owner_is_sent_to_the_window(monkeypatch):
    monkeypatch.setattr(nobody.account, "read_owner", lambda _p=None: "mary@relay.example")
    assert nobody.waits_line("Mary@Relay.example") == nobody.OWNER_WAITS
    assert nobody.waits_line("bob@relay.example") == nobody.waits_line("") == nobody.OTHERS_WAITS
    assert "window" not in nobody.OTHERS_WAITS
    monkeypatch.setattr(nobody.account, "read_owner", lambda _p=None: None)
    assert nobody.waits_line("") == nobody.OTHERS_WAITS


class Window:
    """A live call whose agent's window answers LOOKS in turn (the last one for good); SAID has what is spoken."""

    def __init__(self, monkeypatch, looks, *, on=True, often_for=30, later=0.01, again=0):
        self.said, self.asked, self.looks = [], 0, list(looks)
        monkeypatch.setattr(calls, "log", lambda _m: None)
        monkeypatch.setattr(calls, "NOBODY_LINE", on)
        monkeypatch.setattr(calls, "WAITS_EVERY_S", 0.01)
        monkeypatch.setattr(calls, "WAITS_FOR_S", often_for)
        monkeypatch.setattr(calls, "WAITS_LATER_S", later)
        monkeypatch.setattr(calls, "WAITS_AGAIN_S", again)
        monkeypatch.setattr(calls.nobody, "waits", self.look)
        monkeypatch.setattr(calls.nobody, "waits_line", lambda who: f"I wait, {who}.")
        self.s = s = calls.CallSession(types.SimpleNamespace(loop=None, sessions={}), None, 12, 7, "offer")
        s.pc, s.caller_addr = object(), "mary"

        async def speak(text, voice=None, who=None, **_k):
            self.said.append((text, who))
        s.speak = speak

    def look(self, _log):
        self.asked += 1
        return self.looks.pop(0) if len(self.looks) > 1 else self.looks[0]

    async def looked(self, times):
        """TIMES more looks, and what comes of them."""
        end = self.asked + times
        for _ in range(500):
            if self.asked >= end:
                break
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.005)

    def run(self, then=None, *, looks=8):
        async def go():
            self.s._sent(1, "mid", [], True)
            await (then(self.s) if then else self.looked(looks))
            self.s._waits_cancel()
        asyncio.run(go())
        return self


LINE = ("I wait, mary.", "bridge")


def test_his_words_reach_an_agent_at_a_question(monkeypatch):
    w = Window(monkeypatch, [True]).run()
    assert w.said == [LINE] and w.asked >= 8                # said once, however long it waits
    assert w.s.awaiting                                     # and it is no reply to his words


def test_a_question_answered_at_once_is_not_told(monkeypatch):
    assert Window(monkeypatch, [False, True, False, True, False]).run().said == []


def test_a_second_question_is_told_too(monkeypatch):
    assert Window(monkeypatch, [True, True, True, False, True, True, False], again=30).run().said == [LINE] * 2


def test_new_words_are_answered_again(monkeypatch):
    w = Window(monkeypatch, [True])

    async def then(s):
        await w.looked(4)
        assert w.said == [LINE]
        s._sent(2, "mid2", [], True)
        await w.looked(4)
    assert w.run(then).said == [LINE] * 2


def test_its_own_echo_does_not_bring_it_again(monkeypatch):
    """A loudspeaker gives the sentence back as his words, while it is said and
    just after. Only what he says later counts."""
    w = Window(monkeypatch, [True], again=30)
    say = w.s.speak

    async def speak(*a, **k):
        w.s._sent(2, "echo", [], True)
        await say(*a, **k)
    w.s.speak = speak

    async def then(s):
        await w.looked(4)
        s._sent(3, "echo2", [], True)
        await w.looked(6)
        assert w.said == [LINE]
        s.waits_floor = 0.0
        s._sent(4, "his", [], True)
        await w.looked(4)
    assert w.run(then).said == [LINE] * 2


@pytest.mark.parametrize("begun", ["his words", "a reply", "a reply from the outbox"])
def test_the_look_logs_under_its_own_calls_number(monkeypatch, begun):
    """Whoever begins it: the agent may speak first, and the outbox's thread has no stamp."""
    lines, real = [], calls.log
    w = Window(monkeypatch, [False])
    monkeypatch.setattr(calls, "log", real)
    monkeypatch.setattr(calls, "_hooks", calls.Hooks(lines.append, None, None))
    monkeypatch.setattr(calls, "_call_id", 99)              # another call has the stamp

    def look(log):
        log("asked in a thread")
        return w.look(log)
    monkeypatch.setattr(calls.nobody, "waits", look)

    async def go():
        loop = asyncio.get_running_loop()
        w.s.awaiting = [(1, "mid", 0.0)]
        if begun == "his words":
            calls.call_scope(w.s.msg_id)
            w.s._sent(2, "mid2", [], True)
        elif begun == "a reply":
            contextvars.Context().run(w.s.replied, "dc-say")
        else:
            await loop.run_in_executor(None, contextvars.Context().run, calls.reply_seen, loop, w.s, "dc-say")
        await w.looked(2)
        w.s._waits_cancel()
    asyncio.run(go())
    want = ["asked in a thread"] + ["TURN 1 taken=replied"] * (begun == "a reply from the outbox")
    for what in want:
        mine = [ln for ln in lines if what in ln]
        assert mine and all(ln.endswith(f"[call {w.s.msg_id}]") for ln in mine), lines


def test_it_is_not_said_over_him(monkeypatch):
    w = Window(monkeypatch, [True])

    async def then(s):
        s.speaking = True
        await w.looked(5)
        assert w.said == []
        s.speaking = False
        await w.looked(3)
    assert w.run(then).said == [LINE]


def test_a_question_that_comes_late_is_told(monkeypatch):
    """"I'll look", minutes of work, and then the one command that needs a yes."""
    w = Window(monkeypatch, [False], often_for=0)

    async def then(s):
        s.replied("mouth")
        await w.looked(4)
        w.looks = [True]
        await w.looked(4)
    assert w.run(then).said == [LINE]


def test_it_looks_often_only_after_a_line_or_a_question(monkeypatch):
    slow = Window(monkeypatch, [False], often_for=0, later=30)

    async def nothing_yet(s):
        await asyncio.sleep(0.1)
        assert slow.asked == 0
    slow.run(nothing_yet)


def test_a_question_seen_by_a_slow_look_is_looked_at_again_soon(monkeypatch):
    w = Window(monkeypatch, [True], often_for=0)
    look = w.look

    def first(log):
        monkeypatch.setattr(calls, "WAITS_LATER_S", 30)
        return look(log)
    monkeypatch.setattr(calls.nobody, "waits", first)
    assert w.run(looks=3).said == [LINE]


def test_the_agents_words_too_are_followed_by_quick_looks(monkeypatch):
    w = Window(monkeypatch, [False], often_for=0, later=0.02)

    async def then(s):
        await w.looked(1)
        monkeypatch.setattr(calls, "WAITS_FOR_S", 30)
        s.replied("mouth")
        monkeypatch.setattr(calls, "WAITS_LATER_S", 30)
        asked = w.asked
        await w.looked(5)
        assert w.asked >= asked + 5
    w.run(then)


def test_the_holding_line_is_not_said_as_well(monkeypatch):
    w = Window(monkeypatch, [True])
    monkeypatch.setattr(calls, "NO_REPLY_S", 0.15)

    async def then(s):
        await w.looked(4)
        await asyncio.sleep(0.25)
    assert w.run(then).said == [LINE]


@pytest.mark.parametrize("why", ["off", "voicemail", "closed", "refused"])
def test_when_nobody_looks(monkeypatch, why):
    w = Window(monkeypatch, [True], on=why != "off")
    if why == "voicemail":
        w.s.voicemail = True
    if why == "closed":
        w.s.closed = "hang-up"
    if why == "refused":
        real, w.s._sent = w.s._sent, lambda n, mid, cc, _ok: real(n, mid, cc, False)

    async def then(s):
        await asyncio.sleep(0.05)
    w.run(then)
    assert w.asked == 0 and LINE not in w.said


def test_a_call_that_ends_looks_no_more(monkeypatch):
    w = Window(monkeypatch, [False])

    async def then(s):
        await w.looked(2)
        s.closed = "hang-up"
        await w.looked(1)
        asked = w.asked
        await asyncio.sleep(0.05)
        assert w.asked == asked and s.waits_task.done()
    w.run(then)
