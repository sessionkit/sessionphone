"""Which Session View he opened: bridge/xdc_open.py, bot.xdc_opened and the
event loop's advertisement branch. Fakes only: no account, core or real home."""
import json
import os
import stat
import threading
import time
import types

import pytest

from sessionphone import channels
from sessionphone.bridge import bot, xdc_apps, xdc_open

MID, CHAT = 844, 42


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    for name in ("HOME", "TMPDIR"):
        d = tmp_path / name.lower()
        d.mkdir()
        monkeypatch.setenv(name, str(d))


# --- the name rule -----------------------------------------------------------

@pytest.mark.parametrize("name, yes", [
    ("Session View", True), ("session view", True), ("SESSION VIEW", True),
    ("Session View: fix the bot", True), ("session view:", True), ("Session View::x", True),
    ("Session Viewer", False), ("Session View - x", False), ("Session View ", False),
    (" Session View", False), ("Session", False), ("My Session View", False),
    ("", False), (None, False), (7, False), (b"Session View", False), (["Session View"], False),
])
def test_is_session_view(name, yes):
    assert xdc_open.is_session_view(name) is yes


# --- the file ----------------------------------------------------------------

def read(path):
    return json.loads(path.read_text())


def test_path_beside(tmp_path):
    assert xdc_open.path_beside(tmp_path / "bot" / "channels.txt") == tmp_path / "bot" / "xdc-open.json"


def test_notes_keep_other_chats_and_replace_the_same_one(tmp_path):
    p = tmp_path / "bot" / xdc_open.FILE
    assert xdc_open.note_opened(p, 42, 844, 1000.9) is True
    assert read(p) == {"v": 1, "open": {"42": {"msg": 844, "at": 1000}}}
    xdc_open.note_opened(p, 43, 900, 1001)
    xdc_open.note_opened(p, 42, 845, 1002)
    assert read(p)["open"] == {"42": {"msg": 845, "at": 1002}, "43": {"msg": 900, "at": 1001}}


def test_51_chats_leave_50_with_the_oldest_gone(tmp_path):
    p = tmp_path / xdc_open.FILE
    for i in range(51):     # chat 30 is the oldest, so neither file order nor chat id picks it
        xdc_open.note_opened(p, 100 + i, i, 500 if i == 30 else 1000 + i)
    got = read(p)["open"]
    assert len(got) == 50 == xdc_open.KEEP
    assert set(got) == {str(100 + i) for i in range(51) if i != 30}


def test_the_chat_just_noted_stays_when_the_clock_went_back(tmp_path):
    p = tmp_path / xdc_open.FILE
    for i in range(50):
        xdc_open.note_opened(p, 100 + i, i, 1000 + i)
    xdc_open.note_opened(p, 42, 844, 5)
    got = read(p)["open"]
    assert got["42"] == {"msg": 844, "at": 5} and len(got) == 50 and "100" not in got


def test_a_file_that_may_not_be_read_is_not_taken_for_empty(tmp_path, monkeypatch):
    """Written over, it would lose every other chat's row."""
    p = tmp_path / xdc_open.FILE
    xdc_open.note_opened(p, 43, 900, 1000)
    before, real = p.read_bytes(), type(p).read_bytes

    def refused(self):
        if self == p:
            raise PermissionError(13, "Permission denied")
        return real(self)

    with monkeypatch.context() as m:
        m.setattr(type(p), "read_bytes", refused)
        with pytest.raises(PermissionError):
            xdc_open.note_opened(p, 42, 844, 1001)
    assert p.read_bytes() == before


@pytest.mark.parametrize("broken", [
    b"", b'{"v": 1, "open": {"7": {"msg": 1', b"not json", b"\xff\xfe", b"[1]",
    b'{"v": 2, "open": {"7": {"msg": 1, "at": 1}}}', b'{"v": 1, "open": []}',
    b'{"v": 1, "open": {"7": {"msg": 1, "at": "x"}}}',
])
def test_a_broken_file_starts_empty(tmp_path, broken):
    p = tmp_path / xdc_open.FILE
    p.write_bytes(broken)
    assert xdc_open.note_opened(p, 42, 844, 1000) is True
    assert read(p) == {"v": 1, "open": {"42": {"msg": 844, "at": 1000}}}


def test_mode_0600_and_no_temporary_file_left(tmp_path):
    d = tmp_path / "bot"
    d.mkdir()
    p = d / xdc_open.FILE
    p.write_text("{}")
    p.chmod(0o644)
    old = os.umask(0o277)
    try:
        xdc_open.note_opened(p, 42, 844, 1000)
    finally:
        os.umask(old)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert [x.name for x in d.iterdir()] == [xdc_open.FILE]


def test_a_failed_write_raises_and_leaves_no_temporary_file(tmp_path, monkeypatch):
    def no(*a):
        raise OSError("disk full")
    d = tmp_path / "bot"
    d.mkdir()
    monkeypatch.setattr(os, "replace", no)
    with pytest.raises(OSError):
        xdc_open.note_opened(d / xdc_open.FILE, 42, 844, 1000)
    assert list(d.iterdir()) == []


# --- bot.xdc_opened ----------------------------------------------------------

class Msg:
    def __init__(self, name="Session View: x", ours=False, chat_id=CHAT, fail=None):
        self.name, self.ours, self.chat_id, self.fail, self.asked = name, ours, chat_id, fail, 0

    def get_webxdc_info(self):
        self.asked += 1
        if self.fail is not None:
            raise self.fail
        return {"name": self.name, "isAppSender": self.ours}

    def get_snapshot(self):
        return types.SimpleNamespace(chat_id=self.chat_id)


class Account:
    """One chat of CHAT_TYPE, and messages by id."""

    def __init__(self, *msgs, chat_type="Single"):
        self.msgs = {MID + i: m for i, m in enumerate(msgs)}
        self.chat_type = chat_type

    def get_message_by_id(self, mid):
        return self.msgs[mid]

    def get_chat_by_id(self, chat_id):
        info = types.SimpleNamespace(chat_type=self.chat_type)
        return types.SimpleNamespace(get_basic_snapshot=lambda: info)


@pytest.fixture
def note(monkeypatch, tmp_path):
    """The bot's state, fresh: CHAT is listed; -> the note's path and the log."""
    logged = []
    monkeypatch.setattr(bot, "log", logged.append)
    monkeypatch.setattr(bot, "_SAID_AT", {})
    monkeypatch.setattr(bot, "XDC_INSTANCES", xdc_apps.Instances())
    monkeypatch.setattr(channels, "channels_path", lambda: tmp_path / "bot" / "channels.txt")
    monkeypatch.setattr(bot, "chat_channel",
                        lambda account, cid: bot.Channel("family" if cid == CHAT else None))
    return types.SimpleNamespace(path=tmp_path / "bot" / xdc_open.FILE, logged=logged)


@pytest.mark.parametrize("ours", [False, True])
def test_his_own_app_and_ours_are_noted(note, ours):
    bot.xdc_opened(Account(Msg(ours=ours)), MID, 1234)
    assert read(note.path)["open"] == {str(CHAT): {"msg": MID, "at": 1234}}


@pytest.mark.parametrize("chat_type", ["Single", 100])
def test_a_chat_of_two_in_either_spelling(note, chat_type):
    bot.xdc_opened(Account(Msg(), chat_type=chat_type), MID, 1234)
    assert note.path.exists()


@pytest.mark.parametrize("account", [
    Account(Msg(name="Session Viewer")), Account(Msg(), chat_type="Group"),
    Account(Msg(), chat_type=None), Account(Msg(chat_id=43)),
], ids=["another-app", "group", "unknown-kind", "no-channel"])
def test_not_noted(note, account):
    bot.xdc_opened(account, MID, 1234)
    assert not note.path.exists() and note.logged == []


def test_core_failing_raises_and_writes_nothing_and_is_said_once_a_minute(note):
    account = Account(Msg(fail=RuntimeError("no core")))
    bot.xdc_opened(account, MID, 1234)
    bot.xdc_opened(account, MID, 1234)
    assert not note.path.exists()
    assert len(note.logged) == 1 and "no core" in note.logged[0]
    assert bot.XDC_INSTANCES.get(MID) is None


def test_a_failed_write_is_logged_not_raised(note, monkeypatch):
    def no(*a):
        raise OSError("disk full")
    monkeypatch.setattr(xdc_open, "note_opened", no)
    bot.xdc_opened(Account(Msg()), MID, 1234)
    assert len(note.logged) == 1 and "disk full" in note.logged[0]


def test_core_is_asked_for_the_name_once(note):
    msg = Msg()
    account = Account(msg)
    bot.xdc_opened(account, MID, 1234)
    note.path.unlink()
    bot.xdc_opened(account, MID, 1234)
    assert msg.asked == 1 and note.path.exists()
    assert bot.XDC_INSTANCES.get(MID) == ("Session View: x", False)


# --- the event loop's branch -------------------------------------------------

class Events(Account):
    """An advertisement for each msg id, then the loop's thread parks."""

    def __init__(self, *msgs):
        super().__init__(*msgs)
        self.events = [types.SimpleNamespace(kind=bot.EventType.WEBXDC_REALTIME_ADVERTISEMENT_RECEIVED,
                                             msg_id=mid) for mid in self.msgs]
        self.done = threading.Event()

    def wait_for_event(self):
        if self.events:
            return self.events.pop(0)
        self.done.set()
        threading.Event().wait()


def until(done):
    """The opening is noted by a thread of its own: wait for what it leaves."""
    end = time.monotonic() + 5
    while not done():
        assert time.monotonic() < end, "never noted"
        time.sleep(0.01)


def drive(account):
    threading.Thread(target=bot.handle_events, args=(account,), daemon=True).start()
    assert account.done.wait(5), "the event loop stopped"


def test_the_opening_is_noted_when_peer_advertised_raises(note, monkeypatch):
    def no(mid):
        raise RuntimeError("feed broke")
    monkeypatch.setattr(bot, "XDC_FEED", types.SimpleNamespace(peer_advertised=no))
    drive(Events(Msg()))
    until(note.path.exists)
    assert read(note.path)["open"][str(CHAT)]["msg"] == MID


def test_the_feed_hears_and_the_loop_lives_when_the_opening_raises(note, monkeypatch):
    heard = []

    def no(account, mid, at):
        raise RuntimeError("note broke")
    monkeypatch.setattr(bot, "XDC_FEED", types.SimpleNamespace(peer_advertised=heard.append))
    monkeypatch.setattr(bot, "XDC_OPENINGS", types.SimpleNamespace(heard=no))
    drive(Events(Msg(), Msg()))
    assert heard == [MID, MID + 1]
    assert sum("note broke" in line for line in note.logged) == 2


def test_a_slow_core_holds_up_no_event_and_the_time_is_the_events(note, monkeypatch):
    """The loop takes his calls too: it only says that the app was opened."""
    go, slow = threading.Event(), Msg()
    info = slow.get_webxdc_info
    slow.get_webxdc_info = lambda: go.wait(5) and info()
    monkeypatch.setattr(bot, "XDC_FEED", types.SimpleNamespace(peer_advertised=lambda mid: None))
    now = [1234.5]
    monkeypatch.setattr(bot.time, "time", lambda: now[0])
    drive(Events(slow, Msg()))          # the loop is through with both, the core has not answered
    assert not note.path.exists()
    now[0] = 9999.0
    go.set()
    until(lambda: note.path.exists() and read(note.path)["open"][str(CHAT)]["msg"] == MID + 1)
    assert read(note.path)["open"][str(CHAT)]["at"] == 1234


def test_two_chats_have_a_row_each(note, monkeypatch):
    """Anybody in a chat of two may open an app of that name: his row stays his."""
    monkeypatch.setattr(bot, "chat_channel", lambda account, cid: bot.Channel("listed"))
    bot.xdc_opened(Account(Msg()), MID, 1234)
    bot.xdc_opened(Account(Msg(chat_id=43)), MID, 1300)
    assert read(note.path)["open"] == {str(CHAT): {"msg": MID, "at": 1234}, "43": {"msg": MID, "at": 1300}}
