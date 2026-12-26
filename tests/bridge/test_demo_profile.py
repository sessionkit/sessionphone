"""The demo profile: any stranger may chat and ring; nothing reaches a seat.

`DC_PROFILE=demo` is the one profile that lets a stranger in (bridge/demo.py,
bridge/democall.py). What is pinned here:

  the gate     a stranger's first message in a 1:1 chat is accepted and
               answered with demo.REPLY, and its text is never read; a group,
               a bot, a core notice and a call's own message are not answered;
               the limits hold.
  the call     a stranger's ring is answered with no callers.txt at all; the
               call opens with democall.GREETING, a turn is said back as
               "I heard: ...", and the call is ended at its limit.
  no seat      no path mails: the call's mail hook is refuse_mail, and
               seatmail.send_args refuses under the demo profile before it
               runs anything, while the default profile's send still runs.
  holds        a message or a ring that is not encrypted is not answered; a
  nothing      chat and its contact are deleted an hour after its last message
               or call, a chat no event named an hour after the first sweep
               that lists it, a group and a plain first message at once, and
               what a stopped run left at the start: the chats and contacts
               core's lists leave out too. A start refused while that is
               listed leaves the account's bot flag off, whatever list
               refused it. It ends itself a day after its start. A chat has two calls in ten minutes, and all
               chats sixty an hour.
  no mistake   the start is refused on a root with a callers.txt or a
               channels.txt, and under a DC_ setting the demo does not take;
               bot.main() hands a demo over before any of its own checks, and
               never hands over any other profile.

Fakes only: no account, no rpc-server, no relay, no speech server, no mail.
The fake account lists chats and contacts as the pinned core does (2.62.0,
measured offline): no blocked
chat in the chat list; the contacts in three lists, by key, without one, and
blocked; one that core only saw in passing only while the bot flag is on; and
a contact that a chat still names is hidden by a delete, not deleted.
"""
import asyncio
import os
import subprocess
import sys
import threading
import time
import types

import numpy as np
import pytest
from aioice import stun
from aioice import turn as aioice_turn
from aiortc import RTCConfiguration, RTCPeerConnection

from sessionphone.bridge import bot, calls, demo, democall, seatmail
from sessionphone.bridge.floor import Floor

SINGLE, GROUP = "Single", "Group"


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Snap:
    """A message's snapshot whose text may not be read: the demo never does."""

    def __init__(self, is_bot=False, is_info=False, view_type="Text", show_padlock=True):
        self.is_bot, self.is_info, self.view_type = is_bot, is_info, view_type
        if show_padlock is not None:        # None: a core whose snapshot has no such field
            self.show_padlock = show_padlock

    @property
    def text(self):
        raise AssertionError("the demo read a stranger's text")

    @property
    def file(self):
        raise AssertionError("the demo read a stranger's file")

    @property
    def sender(self):
        raise AssertionError("the demo read who the stranger is")


class FakeMsg:
    def __init__(self, mid, snap):
        self.id, self.snap, self.ended, self.state = mid, snap, 0, "Alerting"

    def get_call_info(self):
        """As core's call_info, its names as the client gives them."""
        return Obj(sdp_offer="v=0 its offer", has_video=False, state=Obj(kind=self.state))

    def get_snapshot(self):
        return self.snap

    def end_call(self):
        self.ended += 1


ADDRESS = "stranger@example.org"     # what an error's text may hold; never in the log


class FakeContact:
    def __init__(self, account, cid):
        self.account, self.id = account, cid

    def create_chat(self):
        """Core's create_chat: this contact's 1:1 chat, a blocked one too
        (it is unblocked), or a new one."""
        a = self.account
        for chat in a.chats.values():
            if chat.info.chat_type == SINGLE and chat.contacts == [self.id]:
                chat.blocked = False
                return chat
        return a.chat(max([899, *a.chats]) + 1, request=False, contacts=[self.id])

    def delete(self):
        """Core's delete_contact: a contact that a chat still names, as a
        member or as one who left, is only hidden. Its address stays."""
        a = self.account
        if ("delete", "contact") in a.fail:
            raise RuntimeError(f"no such contact {ADDRESS}")
        if any(self.id in chat.contacts + chat.past for chat in a.chats.values()):
            a.hidden.append(self.id)
            return
        a.gone_contacts.append(self.id)
        a.people.pop(self.id, None)


class FakeChat:
    def __init__(self, kind=SINGLE, request=True, account=None, chat_id=0, contacts=None,
                 archived=False, blocked=False, past=(), **flags):
        self.info = Obj(chat_type=kind, is_contact_request=request, **flags)
        self.accepted, self.sent, self.snaps = False, [], 0
        self.account, self.id, self.archived, self.blocked = account, chat_id, archived, blocked
        self.contacts = [100 + chat_id] if contacts is None else list(contacts)
        self.past = list(past)          # who left: core keeps the row, get_contacts does not name it
        self.draft, self.apps = None, []    # an app that was sent: its draft as it stood

    def get_basic_snapshot(self):
        if self.account is not None and ("read", self.id) in self.account.fail:
            raise RuntimeError(f"could not read the chat with {ADDRESS}")
        self.snaps += 1
        return self.info

    def get_contacts(self):
        return [FakeContact(self.account, c) for c in self.contacts]

    def delete(self):
        if ("delete", "chat") in self.account.fail:
            raise RuntimeError(f"could not delete the chat with {ADDRESS}")
        self.account.gone_chats.append(self.id)
        del self.account.chats[self.id]

    def accept(self):
        self.accepted, self.info.is_contact_request = True, False

    def send_text(self, text):
        self.sent.append(text)

    def set_draft(self, text=None, file=None, filename=None, quoted_msg=None, viewtype=None):
        self.account.no("draft")
        with open(file, "rb") as fh:
            self.draft = Obj(text=text, data=fh.read(), filename=filename, viewtype=viewtype, updates=[])

    def get_draft(self):
        draft = self.draft

        def update(update, description):
            self.account.no("update")
            draft.updates.append((update, description))
        return Obj(message=Obj(send_webxdc_status_update=update)) if draft else None

    def remove_draft(self):
        self.draft = None


class FakeRpc:
    """Core's raw contact list: by flags 0 the contacts with a key, by 4
    (ADDRESS_ONLY) those without; never a blocked one; and one that core only
    saw in passing only while the account's bot flag is on."""

    def __init__(self, account):
        self.account = account

    def get_contact_ids(self, account_id, flags, query):
        a = self.account
        if ("list", "contacts") in a.fail:
            raise RuntimeError(f"db is locked ({ADDRESS})")
        assert account_id == a.id and query is None and flags in (0, 4)
        bot_flag = str(a.config.get("bot")) == "1"
        return [c for c, p in a.people.items()
                if p.key == (flags == 0) and not p.blocked and (bot_flag or not p.passing)]

    def get_blob_dir(self, account_id):
        assert account_id == self.account.id
        return str(self.account.blobs)

    def misc_send_draft(self, account_id, chat_id):
        assert account_id == self.account.id
        self.account.no("send")
        chat = self.account.chats[chat_id]
        chat.apps.append(chat.draft)
        chat.sent.append(chat.draft.text)
        chat.draft = None


class FakeAccount:
    id = 1
    blobs = None                        # core's file folder: files(), or a test's own

    def __init__(self, config=None):
        self.chats, self.msgs, self.marked, self.events = {}, {}, [], []
        self.codes = 0
        self.config, self.fail = dict(config or {}), set()
        self.gone_chats, self.gone_contacts, self.hidden = [], [], []
        self.people = {}                # contact id -> how core's lists show it (person)
        self._rpc = FakeRpc(self)

    def chat(self, chat_id, **kw):
        chat = self.chats[chat_id] = FakeChat(account=self, chat_id=chat_id, **kw)
        for c in chat.contacts + chat.past:
            self.people.setdefault(c, Obj(key=True, passing=False, blocked=False))
        return chat

    def person(self, cid, key=True, passing=False, blocked=False):
        """A contact in core's table. KEY: it has one. PASSING: core only saw
        it go by (a join's first step, a group's past member). BLOCKED: only
        the blocked list names it."""
        self.people[cid] = Obj(key=key, passing=passing, blocked=blocked)

    def no(self, what):
        if ("sample", what) in self.fail:
            raise RuntimeError(f"could not do it for {ADDRESS}")

    def left(self):
        """What the account's database still holds: its chats, and its
        contacts above core's own."""
        return sorted(self.chats), sorted(c for c in self.people if c > demo.LAST_SPECIAL)

    def get_chatlist(self, no_specials=False, archived_only=False):
        if ("list", "chats") in self.fail:
            raise RuntimeError(f"db is locked ({ADDRESS})")
        assert no_specials, "the archive link is no chat: ask without it"
        return [Obj(id=i) for i, c in self.chats.items() if c.archived == archived_only and not c.blocked]

    def get_blocked_contacts(self):
        if ("list", "blocked") in self.fail:
            raise RuntimeError(f"db is locked ({ADDRESS})")
        return [Obj(id=c) for c, p in self.people.items() if p.blocked]

    def get_contact_by_id(self, cid):
        return FakeContact(self, cid)

    def msg(self, mid, **kw):
        self.msgs[mid] = FakeMsg(mid, Snap(**kw))
        return self.msgs[mid]

    def get_chat_by_id(self, chat_id):
        return self.chats[chat_id]

    def get_message_by_id(self, mid):
        return self.msgs.setdefault(mid, FakeMsg(mid, Snap()))

    def mark_seen_messages(self, msgs):
        self.marked += [m.id for m in msgs]

    def get_qr_code(self):              # core's: a new s= each time, the rest as it was
        self.codes += 1
        return f"https://i.delta.chat/#AB12&v=3&i=NUM&s=NEW{self.codes}&a=demo%40example.org&n={self.config.get('displayname', '')}"

    def get_config(self, key):
        if ("get", key) in self.fail:
            raise RuntimeError("core said no")
        return self.config.get(key)

    def set_config(self, key, value):
        if ("set", key) in self.fail:
            raise RuntimeError("core said no")
        if ("drop", key) not in self.fail:
            self.config[key] = value

    def wait_for_event(self):
        if not self.events:
            raise StopIteration
        return self.events.pop(0)


def event(mid, chat_id, kind=None):
    return Obj(msg_id=mid, chat_id=chat_id, kind=kind, place_call_info="v=0", has_video=False)


class Clock:
    def __init__(self):
        self.t = 5000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def files(tmp_path_factory, monkeypatch):
    """Core's file folder, empty, for every account here."""
    monkeypatch.setattr(FakeAccount, "blobs", tmp_path_factory.mktemp("blobs"))
    return FakeAccount.blobs


@pytest.fixture(autouse=True)
def aioices_own(monkeypatch):
    """arm() puts its own way of asking the relay into aioice: gone with the test."""
    monkeypatch.setattr(aioice_turn, "create_turn_endpoint", democall.ALLOCATE)


@pytest.fixture
def logged():
    return []


def on_message(account, mid, chat_id, logged, replies=None, known=None):
    return demo.on_message(account, event(mid, chat_id), replies or demo.Replies(), logged.append,
                           demo.Known() if known is None else known)


# ---- the gate: a stranger's message

def test_a_strangers_first_message_is_accepted_and_answered_with_the_fixed_text(logged):
    a = FakeAccount()
    chat = a.chat(7, request=True)
    a.msg(31)
    assert on_message(a, 31, 7, logged) == "answered"
    assert chat.accepted
    assert chat.sent == [demo.REPLY]
    assert a.marked == [31]


def test_the_fixed_text_is_a_constant_that_says_to_call():
    assert "call button" in demo.REPLY and "{" not in demo.REPLY and "%" not in demo.REPLY


def test_nothing_a_stranger_sent_is_in_the_log(logged):
    a = FakeAccount()
    a.chat(7)
    a.msg(31)                  # Snap raises if its text, file or sender is read
    on_message(a, 31, 7, logged)
    assert logged and all(" chat 7" in line for line in logged)


def test_a_group_is_not_accepted_and_not_answered(logged):
    a = FakeAccount()
    chat = a.chat(8, kind=GROUP, request=True)
    a.msg(32)
    assert on_message(a, 32, 8, logged) == "group"
    assert not chat.accepted and chat.sent == []
    assert a.marked == [32]


def test_a_group_is_deleted_at_once_with_its_members_contacts(logged):
    a = FakeAccount()
    a.chat(8, kind=GROUP, request=True, contacts=[1, 41, 42])     # 1 is core's own: self
    a.msg(32)
    known = demo.Known()
    assert on_message(a, 32, 8, logged, known=known) == "group"
    assert a.gone_chats == [8] and a.gone_contacts == [41, 42]
    assert known.last == {}
    assert "deleted" in logged[-1]


def test_a_chat_whose_kind_cannot_be_read_is_not_a_1_to_1_chat():
    assert not demo.is_single(Obj())
    assert not demo.is_single(Obj(chat_type="Mailinglist"))
    assert demo.is_single(Obj(chat_type="Single")) and demo.is_single(Obj(chat_type=100))


@pytest.mark.parametrize("kw, verdict", [
    (dict(is_bot=True), "bot"),
    (dict(is_info=True), "notice"),
    (dict(view_type="Call"), "notice"),
])
def test_a_bot_a_notice_and_a_calls_own_message_are_not_answered(kw, verdict, logged):
    a = FakeAccount()
    chat = a.chat(7, request=False)
    a.msg(33, **kw)
    assert on_message(a, 33, 7, logged) == verdict
    assert chat.sent == []


def test_the_cores_own_chats_are_left_alone(logged):
    a = FakeAccount()
    chat = a.chat(2, request=False, is_device_chat=True)
    a.msg(34)
    assert on_message(a, 34, 2, logged) == "own"
    assert chat.sent == [] and a.marked == []


def test_one_chat_is_answered_once_in_the_gap_and_again_after_it(logged):
    clock = Clock()
    replies = demo.Replies(gap=20.0, per_hour=12, all_per_min=30, clock=clock)
    a = FakeAccount()
    chat = a.chat(7)
    for mid in (1, 2):
        a.msg(mid)
    assert on_message(a, 1, 7, logged, replies) == "answered"
    clock.t += 5
    assert on_message(a, 2, 7, logged, replies) == "limited"
    assert chat.sent == [demo.REPLY] and a.marked == [1, 2]
    clock.t += 20
    a.msg(3)
    assert on_message(a, 3, 7, logged, replies) == "answered"


def test_a_chat_is_answered_no_more_than_its_hourly_limit():
    clock = Clock()
    replies = demo.Replies(gap=1.0, per_hour=3, all_per_min=1000, clock=clock)
    said = []
    for _ in range(6):
        said.append(replies.allow(7))
        clock.t += 60
    assert [w is None for w in said] == [True, True, True, False, False, False]
    clock.t += 3600
    assert replies.allow(7) is None


def test_all_chats_together_have_a_limit_a_minute_and_the_table_forgets():
    clock = Clock()
    replies = demo.Replies(gap=1.0, per_hour=12, all_per_min=2, clock=clock)
    assert replies.allow(1) is None and replies.allow(2) is None
    assert "this minute" in replies.allow(3)
    clock.t += 3600
    assert replies.allow(3) is None
    assert set(replies.chats) == {3}        # chats 1 and 2, quiet for an hour, are gone


# ---- the event loop

def test_the_loop_routes_a_message_a_ring_and_its_end_and_drops_the_rest(logged):
    kinds = bot.EventType
    a = FakeAccount()
    chat = a.chat(7)
    a.msg(41)
    rang, ended = [], []
    manager = Obj(incoming=lambda acc, e: rang.append(e.msg_id), ended=ended.append)
    other = a.chat(9, request=False)    # taken long ago. The dropped events are another chat's: no limit of chat 7's hides them
    a.msg(42)
    a.events = [event(41, 7, kinds.INCOMING_MSG), event(50, 7, kinds.INCOMING_CALL),
                event(50, 7, kinds.CALL_ENDED), event(42, 9, kinds.INCOMING_REACTION),
                event(42, 9, kinds.WEBXDC_STATUS_UPDATE), event(42, 9, kinds.WEBXDC_REALTIME_DATA),
                event(42, 9, kinds.MSGS_CHANGED), event(42, 9, kinds.SECUREJOIN_INVITER_PROGRESS)]
    with pytest.raises(StopIteration):
        demo.handle_events(a, manager, demo.Replies(), logged.append, kinds, demo.Known())
    assert chat.sent == [demo.REPLY] and rang == [50] and ended == [50]
    assert other.sent == [] and not other.accepted and a.marked == [41]


def joined(a, logged, *chats, known=None, clock=None, step=0, progress=1000):
    """Each of CHATS has joined by the invite link, STEP seconds apart."""
    todo = [Obj(kind=bot.EventType.SECUREJOIN_INVITER_PROGRESS, contact_id=100 + c, chat_id=c,
                chat_type=SINGLE, progress=progress) for c in chats]

    def next_event():
        if not todo:
            raise StopIteration
        if clock is not None:
            clock.t += step
        return todo.pop(0)
    a.wait_for_event = next_event
    replies = demo.Replies(clock=clock) if clock is not None else demo.Replies()
    with pytest.raises(StopIteration):
        demo.handle_events(a, None, replies, logged.append, bot.EventType, known or demo.Known())
    return replies


def test_whoever_joins_is_told_what_to_press_and_his_first_text_is_still_answered(logged):
    a, known = FakeAccount(), demo.Known()
    chat = a.chat(12, request=False)
    a.msg(41)
    replies = joined(a, logged, 12, known=known)
    assert chat.sent == [demo.WELCOME] and "call button" in demo.WELCOME and known.holds(12)
    assert demo.on_message(a, event(41, 12), replies, logged.append, known) == "answered"
    assert chat.sent == [demo.WELCOME, demo.REPLY]


def test_one_chat_is_welcomed_once_an_hour_however_often_it_joins(logged):
    a = FakeAccount()
    chat = a.chat(12, request=False)
    joined(a, logged, *[12] * 5, clock=Clock(), step=900)     # the fifth is an hour after the first
    assert chat.sent == [demo.WELCOME] * 2


@pytest.mark.parametrize("step, limit", [(0, demo.WELCOME_ALL_PER_MIN), (6.5, demo.WELCOME_ALL_PER_HOUR)])
def test_all_together_are_welcomed_so_often_a_minute_and_an_hour(logged, step, limit):
    a = FakeAccount()
    ids = range(100, 100 + limit + 1)
    for i in ids:
        a.chat(i, request=False)
    joined(a, logged, *ids, clock=Clock(), step=step)
    assert [len(a.chats[i].sent) for i in ids] == [1] * limit + [0]


def test_a_group_no_chat_and_a_join_not_whole_get_no_welcome(logged):
    a = FakeAccount()
    group, chat = a.chat(11, kind=GROUP, request=False), a.chat(12, request=False)
    joined(a, logged, 0, 9, 11)
    joined(a, logged, 12, progress=600)
    assert group.sent == [] and chat.sent == [] and not any("failed" in line for line in logged)


def changed(a, manager, logged, *events, known=None):
    a.events = [event(mid, chat_id, bot.EventType.MSGS_CHANGED) for mid, chat_id in events]
    with pytest.raises(StopIteration):
        demo.handle_events(a, manager, demo.Replies(), logged.append, bot.EventType, known or demo.Known())


def test_a_forgotten_strangers_ring_is_a_request_and_is_answered_in_that_call(logged):
    """Core names it by MSGS_CHANGED alone, measured on 2.69.0."""
    a, rang, known = FakeAccount(), [], demo.Known()
    a.chat(7)
    a.msg(50, view_type="Call")
    changed(a, Obj(incoming=lambda acc, e: rang.append(e)), logged, (0, 0), (0, 7), (50, 7), known=known)
    assert rang == [demo.Ring(7, 50, "v=0 its offer", False)]
    assert a.marked == [] and known.holds(7)


def test_a_text_after_a_requests_missed_ring_is_answered_once(logged):
    a, rang = FakeAccount(), []
    chat = a.chat(7)
    a.msg(50, view_type="Call").state = "Missed"
    a.msg(51)
    changed(a, Obj(incoming=lambda acc, e: rang.append(e)), logged, (50, 7), (51, 7), (51, 7))
    assert rang == [] and chat.accepted and chat.sent == [demo.REPLY] and a.marked == [51]


def test_what_changes_in_a_taken_chat_or_an_unreadable_one_is_left(logged):
    a, rang = FakeAccount(), []
    chat = a.chat(7, request=False)
    a.msg(50, view_type="Call")
    a.msg(51)
    a.chat(8)
    a.fail.add(("read", 8))
    changed(a, Obj(incoming=lambda acc, e: rang.append(e)), logged, (50, 7), (51, 7), (52, 8), (53, 9))
    assert rang == [] and chat.sent == [] and a.marked == []
    assert not any(ADDRESS in line for line in logged)


def test_a_requests_text_whose_answer_fails_is_not_said_to_be_unread(logged):
    a = FakeAccount()
    a.msg(51)

    def fails(text):
        raise RuntimeError("no room")
    a.chat(7).send_text = fails
    changed(a, None, logged, (51, 7))
    assert not any("not read" in line for line in logged)
    assert any("handler failed" in line and "in fails" in line for line in logged), "with where it failed"


def test_a_request_that_is_a_group_or_not_encrypted_is_never_taken_by_a_change(logged):
    a = FakeAccount()
    a.chat(7, kind=GROUP)
    a.chat(8)
    a.msg(50)
    a.msg(51, show_padlock=False)
    changed(a, None, logged, (50, 7), (51, 8))
    assert sorted(a.gone_chats) == [7, 8]


def test_with_no_media_pack_a_ring_is_logged_and_the_chat_still_works(logged):
    kinds = bot.EventType
    a = FakeAccount()
    chat = a.chat(7)
    a.msg(41)
    a.events = [event(50, 7, kinds.INCOMING_CALL), event(41, 7, kinds.INCOMING_MSG)]
    with pytest.raises(StopIteration):
        demo.handle_events(a, None, demo.Replies(), logged.append, kinds, demo.Known())
    assert any("no media pack" in line for line in logged) and chat.sent == [demo.REPLY]


# ---- no mistake: where a demo may start

def test_only_the_exact_name_is_the_demo_profile():
    assert demo.is_demo("demo")
    assert not any(demo.is_demo(p) for p in ("", None, "public", "Demo", "demo2", " demo"))


@pytest.mark.parametrize("where, name", [("root", "callers.txt"), ("root", "channels.txt"),
                                         ("home", "callers.txt"), ("home", "channels.txt")])
def test_a_root_with_a_real_bots_file_refuses(tmp_path, where, name):
    root, home = tmp_path, tmp_path / "demo"
    home.mkdir()
    assert demo.files_problem(root, home) is None
    f = (root if where == "root" else home) / name
    f.write_text("")
    why = demo.files_problem(root, home)
    assert why and str(f) in why


def test_a_dangling_link_to_a_real_bots_file_refuses_too(tmp_path):
    home = tmp_path / "demo"
    home.mkdir()
    (home / "callers.txt").symlink_to(tmp_path / "gone.txt")
    assert "callers.txt" in demo.files_problem(tmp_path, home)


def test_a_setting_the_demo_does_not_take_refuses_and_is_named_without_its_value():
    ok = {"DC_ROOT": "/r", "DC_PROFILE": "demo", "DC_AGENT": "demo", "DC_VOICE": "af_sky",
          "DC_STT_URL": "http://127.0.0.1:1/x", "HOME": "/h", "SESSIONPHONE_ROOT": "/r"}
    assert demo.env_problem(ok) is None
    for name in ("DC_HEARD", "DC_EARS", "DC_XDC_IN", "DC_ANSWER", "DC_ACCEPT_REQUESTS",
                 "DC_CALLERS_FILE", "DC_CHANNELS_FILE", "DC_ACCOUNTS", "DC_MAILTO", "PIP_CHAT_VOICE"):
        why = demo.env_problem({**ok, name: "s3cret-value"})
        assert why and name in why and "s3cret-value" not in why, name


def test_every_name_the_demo_takes_is_a_setting_the_bridge_reads():
    """ALLOWED names no door: each is a root, name, log, voice or hearing setting."""
    doors = {"HEARD", "HEARD_CHATS", "EARS", "XDC_IN", "XDC_RT_IN", "ANSWER", "ACCEPT_REQUESTS",
             "CALLERS_FILE", "CHANNELS_FILE", "ACCOUNTS", "OUTBOX", "MAILTO", "ADDR", "GUESTS",
             "BOT_BOX", "MOUTH_SOCK", "EARS_SOCK", "PREVIEWS", "CALLS_DIR", "INVITE", "SAY"}
    assert not (demo.ALLOWED & doors)


# ---- the account's switches

def test_settle_turns_the_bot_flag_off_and_sets_the_retention(logged):
    a = FakeAccount({"bot": "1"})
    assert demo.settle(a, logged.append) is None
    assert a.config["bot"] == "0"
    assert a.config[demo.RETENTION_KEY] == "360" and any("leave this device 6 min after" in line for line in logged)
    assert a.config[demo.DOWNLOAD_KEY] == str(demo.DOWNLOAD_LIMIT)


@pytest.mark.parametrize("fail", [("get", "bot"), ("set", "bot"), ("drop", "bot"),
                                  ("set", demo.RETENTION_KEY), ("drop", demo.RETENTION_KEY)])
def test_settle_refuses_when_core_will_not_take_the_flag_or_the_retention(fail, logged):
    a = FakeAccount({"bot": "1"})
    a.fail.add(fail)
    why = demo.settle(a, logged.append)
    assert why and fail[1] in why


def test_settle_runs_on_when_only_the_download_limit_is_refused(logged):
    a = FakeAccount()
    a.fail.add(("set", demo.DOWNLOAD_KEY))
    assert demo.settle(a, logged.append) is None
    assert any(demo.DOWNLOAD_KEY in line for line in logged)


# ---- bot.main(): the hand-over

def test_bot_main_hands_a_demo_over_before_any_check_of_its_own(monkeypatch):
    got = []
    monkeypatch.setattr(bot, "PROFILE", "demo")
    monkeypatch.setattr(demo, "main", got.append)

    def never(*a, **k):
        raise AssertionError("the bot's own start ran under the demo profile")
    for name in ("check_root", "check_stt", "check_profile_files", "take_home_lock"):
        monkeypatch.setattr(bot, name, never)
    monkeypatch.setattr(seatmail, "check", never)
    monkeypatch.setattr(bot.dc_env, "take_mail_host", never)
    bot.main()
    assert got == [sys.modules[bot.__name__]]


@pytest.mark.parametrize("profile", ["", "public", "Demo"])
def test_bot_main_never_hands_any_other_profile_over(monkeypatch, profile):
    class Reached(Exception):
        pass

    def reached(*a, **k):
        raise Reached
    monkeypatch.setattr(bot, "PROFILE", profile)
    monkeypatch.setattr(demo, "main", lambda b: pytest.fail("handed over"))
    monkeypatch.setattr(bot.dc_env, "take_mail_host", reached)     # the bot's own first line
    with pytest.raises(Reached):
        bot.main()


class NoRpc:
    def __init__(self, *a, **k):
        raise AssertionError("the account was opened")


def fake_bot(tmp_path, monkeypatch, logged):
    """The bot module as demo.main() uses it, on a root of its own under tmp."""
    monkeypatch.setattr(demo, "room", lambda root: (0.1, 1 << 30))     # its volume: test_demo_flood.py
    root = tmp_path / "root"
    home = root / "demo"
    home.mkdir(parents=True)
    root.chmod(0o700)
    log_file = tmp_path / "bot.log"
    monkeypatch.setattr(bot.dc_env, "ROOT", root)
    monkeypatch.setattr(bot.dc_env, "PROFILE", "demo")
    monkeypatch.setattr(bot, "LOG", log_file)
    monkeypatch.setattr(bot, "log", logged.append)
    monkeypatch.setattr(bot, "check_stt", lambda: None)
    monkeypatch.setattr(bot, "take_home_lock", lambda home=None: None)
    monkeypatch.setattr(bot, "Rpc", NoRpc)
    for k in [k for k in list(os.environ) if k.startswith(("DC_", "PIP_CHAT_"))]:
        monkeypatch.delenv(k)
    return root, home, log_file


@pytest.mark.parametrize("where", ["root", "home"])
def test_demo_main_refuses_a_real_bots_root_before_the_account_is_opened(
        tmp_path, monkeypatch, logged, capsys, where):
    root, home, log_file = fake_bot(tmp_path, monkeypatch, logged)
    ((root if where == "root" else home) / "callers.txt").write_text("owner@example.org key:AB\n")
    with pytest.raises(SystemExit) as e:
        demo.main(bot)
    assert e.value.code == 2
    assert "REFUSED to start" in capsys.readouterr().err
    assert "callers.txt" in log_file.read_text()


def test_demo_main_refuses_a_setting_it_does_not_take(tmp_path, monkeypatch, logged, capsys):
    fake_bot(tmp_path, monkeypatch, logged)
    monkeypatch.setenv("DC_HEARD", "1")
    with pytest.raises(SystemExit) as e:
        demo.main(bot)
    assert e.value.code == 2 and "DC_HEARD" in capsys.readouterr().err


def test_demo_main_on_a_root_of_its_own_gets_as_far_as_the_account(tmp_path, monkeypatch, logged):
    """The known-good row: with no real bot's file and no stray setting, the
    refusals above do not fire and the start goes on to open the account."""
    fake_bot(tmp_path, monkeypatch, logged)
    monkeypatch.setattr(bot, "server_choice", lambda: ("rpc", "venv", "2.62"))
    with pytest.raises(AssertionError, match="the account was opened"):
        demo.main(bot)
    assert any("any stranger may chat and ring" in line for line in logged)


# ---- no seat: the last fence

def test_seatmail_refuses_every_send_under_the_demo_profile(monkeypatch):
    def never(*a, **k):
        raise AssertionError("a `message` was run under the demo profile")
    monkeypatch.setattr(seatmail.subprocess, "run", never)
    monkeypatch.setattr(seatmail, "MESSAGE", "/bin/echo")
    monkeypatch.setattr(seatmail.dc_env, "PROFILE", "demo")
    sent = seatmail.send("agent@example.org", "a stranger said", "words")
    assert not sent.ok and sent.kind == "demo" and sent.sent == "no"
    monkeypatch.setattr(seatmail.dc_env, "PROFILE", "")
    monkeypatch.setenv("DC_PROFILE", "demo")        # bound late: the environment alone is enough
    assert seatmail.send_args(["send", "x"], "words").kind == "demo"


def test_seatmail_still_sends_on_every_other_profile(monkeypatch):
    ran = []

    def run(argv, **kw):
        ran.append(argv)
        return types.SimpleNamespace(returncode=0, stdout='{"sent": "yes", "id": "<a@b>"}', stderr="")
    monkeypatch.setattr(seatmail.subprocess, "run", run)
    monkeypatch.setattr(seatmail, "MESSAGE", "/bin/echo")
    monkeypatch.delenv("DC_PROFILE", raising=False)
    for profile in ("", "public"):
        monkeypatch.setattr(seatmail.dc_env, "PROFILE", profile)
        assert seatmail.send_args(["send", "x"], "words").ok
    assert len(ran) == 2


# ---- the call

LINE_S = 0.01


class Rig:
    """One DemoSession made by its own __init__, on a manager that is not
    started (its loop is the test's), with a fake TTS and a mail tripwire."""

    def __init__(self, monkeypatch, tmp_path, chat_id=7, msg_id=50):
        self.logged, self.spoken, self.mailed = [], [], []
        monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
        monkeypatch.setattr(calls, "_line_log", self.logged.append)
        monkeypatch.setattr(calls, "tts_pcm48", self.tts)
        # the log as arm() wires it: calls.log -> _hooks.log, which is quiet()
        monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(
            log=democall.quiet(self.logged.append), transcribe=lambda p: "", mail_in=self.mail))
        monkeypatch.setattr(calls, "_switch", democall.recording.Fixed(False, notice=False, spoken=False))
        for name, value in democall.FORCED.items():
            monkeypatch.setattr(calls, name, value)
        self.account = FakeAccount()
        self.account.chat(chat_id, request=False)
        self.manager = democall.DemoManager()
        self.s = democall.DemoSession(self.manager, self.account, chat_id, msg_id=msg_id, offer_sdp="v=0")
        self.s.voice.floor = Floor(lambda: False, 0.8, 6.0)
        self.manager.sessions[msg_id] = self.s

    def tts(self, text, voice=None):
        self.spoken.append(text)
        return np.full(int(48000 * LINE_S), 7, dtype=np.int16)

    def mail(self, *a, **k):
        self.mailed.append((a, k))

    def run(self, coro_fn):
        async def go():
            self.manager.loop = asyncio.get_running_loop()
            return await coro_fn()
        return asyncio.run(go())

    def said(self):
        return " ".join(self.spoken)


class FakePc:
    connectionState = iceConnectionState = "connected"

    def __init__(self):
        self.closed = 0

    async def close(self):
        self.closed += 1


def test_a_demo_session_reads_no_name_and_writes_to_no_heard_log(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    assert isinstance(rig.s.heard, democall.NullSink)
    rig.run(rig.s._names)
    assert (rig.s.chat_name, rig.s.caller) == ("demo", "caller")


def test_a_call_opens_with_the_greeting_and_mails_nobody(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)

    async def go():
        await rig.s._on_connected()
        rig.s.limit_task.cancel()
    rig.run(go)
    assert rig.spoken == calls.sentences(democall.GREETING)
    assert rig.mailed == []
    assert not (tmp_path / "calls").exists() or not list((tmp_path / "calls").rglob("transcript.md"))


def test_a_turn_is_said_back_and_never_mailed(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    rig.run(lambda: rig.s._mail_turn("can you hear me from the review desk"))
    assert rig.said() == "I heard: can you hear me from the review desk"
    assert rig.mailed == []
    assert any("SPOKE" in line for line in rig.logged)      # the line is there, without its words
    assert not any("review desk" in line for line in rig.logged)


def test_the_base_turn_path_ends_in_the_echo_not_in_mail(monkeypatch, tmp_path):
    """_turn_out is the base class's: its chunks, joined, reach the demo's _mail_turn."""
    rig = Rig(monkeypatch, tmp_path)
    rig.s.turn_parts = [(1, "testing one"), (2, "two three")]
    rig.run(rig.s._turn_out)
    assert rig.said() == "I heard: testing one two three" and rig.mailed == []


def test_noise_is_not_said_back(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    rig.run(lambda: rig.s._mail_turn("."))
    assert rig.spoken == []


def test_a_long_turn_is_cut_at_a_words_end():
    line = democall.echo_line("word " * 100)
    assert line.startswith("I heard: word word") and line.endswith(" ...")
    assert len(line) <= len("I heard: ") + democall.ECHO_MAX + 4
    assert democall.echo_line("  two\n words ") == "I heard: two words"


def test_no_echo_is_added_behind_a_long_backlog(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    rig.s.voice.queue.append(np.zeros(int(48000 * (democall.BACKLOG_MAX_S + 1)), dtype=np.int16))
    rig.run(lambda: rig.s._mail_turn("one more thing to say back"))
    assert rig.spoken == [] and any("not said back" in line for line in rig.logged)


def test_every_mail_path_of_the_base_class_is_closed(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    s = rig.s

    async def go():
        s._mail_missed("ended", 3.0)
        s._mail_ringing()
        s._mail_muted(True)
        s._on_muted('{"audioEnabled": false}')
        s.connected, s.last_heard = True, time.time() - 60      # a minute with no sound, then two seconds of it
        s._no_sound(time.time())
        s.no_sound_since = time.time() - 60
        s._sound(time.time())
        s._sound(time.time() + 3)
        s.no_sound_since = None
        await s._preview_out(types.SimpleNamespace(text="half a thought", turn=1, seq=1, at=1.0, turn_start=0.0))
        s.transcript_out()
        s._drop_line_post(time.time())
        s._rec_notice_post()
        s._live_write()
    rig.run(go)
    assert rig.mailed == []
    assert not calls.LIVE_FILE.exists()
    assert not any("audioEnabled" in line for line in rig.logged)


def test_the_call_is_ended_at_its_limit_with_the_goodbye(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    monkeypatch.setattr(democall, "CALL_MAX_S", 0.02)
    s = rig.s
    s.pc, s.connected = FakePc(), True
    pc = s.pc
    s.dir.mkdir(parents=True)
    (s.dir / "offer.sdp").write_text("c=IN IP4 203.0.113.9")

    async def go():
        await s._on_connected()
        await asyncio.wait_for(s.limit_task, 5)
    rig.run(go)
    assert rig.spoken[-len(calls.sentences(democall.GOODBYE)):] == calls.sentences(democall.GOODBYE)
    assert rig.account.msgs[50].ended == 1          # the core was told: the phone hangs up
    assert pc.closed == 1 and s.bot_ends
    assert 50 not in rig.manager.sessions
    assert not s.dir.exists()                       # its SDP went with it
    assert rig.mailed == []


def test_a_call_that_ends_before_it_has_a_connection_still_gives_its_place_back(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    s = rig.s
    assert s.pc is None
    s.dir.mkdir(parents=True)
    rig.run(lambda: s.close("CallEnded event"))
    assert 50 not in rig.manager.sessions and not s.dir.exists()


def test_a_remote_hang_up_stops_the_limit_timer(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    s = rig.s
    s.pc, s.connected = FakePc(), True

    async def go():
        await s._on_connected()
        task = s.limit_task
        await s.close("CallEnded event")
        for _ in range(3):
            await asyncio.sleep(0)
        return task.done()      # read while the loop runs: asyncio.run cancels what is left
    assert rig.run(go)
    assert rig.account.msgs.get(50) is None or rig.account.msgs[50].ended == 0


# ---- who may ring: anyone, within the limits

@pytest.fixture
def manager(monkeypatch, tmp_path):
    """A started DemoManager whose sessions only record that they ran."""
    logged, ran = [], []
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(
        log=logged.append, transcribe=lambda p: "", mail_in=lambda *a, **k: pytest.fail("mailed")))

    async def run(self):
        ran.append(self.msg_id)
    monkeypatch.setattr(democall.DemoSession, "run", run)
    m = democall.DemoManager()
    m.start()
    m.logged, m.ran = logged, ran
    yield m
    m.loop.call_soon_threadsafe(m.loop.stop)
    m.thread.join(5)


def wait_for(cond, secs=5.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_a_strangers_ring_is_answered_with_no_callers_file(manager, tmp_path):
    assert not calls.CALLERS_FILE.exists()
    a = FakeAccount()
    chat = a.chat(7, request=True)
    manager.incoming(a, event(50, 7))
    assert wait_for(lambda: manager.ran == [50])
    assert isinstance(manager.sessions[50], democall.DemoSession)
    assert chat.accepted


def test_a_group_a_second_call_in_a_chat_and_a_call_past_the_limit_are_not_answered(manager):
    a = FakeAccount()
    a.chat(8, kind=GROUP)
    manager.incoming(a, event(60, 8))
    assert 60 not in manager.sessions
    for i in range(democall.CALLS_MAX):
        a.chat(10 + i, request=False)
        manager.incoming(a, event(70 + i, 10 + i))
    assert len(manager.sessions) == democall.CALLS_MAX
    a.chat(900, request=False)
    manager.incoming(a, event(990, 900))            # one too many
    assert 990 not in manager.sessions
    manager.sessions.pop(70)
    manager.incoming(a, event(991, 11))             # chat 11 has call 71 up
    assert 991 not in manager.sessions
    manager.incoming(a, event(992, 900))            # a free place, a free chat
    assert 992 in manager.sessions
    assert wait_for(lambda: 992 in manager.ran)
    said = " ".join(manager.logged)
    assert "not a 1:1 chat" in said and "the limit is" in said and "has a call up already" in said


def test_a_chat_that_cannot_be_read_is_not_answered(manager):
    manager.incoming(FakeAccount(), event(50, 99))  # no such chat: get_chat_by_id raises
    assert manager.sessions == {} and any("could not read the chat" in l for l in manager.logged)


def test_a_session_still_held_at_the_hard_limit_is_ended_and_forgotten(monkeypatch, tmp_path):
    rig = Rig(monkeypatch, tmp_path)
    s = rig.s

    async def go():
        rig.manager._reap(s)
        await asyncio.sleep(0.05)
    rig.run(go)
    assert 50 not in rig.manager.sessions and rig.account.msgs[50].ended == 1


def test_the_manager_starts_no_leg(monkeypatch):
    started = []
    monkeypatch.setattr(calls, "MailLeg", lambda m: pytest.fail("the mail leg was made"))
    monkeypatch.setattr(calls.earleg, "start", lambda *a, **k: started.append("ear"))
    from sessionphone.bridge import mouthleg
    monkeypatch.setattr(mouthleg, "start", lambda *a, **k: started.append("mouth"))
    monkeypatch.setattr(calls, "_hooks", types.SimpleNamespace(log=lambda m: None))
    m = democall.DemoManager()
    m.start()
    try:
        assert started == [] and m.thread.is_alive()
    finally:
        m.loop.call_soon_threadsafe(m.loop.stop)
        m.thread.join(5)


# ---- arm(): calls.py made a demo's

def test_arm_forces_the_switches_closes_the_mail_hook_and_empties_the_calls_folder(monkeypatch, tmp_path):
    calls_dir = tmp_path / "calls"
    (calls_dir / "20261221-chat7-msg9").mkdir(parents=True)
    (calls_dir / "20261221-chat7-msg9" / "offer.sdp").write_text("c=IN IP4 203.0.113.9")
    monkeypatch.setattr(calls, "CALLS_DIR", calls_dir)
    monkeypatch.setattr(calls, "_hooks", None)
    monkeypatch.setattr(calls, "_switch", None)
    for name in democall.FORCED:
        monkeypatch.setattr(calls, name, "not forced yet")
    written = []
    m = democall.arm(written.append, lambda p: "heard")
    try:
        assert {n: getattr(calls, n) for n in democall.FORCED} == democall.FORCED
        assert calls._hooks.mail_in is democall.refuse_mail
        assert calls._hooks.mail_in("chat", 7, "caller", "words") is False
        assert calls.rec_switch().record().on is False and calls.rec_switch().notice().on is False
        assert list(calls_dir.iterdir()) == []
        assert any("REFUSED" in line for line in written)
        assert not any("words" in line for line in written)
        calls.log("HEARD caller-001.wav in 0.1s: what the caller said")     # the log is the quiet one
        assert written[-1].endswith("[20 characters not logged]")
    finally:
        m.loop.call_soon_threadsafe(m.loop.stop)
        m.thread.join(5)


def test_arm_refuses_when_a_switch_it_forces_is_gone(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
    monkeypatch.setattr(calls, "_hooks", None)
    monkeypatch.setattr(calls, "_switch", None)
    monkeypatch.setitem(democall.FORCED, "NO_SUCH_SWITCH", False)
    for name in democall.FORCED:
        if hasattr(calls, name):
            monkeypatch.setattr(calls, name, getattr(calls, name))
    with pytest.raises(RuntimeError, match="NO_SUCH_SWITCH"):
        democall.arm(lambda m: None, lambda p: "")


@pytest.mark.parametrize("line, kept", [
    ("CALL HEARD caller-003.wav in 0.4s: my card number is 4111 [call 50]",
     "CALL HEARD caller-003.wav in 0.4s: [22 characters not logged] [call 50]"),
    ("CALL TURN (2 chunks): my card number is 4111",
     "CALL TURN (2 chunks): [22 characters not logged]"),
    ("CALL SPOKE 1.2s (tts 0.3s, af_sky): I heard: my card number is 4111 [call 50]",
     "CALL SPOKE 1.2s (tts 0.3s, af_sky): [31 characters not logged] [call 50]"),
    ("CALL heard caller-004.wav: 'mm' - not words, turn kept open",
     "CALL heard caller-004.wav: [32 characters not logged]"),
    ("CALL chunk 3 caller-003.wav closed t=1.000 [call 50]",
     "CALL chunk 3 caller-003.wav closed t=1.000 [call 50]"),
    ("CALL DEMO turn 2: said back (22 characters heard) [call 50]",
     "CALL DEMO turn 2: said back (22 characters heard) [call 50]"),
])
def test_the_calls_log_keeps_the_count_and_never_the_words(line, kept):
    out = []
    democall.quiet(out.append)(line)
    assert out == [kept]


# ---- holds nothing: only an encrypted message is answered

def test_a_first_message_that_is_not_encrypted_is_not_answered_and_its_chat_is_deleted(logged):
    a = FakeAccount()
    chat = a.chat(7, request=True)
    a.msg(31, show_padlock=False)
    known = demo.Known()
    assert on_message(a, 31, 7, logged, known=known) == "plain"
    assert chat.sent == [] and not chat.accepted
    assert a.marked == [], "marked seen: a read receipt could go to a forged address"
    assert a.gone_chats == [7] and a.gone_contacts == [107] and known.last == {}
    assert "not encrypted" in logged[-1]


def test_a_snapshot_with_no_padlock_field_is_not_encrypted(logged):
    a = FakeAccount()
    chat = a.chat(7, request=True)
    a.msg(31, show_padlock=None)
    assert on_message(a, 31, 7, logged) == "plain" and chat.sent == []


def test_a_plain_message_in_a_chat_already_taken_changes_nothing(logged):
    """It is not answered, and it neither deletes the chat (which would hand
    its sender every limit fresh) nor keeps it alive."""
    clock = Clock()
    known = demo.Known(clock=clock)
    a = FakeAccount()
    chat = a.chat(7, request=True)
    a.msg(1)
    assert on_message(a, 1, 7, logged, known=known) == "answered"
    clock.t += 100
    a.msg(2, show_padlock=False)
    assert on_message(a, 2, 7, logged, known=known) == "plain"
    assert chat.sent == [demo.REPLY] and a.marked == [1]
    assert a.gone_chats == [] and known.last == {7: 5000.0}


def test_a_notice_in_a_request_is_not_accepted_and_the_chat_is_held_for_the_sweep(logged):
    a = FakeAccount()
    chat = a.chat(7, request=True)
    a.msg(33, is_info=True, show_padlock=False)
    known = demo.Known()
    assert on_message(a, 33, 7, logged, known=known) == "notice"
    assert not chat.accepted and a.gone_chats == [] and set(known.last) == {7}


# ---- holds nothing: a chat and its contact go an hour after its last word

def test_a_chat_and_its_contact_are_deleted_an_hour_after_its_last_message(logged):
    clock = Clock()
    known = demo.Known(clock=clock)
    a = FakeAccount()
    a.chat(7, request=True)
    for mid, wait in ((1, 0), (2, 1800)):
        clock.t += wait
        a.msg(mid)
        on_message(a, mid, 7, logged, demo.Replies(clock=clock), known)
    clock.t += demo.FORGET_S - 1
    assert demo.sweep(a, known, set, logged.append) == 0 and a.gone_chats == []
    clock.t += 1
    assert demo.sweep(a, known, set, logged.append) == 1
    assert a.gone_chats == [7] and a.gone_contacts == [107] and known.last == {}
    assert "deleted with its contact" in logged[-1]


def test_a_chat_with_a_call_up_is_not_swept(logged):
    clock = Clock()
    known = demo.Known(clock=clock)
    a = FakeAccount()
    a.chat(7)
    a.chat(8)
    known.touch(7)
    known.touch(8)
    clock.t += demo.FORGET_S
    assert demo.sweep(a, known, lambda: {7}, logged.append) == 1
    assert a.gone_chats == [8] and set(known.last) == {7}


def test_a_chat_that_cannot_be_deleted_is_said_by_the_errors_kind_and_tried_again_an_hour_on(logged):
    clock = Clock()
    known = demo.Known(clock=clock)
    a = FakeAccount()
    a.chat(17)
    a.fail.add(("delete", "chat"))
    known.touch(17)
    clock.t += demo.FORGET_S
    assert demo.sweep(a, known, set, logged.append) == 0
    assert "NOT deleted (RuntimeError)" in logged[-1] and ADDRESS not in " ".join(logged)
    assert known.last == {}, "kept: it would fail and be logged every sweep"
    a.fail.clear()
    clock.t += demo.SWEEP_S
    assert demo.sweep(a, known, set, logged.append) == 0 and known.last == {17: clock.t}, \
        "core still lists it: the next sweep holds it again"
    clock.t += demo.FORGET_S
    assert demo.sweep(a, known, set, logged.append) == 1 and a.gone_chats == [17]


def test_a_chat_no_event_named_is_deleted_an_hour_after_the_first_sweep_that_lists_it(logged):
    """Core makes a chat by itself when a stranger joins by the invite link,
    and says so in no event the demo reads: the sweep finds it in core's list."""
    clock = Clock()
    known = demo.Known(clock=clock)
    a = FakeAccount()
    a.chat(17, request=False)            # in core's list; no message came, and no ring
    assert demo.sweep(a, known, set, logged.append) == 0 and known.last == {17: clock.t}
    assert "chat 17" in logged[-1] and "no message or ring" in logged[-1]
    clock.t += demo.FORGET_S - 1
    assert demo.sweep(a, known, set, logged.append) == 0 and a.gone_chats == []
    clock.t += 1
    assert demo.sweep(a, known, set, logged.append) == 1
    assert a.gone_chats == [17] and a.gone_contacts == [117] and known.last == {}


def test_the_sweep_leaves_cores_own_chats_and_reads_each_only_once(logged):
    known = demo.Known(forget=0.0)      # whatever it holds is due at once
    a = FakeAccount()
    a.chat(20, request=False, is_device_chat=True, contacts=[5])
    a.chat(21, request=False, is_self_talk=True, contacts=[1])
    for _ in range(3):
        assert demo.sweep(a, known, set, logged.append) == 0
    assert set(a.chats) == {20, 21} and known.last == {} and known.own == {20, 21}
    assert [a.chats[c].snaps for c in (20, 21)] == [1, 1] and logged == []


def test_a_listed_chat_that_cannot_be_read_is_not_held_and_is_read_at_the_next_sweep(logged):
    """It may be core's own: it is deleted only once it has been read."""
    known = demo.Known(forget=0.0)
    a = FakeAccount()
    a.chat(17, request=False)
    a.fail.add(("read", 17))
    assert demo.sweep(a, known, set, logged.append) == 0 and a.gone_chats == [] and known.last == {}
    assert "1 chat(s) in core's list could not be read" in logged[-1] and ADDRESS not in " ".join(logged)
    a.fail.clear()
    assert demo.sweep(a, known, set, logged.append) == 1 and a.gone_chats == [17]


def test_a_sweep_that_cannot_list_cores_chats_still_deletes_what_is_due(logged):
    clock = Clock()
    known = demo.Known(clock=clock)
    a = FakeAccount()
    a.chat(7)
    known.touch(7)
    a.fail.add(("list", "chats"))
    clock.t += demo.FORGET_S
    assert demo.sweep(a, known, set, logged.append) == 1 and a.gone_chats == [7]
    assert any("could not be listed (RuntimeError)" in line for line in logged)
    assert ADDRESS not in " ".join(logged)


def test_a_calls_end_does_not_wait_on_the_lock_a_message_holds_across_its_rpcs():
    """touch, due and drop take the table's own short lock: the calls' loop,
    which carries every live call's audio, never waits on an RPC."""
    known = demo.Known()
    held, free = threading.Event(), threading.Event()

    def message():                      # the events thread, inside a message's RPC
        with known.lock:
            held.set()
            free.wait(10)

    def call_ends():
        known.touch(7)
        known.due()
        known.drop(8)

    holder = threading.Thread(target=message, daemon=True)
    holder.start()
    assert held.wait(5)
    end = threading.Thread(target=call_ends, daemon=True)
    end.start()
    end.join(2)
    waited = end.is_alive()
    free.set()
    holder.join(5)
    assert not waited, "a call's end waited on the lock held across an RPC"
    assert 7 in known.last


def test_a_contact_that_cannot_be_deleted_is_counted_not_quoted(logged):
    a = FakeAccount()
    a.chat(7)
    a.fail.add(("delete", "contact"))
    why = demo.forget_chat(a, 7)
    assert a.gone_chats == [7] and "1 of its contacts NOT" in why and ADDRESS not in why


def test_a_start_deletes_every_chat_and_contact_a_stopped_run_left(logged):
    a = FakeAccount({"bot": "0"})
    a.chat(20, request=False, is_device_chat=True, contacts=[5])
    a.chat(21, request=False, is_self_talk=True, contacts=[1])
    a.chat(6, request=False, contacts=[])       # an id of core's own (the archive link)
    a.chat(11, request=False)
    a.chat(12, request=True, archived=True)
    a.chat(13, request=False, blocked=True)     # a join's first step left it: blocked, in no list
    a.chat(14, kind=GROUP, request=False, contacts=[114], past=[214])   # a member, and one who left
    a.person(214, passing=True)
    a.person(300)                               # a contact no chat holds
    a.person(301, key=False)                    # one with no key: its own list
    a.person(302, passing=True)                 # seen in passing: listed for a bot only
    a.person(303, blocked=True)                 # blocked: the blocked list only
    assert demo.wipe(a, logged.append) is None
    assert a.left() == ([6, 20, 21], []), "what its database would still show"
    assert sorted(a.gone_contacts) == [111, 112, 113, 114, 214, 300, 301, 302, 303] and a.hidden == []
    assert "deleted 3 chat(s) and 6 more contact(s)" in logged[-1] and "NOT" not in logged[-1]
    assert a.config["bot"] == "1", "left on: settle, which runs next, turns it off or refuses the start"


def test_the_wipe_counts_who_core_still_holds_not_what_raised(logged):
    a = FakeAccount()
    a.chat(15, kind=GROUP, request=False, blocked=True, contacts=[115])   # in no list, and it holds its member
    a.person(300)
    assert demo.wipe(a, logged.append) is None
    assert a.left() == ([15], [115]) and a.hidden == [115], "hidden by the delete, not deleted"
    assert "deleted 0 chat(s) and 1 more contact(s)" in logged[-1]
    assert "0 chat(s) and 1 contact(s) could NOT be deleted" in logged[-1]


def test_a_contact_the_wipe_cannot_delete_is_counted_and_never_quoted(logged):
    a = FakeAccount()
    a.person(300)
    a.fail.add(("delete", "contact"))
    assert demo.wipe(a, logged.append) is None
    assert "1 contact(s) could NOT be deleted" in logged[-1] and ADDRESS not in " ".join(logged)


@pytest.mark.parametrize("what, said", [("chats", "chats"), ("contacts", "contacts"), ("blocked", "contacts")])
def test_a_start_is_refused_when_what_a_stopped_run_left_cannot_be_listed(what, said, logged):
    a = FakeAccount()
    a.fail.add(("list", what))
    why = demo.wipe(a, logged.append)
    assert why and said in why and "RuntimeError" in why and ADDRESS not in why


def test_a_start_is_refused_when_core_will_not_list_every_contact(logged):
    a = FakeAccount({"bot": "0"})
    a.person(302, passing=True)
    a.fail.add(("drop", "bot"))         # core takes the flag and does not keep it
    why = demo.wipe(a, logged.append)
    assert why and "bot=1" in why and a.left() == ([], [302])


@pytest.mark.parametrize("what", ["contacts", "blocked"])
def test_a_refused_wipe_turns_the_bot_flag_off_again(what, logged):
    """The flag is in core's database and no settle follows a refusal: left
    on, a `setup` or `link` by hand goes online accepting every request."""
    a = FakeAccount({"bot": "0"})
    a.fail.add(("list", what))
    why = demo.wipe(a, logged.append)
    assert why and "could not list the contacts" in why and "bot flag" not in why
    assert a.config["bot"] == "0", "off again: nothing after a refusal turns it off"


@pytest.mark.parametrize("how, said", [("raises", "RuntimeError"), ("drops", "core did not keep bot=0")])
def test_a_refused_wipe_that_cannot_turn_the_flag_off_still_refuses_and_says_so(how, said, logged):
    a = FakeAccount({"bot": "0"})
    a.fail.add(("list", "blocked"))
    real = a.set_config

    def set_config(key, value):
        if (key, value) != ("bot", "0"):
            return real(key, value)
        if how == "raises":
            raise RuntimeError(f"core said no ({ADDRESS})")
        return None                     # core takes it and does not keep it

    a.set_config = set_config
    why = demo.wipe(a, logged.append)
    assert why and "could not list the contacts" in why and "(RuntimeError)" in why
    assert f"bot flag may still be on ({said})" in why and ADDRESS not in why
    assert a.config["bot"] == "1"


@pytest.mark.parametrize("before", ["1", "0"])
def test_a_wipe_refused_on_the_chats_turns_the_bot_flag_off_too(before, logged):
    """The chats' pass is before the wipe turns the flag on, but a start
    refused before its wipe, or killed before settle, may have left it on:
    every refusal of the wipe goes one way out."""
    a = FakeAccount({"bot": before})
    a.fail.add(("list", "chats"))
    why = demo.wipe(a, logged.append)
    assert why == "could not list the chats a stopped run left (RuntimeError)"
    assert a.config["bot"] == "0"


@pytest.mark.parametrize("fail, said", [(("set", "bot"), "RuntimeError"), (("drop", "bot"), "core did not keep bot=0")])
def test_a_wipe_refused_on_the_chats_that_cannot_turn_the_flag_off_says_so(fail, said, logged):
    a = FakeAccount({"bot": "1"})
    a.fail |= {("list", "chats"), fail}
    why = demo.wipe(a, logged.append)
    assert why.startswith("could not list the chats a stopped run left (RuntimeError); ")
    assert f"bot flag may still be on ({said})" in why and ADDRESS not in why
    assert a.config["bot"] == "1"


def test_all_chats_together_have_a_limit_an_hour():
    clock = Clock()
    replies = demo.Replies(gap=1.0, per_hour=12, all_per_min=1000, clock=clock, all_per_hour=3)
    assert [replies.allow(c) for c in (1, 2, 3)] == [None, None, None]
    clock.t += 120
    assert "this hour" in replies.allow(4)
    clock.t += 3600
    assert replies.allow(4) is None


def test_the_loop_hands_its_known_chats_to_each_message(logged):
    kinds = bot.EventType
    a = FakeAccount()
    a.chat(7)
    a.msg(41)
    a.events = [event(41, 7, kinds.INCOMING_MSG)]
    known = demo.Known()
    with pytest.raises(StopIteration):
        demo.handle_events(a, None, demo.Replies(), logged.append, kinds, known)
    assert set(known.last) == {7}


# ---- the start's own wiring: the wipe before it is online, the sweep while it runs

class Stop(Exception):
    """The fake's way out of demo.main()'s loop."""


def started(tmp_path, monkeypatch, logged, account, arrive, forget=0.0, join=(), clock=None):
    """demo.main() up to its loop on ACCOUNT, with every chat due at once
    (FORGET 0) and a sweep on every turn of the loop. ARRIVE are the chats
    that each send one message once it is online: (chat id, msg id). JOIN are
    the chats core makes then with no event at all. A test may add an event
    to account.events later. CLOCK: the one its Known reads."""
    fake_bot(tmp_path, monkeypatch, logged)
    account.is_configured = lambda: True
    account.online = []

    def start_io():
        account.online.append(list(account.gone_chats))
        account.flag_online = account.config.get("bot")
        for chat_id in join:
            account.chat(chat_id, request=False)
        for chat_id, mid in arrive:
            account.chat(chat_id)
            account.msg(mid)
            account.events.append(event(mid, chat_id, bot.EventType.INCOMING_MSG))

    account.start_io = start_io
    idle = threading.Event()

    def wait_for_event():
        while not account.events:
            idle.wait(0.02)     # the daemon thread waits out the test
        return account.events.pop(0)

    account.wait_for_event = wait_for_event

    class Rpc:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    known = demo.Known
    monkeypatch.setenv("DC_GATE", "127.0.0.1:8896")
    monkeypatch.setattr(demo, "road", lambda acc: None)
    monkeypatch.setattr(bot, "Rpc", Rpc)
    monkeypatch.setattr(bot, "DeltaChat", lambda rpc: Obj(get_all_accounts=lambda: [account]))
    monkeypatch.setattr(bot, "server_choice", lambda: ("rpc", "venv", "2.62"))
    monkeypatch.setattr(bot, "address", lambda acc: "demo@example.org")
    monkeypatch.setattr(bot, "Watchdog", lambda acc: None)
    monkeypatch.setattr(demo, "stop_on_sigterm", lambda manager, log: None)
    monkeypatch.setattr(demo, "Known", lambda: known(forget=forget, clock=clock or time.monotonic))
    monkeypatch.setattr(demo, "SWEEP_S", 0.0)
    monkeypatch.setattr(demo.time, "sleep", lambda secs: None)


def test_demo_main_wipes_before_it_is_online_and_sweeps_while_it_runs(tmp_path, monkeypatch, logged):
    a = FakeAccount()
    a.chat(11, request=False)           # left by a stopped run
    started(tmp_path, monkeypatch, logged, a, arrive=[(17, 41)], join=[19])
    monkeypatch.setattr(bot, "CALLS_MISSING", ["aiortc"])       # no media pack: no manager
    monkeypatch.setattr(bot.media, "calls_refused", lambda missing: "no media pack")
    turns = []

    def alive(thread, dog):
        turns.append(1)
        if len(turns) == 1:
            assert wait_for(lambda: 17 in a.chats and a.chats[17].sent), "the message was never answered"
        if len(turns) > 2:
            raise Stop

    monkeypatch.setattr(bot, "alive_or_exit", alive)
    with pytest.raises(Stop):
        demo.main(bot)
    assert a.online == [[11]], "the stopped run's chat goes before start_io()"
    assert a.flag_online == "0", "the wipe's bot flag is off again before start_io()"
    assert a.config[demo.RETENTION_KEY] == str(demo.RETENTION_S)
    assert a.gone_chats == [11, 17, 19] and a.gone_contacts == [111, 117, 119], \
        "17 had a message; 19 was only ever in core's list"


def test_demo_main_ends_itself_a_day_after_its_start_once_no_call_is_up(tmp_path, monkeypatch, logged):
    """What no sweep can list goes at a start's wipe: so a start comes daily."""
    assert demo.RESTART_S == 86400.0 and demo.RESTART_EXIT not in (0, 1, 2, bot.OFFLINE_EXIT)
    a = FakeAccount()
    started(tmp_path, monkeypatch, logged, a, arrive=[])
    sessions = {50: Obj(chat_id=17)}                    # a call is up
    monkeypatch.setattr(bot, "CALLS_MISSING", [])
    monkeypatch.setattr(bot, "calls", calls)
    monkeypatch.setattr(democall, "arm", lambda *args: Obj(sessions=sessions, stop_s=0.0))
    monkeypatch.setattr(demo, "RESTART_S", 0.0)         # its day is over at the first look
    turns = []

    def alive(thread, dog):
        turns.append(1)
        if len(turns) == 3:
            sessions.clear()                            # the call ends
        assert len(turns) < 5, "it ran on with no call up"

    monkeypatch.setattr(bot, "alive_or_exit", alive)
    with pytest.raises(SystemExit) as e:
        demo.main(bot)
    assert e.value.code == demo.RESTART_EXIT and len(turns) == 3
    assert f"exiting {demo.RESTART_EXIT}" in logged[-1]


def test_demo_main_keeps_a_chat_an_hour_from_its_last_message_not_from_its_first_listing(
        tmp_path, monkeypatch, logged):
    """The loop's sweep and the events' messages share one Known: now that a
    sweep finds a chat by itself, only the time it deletes at shows it."""
    clock = Clock()
    a = FakeAccount()
    started(tmp_path, monkeypatch, logged, a, arrive=[], forget=demo.FORGET_S, join=[17], clock=clock)
    monkeypatch.setattr(bot, "CALLS_MISSING", ["aiortc"])       # no media pack: no manager
    monkeypatch.setattr(bot.media, "calls_refused", lambda missing: "no media pack")
    turns = []

    def alive(thread, dog):             # each turn of the loop: this, then a sweep
        turns.append(1)
        if len(turns) == 2:             # the first sweep has listed chat 17
            clock.t += demo.FORGET_S - 1
            a.msg(41)
            a.events.append(event(41, 17, bot.EventType.INCOMING_MSG))
            assert wait_for(lambda: a.chats[17].sent), "the message was never answered"
        if len(turns) == 3:
            clock.t += 1                # an hour from the listing, a second from the message
        if len(turns) > 4:
            raise Stop

    monkeypatch.setattr(bot, "alive_or_exit", alive)
    with pytest.raises(Stop):
        demo.main(bot)
    assert a.gone_chats == [] and 17 in a.chats, "deleted an hour after it was listed, its message not counted"


def test_demo_main_does_not_go_online_with_no_gate(tmp_path, monkeypatch, logged, capsys):
    a = FakeAccount()
    started(tmp_path, monkeypatch, logged, a, arrive=[])
    monkeypatch.setattr(demo, "road", lambda acc: "no gate answers")
    with pytest.raises(SystemExit) as got:
        demo.main(bot)
    assert got.value.code == 2 and a.online == []
    assert "REFUSED to start: no gate answers" in capsys.readouterr().err


def test_demo_main_hands_the_calls_its_known_chats_and_never_sweeps_a_chat_on_a_call(
        tmp_path, monkeypatch, logged):
    a = FakeAccount()
    started(tmp_path, monkeypatch, logged, a, arrive=[(17, 41), (18, 42)])
    armed = []

    def arm(*args):
        armed.append(args)
        return Obj(sessions={50: Obj(chat_id=17)}, stop_s=0.0)      # chat 17 has a call up

    monkeypatch.setattr(bot, "CALLS_MISSING", [])
    monkeypatch.setattr(bot, "calls", calls)
    monkeypatch.setattr(democall, "arm", arm)
    turns = []

    def alive(thread, dog):
        turns.append(1)
        if len(turns) == 1:
            assert wait_for(lambda: all(c in a.gone_chats or (c in a.chats and a.chats[c].sent)
                                        for c in (17, 18)))
        if len(turns) > 2:
            raise Stop

    monkeypatch.setattr(bot, "alive_or_exit", alive)
    with pytest.raises(Stop):
        demo.main(bot)
    assert len(armed) == 1 and len(armed[0]) == 4 and hasattr(armed[0][2], "touch")
    assert (armed[0][3].account, armed[0][3].gate) == (a, ("127.0.0.1", 8896)), "the calls' TURN login goes by the gate"
    assert a.gone_chats == [18] and 17 in a.chats


# ---- the calls' limits: the speech-to-text behind a call is the fleet's

def ring_and_end(manager, a, msg_id, chat_id):
    """One ring; -> was it answered? An answered call is ended at once."""
    manager.incoming(a, event(msg_id, chat_id))
    s = manager.sessions.get(msg_id)
    if s is not None:
        manager.forget(s)
    return s is not None


def test_a_ring_that_is_not_encrypted_is_not_answered(manager):
    a = FakeAccount()
    chat = a.chat(7, request=True)
    a.msg(50, view_type="Call", show_padlock=False)
    manager.incoming(a, event(50, 7))
    assert manager.sessions == {} and not chat.accepted
    assert any("its ring was not encrypted" in line for line in manager.logged)


def test_a_chat_has_two_calls_in_ten_minutes_and_another_after_them(manager):
    clock = Clock()
    manager.clock = clock
    a = FakeAccount()
    a.chat(7, request=False)
    a.chat(8, request=False)
    assert ring_and_end(manager, a, 50, 7)
    clock.t += 60
    assert ring_and_end(manager, a, 51, 7)
    clock.t += 60
    assert not ring_and_end(manager, a, 52, 7)
    assert any("calls answered in the last" in line for line in manager.logged)
    assert ring_and_end(manager, a, 60, 8), "another chat is not held by chat 7's count"
    clock.t += democall.CALL_WINDOW_S - 120
    assert ring_and_end(manager, a, 53, 7), "ten minutes after its first call, the count has room"


def test_all_chats_together_have_so_many_calls_an_hour(manager):
    clock = Clock()
    manager.clock = clock
    a = FakeAccount()
    for i in range(democall.CALLS_PER_HOUR + 1):
        a.chat(100 + i, request=False)
    assert all(ring_and_end(manager, a, 200 + i, 100 + i) for i in range(democall.CALLS_PER_HOUR))
    last = 100 + democall.CALLS_PER_HOUR
    assert not ring_and_end(manager, a, 300, last)
    assert any("calls were answered this hour" in line for line in manager.logged)
    clock.t += 3600
    assert ring_and_end(manager, a, 301, last)


def told(a, chat_id, msg_id):
    """-> (the lines a caller got in the chat, how often its ring was ended)."""
    return a.chats[chat_id].sent, a.get_message_by_id(msg_id).ended


def busy(manager, a, lines=democall.CALLS_MAX, first=100):
    """LINES calls up, each from a chat of its own."""
    for i in range(lines):
        a.chat(first + i, request=False)
        manager.incoming(a, event(first + i, first + i))
    assert len(manager.sessions) == lines and wait_for(lambda: len(manager.ran) == lines)


def test_a_ring_while_every_line_is_busy_is_told_so_and_ended(manager):
    a = FakeAccount()
    busy(manager, a)
    a.chat(7, request=False)
    manager.incoming(a, event(50, 7))
    assert 50 not in manager.sessions and told(a, 7, 50) == ([democall.FULL], 1)
    assert any(f"{democall.CALLS_MAX} calls are up" in line and "told in the chat" in line for line in manager.logged)
    assert all(told(a, 100 + i, 100 + i) == ([], 0) for i in range(democall.CALLS_MAX)), "the calls up go on"


def test_the_line_is_in_the_chat_before_the_ring_is_ended(manager):
    a = FakeAccount()
    busy(manager, a)
    order, chat, msg = [], a.chat(7, request=False), a.get_message_by_id(50)
    chat.send_text = lambda text: order.append("line")
    msg.end_call = lambda: order.append("end")
    manager.incoming(a, event(50, 7))
    assert order == ["line", "end"]


def test_a_third_ring_in_ten_minutes_is_told_when_to_ring_again(manager):
    clock = Clock()
    manager.clock = clock
    a = FakeAccount()
    a.chat(7, request=False)
    assert ring_and_end(manager, a, 50, 7)
    clock.t += 90
    assert ring_and_end(manager, a, 51, 7)
    clock.t += 30
    assert not ring_and_end(manager, a, 52, 7)
    assert told(a, 7, 52) == ([democall.YOUR_TURN_IS_OVER.format(2, "8 minutes")], 1)
    clock.t += democall.CALL_WINDOW_S - 120
    assert ring_and_end(manager, a, 53, 7), "it was told the truth: then there is room"


def test_a_ring_past_the_hours_calls_is_told_when_there_is_room(manager):
    clock = Clock()
    manager.clock = clock
    a = FakeAccount()
    for i in range(democall.CALLS_PER_HOUR + 1):
        a.chat(100 + i, request=False)
    first = clock.t
    for i in range(democall.CALLS_PER_HOUR):
        assert ring_and_end(manager, a, 10_000 + i, 100 + i)
        clock.t += 3000 / democall.CALLS_PER_HOUR
    clock.t = first + 3600 - 61         # the room is made by the hour's first call, not its last
    last = 100 + democall.CALLS_PER_HOUR
    assert not ring_and_end(manager, a, 300, last)
    assert told(a, last, 300) == ([democall.HOUR_FULL.format("2 minutes")], 1), "61 s is never said to be one minute"
    clock.t += 61
    assert ring_and_end(manager, a, 301, last)


def test_a_second_ring_from_a_chat_on_a_call_is_told_and_the_call_goes_on(manager):
    a = FakeAccount()
    busy(manager, a, lines=1)
    manager.incoming(a, event(50, 100))
    assert told(a, 100, 50) == ([democall.STILL_UP], 1)
    assert list(manager.sessions) == [100] and a.get_message_by_id(100).ended == 0


def test_a_redial_while_the_last_call_still_closes_is_answered(manager, monkeypatch):
    """Over the wire: the line was free 0.3 s after the hang-up."""
    async def slow(self, why, by_bot=False):
        pass
    monkeypatch.setattr(democall.DemoSession, "close", slow)
    a = FakeAccount()
    busy(manager, a, lines=1)
    manager.ended(100)
    assert 100 in manager.sessions, "it is still closing"
    manager.incoming(a, event(50, 100))
    assert 50 in manager.sessions and told(a, 100, 50) == ([], 0)


def test_a_ring_core_says_twice_does_not_end_its_own_call(manager):
    a = FakeAccount()
    busy(manager, a, lines=1)
    manager.incoming(a, event(100, 100))
    assert told(a, 100, 100) == ([], 0) and list(manager.sessions) == [100]


def test_a_request_past_a_limit_is_accepted_and_told(manager):
    a = FakeAccount()
    busy(manager, a)
    chat = a.chat(7, request=True)
    manager.incoming(a, event(50, 7))
    assert chat.accepted and told(a, 7, 50) == ([democall.FULL], 1)


@pytest.mark.parametrize("kind, snap, why", [
    (GROUP, {}, "not a 1:1 chat"),
    (SINGLE, {"show_padlock": False}, "its ring was not encrypted"),
    (SINGLE, {"is_bot": True}, "from a bot, not told"),
])
def test_a_group_an_unencrypted_ring_and_a_bot_are_told_nothing(manager, kind, snap, why):
    a = FakeAccount()
    busy(manager, a)
    a.chat(7, kind=kind, request=False)
    a.msg(50, view_type="Call", **snap)
    manager.incoming(a, event(50, 7))
    assert told(a, 7, 50) == ([], 0)
    assert any(why in line for line in manager.logged)


def test_one_chat_is_told_so_often_an_hour_and_then_its_ring_rings_out(manager):
    clock = Clock()
    manager.clock = clock
    a = FakeAccount()
    busy(manager, a)
    a.chat(7, request=False)
    a.chat(8, request=False)
    for i in range(democall.TELL_PER_HOUR + 1):
        manager.incoming(a, event(50 + i, 7))
        clock.t += 60
    assert len(a.chats[7].sent) == democall.TELL_PER_HOUR
    assert a.get_message_by_id(50 + democall.TELL_PER_HOUR).ended == 0
    manager.incoming(a, event(70, 8))
    assert told(a, 8, 70) == ([democall.FULL], 1), "another chat has a count of its own"
    clock.t += 3600
    manager.incoming(a, event(71, 7))
    assert a.get_message_by_id(71).ended == 1


@pytest.mark.parametrize("step, limit", [(0, democall.TELL_ALL_PER_MIN), (5, democall.TELL_ALL_PER_HOUR)])
def test_all_chats_together_are_told_so_often_a_minute_and_an_hour(manager, step, limit):
    clock = Clock()
    manager.clock = clock
    a = FakeAccount()
    busy(manager, a)
    for i in range(limit + 1):
        a.chat(1000 + i, request=False)
        manager.incoming(a, event(1000 + i, 1000 + i))
        clock.t += step
    assert [bool(a.chats[1000 + i].sent) for i in range(limit + 1)] == [True] * limit + [False]


def test_a_caller_just_answered_in_the_chat_is_told_all_the_same(manager):
    a, replies, known = FakeAccount(), demo.Replies(), demo.Known()
    busy(manager, a)
    a.chat(7, request=False)
    a.msg(49)
    assert demo.on_message(a, event(49, 7), replies, manager.logged.append, known) == "answered"
    manager.incoming(a, event(50, 7))
    assert a.chats[7].sent == [demo.REPLY, democall.FULL]


def test_a_line_that_cannot_be_sent_leaves_the_ring_and_names_no_address(manager):
    a = FakeAccount()
    busy(manager, a)
    chat = a.chat(7, request=False)

    def fails(text):
        raise RuntimeError(f"no road to {ADDRESS}")
    chat.send_text = fails
    manager.incoming(a, event(50, 7))
    assert a.get_message_by_id(50).ended == 0
    assert any("could not be told (RuntimeError)" in line for line in manager.logged)
    assert not any(ADDRESS in line for line in manager.logged)


def test_a_ring_and_a_calls_end_each_hold_the_chat_for_an_hour_more(manager):
    clock = Clock()
    known = demo.Known(clock=clock)
    manager.known = known
    a = FakeAccount()
    a.chat(7, request=False)
    manager.incoming(a, event(50, 7))
    assert known.last == {7: 5000.0}
    clock.t += 180
    manager.forget(manager.sessions[50])
    assert known.last == {7: 5180.0}


def test_arm_hands_the_known_chats_and_the_turn_login_to_the_manager(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
    for name in democall.FORCED:
        monkeypatch.setattr(calls, name, getattr(calls, name))
    monkeypatch.setattr(calls, "_hooks", calls._hooks)
    monkeypatch.setattr(calls, "_switch", calls._switch)
    known, turn = demo.Known(), Obj()
    m = democall.arm(lambda line: None, lambda p: "", known, turn)
    try:
        assert m.known is known and m.turn is turn
    finally:
        m.loop.call_soon_threadsafe(m.loop.stop)
        m.thread.join(5)


# ---- a call the relay refuses its address

class TurnServer(asyncio.DatagramProtocol):
    """The relay's TURN server, on this machine. Each ask for an address gets
    the next of CODES, 0 for given; past them, every one is refused."""

    def __init__(self, *codes):
        self.codes, self.ports = list(codes), []        # and the port each ask came from

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        try:
            ask = stun.parse_message(data)
        except ValueError:
            return
        code = 0
        if ask.message_method == stun.Method.ALLOCATE:
            self.ports.append(addr[1])
            code = self.codes.pop(0) if self.codes else 437
        said = stun.Message(message_method=ask.message_method, transaction_id=ask.transaction_id,
                            message_class=stun.Class.ERROR if code else stun.Class.RESPONSE)
        if code:
            said.attributes["ERROR-CODE"] = (code, f"already allocated for {ADDRESS}")
        else:
            said.attributes["LIFETIME"] = 600
            said.attributes["XOR-MAPPED-ADDRESS"] = addr        # a must (RFC 8656, 7.2), and aioice looks
            said.attributes["XOR-RELAYED-ADDRESS"] = ("77.42.49.41", 61000)
        self.transport.sendto(bytes(said), addr)


async def real_offer():
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    pc.addTransceiver("audio")
    pc.createDataChannel("x")
    await pc.setLocalDescription(await pc.createOffer())
    sdp = pc.localDescription.sdp
    await pc.close()
    return sdp


@pytest.fixture
def rung(monkeypatch, tmp_path):
    """rung(*CODES) -> (the TURN server, the manager, the account, the answers
    core was given): call 50 in chat 7, its session and aiortc the real ones."""
    monkeypatch.setattr(calls, "CALLS_DIR", tmp_path / "calls")
    for name in democall.FORCED:
        monkeypatch.setattr(calls, name, getattr(calls, name))
    monkeypatch.setattr(calls, "_hooks", calls._hooks)
    monkeypatch.setattr(calls, "_switch", calls._switch)
    managers = []

    def ring(*codes, **snap):
        server, written, answers = TurnServer(*codes), [], []
        turn = Obj(servers=lambda: [{"urls": f"turn:127.0.0.1:{port}?transport=udp", "username": "u", "credential": "p"}])
        m = democall.arm(written.append, lambda p: "", None, turn)
        managers.append(m)
        m.logged = written
        transport, _ = asyncio.run_coroutine_threadsafe(
            m.loop.create_datagram_endpoint(lambda: server, local_addr=("127.0.0.1", 0)), m.loop).result(5)
        port = transport.get_extra_info("sockname")[1]
        a = FakeAccount()
        a.chat(7, request=False)
        a.msg(50, view_type="Call", **snap)
        a.get_message_by_id(50).accept_incoming_call = answers.append
        ring_event = event(50, 7)
        ring_event.place_call_info = asyncio.run(real_offer())
        m.incoming(a, ring_event)
        return server, m, a, answers
    yield ring
    for m in managers:
        for s in list(m.sessions.values()):
            asyncio.run_coroutine_threadsafe(s.close("the test is over", by_bot=True), m.loop).result(10)
        m.loop.call_soon_threadsafe(m.loop.stop)
        m.thread.join(5)


def test_a_call_refused_an_address_asks_once_more_from_another_port_and_goes_up(rung):
    server, m, a, answers = rung(437, 0)
    assert wait_for(lambda: answers, 15), m.logged
    assert "77.42.49.41 61000 typ relay" in answers[0]
    assert len(server.ports) == 2 and server.ports[0] != server.ports[1]
    assert told(a, 7, 50) == ([], 0)
    assert any("refused a call its address (437)" in line for line in m.logged)
    assert not any(ADDRESS in line for line in m.logged), "the relay's own words are not kept"


def test_a_call_given_its_address_at_once_asks_once(rung):
    server, m, _, answers = rung(0)
    assert wait_for(lambda: answers, 15), m.logged
    assert len(server.ports) == 1


def test_a_call_refused_twice_is_told_in_the_chat_and_ended(rung):
    server, m, a, answers = rung(437, 437, 0)
    assert wait_for(lambda: 50 not in m.sessions, 15), m.logged
    assert told(a, 7, 50) == ([democall.NO_LINE], 1) and answers == []
    assert len(server.ports) == 2, "never a third time"
    assert any("no line" in line and "told in the chat" in line for line in m.logged)


def test_a_bots_call_refused_twice_is_ended_and_told_nothing(rung):
    _, m, a, _ = rung(437, 437, is_bot=True)
    assert wait_for(lambda: 50 not in m.sessions, 15), m.logged
    assert told(a, 7, 50) == ([], 1)


def test_a_line_that_cannot_be_said_still_ends_the_call(rung, monkeypatch):
    def lost(self, text):
        raise RuntimeError(f"no such chat {ADDRESS}")
    monkeypatch.setattr(FakeChat, "send_text", lost)
    _, m, a, _ = rung(437, 437)
    assert wait_for(lambda: 50 not in m.sessions, 15), m.logged
    assert told(a, 7, 50) == ([], 1)
    assert any("could not be told (RuntimeError)" in line for line in m.logged)


def test_who_hung_up_while_the_address_was_asked_for_is_told_nothing(manager):
    a = FakeAccount()
    a.chat(7, request=False)
    s = Obj(account=a, chat_id=7, msg_id=50, closed="CallEnded")

    async def close(why, by_bot=False):
        pass
    s.close = close
    asyncio.run_coroutine_threadsafe(manager.no_line(s, "none"), manager.loop).result(5)
    assert a.chats[7].sent == []


# ---- the files it may hold

def files_after(soft):
    """What a new process may hold once it has asked: SOFT is what it was started with."""
    code = ("import resource; from sessionphone.bridge import demo; "
            f"resource.setrlimit(resource.RLIMIT_NOFILE, ({soft}, resource.getrlimit(resource.RLIMIT_NOFILE)[1])); "
            "print(demo.more_files(), resource.getrlimit(resource.RLIMIT_NOFILE)[0])")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60)
    return tuple(map(int, done.stdout.split()))


def test_it_may_hold_more_files_than_macos_gives_a_process():
    assert demo.FILES_MAX >= 6 * democall.CALLS_MAX + 256, "a call holds about four"
    assert files_after(256) == (demo.FILES_MAX, demo.FILES_MAX)


def test_a_process_that_may_hold_more_already_keeps_it():
    more = demo.FILES_MAX + 200
    assert files_after(more) == (more, more)


def test_the_start_asks_for_the_files_before_the_core_is_started(tmp_path, monkeypatch, logged):
    fake_bot(tmp_path, monkeypatch, logged)
    monkeypatch.setattr(demo, "more_files", lambda: 77)
    with pytest.raises(AssertionError, match="the account was opened"):
        demo.main(bot)
    assert any("77 files at once" in line for line in logged)


# ---- its name

OLD_INVITE = "https://i.delta.chat/#AB12&v=3&i=NUM&s=AUTH&a=demo%40example.org&n=VoiceMode%20Demo"


def test_a_start_gives_the_demo_its_name_and_its_invite_too_once(tmp_path, logged):
    a, saved = FakeAccount({"displayname": "VoiceMode Demo"}), tmp_path / "invite.txt"
    saved.write_text(OLD_INVITE + "\n")
    demo.named(a, tmp_path, logged.append)
    assert demo.SHOWN == "Polly" == a.config["displayname"]
    assert saved.read_text() == OLD_INVITE.replace("s=AUTH", "s=NEW1").replace("n=VoiceMode%20Demo", "n=Polly") + "\n"
    assert len(logged) == 1 and "'VoiceMode Demo' -> 'Polly'" in logged[0]
    demo.named(a, tmp_path, logged.append)
    assert len(logged) == 1 and a.codes == 1, "a second start has nothing to say or write"


def test_an_invite_that_was_not_written_is_written_at_the_next_start(tmp_path, logged):
    a, saved = FakeAccount({"displayname": "Polly"}), tmp_path / "invite.txt"       # the name was set, and then it ended
    saved.write_text(OLD_INVITE + "\n")
    demo.named(a, tmp_path, logged.append)
    assert saved.read_text().rstrip().endswith("&n=Polly")


def test_the_start_names_it_before_it_is_online(tmp_path, monkeypatch, logged):
    a = FakeAccount({"displayname": "VoiceMode Demo"})
    started(tmp_path, monkeypatch, logged, a, arrive=[])
    online = a.start_io
    monkeypatch.setattr(a, "start_io", lambda: (a.online.append(a.config["displayname"]), online()))
    monkeypatch.setattr(bot, "CALLS_MISSING", ["aiortc"])
    monkeypatch.setattr(bot.media, "calls_refused", lambda missing: "no media pack")

    def alive(thread, dog):
        raise Stop

    monkeypatch.setattr(bot, "alive_or_exit", alive)
    with pytest.raises(Stop):
        demo.main(bot)
    assert a.online[0] == "Polly"
    assert any(line.startswith("online as Polly <") for line in logged)


def test_a_name_that_cannot_be_set_stops_no_start_and_says_no_address(tmp_path, logged):
    a = FakeAccount()

    def refuses(key, value):
        raise RuntimeError(f"db is locked ({ADDRESS})")

    a.set_config = refuses
    demo.named(a, tmp_path, logged.append)
    assert logged == ["DEMO name: not changed (RuntimeError)"]
