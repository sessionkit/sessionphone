"""The demo's sample session (bridge/demo.py): one Session View with made-up
events, in the first fixed text a chat gets, so that whoever tries the demo
sees what a person sees of an agent of his own. It is one message, one answer
to the limits, and it is a constant: nothing of a stranger's is in it. When it
cannot go, the text goes as it did before.
"""
import json
import re
import threading
import zipfile

import pytest
from test_demo_profile import (  # noqa: F401 - pytest puts this folder on the path
    ADDRESS,
    GROUP,
    Clock,
    FakeAccount,
    Stop,
    event,
    files,
    joined,
    logged,
    on_message,
    started,
    wait_for,
)

from sessionphone import apps
from sessionphone.bridge import bot, demo

WITH = demo.REPLY + demo.SAMPLE


@pytest.fixture
def known(tmp_path, logged):  # noqa: F811
    k = demo.Known()
    k.sample = demo.make_sample(tmp_path, logged.append)
    assert k.sample and logged == []
    return k


# ---- what goes, and when

def test_a_chats_first_answer_carries_the_sample_and_its_second_does_not(known, logged):  # noqa: F811
    a, clock = FakeAccount(), Clock()
    chat, replies = a.chat(7), demo.Replies(clock=clock)
    assert on_message(a, 31, 7, logged, replies, known) == "answered"
    clock.t += demo.REPLY_GAP_S
    assert on_message(a, 32, 7, logged, replies, known) == "answered"
    assert chat.sent == [WITH, demo.REPLY] and len(chat.apps) == 1
    app = chat.apps[0]
    assert app.data == known.sample.read_bytes() and app.viewtype == "Webxdc" and app.filename.endswith(".xdc")
    assert app.updates == [({"payload": demo.SESSION}, demo.SAMPLE_TITLE)], "on the draft, so in the one message"
    assert "and the sample session" in logged[-2] and logged[-1].endswith("answered with the fixed text")


def test_the_sample_costs_no_answer_of_its_own(known, logged):  # noqa: F811
    a, replies = FakeAccount(), demo.Replies()
    a.chat(7)
    on_message(a, 31, 7, logged, replies, known)
    assert len(replies.all) == len(replies.hour) == len(replies.chats[7]) == 1


def test_whoever_joins_has_it_with_the_welcome_and_not_again_with_the_answer(known, logged):  # noqa: F811
    a = FakeAccount()
    chat = a.chat(12, request=False)
    replies = joined(a, logged, 12, known=known)
    assert demo.on_message(a, event(41, 12), replies, logged.append, known) == "answered"
    assert chat.sent == [demo.WELCOME + demo.SAMPLE, demo.REPLY] and len(chat.apps) == 1


def test_each_chat_has_its_own_and_a_chat_forgotten_has_it_anew(known, logged):  # noqa: F811
    a = FakeAccount()
    for chat_id in (7, 8):
        a.chat(chat_id)
        on_message(a, chat_id, chat_id, logged, known=known)
    known.drop(7)
    on_message(a, 33, 7, logged, known=known)
    on_message(a, 34, 8, logged, known=known)
    assert [len(a.chats[c].apps) for c in (7, 8)] == [2, 1]


@pytest.mark.parametrize("chat, snap, verdict", [
    ({"kind": GROUP}, {}, "group"), ({}, {"show_padlock": False}, "plain"),
    ({}, {"is_bot": True}, "bot"), ({}, {"is_info": True}, "notice")])
def test_who_is_not_answered_is_sent_no_sample(chat, snap, verdict, known, logged):  # noqa: F811
    a = FakeAccount()
    c = a.chat(7, **chat)
    a.msg(31, **snap)
    assert on_message(a, 31, 7, logged, known=known) == verdict
    assert c.apps == [] and c.sent == [] and c.draft is None and known.shown == set()


# ---- when it cannot go

@pytest.mark.parametrize("step", ["draft", "update", "send"])
def test_when_a_step_fails_the_text_goes_alone_and_the_next_one_tries_again(step, known, logged):  # noqa: F811
    a, clock = FakeAccount(), Clock()
    chat, replies = a.chat(7), demo.Replies(clock=clock)
    a.fail.add(("sample", step))
    assert on_message(a, 31, 7, logged, replies, known) == "answered"
    assert chat.sent == [demo.REPLY] and chat.apps == [] and chat.draft is None
    assert any("not sent (RuntimeError)" in line for line in logged) and not any(ADDRESS in line for line in logged)
    a.fail.clear()
    clock.t += demo.REPLY_GAP_S
    on_message(a, 32, 7, logged, replies, known)
    assert chat.sent == [demo.REPLY, WITH]


def test_with_no_sample_built_the_texts_go_as_before(tmp_path, logged):  # noqa: F811
    known, a = demo.Known(), FakeAccount()
    known.sample = demo.make_sample(tmp_path / "no such folder", logged.append)
    assert known.sample is None and logged == [
        "DEMO: the sample session was not built (FileNotFoundError): the texts go alone"]
    chat = a.chat(7)
    assert on_message(a, 31, 7, logged, known=known) == "answered"
    assert chat.sent == [demo.REPLY]


def test_a_sweep_waits_for_a_sample_that_is_being_sent(known, files, logged, monkeypatch):  # noqa: F811
    """Core's copy of the app keeps the built file's date, so a sweep would empty it between the draft and its send."""
    a = FakeAccount()
    chat = a.chat(7)
    copy = files / "copy.xdc"
    sent, sweeps, at_send = a._rpc.misc_send_draft, [], []

    def send(account_id, chat_id):
        copy.write_bytes(chat.draft.data)
        t = threading.Thread(target=demo.sweep, args=(a, known, set, lambda line: None), daemon=True)
        sweeps.append(t)
        t.start()
        t.join(0.3)
        at_send.append(copy.stat().st_size)
        sent(account_id, chat_id)

    monkeypatch.setattr(a._rpc, "misc_send_draft", send)
    monkeypatch.setattr(demo, "see", lambda *args: None)    # it waits for the same lock: this sweep is past it
    monkeypatch.setattr(demo, "BLOB_KEEP_S", 1e-9)
    assert on_message(a, 31, 7, logged, known=known) == "answered"
    sweeps[0].join(5)
    assert at_send == [known.sample.stat().st_size], "emptied under the send"
    assert copy.stat().st_size == 0, "and the sweep went on after it"


# ---- what it is

def test_the_app_is_the_page_that_ships_under_a_session_views_name(known):
    with zipfile.ZipFile(known.sample) as z:
        assert sorted(z.namelist()) == ["index.html", "manifest.toml"]
        assert z.read("index.html") == (apps.app_dir("session-view") / "index.html").read_bytes()
        assert z.read("manifest.toml").decode() == 'name = "Session view: Sample session"\n', \
            "the VoiceMode app knows a Session View by this name"


def test_the_events_are_ones_the_page_draws_and_say_first_that_they_are_a_sample():
    page = (apps.app_dir("session-view") / "index.html").read_text()
    words = re.search(r"const WORDS = \{(.*?)\};", page, re.DOTALL)[1]
    events = demo.SESSION["events"]
    assert (demo.SESSION["kind"], demo.SESSION["seq"]) == ("events-state", 1)
    assert "This is a sample session." in events[0]["text"]
    assert "your agent's work" in events[0]["text"] and not re.search(r"\bits\b", events[0]["text"]), \
        "an agent is never 'it' in what we publish"
    for e in events:
        assert set(e) == ({"type", "kind", "label"} if e["type"] == "step" else {"type", "text"})
        assert e["type"] in ("reply", "prompt", "step") and (e["type"] != "step" or re.search(rf"\b{e['kind']}\b", words))
    said = json.dumps(demo.SESSION) + demo.SAMPLE
    assert "Guide" not in said and "tab" not in said.split(), "it sends no guide, and not every app has tabs"


def test_the_demo_is_shown_as_an_agent_with_the_bot_flag_off(logged):  # noqa: F811
    a = FakeAccount({"bot": "1", demo.STATUS_KEY: "somebody's own"})
    assert demo.settle(a, logged.append) is None
    assert a.config[demo.STATUS_KEY] == demo.STATUS and a.config["bot"] == "0"
    assert bot.says_agent(demo.STATUS) and "sample" in demo.STATUS


def test_a_status_that_cannot_be_set_stops_no_start_and_says_no_address(logged):  # noqa: F811
    a = FakeAccount()
    keep = a.set_config

    def refuses(key, value):
        if key == demo.STATUS_KEY:
            raise RuntimeError(f"db is locked ({ADDRESS})")
        keep(key, value)

    a.set_config = refuses
    assert demo.settle(a, logged.append) is None
    assert "RuntimeError" in logged[-1] and ADDRESS not in logged[-1]


def test_a_start_builds_it_and_sets_the_mark_before_it_is_online(tmp_path, monkeypatch, logged):  # noqa: F811
    a = FakeAccount()
    started(tmp_path, monkeypatch, logged, a, arrive=[(17, 41)], forget=3600.0)
    online, marks = a.start_io, []
    a.start_io = lambda: (marks.append(a.config.get(demo.STATUS_KEY)), online())
    monkeypatch.setattr(bot, "CALLS_MISSING", ["aiortc"])
    monkeypatch.setattr(bot.media, "calls_refused", lambda missing: "no media pack")

    def alive(thread, dog):
        assert wait_for(lambda: a.chats[17].sent), "the message was never answered"
        raise Stop

    monkeypatch.setattr(bot, "alive_or_exit", alive)
    with pytest.raises(Stop):
        demo.main(bot)
    assert marks == [demo.STATUS] and a.chats[17].sent == [WITH] and len(a.chats[17].apps) == 1
