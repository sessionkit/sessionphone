"""dc-invite's mail and what the caller hears: CallSession.invite. Fakes only.

One command brings a seat in by its name: the mail is To the guest (so a pager
that wakes its seat for its own mail wakes it), and says how to hear each line,
speak, and answer from another host.
"""
import asyncio
import time
import types

import pytest

from sessionphone.bridge import calls, dc_env

BOX, HOST, ROOT = "agent@example.org", "host.example", "call-12-1789@example.org"


@pytest.fixture
def rig(monkeypatch):
    r = types.SimpleNamespace(logs=[], mails=[], spoken=[], order=[], ok=True, slow=0, standing=[])

    def mail_in(*a, **k):
        time.sleep(r.slow)
        r.mails.append((a, k))
        r.order.append(("mail", list(r.session.invited)))
        return r.ok
    monkeypatch.setattr(calls, "_hooks", calls.Hooks(r.logs.append, lambda p: "", mail_in))
    monkeypatch.setattr(calls, "log", r.logs.append)
    monkeypatch.setattr(calls, "guests", lambda: list(r.standing))
    monkeypatch.setattr(calls.seatmail, "id_host", lambda: HOST)
    monkeypatch.setattr(dc_env, "MAILTO", BOX)
    s = r.session = object.__new__(calls.CallSession)
    s.chat_id, s.chat_name, s.caller, s.msg_id = 12, "Caller", "Caller", 4711
    s.started, s.root_id, s.invited, s.inviting = None, ROOT, [], set()

    async def speak(text, *a, **k):
        r.spoken.append(text)
        r.order.append(("said", text))
    s.speak = speak
    r.invite = lambda addr: asyncio.run(s.invite(addr))
    return r


def test_a_seat_is_invited_by_its_name(rig):
    rig.invite("alice")
    (_, kw), = rig.mails
    assert kw["to"] == f"alice@{HOST}" and not kw.get("cc")     # To, never Cc: its pager can wake it
    assert kw["in_reply_to"] == ROOT
    assert rig.session.guest_list() == [f"alice@{HOST}"]
    assert rig.order == [("mail", []), ("said", "alice is on the call now.")]


def test_a_full_address_is_kept(rig):
    rig.invite("bob@relay.example")
    assert rig.mails[0][1]["to"] == "bob@relay.example"
    assert rig.session.guest_list() == ["bob@relay.example"]


def test_the_mail_says_how_to_hear_and_speak(rig):
    rig.invite("alice")
    (args, kw), = rig.mails
    text = args[3]
    assert "pager rule add 'wake x-delta-chat-kind:call'" in text
    assert "pager rule remove 'wake x-delta-chat-kind:call'" in text
    assert f'on {HOST}:\n     mouth say --device call:4711 "Hello, Alice here."' in text
    assert f"message send {dc_env.ADDR} " in text and f"-r '<{ROOT}>'" in text
    assert kw["call"] == 4711           # so the footer leads with the mouth too
    assert kw["reply_to"] == dc_env.ADDR
    assert kw["keep"] is False          # a refused invite is not tried again tomorrow


def test_an_invite_that_was_not_mailed_adds_nobody_and_says_so(rig):
    rig.ok = False
    rig.invite("alice")
    assert rig.session.guest_list() == []
    assert rig.spoken == ["I could not reach alice."]
    assert any(x.startswith("INVITE NOT MAILED") for x in rig.logs)
    assert not any(x.startswith("INVITED") for x in rig.logs)
    rig.ok = True                       # and it can be tried again
    rig.invite("alice")
    assert rig.spoken[1:] == ["alice is on the call now."]


def test_a_hook_that_returns_none_reads_as_sent(rig):
    rig.ok = None
    rig.invite("alice")
    assert rig.spoken == ["alice is on the call now."]


def test_a_second_invite_does_nothing(rig):
    rig.invite("alice")
    rig.invite(f"alice@{HOST}")
    assert len(rig.mails) == len(rig.spoken) == 1


def test_two_invites_at_once_are_one(rig):
    rig.slow = 0.2          # the second comes while the first is still being mailed

    async def both():
        await asyncio.gather(rig.session.invite("alice"), rig.session.invite("alice"))
    asyncio.run(both())
    assert len(rig.mails) == len(rig.spoken) == 1
    assert rig.session.invited == [f"alice@{HOST}"]


def test_a_mail_that_raises_leaves_the_guest_free_to_be_invited(rig, monkeypatch):
    def broken(*a, **k):
        raise OSError("no message binary")
    with monkeypatch.context() as m:
        m.setattr(calls._hooks, "mail_in", broken)
        with pytest.raises(OSError):
            rig.invite("alice")
    rig.invite("alice")
    assert rig.spoken == ["alice is on the call now."]


def test_a_standing_guest_is_mailed_and_copied_once(rig):
    rig.standing = [f"alice@{HOST}"]
    rig.invite("alice")
    assert len(rig.mails) == 1
    assert rig.session.guest_list() == [f"alice@{HOST}"]
